//! Claims are serialized by the repository's transaction-scoped dispatch lock.
use crate::database::Result;
use serde_json::Value;
use tokio_postgres::{Row, Transaction};
use uuid::Uuid;

const FAIRNESS_QUOTA: i32 = 8;
const ACTIVE: &str = "state IN ('claimed','compiling','running','cancelling')";

pub async fn candidates(
    t: &Transaction<'_>,
    capabilities: &Value,
    slots: i64,
    worker_slots: u32,
    worker_id: Uuid,
    max_attempts: i32,
    requested: Option<Uuid>,
) -> Result<Vec<Row>> {
    let dynamic = capabilities["dynamic"] == true;
    let locking = if dynamic && requested.is_none() {
        ""
    } else {
        "FOR UPDATE OF e SKIP LOCKED"
    };
    let eligible = if dynamic {
        "WHERE worker_id IN (SELECT node_id FROM judge_router_capacity WHERE ready_slots>0)"
    } else {
        ""
    };
    let gate = if dynamic { "" } else { "AND p.occupied<$4" };
    let owner_limit = ((slots + 1) / 2).clamp(1, 3);
    let p3_limit = (slots - 1).max(1);
    let p3_node_limit = i64::from(worker_slots.saturating_sub(1).max(1));
    let p3_pressure_limit = (slots / 4).max(1);
    let sql = format!(
        "WITH active AS MATERIALIZED (
           SELECT e.id,e.priority,a.worker_id,COALESCE(s.account_id,st.account_id) AS owner
           FROM evaluations e JOIN judge_attempts a ON a.id=e.current_attempt_id
           LEFT JOIN submissions s ON s.id=e.submission_id
           LEFT JOIN self_tests st ON st.id=e.self_test_id
           WHERE e.{ACTIVE}
         ), owners AS (
           SELECT owner,count(*) AS jobs FROM active GROUP BY owner
         ), pressure AS (
           SELECT count(*) AS occupied,
                  count(*) FILTER (WHERE priority=1) AS batch,
                  count(*) FILTER (WHERE priority=1 AND worker_id=$2) AS node_batch,
                  EXISTS (SELECT 1 FROM evaluations WHERE state='queued'
                          AND priority>=7 AND not_before<=statement_timestamp()) AS urgent
           FROM active {eligible}
         ), reserved AS (
           SELECT key,judge_node_group FROM scheduled_contests
           WHERE judge_node_group IS NOT NULL
             AND starts_at<=statement_timestamp() AND ends_at>statement_timestamp()
         )
         SELECT e.*
         FROM evaluations e
         JOIN judge_dispatch_lanes lane USING (priority)
         JOIN problem_versions v ON v.id=e.problem_version_id
         LEFT JOIN submissions s ON s.id=e.submission_id
         LEFT JOIN self_tests st ON st.id=e.self_test_id
         LEFT JOIN owners ON owners.owner=COALESCE(s.account_id,st.account_id)
         LEFT JOIN reserved affinity ON affinity.key=COALESCE(s.contest_key,st.contest_key)
         CROSS JOIN pressure p
         WHERE e.state='queued' AND e.not_before<=statement_timestamp()
           AND ($10::uuid IS NULL OR e.id=$10)
           AND e.cancel_requested_at IS NULL AND e.attempts_count<LEAST(e.max_attempts,$3)
           {gate} AND COALESCE(owners.jobs,0)<$5
           AND (e.priority<>1 OR (p.node_batch<$6 AND p.batch<
                CASE WHEN p.urgent OR p.occupied*2 >= $4 THEN $7::bigint ELSE $8::bigint END))
           AND (
             (affinity.key IS NOT NULL AND ($1::jsonb->'tags') ? affinity.judge_node_group)
             OR (affinity.key IS NULL AND NOT EXISTS (
                 SELECT 1 FROM reserved WHERE ($1::jsonb->'tags') ? judge_node_group)))
           AND (NOT ($1::jsonb ? 'languages') OR ($1->'languages') ? COALESCE(s.language,st.language))
           AND (COALESCE($1->>'workload','any')='any'
                OR (($1->>'workload'='contest_only') =
                    ((s.contest_key IS NOT NULL AND NOT s.upsolving)
                    OR st.contest_key IS NOT NULL)))
           AND (NOT ($1::jsonb ? 'allowed') OR $1->'allowed'='[]'::jsonb
                OR ($1->'allowed') ? COALESCE(s.language,st.language))
           AND (v.judge_mode='standard'
                OR (v.judge_mode='spj' AND
                    (e.self_test_id IS NOT NULL OR COALESCE(($1->>'spj')::boolean,true)))
                OR (v.judge_mode='interactive' AND COALESCE(($1->>'interactive')::boolean,true)))
           AND (v.io_mode='stdio' OR COALESCE(($1->>'file_io')::boolean,true))
           AND (NOT ($1::jsonb ? 'manifest_versions')
                OR ($1->'manifest_versions') @> to_jsonb(v.judging_schema_version::integer))
         ORDER BY (lane.skipped >= $9) DESC,e.priority DESC,e.not_before,e.created_at,e.id
         {locking}"
    );
    Ok(t.query(
        &sql,
        &[
            capabilities,
            &worker_id,
            &max_attempts,
            &slots,
            &owner_limit,
            &p3_node_limit,
            &p3_pressure_limit,
            &p3_limit,
            &FAIRNESS_QUOTA,
            &requested,
        ],
    )
    .await?)
}

pub async fn record_dispatch(t: &Transaction<'_>, priority: i16) -> Result<()> {
    // Count higher grants only while a lane has due work. A lower grant leaves higher debt intact.
    t.execute(
        "UPDATE judge_dispatch_lanes lane
         SET skipped=CASE
             WHEN lane.priority=$1 OR NOT EXISTS (
               SELECT 1 FROM evaluations e WHERE e.priority=lane.priority AND e.state='queued'
                 AND e.not_before<=statement_timestamp() AND e.cancel_requested_at IS NULL)
             THEN 0
             WHEN lane.priority<$1 THEN LEAST(skipped+1,$2)
             ELSE skipped END
         WHERE lane.skipped>0 OR lane.priority<$1",
        &[&priority, &FAIRNESS_QUOTA],
    )
    .await?;
    Ok(())
}
