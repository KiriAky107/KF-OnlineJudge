//! Managed node heartbeat carried over the authenticated platform endpoint.

use crate::judging_v2::Language;
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum NodeStatus {
    Online,
    Draining,
    Offline,
    Disabled,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct HeartbeatReply {
    pub status: NodeStatus,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Capabilities {
    pub tags: Vec<String>,
    pub file_io: bool,
    pub ready: bool,
    pub manifest_versions: Vec<u8>,
    pub disk_free_mb: Option<u64>,
    pub cache_hit_pct: Option<f64>,
}

#[derive(Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Heartbeat {
    pub max_concurrency: u32,
    pub active_jobs: u32,
    pub cpu_usage_pct: Option<f64>,
    pub memory_used_mb: Option<u64>,
    pub memory_total_mb: Option<u64>,
    pub supported_languages: Vec<Language>,
    pub supports_spj: bool,
    pub supports_interactive: bool,
    pub capabilities: Capabilities,
    pub version: String,
    pub draining: bool,
}
