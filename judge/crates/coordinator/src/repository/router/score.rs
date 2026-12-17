//! Routing measurements are independent of contestant performance records.
use super::*;
use std::time::SystemTime;

#[derive(Default)]
struct Samples {
    count: usize,
    runtime: f64,
    rtt: f64,
}

impl Samples {
    fn push(&mut self, run: f64, rtt: f64) {
        let alpha = if self.count == 0 { 1.0 } else { 0.2 };
        self.count += 1;
        self.runtime += alpha * (run.clamp(1., 600_000.) - self.runtime);
        self.rtt += alpha * (rtt.clamp(1., 5000.) - self.rtt);
    }
}

async fn samples(
    t: &Transaction<'_>,
    pool: &[&Node],
    m: &JobManifest,
) -> Result<HashMap<Uuid, Samples>> {
    let ids: Vec<_> = pool.iter().map(|n| n.id).collect();
    let rows = t
        .query(
            "SELECT id,run,rtt,same FROM unnest($1::uuid[]) nodes(id) CROSS JOIN LATERAL (
          SELECT extract(epoch FROM a.health_at-a.ack_at)::float8*1000 AS run,
                 extract(epoch FROM a.ack_at-a.granted_at)::float8*1000 AS rtt,
                 e.problem_version_id=$3 AS same,a.health_at
          FROM judge_attempts a JOIN evaluations e ON e.id=a.evaluation_id
          WHERE a.worker_id=nodes.id AND a.route_class=$2 AND a.health_event='clean'
            AND a.ack_at IS NOT NULL AND a.health_at>statement_timestamp()-interval '1 hour'
          ORDER BY a.health_at DESC LIMIT 32
        ) sample ORDER BY health_at",
            &[&ids, &task_class(m), &m.problem_version_id().as_uuid()],
        )
        .await?;
    let mut all = HashMap::<Uuid, Samples>::new();
    let mut same = HashMap::<Uuid, Samples>::new();
    for r in rows {
        let (id, run, rtt) = (r.get(0), r.get(1), r.get(2));
        all.entry(id).or_default().push(run, rtt);
        if r.get(3) {
            same.entry(id).or_default().push(run, rtt);
        }
    }
    all.extend(same.into_iter().filter(|(_, v)| v.count >= 5));
    all.retain(|_, v| v.count >= 5);
    Ok(all)
}

fn median(mut values: Vec<f64>) -> Option<f64> {
    if values.is_empty() {
        return None;
    }
    values.sort_by(f64::total_cmp);
    Some((values[values.len() / 2] + values[(values.len() - 1) / 2]) / 2.)
}

fn score(
    priority: i16,
    free: f64,
    run: f64,
    rtt: f64,
    weight: i32,
    health: f64,
    retry: bool,
) -> f64 {
    let (a, b, c) = match priority {
        10 | 7 => (0.35, 0.35, 0.30),
        1 => (0.60, 0.30, 0.10),
        _ => (0.50, 0.35, 0.15),
    };
    (a * free.clamp(0., 1.) + b * run + c * rtt)
        * f64::from(weight.clamp(10, 200))
        * (health / 100.)
        * if retry { 0.5 } else { 1. }
}

pub(super) async fn select(
    t: &Transaction<'_>,
    pool: &[&Node],
    e: &Row,
    m: &JobManifest,
    page: &[Row],
) -> Result<usize> {
    let strategy = pool[0].cap.get::<_, String>("strategy");
    let fair = |node: &&Node| (node.cap.get::<_, Option<SystemTime>>("last_grant"), node.id);
    let rotation = pool
        .iter()
        .min_by_key(|n| fair(n))
        .ok_or(Error::Invalid)?
        .index;
    if strategy == "fair" || strategy == "immediate" || pool.len() == 1 {
        return Ok(rotation);
    }
    let stats = samples(t, pool, m).await?;
    let healthy: Vec<_> = pool
        .iter()
        .filter(|n| n.cap.get::<_, f64>("health_score") >= 99.)
        .filter_map(|n| stats.get(&n.id))
        .collect();
    let runtime = median(healthy.iter().map(|s| s.runtime).collect());
    let rtt = median(healthy.iter().map(|s| s.rtt).collect());
    let previous = e.get::<_, Option<Uuid>>("retry_worker");
    let mut ranking = Vec::new();
    for n in pool {
        let sample = stats.get(&n.id);
        let speed = runtime
            .zip(sample)
            .map_or(0.5, |(base, s)| base / (base + s.runtime));
        let latency = rtt
            .zip(sample)
            .map_or(0.5, |(base, s)| base / (base + s.rtt));
        let free =
            n.cap.get::<_, i64>("free_slots") as f64 / n.cap.get::<_, i64>("ready_slots") as f64;
        let value = score(
            e.get("priority"),
            free,
            speed,
            latency,
            n.cap.get("weight"),
            n.cap.get("health_score"),
            previous == Some(n.id),
        );
        let scarce = page
            .iter()
            .any(|other| other.get::<_, Vec<Uuid>>("matches") == [n.id]);
        ranking.push((value, scarce, *n));
    }
    ranking.sort_by(|a, b| b.0.total_cmp(&a.0));
    let best = ranking[0].0;
    let preferred = ranking
        .iter()
        .take_while(|r| r.0 >= best * 0.97)
        .min_by_key(|(_, scarce, n)| (*scarce, fair(n)))
        .ok_or(Error::Invalid)?
        .2;
    // Reserve a real ordinary job for a cooled node. Otherwise a healthy
    // competitor could prevent it ever collecting its recovery sample.
    let chosen = if e.get::<_, i16>("priority") == 4 && previous.is_none() {
        pool.iter()
            .filter(|n| n.cap.get::<_, String>("circuit") == "half_open")
            .min_by_key(|n| fair(n))
            .copied()
            .unwrap_or(preferred)
    } else {
        preferred
    };
    let order: Vec<_> = ranking.iter().map(|(value, _, n)| (n.id, *value)).collect();
    tracing::info!(target:"kf_coordinator::router",%strategy,
        evaluation=%m.evaluation_id().as_uuid(),group=?e.get::<_,Option<String>>("judge_node_group"),
        ?order,preferred=%chosen.id,rotation=%pool.iter().find(|n|n.index==rotation).ok_or(Error::Invalid)?.id,
        "feasible candidates");
    Ok(if strategy == "score" {
        chosen.index
    } else {
        rotation
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn same_task_retry_changes_the_preferred_node() {
        let a = score(4, 0.5, 0.6, 0.8, 100, 100., false);
        let b = score(4, 1., 0.5, 0.4, 100, 80., false);
        let retry = score(4, 1., 0.5, 0.4, 100, 80., true);
        assert!((a - 58.).abs() < 1e-9 && (b - 58.8).abs() < 1e-9 && (retry - 29.4).abs() < 1e-9);
    }
}
