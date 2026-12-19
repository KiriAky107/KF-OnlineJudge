//! Ordinary transport adapter. AMQP is a bounded wake-up; claim is sole authority.
use crate::attempt_trace::{AttemptTrace, micros_since};
use crate::cluster::{Managed, Telemetry};
use crate::pipeline::{ArtifactPort, Attempt};
use crate::{pipeline_v2::RuntimeAttempt, runtime_specs::AuthorizedJob};
use futures_lite::{StreamExt, future::block_on};
use kf_contracts::judge_control::{AbandonReason, ControlVersion, RouterAbandon};
use kf_contracts::judge_nodes::{HeartbeatReply, NodeStatus};
use kf_contracts::judging_v2 as v2;
use kf_contracts::judging_versions::{
    self as versions, JobManifest as VersionedManifest, NodeAdmission,
};
use kf_contracts::{JudgeTaskNotification, SchemaVersion, judging::*};
use kf_engine::{
    submission::{StageFailure, judge_submission},
    submission_v2,
};
use kf_sandbox::{artifacts::StagePublication, factory::FactoryClient};
use lapin::{Connection, ConnectionProperties, options::*, types::FieldTable};
use reqwest::blocking::Client;
use serde::Deserialize;
use sha2::{Digest as _, Sha256};
use std::{
    fs,
    io::{self, Read},
    path::{Path, PathBuf},
    sync::{
        Arc, Mutex, RwLock,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
mod shadow;
const QUEUE: &str = "kf.judge.evaluations.v2";
// A job can compile the submission and checker, then use two helpers per case.
const FACTORY_JOB_REQUESTS: u32 = (2 + 2 * MAX_CASES) as u32;
const MAINTAINED_JOB_WALL_US: u64 = 180_000_000;
// Includes claim/manifest transport and time for the final sandbox stage to clean up.
const FACTORY_JOB_SECONDS: u64 = 240;
/// Transport projection after strict versioned wire decoding. It never changes
/// the authorized manifest or its canonical bytes.
#[derive(Clone)]
struct Grant {
    version: u16,
    binding: LeaseBinding,
    lease_token: LeaseToken,
    attempt_number: u32,
    expires_at_unix_ms: u64,
    manifest_digest: Digest,
}
impl From<versions::LeaseGrant> for Grant {
    fn from(wire: versions::LeaseGrant) -> Self {
        macro_rules! fields {
            ($g:ident, $version:literal) => {
                Self {
                    version: $version,
                    binding: $g.binding,
                    lease_token: $g.lease_token,
                    attempt_number: $g.attempt_number,
                    expires_at_unix_ms: $g.expires_at_unix_ms,
                    manifest_digest: $g.manifest_digest,
                }
            };
        }
        match wire {
            versions::LeaseGrant::V1(g) => fields!(g, 1),
            versions::LeaseGrant::V2(g) => fields!(g, 2),
        }
    }
}
#[derive(Debug)]
struct TransportError {
    operation: &'static str,
    category: &'static str,
}
impl std::fmt::Display for TransportError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.operation, self.category)
    }
}
impl std::error::Error for TransportError {}
fn transport_error(operation: &'static str, category: &'static str) -> io::Error {
    io::Error::other(TransportError {
        operation,
        category,
    })
}
fn error() -> io::Error {
    io::Error::other("worker operation refused")
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    #[serde(alias = "node_id")]
    pub worker_id: Identifier,
    pub service_token: Option<LeaseToken>,
    pub node_token: Option<LeaseToken>,
    pub max_concurrency: Option<u32>,
    pub heartbeat_url: Option<String>,
    shadow_registration: Option<shadow::Settings>,
    #[serde(skip)]
    identity: Option<shadow::PrivateIdentity>,
    #[serde(default)]
    pub node_tags: Vec<String>,
    pub coordinator_url: String,
    pub platform_url: String,
    #[serde(default)]
    pub amqp_url: String,
    #[serde(default)]
    pub allow_insecure_http: bool,
    /// Optional PEM CA bundle for the control plane and broker.
    #[serde(default)]
    pub tls_ca_file: Option<PathBuf>,
    pub socket: PathBuf,
    pub staging: PathBuf,
    pub admission: NodeAdmission,
    #[serde(default = "default_control_timeout_ms")]
    pub control_timeout_ms: u64,
    #[serde(skip)]
    maintained_factory: bool,
}
fn default_control_timeout_ms() -> u64 {
    2000
}
impl Config {
    pub fn require_maintained_factory(&mut self) -> io::Result<()> {
        let wall_us = match &self.admission {
            NodeAdmission::Legacy(policy) => policy.max_job_wall_time_us,
            NodeAdmission::Multi(policy) => policy.max_job_wall_time_us,
            NodeAdmission::Registry(registry) => registry
                .legacy
                .iter()
                .map(|policy| policy.max_job_wall_time_us)
                .chain(
                    registry
                        .multi_runtime
                        .iter()
                        .map(|policy| policy.max_job_wall_time_us),
                )
                .max()
                .ok_or_else(error)?,
        };
        if self.node_token.is_none() || self.slots() != 1 || wall_us > MAINTAINED_JOB_WALL_US {
            return Err(error());
        }
        self.maintained_factory = true;
        Ok(())
    }

    pub(crate) fn slots(&self) -> u32 {
        self.max_concurrency
            .unwrap_or_else(|| self.admission.max_concurrent_jobs())
    }

    fn control_timeout(&self) -> io::Result<Duration> {
        (1000..=5000)
            .contains(&self.control_timeout_ms)
            .then(|| Duration::from_millis(self.control_timeout_ms))
            .ok_or_else(error)
    }
    pub fn load(path: &Path) -> io::Result<Self> {
        use std::os::unix::fs::{MetadataExt, PermissionsExt};
        let m = fs::symlink_metadata(path)?;
        if !m.is_file()
            || m.nlink() != 1
            || m.permissions().mode() & 0o777 != 0o600
            || m.len() > 32768
        {
            return Err(error());
        }
        let c = shadow::load(&fs::read(path)?)?;
        endpoint(&c.coordinator_url, false, c.allow_insecure_http)?;
        endpoint(&c.platform_url, false, c.allow_insecure_http)?;
        if c.node_token.is_some() == c.service_token.is_some() {
            return Err(error());
        }
        if c.node_token.is_some() {
            endpoint(
                c.heartbeat_url.as_deref().unwrap_or(&c.platform_url),
                false,
                c.allow_insecure_http,
            )?;
            if !(1..=c.admission.max_concurrent_jobs()).contains(&c.slots())
                || c.node_tags.len() > 16
                || c.node_tags.iter().any(|tag| !valid_tag(tag))
            {
                return Err(error());
            }
        } else {
            amqp_uri(&c.amqp_url, c.allow_insecure_http)?;
        }
        c.ca_pem()?;
        if !c.socket.is_absolute()
            || !c.staging.is_absolute()
            || c.admission.prefetch() != c.admission.max_concurrent_jobs()
        {
            return Err(error());
        }
        c.admission.validate().map_err(|_| error())?;
        c.control_timeout()?;
        Ok(c)
    }
}
fn valid_tag(tag: &str) -> bool {
    let alnum = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit();
    (1..=32).contains(&tag.len())
        && tag.as_bytes().first().is_some_and(|b| alnum(*b))
        && tag.bytes().all(|b| alnum(b) || matches!(b, b'_' | b'-'))
}

/// Cleartext is local-only by default. An explicit opt-in permits remote cleartext.
fn endpoint(raw: &str, broker: bool, allow_insecure_http: bool) -> io::Result<reqwest::Url> {
    let url = reqwest::Url::parse(raw).map_err(|_| error())?;
    let host = url.host_str().ok_or_else(error)?.trim_matches(['[', ']']);
    let local = host
        .parse::<std::net::IpAddr>()
        .is_ok_and(|ip| ip.is_loopback());
    let (plain, secure) = if broker {
        ("amqp", "amqps")
    } else {
        ("http", "https")
    };
    if !(url.scheme() == secure || (url.scheme() == plain && (local || allow_insecure_http)))
        || url.query().is_some()
        || url.fragment().is_some()
        || (!broker
            && (!url.username().is_empty() || url.password().is_some() || url.path() != "/"))
    {
        return Err(error());
    }
    Ok(url)
}
impl Config {
    fn ca_pem(&self) -> io::Result<Option<String>> {
        self.tls_ca_file
            .as_ref()
            .map(|path| {
                if !path.is_absolute() {
                    return Err(error());
                }
                let pem = fs::read_to_string(path)?;
                let certs =
                    reqwest::Certificate::from_pem_bundle(pem.as_bytes()).map_err(|_| error())?;
                if certs.is_empty() {
                    return Err(error());
                }
                Ok(pem)
            })
            .transpose()
    }
}
fn amqp_uri(raw: &str, allow_insecure_http: bool) -> io::Result<lapin::uri::AMQPUri> {
    let url = endpoint(raw, true, allow_insecure_http)?;
    let host = url.host_str().ok_or_else(error)?.trim_matches(['[', ']']);
    let mut uri: lapin::uri::AMQPUri = raw.parse().map_err(|_| error())?;
    // Locked URI parser uses domain() and otherwise substitutes localhost for IPs.
    uri.authority.host = host.into();
    // Python publisher treats an empty/root path as default vhost; normalize identically.
    if url.path().is_empty() || url.path() == "/" {
        uri.vhost = "/".into();
    }
    Ok(uri)
}
struct FactoryReadiness {
    checked_at: Instant,
    available: bool,
    claim_available: bool,
}

#[derive(Clone)]
struct Remote {
    client: Client,
    artifact_client: Client,
    base: String,
    service: String,
    node_id: Option<String>,
    managed: Option<Arc<Managed>>,
    factory_status: Arc<Mutex<Option<FactoryReadiness>>>,
}
impl Remote {
    fn new(c: &Config) -> io::Result<Self> {
        let timeout = c.control_timeout()?;
        let ca = c.ca_pem()?;
        let build = |timeout| {
            let mut builder = Client::builder()
                .no_proxy()
                .redirect(reqwest::redirect::Policy::none())
                .connect_timeout(Duration::from_secs(1))
                .timeout(timeout);
            if let Some(pem) = &ca {
                for cert in
                    reqwest::Certificate::from_pem_bundle(pem.as_bytes()).map_err(|_| error())?
                {
                    builder = builder.add_root_certificate(cert);
                }
            }
            builder.build().map_err(|_| error())
        };
        let client = build(timeout)?;
        // Operator control-plane allowance never extends artifact fetches or execution budgets.
        let artifact_client = if timeout == Duration::from_secs(2) {
            client.clone()
        } else {
            build(Duration::from_secs(2))?
        };
        Ok(Self {
            client,
            artifact_client,
            base: c.coordinator_url.trim_end_matches('/').into(),
            factory_status: Arc::default(),
            service: c
                .node_token
                .as_ref()
                .or(c.service_token.as_ref())
                .ok_or_else(error)?
                .expose_secret()
                .into(),
            node_id: c
                .node_token
                .as_ref()
                .map(|_| c.worker_id.as_uuid().to_string()),
            managed: c.node_token.as_ref().map(|_| Arc::new(Managed::default())),
        })
    }
    fn control_headers(
        &self,
        request: reqwest::blocking::RequestBuilder,
    ) -> reqwest::blocking::RequestBuilder {
        let request = session_header(&self.managed, request.bearer_auth(&self.service));
        if let Some(node_id) = &self.node_id {
            request.header("x-judge-node-id", node_id)
        } else {
            request
        }
    }

    fn post<T: serde::Serialize>(
        &self,
        route: &str,
        body: &T,
        grant: Option<&Grant>,
    ) -> io::Result<reqwest::blocking::Response> {
        let mut r = self
            .control_headers(self.client.post(format!("{}{route}", self.base)))
            .json(body);
        if let Some(g) = grant {
            r = r.header("x-lease-token", g.lease_token.expose_secret());
        }
        r.send().map_err(|e| {
            io::Error::new(
                if e.is_timeout() {
                    io::ErrorKind::TimedOut
                } else {
                    io::ErrorKind::ConnectionAborted
                },
                "control request failed",
            )
        })
    }
    fn bytes(mut r: reqwest::blocking::Response, max: usize) -> io::Result<Vec<u8>> {
        if !r.status().is_success() || r.content_length().is_some_and(|n| n > max as u64) {
            return Err(error());
        }
        let mut b = Vec::new();
        (&mut r).take(max as u64 + 1).read_to_end(&mut b)?;
        if b.len() > max {
            return Err(error());
        }
        Ok(b)
    }
    fn factory_available(&self, config: &Config, for_claim: bool) -> bool {
        let mut cached = self.factory_status.lock().expect("factory status lock");
        let ttl = if config.maintained_factory || config.shadow_registration.is_some() {
            // The factory rate-limits health probes to one per second.
            Duration::from_millis(1250)
        } else {
            Duration::from_secs(30)
        };
        if cached
            .as_ref()
            .is_none_or(|status| status.checked_at.elapsed() >= ttl)
        {
            let checked_at = Instant::now();
            let health = FactoryClient::new(config.socket.clone())
                .health()
                .ok()
                .filter(|h| {
                    self.managed
                        .as_ref()
                        .and_then(|m| m.factory.get())
                        .is_none_or(|(digest, runs)| {
                            h.configuration_sha256 == digest.as_str()
                                && h.max_concurrent_runs == *runs
                                && (h.cleanup_complete
                                    || self
                                        .managed
                                        .as_ref()
                                        .is_some_and(|m| m.active.load(Ordering::Acquire) > 0))
                        })
                });
            *cached = Some(FactoryReadiness {
                checked_at,
                available: health.as_ref().is_some_and(|health| {
                    if config.shadow_registration.is_some() {
                        // Busy nodes stay ready. Idle nodes need a full job's factory reserve.
                        self.managed
                            .as_ref()
                            .is_some_and(|m| m.active.load(Ordering::Acquire) > 0)
                            || (health.remaining_requests >= FACTORY_JOB_REQUESTS
                                && health.remaining_lifetime_seconds >= FACTORY_JOB_SECONDS)
                    } else {
                        health.remaining_requests > 0 && health.remaining_lifetime_seconds > 0
                    }
                }),
                claim_available: health.is_some_and(|health| {
                    health.remaining_requests >= FACTORY_JOB_REQUESTS
                        && health.remaining_lifetime_seconds >= FACTORY_JOB_SECONDS
                }),
            });
        }
        let status = cached.as_mut().expect("factory status sampled");
        if for_claim && config.maintained_factory {
            // Installed workers have one slot. A second job needs a new sample
            // even if the first job finished inside this sample's cache window.
            return status.checked_at.elapsed() < ttl
                && std::mem::take(&mut status.claim_available);
        }
        status.available
            && (config.shadow_registration.is_none() || !for_claim || status.claim_available)
    }
    fn pending(&self, ready: bool) -> io::Result<Vec<Pending>> {
        let request = self
            .client
            .get(format!("{}/internal/pending-stops", self.base));
        let request = if ready {
            request.header("x-judge-consumer-ready", "1")
        } else {
            request
        };
        let r = self
            .control_headers(request)
            .send()
            .map_err(|_| transport_error("coordinator_pending", "send"))?;
        let b = Self::bytes(r, 16384)?;
        let v: Vec<Pending> = serde_json::from_slice(&b)
            .map_err(|_| transport_error("coordinator_pending", "decode"))?;
        if v.len() > 16
            || v.iter().any(|p| {
                p.case_count == 0 || p.case_count > MAX_CASES || !matches!(p.schema_version, 1 | 2)
            })
        {
            return Err(error());
        }
        Ok(v)
    }
    fn reconcile(&self, c: &Config) -> io::Result<bool> {
        let pending = self.pending(false)?;
        if pending.is_empty() {
            return Ok(true);
        }
        StagePublication::recover(&c.staging)?;
        let factory = FactoryClient::new(c.socket.clone());
        let clean = if c.shadow_registration.is_some() {
            let (digest, _) = self
                .managed
                .as_ref()
                .and_then(|m| m.factory.get())
                .ok_or_else(error)?;
            fs::read_dir(&c.staging)?.next().is_none()
                && factory
                    .stopped_for_configuration(digest.as_str())
                    .unwrap_or(false)
        } else {
            factory.stopped().unwrap_or(false)
        };
        for p in pending {
            if p.binding.worker_id != c.worker_id {
                return Err(error());
            }
            let r = p.stopped(clean)?;
            if self.post("/internal/stopped", &r, None)?.status().as_u16() != 204 {
                return Err(error());
            }
        }
        // A full page may have hidden more revoked attempts.
        Ok(clean && self.pending(false)?.is_empty())
    }
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Pending {
    #[serde(default = "legacy_version")]
    schema_version: u16,
    binding: LeaseBinding,
    case_count: usize,
}
fn legacy_version() -> u16 {
    1
}
impl Pending {
    fn stopped(self, clean: bool) -> io::Result<versions::StoppedReport> {
        match self.schema_version {
            1 => Ok(versions::StoppedReport::V1(StoppedReport {
                schema_version: SchemaVersion,
                kind: StoppedKind::Value,
                binding: self.binding,
                cleanup_complete: clean,
            })),
            2 => Ok(versions::StoppedReport::V2(v2::StoppedReport {
                schema_version: v2::SchemaVersion,
                kind: StoppedKind::Value,
                binding: self.binding,
                cleanup_complete: clean,
            })),
            _ => Err(error()),
        }
    }
}
fn session_header(
    managed: &Option<Arc<Managed>>,
    request: reqwest::blocking::RequestBuilder,
) -> reqwest::blocking::RequestBuilder {
    if let Some(session) = managed.as_ref().and_then(|m| m.session.get()) {
        request.header("x-judge-session-epoch", session.session_epoch)
    } else {
        request
    }
}

struct RemoteArtifacts {
    client: Client,
    base: String,
    grant: Grant,
    node_token: Option<LeaseToken>,
    managed: Option<Arc<Managed>>,
}
impl RemoteArtifacts {
    fn headers(&self, r: reqwest::blocking::RequestBuilder) -> reqwest::blocking::RequestBuilder {
        let r = if let Some(token) = &self.node_token {
            r.header("x-node-token", token.expose_secret())
        } else {
            r
        };
        session_header(&self.managed, r)
            .bearer_auth(self.grant.lease_token.expose_secret())
            .header(
                "x-worker-id",
                self.grant.binding.worker_id.as_uuid().to_string(),
            )
            .header("x-fencing-version", self.grant.binding.fencing_version)
    }
    fn url(&self, suffix: &str) -> String {
        format!(
            "{}/api/v1/internal/evaluations/{}/attempts/{}{suffix}",
            self.base,
            self.grant.binding.evaluation_id.as_uuid(),
            self.grant.binding.attempt_id.as_uuid()
        )
    }
    fn get(&self, suffix: &str, max: usize) -> io::Result<Vec<u8>> {
        // The platform's bounded read pool returns 429 under ordinary parallel
        // load. Wait only for that backpressure, within the original total
        // two-second artifact budget; authorization failures are never retried.
        let deadline = Instant::now() + Duration::from_secs(2);
        let mut waited = false;
        loop {
            let remaining = deadline
                .checked_duration_since(Instant::now())
                .ok_or_else(|| transport_error("artifact_read", "capacity_deadline"))?;
            let response = self
                .headers(self.client.get(self.url(suffix)).timeout(remaining))
                .send()
                .map_err(|_| transport_error("artifact_read", "send"))?;
            if response.status() != reqwest::StatusCode::TOO_MANY_REQUESTS {
                if !response.status().is_success() {
                    eprintln!(
                        "worker artifact read refused: http_{}",
                        response.status().as_u16()
                    );
                }
                return Remote::bytes(response, max);
            }
            drop(response);
            if !waited {
                eprintln!("worker artifact read backpressure: http_429");
                waited = true;
            }
            std::thread::sleep(
                Duration::from_millis(50).min(deadline.saturating_duration_since(Instant::now())),
            );
        }
    }
    fn manifest(&self) -> io::Result<VersionedManifest> {
        authorized_manifest(&self.get("/manifest", MAX_WIRE_BYTES)?, &self.grant)
    }
}
fn authorized_manifest(raw: &[u8], grant: &Grant) -> io::Result<VersionedManifest> {
    let m: VersionedManifest = decode_wire(raw).map_err(|_| error())?;
    let digest = format!(
        "{:x}",
        Sha256::digest(m.canonical_bytes().map_err(|_| error())?)
    );
    if digest != grant.manifest_digest.as_str()
        || m.evaluation_id() != grant.binding.evaluation_id
        || m.version() != grant.version
    {
        return Err(error());
    }
    Ok(m)
}
impl ArtifactPort for RemoteArtifacts {
    fn read(&mut self, reference: &ArtifactReference) -> io::Result<Vec<u8>> {
        if let Some(managed) = &self.managed
            && let Some(cached) = managed.cache.lock().map_err(|_| error())?.read(reference)
        {
            return Ok(cached);
        }
        let bytes = self.get(
            &format!("/artifacts/{}", reference.digest.as_str()),
            reference.bytes as usize,
        )?;
        if bytes.len() as u64 != reference.bytes
            || format!("{:x}", Sha256::digest(&bytes)) != reference.digest.as_str()
        {
            return Err(error());
        }
        if let Some(managed) = &self.managed {
            managed
                .cache
                .lock()
                .map_err(|_| error())?
                .insert_verified(reference.digest.clone(), &bytes);
        }
        Ok(bytes)
    }
}
fn lease_deadline(ms: u64) -> io::Result<Instant> {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| error())?
        .as_millis() as u64;
    let remaining = ms
        .checked_sub(now)
        .filter(|v| *v >= 500 && *v <= 300000)
        .ok_or_else(error)?;
    Ok(Instant::now() + Duration::from_millis(remaining))
}
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum ControlFailure {
    LeaseRejected,
    LeaseExpired,
    WorkerShutdown,
    Timeout,
    Transport,
    Http(u16),
    BodyRead,
    InvalidResponse,
    InvalidDeadline,
}
impl ControlFailure {
    fn code(self) -> FailureCode {
        match self {
            Self::LeaseRejected | Self::LeaseExpired => FailureCode::LeaseLost,
            Self::WorkerShutdown => FailureCode::WorkerShutdown,
            _ => FailureCode::ControlPlaneUnavailable,
        }
    }
    fn http(status: u16) -> Self {
        if status == 409 {
            Self::LeaseRejected
        } else {
            Self::Http(status)
        }
    }
    fn transport(error: &io::Error) -> Self {
        if error.kind() == io::ErrorKind::TimedOut {
            Self::Timeout
        } else {
            Self::Transport
        }
    }
    fn log(self, operation: &str, grant: &Grant, sequence: u64) {
        // Identifiers and status only: never log tokens, URLs, or response bodies.
        eprintln!(
            "worker control failure: operation={operation} worker={} evaluation={} attempt={} sequence={sequence} reason={self:?}",
            grant.binding.worker_id.as_uuid(),
            grant.binding.evaluation_id.as_uuid(),
            grant.binding.attempt_id.as_uuid()
        );
    }
}
fn cancel_control(
    reason: &Mutex<Option<ControlFailure>>,
    cancel: &AtomicBool,
    failure: ControlFailure,
) -> FailureCode {
    let mut first = reason.lock().unwrap();
    let code = first.get_or_insert(failure).code();
    cancel.store(true, Ordering::Release);
    code
}
fn renew_deadline(r: &Remote, g: &Grant) -> Result<Instant, ControlFailure> {
    let response = r
        .post("/internal/renew", &g.binding, Some(g))
        .map_err(|e| ControlFailure::transport(&e))?;
    if response.status().as_u16() != 200 {
        return Err(ControlFailure::http(response.status().as_u16()));
    }
    let bytes = Remote::bytes(response, 1024).map_err(|_| ControlFailure::BodyRead)?;
    let value: serde_json::Value =
        serde_json::from_slice(&bytes).map_err(|_| ControlFailure::InvalidResponse)?;
    let expires = value["expires_at_unix_ms"]
        .as_u64()
        .ok_or(ControlFailure::InvalidResponse)?;
    lease_deadline(expires).map_err(|_| ControlFailure::InvalidDeadline)
}
fn execute(c: &Config, r: &Remote, g: Grant, stop: &AtomicBool) -> io::Result<()> {
    if g.binding.worker_id != c.worker_id {
        return Err(error());
    }
    let dynamic = r
        .managed
        .as_ref()
        .is_some_and(|m| m.session.get().is_some());
    let initial = if dynamic {
        renew_deadline(r, &g).map_err(|_| error())?
    } else {
        lease_deadline(g.expires_at_unix_ms)?
    };
    let mut trace = AttemptTrace::start(&g.binding, g.version);
    let artifacts = RemoteArtifacts {
        client: r.artifact_client.clone(),
        base: c.platform_url.trim_end_matches('/').into(),
        grant: g.clone(),
        node_token: c.node_token.clone(),
        managed: r.managed.clone(),
    };
    let manifest = artifacts.manifest();
    if let Some(trace) = &mut trace {
        trace.submission_id = match &manifest {
            Ok(VersionedManifest::V1(m)) if !m.self_test => Some(m.submission_id),
            Ok(VersionedManifest::V2(m)) if !m.self_test => Some(m.submission_id),
            _ => None,
        };
        trace.event("manifest_read_finished", Some(manifest.is_ok()), None);
    }
    let abandon = |reason| {
        if dynamic {
            // A lost reply is ambiguous. The ordinary pending-stop loop under
            // the exclusive gate is the only path to a stop proof.
            let request = RouterAbandon {
                control_version: ControlVersion,
                binding: g.binding.clone(),
                reason,
            };
            if !r
                .post("/internal/router/abandon", &request, Some(&g))
                .is_ok_and(|r| r.status().as_u16() == 204)
            {
                eprintln!(
                    "worker pre-stage revocation unconfirmed: attempt={} reason={reason:?}",
                    g.binding.attempt_id.as_uuid()
                );
            }
        }
    };
    let m = manifest.inspect_err(|_| abandon(AbandonReason::ManifestUnavailable))?;
    let admission = c.admission.admit(&m, g.attempt_number).map_err(|_| error());
    if let Some(trace) = trace {
        trace.event("manifest_admission_finished", Some(admission.is_ok()), None);
    }
    admission.inspect_err(|_| abandon(AbandonReason::AdmissionRejected))?;
    let cancel = AtomicBool::new(false);
    let done = AtomicBool::new(false);
    let reason = Mutex::new(None);
    std::thread::scope(|scope| {
        let renew = scope.spawn(|| {
            let mut deadline = initial;
            let renew_period = Duration::from_secs(if c.node_token.is_some() { 10 } else { 1 });
            let mut next = Instant::now() + renew_period;
            while !done.load(Ordering::Acquire) {
                let local_failure = if stop.load(Ordering::Acquire) {
                    Some(ControlFailure::WorkerShutdown)
                } else if Instant::now() >= deadline { Some(ControlFailure::LeaseExpired) } else { None };
                if let Some(failure) = local_failure {
                    failure.log("renew", &g, 0);
                    cancel_control(&reason, &cancel, failure);
                    break;
                }
                if Instant::now() >= next {
                    let request_started = Instant::now();
                    match renew_deadline(r, &g) {
                        Ok(d) => deadline = d,
                        Err(failure) => {
                            failure.log("renew", &g, 0);
                            eprintln!("worker renewal cancellation: attempt={} elapsed_ms={} remaining_lease_ms={}", g.binding.attempt_id.as_uuid(), request_started.elapsed().as_millis(), deadline.saturating_duration_since(Instant::now()).as_millis());
                            cancel_control(&reason, &cancel, failure);
                            break;
                        }
                    }
                    next = Instant::now() + renew_period;
                }
                std::thread::sleep(Duration::from_millis(20));
            }
        });
        let result = (|| {
            let mut sequence = 0u64;
            let mut control = |stage, index| {
                sequence += 1;
                let report = stage_report(&m, g.binding.clone(), sequence, stage, index);
                let mut failure = ControlFailure::Transport;
                for _ in 0..2 {
                    failure = match r.post("/internal/stage", &report, Some(&g)) {
                        Ok(response) if response.status().as_u16() == 204 => return Ok(()),
                        Ok(response) => ControlFailure::http(response.status().as_u16()),
                        Err(error) => ControlFailure::transport(&error),
                    };
                    failure.log("stage", &g, sequence);
                    eprintln!(
                        "worker stage cancellation candidate: attempt={} stage={stage:?} case_index={index:?}",
                        g.binding.attempt_id.as_uuid()
                    );
                    if failure == ControlFailure::LeaseRejected {
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(100));
                }
                Err(StageFailure {
                    code: cancel_control(&reason, &cancel, failure),
                    cleanup_complete: true,
                })
            };
            let mut report = match &m {
                VersionedManifest::V1(manifest) => {
                    let mut adapter = Attempt::new(
                        artifacts,
                        c.socket.clone(),
                        c.staging.clone(),
                        manifest.job_wall_time_us,
                        &cancel,
                    )?
                    .with_control(&mut control)
                    .with_trace(trace);
                    versions::JudgementReport::V1(
                        judge_submission(
                            &mut adapter,
                            manifest,
                            g.binding.clone(),
                            g.manifest_digest.clone(),
                        )
                        .map_err(|_| error())?
                        .report,
                    )
                }
                VersionedManifest::V2(manifest) => {
                    let authorized = AuthorizedJob::admit(
                        manifest.clone(),
                        g.binding.clone(),
                        g.manifest_digest.clone(),
                        g.attempt_number,
                        &c.admission,
                    )
                    .map_err(|_| error())?;
                    let mut adapter = RuntimeAttempt::new(
                        authorized,
                        artifacts,
                        c.socket.clone(),
                        c.staging.clone(),
                        &cancel,
                    )?
                    .with_control(&mut control)
                    .with_trace(trace);
                    versions::JudgementReport::V2(
                        submission_v2::judge_submission(
                            &mut adapter,
                            manifest,
                            g.binding.clone(),
                            g.manifest_digest.clone(),
                        )
                        .map_err(|_| error())?
                        .report,
                    )
                }
            };
            transport_cancellation_versioned(
                &mut report,
                reason
                    .lock()
                    .unwrap()
                    .map(ControlFailure::code)
                    .unwrap_or(FailureCode::ControlPlaneUnavailable),
            );
            report
                .validate_for_manifest(&m, &g.manifest_digest)
                .map_err(|_| error())?;
            // Same immutable report only; a transport ambiguity never becomes success.
            for _ in 0..3 {
                let started = trace.map(|trace| {
                    trace.event("report_send_started", None, None);
                    Instant::now()
                });
                let response = r.post("/internal/report", &report, Some(&g));
                if let Some(trace) = trace {
                    trace.event(
                        "report_send_finished",
                        Some(response.as_ref().is_ok_and(|r| r.status().as_u16() == 204)),
                        started.map(micros_since),
                    );
                }
                match response {
                    Ok(response) if response.status().as_u16() == 204 => return Ok(()),
                    Ok(response) => {
                        let failure = ControlFailure::http(response.status().as_u16());
                        failure.log("report", &g, sequence);
                        if failure == ControlFailure::LeaseRejected {
                            break;
                        }
                    }
                    Err(error) => ControlFailure::transport(&error).log("report", &g, sequence),
                }
                std::thread::sleep(Duration::from_millis(200));
            }
            Err(error())
        })();
        done.store(true, Ordering::Release);
        renew.join().map_err(|_| error())?;
        if let Some(trace) = trace {
            trace.event("attempt_transport_finished", Some(result.is_ok()), None);
        }
        result
    })
}
fn stage_report(
    m: &VersionedManifest,
    binding: LeaseBinding,
    sequence: u64,
    stage: Stage,
    case_index: Option<u16>,
) -> versions::StageReport {
    match m {
        VersionedManifest::V1(_) => versions::StageReport::V1(StageReport {
            schema_version: SchemaVersion,
            kind: StageKind::Value,
            binding,
            sequence,
            stage,
            case_index,
        }),
        VersionedManifest::V2(manifest) => versions::StageReport::V2(v2::StageReport {
            schema_version: v2::SchemaVersion,
            kind: StageKind::Value,
            binding,
            sequence,
            stage,
            case_index,
            preparation_kind: manifest.language.contract().preparation_kind,
        }),
    }
}
fn transport_cancellation_versioned(report: &mut versions::JudgementReport, code: FailureCode) {
    match report {
        versions::JudgementReport::V1(r) => transport_cancellation(r, code),
        versions::JudgementReport::V2(r) => {
            if r.verdict == Verdict::Cancelled {
                r.verdict = Verdict::SystemError;
                r.failure_code = Some(code);
                if r.compilation.status == CompilationStatus::Cancelled {
                    r.compilation.status = CompilationStatus::SystemError;
                }
            }
        }
    }
}
// A task stopped by service shutdown/transport loss is an infrastructure failure.
// User cancellation is authoritative in Coordinator and completes via actual stop proof.
fn transport_cancellation(report: &mut JudgementReport, code: FailureCode) {
    if report.verdict == Verdict::Cancelled {
        report.verdict = Verdict::SystemError;
        report.failure_code = Some(code);
        if report.compilation.status == CompilationStatus::Cancelled {
            report.compilation.status = CompilationStatus::SystemError;
        }
    }
}
async fn bounded<T>(
    operation: &'static str,
    future: impl std::future::Future<Output = lapin::Result<T>>,
) -> io::Result<T> {
    tokio::time::timeout(Duration::from_secs(5), future)
        .await
        .map_err(|_| transport_error(operation, "deadline"))?
        .map_err(|failure| {
            transport_error(
                operation,
                match failure {
                    lapin::Error::IOError(_) => "io",
                    lapin::Error::ProtocolError(_) => "protocol",
                    lapin::Error::MissingHeartbeatError => "heartbeat",
                    _ => "refused",
                },
            )
        })
}
// Recovery drains the whole factory and staging tree. It must never overlap
// another slot's claim/execution, including the gap between sandbox stages.
fn reconcile_idle(c: &Config, r: &Remote, gate: &RwLock<()>, ready: bool) -> io::Result<bool> {
    // An idle consumer must not wait for a long-running sibling when there
    // is nothing to recover. Recheck under the exclusive gate before recovery.
    if r.pending(ready)?.is_empty() {
        return Ok(true);
    }
    let _idle = gate.write().map_err(|_| error())?;
    r.reconcile(c)
}
async fn consume(
    c: &Config,
    r: &Remote,
    stop: &AtomicBool,
    drain: &AtomicBool,
    gate: &RwLock<()>,
) -> io::Result<()> {
    if !reconcile_idle(c, r, gate, false)? {
        return Err(error());
    }
    let connection = bounded(
        "amqp_connect",
        Connection::connect_uri_with_config(
            amqp_uri(&c.amqp_url, c.allow_insecure_http)?,
            ConnectionProperties::default(),
            lapin::tcp::OwnedTLSConfig {
                cert_chain: c.ca_pem()?,
                ..Default::default()
            },
        ),
    )
    .await?;
    let channel = bounded("amqp_channel", connection.create_channel()).await?;
    bounded("amqp_qos", channel.basic_qos(1, BasicQosOptions::default())).await?;
    let mut arguments = FieldTable::default();
    arguments.insert("x-max-priority".into(), 10u8.into());
    arguments.insert("x-max-length".into(), 64i32.into());
    arguments.insert("x-max-length-bytes".into(), 32768i32.into());
    arguments.insert(
        "x-overflow".into(),
        lapin::types::AMQPValue::LongString("reject-publish".into()),
    );
    arguments.insert("x-message-ttl".into(), 600000i32.into());
    bounded(
        "amqp_declare",
        channel.queue_declare(
            QUEUE,
            QueueDeclareOptions {
                durable: true,
                ..Default::default()
            },
            arguments,
        ),
    )
    .await?;
    let mut consumer = bounded(
        "amqp_consume",
        channel.basic_consume(
            QUEUE,
            "kf-worker",
            BasicConsumeOptions::default(),
            FieldTable::default(),
        ),
    )
    .await?;
    while !stop.load(Ordering::Acquire) && !drain.load(Ordering::Acquire) {
        // A bounded read wait also reconciles revoked/expired attempts with no message.
        let delivery = match tokio::time::timeout(Duration::from_secs(1), consumer.next()).await {
            Err(_) => {
                if !reconcile_idle(c, r, gate, r.factory_available(c, false))? {
                    return Err(error());
                }
                None
            }
            Ok(None) => break,
            Ok(Some(v)) => Some(v.map_err(|_| transport_error("amqp_read", "refused"))?),
        };
        if let Some(delivery) = &delivery
            && decode_wire::<JudgeTaskNotification>(&delivery.data).is_err()
        {
            bounded(
                "amqp_reject",
                delivery.reject(BasicRejectOptions { requeue: false }),
            )
            .await?;
            continue;
        }
        let active = gate.read().map_err(|_| error())?;
        if stop.load(Ordering::Acquire) || drain.load(Ordering::Acquire) {
            break;
        }
        if !r.factory_available(c, true) {
            break;
        }
        let grant = r.post("/internal/claim-next", &c.admission, None)?;
        match grant.status().as_u16() {
            200 => {
                let g: versions::LeaseGrant =
                    decode_wire(&Remote::bytes(grant, MAX_WIRE_BYTES)?).map_err(|_| error())?;
                let result = execute(c, r, g.into(), stop);
                drop(active);
                if result.is_err() && !reconcile_idle(c, r, gate, false)? {
                    return Err(error());
                }
            }
            204 | 429 => drop(active),
            _ => return Err(error()),
        }
        // The queue transports wake-ups. The database owns recovery, including lost ACKs.
        if let Some(delivery) = delivery {
            bounded("amqp_ack", delivery.ack(BasicAckOptions::default())).await?;
        }
    }
    bounded("amqp_close", connection.close(200, "worker stopped")).await?;
    Ok(())
}
pub fn run(c: Config, stop: Arc<AtomicBool>, drain: Arc<AtomicBool>) -> io::Result<()> {
    StagePublication::recover(&c.staging)?;
    let remote = Remote::new(&c)?;
    if let Some(settings) = &c.shadow_registration {
        return shadow::observe(&c, settings, &remote, &stop, &drain);
    }
    let gate = RwLock::new(());
    let runtime = tokio::runtime::Handle::current();
    let heartbeat_done = AtomicBool::new(false);
    std::thread::scope(|scope| {
        if let Some(managed) = &remote.managed {
            scope.spawn(|| heartbeat_loop(&c, &remote, managed, &stop, &drain, &heartbeat_done));
        }
        let slots: Vec<_> = (0..c.slots())
            .map(|slot| {
                let (c, remote, stop, drain, gate, runtime) =
                    (&c, &remote, &stop, &drain, &gate, &runtime);
                scope.spawn(move || {
                    let _runtime = runtime.enter();
                    if let Some(managed) = &remote.managed {
                        managed_slot(c, remote, managed, stop, drain, gate, slot);
                    } else {
                        run_slot(c, remote, stop, drain, gate);
                    }
                })
            })
            .collect();
        let mut joined = Ok(());
        for slot in slots {
            if slot.join().is_err() {
                joined = Err(error());
            }
        }
        heartbeat_done.store(true, Ordering::Release);
        joined
    })?;
    // All slots have finished before a global cleanup proof is requested.
    let _ = remote.reconcile(&c);
    Ok(())
}
fn run_slot(c: &Config, remote: &Remote, stop: &AtomicBool, drain: &AtomicBool, gate: &RwLock<()>) {
    let mut failures = 0u32;
    while !stop.load(Ordering::Acquire) {
        if drain.load(Ordering::Acquire) {
            std::thread::sleep(Duration::from_millis(100));
            continue;
        }
        let result = block_on(consume(c, remote, stop, drain, gate));
        if stop.load(Ordering::Acquire) {
            break;
        }
        if result.is_ok() {
            failures = 0;
        } else {
            failures = failures.saturating_add(1).min(5);
            let code = result
                .err()
                .and_then(|e| e.into_inner())
                .and_then(|e| e.downcast::<TransportError>().ok());
            if let Some(code) = code {
                eprintln!("worker transport unavailable: {code}");
            } else {
                eprintln!("worker transport unavailable: refused");
            }
        }
        let deadline = Instant::now() + Duration::from_secs(2u64.pow(failures).min(30));
        while Instant::now() < deadline && !stop.load(Ordering::Acquire) {
            std::thread::sleep(Duration::from_millis(50));
        }
    }
}

// Type=notify ties the startup result to this process, never to a stale
// on-disk marker from an earlier session. Standalone workers need no socket.
fn notify_ready() -> io::Result<()> {
    use std::os::{
        linux::net::SocketAddrExt,
        unix::{
            ffi::OsStrExt,
            net::{SocketAddr, UnixDatagram},
        },
    };
    if let Some(name) = std::env::var_os("NOTIFY_SOCKET") {
        let address = if let Some(name) = name.as_bytes().strip_prefix(b"@") {
            SocketAddr::from_abstract_name(name)?
        } else {
            SocketAddr::from_pathname(name)?
        };
        UnixDatagram::unbound()?.send_to_addr(b"READY=1", &address)?;
    }
    Ok(())
}

fn heartbeat_loop(
    config: &Config,
    remote: &Remote,
    managed: &Managed,
    stop: &AtomicBool,
    drain: &AtomicBool,
    done: &AtomicBool,
) {
    let mut telemetry = Telemetry::default();
    let base = config
        .heartbeat_url
        .as_deref()
        .unwrap_or(&config.platform_url);
    let url = format!(
        "{}/api/v1/internal/judge-nodes/{}/heartbeat",
        base.trim_end_matches('/'),
        config.worker_id.as_uuid()
    );
    let mut notified = false;
    while !done.load(Ordering::Acquire) {
        let draining = stop.load(Ordering::Acquire) || drain.load(Ordering::Acquire);
        let ready = remote.factory_available(config, false);
        let heartbeat = telemetry.sample(config, managed, ready, draining);
        let response = remote
            .client
            .post(&url)
            .bearer_auth(&remote.service)
            .json(&heartbeat)
            .send()
            .ok()
            .and_then(|response| Remote::bytes(response, 1024).ok())
            .and_then(|payload| serde_json::from_slice::<HeartbeatReply>(&payload).ok());
        if !notified && ready && !draining && response.is_some() {
            notified = notify_ready().is_ok();
        }
        managed.observe(response.map_or(NodeStatus::Offline, |reply| reply.status));
        for _ in 0..50 {
            if done.load(Ordering::Acquire) {
                return;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
}

fn managed_slot(
    config: &Config,
    remote: &Remote,
    managed: &Managed,
    stop: &AtomicBool,
    drain: &AtomicBool,
    gate: &RwLock<()>,
    slot: u32,
) {
    // Process shutdown and Drain both close admission. The execution loop
    // still honours user cancellation, lease loss and sandbox deadlines.
    let running = AtomicBool::new(false);
    let mut uncertain = None;
    // A slot excluded by a smaller policy must not consume a sibling's poll.
    // Only the legacy endpoint needs a shared throttle across slots.
    let mut backoff = 100u64;
    let local_poll = Mutex::new(None);
    let throttle = if managed.session.get().is_some() {
        &local_poll
    } else {
        &managed.next_claim
    };
    while !stop.load(Ordering::Acquire) {
        let result = (|| -> io::Result<bool> {
            let mut next = throttle.lock().map_err(|_| error())?;
            if next.is_some_and(|deadline| deadline > Instant::now()) {
                return Ok(false);
            }
            *next = Some(Instant::now() + Duration::from_secs(1));
            // Serialize cleanup with claims, including while draining. Never
            // advertise consumer readiness until all revoked work is cleared.
            let ready = managed.can_claim(drain) && remote.factory_available(config, false);
            if !reconcile_idle(config, remote, gate, ready)? || !ready {
                return Ok(false);
            }
            let active = gate.read().map_err(|_| error())?;
            if stop.load(Ordering::Acquire)
                || !managed.can_claim(drain)
                || !remote.factory_available(config, true)
            {
                return Ok(false);
            }
            // A dynamic wait owns no cleanup gate. A committed grant still
            // has to pass immediate renew before any staging or execution.
            let (response, active) = if let Some(session) = managed.session.get() {
                drop(active);
                drop(next);
                let Some(response) = shadow::pull(
                    remote,
                    managed,
                    session,
                    slot,
                    config.control_timeout_ms,
                    &mut uncertain,
                )?
                else {
                    return Ok(false);
                };
                (response, gate.read().map_err(|_| error())?)
            } else {
                let response = remote.post("/internal/claim-next", &config.admission, None)?;
                drop(next);
                (response, active)
            };
            match response.status().as_u16() {
                401 | 403 => {
                    eprintln!("judge pull authentication failed");
                    stop.store(true, Ordering::Release);
                    return Err(error());
                }
                204 | 429 => {
                    if managed.session.get().is_some() {
                        let jitter = uuid::Uuid::new_v4().as_u128() as u64 % backoff;
                        *throttle.lock().map_err(|_| error())? =
                            Some(Instant::now() + Duration::from_millis(backoff + jitter));
                        backoff = (backoff * 2).min(500);
                    }
                    return Ok(false);
                }
                200 => {}
                _ => return Err(error()),
            }
            let grant: versions::LeaseGrant =
                decode_wire(&Remote::bytes(response, MAX_WIRE_BYTES)?).map_err(|_| error())?;
            uncertain = None;
            *throttle.lock().map_err(|_| error())? = None;
            backoff = 100;
            let job = managed.active_job();
            let result = execute(config, remote, grant.into(), &running);
            drop(job);
            drop(active);
            result.map(|()| true)
        })();
        if !matches!(result, Ok(true)) {
            std::thread::sleep(Duration::from_millis(150));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn config_value() -> serde_json::Value {
        serde_json::json!({
            "worker_id": "11111111-1111-4111-8111-111111111111",
            "service_token": "a".repeat(64),
            "coordinator_url": "http://127.0.0.1/",
            "platform_url": "http://127.0.0.1/",
            "amqp_url": "amqp://fixture:temporary@127.0.0.1/",
            "socket": "/private/control.sock",
            "staging": "/private/staging",
            "admission": serde_json::from_slice::<serde_json::Value>(include_bytes!(
                "../../../../tests/fixtures/contracts/judge-admission.valid.json"
            )).unwrap()
        })
    }
    #[test]
    fn maintained_factory_claims_consume_the_observed_reserve_once() {
        let mut value = config_value();
        value.as_object_mut().unwrap().remove("service_token");
        value["node_token"] = serde_json::Value::String("b".repeat(64));
        let mut config: Config = serde_json::from_value(value).unwrap();
        config.require_maintained_factory().unwrap();
        let remote = Remote::new(&config).unwrap();
        *remote.factory_status.lock().unwrap() = Some(FactoryReadiness {
            checked_at: Instant::now(),
            available: true,
            claim_available: true,
        });

        assert!(remote.factory_available(&config, false));
        assert!(remote.factory_available(&config, true));
        assert!(remote.factory_available(&config, false));
        assert!(!remote.factory_available(&config, true));
    }

    #[test]
    fn slots_default_to_one_and_accept_bounded_parallelism() {
        let mut value = config_value();
        value["admission"]
            .as_object_mut()
            .unwrap()
            .remove("max_concurrent_jobs");
        value["admission"]
            .as_object_mut()
            .unwrap()
            .remove("prefetch");
        let c: Config = serde_json::from_value(value.clone()).unwrap();
        assert_eq!(c.admission.max_concurrent_jobs(), 1);
        for slots in [2, 4] {
            value["admission"]["max_concurrent_jobs"] = slots.into();
            value["admission"]["prefetch"] = slots.into();
            let c: Config = serde_json::from_value(value.clone()).unwrap();
            c.admission.validate().unwrap();
            assert_eq!(c.admission.max_concurrent_jobs(), slots);
        }
    }
    #[test]
    fn active_slots_exclude_global_recovery_until_all_finish() {
        let gate = RwLock::new(());
        let first = gate.read().unwrap();
        let second = gate.read().unwrap();
        assert!(gate.try_write().is_err());
        drop(first);
        assert!(gate.try_write().is_err());
        drop(second);
        assert!(gate.try_write().is_ok());
    }
    #[test]
    fn remote_endpoints_require_tls_and_keep_numeric_broker_hosts() {
        for url in [
            "https://judge.example/",
            "https://192.0.2.1:8443/",
            "http://127.0.0.1:8100/",
        ] {
            assert!(endpoint(url, false, false).is_ok());
        }
        for url in [
            "http://judge.example/",
            "http://192.0.2.1/",
            "https://user:secret@judge.example/",
            "https://judge.example/prefix",
        ] {
            assert!(endpoint(url, false, false).is_err());
        }
        for (raw, host) in [
            ("amqps://fixture:temporary@192.0.2.1/", "192.0.2.1"),
            (
                "amqps://fixture:temporary@broker.example/",
                "broker.example",
            ),
        ] {
            assert_eq!(amqp_uri(raw, false).unwrap().authority.host, host);
        }
    }
    #[test]
    fn remote_cleartext_requires_explicit_opt_in() {
        let mut value = config_value();
        let default: Config = serde_json::from_value(value.clone()).unwrap();
        assert!(!default.allow_insecure_http);

        for allow in [false, true] {
            value["allow_insecure_http"] = allow.into();
            let config: Config = serde_json::from_value(value.clone()).unwrap();
            for host in ["192.0.2.1", "worker.example"] {
                assert_eq!(
                    endpoint(
                        &format!("http://{host}/"),
                        false,
                        config.allow_insecure_http
                    )
                    .is_ok(),
                    allow
                );
                let broker = format!("amqp://fixture:temporary@{host}/");
                assert_eq!(amqp_uri(&broker, config.allow_insecure_http).is_ok(), allow);
            }
        }
    }
    #[test]
    fn trusted_control_allowance_defaults_and_refuses_unbounded_values() {
        let value = config_value();
        let c: Config = serde_json::from_value(value.clone()).unwrap();
        assert_eq!(c.control_timeout().unwrap(), Duration::from_secs(2));
        for ms in [1000, 5000] {
            let mut v = value.clone();
            v["control_timeout_ms"] = ms.into();
            let c: Config = serde_json::from_value(v).unwrap();
            assert_eq!(c.control_timeout().unwrap(), Duration::from_millis(ms));
        }
        for ms in [0, 999, 5001, u64::MAX] {
            let mut v = value.clone();
            v["control_timeout_ms"] = ms.into();
            let c: Config = serde_json::from_value(v).unwrap();
            assert!(Remote::new(&c).is_err());
        }
        for invalid in [serde_json::Value::Null, "5000".into(), (-1).into()] {
            let mut v = value.clone();
            v["control_timeout_ms"] = invalid;
            assert!(serde_json::from_value::<Config>(v).is_err());
        }
    }
    #[test]
    fn shadow_identity_is_private_exclusive_and_survives_restart() {
        use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
        let dir = std::env::temp_dir().join(format!("kf-node-{}", uuid::Uuid::new_v4()));
        fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
        let mut value = config_value();
        for key in ["worker_id", "service_token", "amqp_url"] {
            value.as_object_mut().unwrap().remove(key);
        }
        value["shadow_registration"] = serde_json::json!({
            "identity_dir": dir, "hostname":"demo","region":"east",
            "task_cpu_millicores":1000,"requested_weight":100,
            "resource_budget":{"cpu_millicores":1000,"memory_bytes":536870912},
            "runtime_catalog_digest":"a".repeat(64)
        });
        let bytes = serde_json::to_vec(&value).unwrap();
        assert!(shadow::load(&bytes).is_err());
        fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(dir.join("ticket"))
            .unwrap();
        let first = shadow::load(&bytes).unwrap();
        assert!(shadow::load(&bytes).is_err());
        assert_eq!(
            fs::metadata(dir.join("identity.json")).unwrap().mode() & 0o777,
            0o600
        );
        let id = first.worker_id;
        let secret = first.node_token.clone().unwrap();
        drop(first);
        let resumed = shadow::load(&bytes).unwrap();
        assert_eq!(resumed.worker_id, id);
        assert_eq!(resumed.node_token, Some(secret));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn private_config_loader_enforces_control_allowance_before_startup() {
        use std::io::{Seek, Write};
        use std::os::unix::fs::OpenOptionsExt;
        let path = std::env::temp_dir().join(format!("kf-worker-config-{}", uuid::Uuid::new_v4()));
        let mut file = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&path)
            .unwrap();
        for ms in [None, Some(5000), Some(0), Some(5001)] {
            let mut value = config_value();
            if let Some(ms) = ms {
                value["control_timeout_ms"] = ms.into();
            }
            file.set_len(0).unwrap();
            file.rewind().unwrap();
            file.write_all(&serde_json::to_vec(&value).unwrap())
                .unwrap();
            file.flush().unwrap();
            let loaded = Config::load(&path);
            assert_eq!(loaded.is_ok(), matches!(ms, None | Some(5000)));
        }
        drop(file);
        fs::remove_file(path).unwrap();
    }
    fn artifact_response_fixture(statuses: &[u16]) -> (io::Result<Vec<u8>>, usize, Duration) {
        use std::io::Write;
        use std::net::TcpListener;
        use std::sync::atomic::AtomicUsize;
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let stop = AtomicBool::new(false);
        let count = AtomicUsize::new(0);
        std::thread::scope(|scope| {
            scope.spawn(|| {
                while !stop.load(Ordering::Acquire) {
                    let (mut stream, _) = match listener.accept() {
                        Ok(v) => v,
                        Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                            std::thread::sleep(Duration::from_millis(5));
                            continue;
                        }
                        Err(e) => panic!("fixture listener: {e}"),
                    };
                    stream.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
                    let mut request = [0; 4096];
                    let _ = stream.read(&mut request);
                    let index = count.fetch_add(1, Ordering::AcqRel);
                    let status = statuses[index.min(statuses.len()-1)];
                    let _ = write!(stream, "HTTP/1.1 {status} Fixture\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok");
                }
            });
            let c: Config = serde_json::from_value(config_value()).unwrap();
            let grant: versions::LeaseGrant = decode_wire(include_bytes!(
                "../../../../tests/fixtures/contracts-v2/judge-lease.valid.json"
            ))
            .unwrap();
            let artifacts = RemoteArtifacts {
                client: Remote::new(&c).unwrap().artifact_client,
                base,
                grant: grant.into(),
                node_token: None,
                managed: None,
            };
            let start = Instant::now();
            let result = artifacts.get("/fixture", 2);
            let elapsed = start.elapsed();
            stop.store(true, Ordering::Release);
            (result, count.load(Ordering::Acquire), elapsed)
        })
    }
    #[test]
    fn artifact_backpressure_waits_without_retrying_authorization_failures() {
        let (result, count, _) = artifact_response_fixture(&[429, 200]);
        assert_eq!(result.unwrap(), b"ok");
        assert_eq!(count, 2);
        let (result, count, _) = artifact_response_fixture(&[404]);
        assert!(result.is_err());
        assert_eq!(count, 1);
    }
    #[test]
    fn artifact_backpressure_keeps_original_total_deadline() {
        let (result, count, elapsed) = artifact_response_fixture(&[429]);
        assert!(result.is_err());
        assert!(count > 1);
        assert!(elapsed >= Duration::from_secs(2));
        assert!(elapsed < Duration::from_secs(4));
    }
    #[test]
    fn real_delayed_control_response_does_not_extend_artifact_transport() {
        use std::io::Write;
        use std::net::TcpListener;
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let url = format!("http://{}/", listener.local_addr().unwrap());
        let server = std::thread::spawn(move || {
            for _ in 0..3 {
                let end = Instant::now() + Duration::from_secs(12);
                let mut connection = loop {
                    match listener.accept() {
                        Ok((connection, _)) => break connection,
                        Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                            assert!(Instant::now() < end);
                            std::thread::sleep(Duration::from_millis(10));
                        }
                        Err(e) => panic!("test listener: {e}"),
                    }
                };
                connection
                    .set_read_timeout(Some(Duration::from_secs(1)))
                    .unwrap();
                let mut request = [0u8; 4096];
                assert!(connection.read(&mut request).unwrap() > 0);
                std::thread::sleep(Duration::from_secs(3));
                let _ = connection.write_all(
                    b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}",
                );
            }
        });
        let mut value = config_value();
        value["coordinator_url"] = url.clone().into();
        let c: Config = serde_json::from_value(value.clone()).unwrap();
        let default = Remote::new(&c).unwrap();
        assert!(
            default
                .post("/internal/claim", &serde_json::json!({}), None)
                .is_err()
        );
        value["control_timeout_ms"] = 5000.into();
        let c: Config = serde_json::from_value(value).unwrap();
        let configured = Remote::new(&c).unwrap();
        let response = configured
            .post("/internal/claim", &serde_json::json!({}), None)
            .unwrap();
        assert_eq!(Remote::bytes(response, 2).unwrap(), b"{}");
        assert!(configured.artifact_client.get(url).send().is_err());
        server.join().unwrap();
    }
    #[test]
    fn versioned_manifest_is_bound_to_lease_generation_digest_and_identity() {
        for (raw, version) in [
            (
                &include_bytes!("../../../../tests/fixtures/contracts/judge-manifest.valid.json")[..],
                1,
            ),
            (
                &include_bytes!(
                    "../../../../tests/fixtures/contracts-v2/judge-manifest.valid-python313.json"
                )[..],
                2,
            ),
        ] {
            let m: VersionedManifest = decode_wire(raw).unwrap();
            let base: versions::LeaseGrant = decode_wire(include_bytes!(
                "../../../../tests/fixtures/contracts-v2/judge-lease.valid.json"
            ))
            .unwrap();
            let mut g: Grant = base.into();
            g.version = version;
            g.binding.evaluation_id = m.evaluation_id();
            g.manifest_digest = format!("{:x}", Sha256::digest(m.canonical_bytes().unwrap()))
                .try_into()
                .unwrap();
            assert_eq!(authorized_manifest(raw, &g).unwrap(), m);
            g.version = 3 - version;
            assert!(authorized_manifest(raw, &g).is_err());
            g.version = version;
            g.manifest_digest = "f".repeat(64).try_into().unwrap();
            assert!(authorized_manifest(raw, &g).is_err());
        }
    }

    #[test]
    fn attempt_trace_records_failed_preparation_and_report_retry() {
        use std::{
            io::{BufRead, BufReader, Write},
            net::TcpListener,
        };
        #[derive(Clone, Default)]
        struct EventBuffer(Arc<Mutex<Vec<u8>>>);
        impl Write for EventBuffer {
            fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
                self.0.lock().unwrap().write(bytes)
            }
            fn flush(&mut self) -> io::Result<()> {
                Ok(())
            }
        }

        for (raw, admission) in [
            (
                include_bytes!("../../../../tests/fixtures/contracts/judge-manifest.valid.json")
                    .as_slice(),
                include_bytes!("../../../../tests/fixtures/contracts/judge-admission.valid.json")
                    .as_slice(),
            ),
            (
                include_bytes!(
                    "../../../../tests/fixtures/contracts-v2/judge-manifest.valid-python313.json"
                )
                .as_slice(),
                include_bytes!(
                    "../../../../tests/fixtures/contracts-v2/judge-admission.valid.json"
                )
                .as_slice(),
            ),
        ] {
            let m: VersionedManifest = decode_wire(raw).unwrap();
            let mut g: Grant = decode_wire::<versions::LeaseGrant>(include_bytes!(
                "../../../../tests/fixtures/contracts-v2/judge-lease.valid.json"
            ))
            .unwrap()
            .into();
            let mut c: Config = serde_json::from_value(config_value()).unwrap();
            c.admission = decode_wire(admission).unwrap();
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            c.platform_url = format!("http://{}", listener.local_addr().unwrap());
            c.coordinator_url = c.platform_url.clone();
            g.binding.worker_id = c.worker_id;
            g.binding.evaluation_id = m.evaluation_id();
            g.version = m.version();
            g.manifest_digest = format!("{:x}", Sha256::digest(m.canonical_bytes().unwrap()))
                .try_into()
                .unwrap();
            g.expires_at_unix_ms = (SystemTime::now().duration_since(UNIX_EPOCH).unwrap()
                + Duration::from_secs(30))
            .as_millis()
            .try_into()
            .unwrap();

            listener.set_nonblocking(true).unwrap();
            let server = std::thread::spawn(move || {
                let end = Instant::now() + Duration::from_secs(5);
                let mut reports = Vec::new();
                for (path, status, body) in [
                    ("/manifest", 200, raw),
                    ("/internal/stage", 204, b"".as_slice()),
                    ("/artifacts/", 404, b"".as_slice()),
                    ("/internal/report", 503, b"".as_slice()),
                    ("/internal/report", 204, b"".as_slice()),
                ] {
                    let mut stream = loop {
                        match listener.accept() {
                            Ok((stream, _)) => break stream,
                            Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                                assert!(Instant::now() < end, "no request for {path}");
                                std::thread::sleep(Duration::from_millis(5));
                            }
                            Err(e) => panic!("fixture listener: {e}"),
                        }
                    };
                    stream
                        .set_read_timeout(Some(Duration::from_secs(2)))
                        .unwrap();
                    let mut reader = BufReader::new(&mut stream);
                    let mut line = String::new();
                    reader.read_line(&mut line).unwrap();
                    assert!(line.split_whitespace().nth(1).unwrap().contains(path));
                    let mut length = 0;
                    loop {
                        line.clear();
                        assert!(reader.read_line(&mut line).unwrap() > 0);
                        if line == "\r\n" {
                            break;
                        }
                        if let Some(value) =
                            line.to_ascii_lowercase().strip_prefix("content-length:")
                        {
                            length = value.trim().parse().unwrap();
                        }
                    }
                    let mut payload = vec![0; length];
                    reader.read_exact(&mut payload).unwrap();
                    if path == "/internal/report" {
                        reports.push(payload);
                    }
                    write!(
                        stream,
                        "HTTP/1.1 {status} Test\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        body.len()
                    )
                    .unwrap();
                    stream.write_all(body).unwrap();
                }
                reports
            });
            let output = EventBuffer::default();
            let capture = output.clone();
            let subscriber = tracing_subscriber::fmt()
                .json()
                .with_writer(move || capture.clone())
                .with_max_level(tracing::Level::DEBUG)
                .finish();
            let r = Remote::new(&c).unwrap();
            tracing::subscriber::with_default(subscriber, || {
                execute(&c, &r, g.clone(), &AtomicBool::new(false))
            })
            .unwrap();
            let reports = server.join().unwrap();
            assert_eq!(reports[0], reports[1]);
            let report: versions::JudgementReport = decode_wire(&reports[0]).unwrap();
            report
                .validate_for_manifest(&m, &g.manifest_digest)
                .unwrap();
            let report: serde_json::Value = serde_json::from_slice(&reports[0]).unwrap();
            assert_eq!(report["failure_code"], "artifact_unavailable");

            let output = output.0.lock().unwrap();
            let events: Vec<_> = std::str::from_utf8(&output)
                .unwrap()
                .lines()
                .map(|line| serde_json::from_str::<serde_json::Value>(line).unwrap())
                .filter(|event| event["target"] == "kf_worker::attempt")
                .map(|event| event["fields"].clone())
                .collect();
            assert_eq!(
                events
                    .iter()
                    .map(|event| event["operation"].as_str().unwrap())
                    .collect::<Vec<_>>(),
                [
                    "manifest_read_finished",
                    "manifest_admission_finished",
                    "execution_input_preparation_started",
                    "report_send_started",
                    "report_send_finished",
                    "report_send_started",
                    "report_send_finished",
                    "attempt_transport_finished",
                ]
            );
            assert_eq!(events[2]["stage"], "compiling");
            assert_eq!(events[4]["success"], false);
            assert_eq!(events[6]["success"], true);
            for event in &events {
                assert_eq!(event["evaluation_id"], report["binding"]["evaluation_id"]);
                assert_eq!(event["attempt_id"], report["binding"]["attempt_id"]);
                assert_eq!(event["worker_id"], report["binding"]["worker_id"]);
                assert_eq!(event["fencing_version"], g.binding.fencing_version);
                assert_eq!(event["protocol_version"], g.version);
                assert!(!event.to_string().contains(g.lease_token.expose_secret()));
                assert!(!event.to_string().contains(g.manifest_digest.as_str()));
            }
            assert!(
                events
                    .windows(2)
                    .all(|pair| pair[0]["elapsed_us"].as_u64().unwrap()
                        <= pair[1]["elapsed_us"].as_u64().unwrap())
            );
        }
    }
    #[test]
    fn preparation_stage_and_pending_stop_retain_exact_protocol_generation() {
        let raw = include_bytes!(
            "../../../../tests/fixtures/contracts-v2/judge-manifest.valid-python313.json"
        );
        let m: VersionedManifest = decode_wire(raw).unwrap();
        let g: versions::LeaseGrant = decode_wire(include_bytes!(
            "../../../../tests/fixtures/contracts-v2/judge-lease.valid.json"
        ))
        .unwrap();
        let mut g: Grant = g.into();
        g.binding.evaluation_id = m.evaluation_id();
        let report = stage_report(&m, g.binding.clone(), 1, Stage::Compiling, None);
        report.validate_for_manifest(&m).unwrap();
        let value = serde_json::to_value(report).unwrap();
        assert_eq!(value["schema_version"], 2);
        assert_eq!(value["preparation_kind"], "syntax_check");
        for version in [1, 2, 3] {
            let mut pending = serde_json::json!({"binding":g.binding,"case_count":2});
            if version != 1 {
                pending["schema_version"] = serde_json::json!(version);
            }
            let p: Pending = serde_json::from_value(pending).unwrap();
            if version == 3 {
                assert!(p.stopped(true).is_err());
                continue;
            }
            let stopped = serde_json::to_value(p.stopped(true).unwrap()).unwrap();
            assert_eq!(stopped["schema_version"], version);
            assert_eq!(
                stopped,
                serde_json::json!({"schema_version":version,"kind":"judge.stopped","binding":g.binding,"cleanup_complete":true})
            );
        }
        let mut legacy: VersionedManifest = decode_wire(include_bytes!(
            "../../../../tests/fixtures/contracts/judge-manifest.valid.json"
        ))
        .unwrap();
        if let VersionedManifest::V1(m) = &mut legacy {
            m.evaluation_id = g.binding.evaluation_id;
        }
        let report = stage_report(&legacy, g.binding, 1, Stage::Compiling, None);
        let value = serde_json::to_value(&report).unwrap();
        assert_eq!(value["schema_version"], 1);
        assert!(value.get("preparation_kind").is_none());
        report.validate_for_manifest(&legacy).unwrap();
    }
    #[test]
    fn amqp_numeric_authority_and_default_vhost_are_preserved() {
        for (raw, host, vhost) in [
            ("amqp://fixture:temporary@127.0.0.2:5672/", "127.0.0.2", "/"),
            (
                "amqp://fixture:temporary@127.0.0.1:5672/%2f",
                "127.0.0.1",
                "/",
            ),
            ("amqp://fixture:temporary@[::1]:5672/named", "::1", "named"),
        ] {
            let uri = amqp_uri(raw, false).unwrap();
            assert_eq!(uri.authority.host, host);
            assert_eq!(uri.vhost, vhost);
        }
        assert!(amqp_uri("amqp://fixture:temporary@example.invalid/", false).is_err());
        assert!(amqp_uri("amqp://fixture:temporary@192.0.2.1/", false).is_err());
    }
    #[test]
    fn control_failure_codes_and_first_cancel_reason_are_distinct() {
        for status in [400, 401, 403, 429, 500, 503] {
            assert_eq!(
                ControlFailure::http(status).code(),
                FailureCode::ControlPlaneUnavailable
            );
        }
        assert_eq!(ControlFailure::http(409).code(), FailureCode::LeaseLost);
        assert_eq!(ControlFailure::LeaseExpired.code(), FailureCode::LeaseLost);
        assert_eq!(
            ControlFailure::WorkerShutdown.code(),
            FailureCode::WorkerShutdown
        );
        for failure in [
            ControlFailure::Timeout,
            ControlFailure::Transport,
            ControlFailure::BodyRead,
            ControlFailure::InvalidResponse,
            ControlFailure::InvalidDeadline,
        ] {
            assert_eq!(failure.code(), FailureCode::ControlPlaneUnavailable);
        }
        let reason = Mutex::new(None);
        let cancel = AtomicBool::new(false);
        assert_eq!(
            cancel_control(&reason, &cancel, ControlFailure::Timeout),
            FailureCode::ControlPlaneUnavailable
        );
        assert!(cancel.load(Ordering::Acquire));
        assert_eq!(
            cancel_control(&reason, &cancel, ControlFailure::LeaseRejected),
            FailureCode::ControlPlaneUnavailable
        );
        assert_eq!(*reason.lock().unwrap(), Some(ControlFailure::Timeout));
    }
    fn renew_fixture(status: u16, body: &str, delay: Duration) -> Result<Instant, ControlFailure> {
        use std::io::Write;
        use std::net::TcpListener;
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        std::thread::scope(|scope| {
            let server = scope.spawn(|| {
                let (mut stream, _) = listener.accept().unwrap();
                stream.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
                let mut request = [0; 4096];
                let _ = stream.read(&mut request);
                std::thread::sleep(delay);
                let _ = write!(stream, "HTTP/1.1 {status} Fixture\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
            });
            let client = Client::builder()
                .no_proxy()
                .timeout(Duration::from_millis(100))
                .build()
                .unwrap();
            let remote = Remote {
                factory_status: Arc::default(),
                artifact_client: client.clone(),
                client,
                base,
                service: "fixture".into(),
                node_id: None,
                managed: None,
            };
            let grant: versions::LeaseGrant = decode_wire(include_bytes!(
                "../../../../tests/fixtures/contracts-v2/judge-lease.valid.json"
            ))
            .unwrap();
            let result = renew_deadline(&remote, &grant.into());
            server.join().unwrap();
            result
        })
    }
    #[test]
    fn renewal_http_transport_and_payload_failures_are_not_lease_expiry() {
        for status in [401, 403, 429, 503] {
            assert_eq!(
                renew_fixture(status, "{}", Duration::ZERO).unwrap_err(),
                ControlFailure::Http(status)
            );
        }
        assert_eq!(
            renew_fixture(409, "{}", Duration::ZERO).unwrap_err(),
            ControlFailure::LeaseRejected
        );
        assert_eq!(
            renew_fixture(200, "not json", Duration::ZERO).unwrap_err(),
            ControlFailure::InvalidResponse
        );
        assert_eq!(
            renew_fixture(200, "{}", Duration::ZERO).unwrap_err(),
            ControlFailure::InvalidResponse
        );
        assert_eq!(
            renew_fixture(200, r#"{"expires_at_unix_ms":0}"#, Duration::ZERO).unwrap_err(),
            ControlFailure::InvalidDeadline
        );
        assert_eq!(
            renew_fixture(200, "{}", Duration::from_millis(200)).unwrap_err(),
            ControlFailure::Timeout
        );
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_millis() as u64;
        assert!(
            renew_fixture(
                200,
                &format!(r#"{{"expires_at_unix_ms":{}}}"#, now + 8000),
                Duration::ZERO
            )
            .is_ok()
        );
        assert_eq!(
            renew_fixture(
                200,
                &format!(r#"{{"expires_at_unix_ms":{}}}"#, now + 600000),
                Duration::ZERO
            )
            .unwrap_err(),
            ControlFailure::InvalidDeadline
        );
    }
    #[test]
    fn both_protocols_preserve_new_control_cancellation_codes() {
        for raw in [
            include_bytes!("../../../../tests/fixtures/contracts/judge-result.valid-cancel-before-compile.json").as_slice(),
            include_bytes!("../../../../tests/fixtures/contracts-v2/judge-result.valid-cancel-before-compile.json").as_slice(),
        ] {
            for code in [FailureCode::ControlPlaneUnavailable, FailureCode::WorkerShutdown] {
                let mut report: versions::JudgementReport = decode_wire(raw).unwrap();
                transport_cancellation_versioned(&mut report, code);
                let value = serde_json::to_value(&report).unwrap();
                assert_eq!(value["failure_code"], serde_json::to_value(code).unwrap());
                assert_eq!(value["verdict"], "system_error");
                let _: versions::JudgementReport = decode_wire(&serde_json::to_vec(&report).unwrap()).unwrap();
            }
        }
    }
    #[test]
    fn stopped_transport_cannot_claim_user_cancellation() {
        let mut report: JudgementReport = decode_wire(include_bytes!(
            "../../../../tests/fixtures/contracts/judge-result.valid.json"
        ))
        .unwrap();
        transport_cancellation(&mut report, FailureCode::LeaseLost);
        assert_eq!(report.verdict, Verdict::Accepted);
        assert_eq!(report.failure_code, None);
        report.cases.last_mut().unwrap().verdict = Verdict::Cancelled;
        report.verdict = Verdict::Cancelled;
        report.validate().unwrap();
        transport_cancellation(&mut report, FailureCode::LeaseLost);
        assert_eq!(report.failure_code, Some(FailureCode::LeaseLost));
        assert_eq!(report.verdict, Verdict::SystemError);
        report.validate().unwrap();
        report.cases.clear();
        report.run_cpu_time_us = None;
        report.run_memory_peak_bytes = None;
        report.compilation.program = None;
        report.compilation.status = CompilationStatus::Cancelled;
        report.verdict = Verdict::Cancelled;
        report.failure_code = None;
        report.validate().unwrap();
        transport_cancellation(&mut report, FailureCode::LeaseLost);
        assert_eq!(report.compilation.status, CompilationStatus::SystemError);
        report.validate().unwrap();
    }
}
