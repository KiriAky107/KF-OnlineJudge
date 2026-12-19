//! Session registration. Observation is the default. Dynamic pulls require explicit opt-in.
mod control;
mod smoke;
use super::{Config, Managed, Remote, Telemetry, error};
use kf_contracts::{
    judge_control::{
        Action, AuthMode, ClaimState, ControlVersion, Mode, NodeCommand, NodePulse, NodeRegister,
        NodeRegistered, PulseReply, RegistrationExpired, RegistrationRetryMismatch, ResourceBudget,
        RouterPull, RouterReconcile, RouterReconciled, WorkerCapabilities,
    },
    judging::{Digest, Identifier, LeaseToken, decode_wire},
    judging_v2::JudgeMode,
};
use kf_sandbox::factory::{FactoryBusy, FactoryClient};
use serde::{Deserialize, Serialize};
use sha2::{Digest as _, Sha256};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    sync::atomic::{AtomicBool, Ordering},
    time::{Duration, Instant},
};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Settings {
    #[serde(default)]
    pull_enabled: bool,
    #[serde(default)]
    supported_actions: Vec<Action>,
    identity_dir: PathBuf,
    hostname: String,
    region: String,
    task_cpu_millicores: u64,
    resource_budget: ResourceBudget,
    runtime_catalog_digest: Digest,
    requested_weight: u32,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Identity {
    worker_id: Identifier,
    token: LeaseToken,
    epoch: u64,
    pending: Option<PendingRegistration>,
}

#[derive(Serialize, Deserialize)]
#[serde(untagged)]
enum PendingRegistration {
    Request(Box<NodeRegister>),
    // Upgrade a pre-journal identity on its first replay.
    Legacy(Identifier, Identifier),
}
pub(super) struct PrivateIdentity {
    directory: File,
    state: Identity,
}

fn id() -> Identifier {
    uuid::Uuid::new_v4()
        .to_string()
        .try_into()
        .expect("nonzero UUID")
}

fn private(path: &Path) -> io::Result<Vec<u8>> {
    let limit = if path.file_name().is_some_and(|name| name == "identity.json") {
        kf_contracts::judging::MAX_WIRE_BYTES as u64 + 4096
    } else {
        4096
    };
    let meta = fs::symlink_metadata(path)?;
    if !meta.is_file() || meta.nlink() != 1 || meta.mode() & 0o777 != 0o600 || meta.len() > limit {
        return Err(error());
    }
    fs::read(path)
}

fn save(directory: &File, dir: &Path, state: &Identity) -> io::Result<()> {
    persist(directory, dir, "identity.json", state)
}

fn persist(directory: &File, dir: &Path, name: &str, state: &impl Serialize) -> io::Result<()> {
    let temp = dir.join("identity.tmp");
    if temp.try_exists()? {
        fs::remove_file(&temp)?;
    }
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&temp)?;
    file.write_all(&serde_json::to_vec(state).map_err(|_| error())?)?;
    file.sync_all()?;
    fs::rename(temp, dir.join(name))?;
    directory.sync_all()
}

pub(super) fn load(bytes: &[u8]) -> io::Result<Config> {
    if let Ok(config) = serde_json::from_slice::<Config>(bytes)
        && config.shadow_registration.is_none()
    {
        return Ok(config);
    }
    let mut value: serde_json::Value = serde_json::from_slice(bytes).map_err(|_| error())?;
    let Some(shadow) = value.get("shadow_registration") else {
        return Err(error());
    };
    let settings: Settings = serde_json::from_value(shadow.clone()).map_err(|_| error())?;
    let dir = &settings.identity_dir;
    let meta = fs::symlink_metadata(dir)?;
    if !dir.is_absolute()
        || !meta.is_dir()
        || meta.mode() & 0o777 != 0o700
        || value.get("service_token").is_some()
    {
        return Err(error());
    }
    let directory = File::open(dir)?;
    directory.try_lock().map_err(|_| error())?;
    let path = dir.join("identity.json");
    let supplied = value.get("node_id").or(value.get("worker_id"));
    let worker_id = supplied
        .cloned()
        .map(serde_json::from_value::<Identifier>)
        .transpose()
        .map_err(|_| error())?;
    let token = value
        .get("node_token")
        .cloned()
        .map(serde_json::from_value::<LeaseToken>)
        .transpose()
        .map_err(|_| error())?;
    let state = if path.try_exists()? {
        let stored: Identity = serde_json::from_slice(&private(&path)?).map_err(|_| error())?;
        if worker_id.is_some_and(|i| i != stored.worker_id)
            || token.is_some_and(|t| t != stored.token)
        {
            return Err(error());
        }
        stored
    } else {
        let token = match token {
            Some(t) if worker_id.is_some() && !dir.join("ticket").try_exists()? => t,
            None if dir.join("ticket").try_exists()? => {
                let mut random = [0u8; 32];
                File::open("/dev/urandom")?.read_exact(&mut random)?;
                serde_json::from_value(serde_json::Value::String(format!(
                    "{:x}",
                    Sha256::digest(random)
                )))
                .map_err(|_| error())?
            }
            _ => return Err(error()),
        };
        let new = Identity {
            worker_id: worker_id.unwrap_or_else(id),
            token,
            epoch: 0,
            pending: None,
        };
        save(&directory, dir, &new)?;
        new
    };
    if worker_id.is_none() {
        value["worker_id"] = serde_json::json!(state.worker_id);
    }
    value["node_token"] = serde_json::json!(state.token);
    let mut config: Config = serde_json::from_value(value).map_err(|_| error())?;
    if config.allow_insecure_http
        || dir.starts_with(&config.staging)
        || (!settings.supported_actions.is_empty()
            && [
                config
                    .heartbeat_url
                    .as_ref()
                    .unwrap_or(&config.platform_url),
                &config.coordinator_url,
            ]
            .iter()
            .any(|url| !url.starts_with("https://")))
    {
        return Err(error());
    }
    config.identity = Some(PrivateIdentity { directory, state });
    Ok(config)
}

fn sha(bytes: &[u8]) -> Digest {
    format!("{:x}", Sha256::digest(bytes))
        .try_into()
        .expect("sha256 hex")
}

fn sample_health<T>(
    mut inspect: impl FnMut() -> io::Result<T>,
    sleep: impl Fn(Duration),
) -> io::Result<T> {
    // The factory limits observations to one per second. A transport-level
    // WouldBlock, refusal or bad peer is not an authenticated Busy reply.
    for _ in 0..2 {
        match inspect() {
            Err(e) if e.get_ref().is_some_and(|cause| cause.is::<FactoryBusy>()) => {
                sleep(Duration::from_millis(1100));
            }
            result => return result,
        }
    }
    inspect()
}

fn capabilities(
    c: &Config,
    settings: &Settings,
    managed: &Managed,
) -> io::Result<WorkerCapabilities> {
    let factory = FactoryClient::new(c.socket.clone());
    let health = sample_health(|| factory.health(), std::thread::sleep)?;
    let sample = Telemetry::default().sample(c, managed, false, false);
    let mut modes = vec![];
    if sample.supports_spj {
        modes.push(JudgeMode::Spj)
    }
    if sample.supports_interactive {
        modes.push(JudgeMode::Interactive)
    }
    Ok(WorkerCapabilities {
        capacity_slots: c.slots(),
        factory_max_runs: health.max_concurrent_runs,
        task_cpu_millicores: settings.task_cpu_millicores,
        resource_budget: settings.resource_budget.clone(),
        admission: c.admission.clone(),
        manifest_versions: sample.capabilities.manifest_versions,
        supported_languages: sample.supported_languages,
        checker_modes: modes,
        supported_actions: settings.supported_actions.clone(),
        file_io: sample.capabilities.file_io,
        factory_config_digest: health
            .configuration_sha256
            .try_into()
            .map_err(|_| error())?,
        runtime_catalog_digest: settings.runtime_catalog_digest.clone(),
    })
}

impl PrivateIdentity {
    // Only an authenticated, exact expired replay can confirm a lost epoch.
    // Persist each complete request before sending it, including its successor.
    fn register(
        &self,
        dir: &Path,
        mut next: NodeRegister,
        mut send: impl FnMut(&NodeRegister) -> io::Result<RegistrationResponse>,
    ) -> io::Result<NodeRegistered> {
        let ticket = dir.join("ticket");
        let mut body = match &self.state.pending {
            Some(PendingRegistration::Request(body)) => *body.clone(),
            Some(PendingRegistration::Legacy(reg, instance)) => NodeRegister {
                registration_id: *reg,
                instance_id: *instance,
                ..next.clone()
            },
            None => next.clone(),
        };
        if body.worker_id != self.state.worker_id || body.previous_epoch != self.state.epoch {
            return Err(error());
        }
        let mut state = Identity {
            worker_id: self.state.worker_id,
            token: self.state.token.clone(),
            epoch: self.state.epoch,
            pending: None,
        };
        for successor in [false, true] {
            body.validate().map_err(|_| error())?;
            state.pending = Some(PendingRegistration::Request(Box::new(body.clone())));
            save(&self.directory, dir, &state)?;
            let response = if body.auth_mode == AuthMode::Enroll && self.state.pending.is_some() {
                // The ticket might already be spent. Its long-term credential
                // queries the identical fingerprint without changing the journal.
                let query = NodeRegister {
                    auth_mode: AuthMode::Resume,
                    new_token_hash: None,
                    ..body.clone()
                };
                match send(&query)? {
                    RegistrationResponse::Unauthorized => send(&body)?,
                    response => response,
                }
            } else {
                send(&body)?
            };
            match response {
                RegistrationResponse::RetryMismatch(proof)
                    if proof.node_id == body.worker_id
                        && proof.registration_id == body.registration_id
                        && proof.instance_id == body.instance_id
                        && proof.previous_epoch == body.previous_epoch
                        && proof.required_retries > body.capabilities.admission.max_retries() =>
                {
                    // A bound refusal leaves the ticket and epoch intact. A corrected
                    // configuration can now supply a new request after restart.
                    state.pending = None;
                    save(&self.directory, dir, &state)?;
                    return Err(io::Error::other(format!(
                        "node admission must allow at least {} retries",
                        proof.required_retries
                    )));
                }
                RegistrationResponse::Expired(proof)
                    if !successor
                        && self.state.pending.is_some()
                        && proof.node_id == body.worker_id
                        && proof.registration_id == body.registration_id
                        && proof.instance_id == body.instance_id
                        && proof.session_epoch == body.previous_epoch + 1 =>
                {
                    state.epoch = proof.session_epoch;
                    next.auth_mode = AuthMode::Resume;
                    next.new_token_hash = None;
                    next.previous_epoch = proof.session_epoch;
                    body = next.clone();
                }
                RegistrationResponse::Registered(reply)
                    if reply.node_id == body.worker_id
                        && reply.instance_id == body.instance_id
                        && reply.session_epoch == body.previous_epoch + 1
                        && reply.capability_digest
                            == sha(&body
                                .capabilities
                                .canonical_bytes()
                                .map_err(|_| error())?)
                        && reply.heartbeat_interval_ms == 5000
                        && reply.heartbeat_ttl_ms == 15000 =>
                {
                    state.epoch = reply.session_epoch;
                    state.pending = None;
                    save(&self.directory, dir, &state)?;
                    if ticket.try_exists()? {
                        fs::remove_file(ticket)?;
                    }
                    // A config change during recovery needs a fresh registration.
                    if body.capabilities != next.capabilities
                        || body.tags != next.tags
                        || body.hostname != next.hostname
                        || body.region != next.region
                        || body.worker_version != next.worker_version
                        || body.requested_weight != next.requested_weight
                    {
                        return Err(error());
                    }
                    return Ok(reply);
                }
                _ => return Err(error()),
            }
        }
        Err(error())
    }
}

enum RegistrationResponse {
    Registered(NodeRegistered),
    Expired(RegistrationExpired),
    RetryMismatch(RegistrationRetryMismatch),
    Unauthorized,
}

fn register(
    c: &Config,
    settings: &Settings,
    remote: &Remote,
    base: &str,
    cap: WorkerCapabilities,
) -> io::Result<NodeRegistered> {
    let private_id = c.identity.as_ref().ok_or_else(error)?;
    let dir = &settings.identity_dir;
    let ticket = dir.join("ticket");
    let enrolling = private_id.state.epoch == 0 && ticket.try_exists()?;
    let body = NodeRegister {
        control_version: ControlVersion,
        auth_mode: if enrolling {
            AuthMode::Enroll
        } else {
            AuthMode::Resume
        },
        new_token_hash: enrolling.then(|| sha(remote.service.as_bytes())),
        registration_id: id(),
        instance_id: id(),
        worker_id: c.worker_id,
        previous_epoch: private_id.state.epoch,
        hostname: settings.hostname.clone(),
        region: settings.region.clone(),
        worker_version: env!("CARGO_PKG_VERSION").into(),
        capabilities: cap,
        tags: c.node_tags.clone(),
        requested_weight: settings.requested_weight,
    };
    private_id.register(dir, body, |body| {
        let bytes;
        let token = if body.auth_mode == AuthMode::Enroll {
            bytes = private(&ticket)?;
            let secret = std::str::from_utf8(&bytes).map_err(|_| error())?.trim();
            Digest::try_from(secret.to_owned()).map_err(|_| error())?;
            secret
        } else {
            &remote.service
        };
        // A just-stopped predecessor can remain live for one TTL. Wait with
        // the same request; a generic conflict is never evidence of a commit.
        let deadline = Instant::now() + Duration::from_secs(16);
        loop {
            let response = remote
                .client
                .post(format!("{base}/register"))
                .bearer_auth(token)
                .json(body)
                .send()
                .map_err(|_| error())?;
            match response.status().as_u16() {
                401 => return Ok(RegistrationResponse::Unauthorized),
                409 if body.auth_mode == AuthMode::Resume && Instant::now() < deadline => {
                    std::thread::sleep(Duration::from_secs(4));
                }
                status @ (410 | 412) => {
                    let mut bytes = vec![];
                    response.take(4097).read_to_end(&mut bytes)?;
                    if bytes.len() > 4096 {
                        return Err(error());
                    }
                    if status == 412 {
                        return Ok(RegistrationResponse::RetryMismatch(
                            decode_wire(&bytes).map_err(|_| error())?,
                        ));
                    }
                    if body.auth_mode != AuthMode::Resume {
                        return Err(error());
                    }
                    return Ok(RegistrationResponse::Expired(
                        decode_wire(&bytes).map_err(|_| error())?,
                    ));
                }
                200 | 201 => {
                    return Ok(RegistrationResponse::Registered(
                        decode_wire(&Remote::bytes(response, 4096)?).map_err(|_| error())?,
                    ));
                }
                _ => return Err(error()),
            }
        }
    })
}

pub(super) fn observe(
    c: &Config,
    settings: &Settings,
    remote: &Remote,
    stop: &AtomicBool,
    drain: &AtomicBool,
) -> io::Result<()> {
    let managed = remote.managed.as_deref().ok_or_else(error)?;
    let origin = c
        .heartbeat_url
        .as_ref()
        .unwrap_or(&c.platform_url)
        .trim_end_matches('/');
    let base = format!("{origin}/api/v1/internal/judge-nodes");
    let cap = capabilities(c, settings, managed)?;
    let factory = cap.factory_config_digest.clone();
    let runs = cap.factory_max_runs;
    let session = register(c, settings, remote, &base, cap)?;
    managed.factory.set((factory, runs)).map_err(|_| error())?;
    managed.session.set(session).map_err(|_| error())?;
    let node_url = format!("{base}/{}", c.worker_id.as_uuid());
    let (tx, rx) = std::sync::mpsc::sync_channel(1);
    let gate = std::sync::RwLock::new(());
    let runtime = tokio::runtime::Handle::current();
    let channel = control::Channel {
        c,
        remote,
        managed,
        settings,
        gate: &gate,
        stop,
        drain,
        url: &node_url,
        recovered: AtomicBool::new(false),
    };
    let result = std::thread::scope(|scope| {
        if settings.pull_enabled {
            for slot in 0..c.slots() {
                let gate = &gate;
                let runtime = &runtime;
                scope.spawn(move || {
                    let _entered = runtime.enter();
                    super::managed_slot(c, remote, managed, stop, drain, gate, slot);
                });
            }
        }
        // Even a node that disabled diagnostics may owe an older session a stop proof.
        scope.spawn(|| channel.listen(rx));
        let result = heartbeat(&channel, &tx);
        managed.online.store(false, Ordering::Release);
        stop.store(true, Ordering::Release);
        result
    });
    if settings.pull_enabled {
        let _ = remote.reconcile(c);
    }
    result
}

fn retry_pulse(
    managed: &Managed,
    stop: &AtomicBool,
    body: &NodePulse,
    deadline: Instant,
    mut send: impl FnMut(&NodePulse, Duration) -> io::Result<Option<PulseReply>>,
    sleep: impl Fn(Duration),
) -> io::Result<PulseReply> {
    let mut backoff = 150;
    loop {
        let remaining = deadline.saturating_duration_since(Instant::now());
        if stop.load(Ordering::Acquire) || remaining.is_zero() {
            return Err(error());
        }
        match send(body, remaining) {
            Ok(Some(reply)) if Instant::now() < deadline => return Ok(reply),
            Ok(None) => {
                managed.online.store(false, Ordering::Release);
                let jitter = uuid::Uuid::new_v4().as_u128() as u64 % backoff;
                sleep(
                    Duration::from_millis(backoff + jitter)
                        .min(deadline.saturating_duration_since(Instant::now())),
                );
                backoff = (backoff * 2).min(1000);
            }
            _ => {
                managed.online.store(false, Ordering::Release);
                return Err(error());
            }
        }
    }
}

fn heartbeat(
    channel: &control::Channel<'_>,
    commands: &std::sync::mpsc::SyncSender<NodeCommand>,
) -> io::Result<()> {
    let control::Channel {
        c,
        remote,
        managed,
        url,
        stop,
        drain,
        gate,
        settings,
        ref recovered,
    } = *channel;
    let pull_enabled = settings.pull_enabled;
    let session = managed.session.get().ok_or_else(error)?;
    let mut telemetry = Telemetry::default();
    let mut rtt = None;
    let mut revision = 0;
    let ttl = Duration::from_millis(session.heartbeat_ttl_ms);
    let mut deadline = Instant::now() + ttl;
    let mut notified = false;
    for seq in 1.. {
        if stop.load(Ordering::Acquire) {
            break;
        }
        // A restarted node may have disabled pulls with an old stop still
        // outstanding. Only reconcile without a slot loop, under the same gate.
        let clear = match remote.pending(false) {
            Ok(pending) if pending.is_empty() => true,
            Ok(_) if !pull_enabled => gate
                .try_write()
                .is_ok_and(|_guard| remote.reconcile(c).unwrap_or(false)),
            _ => false,
        };
        let ready =
            clear && recovered.load(Ordering::Acquire) && remote.factory_available(c, false);
        let local_draining = drain.load(Ordering::Acquire);
        let sample = telemetry.sample(c, managed, ready, local_draining);
        let body = NodePulse {
            control_version: ControlVersion,
            instance_id: session.instance_id,
            session_epoch: session.session_epoch,
            heartbeat_seq: seq,
            capability_digest: session.capability_digest.clone(),
            ready,
            pull_enabled,
            local_draining,
            active_jobs: sample.active_jobs,
            idle_slots: c.slots() - sample.active_jobs,
            applied_policy_revision: revision,
            heartbeat_rtt_ms: rtt,
            cpu_usage_pct: sample.cpu_usage_pct.map(|n| n.round() as u8),
            memory_used_mb: sample.memory_used_mb,
            memory_total_mb: sample.memory_total_mb,
            disk_free_mb: sample.capabilities.disk_free_mb,
            cache_hit_pct: sample.capabilities.cache_hit_pct.map(|n| n.round() as u8),
        };
        let start = Instant::now();
        let reply = retry_pulse(
            managed,
            stop,
            &body,
            deadline,
            |body, remaining| {
                let Ok(response) = remote
                    .client
                    .post(format!("{url}/heartbeat-v2"))
                    .bearer_auth(&remote.service)
                    .timeout(remaining.min(c.control_timeout()?))
                    .json(body)
                    .send()
                else {
                    return Ok(None);
                };
                if matches!(response.status().as_u16(), 401 | 403 | 409 | 410 | 422) {
                    return Err(error());
                }
                Ok(Remote::bytes(response, 4096)
                    .ok()
                    .and_then(|bytes| decode_wire(&bytes).ok()))
            },
            std::thread::sleep,
        )?;
        // Duplicate samples do not refresh heartbeat_at on the server. Measure
        // from the first send, even when its response was lost.
        deadline = start + ttl;
        if reply.reregister
            || reply.policy.node_id != c.worker_id
            || reply.policy.session_epoch != session.session_epoch
            || reply.policy.policy_revision < revision
        {
            return Err(error());
        }
        {
            let mut applied = managed.policy.lock().map_err(|_| error())?;
            if reply.policy.policy_revision == revision && applied.as_ref() != Some(&reply.policy) {
                return Err(error());
            }
            revision = reply.policy.policy_revision;
            *managed.heartbeat_deadline.lock().map_err(|_| error())? = Some(deadline);
            let online = ready
                && recovered.load(Ordering::Acquire)
                && reply.policy.desired_mode == Mode::Online
                && body.applied_policy_revision == revision
                && reply.status == kf_contracts::judge_nodes::NodeStatus::Online;
            *applied = Some(reply.policy);
            managed.online.store(online, Ordering::Release);
        }
        if !notified && ready && body.applied_policy_revision == revision && !local_draining {
            super::notify_ready()?;
            notified = true;
        }
        if let Some(command) = reply.command {
            let _ = commands.try_send(command);
        }
        rtt = Some(start.elapsed().as_millis() as u64);
        for _ in 0..session.heartbeat_interval_ms / 100 {
            if stop.load(Ordering::Acquire)
                || start.elapsed() >= Duration::from_millis(session.heartbeat_interval_ms)
            {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
    Ok(())
}

// On an ambiguous response never mint another request key for this slot
// until the Coordinator confirms closure. A committed token cannot be reissued.
pub(super) fn pull(
    remote: &Remote,
    managed: &Managed,
    session: &NodeRegistered,
    slot: u32,
    control_timeout_ms: u64,
    uncertain: &mut Option<Identifier>,
) -> io::Result<Option<reqwest::blocking::Response>> {
    let policy = managed
        .policy
        .lock()
        .map_err(|_| error())?
        .clone()
        .ok_or_else(error)?;
    if policy.desired_mode != Mode::Online || slot >= policy.max_concurrency {
        return Ok(None);
    }
    if let Some(key) = *uncertain {
        let query = RouterReconcile {
            control_version: ControlVersion,
            instance_id: session.instance_id,
            claim_request_id: key,
        };
        let reply: RouterReconciled = decode_wire(&Remote::bytes(
            remote.post("/internal/router/reconcile", &query, None)?,
            4096,
        )?)
        .map_err(|_| error())?;
        if reply.instance_id != session.instance_id || reply.claim_request_id != key {
            return Err(error());
        }
        match reply.state {
            ClaimState::Committed => return Ok(None),
            ClaimState::Closed => *uncertain = None,
            ClaimState::Unknown => {}
        }
    }
    if !managed.online.load(Ordering::Acquire) || !managed.session_live() {
        return Ok(None);
    }
    let request = RouterPull {
        control_version: ControlVersion,
        instance_id: session.instance_id,
        capability_digest: session.capability_digest.clone(),
        applied_policy_revision: policy.policy_revision,
        slot_index: slot,
        claim_request_id: *uncertain.get_or_insert_with(id),
        // Leave a full second for connect, RTT, dispatch and commit.
        wait_ms: control_timeout_ms.saturating_sub(1000).min(500) as u32,
    };
    let response = remote.post("/internal/router/pull", &request, None)?;
    if response.status().as_u16() == 204 {
        *uncertain = None;
    }
    Ok(Some(response))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture<T: serde::de::DeserializeOwned>(name: &str) -> T {
        let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../tests/fixtures/contracts");
        decode_wire(&fs::read(dir.join(format!("judge-{name}.valid.json"))).unwrap()).unwrap()
    }

    #[test]
    fn two_lost_commits_replay_the_exact_successor_from_disk() {
        use std::os::unix::fs::DirBuilderExt;
        let dir = std::env::temp_dir().join(format!("kf-identity-{}", id().as_uuid()));
        fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
        let initial: NodeRegister = fixture("node-register");
        let state = Identity {
            worker_id: initial.worker_id,
            token: serde_json::from_value(serde_json::json!("a".repeat(64))).unwrap(),
            epoch: 0,
            pending: None,
        };
        let directory = File::open(&dir).unwrap();
        save(&directory, &dir, &state).unwrap();
        let restart = || PrivateIdentity {
            directory: File::open(&dir).unwrap(),
            state: serde_json::from_slice(&private(&dir.join("identity.json")).unwrap()).unwrap(),
        };
        let fresh = || NodeRegister {
            registration_id: id(),
            instance_id: id(),
            ..initial.clone()
        };
        let mut short = initial.clone();
        let kf_contracts::judging_versions::NodeAdmission::Legacy(policy) =
            &mut short.capabilities.admission
        else {
            panic!()
        };
        policy.max_retries = 0;
        let refusal = restart().register(&dir, short, |_| {
            Ok(RegistrationResponse::RetryMismatch(fixture(
                "registration-retry-mismatch",
            )))
        });
        assert!(refusal.is_err());
        assert!(restart().state.pending.is_none());
        assert_eq!(restart().state.epoch, 0);
        let mut commits = Vec::new();
        let mut server = |request: &NodeRegister| {
            if let Some(committed) = commits.last() {
                if request.previous_epoch == 0 {
                    assert_eq!(request.registration_id, initial.registration_id);
                    assert_eq!(request.auth_mode, AuthMode::Resume);
                    return Ok(RegistrationResponse::Expired(fixture(
                        "registration-expired",
                    )));
                }
                if commits.len() == 2 {
                    assert_eq!(request, committed);
                    return Ok(RegistrationResponse::Registered(NodeRegistered {
                        instance_id: request.instance_id,
                        session_epoch: 2,
                        ..fixture("node-registered")
                    }));
                }
            }
            let saved = restart().state;
            let Some(PendingRegistration::Request(pending)) = saved.pending else {
                panic!()
            };
            assert_eq!(*pending, *request);
            assert_eq!(saved.epoch, request.previous_epoch);
            commits.push(request.clone());
            Err(error())
        };
        assert!(
            restart()
                .register(&dir, initial.clone(), &mut server)
                .is_err()
        );
        assert!(restart().register(&dir, fresh(), &mut server).is_err());
        let reply = restart().register(&dir, fresh(), &mut server).unwrap();
        assert_eq!(commits.len(), 2);
        assert_eq!(reply.instance_id, commits[1].instance_id);
        let after = restart().state;
        assert_eq!(after.epoch, 2);
        assert!(after.pending.is_none());
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn pulse_retry_suspends_claims_without_changing_the_sample_or_extending_ttl() {
        let managed = Managed::default();
        managed.session.set(fixture("node-registered")).unwrap();
        let deadline = Instant::now() + Duration::from_secs(15);
        *managed.heartbeat_deadline.lock().unwrap() = Some(deadline);
        managed.online.store(true, Ordering::Release);
        let stop = AtomicBool::new(false);
        let pulse = fixture("node-pulse");
        let mut lost = true;
        let reply = retry_pulse(
            &managed,
            &stop,
            &pulse,
            deadline,
            |sample, _| {
                assert_eq!(*sample, pulse);
                if std::mem::take(&mut lost) {
                    Ok(None)
                } else {
                    assert!(!managed.can_claim(&stop));
                    Ok(Some(fixture("node-pulse-reply")))
                }
            },
            |_| {},
        )
        .unwrap();
        assert!(!stop.load(Ordering::Acquire));
        assert_eq!(reply.policy.session_epoch, pulse.session_epoch);
        assert_eq!(*managed.heartbeat_deadline.lock().unwrap(), Some(deadline));
        *managed.heartbeat_deadline.lock().unwrap() = Some(Instant::now());
        managed.online.store(true, Ordering::Release);
        assert!(!managed.can_claim(&stop));
        assert!(
            retry_pulse(
                &managed,
                &stop,
                &pulse,
                Instant::now(),
                |_, _| panic!(),
                |_| panic!()
            )
            .is_err()
        );
    }

    #[test]
    fn only_authenticated_factory_busy_gets_bounded_backoff() {
        let busy = || io::Error::new(io::ErrorKind::WouldBlock, FactoryBusy);
        let mut responses = [Err(busy()), Ok(1)].into_iter();
        assert_eq!(
            sample_health(
                || responses.next().unwrap(),
                |d| assert!(d >= Duration::from_secs(1))
            )
            .unwrap(),
            1
        );
        assert!(
            sample_health::<()>(|| Err(io::ErrorKind::WouldBlock.into()), |_| panic!()).is_err()
        );
        let mut failures = (0..3).map(|_| Err::<(), _>(busy()));
        assert!(sample_health(|| failures.next().unwrap(), |_| {}).is_err());
    }
}
