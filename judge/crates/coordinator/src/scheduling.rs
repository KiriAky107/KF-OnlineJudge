//! Claims are serialized by the repository's transaction-scoped dispatch lock.
use crate::database::Result;
use serde_json::Value;
use tokio_postgres::{Row, Transaction};
use uuid::Uuid;

const FAIRNESS_QUOTA: i32 = 8;
const ACTIVE: &str = "state IN ('claimed','compiling','running','cancelling')";

// The same conservative prefilter is reapplied under the final evaluation lock.
const FILTER: &str = "AND (
             (affinity.key IS NOT NULL AND (route->'tags') ? affinity.judge_node_group)
             OR (affinity.key IS NULL AND NOT EXISTS (
                 SELECT 1 FROM reserved WHERE (route->'tags') ? judge_node_group)))
           AND (NOT (route ? 'languages') OR (route->'languages') ? COALESCE(s.language,st.language))
           AND (COALESCE(route->>'workload','any')='any'
                OR ((route->>'workload'='contest_only') =
                    ((s.contest_key IS NOT NULL AND NOT s.upsolving)
                    OR st.contest_key IS NOT NULL)))
           AND (NOT (route ? 'allowed') OR route->'allowed'='[]'::jsonb
                OR (route->'allowed') ? COALESCE(s.language,st.language))
           AND (v.judge_mode='standard'
                OR (v.judge_mode='spj' AND
                    (e.self_test_id IS NOT NULL OR COALESCE((route->>'spj')::boolean,true)))
                OR (v.judge_mode='interactive' AND COALESCE((route->>'interactive')::boolean,true)))
           AND (v.io_mode='stdio' OR COALESCE((route->>'file_io')::boolean,true))
           AND (NOT (route ? 'manifest_versions')
                OR (route->'manifest_versions') @> to_jsonb(v.judging_schema_version::integer))";

/// Revisit each lane head and resume a bounded keyset scan, even across empty pulls.
/// A removed cursor simply restarts that lane. No evaluation locks in this snapshot.
pub async fn page(
    t: &Transaction<'_>,
    pool: &Value,
    slots: i64,
    attempts: i32,
    cursors: &std::collections::HashMap<i16, Uuid>,
) -> Result<Vec<Row>> {
    let sql = format!(
        "WITH active AS MATERIALIZED (
        SELECT e.priority,a.worker_id,coalesce(s.account_id,st.account_id) owner
        FROM evaluations e JOIN judge_attempts a ON a.id=e.current_attempt_id
        LEFT JOIN submissions s ON s.id=e.submission_id
        LEFT JOIN self_tests st ON st.id=e.self_test_id WHERE e.{ACTIVE}
      ), reserved AS (
        SELECT key,judge_node_group FROM scheduled_contests
        WHERE judge_node_group IS NOT NULL AND starts_at<=statement_timestamp()
          AND ends_at>statement_timestamp()
      ), pressure AS (
        SELECT count(*) occupied,count(*) FILTER(WHERE priority=1) batch,
          EXISTS(SELECT FROM evaluations WHERE state='queued' AND priority>=7
             AND not_before<=statement_timestamp()) urgent FROM active
        WHERE worker_id IN (SELECT node_id FROM judge_router_capacity WHERE ready_slots>0)
      )
      SELECT e.*,affinity.judge_node_group,previous.worker_id AS retry_worker,
        ARRAY(SELECT (route->>'id')::uuid FROM jsonb_array_elements($1) route
      WHERE e.attempts_count<least(e.max_attempts,$3)
        AND (SELECT count(*) FROM active WHERE owner=coalesce(s.account_id,st.account_id))<$4
        AND (e.priority<>1 OR p.batch<CASE WHEN p.urgent OR p.occupied*2>=$5::bigint
           THEN greatest($5/4,1) ELSE greatest($5-1,1) END)
          AND e.attempts_count<(route->>'attempts')::integer
          AND (e.priority<>1 OR (SELECT count(*) FROM active WHERE priority=1
              AND worker_id=(route->>'id')::uuid)<(route->>'batch')::integer)
          {FILTER}) AS matches
      FROM judge_dispatch_lanes lane
      LEFT JOIN evaluations cursor_row ON cursor_row.id=($2::jsonb->>lane.priority::text)::uuid
      CROSS JOIN LATERAL (
        (SELECT * FROM evaluations WHERE priority=lane.priority AND state='queued'
           AND not_before<=statement_timestamp() AND cancel_requested_at IS NULL
           ORDER BY not_before,created_at,id LIMIT 1)
        UNION
        (SELECT * FROM evaluations WHERE priority=lane.priority AND state='queued'
           AND not_before<=statement_timestamp() AND cancel_requested_at IS NULL
           AND (cursor_row.id IS NULL OR (not_before,created_at,id)>
               (cursor_row.not_before,cursor_row.created_at,cursor_row.id))
           ORDER BY not_before,created_at,id LIMIT 16)
      ) e JOIN problem_versions v ON v.id=e.problem_version_id
      LEFT JOIN submissions s ON s.id=e.submission_id
      LEFT JOIN self_tests st ON st.id=e.self_test_id
      LEFT JOIN reserved affinity ON affinity.key=coalesce(s.contest_key,st.contest_key)
      LEFT JOIN judge_attempts previous ON previous.evaluation_id=e.id
        AND previous.number=e.attempts_count AND previous.retry_scheduled_at IS NOT NULL
      CROSS JOIN pressure p
      ORDER BY (lane.skipped >= $6) DESC,e.priority DESC,e.not_before,e.created_at,e.id"
    );
    Ok(t.query(
        &sql,
        &[
            pool,
            &serde_json::json!(cursors),
            &attempts,
            &((slots + 1) / 2).clamp(1, 3),
            &slots,
            &FAIRNESS_QUOTA,
        ],
    )
    .await?)
}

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
         CROSS JOIN (SELECT $1::jsonb AS route) filter_input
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
           {FILTER}
         ORDER BY (lane.skipped >= $9) DESC,e.priority DESC,e.not_before,e.created_at,e.id
         FOR UPDATE OF e SKIP LOCKED"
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
