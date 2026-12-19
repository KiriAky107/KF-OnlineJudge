//! Only authenticated factory stop evidence closes an exclusive allocation.
//! A failed request, lease timeout or policy change never releases it.
use super::*;
use kf_contracts::judge_control::{Action, DiagnosticStop, NodeCommand};

impl Repository {
    pub async fn diagnostic_start(
        &self,
        worker: Identifier,
        auth: Session,
        command: NodeCommand,
    ) -> Result<()> {
        if command.node_id != worker
            || command.session_epoch != auth.epoch as u64
            || !matches!(command.action, Action::RuntimeMount | Action::SandboxSmoke)
        {
            return Err(Error::Rejected);
        }
        let mut db = self.database.session().await?;
        let t = db.client.transaction().await?;
        auth.lock(&t, worker).await?;
        let updated=t.execute(
            "UPDATE judge_node_commands d SET started_at=clock_timestamp()
             FROM judge_nodes n JOIN judge_node_sessions s ON s.node_id=n.node_id AND s.epoch=n.session_epoch
             JOIN judge_router_capacity c ON c.node_id=n.node_id
             WHERE n.node_id=$1 AND n.policy_revision=$2 AND n.desired_mode='maintenance'
               AND n.drain_requested AND n.resource_template IS NOT NULL
               AND s.heartbeat_at>clock_timestamp()-interval '15 seconds'
               AND s.heartbeat_at<=clock_timestamp()
               AND (s.telemetry->>'applied_policy_revision')::bigint=$2
               AND s.telemetry @> '{\"active_jobs\":0,\"ready\":true,\"local_draining\":false}'
               AND jsonb_exists(s.snapshot->'supported_actions',d.command->>'action')
               AND jsonb_exists(s.snapshot->'supported_languages',d.command->>'language')
               AND c.reservations=0 AND c.diagnostic_id IS NULL
               AND c.free_helpers>0 AND c.free_cpu>=c.quota AND c.free_memory>0
               AND d.node_id=n.node_id AND d.session_epoch=n.session_epoch AND d.command=$3
               AND d.command_id=$4 AND d.status='running' AND d.started_at IS NULL
               AND d.expires_at>clock_timestamp() AND d.command_seq=$5
               AND NOT EXISTS (SELECT FROM judge_node_commands newer WHERE newer.node_id=d.node_id
                 AND newer.session_epoch=d.session_epoch AND newer.command_seq>d.command_seq)",
            &[&worker.as_uuid(),&(command.policy_revision as i64),&as_value(&command)?,
              &command.command_id.as_uuid(),&(command.command_seq as i64)]).await?;
        if updated != 1 {
            return Err(Error::Rejected);
        }
        t.commit().await?;
        Ok(())
    }

    pub async fn diagnostic_finish(
        &self,
        worker: Identifier,
        auth: Session,
        proof: DiagnosticStop,
    ) -> Result<()> {
        let command = proof.command;
        if worker != command.node_id
            || !proof.cleanup_complete
            || command.session_epoch > auth.epoch as u64
        {
            return Err(Error::Rejected);
        }
        let mut db = self.database.session().await?;
        let t = db.client.transaction().await?;
        auth.lock(&t, worker).await?;
        // Recovery after restart uses the current credentials and the exact original
        // command. Both sessions must refer to the factory that proved global drain.
        let updated = t
            .execute(
                "UPDATE judge_node_commands d SET stopped_at=coalesce(stopped_at,clock_timestamp())
             FROM judge_node_sessions s,judge_node_sessions current_session
             WHERE d.node_id=$1 AND d.command_id=$2 AND d.command=$3 AND d.started_at IS NOT NULL
               AND s.node_id=d.node_id AND s.epoch=d.session_epoch
               AND current_session.node_id=d.node_id AND current_session.epoch=$4
               AND s.snapshot->>'factory_config_digest'=$5
               AND current_session.snapshot->>'factory_config_digest'=$5",
                &[
                    &worker.as_uuid(),
                    &command.command_id.as_uuid(),
                    &as_value(&command)?,
                    &auth.epoch,
                    &proof.factory_config_digest.as_str(),
                ],
            )
            .await?;
        if updated != 1 {
            return Err(Error::Rejected);
        }
        t.commit().await?;
        Ok(())
    }

    pub async fn force_cleanup(&self, id: Uuid, command: NodeCommand) -> Result<()> {
        let target = command.cleanup.as_ref().ok_or(Error::Rejected)?;
        if command.action != Action::ForceCleanup || command.node_id.as_uuid() != id {
            return Err(Error::Rejected);
        }
        let mut db = self.database.session().await?;
        let t = db.client.transaction().await?;
        let request = command.command_id.as_uuid();
        let row = t
            .query_opt(
                "SELECT d.cleanup_requested_at IS NOT NULL FROM judge_nodes n
             JOIN judge_node_commands d ON d.node_id=n.node_id AND d.session_epoch=n.session_epoch
             WHERE n.node_id=$1 AND n.deleted_at IS NULL AND n.desired_mode<>'online'
               AND n.session_epoch=$2 AND n.policy_revision=$3 AND d.command_id=$4 AND d.command=$5
               AND d.command_seq=$6 AND (d.cleanup_requested_at IS NOT NULL OR
                  (d.expires_at>clock_timestamp() AND d.status='accepted'))
             FOR UPDATE OF n,d",
                &[
                    &id,
                    &(command.session_epoch as i64),
                    &(command.policy_revision as i64),
                    &request,
                    &as_value(&command)?,
                    &(command.command_seq as i64),
                ],
            )
            .await?
            .ok_or(Error::Rejected)?;
        if row.get::<_, bool>(0) {
            return Ok(());
        }
        let binding = &target.binding;
        let attempt = binding.attempt_id.as_uuid();
        let evaluation = binding.evaluation_id.as_uuid();
        let row=t.query_opt(
            "SELECT a.interrupted_at IS NOT NULL FROM judge_attempts a
             JOIN evaluations e ON e.id=a.evaluation_id
             WHERE a.worker_id=$1 AND a.id=$2 AND a.evaluation_id=$3 AND a.session_epoch=$4
               AND a.fencing_version=$5 AND a.cleanup_complete IS DISTINCT FROM true
               AND a.expires_at=(SELECT expected_expiry FROM judge_node_commands WHERE command_id=$6)
               AND (a.interrupted_at IS NOT NULL OR (e.current_attempt_id=a.id
                 AND e.state IN ('claimed','compiling','running','cancelling')))
             FOR UPDATE OF e,a",
            &[&id,&attempt,&evaluation,&(target.attempt_epoch as i64),
              &(binding.fencing_version as i64),&request]).await?.ok_or(Error::Rejected)?;
        if !row.get::<_, bool>(0) {
            // Infrastructure interruption, not user cancellation. Existing stop/retry
            // and detached-attempt paths retain the reservation until cleanup.
            t.execute(
                "UPDATE evaluations SET state='cancelling',updated_at=clock_timestamp()
                WHERE id=$1 AND current_attempt_id=$2",
                &[&evaluation, &attempt],
            )
            .await?;
            t.execute(
                "UPDATE judge_attempts SET revoked_at=coalesce(revoked_at,clock_timestamp())
                WHERE id=$1",
                &[&attempt],
            )
            .await?;
        }
        t.execute(
            "UPDATE judge_node_commands SET cleanup_requested_at=clock_timestamp()
            WHERE command_id=$1",
            &[&request],
        )
        .await?;
        t.commit().await?;
        Ok(())
    }
}

impl Repository {
    pub async fn diagnostic_pending(
        &self,
        worker: Identifier,
        auth: Session,
    ) -> Result<Option<NodeCommand>> {
        let mut db = self.database.session().await?;
        let t = db.client.transaction().await?;
        let current = auth.lock(&t, worker).await?;
        let row = t
            .query_opt(
                "SELECT d.command, s.snapshot->>'factory_config_digest' AS digest
                 FROM judge_node_commands d JOIN judge_node_sessions s
                   ON s.node_id=d.node_id AND s.epoch=d.session_epoch
                 WHERE d.node_id=$1 AND d.started_at IS NOT NULL AND d.stopped_at IS NULL",
                &[&worker.as_uuid()],
            )
            .await?;
        row.map(|r| {
            let digest = r
                .get::<_, Option<String>>("digest")
                .ok_or(Error::Rejected)?;
            if current.get::<_, Value>("snapshot")["factory_config_digest"] != digest {
                return Err(Error::Rejected);
            }
            as_wire(r.get("command"))
        })
        .transpose()
    }
}
