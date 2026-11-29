use kf_contracts::judging::{Identifier, LeaseBinding, Stage};
use std::time::Instant;

/// Attempt-local log metadata. Only stage names, timings and lease identifiers
/// are recorded. The manifest and the material it authorizes stay out of logs.
#[derive(Clone, Copy)]
pub(crate) struct AttemptTrace<'a> {
    binding: &'a LeaseBinding,
    protocol_version: u16,
    started: Instant,
    pub(crate) submission_id: Option<Identifier>,
    pub(crate) stage: Option<Stage>,
    pub(crate) case_index: Option<u16>,
}

impl<'a> AttemptTrace<'a> {
    pub(crate) fn start(binding: &'a LeaseBinding, protocol_version: u16) -> Option<Self> {
        tracing::enabled!(target: "kf_worker::attempt", tracing::Level::DEBUG).then(|| Self {
            binding,
            protocol_version,
            started: Instant::now(),
            submission_id: None,
            stage: None,
            case_index: None,
        })
    }

    pub(crate) fn event(
        &self,
        operation: &'static str,
        success: Option<bool>,
        duration_us: Option<u64>,
    ) {
        let stage = self.stage.map(|stage| match stage {
            Stage::Compiling => "compiling",
            Stage::Running => "running",
        });
        tracing::debug!(
            target: "kf_worker::attempt",
            operation,
            evaluation_id = %self.binding.evaluation_id.as_uuid(),
            attempt_id = %self.binding.attempt_id.as_uuid(),
            worker_id = %self.binding.worker_id.as_uuid(),
            fencing_version = self.binding.fencing_version,
            protocol_version = self.protocol_version,
            submission_id = self.submission_id.map(|id| id.as_uuid()).as_ref().map(tracing::field::display),
            stage,
            case_index = self.case_index,
            elapsed_us = micros_since(self.started),
            duration_us,
            success,
            "worker attempt observation"
        );
    }
}

pub(crate) fn micros_since(started: Instant) -> u64 {
    started.elapsed().as_micros().try_into().unwrap_or(u64::MAX)
}
