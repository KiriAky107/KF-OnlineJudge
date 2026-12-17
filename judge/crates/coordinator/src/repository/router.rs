//! Immediate pull. The dispatch lock serializes grants and changes of cluster mode.
//! Policy, registration and pulse writers serialize on the same node row.
use super::*;
use kf_contracts::judge_control::{
    ClaimState, ControlVersion, RouterPull, RouterReconcile, RouterReconciled, WorkerCapabilities,
};

pub struct Session {
    pub epoch: i64,
    pub digest: String,
}

impl Session {
    pub(super) async fn lock(&self, t: &Transaction<'_>, worker: Identifier) -> Result<Row> {
        t.query_opt(
            "SELECT n.policy_revision,n.trusted_tags,n.workload,n.allowed_languages,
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

    pub async fn pull(
        &self,
        worker: Identifier,
        auth: Session,
        p: RouterPull,
    ) -> Result<Option<LeaseGrant>> {
        if self.worker_capacities.contains_key(&worker) {
            return Err(Error::Rejected);
        }
        let mut db = self.database.session().await?;
        let t = db.client.transaction().await?;
        dispatch_mode(&t, true).await?;
        let node = auth.lock(&t, worker).await?;
        if node.get::<_,Uuid>("instance_id")!=p.instance_id.as_uuid()
            || node.get::<_,String>("capability_digest")!=p.capability_digest.as_str()
            || node.get::<_,i64>("policy_revision") as u64!=p.applied_policy_revision
            || t.query_opt("SELECT 1 FROM judge_attempts WHERE worker_id=$1 AND session_epoch=$2 AND claim_request_id=$3",
                &[&worker.as_uuid(),&auth.epoch,&p.claim_request_id.as_uuid()]).await?.is_some(){
            return Err(Error::Rejected);
        }
        let cap=t.query_one("SELECT *, (SELECT sum(ready_slots)::bigint FROM judge_router_capacity) AS cluster_slots
            FROM judge_router_capacity WHERE node_id=$1",&[&worker.as_uuid()]).await?;
        let slots = cap.get::<_, i64>("ready_slots") as u32;
        if p.slot_index >= slots
            || cap.get::<_, i64>("free_slots") == 0
            || cap
                .get::<_, Vec<i32>>("occupied_slots")
                .contains(&(p.slot_index as i32))
        {
            return Ok(None);
        }
        let registered: WorkerCapabilities = as_wire(node.get("snapshot"))?;
        if hash(&registered.canonical_bytes().map_err(invalid)?) != p.capability_digest.as_str() {
            return Err(Error::Rejected);
        }
        let route = json!({
            "dynamic":true,
            "tags":node.get::<_,Value>("trusted_tags"),
            "workload":node.get::<_,String>("workload"),
            "allowed":node.get::<_,Value>("allowed_languages"),
            "languages":registered.supported_languages,
            "spj":registered.checker_modes.contains(&v2::JudgeMode::Spj),
            "interactive":registered.checker_modes.contains(&v2::JudgeMode::Interactive),
            "file_io":registered.file_io,
            "manifest_versions":registered.manifest_versions,
        });
        let policy = &registered.admission;
        let attempts = self.max_attempts().min(policy.max_retries() + 1) as i32;
        let total = cap.get::<_, i64>("cluster_slots");
        let candidates = crate::scheduling::candidates(
            &t,
            &route,
            total,
            slots,
            worker.as_uuid(),
            attempts,
            None,
        )
        .await?;
        for e in candidates {
            let m = match self.manifest(&t, &e).await {
                Ok(m) => m,
                Err(Error::Invalid) => continue,
                Err(err) => return Err(err),
            };
            let number = e.get::<_, i32>("attempts_count") as u32 + 1;
            if policy.admit(&m, number).is_err() || self.admission.admit(&m, number).is_err() {
                continue;
            }
            let Some(reservation) = Reservation::fit(&cap, auth.epoch, &p, &m) else {
                continue;
            };
            let id = e.get("id");
            let locked = crate::scheduling::candidates(
                &t,
                &route,
                total,
                slots,
                worker.as_uuid(),
                attempts,
                Some(id),
            )
            .await?;
            let Some(current) = locked.first() else {
                continue;
            };
            if current.get::<_, i32>("attempts_count") != e.get::<_, i32>("attempts_count")
                || current.get::<_, Uuid>("problem_version_id")
                    != e.get::<_, Uuid>("problem_version_id")
            {
                return Err(Error::Rejected);
            }
            if !t
                .query_one(
                    "SELECT free_slots>0 FROM judge_router_capacity WHERE node_id=$1",
                    &[&worker.as_uuid()],
                )
                .await?
                .get::<_, bool>(0)
            {
                return Ok(None);
            }
            let grant = Some(
                self.grant(&t, current, worker, &m, true, Some(reservation))
                    .await?,
            );
            crate::scheduling::record_dispatch(&t, current.get("priority")).await?;
            t.commit().await?;
            log_claim(&grant);
            return Ok(grant);
        }
        Ok(None)
    }
}
