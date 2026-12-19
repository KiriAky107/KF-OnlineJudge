//! Root service -> fresh single-threaded helper. Only a run identifier crosses
//! the allocation protocol. The accepted kernel-authenticated connection is the
//! capability, so the client never selects a helper path, executable or config.
use crate::factory_cycles::MAX_IDS;
use crate::{
    artifacts::ArtifactRoot, execution, launcher::protocol::WireMessage, rpc, spec::ExecutionSpec,
};
use rustix::{
    fd::OwnedFd,
    fs::{Mode, OFlags},
};
use serde::{Deserialize, Serialize};
use sha2::{Digest as _, Sha256};
use std::{
    fs::File,
    io::{self, Write},
    os::unix::{
        fs::{FileTypeExt, MetadataExt, PermissionsExt},
        net::{UnixListener, UnixStream},
    },
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    time::{Duration, Instant},
};
fn denied() -> io::Error {
    io::Error::new(io::ErrorKind::PermissionDenied, "helper factory refused")
}
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Acquire {
    run_id: String,
    #[serde(default, skip_serializing_if = "is_false")]
    check_stopped: bool,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "health_version"
    )]
    health_version: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    mount_identity: Option<kf_contracts::judging_v2::RuntimeIdentity>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    expected_configuration_sha256: Option<String>,
}

/// Private handoff over the existing root factory lifeline. The worker's
/// allocation protocol and its execution request are unchanged.
#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct ImageAdmission {
    configuration_sha256: String,
    pinned_images: u8,
}

impl crate::launcher::protocol::sealed::Sealed for ImageAdmission {}
impl WireMessage for ImageAdmission {
    const MAX_BYTES: usize = 128;
    fn valid(&self) -> bool {
        self.configuration_sha256.len() == 64
            && self
                .configuration_sha256
                .bytes()
                .all(|c| c.is_ascii_hexdigit())
            && self.pinned_images < (1 << 4)
    }
}
impl ImageAdmission {
    fn receive_images(
        self,
        control: &mut crate::launcher::protocol::ControlChannel,
        configuration_sha256: &str,
        count: usize,
    ) -> io::Result<Vec<Option<OwnedFd>>> {
        if self.configuration_sha256 != configuration_sha256 || self.pinned_images >> count != 0 {
            return Err(denied());
        }
        (0..count)
            .map(|index| {
                if self.pinned_images & (1 << index) == 0 {
                    Ok(None)
                } else {
                    control.receive_fd().map(Some)
                }
            })
            .collect()
    }
}

fn health_version<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<u8>, D::Error> {
    u8::deserialize(deserializer).map(Some)
}
fn is_false(v: &bool) -> bool {
    !v
}
#[derive(Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case", deny_unknown_fields)]
enum Allocation {
    Ready {
        run_id: String,
        helper_pid: u32,
    },
    Refused {},
    Busy {},
    Stopped {
        cleanup_complete: bool,
    },
    Health {
        status: crate::factory_health::FactoryHealth,
    },
}
impl crate::launcher::protocol::sealed::Sealed for Acquire {}
impl crate::launcher::protocol::sealed::Sealed for Allocation {}
impl WireMessage for Acquire {
    fn valid(&self) -> bool {
        crate::spec::identifier(&self.run_id, "run_id").is_ok()
            && self.mount_identity.is_some() == (self.health_version == Some(2))
            && match self.health_version {
                None => true,
                Some(1) => self.run_id == "health-check" && !self.check_stopped,
                Some(2) => self.run_id == "mount-check" && !self.check_stopped,
                Some(_) => false,
            }
            && self
                .expected_configuration_sha256
                .as_ref()
                .is_none_or(|digest| {
                    self.check_stopped
                        && self.run_id == "stop-check"
                        && digest.len() == 64
                        && digest
                            .bytes()
                            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
                })
    }
}
impl WireMessage for Allocation {
    fn valid(&self) -> bool {
        match self {
            Self::Ready { run_id, helper_pid } => {
                *helper_pid > 1 && crate::spec::identifier(run_id, "run_id").is_ok()
            }
            Self::Refused {} | Self::Busy {} | Self::Stopped { .. } => true,
            Self::Health { status } => status.valid(),
        }
    }
}
#[derive(Debug)]
pub struct FactoryBusy;
impl std::fmt::Display for FactoryBusy {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("helper factory busy")
    }
}
impl std::error::Error for FactoryBusy {}

pub struct FactoryClient {
    socket: PathBuf,
}
impl FactoryClient {
    pub fn new(socket: PathBuf) -> Self {
        Self { socket }
    }
    /// Root-authenticated global drain proof. No task/path/command is selected.
    /// False/unknown never releases execution authority at Coordinator.
    pub fn stopped(&self) -> io::Result<bool> {
        self.check_stopped(None)
    }

    /// The same drain proof, bound by the root peer to its original configuration.
    pub fn stopped_for_configuration(&self, digest: &str) -> io::Result<bool> {
        self.check_stopped(Some(digest.into()))
    }

    fn check_stopped(&self, expected_configuration_sha256: Option<String>) -> io::Result<bool> {
        if rustix::process::geteuid().as_raw() < 1000 || rustix::process::getegid().as_raw() < 1000
        {
            return Err(denied());
        }
        let mut channel = rpc::channel(UnixStream::connect(&self.socket)?, 0, 0)?;
        channel.send(&Acquire {
            run_id: "stop-check".into(),
            check_stopped: true,
            health_version: None,
            mount_identity: None,
            expected_configuration_sha256,
        })?;
        match channel.receive::<Allocation>()? {
            Allocation::Stopped { cleanup_complete } => Ok(cleanup_complete),
            _ => Err(denied()),
        }
    }
    /// Root-authenticated status; does not recover, allocate or execute a task.
    pub fn health(&self) -> io::Result<crate::factory_health::FactoryHealth> {
        self.inspect(None)
    }

    /// The root peer can check only an identity already in its deployment registry.
    pub fn inspect(
        &self,
        identity: Option<kf_contracts::judging_v2::RuntimeIdentity>,
    ) -> io::Result<crate::factory_health::FactoryHealth> {
        if rustix::process::geteuid().as_raw() < 1000 || rustix::process::getegid().as_raw() < 1000
        {
            return Err(denied());
        }
        let mut channel = rpc::channel(UnixStream::connect(&self.socket)?, 0, 0)?;
        channel.send(&Acquire {
            run_id: if identity.is_some() {
                "mount-check"
            } else {
                "health-check"
            }
            .into(),
            check_stopped: false,
            health_version: Some(if identity.is_some() { 2 } else { 1 }),
            mount_identity: identity,
            expected_configuration_sha256: None,
        })?;
        match channel.receive::<Allocation>()? {
            Allocation::Health { status } => Ok(status),
            Allocation::Busy {} => Err(io::Error::new(io::ErrorKind::WouldBlock, FactoryBusy)),
            _ => Err(denied()),
        }
    }
    /// The caller holds only ordinary artifact and Unix socket capabilities.
    pub fn execute(
        &self,
        spec: ExecutionSpec,
        publication: &ArtifactRoot,
    ) -> io::Result<(rpc::Executed, u32)> {
        self.execute_controlled(spec, publication, None, None)
    }
    pub fn execute_controlled(
        &self,
        spec: ExecutionSpec,
        publication: &ArtifactRoot,
        deadline: Option<Instant>,
        cancellation: Option<&std::sync::atomic::AtomicBool>,
    ) -> io::Result<(rpc::Executed, u32)> {
        // A completed helper may still be awaiting factory reap when the next
        // point arrives. Busy does not consume the run ID. Retry only this typed
        // allocation response, never a rejected request or an ambiguous execution.
        let allocation_deadline = Instant::now() + Duration::from_secs(2);
        for _ in 0..64 {
            if deadline.is_some_and(|d| Instant::now() >= d) {
                return Err(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "helper allocation deadline",
                ));
            }
            if cancellation.is_some_and(|c| c.load(std::sync::atomic::Ordering::Acquire)) {
                return Err(io::Error::new(
                    io::ErrorKind::Interrupted,
                    "helper allocation cancelled",
                ));
            }
            let result = self.execute_once(spec.clone(), publication, deadline, cancellation, None);
            if !result
                .as_ref()
                .err()
                .is_some_and(|e| e.get_ref().is_some_and(|v| v.is::<FactoryBusy>()))
            {
                return result;
            }
            if Instant::now() >= allocation_deadline {
                return result;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        Err(io::Error::new(io::ErrorKind::WouldBlock, FactoryBusy))
    }
    pub(crate) fn execute_once(
        &self,
        spec: ExecutionSpec,
        publication: &ArtifactRoot,
        deadline: Option<Instant>,
        cancellation: Option<&std::sync::atomic::AtomicBool>,
        stream_io: Option<rpc::ClientStream<'_>>,
    ) -> io::Result<(rpc::Executed, u32)> {
        if rustix::process::geteuid().as_raw() < 1000 || rustix::process::getegid().as_raw() < 1000
        {
            return Err(denied());
        }
        let validated = spec
            .clone()
            .validate_for_factory_client()
            .map_err(|_| denied())?;
        let stream = UnixStream::connect(&self.socket)?;
        let interrupter = stream.try_clone()?;
        let done = std::sync::atomic::AtomicBool::new(false);
        std::thread::scope(|scope| {
            let watch = scope.spawn(|| {
                while !done.load(std::sync::atomic::Ordering::Acquire) {
                    if deadline.is_some_and(|d| Instant::now() >= d)
                        || cancellation
                            .is_some_and(|c| c.load(std::sync::atomic::Ordering::Acquire))
                    {
                        // Half close is an authenticated cancellation. Preserve the
                        // read side for the final report and sealed cleanup proof.
                        let _ = interrupter.shutdown(std::net::Shutdown::Write);
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(2));
                }
            });
            let result = (|| {
                let mut channel = rpc::channel(stream, 0, 0)?;
                channel.send(&Acquire {
                    run_id: spec.run_id.clone(),
                    check_stopped: false,
                    health_version: None,
                    mount_identity: None,
                    expected_configuration_sha256: None,
                })?;
                let pid = match channel.receive::<Allocation>()? {
                    Allocation::Ready { run_id, helper_pid } if run_id == spec.run_id => helper_pid,
                    Allocation::Busy {} => {
                        return Err(io::Error::new(io::ErrorKind::WouldBlock, FactoryBusy));
                    }
                    Allocation::Refused {} => {
                        eprintln!("sandbox factory allocation refused");
                        return Err(denied());
                    }
                    _ => return Err(denied()),
                };
                Ok((
                    rpc::execute_channel(channel, spec, publication, validated, stream_io)?,
                    pid,
                ))
            })();
            done.store(true, std::sync::atomic::Ordering::Release);
            watch.join().map_err(|_| denied())?;
            result
        })
    }
}
struct SocketLease {
    path: PathBuf,
    dev: u64,
    ino: u64,
}
impl SocketLease {
    fn publish(&mut self, destination: &Path) -> io::Result<()> {
        std::fs::rename(&self.path, destination)?;
        self.path = destination.to_path_buf();
        Ok(())
    }
}
impl Drop for SocketLease {
    fn drop(&mut self) {
        if let Ok(m) = std::fs::symlink_metadata(&self.path)
            && m.dev() == self.dev
            && m.ino() == self.ino
        {
            let _ = std::fs::remove_file(&self.path);
        }
    }
}
struct Active {
    child: Child,
    _guardian: UnixStream,
}
pub(crate) fn private_file(path: &Path) -> io::Result<File> {
    let fd = match rustix::fs::open(
        path,
        OFlags::PATH | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    ) {
        Ok(pin) => {
            let st = rustix::fs::fstat(&pin)?;
            if rustix::fs::FileType::from_raw_mode(st.st_mode) != rustix::fs::FileType::RegularFile
            {
                return Err(denied());
            }
            use rustix::fd::AsRawFd;
            rustix::fs::open(
                format!("/proc/self/fd/{}", pin.as_raw_fd()),
                OFlags::RDWR | OFlags::CLOEXEC,
                Mode::empty(),
            )?
        }
        Err(rustix::io::Errno::NOENT) => rustix::fs::open(
            path,
            OFlags::RDWR | OFlags::CREATE | OFlags::EXCL | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::from_raw_mode(0o600),
        )?,
        Err(e) => return Err(e.into()),
    };
    let s = rustix::fs::fstat(&fd)?;
    if s.st_uid != 0
        || s.st_gid != 0
        || s.st_mode & 0o7777 != 0o600
        || s.st_nlink != 1
        || rustix::fs::FileType::from_raw_mode(s.st_mode) != rustix::fs::FileType::RegularFile
    {
        return Err(denied());
    }
    Ok(File::from(fd))
}
fn idle_recovery(config: &crate::runtime::ValidatedRuntimeConfig) -> io::Result<()> {
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        let report = crate::cleanup::recover(config)?;
        if report
            .items
            .iter()
            .any(|r| !matches!(r.status, "active" | "reclaimed"))
        {
            return Err(denied());
        }
        if !report.items.iter().any(|r| r.status == "active") {
            return Ok(());
        }
        if Instant::now() >= deadline {
            return Err(denied());
        }
        std::thread::sleep(Duration::from_millis(10));
    }
}
pub(crate) fn drained(config: &crate::runtime::ValidatedRuntimeConfig) -> io::Result<bool> {
    let p = config.config();
    for root in [
        PathBuf::from(&p.tasks_root),
        PathBuf::from(&p.state_root).join("identities"),
        PathBuf::from(&p.state_root).join("captures"),
    ] {
        match std::fs::read_dir(root) {
            Ok(mut entries) => {
                if entries.next().transpose()?.is_some() {
                    return Ok(false);
                }
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => {}
            Err(e) => return Err(e),
        }
    }
    for entry in std::fs::read_dir(&p.delegated_cgroup_root)? {
        let entry = entry?;
        if entry.file_type()?.is_dir() || entry.file_type()?.is_symlink() {
            return Ok(false);
        }
    }
    Ok(true)
}
/// Fixed executable/config come solely from the trusted service invocation.
/// Runtime is finite even when the service manager is misconfigured; cgroup
/// reservations are read back by authorize, and tasks retain their own gates.
pub(crate) fn clean_environment() -> io::Result<()> {
    // Root management receives no ambient business/credential environment.
    if std::env::vars_os().any(|(k, v)| {
        !matches!(
            (k.to_str(), v.to_str()),
            (Some("PATH"), Some("/usr/bin:/bin"))
                | (Some("LC_ALL" | "LANG"), Some("C" | "C.UTF-8"))
                | (Some("TZ"), Some("UTC"))
        )
    }) {
        return Err(denied());
    }
    Ok(())
}

pub fn serve(config_path: &Path, lifetime_seconds: u64) -> io::Result<()> {
    serve_with_limit(config_path, lifetime_seconds, MAX_IDS)
}

/// Limits are selected by the trusted operator, never by a Worker request.
pub fn serve_with_limit(
    config_path: &Path,
    lifetime_seconds: u64,
    max_requests: usize,
) -> io::Result<()> {
    if !(1..=86400).contains(&lifetime_seconds) || !(1..=MAX_IDS).contains(&max_requests) {
        return Err(denied());
    }
    clean_environment()?;
    let (config, configuration_sha256) = execution::load_config_snapshot(config_path)?;
    let images = execution::authorize_registry(&config)?;
    let admission = ImageAdmission {
        configuration_sha256: configuration_sha256.clone(),
        pinned_images: images.iter().enumerate().fold(0, |mask, (index, image)| {
            mask | (u8::from(image.is_some()) << index)
        }),
    };
    let stop_signals = crate::factory_signals::StopSignals::install()?;
    let policy = config.config();
    if policy.aggregate.supervisor_processes < 4 + 8 * policy.max_concurrent_runs {
        return Err(denied());
    }
    let binary = std::env::current_exe()?;
    // Pin and validate the service binary; Worker cannot replace its ancestors.
    let parent = crate::isolation::root::open_directory(binary.parent().ok_or_else(denied)?)?;
    let fd = rustix::fs::openat(
        &parent,
        binary.file_name().ok_or_else(denied)?,
        OFlags::PATH | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )?;
    let st = rustix::fs::fstat(&fd)?;
    if st.st_uid != 0
        || st.st_gid != 0
        || st.st_mode & 0o7022 != 0
        || rustix::fs::FileType::from_raw_mode(st.st_mode) != rustix::fs::FileType::RegularFile
    {
        return Err(denied());
    }
    let root = Path::new(&policy.state_root).join("factory");
    if !root.exists() {
        std::fs::create_dir(&root)?;
        std::fs::set_permissions(&root, std::fs::Permissions::from_mode(0o711))?;
    }
    let root_fd = crate::isolation::root::open_directory(&root)?;
    let lock = private_file(&root.join("lock"))?;
    rustix::fs::flock(&lock, rustix::fs::FlockOperation::NonBlockingLockExclusive)?;
    // Previous live children cancel through their guardian connection. Durable
    // task journals alone authorize recovery; foreign entries fail closed.
    idle_recovery(&config)?;
    let socket = root.join("control.sock");
    let pending_socket = root.join("control.pending.sock");
    let record_path = root.join("socket.json");
    for previous in [&socket, &pending_socket] {
        let m = match std::fs::symlink_metadata(previous) {
            Ok(m) => m,
            Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e),
        };
        let bytes = execution::read_bounded_file(&record_path, 1024)?;
        let record: serde_json::Value = serde_json::from_slice(&bytes).map_err(|_| denied())?;
        let trusted = std::fs::symlink_metadata(&record_path)?;
        if trusted.uid() != 0
            || trusted.gid() != 0
            || trusted.mode() & 0o7777 != 0o600
            || trusted.nlink() != 1
            || !trusted.is_file()
            || !m.file_type().is_socket()
            || m.uid() != 0
            || record != serde_json::json!({"dev":m.dev(),"ino":m.ino()})
        {
            return Err(denied());
        }
        std::fs::remove_file(previous)?;
    }
    let mut ledger = private_file(&root.join("requests"))?;
    let current =
        crate::factory_cycles::parse_ids(&crate::factory_cycles::read_ledger(&mut ledger)?)?;
    let mut used = current.len();
    let mut ids = crate::factory_cycles::historical_ids(&root)?;
    for id in current {
        if !ids.insert(id) {
            // Incomplete explicit rotation is preserved for operator recovery.
            return Err(denied());
        }
    }
    // The advertised name is absent until permissions and task delegation are ready.
    let listener = UnixListener::bind(&pending_socket)?;
    let m = std::fs::symlink_metadata(&pending_socket)?;
    let mut lease = SocketLease {
        path: pending_socket.clone(),
        dev: m.dev(),
        ino: m.ino(),
    };
    let record = serde_json::to_vec(&serde_json::json!({"dev":m.dev(),"ino":m.ino()}))?;
    let mut f = private_file(&record_path)?;
    f.set_len(0)?;
    f.write_all(&record)?;
    f.sync_all()?;
    rustix::fs::fsync(&root_fd)?;
    std::os::unix::fs::chown(&pending_socket, Some(0), Some(policy.identities.worker_gid))?;
    std::fs::set_permissions(&pending_socket, std::fs::Permissions::from_mode(0o660))?;
    listener.set_nonblocking(true)?;
    // Actual overall task delegation limits, including concurrency and no swap.
    let _delegated = crate::cgroup::DelegatedCgroup::open(&config).map_err(|_| denied())?;
    lease.publish(&socket)?;
    let mut active: Vec<Active> = Vec::new();
    let mut recovery_needed = false;
    let deadline = Instant::now() + Duration::from_secs(lifetime_seconds);
    let mut health_checks = 0_usize;
    let mut last_health = None;
    let result = (|| {
        while Instant::now() < deadline && !stop_signals.requested() {
            let mut i = 0;
            while i < active.len() {
                if let Some(status) = active[i].child.try_wait()? {
                    active.swap_remove(i);
                    // A failed helper may have durable residuals. Never start
                    // another task until recovery proves safe release.
                    if !status.success() {
                        recovery_needed = true;
                    }
                } else {
                    i += 1;
                }
            }
            if recovery_needed && active.is_empty() {
                idle_recovery(&config)?;
                recovery_needed = false;
            }
            let stream = match listener.accept() {
                Ok((s, _)) => s,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                    std::thread::sleep(Duration::from_millis(5));
                    continue;
                }
                Err(e) => return Err(e),
            };
            let peer = stream.try_clone()?;
            let Ok(mut channel) = rpc::channel(
                stream,
                policy.identities.worker_uid,
                policy.identities.worker_gid,
            ) else {
                continue;
            };
            let Ok(request) = channel.receive::<Acquire>() else {
                continue;
            };
            if request.health_version.is_some() {
                if health_checks >= MAX_IDS
                    || last_health
                        .is_some_and(|last: Instant| last.elapsed() < Duration::from_secs(1))
                {
                    let _ = channel.send(&Allocation::Busy {});
                    continue;
                }
                health_checks += 1;
                last_health = Some(Instant::now());
                // The fixed root supervisor context and delegation must still
                // be authorized. Namespace/root/seccomp/exec acknowledgements
                // remain mandatory for every actual execution, not inferred.
                let current =
                    execution::read_bounded_file(config_path, crate::runtime::MAX_CONFIG_BYTES)?;
                if format!("{:x}", Sha256::digest(current)) != configuration_sha256
                    || execution::authorize_image(&config, images[0].as_ref()).is_err()
                    || crate::cgroup::DelegatedCgroup::inspect(&config).is_err()
                {
                    let _ = channel.send(&Allocation::Refused {});
                    continue;
                }
                if let Some(expected) = request.mount_identity {
                    let verified = std::iter::once(config.clone())
                        .chain(config.registered_configs())
                        .zip(&images)
                        .any(|(candidate, pinned)| {
                            candidate.config().runtime_identity.as_ref() == Some(&expected)
                                && execution::authorize_image(&candidate, pinned.as_ref())
                                    .is_ok_and(|fd| {
                                        rustix::fs::fstatvfs(&fd).is_ok_and(|stat| {
                                            stat.f_flag
                                                .contains(rustix::fs::StatVfsMountFlags::RDONLY)
                                        })
                                    })
                        });
                    if !verified {
                        let _ = channel.send(&Allocation::Refused {});
                        continue;
                    }
                }
                let cleanup_complete = active.is_empty() && drained(&config)?;
                channel.send(&Allocation::Health {
                    status: crate::factory_health::FactoryHealth {
                        schema_version: 1,
                        configuration_sha256: configuration_sha256.clone(),
                        supervisor_authorized: true,
                        execution_gate: "required_per_execution".into(),
                        isolation_verified: false,
                        max_concurrent_runs: policy.max_concurrent_runs,
                        active_helpers: active.len() as u32,
                        cleanup_complete,
                        remaining_requests: (max_requests - used) as u32,
                        remaining_lifetime_seconds: deadline
                            .saturating_duration_since(Instant::now())
                            .as_secs(),
                    },
                })?;
                continue;
            }
            if request.check_stopped {
                if let Some(expected) = request.expected_configuration_sha256 {
                    let current = execution::read_bounded_file(
                        config_path,
                        crate::runtime::MAX_CONFIG_BYTES,
                    )?;
                    if expected != configuration_sha256
                        || format!("{:x}", Sha256::digest(current)) != expected
                    {
                        let _ = channel.send(&Allocation::Refused {});
                        continue;
                    }
                }
                if !active.is_empty() {
                    let _ = channel.send(&Allocation::Stopped {
                        cleanup_complete: false,
                    });
                    continue;
                }
                let recovered = idle_recovery(&config);
                // Unknown unjournaled task directories also prevent a drain proof.
                let empty = recovered.is_ok() && drained(&config)?;
                channel.send(&Allocation::Stopped {
                    cleanup_complete: empty,
                })?;
                if !empty {
                    return Err(denied());
                }
                continue;
            }
            // Replay/ledger exhaustion is terminal even while all slots are busy.
            if used >= max_requests || ids.contains(&request.run_id) {
                let _ = channel.send(&Allocation::Refused {});
                continue;
            }
            if recovery_needed || active.len() >= policy.max_concurrent_runs as usize {
                let _ = channel.send(&Allocation::Busy {});
                continue;
            }
            // Persist before allocating; IDs remain consumed across restarts.
            writeln!(ledger, "{}", request.run_id)?;
            ledger.sync_all()?;
            used += 1;
            ids.insert(request.run_id.clone());
            let (guardian, child_guardian) = UnixStream::pair()?;
            let child = Command::new(&binary)
                .env_clear()
                .args(["factory-child", "--config"])
                .arg(config_path)
                .arg("--run-id")
                .arg(&request.run_id)
                .stdin(Stdio::from(OwnedFd::from(peer)))
                .stdout(Stdio::from(OwnedFd::from(child_guardian)))
                .stderr(Stdio::null())
                .spawn()?;
            let helper_pid = child.id();
            let transfer = (|| {
                let mut control = rpc::channel(guardian.try_clone()?, 0, 0)?;
                control.send(&admission)?;
                for image in images.iter().flatten() {
                    control.send_fd(image)?;
                }
                Ok::<_, io::Error>(())
            })();
            let handoff_failed = transfer.is_err();
            if handoff_failed {
                let _ = guardian.shutdown(std::net::Shutdown::Both);
            }
            active.push(Active {
                child,
                _guardian: guardian,
            });
            if handoff_failed {
                let _ = channel.send(&Allocation::Refused {});
                continue;
            }
            if channel
                .send(&Allocation::Ready {
                    run_id: request.run_id,
                    helper_pid,
                })
                .is_err()
            {
                // Helper receives EOF, or times out within its fixed deadline.
            }
        }
        Ok(())
    })();
    drop(listener);
    // Guardian shutdown initiates the same bounded task-tree termination.
    for a in &active {
        let _ = a._guardian.shutdown(std::net::Shutdown::Both);
    }
    let stop_deadline = Instant::now() + Duration::from_secs(20);
    while !active.is_empty() && Instant::now() < stop_deadline {
        let mut i = 0;
        while i < active.len() {
            if active[i].child.try_wait()?.is_some() {
                active.swap_remove(i);
            } else {
                i += 1;
            }
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    if !active.is_empty() {
        return Err(denied());
    }
    idle_recovery(&config)?;
    result
}
/// Hidden child role: fixed accepted socket on stdin, factory lifeline on stdout.
/// No credentials, path selection, ambient stdio or previous task state survive.
pub fn child(config_path: &Path, run_id: &str) -> io::Result<()> {
    // Duplicate only the fixed descriptors installed by the root factory.
    let stream: UnixStream = rustix::io::fcntl_dupfd_cloexec(rustix::stdio::stdin(), 3)?.into();
    let guardian: UnixStream = rustix::io::fcntl_dupfd_cloexec(rustix::stdio::stdout(), 3)?.into();
    let peer = rustix::net::sockopt::socket_peercred(&guardian)?;
    if peer.uid.as_raw() != 0
        || peer.gid.as_raw() != 0
        || peer.pid != rustix::process::getppid().ok_or_else(denied)?
    {
        return Err(denied());
    }
    let mut control = rpc::channel(guardian, 0, 0)?;
    let admission = control.receive::<ImageAdmission>()?;
    let (config, configuration_sha256) = execution::load_config_snapshot(config_path)?;
    let images = admission.receive_images(
        &mut control,
        &configuration_sha256,
        1 + config.config().runtime_images.len(),
    )?;
    let guardian = control.duplicate_stream()?;
    if crate::spec::identifier(run_id, "run_id").is_err() {
        return Err(denied());
    }
    let result = rpc::serve_stream(&config, stream, Some(run_id), Some(&guardian), &images)?;
    if result["report"]["cleanup"] != "complete" {
        return Err(denied());
    }
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn image_handoff_keeps_registry_slots_and_refuses_changed_policy() {
        let (a, b) = UnixStream::pair().unwrap();
        let peer = rustix::net::sockopt::socket_peercred(&a).unwrap();
        let mut sender = rpc::channel(a, peer.uid.as_raw(), peer.gid.as_raw()).unwrap();
        let mut receiver = rpc::channel(b, peer.uid.as_raw(), peer.gid.as_raw()).unwrap();
        let configuration_sha256 = "1".repeat(64);
        let dir = File::open("/proc").unwrap();
        let admission = ImageAdmission {
            configuration_sha256: configuration_sha256.clone(),
            pinned_images: 0b010,
        };
        assert!(
            ImageAdmission {
                configuration_sha256: "2".repeat(64),
                pinned_images: 0b010,
            }
            .receive_images(&mut receiver, &configuration_sha256, 3)
            .is_err()
        );
        sender.send(&admission).unwrap();
        sender.send_fd(&dir).unwrap();
        let images = receiver
            .receive::<ImageAdmission>()
            .unwrap()
            .receive_images(&mut receiver, &configuration_sha256, 3)
            .unwrap();
        assert!(images[0].is_none() && images[2].is_none());
        let root = images[1].as_ref().unwrap();
        let original = rustix::fs::fstat(&dir).unwrap();
        let received = rustix::fs::fstat(root).unwrap();
        assert_eq!(
            (original.st_dev, original.st_ino),
            (received.st_dev, received.st_ino)
        );
        assert!(!crate::image::same_immutable_root(root, root).unwrap());
    }

    #[test]
    fn socket_publish_exposes_only_prepared_inode_and_lease_cleans_both_paths() {
        let root = std::env::temp_dir().join(format!(
            "kf-publish-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::SystemTime::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir(&root).unwrap();
        let pending = root.join("pending.sock");
        let public = root.join("control.sock");
        for publish in [false, true] {
            let listener = UnixListener::bind(&pending).unwrap();
            let m = std::fs::symlink_metadata(&pending).unwrap();
            let mut lease = SocketLease {
                path: pending.clone(),
                dev: m.dev(),
                ino: m.ino(),
            };
            assert!(!public.exists());
            std::fs::set_permissions(&pending, std::fs::Permissions::from_mode(0o660)).unwrap();
            listener.set_nonblocking(true).unwrap();
            if publish {
                lease.publish(&public).unwrap();
                assert!(!pending.exists());
                let ready = std::fs::symlink_metadata(&public).unwrap();
                assert_eq!(
                    (ready.dev(), ready.ino(), ready.mode() & 0o777),
                    (m.dev(), m.ino(), 0o660)
                );
                let _client = UnixStream::connect(&public).unwrap();
                assert!(listener.accept().is_ok());
            }
            drop(lease);
            assert!(!pending.exists() && !public.exists());
        }
        std::fs::remove_dir(root).unwrap();
    }
    #[test]
    fn protocol_never_accepts_worker_control_of_root_command_or_path() {
        for data in [
            r#"{"run_id":"a","argv":["/bin/sh"]}"#,
            r#"{"run_id":"a","config":"/tmp/x"}"#,
            r#"{"run_id":"../x"}"#,
            r#"{"run_id":""}"#,
        ] {
            let decoded = serde_json::from_str::<Acquire>(data);
            assert!(decoded.is_err() || !decoded.unwrap().valid());
        }
        assert!(
            serde_json::from_str::<Acquire>(r#"{"run_id":"a-1"}"#)
                .unwrap()
                .valid()
        );
    }
    #[test]
    fn expected_configuration_can_only_bind_a_stop_check() {
        let digest = "b".repeat(64);
        let stop = Acquire {
            run_id: "stop-check".into(),
            check_stopped: true,
            health_version: None,
            mount_identity: None,
            expected_configuration_sha256: Some(digest),
        };
        assert!(stop.valid());
        assert!(
            !Acquire {
                check_stopped: false,
                ..stop
            }
            .valid()
        );
    }

    #[test]
    fn health_is_explicitly_versioned_and_old_allocation_bytes_are_unchanged() {
        let allocation = Acquire {
            run_id: "a-1".into(),
            check_stopped: false,
            health_version: None,
            mount_identity: None,
            expected_configuration_sha256: None,
        };
        assert_eq!(
            serde_json::to_string(&allocation).unwrap(),
            r#"{"run_id":"a-1"}"#
        );
        for data in [
            r#"{"run_id":"health-check","health_version":2}"#,
            r#"{"run_id":"work-id","health_version":1}"#,
            r#"{"run_id":"health-check","health_version":1,"check_stopped":true}"#,
        ] {
            let request = serde_json::from_str::<Acquire>(data).unwrap();
            assert!(!request.valid());
        }
        assert!(
            serde_json::from_str::<Acquire>(r#"{"run_id":"health-check","health_version":1}"#)
                .unwrap()
                .valid()
        );
    }
}
