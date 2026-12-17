//! Only the Coordinator advances health. A terminal attempt is the idempotency key.
use super::*;
use kf_contracts::judge_control::{Action, NodeCommand};

impl Repository {
    pub async fn reset_circuit(&self, id: Uuid, command: NodeCommand) -> Result<()> {
        if command.action != Action::ResetCircuit || command.node_id.as_uuid() != id {
            return Err(Error::Rejected);
        }
        let mut db = self.database.session().await?;
        let t = db.client.transaction().await?;
        let request = command.command_id.as_uuid();
        t.query_opt(
            "SELECT 1 FROM judge_nodes n JOIN judge_reset_requests r ON r.node_id=n.node_id
             WHERE n.node_id=$1 AND n.deleted_at IS NULL AND n.session_epoch=r.epoch
               AND n.session_epoch=$2 AND n.policy_revision=$3 AND r.request_id=$4
               AND r.command=$5 FOR UPDATE OF n",
            &[
                &id,
                &(command.session_epoch as i64),
                &(command.policy_revision as i64),
                &request,
                &as_value(&command)?,
            ],
        )
        .await?
        .ok_or(Error::Rejected)?;
        if t.execute(
            "UPDATE judge_node_health SET open_until=clock_timestamp(),revision=revision+1,
                last_reset=$2 WHERE node_id=$1 AND revision=$3 AND probe_id IS NULL
                AND open_until>clock_timestamp()
                AND extract(epoch FROM clock_timestamp())*1000<$4::bigint",
            &[
                &id,
                &request,
                &(command.health_revision.ok_or(Error::Invalid)? as i64),
                &(command.expires_at_ms as i64),
            ],
        )
        .await?
            == 0
            && t.query_opt(
                "SELECT 1 FROM judge_node_health WHERE node_id=$1 AND last_reset=$2",
                &[&id, &request],
            )
            .await?
            .is_none()
        {
            return Err(Error::Rejected);
        }
        t.commit().await?;
        Ok(())
    }
}

pub(super) async fn settle(t: &Transaction<'_>, attempt: Uuid, outcome: &str) -> Result<()> {
    // A lost control connection alone is not proof of a node failure. An unacked
    // grant carries half penalty and never contributes to the open threshold.
    let Some(event) = t
        .query_opt(
            "UPDATE judge_attempts a SET health_at=clock_timestamp(),health_event=CASE
          WHEN $2::text='expired' AND (EXISTS (
             SELECT FROM judge_attempts b WHERE b.worker_id<>a.worker_id
             AND b.session_epoch IS NOT NULL AND b.cleanup_complete IS DISTINCT FROM true
             AND b.revoked_at IS NULL AND b.expires_at<=statement_timestamp()
             AND b.expires_at>=statement_timestamp()-interval '5 seconds')
           OR EXISTS (
             SELECT FROM judge_attempts b WHERE b.worker_id<>a.worker_id
             AND b.health_at>statement_timestamp()-interval '5 seconds'
             AND b.health_event IN ('grant_unacked','acked_no_stage','renew_lost','shared')))
             THEN 'shared'
          WHEN $2='expired' AND ack_at IS NULL THEN 'grant_unacked'
          WHEN $2='expired' AND first_stage_at IS NULL THEN 'acked_no_stage'
          WHEN $2='expired' THEN 'renew_lost' ELSE $2 END
         WHERE id=$1 AND session_epoch IS NOT NULL AND health_at IS NULL
         RETURNING worker_id,health_event",
            &[&attempt, &outcome],
        )
        .await?
    else {
        return Ok(());
    };
    let worker: Uuid = event.get(0);
    let kind: String = event.get(1);
    let row = t
        .query_one(
            "SELECT failures,cooldown,recovery,probe_id,open_until IS NOT NULL AS isolated
         FROM judge_node_health WHERE node_id=$1 FOR UPDATE",
            &[&worker],
        )
        .await?;
    let probe = row.get::<_, Option<Uuid>>("probe_id") == Some(attempt);
    let isolated = row.get::<_, bool>("isolated");
    let mut failures: i32 = row.get("failures");
    let mut cooldown: i32 = row.get("cooldown");
    let mut recovery: i32 = row.get("recovery");
    let mut trip = false;
    if probe || !isolated {
        match kind.as_str() {
            "clean" => {
                failures = 0;
                recovery = if probe {
                    1
                } else if recovery == 1 {
                    2
                } else {
                    0
                };
                if recovery == 0 {
                    cooldown = 30;
                }
            }
            "sandbox_unavailable" | "cleanup_failed" => {
                failures += 1;
                trip = probe || failures >= 3;
            }
            "acked_no_stage" | "renew_lost" => {
                trip = probe
                    || t.query_one(
                        "SELECT count(*)>=2 FROM judge_attempts WHERE worker_id=$1
                     AND health_at>statement_timestamp()-interval '5 minutes'
                     AND health_event IN ('acked_no_stage','renew_lost')",
                        &[&worker],
                    )
                    .await?
                    .get::<_, bool>(0);
            }
            "grant_unacked" => trip = probe,
            _ => {}
        }
    }
    if trip {
        recovery = 0;
        if probe {
            cooldown = (cooldown * 2).min(300);
        }
    }
    t.execute(
        "UPDATE judge_node_health SET revision=revision+1,failures=$2,cooldown=$3,recovery=$4,
         probe_id=CASE WHEN $5 THEN NULL ELSE probe_id END,
         open_until=CASE WHEN $6 THEN clock_timestamp()+$3::integer*interval '1 second'
                         WHEN $7 THEN NULL ELSE open_until END WHERE node_id=$1",
        &[
            &worker,
            &failures,
            &cooldown,
            &recovery,
            &probe,
            &trip,
            &(probe && kind == "clean"),
        ],
    )
    .await?;
    Ok(())
}

pub(super) async fn reserve(
    t: &Transaction<'_>,
    worker: Uuid,
    probe: bool,
    attempt: Uuid,
) -> Result<()> {
    if t.execute(
        "UPDATE judge_node_health SET last_grant=clock_timestamp(),
            probe_id=CASE WHEN $2 THEN $3::uuid ELSE NULL END,
            revision=revision+CASE WHEN $2 THEN 1 ELSE 0 END
         WHERE node_id=$1 AND probe_id IS NULL AND
           (CASE WHEN $2 THEN open_until<=clock_timestamp() ELSE open_until IS NULL END)",
        &[&worker, &probe, &attempt],
    )
    .await?
        != 1
    {
        return Err(Error::Rejected);
    }
    Ok(())
}
