//! Session registration. Observation is the default. Dynamic pulls require explicit opt-in.
mod control;
mod smoke;
use super::{Config, Managed, Remote, Telemetry, error};
use kf_contracts::{
    judge_control::{
        Action, AuthMode, ClaimState, ControlVersion, Mode, NodeCommand, NodePulse, NodeRegister,
        NodeRegistered, PulseReply, ResourceBudget, RouterPull, RouterReconcile, RouterReconciled,
        WorkerCapabilities,
    },
    judging::{Digest, Identifier, LeaseToken, decode_wire},
    judging_v2::JudgeMode,
};
use kf_sandbox::factory::FactoryClient;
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
    pending: Option<(Identifier, Identifier)>,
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
    let meta = fs::symlink_metadata(path)?;
    if !meta.is_file() || meta.nlink() != 1 || meta.mode() & 0o777 != 0o600 || meta.len() > 4096 {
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

fn capabilities(
    c: &Config,
    settings: &Settings,
    managed: &Managed,
) -> io::Result<WorkerCapabilities> {
    let health = FactoryClient::new(c.socket.clone()).health()?;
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
    let (registration_id, instance_id) = private_id.state.pending.unwrap_or_else(|| (id(), id()));
    let mut state = Identity {
        worker_id: c.worker_id,
        token: private_id.state.token.clone(),
        epoch: private_id.state.epoch,
        pending: Some((registration_id, instance_id)),
    };
    save(&private_id.directory, dir, &state)?;
    let mut body = NodeRegister {
        control_version: ControlVersion,
        auth_mode: AuthMode::Resume,
        new_token_hash: None,
        registration_id,
        instance_id,
        worker_id: c.worker_id,
        previous_epoch: state.epoch,
        hostname: settings.hostname.clone(),
        region: settings.region.clone(),
        worker_version: env!("CARGO_PKG_VERSION").into(),
        capabilities: cap,
        tags: c.node_tags.clone(),
        requested_weight: settings.requested_weight,
    };
    let send = |body: &NodeRegister, token: &str| {
        body.validate().map_err(|_| error())?;
        remote
            .client
            .post(format!("{base}/register"))
            .bearer_auth(token)
            .json(body)
            .send()
            .map_err(|_| error())
    };
    // Query an ambiguous enrollment with the long-term secret before reusing a ticket.
    let mut response = if enrolling && private_id.state.pending.is_none() {
        None
    } else {
        Some(send(&body, &remote.service)?)
    };
    if enrolling && response.as_ref().is_none_or(|r| r.status().as_u16() == 401) {
        let bytes = private(&ticket)?;
        let secret = std::str::from_utf8(&bytes).map_err(|_| error())?.trim();
        Digest::try_from(secret.to_owned()).map_err(|_| error())?;
        body.auth_mode = AuthMode::Enroll;
        body.new_token_hash = Some(sha(remote.service.as_bytes()));
        response = Some(send(&body, secret)?);
    }
    let response = response.ok_or_else(error)?;
    let response = if response.status().as_u16() == 409
        && private_id.state.pending.is_some()
        && body.auth_mode == AuthMode::Resume
    {
        // The preceding reply may have been lost beyond its TTL. Only the exact
        // successor can be accepted, and only once the server permits takeover.
        body.previous_epoch += 1;
        body.registration_id = id();
        body.instance_id = id();
        send(&body, &remote.service)?
    } else {
        response
    };
    let reply: NodeRegistered =
        decode_wire(&Remote::bytes(response, 4096)?).map_err(|_| error())?;
    if reply.node_id != c.worker_id
        || reply.instance_id != body.instance_id
        || reply.session_epoch != body.previous_epoch + 1
        || reply.capability_digest
            != sha(&body.capabilities.canonical_bytes().map_err(|_| error())?)
        || reply.heartbeat_interval_ms != 5000
        || reply.heartbeat_ttl_ms != 15000
    {
        return Err(error());
    }
    state.epoch = reply.session_epoch;
    state.pending = None;
    save(&private_id.directory, dir, &state)?;
    if ticket.try_exists()? {
        fs::remove_file(ticket)?;
    }
    Ok(reply)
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
        if !settings.supported_actions.is_empty()
            || settings.identity_dir.join("control.json").exists()
        {
            scope.spawn(|| channel.listen(rx));
        }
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
    } = *channel;
    let pull_enabled = settings.pull_enabled;
    let session = managed.session.get().ok_or_else(error)?;
    let mut telemetry = Telemetry::default();
    let mut rtt = None;
    let mut revision = 0;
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
        let ready = clear && remote.factory_available(c, false);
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
        let response = remote
            .client
            .post(format!("{url}/heartbeat-v2"))
            .bearer_auth(&remote.service)
            .json(&body)
            .send()
            .map_err(|_| error())?;
        let reply: PulseReply =
            decode_wire(&Remote::bytes(response, 4096)?).map_err(|_| error())?;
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
            let online = ready
                && reply.policy.desired_mode == Mode::Online
                && body.applied_policy_revision == revision
                && reply.status == kf_contracts::judge_nodes::NodeStatus::Online;
            *applied = Some(reply.policy);
            managed.online.store(online, Ordering::Release);
        }
        if let Some(command) = reply.command {
            let _ = commands.try_send(command);
        }
        rtt = Some(start.elapsed().as_millis() as u64);
        for _ in 0..session.heartbeat_interval_ms / 100 {
            if stop.load(Ordering::Acquire) {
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
