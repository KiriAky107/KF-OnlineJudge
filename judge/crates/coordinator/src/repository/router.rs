//! Task-first selection. The dispatch lock serializes grants and changes of cluster mode.
//! Policy, registration and pulse writers serialize on the same node row.
use super::*;
mod queue;
mod score;
use kf_contracts::judge_control::{
    ClaimState, ControlVersion, RouterPull, RouterReconcile, RouterReconciled, WorkerCapabilities,
};
pub use queue::RouterChannel;
use queue::Waiter;
use std::time::{Duration, Instant};

pub struct Session {
    pub epoch: i64,
    pub digest: String,
}

impl Session {
    pub(super) async fn lock(&self, t: &Transaction<'_>, worker: Identifier) -> Result<Row> {
        t.query_opt(
            "SELECT n.session_epoch,n.policy_revision,n.trusted_tags,n.workload,n.allowed_languages,
                    s.instance_id,s.capability_digest,s.snapshot
             FROM judge_nodes n JOIN judge_node_sessions s
             ON s.node_id=n.node_id AND s.epoch=n.session_epoch
             WHERE n.node_id=$1 AND n.control_version=2 AND n.session_epoch=$2
               AND n.token_hash=$3 AND n.deleted_at IS NULL AND s.invalidated_at IS NULL
             FOR UPDATE OF n",
            &[&worker.as_uuid(), &self.epoch, &self.digest],
        )
        .await?
        .ok_or(Error::Rejected)
    }
}

pub(super) async fn dispatch_mode(t: &Transaction<'_>, dynamic: bool) -> Result<()> {
    t.execute("SELECT pg_advisory_xact_lock(1262907471,0)", &[])
        .await?;
    if t.query_one("SELECT mode='dynamic' FROM judge_router", &[])
        .await?
        .get::<_, bool>(0)
        != dynamic
    {
        return Err(Error::Rejected);
    }
    Ok(())
}

pub(super) struct Reservation {
    pub epoch: i64,
    pub slot: i32,
    pub request: Uuid,
    pub digest: String,
    pub revision: i64,
    pub helpers: i32,
    pub cpu: i64,
    pub memory: i64,
}

impl Reservation {
    fn fit(cap: &Row, epoch: i64, p: &RouterPull, m: &JobManifest) -> Option<Self> {
        let quota: i64 = cap.get("quota");
        let mut memory = ResourceBudget::for_manifest(m, quota as u64).memory_bytes;
        let mut helpers = 1;
        if let JobManifest::V2(job) = m
            && job.judge_mode == v2::JudgeMode::Interactive
        {
            if cap.get::<_, bool>("pair_busy") {
                return None;
            }
            helpers = 2;
            memory = memory.max(
                job.run_limits
                    .memory_bytes
                    .checked_add(job.checker.as_ref()?.run_limits.memory_bytes)?,
            );
        }
        let memory = i64::try_from(memory).ok()?;
        let cpu = quota.checked_mul(i64::from(helpers))?;
        if i64::from(helpers) > cap.get("free_helpers")
            || cpu > cap.get("free_cpu")
            || memory > cap.get("free_memory")
        {
            return None;
        }
        Some(Self {
            epoch,
            slot: p.slot_index as i32,
            request: p.claim_request_id.as_uuid(),
            digest: p.capability_digest.as_str().to_owned(),
            revision: p.applied_policy_revision as i64,
            helpers,
            cpu,
            memory,
        })
    }
}

impl Repository {
    pub async fn reconcile(
        &self,
        worker: Identifier,
        auth: Session,
        p: RouterReconcile,
    ) -> Result<RouterReconciled> {
        let mut db = self.database.session().await?;
        let t = db.client.transaction().await?;
        let node = auth.lock(&t, worker).await?;
        if node.get::<_, Uuid>("instance_id") != p.instance_id.as_uuid() {
            return Err(Error::Rejected);
        }
        let row = t
            .query_opt(
                "SELECT id,evaluation_id,fencing_version,cleanup_complete IS TRUE AS closed
             FROM judge_attempts WHERE worker_id=$1 AND session_epoch=$2 AND claim_request_id=$3",
                &[
                    &worker.as_uuid(),
                    &auth.epoch,
                    &p.claim_request_id.as_uuid(),
                ],
            )
            .await?;
        let (state, binding) = match row {
            None => (ClaimState::Unknown, None),
            Some(r) if r.get("closed") => (ClaimState::Closed, None),
            Some(r) => (
                ClaimState::Committed,
                Some(LeaseBinding {
                    worker_id: worker,
                    evaluation_id: identifier(r.get("evaluation_id")),
                    attempt_id: identifier(r.get("id")),
                    fencing_version: r.get::<_, i64>("fencing_version") as u64,
                }),
            ),
        };
        Ok(RouterReconciled {
            control_version: ControlVersion,
            instance_id: p.instance_id,
            claim_request_id: p.claim_request_id,
            state,
            binding,
        })
    }

    // No lock or connection survives admission to the waiting channel.
    async fn verify(
        &self,
        db: &crate::database::Session,
        worker: Identifier,
        auth: &Session,
        p: &RouterPull,
    ) -> Result<Option<bool>> {
        if self.worker_capacities.contains_key(&worker) {
            return Err(Error::Rejected);
        }
        let row = db
            .client
            .query_opt(
                "SELECT r.strategy,c.ready_slots,c.free_slots,c.occupied_slots,n.token_hash=$2 authenticated
             FROM judge_nodes n JOIN judge_node_sessions s ON s.node_id=n.node_id
               AND s.epoch=n.session_epoch JOIN judge_router_capacity c ON c.node_id=n.node_id
             CROSS JOIN judge_router r
             WHERE r.mode='dynamic' AND n.node_id=$1 AND s.epoch=$3
               AND s.invalidated_at IS NULL AND s.instance_id=$4 AND s.capability_digest=$5
               AND n.policy_revision=$6 AND NOT EXISTS(SELECT FROM judge_attempts WHERE
                 worker_id=$1 AND session_epoch=$3 AND claim_request_id=$7)",
                &[
                    &worker.as_uuid(),
                    &auth.digest,
                    &auth.epoch,
                    &p.instance_id.as_uuid(),
                    &p.capability_digest.as_str(),
                    &(p.applied_policy_revision as i64),
                    &p.claim_request_id.as_uuid(),
                ],
            )
            .await?
            .ok_or(Error::Rejected)?;
        if !row.get::<_, bool>("authenticated") {
            return Err(Error::Unauthorized);
        }
        Ok(free(&row, p).then(|| row.get::<_, String>("strategy") == "immediate"))
    }

    async fn choose(
        &self,
        db: &mut tokio_postgres::Client,
        waiting: &[Waiter],
        cursors: &mut HashMap<i16, Uuid>,
    ) -> Result<Option<Choice>> {
        // These short-lived dispatch sessions never serve other control requests.
        // Avoid JIT startup on the lateral query and the final capacity checks.
        db.batch_execute("SET jit=off").await?;
        let t = db
            .build_transaction()
            .read_only(true)
            .isolation_level(tokio_postgres::IsolationLevel::RepeatableRead)
            .start()
            .await?;
        // Under correlated dependency failures limit new work to ten grants/s.
        // No sleep under a DB permit, and no reduction of the capacity denominator.
        if t.query_one("SELECT EXISTS (SELECT FROM judge_node_health
            WHERE last_grant>statement_timestamp()-interval '100 milliseconds')
            AND (SELECT count(DISTINCT worker_id) FROM judge_attempts
              WHERE health_event='shared' AND health_at>statement_timestamp()-interval '5 seconds')>=2",
            &[]).await?.get::<_,bool>(0) {
            return Ok(None);
        }
        let ids: Vec<_> = waiting.iter().map(|w| w.worker.as_uuid()).collect();
        let nodes = t
            .query(
                "SELECT c.*,n.trusted_tags,n.workload,n.allowed_languages,n.weight,
                    s.capability_digest,s.instance_id,s.snapshot,r.strategy,r.revision,
                    (SELECT sum(ready_slots)::bigint FROM judge_router_capacity) AS total
             FROM judge_router_capacity c JOIN judge_nodes n USING(node_id)
             JOIN judge_node_sessions s ON s.node_id=c.node_id AND s.epoch=c.session_epoch
             CROSS JOIN judge_router r WHERE r.mode='dynamic' AND c.node_id=ANY($1)
                AND c.free_slots>0 ORDER BY c.node_id",
                &[&ids],
            )
            .await?;
        let mut pool = Vec::new();
        for cap in nodes {
            let Some((index, w)) = waiting
                .iter()
                .enumerate()
                .filter(|(_, w)| {
                    w.worker.as_uuid() == cap.get::<_, Uuid>("node_id")
                        && w.valid()
                        && w.matches(&cap)
                        && free(&cap, &w.pull)
                })
                .min_by_key(|(_, w)| w.pull.slot_index)
            else {
                continue;
            };
            let registered: WorkerCapabilities = as_wire(cap.get("snapshot"))?;
            // A pre-upgrade session (or a changed global policy) must not start
            // work it cannot reclaim after a retry.
            if registered.admission.max_retries() + 1 < self.max_attempts()
                || registered.validate_budget().is_err()
                || hash(&registered.canonical_bytes().map_err(invalid)?)
                    != w.pull.capability_digest.as_str()
            {
                continue;
            }
            let slots = cap.get::<_, i64>("ready_slots");
            let route = json!({
                "id":w.worker,"dynamic":true,
                "batch":(slots-1).max(1),
                "attempts":self.max_attempts(),
                "tags":cap.get::<_,Value>("trusted_tags"),
                "workload":cap.get::<_,String>("workload"),
                "allowed":cap.get::<_,Value>("allowed_languages"),
                "languages":registered.supported_languages,
                "spj":registered.checker_modes.contains(&v2::JudgeMode::Spj),
                "interactive":registered.checker_modes.contains(&v2::JudgeMode::Interactive),
                "file_io":registered.file_io,
                "manifest_versions":registered.manifest_versions,
            });
            pool.push(Node {
                index,
                cap,
                route,
                policy: registered.admission,
                id: w.worker.as_uuid(),
            });
        }
        let Some(first) = pool.first() else {
            return Ok(None);
        };
        let total = first.cap.get("total");
        let routes = Value::Array(pool.iter().map(|n| n.route.clone()).collect());
        let page = crate::scheduling::page(&t, &routes, total, self.max_attempts() as i32, cursors)
            .await?;
        let started = Instant::now();
        let mut seen = HashMap::new();
        for (position, e) in page.iter().enumerate() {
            let lane = e.get("priority");
            let count = seen.entry(lane).or_insert(0);
            // Keep advancing every lane even under a long run of rejected manifests.
            if *count >= 2 && started.elapsed() > Duration::from_millis(75) {
                continue;
            }
            *count += 1;
            // A short page wraps even if a later lane grants in this round.
            // Never strand a due job behind a cursor from an earlier attempt.
            let last = page
                .get(position + 1)
                .is_none_or(|next| next.get::<_, i16>("priority") != lane);
            if last && *count < 16 {
                cursors.remove(&lane);
            } else if *count > 1 || !cursors.contains_key(&lane) {
                cursors.insert(lane, e.get("id"));
            }
            let matches = e.get::<_, Vec<Uuid>>("matches");
            if matches.is_empty() {
                continue;
            }
            let m = match self.manifest(&t, e).await {
                Ok(m) => m,
                Err(Error::Invalid) => {
                    tracing::warn!(target:"kf_coordinator::router",
                    evaluation=%e.get::<_,Uuid>("id"),"invalid dispatch manifest");
                    continue;
                }
                Err(err) => return Err(err),
            };
            let number = e.get::<_, i32>("attempts_count") as u32 + 1;
            if self.admission.admit(&m, number).is_err() {
                continue;
            }
            let mut feasible = Vec::new();
            for node in &pool {
                let w = &waiting[node.index];
                if matches.contains(&node.id)
                    && w.valid()
                    && node.policy.admit(&m, number).is_ok()
                    && Reservation::fit(&node.cap, w.auth.epoch, &w.pull, &m).is_some()
                {
                    feasible.push(node);
                }
            }
            if !feasible.is_empty() {
                cursors.remove(&lane);
                let index = score::select(&t, &feasible, e, &m, &page).await?;
                let node = pool
                    .into_iter()
                    .find(|n| n.index == index)
                    .ok_or(Error::Invalid)?;
                return Ok(Some(Choice {
                    node,
                    manifest: m,
                    number,
                }));
            }
        }
        Ok(None)
    }

    async fn commit_choice(
        &self,
        db: &mut tokio_postgres::Client,
        w: &Waiter,
        c: Choice,
    ) -> Result<Option<LeaseGrant>> {
        let t = db.transaction().await?;
        dispatch_mode(&t, true).await?;
        let p = &w.pull;
        let worker = w.worker.as_uuid();
        let locked = w.auth.lock(&t, w.worker).await?;
        if !w.matches(&locked) || t.query_opt(
            "SELECT 1 FROM judge_attempts WHERE worker_id=$1 AND session_epoch=$2 AND claim_request_id=$3",
            &[&worker,&w.auth.epoch,&p.claim_request_id.as_uuid()]).await?.is_some() {
            return Err(Error::Rejected);
        }
        t.execute(
            "INSERT INTO judge_node_health(node_id) VALUES($1) ON CONFLICT DO NOTHING",
            &[&worker],
        )
        .await?;
        t.query_one(
            "SELECT 1 FROM judge_node_health WHERE node_id=$1 FOR UPDATE",
            &[&worker],
        )
        .await?;
        let cap = t
            .query_one(
                "SELECT c.*,r.revision,
            (SELECT sum(ready_slots)::bigint FROM judge_router_capacity) AS total
            FROM judge_router_capacity c CROSS JOIN judge_router r WHERE node_id=$1",
                &[&worker],
            )
            .await?;
        if !free(&cap, p) || cap.get::<_, i64>("revision") != c.node.cap.get::<_, i64>("revision") {
            return Ok(None);
        }
        let policy = &c.node.policy;
        let current = crate::scheduling::candidates(
            &t,
            &c.node.route,
            cap.get("total"),
            cap.get::<_, i64>("ready_slots") as u32,
            worker,
            self.max_attempts() as i32,
            Some(c.manifest.evaluation_id().as_uuid()),
        )
        .await?;
        let Some(e) = current.first() else {
            return Ok(None);
        };
        let number = e.get::<_, i32>("attempts_count") as u32 + 1;
        let m = self.manifest(&t, e).await?;
        if number != c.number
            || m != c.manifest
            || policy.admit(&m, number).is_err()
            || self.admission.admit(&m, number).is_err()
        {
            return Ok(None);
        }
        let Some(r) = Reservation::fit(&cap, w.auth.epoch, p, &m) else {
            return Ok(None);
        };
        if !w.valid()
            || !t
                .query_one(
                    "SELECT free_slots>0 FROM judge_router_capacity WHERE node_id=$1",
                    &[&worker],
                )
                .await?
                .get::<_, bool>(0)
        {
            return Ok(None);
        }
        let grant = self.grant(&t, e, w.worker, &m, true, Some(r)).await?;
        health::reserve(
            &t,
            worker,
            cap.get::<_, String>("circuit") == "half_open",
            grant.binding().attempt_id.as_uuid(),
        )
        .await?;
        crate::scheduling::record_dispatch(&t, e.get("priority")).await?;
        if !w.valid() {
            return Ok(None);
        }
        t.commit().await?;
        let grant = Some(grant);
        log_claim(&grant);
        Ok(grant)
    }
}

struct Node {
    index: usize,
    id: Uuid,
    cap: Row,
    route: Value,
    policy: NodeAdmission,
}

struct Choice {
    node: Node,
    manifest: JobManifest,
    number: u32,
}

fn free(row: &Row, p: &RouterPull) -> bool {
    i64::from(p.slot_index) < row.get::<_, i64>("ready_slots")
        && row.get::<_, i64>("free_slots") > 0
        && !row
            .get::<_, Vec<i32>>("occupied_slots")
            .contains(&(p.slot_index as i32))
}

pub(super) fn task_class(m: &JobManifest) -> String {
    let bucket = m.cases().len().next_power_of_two();
    match m {
        JobManifest::V1(job) => format!("1:{:?}:standard:{bucket}", job.language),
        JobManifest::V2(job) => format!("2:{:?}:{:?}:{bucket}", job.language, job.judge_mode),
    }
}
