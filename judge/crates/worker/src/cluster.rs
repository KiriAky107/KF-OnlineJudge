//! Managed-worker admission, heartbeat telemetry and verified artifact cache.

use kf_contracts::{
    judge_nodes::{Capabilities, Heartbeat, NodeStatus},
    judging::{ArtifactReference, Digest},
    judging_v2::{AdmissionPolicy, JudgeMode, Language},
    judging_versions::NodeAdmission,
};
use std::{
    collections::VecDeque,
    fs,
    path::Path,
    process::Command,
    sync::{
        Mutex,
        atomic::{AtomicBool, AtomicU32, Ordering},
    },
    time::Instant,
};

#[derive(Default)]
pub(crate) struct Managed {
    pub session: std::sync::OnceLock<kf_contracts::judge_control::NodeRegistered>,
    pub policy: Mutex<Option<kf_contracts::judge_control::NodePolicy>>,
    pub factory: std::sync::OnceLock<(Digest, u32)>,
    pub online: AtomicBool,
    pub heartbeat_deadline: Mutex<Option<Instant>>,
    pub active: AtomicU32,
    pub next_claim: Mutex<Option<Instant>>,
    pub cache: Mutex<ArtifactCache>,
}

impl Managed {
    pub fn observe(&self, status: NodeStatus) {
        self.online
            .store(status == NodeStatus::Online, Ordering::Release);
    }

    pub fn session_live(&self) -> bool {
        self.session.get().is_none()
            || self
                .heartbeat_deadline
                .lock()
                .is_ok_and(|d| d.is_some_and(|at| Instant::now() < at))
    }

    pub fn can_claim(&self, drain: &AtomicBool) -> bool {
        self.online.load(Ordering::Acquire) && !drain.load(Ordering::Acquire) && self.session_live()
    }

    pub fn active_job(&self) -> ActiveJob<'_> {
        self.active.fetch_add(1, Ordering::Relaxed);
        ActiveJob(&self.active)
    }
}

pub(crate) struct ActiveJob<'a>(&'a AtomicU32);
impl Drop for ActiveJob<'_> {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Relaxed);
    }
}

const CACHE_BYTES: usize = 64 * 1024 * 1024;
const CACHE_FILES: usize = 256;

#[derive(Default)]
pub(crate) struct ArtifactCache {
    items: VecDeque<(Digest, Vec<u8>)>,
    bytes: usize,
    hits: u64,
    reads: u64,
}

impl ArtifactCache {
    pub fn read(&mut self, reference: &ArtifactReference) -> Option<Vec<u8>> {
        self.reads += 1;
        let position = self.items.iter().position(|(digest, data)| {
            *digest == reference.digest && data.len() as u64 == reference.bytes
        })?;
        let entry = self.items.remove(position)?;
        let data = entry.1.clone();
        self.items.push_back(entry);
        self.hits += 1;
        Some(data)
    }

    pub fn insert_verified(&mut self, digest: Digest, data: &[u8]) {
        if data.len() > CACHE_BYTES || self.items.iter().any(|(key, _)| *key == digest) {
            return;
        }
        while self.bytes + data.len() > CACHE_BYTES || self.items.len() >= CACHE_FILES {
            if let Some((_, evicted)) = self.items.pop_front() {
                self.bytes -= evicted.len();
            }
        }
        self.items.push_back((digest, data.to_vec()));
        self.bytes += data.len();
    }

    fn hit_pct(&self) -> Option<f64> {
        (self.reads > 0).then(|| self.hits as f64 * 100.0 / self.reads as f64)
    }
}

#[derive(Default)]
pub(crate) struct Telemetry {
    previous_cpu: Option<(u64, u64)>,
}

impl Telemetry {
    fn cpu(&mut self) -> Option<f64> {
        let line = fs::read_to_string("/proc/stat").ok()?;
        let ticks: Vec<u64> = line
            .lines()
            .next()?
            .split_whitespace()
            .skip(1)
            .take(8)
            .map(str::parse)
            .collect::<Result<_, _>>()
            .ok()?;
        let idle = ticks.get(3)? + ticks.get(4)?;
        let total: u64 = ticks.iter().sum();
        let (old_total, old_idle) = self.previous_cpu.replace((total, idle))?;
        let delta = total.checked_sub(old_total)?;
        let idle_delta = idle.checked_sub(old_idle)?.min(delta);
        (delta > 0).then(|| 100.0 * (delta - idle_delta) as f64 / delta as f64)
    }

    pub fn sample(
        &mut self,
        config: &crate::consumer::Config,
        managed: &Managed,
        ready: bool,
        draining: bool,
    ) -> Heartbeat {
        let (legacy, multi): (bool, Option<&AdmissionPolicy>) = match &config.admission {
            NodeAdmission::Legacy(_) => (true, None),
            NodeAdmission::Multi(policy) => (false, Some(policy)),
            NodeAdmission::Registry(registry) => {
                (registry.legacy.is_some(), registry.multi_runtime.as_ref())
            }
        };
        let mut languages = if legacy {
            vec![Language::C17, Language::Cpp20]
        } else {
            Vec::new()
        };
        if let Some(policy) = multi {
            for capability in &policy.capabilities {
                if !languages.contains(&capability.language) {
                    languages.push(capability.language);
                }
            }
        }
        let mut versions = Vec::new();
        if legacy {
            versions.push(1);
        }
        if multi.is_some() {
            versions.push(2);
        }
        let memory = memory_mb();
        Heartbeat {
            max_concurrency: config.slots(),
            active_jobs: managed.active.load(Ordering::Relaxed),
            cpu_usage_pct: self.cpu(),
            memory_used_mb: memory.map(|(used, _)| used),
            memory_total_mb: memory.map(|(_, total)| total),
            supported_languages: languages,
            supports_spj: multi.is_some_and(|p| p.checker_modes.contains(&JudgeMode::Spj)),
            supports_interactive: multi
                .is_some_and(|p| p.checker_modes.contains(&JudgeMode::Interactive)),
            capabilities: Capabilities {
                tags: config.node_tags.clone(),
                file_io: multi.is_some(),
                ready,
                manifest_versions: versions,
                disk_free_mb: disk_free_mb(&config.staging),
                cache_hit_pct: managed.cache.lock().ok().and_then(|cache| cache.hit_pct()),
            },
            version: env!("CARGO_PKG_VERSION").into(),
            draining,
        }
    }
}

fn memory_mb() -> Option<(u64, u64)> {
    let data = fs::read_to_string("/proc/meminfo").ok()?;
    let value = |key| -> Option<u64> {
        data.lines()
            .find_map(|line| line.strip_prefix(key))?
            .split_whitespace()
            .next()?
            .parse()
            .ok()
    };
    let total = value("MemTotal:")?;
    let available = value("MemAvailable:")?;
    Some((total.saturating_sub(available) / 1024, total / 1024))
}

fn disk_free_mb(path: &Path) -> Option<u64> {
    let output = Command::new("/usr/bin/df")
        .args(["-Pk", "--"])
        .arg(path)
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    let available: u64 = std::str::from_utf8(&output.stdout)
        .ok()?
        .lines()
        .nth(1)?
        .split_whitespace()
        .nth(3)?
        .parse()
        .ok()?;
    Some(available / 1024)
}

#[cfg(test)]
mod tests {
    use super::*;
    use kf_contracts::judge_nodes::{Heartbeat, HeartbeatReply};

    #[test]
    fn drain_closes_claim_admission_without_cancelling_active_work() {
        let payload: Heartbeat = serde_json::from_slice(include_bytes!(
            "../../../../tests/fixtures/contracts/judge-node-heartbeat.valid.json"
        ))
        .unwrap();
        assert!(payload.capabilities.ready);
        let reply: HeartbeatReply = serde_json::from_str(r#"{"status":"draining"}"#).unwrap();
        let worker = Managed::default();
        let drain = AtomicBool::new(false);
        worker.observe(NodeStatus::Online);
        assert!(worker.can_claim(&drain));
        let job = worker.active_job();
        worker.observe(reply.status);
        assert!(!worker.can_claim(&drain));
        assert_eq!(worker.active.load(Ordering::Relaxed), 1);
        drop(job);
        assert_eq!(worker.active.load(Ordering::Relaxed), 0);
        worker.observe(NodeStatus::Online);
        assert!(worker.can_claim(&drain));
        drain.store(true, Ordering::Release);
        assert!(!worker.can_claim(&drain));
    }
}
