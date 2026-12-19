//! Execution authority is applied under row locks, using database clock and fencing.
mod diagnostics;
mod health;
pub mod router;
use crate::admission::{AdmissionRefusal, ResourceBudget, WorkerCapacity};
use crate::database::{Database, Error, Result};
use kf_contracts::judge_control::{AbandonReason, RouterAbandon};
use kf_contracts::judging_versions::{
    JobManifest, JudgementReport, LeaseGrant, NodeAdmission, StageReport, StoppedReport,
};
use kf_contracts::{SchemaVersion, judging::*, judging_v2 as v2};
use router::{Reservation, Session, dispatch_mode};
use serde_json::{Value, json};
use sha2::{Digest as _, Sha256};
use std::collections::HashMap;
use tokio_postgres::{Row, Transaction};
use uuid::Uuid;
#[derive(Clone)]
pub struct Repository {
    pub database: Database,
    pub admission: NodeAdmission,
    pub lease_seconds: u32,
    pub worker_capacities: HashMap<Identifier, WorkerCapacity>,
    pub measurement_epochs: HashMap<Identifier, Digest>,
}
pub fn identifier(v: Uuid) -> Identifier {
    v.to_string().try_into().expect("non-nil generated UUID")
}
pub fn hash(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}
fn secret() -> String {
    format!("{}{}", Uuid::new_v4().simple(), Uuid::new_v4().simple())
}
fn invalid(_: impl std::fmt::Debug) -> Error {
    Error::Invalid
}
fn as_value<T: serde::Serialize>(v: &T) -> Result<Value> {
    serde_json::to_value(v).map_err(invalid)
}
fn as_wire<T: serde::de::DeserializeOwned>(v: Value) -> Result<T> {
    let b = serde_json::to_vec(&v).map_err(invalid)?;
    decode_wire(&b).map_err(invalid)
}

fn log_attempt_transition(
    binding: &LeaseBinding,
    operation: &'static str,
    state: &str,
    sequence: u64,
    case_index: Option<i32>,
    cleanup_complete: Option<bool>,
) {
    tracing::debug!(
        target: "kf_coordinator::attempt",
        operation,
        state,
        evaluation_id = %binding.evaluation_id.as_uuid(),
        attempt_id = %binding.attempt_id.as_uuid(),
        worker_id = %binding.worker_id.as_uuid(),
        fencing_version = binding.fencing_version,
        sequence,
        case_index,
        cleanup_complete,
        "attempt transition committed"
    );
}

fn log_claim(grant: &Option<LeaseGrant>) {
    if let Some(grant) = grant {
        log_attempt_transition(grant.binding(), "claim", "claimed", 0, None, None);
    }
}

impl Repository {
    async fn manifest(&self, t: &Transaction<'_>, e: &Row) -> Result<JobManifest> {
        let submission: Option<Uuid> = e.get("submission_id");
        let self_test: Option<Uuid> = e.get("self_test_id");
        let (sid, is_self_test) = match (submission, self_test) {
            (Some(id), None) => (id, false),
            (None, Some(id)) => (id, true),
            _ => return Err(Error::Invalid),
        };
        let eid: Uuid = e.get("id");
        let vid: Uuid = e.get("problem_version_id");
        // Execution envelopes share the queue, but self-tests never become submissions.
        let h=t.query_opt("SELECT s.language,s.source_digest,a.bytes,v.judging_schema_version,v.languages,v.language_configurations,v.toolchain,v.compile_limits,v.run_limits,v.job_wall_time_us,v.io_mode,v.input_file,v.output_file,v.judge_mode,v.judge_case_mode,v.user_extra_files,v.judge_extra_files,v.checker_artifact_digest,v.checker_toolchain,v.checker_score_unit,v.checker_time_limit_ms,v.checker_memory_limit_mb,ca.bytes checker_bytes,COALESCE(sc.format='oi', v.oi_case_points IS NOT NULL) oi_scoring FROM (SELECT language,source_digest,contest_key FROM submissions WHERE id=$1 AND NOT $2 UNION ALL SELECT language,source_digest,NULL FROM self_tests WHERE id=$1 AND $2) s JOIN problem_versions v ON v.id=$3 JOIN artifacts a ON a.digest=s.source_digest AND a.state='ready' LEFT JOIN artifacts ca ON ca.digest=v.checker_artifact_digest AND ca.state='ready' LEFT JOIN scheduled_contests sc ON sc.key=s.contest_key WHERE v.published_at IS NOT NULL",&[&sid,&is_self_test,&vid]).await?.ok_or(Error::Invalid)?;
        let rows = if is_self_test {
            // No hidden-case query or hidden artifact enters a self-test grant.
            t.query("SELECT s.id,0::integer position,s.stdin_digest input_digest,o.digest expected_digest,i.bytes input_bytes,o.bytes expected_bytes FROM self_tests s JOIN artifacts i ON i.digest=s.stdin_digest AND i.state='ready' JOIN artifacts o ON o.digest='e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855' AND o.state='ready' AND o.bytes=0 WHERE s.id=$1 AND s.stdin_bytes=i.bytes", &[&sid]).await?
        } else {
            t.query("SELECT c.id,c.position,c.input_digest,c.expected_digest,i.bytes input_bytes,o.bytes expected_bytes FROM problem_cases c JOIN artifacts i ON i.digest=c.input_digest AND i.state='ready' JOIN artifacts o ON o.digest=c.expected_digest AND o.state='ready' WHERE c.version_id=$1 ORDER BY c.position LIMIT 257",&[&vid]).await?
        };
        let mut cases = Vec::new();
        for (n, r) in rows.iter().enumerate() {
            if r.get::<_, i32>("position") != n as i32 {
                return Err(Error::Invalid);
            }
            cases.push(TestCase {
                case_id: identifier(r.get("id")),
                input: ArtifactReference {
                    digest: r
                        .get::<_, String>("input_digest")
                        .try_into()
                        .map_err(invalid)?,
                    bytes: r.get::<_, i64>("input_bytes") as u64,
                },
                expected: ArtifactReference {
                    digest: r
                        .get::<_, String>("expected_digest")
                        .try_into()
                        .map_err(invalid)?,
                    bytes: r.get::<_, i64>("expected_bytes") as u64,
                },
            });
        }
        let schema: i16 = h.get("judging_schema_version");
        let source = ArtifactReference {
            digest: h
                .get::<_, String>("source_digest")
                .try_into()
                .map_err(invalid)?,
            bytes: h.get::<_, i64>("bytes") as u64,
        };
        let m = if schema == 1 {
            JobManifest::V1(kf_contracts::judging::JobManifest {
                schema_version: SchemaVersion,
                kind: ManifestKind::Value,
                self_test: is_self_test,
                evaluation_id: identifier(eid),
                submission_id: identifier(sid),
                problem_version_id: identifier(vid),
                language: as_wire(json!(h.get::<_, String>("language")))?,
                toolchain: as_wire(h.get("toolchain"))?,
                source,
                cases,
                comparison: Comparison::Value,
                compile_limits: as_wire(h.get("compile_limits"))?,
                run_limits: as_wire(h.get("run_limits"))?,
                job_wall_time_us: h.get::<_, i64>("job_wall_time_us") as u64,
            })
        } else if schema == 2 {
            let configs: Vec<v2::LanguageConfiguration> = as_wire(
                h.get::<_, Option<Value>>("language_configurations")
                    .ok_or(Error::Invalid)?,
            )?;
            let languages: Vec<v2::Language> = as_wire(h.get("languages"))?;
            if configs.is_empty()
                || configs.len() > 4
                || configs.iter().map(|c| c.language).collect::<Vec<_>>() != languages
                || languages
                    .iter()
                    .collect::<std::collections::HashSet<_>>()
                    .len()
                    != languages.len()
                || ["toolchain", "compile_limits", "run_limits"]
                    .iter()
                    .any(|key| h.get::<_, Option<Value>>(*key).is_some())
                || h.get::<_, Option<i64>>("job_wall_time_us").is_some()
            {
                return Err(Error::Invalid);
            }
            let language: v2::Language = as_wire(json!(h.get::<_, String>("language")))?;
            let config = configs
                .into_iter()
                .find(|c| c.language == language)
                .ok_or(Error::Invalid)?;
            let mut judge_mode = as_wire(json!(h.get::<_, String>("judge_mode")))?;
            let standalone = is_self_test && judge_mode != v2::JudgeMode::Interactive;
            if standalone {
                judge_mode = v2::JudgeMode::Standard;
            }
            let checker = if judge_mode == v2::JudgeMode::Standard {
                None
            } else {
                Some(Box::new(v2::Checker::configuration(
                    ArtifactReference {
                        digest: h
                            .get::<_, Option<String>>("checker_artifact_digest")
                            .ok_or(Error::Invalid)?
                            .try_into()
                            .map_err(invalid)?,
                        bytes: h
                            .get::<_, Option<i64>>("checker_bytes")
                            .ok_or(Error::Invalid)? as u64,
                    },
                    as_wire(
                        h.get::<_, Option<Value>>("checker_toolchain")
                            .ok_or(Error::Invalid)?,
                    )?,
                    h.get::<_, i32>("checker_time_limit_ms") as u64,
                    h.get::<_, i32>("checker_memory_limit_mb") as u64,
                    as_wire(json!(h.get::<_, Option<String>>("checker_score_unit")))?,
                )))
            };
            let job_wall_time_us = checker.as_ref().map_or(config.job_wall_time_us, |checker| {
                config.job_wall_time_us.max(
                    config.compile_limits.wall_time_us
                        + checker.compile_limits.wall_time_us
                        + cases.len() as u64
                            * (config.run_limits.wall_time_us + checker.run_limits.wall_time_us),
                )
            });
            JobManifest::V2(v2::JobManifest {
                judge_mode,
                checker,
                oi_scoring: judge_mode != v2::JudgeMode::Standard && h.get::<_, bool>("oi_scoring"),
                judge_case_mode: if is_self_test {
                    v2::JudgeCaseMode::All
                } else {
                    as_wire(json!(h.get::<_, String>("judge_case_mode")))?
                },
                user_extra_files: as_wire(h.get("user_extra_files"))?,
                judge_extra_files: if standalone {
                    Default::default()
                } else {
                    as_wire(h.get("judge_extra_files"))?
                },
                schema_version: v2::SchemaVersion,
                kind: ManifestKind::Value,
                self_test: is_self_test,
                io_mode: as_wire(json!(h.get::<_, String>("io_mode")))?,
                input_file: h.get("input_file"),
                output_file: h.get("output_file"),
                evaluation_id: identifier(eid),
                submission_id: identifier(sid),
                problem_version_id: identifier(vid),
                language,
                source,
                cases,
                comparison: Comparison::Value,
                toolchain: config.toolchain,
                compile_limits: config.compile_limits,
                run_limits: config.run_limits,
                job_wall_time_us,
            })
        } else {
            return Err(Error::Invalid);
        };
        // Canonicalization runs the selected generation's full semantic validators.
        m.canonical_bytes().map_err(invalid)?;
        Ok(m)
    }
    pub async fn claim_legacy(
        &self,
        worker: Identifier,
        notice: Option<Identifier>,
        policy: &NodeAdmission,
    ) -> Result<Option<LeaseGrant>> {
        policy.validate().map_err(invalid)?;
        let capacity = self.worker_capacities.get(&worker).ok_or(Error::Rejected)?;
        let mut session = self.database.session().await?;
        let t = session.client.transaction().await?;
        dispatch_mode(&t, false).await?;
        if let Some(eid) = notice {
            let row = t.query_opt(
                "SELECT *,not_before<=clock_timestamp() due FROM evaluations WHERE id=$1 FOR UPDATE",
                &[&eid.as_uuid()],
            ).await?;
            if !row.is_some_and(|row| {
                row.get::<_, String>("state") == "queued" && row.get::<_, bool>("due")
            }) {
                return Ok(None);
            }
        }
        let grant = self
            .dispatch(&t, worker, policy, capacity, None, notice)
            .await?;
        t.commit().await?;
        log_claim(&grant);
        Ok(grant)
    }

    pub async fn authenticate_node(
        &self,
        node_id: Identifier,
        digest: &str,
        epoch: Option<i64>,
    ) -> Result<bool> {
        let session = self.database.session().await?;
        let node = session.client.query_opt(
            "SELECT COALESCE(status='online' AND last_heartbeat_at >
                 clock_timestamp()-interval '15 seconds' AND capabilities->'ready' = 'true'::jsonb,false)
             FROM judge_nodes n WHERE node_id=$1 AND token_hash=$2 AND deleted_at IS NULL
             AND ((control_version=1 AND $3::bigint IS NULL) OR
              (control_version=2 AND session_epoch=$3 AND EXISTS(
                SELECT FROM judge_node_sessions s WHERE s.node_id=n.node_id
                AND s.epoch=$3 AND s.invalidated_at IS NULL)))",
            &[&node_id.as_uuid(), &digest,&epoch],
        ).await?;
        Ok(node.ok_or(Error::Rejected)?.get(0))
    }

    pub async fn has_ready_node(&self, legacy_ready: bool) -> Result<bool> {
        let session = self.database.session().await?;
        let ready: bool = session
            .client
            .query_one(
                "SELECT CASE WHEN mode='dynamic' THEN EXISTS (
                   SELECT FROM judge_router_capacity WHERE ready_slots>0
                ) ELSE $1 OR EXISTS(
                SELECT 1 FROM judge_nodes
                WHERE control_version=1 AND status='online'
                  AND last_heartbeat_at > clock_timestamp() - interval '15 seconds'
                  AND capabilities->'ready' = 'true'::jsonb
                  AND deleted_at IS NULL
            ) END FROM judge_router",
                &[&legacy_ready],
            )
            .await?
            .get(0);
        Ok(ready)
    }

    pub async fn claim_next(
        &self,
        node_id: Identifier,
        digest: &str,
        policy: &NodeAdmission,
    ) -> Result<Option<LeaseGrant>> {
        policy.validate().map_err(invalid)?;
        let mut session = self.database.session().await?;
        let t = session.client.transaction().await?;
        dispatch_mode(&t, false).await?;
        let node = t
            .query_opt(
                "SELECT *, last_heartbeat_at > clock_timestamp() - interval '15 seconds' AS fresh
             FROM judge_nodes WHERE node_id=$1 AND token_hash=$2 AND control_version=1 AND deleted_at IS NULL FOR UPDATE",
                &[&node_id.as_uuid(), &digest],
            )
            .await?
            .ok_or(Error::Rejected)?;
        if !node_accepts_claim(
            &node.get::<_, String>("status"),
            node.get::<_, Option<bool>>("fresh"),
        ) {
            return Ok(None);
        }
        let capabilities: Value = node.get("capabilities");
        if capabilities["ready"].as_bool() != Some(true) {
            return Ok(None);
        }
        let slots = node.get::<_, i32>("max_concurrency") as u32;
        let worker_slots = capabilities["worker_slots"]
            .as_u64()
            .unwrap_or(1)
            .clamp(1, 64) as u32;
        let capacity = WorkerCapacity {
            slots: slots.min(worker_slots),
            task_cpu_millicores: 1000,
            resource_budget: None,
        };
        let mut route = json!({
            "languages": node.get::<_, Value>("supported_languages"),
            "spj": node.get::<_, bool>("supports_spj"),
            "interactive": node.get::<_, bool>("supports_interactive"),
            "file_io": capabilities["file_io"].as_bool().unwrap_or(false),
            "tags": capabilities["tags"],
        });
        if let Some(versions) = capabilities.get("manifest_versions") {
            route["manifest_versions"] = versions.clone();
        }
        let grant = self
            .dispatch(&t, node_id, policy, &capacity, Some(route), None)
            .await?;
        t.commit().await?;
        log_claim(&grant);
        Ok(grant)
    }

    async fn dispatch(
        &self,
        t: &Transaction<'_>,
        worker: Identifier,
        policy: &NodeAdmission,
        capacity: &WorkerCapacity,
        route: Option<Value>,
        requested: Option<Identifier>,
    ) -> Result<Option<LeaseGrant>> {
        let managed = route.is_some();
        let active: i64 = t.query_one(
            "SELECT count(*) FROM evaluations WHERE state IN ('claimed','compiling','running','cancelling')",
            &[],
        ).await?.get(0);
        if active >= i64::from(self.admission.max_concurrent_jobs()) {
            return if managed { Ok(None) } else { Err(Error::Busy) };
        }
        let evaluations = crate::scheduling::candidates(
            t,
            &route.unwrap_or_else(|| json!({})),
            i64::from(self.admission.max_concurrent_jobs()),
            capacity.slots,
            worker.as_uuid(),
            self.max_attempts().min(policy.max_retries() + 1) as i32,
            requested.map(|id| id.as_uuid()),
        )
        .await?;
        for evaluation in &evaluations {
            let candidate = match self.manifest(t, evaluation).await {
                Ok(manifest) => manifest,
                Err(Error::Invalid) => continue,
                Err(error) => return Err(error),
            };
            let number = evaluation.get::<_, i32>("attempts_count") + 1;
            if policy.admit(&candidate, number as u32).is_err()
                || self.admission.admit(&candidate, number as u32).is_err()
            {
                continue;
            }
            match self
                .claim_locked(t, evaluation, worker, capacity, &candidate, managed)
                .await
            {
                Ok(grant) => {
                    crate::scheduling::record_dispatch(t, evaluation.get("priority")).await?;
                    return Ok(Some(grant));
                }
                Err(Error::Invalid) => continue,
                Err(error) => return Err(error),
            }
        }
        Ok(None)
    }

    async fn claim_locked(
        &self,
        t: &Transaction<'_>,
        e: &Row,
        worker: Identifier,
        capacity: &WorkerCapacity,
        m: &JobManifest,
        managed: bool,
    ) -> Result<LeaseGrant> {
        // Expiry/revocation is not a cleanup proof. Keep the reservation until
        // an accepted report proves cleanup, including while cancelling.
        let rows = t.query(
            "SELECT manifest FROM judge_attempts WHERE worker_id=$1 AND cleanup_complete IS DISTINCT FROM true",
            &[&worker.as_uuid()],
        ).await?;
        let reservations = rows
            .into_iter()
            .map(|row| {
                let manifest: JobManifest = as_wire(row.get("manifest"))?;
                Ok(ResourceBudget::for_manifest(
                    &manifest,
                    capacity.task_cpu_millicores,
                ))
            })
            .collect::<Result<Vec<_>>>()?;
        if let Err(reason) = capacity.admit(
            ResourceBudget::for_manifest(m, capacity.task_cpu_millicores),
            &reservations,
        ) {
            eprintln!(
                "worker admission refused: worker={} reason={reason:?}",
                worker.as_uuid()
            );
            return Err(match reason {
                AdmissionRefusal::JobExceedsBudget => Error::Invalid,
                _ => Error::Busy,
            });
        }

        self.grant(t, e, worker, m, managed, None).await
    }

    async fn grant(
        &self,
        t: &Transaction<'_>,
        e: &Row,
        worker: Identifier,
        m: &JobManifest,
        managed: bool,
        reservation: Option<Reservation>,
    ) -> Result<LeaseGrant> {
        let eid = identifier(e.get("id"));
        let node_id = managed.then(|| worker.as_uuid());
        let number = e.get::<_, i32>("attempts_count") + 1;
        let attempt = Uuid::new_v4();
        let token = secret();
        let fence = e
            .get::<_, i64>("fencing_version")
            .checked_add(1)
            .ok_or(Error::Invalid)?;
        let digest = hash(&m.canonical_bytes().map_err(invalid)?);
        let epoch = self.measurement_epochs.get(&worker).map(|e| e.as_str());
        let lease_seconds = if node_id.is_some() {
            self.lease_seconds.max(30)
        } else {
            self.lease_seconds
        };
        let r = reservation.as_ref();
        let row = t
            .query_one(
                "INSERT INTO judge_attempts(
            id,evaluation_id,worker_id,number,fencing_version,lease_token_hash,expires_at,
            manifest,manifest_digest,measurement_epoch,node_id,session_epoch,slot_index,
            claim_request_id,capability_digest,policy_revision,reserved_helpers,
            reserved_cpu_millicores,reserved_memory_bytes,route_class,granted_at)
            VALUES($1,$2,$3,$4,$5,$6,clock_timestamp()+$7::bigint*interval '1 second',
                $8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,CASE WHEN $20::text IS NOT NULL THEN clock_timestamp() END)
            RETURNING floor(extract(epoch from expires_at)*1000)::bigint",
                &[
                    &attempt,
                    &eid.as_uuid(),
                    &worker.as_uuid(),
                    &number,
                    &fence,
                    &hash(token.as_bytes()),
                    &i64::from(lease_seconds),
                    &as_value(m)?,
                    &digest,
                    &epoch,
                    &node_id,
                    &r.map(|v| v.epoch),
                    &r.map(|v| v.slot),
                    &r.map(|v| v.request),
                    &r.map(|v| &v.digest),
                    &r.map(|v| v.revision),
                    &r.map(|v| v.helpers),
                    &r.map(|v| v.cpu),
                    &r.map(|v| v.memory),
                    &r.map(|_| router::task_class(m)),
                ],
            )
            .await?;
        t.execute("UPDATE evaluations SET state='claimed',current_attempt_id=$2,attempts_count=$3,fencing_version=$4,updated_at=clock_timestamp() WHERE id=$1",&[&eid.as_uuid(),&attempt,&number,&fence]).await?;
        let binding = LeaseBinding {
            evaluation_id: eid,
            attempt_id: identifier(attempt),
            worker_id: worker,
            fencing_version: fence as u64,
        };
        let grant = LeaseGrant::for_manifest(
            m,
            binding.clone(),
            serde_json::from_value(json!(token)).map_err(invalid)?,
            number as u32,
            row.get::<_, i64>(0) as u64,
            digest.try_into().map_err(invalid)?,
        );
        Ok(grant)
    }
    async fn bound(
        &self,
        t: &Transaction<'_>,
        b: &LeaseBinding,
        token: Option<&str>,
        auth: Option<&Session>,
    ) -> Result<Row> {
        b.validate().map_err(invalid)?;
        if let Some(session) = auth {
            session.lock(t, b.worker_id).await?;
        }
        let row=t.query_opt("SELECT e.*,a.worker_id,a.node_id,a.session_epoch,a.fencing_version attempt_fence,a.expires_at>clock_timestamp() live,a.revoked_at,a.lease_token_hash,a.manifest,a.manifest_digest,a.ack_at,a.sequence,a.stage,a.case_index,a.report_digest,a.cleanup_complete FROM evaluations e JOIN judge_attempts a ON a.id=e.current_attempt_id AND a.evaluation_id=e.id WHERE e.id=$1 AND a.id=$2 FOR UPDATE OF e,a",&[&b.evaluation_id.as_uuid(),&b.attempt_id.as_uuid()]).await?.ok_or(Error::Rejected)?;
        if row.get::<_, Uuid>("worker_id") != b.worker_id.as_uuid()
            || row.get::<_, i64>("fencing_version") as u64 != b.fencing_version
            || row.get::<_, i64>("attempt_fence") as u64 != b.fencing_version
            || (token.is_some()
                && row.get::<_, Option<i64>>("session_epoch") != auth.map(|s| s.epoch))
            || token.is_some_and(|s| hash(s.as_bytes()) != row.get::<_, String>("lease_token_hash"))
        {
            return Err(Error::Rejected);
        }
        Ok(row)
    }
    fn live(row: &Row) -> Result<()> {
        if !row.get::<_, bool>("live")
            || row
                .get::<_, Option<std::time::SystemTime>>("revoked_at")
                .is_some()
            || row
                .get::<_, Option<std::time::SystemTime>>("cancel_requested_at")
                .is_some()
            || !matches!(
                row.get::<_, String>("state").as_str(),
                "claimed" | "compiling" | "running"
            )
        {
            Err(Error::Rejected)
        } else {
            Ok(())
        }
    }
    // Preparation failed after the initial renew. Revoke execution authority
    // now, but only stopped() may release the reservation or schedule a retry.
    pub async fn abandon(&self, request: &RouterAbandon, token: &str, auth: Session) -> Result<()> {
        let b = &request.binding;
        let mut db = self.database.session().await?;
        let t = db.client.transaction().await?;
        let e = self.bound(&t, b, Some(token), Some(&auth)).await?;
        let code = match request.reason {
            AbandonReason::ManifestUnavailable => "artifact_unavailable",
            AbandonReason::AdmissionRejected => "control_plane_unavailable",
        };
        if e.get::<_, Option<std::time::SystemTime>>("ack_at")
            .is_none()
            || e.get::<_, i64>("sequence") != 0
            || e.get::<_, Option<String>>("stage").is_some()
        {
            return Err(Error::Rejected);
        }
        let state = e.get::<_, String>("state");
        if state == "cancelling"
            && e.get::<_, Option<String>>("failure_code").as_deref() == Some(code)
        {
            return Ok(());
        }
        Self::live(&e)?;
        if state != "claimed" {
            return Err(Error::Rejected);
        }
        let attempt = b.attempt_id.as_uuid();
        if t.execute(
            "UPDATE judge_attempts SET revoked_at=clock_timestamp()
             WHERE id=$1 AND expires_at>clock_timestamp() AND revoked_at IS NULL",
            &[&attempt],
        )
        .await?
            != 1
        {
            return Err(Error::Rejected);
        }
        t.execute(
            "UPDATE evaluations SET state='cancelling',failure_code=$2,updated_at=clock_timestamp()
             WHERE id=$1",
            &[&b.evaluation_id.as_uuid(), &code],
        )
        .await?;
        health::settle(&t, attempt, "shared").await?;
        t.commit().await?;
        log_attempt_transition(b, "abandon", "cancelling", 0, None, None);
        Ok(())
    }

    pub async fn renew(&self, b: &LeaseBinding, token: &str, auth: Option<Session>) -> Result<u64> {
        let mut s = self.database.session().await?;
        let t = s.client.transaction().await?;
        let e = self.bound(&t, b, Some(token), auth.as_ref()).await?;
        Self::live(&e)?;
        let lease_seconds = if e.get::<_, Option<Uuid>>("node_id").is_some() {
            self.lease_seconds.max(30)
        } else {
            self.lease_seconds
        };
        let row=t.query_one("UPDATE judge_attempts SET ack_at=coalesce(ack_at,clock_timestamp()),last_renew_at=clock_timestamp(),expires_at=clock_timestamp()+$2::bigint*interval '1 second' WHERE id=$1 RETURNING floor(extract(epoch from expires_at)*1000)::bigint",&[&b.attempt_id.as_uuid(),&i64::from(lease_seconds)]).await?;
        let time = row.get::<_, i64>(0) as u64;
        t.commit().await?;
        Ok(time)
    }
    pub async fn progress(
        &self,
        b: &LeaseBinding,
        token: &str,
        auth: Option<Session>,
    ) -> Result<Value> {
        let mut s = self.database.session().await?;
        let t = s.client.transaction().await?;
        let e = self.bound(&t, b, Some(token), auth.as_ref()).await?;
        Self::live(&e)?;
        Ok(
            json!({"state":e.get::<_,String>("state"),"sequence":e.get::<_,i64>("sequence"),"stage":e.get::<_,Option<String>>("stage"),"case_index":e.get::<_,Option<i32>>("case_index")}),
        )
    }
    pub async fn stage(
        &self,
        report: &StageReport,
        token: &str,
        auth: Option<Session>,
    ) -> Result<()> {
        let fields = report.fields();
        let b = fields.binding;
        let mut s = self.database.session().await?;
        let t = s.client.transaction().await?;
        let e = self.bound(&t, b, Some(token), auth.as_ref()).await?;
        Self::live(&e)?;
        let m: JobManifest = as_wire(e.get("manifest"))?;
        report.validate_for_manifest(&m).map_err(invalid)?;
        let stage = match fields.stage {
            Stage::Compiling => "compiling",
            Stage::Running => "running",
        };
        let index = fields.case_index.map(i32::from);
        let sequence = e.get::<_, i64>("sequence");
        let old_stage = e.get::<_, Option<String>>("stage");
        let old_index = e.get::<_, Option<i32>>("case_index");
        if fields.sequence as i64 == sequence
            && old_stage.as_deref() == Some(stage)
            && old_index == index
        {
            return Ok(());
        }
        if fields.sequence as i64 != sequence.checked_add(1).ok_or(Error::Invalid)?
            || match fields.stage {
                Stage::Compiling => e.get::<_, String>("state") != "claimed" || old_stage.is_some(),
                Stage::Running => {
                    !matches!(
                        e.get::<_, String>("state").as_str(),
                        "compiling" | "running"
                    ) || index != Some(old_index.map_or(0, |v| v + 1))
                }
            }
        {
            return Err(Error::Rejected);
        }
        if index.is_some_and(|i| i as usize >= m.cases().len()) {
            return Err(Error::Rejected);
        }
        t.execute(
            "UPDATE judge_attempts SET sequence=$2,stage=$3,case_index=$4,first_stage_at=coalesce(first_stage_at,clock_timestamp()) WHERE id=$1",
            &[
                &b.attempt_id.as_uuid(),
                &(fields.sequence as i64),
                &stage,
                &index,
            ],
        )
        .await?;
        t.execute(
            "UPDATE evaluations SET state=$2,updated_at=clock_timestamp() WHERE id=$1",
            &[&b.evaluation_id.as_uuid(), &stage],
        )
        .await?;
        t.commit().await?;
        log_attempt_transition(b, "stage", stage, fields.sequence, index, None);
        Ok(())
    }
    fn max_attempts(&self) -> u32 {
        (self.admission.max_retries() + 1).min(4)
    }

    fn retry_delay(&self, e: &Row, failure: Option<&str>) -> Option<i64> {
        let attempts = e.get::<_, i32>("attempts_count");
        let maximum = e
            .get::<_, i32>("max_attempts")
            .min(self.max_attempts() as i32);
        (attempts < maximum
            && failure.is_some_and(|code| kf_contracts::state::RETRYABLE_FAILURES.contains(&code)))
        .then(|| 2_i64.pow(attempts as u32))
    }

    async fn schedule_retry(t: &Transaction<'_>, evaluation: Uuid, attempt: Uuid) -> Result<()> {
        t.execute(
            "UPDATE judge_attempts SET retry_scheduled_at=clock_timestamp() WHERE id=$1",
            &[&attempt],
        )
        .await?;
        t.execute(
            "UPDATE outbox o SET delivered_at=NULL,next_attempt_at=e.not_before,
             lock_owner=NULL,locked_until=NULL
             FROM evaluations e WHERE e.id=$1 AND o.evaluation_id=e.id",
            &[&evaluation],
        )
        .await?;
        Ok(())
    }

    async fn finish(
        &self,
        t: &Transaction<'_>,
        e: &Row,
        b: &LeaseBinding,
        verdict: &str,
        failure: Option<&str>,
        clean: bool,
    ) -> Result<&'static str> {
        let cancelled = e
            .get::<_, Option<std::time::SystemTime>>("cancel_requested_at")
            .is_some();
        let delay = if cancelled || !clean || verdict != "system_error" {
            None
        } else {
            self.retry_delay(e, failure)
        };
        let (state, v, code) = if !clean {
            ("cancelling", "system_error", Some("cleanup_failed"))
        } else if cancelled {
            ("cancelled", "cancelled", None)
        } else if delay.is_some() {
            ("queued", verdict, failure)
        } else if verdict == "cancelled" {
            ("cancelled", verdict, None)
        } else if verdict == "system_error" {
            ("failed", verdict, failure)
        } else {
            ("finished", verdict, None)
        };
        let evaluation = b.evaluation_id.as_uuid();
        let attempt = b.attempt_id.as_uuid();
        t.execute("UPDATE judge_attempts SET cleanup_complete=$2,revoked_at=coalesce(revoked_at,clock_timestamp()) WHERE id=$1",&[&attempt,&clean]).await?;
        t.execute(
            "UPDATE evaluations SET state=$2,verdict=$3,failure_code=$4,
             not_before=clock_timestamp()+COALESCE($5::bigint,0)*interval '1 second',
             dead_lettered_at=CASE WHEN $2::varchar='failed' THEN clock_timestamp() ELSE NULL END,
             updated_at=clock_timestamp() WHERE id=$1",
            &[&evaluation, &state, &v, &code, &delay],
        )
        .await?;
        if e.get::<_, Option<i64>>("session_epoch").is_some() {
            let outcome = match (cancelled, clean, verdict, failure) {
                (true, ..) => "neutral",
                (_, false, ..) => "cleanup_failed",
                (_, _, "system_error", Some("sandbox_unavailable")) => "sandbox_unavailable",
                (
                    _,
                    _,
                    "system_error",
                    Some("artifact_unavailable" | "control_plane_unavailable"),
                ) => "shared",
                (_, _, "system_error" | "cancelled", _) => "neutral",
                _ => "clean",
            };
            health::settle(t, attempt, outcome).await?;
        }
        if delay.is_some() {
            t.execute("UPDATE evaluations SET verdict=NULL,failure_code=NULL,final_report=NULL,final_report_digest=NULL WHERE id=$1",&[&evaluation]).await?;
            Self::schedule_retry(t, evaluation, attempt).await?;
        }
        Ok(state)
    }
    pub async fn report(
        &self,
        r: &JudgementReport,
        token: &str,
        auth: Option<Session>,
    ) -> Result<()> {
        let fields = r.fields();
        let b = fields.binding;
        let mut s = self.database.session().await?;
        let t = s.client.transaction().await?;
        let e = self.bound(&t, b, Some(token), auth.as_ref()).await?;
        let value = as_value(r)?;
        let digest = hash(&serde_json::to_vec(&value).map_err(invalid)?);
        if let Some(old) = e.get::<_, Option<String>>("report_digest") {
            if old == digest {
                return Ok(());
            } else {
                return Err(Error::Rejected);
            }
        }
        Self::live(&e)?;
        let m: JobManifest = as_wire(e.get("manifest"))?;
        let md: Digest = e
            .get::<_, String>("manifest_digest")
            .try_into()
            .map_err(invalid)?;
        r.validate_for_manifest(&m, &md).map_err(invalid)?;
        r.validate_program_budget(&m).map_err(invalid)?;
        if !matches!(fields.verdict, Verdict::SystemError | Verdict::Cancelled)
            && (e.get::<_, String>("state") == "claimed"
                || (fields.compilation_status == CompilationStatus::Succeeded
                    && e.get::<_, String>("state") != "running"))
        {
            return Err(Error::Rejected);
        }
        if !fields.cases.is_empty() {
            let index = e
                .get::<_, Option<i32>>("case_index")
                .ok_or(Error::Rejected)? as usize;
            if fields.cases.len() > index + 1
                || (!matches!(fields.verdict, Verdict::SystemError | Verdict::Cancelled)
                    && fields.cases.len() != index + 1)
            {
                return Err(Error::Rejected);
            }
        }
        let vid = m.problem_version_id().as_uuid();
        for (position, c) in fields.cases.iter().enumerate().filter(|_| !m.self_test()) {
            let verdict = serde_json::to_value(c.verdict).map_err(invalid)?;
            // Avoid float8 -> numeric rounding. Use the same decimal token as the report.
            let ratio = c.score_ratio.map(|score| json!(score).to_string());
            t.execute(
                "INSERT INTO case_results(attempt_id,case_id,evaluation_id,problem_version_id,
                 position,verdict,cpu_time_us,memory_peak_bytes,checker_message,partial_score_ratio)
                 VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::text::numeric)",
                &[
                    &b.attempt_id.as_uuid(),
                    &c.case_id.as_uuid(),
                    &b.evaluation_id.as_uuid(),
                    &vid,
                    &(position as i32),
                    &verdict.as_str().ok_or(Error::Invalid)?,
                    &c.cpu_time_us.map(|v| v as i64),
                    &c.memory_peak_bytes.map(|v| v as i64),
                    &c.checker_message,
                    &ratio,
                ],
            )
            .await?;
        }
        t.execute(
            "UPDATE judge_attempts SET report=$2,report_digest=$3 WHERE id=$1",
            &[&b.attempt_id.as_uuid(), &value, &digest],
        )
        .await?;
        t.execute(
            "UPDATE evaluations SET final_report=$2,final_report_digest=$3 WHERE id=$1",
            &[&b.evaluation_id.as_uuid(), &value, &digest],
        )
        .await?;
        let verdict = serde_json::to_value(fields.verdict).map_err(invalid)?;
        let code = serde_json::to_value(fields.failure_code).map_err(invalid)?;
        let state = self
            .finish(
                &t,
                &e,
                b,
                verdict.as_str().ok_or(Error::Invalid)?,
                code.as_str(),
                fields.cleanup_complete,
            )
            .await?;
        if matches!(state, "finished" | "failed" | "cancelled")
            && let JobManifest::V2(manifest) = &m
            && manifest.self_test
            && manifest.judge_mode == v2::JudgeMode::Interactive
            && let JudgementReport::V2(report) = r
            && let Some(output) = &report.self_test_output
        {
            let transcript = output
                .interaction_transcript
                .as_ref()
                .map(as_value)
                .transpose()?;
            t.execute(
                "UPDATE self_tests SET interaction_transcript=$2,transcript_truncated=$3 WHERE id=$1",
                &[&manifest.submission_id.as_uuid(), &transcript, &output.transcript_truncated],
            )
            .await?;
        }
        crate::performance::record(&t, &m, r, &digest).await?;
        t.commit().await?;
        log_attempt_transition(
            b,
            "report",
            state,
            e.get::<_, i64>("sequence") as u64,
            e.get("case_index"),
            Some(fields.cleanup_complete),
        );
        Ok(())
    }
    pub async fn backfill_performance(&self, evaluation: Identifier) -> Result<u64> {
        let mut s = self.database.session().await?;
        let t = s.client.transaction().await?;
        let row = t
            .query_opt(
                "SELECT final_report FROM evaluations WHERE id=$1 AND self_test_id IS NULL FOR UPDATE",
                &[&evaluation.as_uuid()],
            )
            .await?
            .ok_or(Error::Rejected)?;
        let value: Value = row.get::<_, Option<Value>>(0).ok_or(Error::Rejected)?;
        let report: JudgementReport = as_wire(value.clone())?;
        let b = report.fields().binding;
        if b.evaluation_id != evaluation {
            return Err(Error::Rejected);
        }
        let e = self.bound(&t, b, None, None).await?;
        let manifest: JobManifest = as_wire(e.get("manifest"))?;
        let manifest_digest: Digest = e
            .get::<_, String>("manifest_digest")
            .try_into()
            .map_err(invalid)?;
        report
            .validate_for_manifest(&manifest, &manifest_digest)
            .map_err(invalid)?;
        report.validate_program_budget(&manifest).map_err(invalid)?;
        let digest = hash(&serde_json::to_vec(&as_value(&report)?).map_err(invalid)?);
        if e.get::<_, Option<String>>("final_report_digest").as_deref() != Some(&digest)
            || e.get::<_, Option<String>>("report_digest").as_deref() != Some(&digest)
        {
            return Err(Error::Rejected);
        }
        let count = crate::performance::record(&t, &manifest, &report, &digest).await?;
        t.commit().await?;
        Ok(count)
    }
    pub async fn cancel(&self, eid: Identifier) -> Result<()> {
        let mut s = self.database.session().await?;
        let t = s.client.transaction().await?;
        let e = t
            .query_opt(
                "SELECT state,current_attempt_id FROM evaluations WHERE id=$1 FOR UPDATE",
                &[&eid.as_uuid()],
            )
            .await?
            .ok_or(Error::Rejected)?;
        let state = e.get::<_, String>("state");
        if state == "queued" {
            t.execute("UPDATE evaluations SET state='cancelled',verdict='cancelled',failure_code=NULL,final_report=NULL,final_report_digest=NULL,cancel_requested_at=clock_timestamp(),updated_at=clock_timestamp() WHERE id=$1",&[&eid.as_uuid()]).await?;
        } else if matches!(
            state.as_str(),
            "claimed" | "compiling" | "running" | "cancelling"
        ) {
            t.execute("UPDATE evaluations SET state='cancelling',cancel_requested_at=coalesce(cancel_requested_at,clock_timestamp()),updated_at=clock_timestamp() WHERE id=$1",&[&eid.as_uuid()]).await?;
            t.execute("UPDATE judge_attempts SET revoked_at=coalesce(revoked_at,clock_timestamp()) WHERE id=$1",&[&e.get::<_,Option<Uuid>>("current_attempt_id")]).await?;
        }
        t.commit().await?;
        Ok(())
    }
    pub async fn stopped(&self, r: &StoppedReport, auth: Option<Session>) -> Result<()> {
        let b = r.binding();
        let mut s = self.database.session().await?;
        let t = s.client.transaction().await?;
        if let Some(session) = &auth {
            session.lock(&t, b.worker_id).await?;
        }
        let dynamic: bool = t
            .query_one(
                "SELECT session_epoch IS NOT NULL FROM judge_attempts WHERE id=$1",
                &[&b.attempt_id.as_uuid()],
            )
            .await?
            .get(0);
        if dynamic && auth.is_none() {
            return Err(Error::Rejected);
        }
        if let Some(interrupted) = t
            .query_opt(
                "SELECT manifest,fencing_version,worker_id FROM judge_attempts
             WHERE id=$1 AND evaluation_id=$2 AND interrupted_at IS NOT NULL FOR UPDATE",
                &[&b.attempt_id.as_uuid(), &b.evaluation_id.as_uuid()],
            )
            .await?
        {
            if interrupted.get::<_, Uuid>("worker_id") != b.worker_id.as_uuid()
                || interrupted.get::<_, i64>("fencing_version") as u64 != b.fencing_version
                || !r.cleanup_complete()
            {
                return Err(Error::Rejected);
            }
            let manifest: JobManifest = as_wire(interrupted.get("manifest"))?;
            r.validate_for_manifest(&manifest).map_err(invalid)?;
            t.execute(
                "UPDATE judge_attempts SET cleanup_complete=true WHERE id=$1",
                &[&b.attempt_id.as_uuid()],
            )
            .await?;
            t.commit().await?;
            return Ok(());
        }
        let e = self.bound(&t, b, None, None).await?;
        let m: JobManifest = as_wire(e.get("manifest"))?;
        r.validate_for_manifest(&m).map_err(invalid)?;
        if e.get::<_, String>("state") != "cancelling" {
            if r.cleanup_complete() && e.get::<_, Option<bool>>("cleanup_complete") == Some(true) {
                return Ok(());
            }
            return Err(Error::Rejected);
        }
        if e.get::<_, Option<std::time::SystemTime>>("revoked_at")
            .is_none()
        {
            return Err(Error::Rejected);
        }
        let code = e.get::<_, Option<String>>("failure_code");
        let state = self
            .finish(
                &t,
                &e,
                b,
                "system_error",
                Some(code.as_deref().unwrap_or("lease_lost")),
                r.cleanup_complete(),
            )
            .await?;
        t.commit().await?;
        log_attempt_transition(
            b,
            "stopped",
            state,
            e.get::<_, i64>("sequence") as u64,
            e.get("case_index"),
            Some(r.cleanup_complete()),
        );
        Ok(())
    }
    pub async fn pending_stops(&self, worker: Identifier) -> Result<Value> {
        let s = self.database.session().await?;
        let rows=s.client.query("SELECT e.id,a.id attempt_id,a.fencing_version,jsonb_array_length(a.manifest->'cases') case_count,(a.manifest->>'schema_version')::int schema_version FROM judge_attempts a JOIN evaluations e ON e.id=a.evaluation_id
            WHERE a.worker_id=$1 AND ((e.current_attempt_id=a.id AND e.state='cancelling')
              OR (a.interrupted_at IS NOT NULL AND a.cleanup_complete IS DISTINCT FROM true))
            ORDER BY e.updated_at,e.id LIMIT 16",&[&worker.as_uuid()]).await?;
        let entries = rows.iter().map(|r| {
            let mut entry=json!({"binding":LeaseBinding{evaluation_id:identifier(r.get("id")),attempt_id:identifier(r.get("attempt_id")),worker_id:worker,fencing_version:r.get::<_,i64>("fencing_version")as u64},"case_count":r.get::<_,i32>("case_count")});
            match r.get::<_,i32>("schema_version") {
                // Preserve the old pending-stop response and all v1 report bytes.
                1 => {},
                2 => entry["schema_version"] = json!(2),
                _ => return Err(Error::Invalid),
            }
            Ok(entry)
        }).collect::<Result<Vec<_>>>()?;
        Ok(Value::Array(entries))
    }
    pub async fn recover(&self) -> Result<u64> {
        let mut s = self.database.session().await?;
        let t = s.client.transaction().await?;
        self.expire_nodes(&t).await?;
        let interrupted = self.recover_nodes(&t).await?;
        let rows=t.query("SELECT e.id,e.current_attempt_id FROM evaluations e JOIN judge_attempts a ON a.id=e.current_attempt_id WHERE e.state IN ('claimed','compiling','running') AND (a.expires_at<=clock_timestamp() OR a.revoked_at IS NOT NULL) ORDER BY a.expires_at,e.id FOR UPDATE OF e SKIP LOCKED LIMIT 16",&[]).await?;
        for r in &rows {
            t.execute("UPDATE evaluations SET state='cancelling',failure_code='lease_lost',updated_at=clock_timestamp() WHERE id=$1",&[&r.get::<_,Uuid>("id")]).await?;
            t.execute("UPDATE judge_attempts SET revoked_at=coalesce(revoked_at,clock_timestamp()) WHERE id=$1",&[&r.get::<_,Uuid>("current_attempt_id")]).await?;
            health::settle(&t, r.get("current_attempt_id"), "expired").await?;
        }
        // Re-notify queued rows if an earlier delivery was acknowledged without a claim.
        // This is periodic bounded compensation, never execution authority or a busy loop.
        let queued=t.query("SELECT e.id FROM evaluations e JOIN outbox o ON o.evaluation_id=e.id WHERE e.state='queued' AND e.not_before<=clock_timestamp() AND o.delivered_at<clock_timestamp()-interval '30 seconds' ORDER BY e.not_before,e.id FOR UPDATE OF e SKIP LOCKED LIMIT 16",&[]).await?;
        for r in &queued {
            t.execute("UPDATE outbox SET delivered_at=NULL,next_attempt_at=clock_timestamp() WHERE evaluation_id=$1",&[&r.get::<_,Uuid>("id")]).await?;
        }
        let count = interrupted + (rows.len() + queued.len()) as u64;
        t.commit().await?;
        Ok(count)
    }
    async fn expire_nodes(&self, t: &Transaction<'_>) -> Result<()> {
        t.execute(
            "UPDATE judge_nodes SET status='offline',active_jobs=0,updated_at=clock_timestamp()
             WHERE status IN ('online','draining')
               AND last_heartbeat_at <= clock_timestamp()-interval '15 seconds'",
            &[],
        )
        .await?;
        Ok(())
    }

    async fn recover_nodes(&self, t: &Transaction<'_>) -> Result<u64> {
        let rows = t.query(
            "SELECT e.id,e.current_attempt_id,e.attempts_count,e.max_attempts,e.cancel_requested_at
             FROM evaluations e JOIN judge_attempts a ON a.id=e.current_attempt_id
             JOIN judge_nodes n ON n.node_id=a.node_id
             WHERE e.state IN ('claimed','compiling','running','cancelling')
               AND a.expires_at<=clock_timestamp() AND (n.last_heartbeat_at IS NULL OR
                 n.last_heartbeat_at<=clock_timestamp()-interval '15 seconds' OR
                 (a.session_epoch IS NOT NULL AND (a.session_epoch<>n.session_epoch OR NOT EXISTS(
                    SELECT FROM judge_node_sessions s WHERE s.node_id=n.node_id AND
                      s.epoch=a.session_epoch AND s.invalidated_at IS NULL))))
             ORDER BY a.expires_at,e.id LIMIT 16 FOR UPDATE OF e SKIP LOCKED",
            &[],
        ).await?;
        for row in &rows {
            let id: Uuid = row.get("id");
            let attempt: Uuid = row.get("current_attempt_id");
            let cancelled = row
                .get::<_, Option<std::time::SystemTime>>("cancel_requested_at")
                .is_some();
            let delay = if cancelled {
                None
            } else {
                self.retry_delay(row, Some("lease_lost"))
            };
            let (state, verdict, failure) = if cancelled {
                ("cancelled", Some("cancelled"), None)
            } else if delay.is_some() {
                ("queued", None, None)
            } else {
                ("failed", Some("system_error"), Some("lease_lost"))
            };
            t.execute(
                "UPDATE judge_attempts SET revoked_at=COALESCE(revoked_at,clock_timestamp()),
                 interrupted_at=clock_timestamp() WHERE id=$1",
                &[&attempt],
            )
            .await?;
            health::settle(t, attempt, if cancelled { "neutral" } else { "expired" }).await?;
            // Clearing the current attempt fences every old write and artifact read.
            // The old node's local reservation remains until it proves cleanup.
            t.execute(
                "UPDATE evaluations SET state=$2,verdict=$3,failure_code=$4,
                 current_attempt_id=NULL,final_report=NULL,final_report_digest=NULL,
                 not_before=clock_timestamp()+COALESCE($5::bigint,0)*interval '1 second',
                 dead_lettered_at=CASE WHEN $2::varchar='failed' THEN clock_timestamp() ELSE NULL END,
                 updated_at=clock_timestamp() WHERE id=$1",
                &[&id, &state, &verdict, &failure, &delay],
            )
            .await?;
            if delay.is_some() {
                Self::schedule_retry(t, id, attempt).await?;
            }
        }
        Ok(rows.len() as u64)
    }
}

fn node_accepts_claim(status: &str, fresh: Option<bool>) -> bool {
    status == "online" && fresh == Some(true)
}
