//! Bounded read-only execution counters; no task identifiers or authority writes.
use crate::{
    admission::ResourceBudget,
    config::Config,
    database::{Database, Error, Result},
};
use kf_contracts::judging::FailureCode;
use serde::Serialize;
use tokio_postgres::{Client, IsolationLevel, Transaction};
use uuid::Uuid;

#[derive(Debug, Serialize)]
#[cfg_attr(test, derive(serde::Deserialize))]
pub struct BoundedCount {
    pub count_capped: u16,
    pub truncated: bool,
}
impl BoundedCount {
    fn new(count: i64) -> Result<Self> {
        if !(0..=129).contains(&count) {
            return Err(Error::Invalid);
        }
        Ok(Self {
            count_capped: count.min(128) as u16,
            truncated: count == 129,
        })
    }
}
#[derive(Debug, Serialize)]
#[cfg_attr(test, derive(serde::Deserialize))]
pub struct ExecutionCounters {
    pub queued: BoundedCount,
    pub in_flight: BoundedCount,
    pub cleanup_unconfirmed: BoundedCount,
    pub database_clock_unix_ms: i64,
}
async fn read_transaction(client: &mut Client) -> Result<Transaction<'_>> {
    Ok(client
        .build_transaction()
        .read_only(true)
        .isolation_level(IsolationLevel::RepeatableRead)
        .start()
        .await?)
}

async fn counters(transaction: &Transaction<'_>) -> Result<ExecutionCounters> {
    // LIMIT applies inside each count: a timeout or truncated projection can
    // never be interpreted as empty capacity. The fixed DB deadline still
    // bounds a planner that cannot produce the first 129 rows cheaply.
    let row = transaction.query_one(
        "SELECT
          (SELECT count(*) FROM (SELECT 1 FROM evaluations WHERE state='queued' LIMIT 129) q) queued,
          (SELECT count(*) FROM (SELECT 1 FROM evaluations WHERE state IN
            ('claimed','compiling','running','cancelling') LIMIT 129) a) in_flight,
          (SELECT count(*) FROM (SELECT 1 FROM evaluations e JOIN judge_attempts a
            ON e.current_attempt_id=a.id AND a.evaluation_id=e.id
            WHERE a.cleanup_complete IS DISTINCT FROM TRUE LIMIT 129) c) cleanup_unconfirmed,
          floor(extract(epoch FROM clock_timestamp())*1000)::bigint database_clock_unix_ms",
        &[],
    ).await?;
    Ok(ExecutionCounters {
        queued: BoundedCount::new(row.get("queued"))?,
        in_flight: BoundedCount::new(row.get("in_flight"))?,
        cleanup_unconfirmed: BoundedCount::new(row.get("cleanup_unconfirmed"))?,
        database_clock_unix_ms: row.get("database_clock_unix_ms"),
    })
}

pub async fn snapshot(database: &Database) -> Result<ExecutionCounters> {
    let mut session = database.session().await?;
    let transaction = read_transaction(&mut session.client).await?;
    let value = counters(&transaction).await?;
    transaction.commit().await?;
    Ok(value)
}

#[derive(Serialize)]
#[cfg_attr(test, derive(serde::Deserialize))]
pub struct JudgeStatus {
    schema_version: u8,
    consumer_ready: bool,
    max_concurrent_jobs: u32,
    lease_seconds: u32,
    counters: ExecutionCounters,
    workers: Vec<WorkerObservation>,
    recent_retries: Vec<RetryClaim>,
    retries_truncated: bool,
}

#[derive(Serialize)]
#[cfg_attr(test, derive(serde::Deserialize))]
struct WorkerObservation {
    worker_id: Uuid,
    slots: u32,
    task_cpu_millicores: u64,
    resource_budget: Option<ResourceBudget>,
    outstanding: BoundedCount,
    last_claimed_at_unix_ms: Option<i64>,
}

#[derive(Serialize)]
#[cfg_attr(test, derive(serde::Deserialize))]
struct RetryClaim {
    previous_worker_id: Uuid,
    worker_id: Uuid,
    attempt_number: i32,
    claimed_at_unix_ms: i64,
    evaluation_state: String,
    reason: Option<FailureCode>,
}

async fn workers(transaction: &Transaction<'_>, config: &Config) -> Result<Vec<WorkerObservation>> {
    let ids: Vec<_> = config
        .workers
        .iter()
        .map(|worker| worker.id.as_uuid())
        .collect();
    let rows = transaction
        .query(
            "SELECT node.id, (SELECT count(*) FROM (
             SELECT 1 FROM judge_attempts WHERE worker_id=node.id
             AND cleanup_complete IS DISTINCT FROM TRUE LIMIT 129) reserved) AS outstanding,
           (SELECT floor(extract(epoch FROM created_at)*1000)::bigint FROM judge_attempts
             WHERE worker_id=node.id ORDER BY created_at DESC LIMIT 1) AS last_claim
         FROM unnest($1::uuid[]) WITH ORDINALITY AS node(id, position) ORDER BY node.position",
            &[&ids],
        )
        .await?;
    config
        .workers
        .iter()
        .zip(rows)
        .map(|(node, row)| {
            Ok(WorkerObservation {
                worker_id: row.get("id"),
                slots: node.slots,
                task_cpu_millicores: node.task_cpu_millicores,
                resource_budget: node.resource_budget,
                outstanding: BoundedCount::new(row.get("outstanding"))?,
                last_claimed_at_unix_ms: row.get("last_claim"),
            })
        })
        .collect()
}

const RETRY_PAGE: usize = 20;

async fn retry_claims(transaction: &Transaction<'_>) -> Result<(Vec<RetryClaim>, bool)> {
    // A higher attempt number proves a retry was claimed. A lease-stop recovery can have
    // no trustworthy cause in the previous report; do not infer one from its timestamps.
    let limit = RETRY_PAGE as i64 + 1;
    let rows = transaction.query(
        "SELECT previous.worker_id AS previous_worker_id, attempt.worker_id,
            attempt.number, floor(extract(epoch FROM attempt.created_at)*1000)::bigint AS claimed_at,
            e.state, CASE WHEN previous.report->>'verdict'='system_error'
              AND previous.report->'cleanup_complete'='true'::jsonb
              THEN previous.report->'failure_code' END AS reason
         FROM judge_attempts attempt
         JOIN judge_attempts previous ON previous.evaluation_id=attempt.evaluation_id
           AND previous.number=attempt.number-1
         JOIN evaluations e ON e.id=attempt.evaluation_id
         WHERE attempt.number>1 ORDER BY attempt.created_at DESC,attempt.id DESC LIMIT $1",
        &[&limit],
    ).await?;
    let truncated = rows.len() > RETRY_PAGE;
    let claims = rows
        .iter()
        .take(RETRY_PAGE)
        .map(|row| RetryClaim {
            previous_worker_id: row.get("previous_worker_id"),
            worker_id: row.get("worker_id"),
            attempt_number: row.get("number"),
            claimed_at_unix_ms: row.get("claimed_at"),
            evaluation_state: row.get("state"),
            reason: row
                .get::<_, Option<serde_json::Value>>("reason")
                .and_then(|value| serde_json::from_value(value).ok()),
        })
        .collect();
    Ok((claims, truncated))
}

pub async fn judge_status(
    database: &Database,
    config: &Config,
    consumer_ready: bool,
) -> Result<JudgeStatus> {
    let mut session = database.session().await?;
    let transaction = read_transaction(&mut session.client).await?;
    let counters = counters(&transaction).await?;
    let workers = workers(&transaction, config).await?;
    let (recent_retries, retries_truncated) = retry_claims(&transaction).await?;
    transaction.commit().await?;
    Ok(JudgeStatus {
        schema_version: 1,
        consumer_ready,
        max_concurrent_jobs: config.admission.max_concurrent_jobs(),
        lease_seconds: config.lease_seconds,
        counters,
        workers,
        recent_retries,
        retries_truncated,
    })
}

pub async fn absent_notification_id(database: &Database) -> Result<uuid::Uuid> {
    let session = database.session().await?;
    for _ in 0..4 {
        let identifier = uuid::Uuid::new_v4();
        if session
            .client
            .query_opt("SELECT 1 FROM evaluations WHERE id=$1", &[&identifier])
            .await?
            .is_none()
        {
            return Ok(identifier);
        }
    }
    Err(Error::Unavailable)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn judge_status_matches_shared_platform_contract() {
        let shared: serde_json::Value = serde_json::from_slice(include_bytes!(
            "../../../../tests/fixtures/contracts/judge-status.valid.json"
        ))
        .unwrap();
        let status: JudgeStatus = serde_json::from_value(shared.clone()).unwrap();
        assert_eq!(serde_json::to_value(status).unwrap(), shared);
    }

    #[test]
    fn truncated_counts_never_become_an_empty_drain_proof() {
        let empty = BoundedCount::new(0).unwrap();
        assert_eq!(empty.count_capped, 0);
        assert!(!empty.truncated);
        let crowded = BoundedCount::new(129).unwrap();
        assert_eq!(crowded.count_capped, 128);
        assert!(crowded.truncated);
        assert!(BoundedCount::new(-1).is_err());
        assert!(BoundedCount::new(130).is_err());
    }
}
