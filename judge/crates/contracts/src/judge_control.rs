//! Control protocol v2. Never authorizes execution.
use crate::{
    judge_nodes::NodeStatus,
    judging::{
        Digest, I64_MAX, Identifier, LeaseBinding, Validation, bounded, required_option,
        validated_struct,
    },
    judging_v2::{JudgeMode, Language},
    judging_versions::NodeAdmission,
};
use serde::{Deserialize, Serialize, de::Error};

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(try_from = "u16", into = "u16")]
pub struct ControlVersion;
impl TryFrom<u16> for ControlVersion {
    type Error = &'static str;
    fn try_from(v: u16) -> Result<Self, Self::Error> {
        (v == 2)
            .then_some(Self)
            .ok_or("unsupported control version")
    }
}
impl From<ControlVersion> for u16 {
    fn from(_: ControlVersion) -> Self {
        2
    }
}

macro_rules! enumeration {
    ($name:ident { $($variant:ident),+ }) => {
        #[derive(Clone,Copy,Debug,Serialize,Deserialize,PartialEq,Eq)]
        #[serde(rename_all="snake_case")]
        pub enum $name { $($variant),+ }
    }
}
enumeration!(AuthMode { Enroll, Resume });
enumeration!(Mode {
    Online,
    Drain,
    Maintenance,
    Disabled
});
enumeration!(Workload {
    Any,
    ContestOnly,
    DailyOnly
});
enumeration!(Action {
    FactoryHealth,
    RuntimeMount,
    SandboxSmoke,
    ConfigSummary,
    ResetCircuit,
    ForceCleanup
});
enumeration!(Stage {
    Factory,
    Mount,
    Compile,
    Run,
    Cleanup,
    Config,
    Circuit
});
enumeration!(MemoryStage {
    Compile,
    Run,
    Checker
});
enumeration!(Failure {
    Unavailable,
    Timeout,
    IdentityMismatch,
    IsolationFailed,
    CleanupPending,
    PolicyConflict
});
enumeration!(Executor {
    Worker,
    Coordinator
});
enumeration!(Status {
    Accepted,
    Delivered,
    Running,
    Succeeded,
    Failed,
    Rejected,
    Expired,
    Unknown
});

fn positive(v: u64) -> Validation {
    bounded(v, 1, I64_MAX)
}
fn distinct<T: PartialEq>(v: &[T]) -> bool {
    v.iter().enumerate().all(|(i, a)| !v[..i].contains(a))
}
fn label(s: &str) -> bool {
    let alnum = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit();
    s.len() <= 32
        && s.bytes().next().is_some_and(alnum)
        && s.bytes().all(|b| alnum(b) || matches!(b, b'-' | b'_'))
}
fn tags(v: &[String]) -> bool {
    v.len() <= 16 && distinct(v) && v.iter().all(|s| label(s))
}

validated_struct!(ResourceBudget {
    cpu_millicores: u64,
    memory_bytes: u64
});
impl ResourceBudget {
    fn validate(&self) -> Validation {
        positive(self.cpu_millicores)?;
        positive(self.memory_bytes)
    }
}

validated_struct!(WorkerCapabilities {
    capacity_slots: u32,
    factory_max_runs: u32,
    task_cpu_millicores: u64,
    resource_budget: ResourceBudget,
    admission: NodeAdmission,
    manifest_versions: Vec<u8>,
    supported_languages: Vec<Language>,
    checker_modes: Vec<JudgeMode>,
    #[serde(default)]
    supported_actions: Vec<Action>,
    file_io: bool,
    factory_config_digest: Digest,
    runtime_catalog_digest: Digest,
});
impl WorkerCapabilities {
    pub fn validate(&self) -> Validation {
        self.admission.validate()?;
        self.resource_budget.validate()?;
        bounded(
            self.capacity_slots.into(),
            1,
            self.admission.max_concurrent_jobs().into(),
        )?;
        bounded(self.factory_max_runs.into(), 1, 32)?;
        bounded(
            self.task_cpu_millicores,
            1,
            self.resource_budget.cpu_millicores,
        )?;
        let (legacy, multi) = match &self.admission {
            NodeAdmission::Legacy(_) => (true, None),
            NodeAdmission::Multi(p) => (false, Some(p)),
            NodeAdmission::Registry(r) => (r.legacy.is_some(), r.multi_runtime.as_ref()),
        };
        let mut langs = if legacy {
            vec![Language::C17, Language::Cpp20]
        } else {
            vec![]
        };
        if let Some(p) = multi {
            for cap in &p.capabilities {
                if !langs.contains(&cap.language) {
                    langs.push(cap.language);
                }
            }
        }
        let modes = multi.map_or(&[][..], |p| p.checker_modes.as_slice());
        if self.manifest_versions.len() != usize::from(legacy) + usize::from(multi.is_some())
            || self.manifest_versions.contains(&1) != legacy
            || self.manifest_versions.contains(&2) != multi.is_some()
            || langs.len() != self.supported_languages.len()
            || !langs.iter().all(|l| self.supported_languages.contains(l))
            || modes.len() != self.checker_modes.len()
            || !modes.iter().all(|m| self.checker_modes.contains(m))
            || self.supported_actions.len() > 4
            || !distinct(&self.supported_actions)
            || self
                .supported_actions
                .iter()
                .any(|a| matches!(a, Action::ForceCleanup | Action::ResetCircuit))
            || (self.file_io && multi.is_none())
        {
            return Err("inconsistent worker capabilities");
        }
        Ok(())
    }

    pub fn validate_budget(&self) -> Validation {
        if self.resource_budget.memory_bytes < self.admission.stage_memory_ceiling() {
            return Err("worker budget cannot fit the admitted single-job memory ceiling");
        }
        if self.checker_modes.contains(&JudgeMode::Interactive)
            && (self.factory_max_runs < 2
                || self.task_cpu_millicores > self.resource_budget.cpu_millicores / 2)
        {
            return Err("interactive mode requires two helpers and two CPU quotas");
        }
        Ok(())
    }

    /// Recursively sorted JSON keys and normalized sets, hashed by the transport.
    pub fn canonical_bytes(&self) -> Result<Vec<u8>, &'static str> {
        self.validate()?;
        let mut data = serde_json::to_value(self).map_err(|_| "invalid capabilities")?;
        for key in [
            "manifest_versions",
            "supported_languages",
            "checker_modes",
            "supported_actions",
        ] {
            data[key]
                .as_array_mut()
                .ok_or("missing set")?
                .sort_by_key(|v| v.to_string());
        }
        let admission = &mut data["admission"];
        let multi = if admission.get("multi_runtime").is_some() {
            &mut admission["multi_runtime"]
        } else {
            admission
        };
        if let Some(caps) = multi.get_mut("capabilities").and_then(|v| v.as_array_mut()) {
            caps.sort_by_key(|v| v["language"].to_string());
        }
        if let Some(modes) = multi
            .get_mut("checker_modes")
            .and_then(|v| v.as_array_mut())
        {
            modes.sort_by_key(|v| v.to_string());
        }
        serde_json::to_vec(&data).map_err(|_| "invalid capabilities")
    }
}
fn weight_default() -> u32 {
    100
}
fn present_hash<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Option<Digest>, D::Error> {
    Digest::deserialize(d).map(Some)
}
validated_struct!(NodeRegister {
    control_version: ControlVersion,
    auth_mode: AuthMode,
    #[serde(default, deserialize_with = "present_hash", skip_serializing_if = "Option::is_none")]
    new_token_hash: Option<Digest>,
    registration_id: Identifier,
    worker_id: Identifier,
    instance_id: Identifier,
    previous_epoch: u64,
    hostname: String,
    region: String,
    worker_version: String,
    capabilities: WorkerCapabilities,
    tags: Vec<String>,
    #[serde(default = "weight_default")]
    requested_weight: u32,
});
impl NodeRegister {
    pub fn validate(&self) -> Validation {
        let name = |s: &str, n, plus| {
            s.len() <= n
                && s.bytes().next().is_some_and(|b| b.is_ascii_alphanumeric())
                && s.bytes().all(|b| {
                    b.is_ascii_alphanumeric()
                        || matches!(b, b'.' | b'-' | b'_')
                        || (plus && b == b'+')
                })
        };
        if (self.auth_mode == AuthMode::Enroll) != self.new_token_hash.is_some()
            || (self.auth_mode == AuthMode::Enroll && self.previous_epoch != 0)
            || !name(&self.hostname, 253, false)
            || !name(&self.worker_version, 64, true)
            || !label(&self.region)
            || !tags(&self.tags)
        {
            return Err("invalid registration");
        }
        bounded(self.previous_epoch, 0, I64_MAX)?;
        bounded(self.requested_weight.into(), 10, 200)?;
        self.capabilities.validate()?;
        self.capabilities.validate_budget()
    }
}

validated_struct!(RegistrationRetryMismatch {
    control_version: ControlVersion,
    node_id: Identifier,
    registration_id: Identifier,
    instance_id: Identifier,
    previous_epoch: u64,
    required_retries: u32
});
impl RegistrationRetryMismatch {
    fn validate(&self) -> Validation {
        bounded(self.previous_epoch, 0, I64_MAX)?;
        bounded(self.required_retries.into(), 1, 3)
    }
}

validated_struct!(RegistrationExpired {
    control_version: ControlVersion,
    node_id: Identifier,
    registration_id: Identifier,
    instance_id: Identifier,
    session_epoch: u64
});
impl RegistrationExpired {
    fn validate(&self) -> Validation {
        positive(self.session_epoch)
    }
}

validated_struct!(NodeRegistered {
    control_version: ControlVersion,
    node_id: Identifier,
    session_epoch: u64,
    policy_revision: u64,
    instance_id: Identifier,
    capability_digest: Digest,
    status: NodeStatus,
    heartbeat_interval_ms: u64,
    heartbeat_ttl_ms: u64,
    server_time_ms: u64
});
impl NodeRegistered {
    fn validate(&self) -> Validation {
        positive(self.session_epoch)?;
        positive(self.policy_revision)?;
        positive(self.server_time_ms)?;
        positive(self.heartbeat_ttl_ms)?;
        bounded(self.heartbeat_interval_ms, 1, self.heartbeat_ttl_ms - 1)
    }
}
validated_struct!(NodePolicy {
    control_version: ControlVersion,
    node_id: Identifier,
    session_epoch: u64,
    policy_revision: u64,
    desired_mode: Mode,
    weight: u32,
    max_concurrency: u32,
    tags: Vec<String>,
    workload: Workload,
    allowed_languages: Vec<Language>
});
impl NodePolicy {
    fn validate(&self) -> Validation {
        positive(self.session_epoch)?;
        positive(self.policy_revision)?;
        bounded(self.weight.into(), 10, 200)?;
        bounded(self.max_concurrency.into(), 1, 64)?;
        if !tags(&self.tags) || !distinct(&self.allowed_languages) {
            return Err("invalid policy");
        }
        Ok(())
    }
}
validated_struct!(NodePulse {
    control_version: ControlVersion,
    instance_id: Identifier,
    session_epoch: u64,
    heartbeat_seq: u64,
    capability_digest: Digest,
    ready: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pull_enabled: bool,
    local_draining: bool,
    active_jobs: u32,
    idle_slots: u32,
    applied_policy_revision: u64,
    #[serde(deserialize_with = "required_option")]
    heartbeat_rtt_ms: Option<u64>,
    #[serde(deserialize_with = "required_option")]
    cpu_usage_pct: Option<u8>,
    #[serde(deserialize_with = "required_option")]
    cache_hit_pct: Option<u8>,
    #[serde(deserialize_with = "required_option")]
    memory_used_mb: Option<u64>,
    #[serde(deserialize_with = "required_option")]
    memory_total_mb: Option<u64>,
    #[serde(deserialize_with = "required_option")]
    disk_free_mb: Option<u64>
});
impl NodePulse {
    fn validate(&self) -> Validation {
        positive(self.session_epoch)?;
        positive(self.heartbeat_seq)?;
        for v in [
            self.heartbeat_rtt_ms,
            self.disk_free_mb,
            Some(self.applied_policy_revision),
        ]
        .into_iter()
        .flatten()
        {
            bounded(v, 0, I64_MAX)?;
        }
        let total = self.memory_total_mb.unwrap_or(I64_MAX);
        positive(total)?;
        bounded(self.memory_used_mb.unwrap_or(0), 0, total)?;
        if self.cpu_usage_pct.unwrap_or(0) > 100
            || self.cache_hit_pct.unwrap_or(0) > 100
            || u64::from(self.active_jobs) + u64::from(self.idle_slots) > 64
        {
            return Err("invalid telemetry");
        }
        Ok(())
    }
}
validated_struct!(PulseReply {
    control_version: ControlVersion,
    policy: NodePolicy,
    status: NodeStatus,
    server_time_ms: u64,
    reregister: bool,
    #[serde(default, skip_serializing_if="Option::is_none")]
    command: Option<NodeCommand>
});
impl PulseReply {
    fn validate(&self) -> Validation {
        positive(self.server_time_ms)
    }
}

validated_struct!(RouterPull {
    control_version: ControlVersion,
    instance_id: Identifier,
    capability_digest: Digest,
    applied_policy_revision: u64,
    slot_index: u32,
    claim_request_id: Identifier,
    wait_ms: u32
});
impl RouterPull {
    fn validate(&self) -> Validation {
        positive(self.applied_policy_revision)?;
        bounded(self.slot_index.into(), 0, 63)?;
        bounded(self.wait_ms.into(), 0, 500)
    }
}
enumeration!(AbandonReason {
    ManifestUnavailable,
    AdmissionRejected
});
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RouterAbandon {
    pub control_version: ControlVersion,
    pub binding: LeaseBinding,
    pub reason: AbandonReason,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RouterReconcile {
    pub control_version: ControlVersion,
    pub instance_id: Identifier,
    pub claim_request_id: Identifier,
}

enumeration!(ClaimState {
    Committed,
    Unknown,
    Closed
});
validated_struct!(RouterReconciled {
    control_version: ControlVersion,
    instance_id: Identifier,
    claim_request_id: Identifier,
    state: ClaimState,
    #[serde(deserialize_with = "required_option")]
    binding: Option<LeaseBinding>,
});
impl RouterReconciled {
    fn validate(&self) -> Validation {
        if (self.state == ClaimState::Committed) != self.binding.is_some() {
            return Err("invalid reconciliation");
        }
        Ok(())
    }
}
validated_struct!(RouteMemory {
    control_version: ControlVersion,
    stage: MemoryStage,
    required_bytes: u64,
    ceiling_bytes: u64,
    fits: bool
});
impl RouteMemory {
    fn validate(&self) -> Validation {
        positive(self.required_bytes)?;
        positive(self.ceiling_bytes)?;
        if self.fits != (self.required_bytes <= self.ceiling_bytes) {
            return Err("incorrect memory comparison");
        }
        Ok(())
    }
}
validated_struct!(CleanupTarget {
    binding: LeaseBinding,
    attempt_epoch: u64
});
impl CleanupTarget {
    fn validate(&self) -> Validation {
        positive(self.attempt_epoch)
    }
}
validated_struct!(NodeCommand {
    control_version: ControlVersion,
    node_id: Identifier,
    session_epoch: u64,
    policy_revision: u64,
    command_id: Identifier,
    command_seq: u64,
    action: Action,
    expires_at_ms: u64,
    #[serde(deserialize_with = "required_option")]
    language: Option<Language>,
    #[serde(deserialize_with = "required_option")]
    health_revision: Option<u64>,
    #[serde(deserialize_with = "required_option")]
    cleanup: Option<CleanupTarget>
});
impl NodeCommand {
    fn validate(&self) -> Validation {
        positive(self.session_epoch)?;
        positive(self.policy_revision)?;
        positive(self.command_seq)?;
        positive(self.expires_at_ms)?;
        if let Some(v) = self.health_revision {
            positive(v)?;
        }
        if self.language.is_some()
            != matches!(self.action, Action::RuntimeMount | Action::SandboxSmoke)
            || self.health_revision.is_some() != (self.action == Action::ResetCircuit)
            || self.cleanup.is_some() != (self.action == Action::ForceCleanup)
            || self.cleanup.as_ref().is_some_and(|c| {
                c.binding.worker_id != self.node_id || c.attempt_epoch > self.session_epoch
            })
        {
            return Err("invalid action parameters");
        }
        Ok(())
    }
}
validated_struct!(NodeDiagnostic {control_version:ControlVersion,stage:Stage,elapsed_ms:u64,
    #[serde(deserialize_with="required_option")]error_code:Option<Failure>,
    #[serde(deserialize_with="required_option")]language:Option<Language>,
    #[serde(deserialize_with="required_option")]image_matches:Option<bool>,
    #[serde(deserialize_with="required_option")]remaining_requests:Option<u64>,
    #[serde(deserialize_with="required_option")]remaining_lifetime_seconds:Option<u64>
});
impl NodeDiagnostic {
    fn validate(&self) -> Validation {
        for v in [
            Some(self.elapsed_ms),
            self.remaining_requests,
            self.remaining_lifetime_seconds,
        ]
        .into_iter()
        .flatten()
        {
            bounded(v, 0, I64_MAX)?;
        }
        Ok(())
    }
}
validated_struct!(NodeReceipt {
    control_version: ControlVersion,
    node_id: Identifier,
    session_epoch: u64,
    policy_revision: u64,
    command_id: Identifier,
    command_seq: u64,
    action: Action,
    executor: Executor,
    status: Status,
    #[serde(deserialize_with = "required_option")]
    diagnostic: Option<NodeDiagnostic>
});
impl NodeReceipt {
    fn validate(&self) -> Validation {
        positive(self.session_epoch)?;
        positive(self.policy_revision)?;
        positive(self.command_seq)?;
        if matches!(self.action, Action::ForceCleanup | Action::ResetCircuit)
            != (self.executor == Executor::Coordinator)
            || matches!(self.status, Status::Succeeded | Status::Failed)
                != self.diagnostic.is_some()
        {
            return Err("invalid executor or status");
        }
        if let Some(d) = &self.diagnostic
            && (d.error_code.is_none() != (self.status == Status::Succeeded)
                || !matches!(
                    (self.action, d.stage),
                    (Action::FactoryHealth, Stage::Factory)
                        | (Action::RuntimeMount, Stage::Mount)
                        | (
                            Action::SandboxSmoke,
                            Stage::Compile | Stage::Run | Stage::Cleanup
                        )
                        | (Action::ConfigSummary, Stage::Config)
                        | (Action::ResetCircuit, Stage::Circuit)
                        | (Action::ForceCleanup, Stage::Cleanup)
                ))
        {
            return Err("inconsistent diagnostic");
        }
        Ok(())
    }
}

validated_struct!(ControlPoll {
    control_version: ControlVersion,
    instance_id: Identifier,
    session_epoch: u64,
    received_seq: u64,
    wait_ms: u32
});
impl ControlPoll {
    fn validate(&self) -> Validation {
        positive(self.session_epoch)?;
        bounded(self.received_seq, 0, I64_MAX)?;
        bounded(self.wait_ms.into(), 0, 4000)
    }
}

validated_struct!(DiagnosticStop {
    control_version: ControlVersion,
    command: NodeCommand,
    factory_config_digest: Digest,
    cleanup_complete: bool
});
impl DiagnosticStop {
    fn validate(&self) -> Validation {
        if matches!(
            self.command.action,
            Action::SandboxSmoke | Action::RuntimeMount
        ) {
            Ok(())
        } else {
            Err("exclusive probe required")
        }
    }
}
