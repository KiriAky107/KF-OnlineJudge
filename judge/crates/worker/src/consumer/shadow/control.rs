//! One outbound consumer per registered instance, independent of grant slots.
use super::{
    Action, Config, ControlVersion, Duration, FactoryClient, Instant, Managed, Mode, NodeCommand,
    Ordering, Remote, Settings, decode_wire, error, io, persist, private, sha, smoke,
};
use kf_contracts::judge_control::{
    ControlPoll, DiagnosticStop, Executor, Failure, NodeDiagnostic, NodeReceipt, Stage, Status,
};
use kf_sandbox::artifacts::StagePublication;
use std::{
    sync::{RwLock, atomic::AtomicBool, mpsc::Receiver},
    time::{SystemTime, UNIX_EPOCH},
};

pub(super) struct Channel<'a> {
    pub c: &'a Config,
    pub settings: &'a Settings,
    pub remote: &'a Remote,
    pub managed: &'a Managed,
    pub gate: &'a RwLock<()>,
    pub stop: &'a AtomicBool,
    pub drain: &'a AtomicBool,
    pub recovered: AtomicBool,
    pub url: &'a str,
}

fn valid_until(command: &NodeCommand, margin_ms: u64) -> bool {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .is_ok_and(|now| {
            now.as_millis() + u128::from(margin_ms) < u128::from(command.expires_at_ms)
        })
}

impl Channel<'_> {
    fn poll(&self, received_seq: u64) -> io::Result<Option<NodeCommand>> {
        let s = self.managed.session.get().ok_or_else(error)?;
        let body = ControlPoll {
            control_version: ControlVersion,
            session_epoch: s.session_epoch,
            instance_id: s.instance_id,
            received_seq,
            wait_ms: 4000,
        };
        let response = self
            .remote
            .client
            .post(format!("{}/control/poll", self.url))
            .bearer_auth(&self.remote.service)
            .timeout(Duration::from_secs(6))
            .json(&body)
            .send()
            .map_err(|_| error())?;
        if response.status().as_u16() == 204 {
            return Ok(None);
        }
        decode_wire(&Remote::bytes(response, 4096)?)
            .map(Some)
            .map_err(|_| error())
    }

    fn receipt(
        &self,
        cmd: &NodeCommand,
        status: Status,
        diagnostic: Option<NodeDiagnostic>,
    ) -> io::Result<()> {
        let receipt = NodeReceipt {
            control_version: ControlVersion,
            node_id: cmd.node_id,
            session_epoch: cmd.session_epoch,
            policy_revision: cmd.policy_revision,
            command_id: cmd.command_id,
            command_seq: cmd.command_seq,
            action: cmd.action,
            executor: Executor::Worker,
            status,
            diagnostic,
        };
        let response = self
            .remote
            .client
            .post(format!("{}/control/receipts", self.url))
            .bearer_auth(&self.remote.service)
            .header(
                "x-judge-instance-id",
                self.managed
                    .session
                    .get()
                    .ok_or_else(error)?
                    .instance_id
                    .as_uuid()
                    .to_string(),
            )
            .json(&receipt)
            .send()
            .map_err(|_| error())?;
        if response.status().as_u16() != 204 {
            return Err(error());
        }
        Ok(())
    }

    fn current(&self, cmd: &NodeCommand) -> bool {
        !self.stop.load(Ordering::Acquire)
            && self.managed.session_live()
            && valid_until(cmd, 0)
            && self.settings.supported_actions.contains(&cmd.action)
            && self
                .managed
                .session
                .get()
                .is_some_and(|s| s.node_id == cmd.node_id && s.session_epoch == cmd.session_epoch)
            && self.managed.policy.lock().is_ok_and(|p| {
                p.as_ref().is_some_and(|p| {
                    p.policy_revision == cmd.policy_revision
                        && p.desired_mode != Mode::Disabled
                        && (!exclusive(cmd)
                            || (p.desired_mode == Mode::Maintenance
                                && !self.drain.load(Ordering::Acquire)))
                })
            })
    }

    fn finish(&self, cmd: &NodeCommand) -> io::Result<()> {
        let digest = self.managed.factory.get().ok_or_else(error)?.0.clone();
        StagePublication::recover(&self.c.staging)?;
        if std::fs::read_dir(&self.c.staging)?.next().is_some() {
            return Err(error());
        }
        // A completed helper may still be waiting for factory reap. Retry
        // only the drain query, never an execution request.
        let factory = FactoryClient::new(self.c.socket.clone());
        let deadline = Instant::now() + Duration::from_secs(2);
        while !factory.stopped_for_configuration(digest.as_str())? {
            if Instant::now() >= deadline {
                return Err(error());
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        let proof = DiagnosticStop {
            control_version: ControlVersion,
            command: cmd.clone(),
            factory_config_digest: digest,
            cleanup_complete: true,
        };
        if self
            .remote
            .post("/internal/diagnostics/finish", &proof, None)?
            .status()
            .as_u16()
            != 204
        {
            return Err(error());
        }
        Ok(())
    }

    fn recover(&self) -> io::Result<()> {
        let response = self
            .remote
            .control_headers(
                self.remote
                    .client
                    .get(format!("{}/internal/diagnostics/pending", self.remote.base)),
            )
            .send()
            .map_err(|_| error())?;
        if response.status().as_u16() == 204 {
            return Ok(());
        }
        let pending: NodeCommand =
            decode_wire(&Remote::bytes(response, 4096)?).map_err(|_| error())?;
        // Only the Coordinator knows which original command still owns the
        // allocation. Never pass it through the execution/receipt path.
        let session = self.managed.session.get().ok_or_else(error)?;
        if !exclusive(&pending)
            || pending.node_id != session.node_id
            || pending.session_epoch > session.session_epoch
        {
            return Err(error());
        }
        let _idle = self.gate.try_write().map_err(|_| error())?;
        self.finish(&pending)
    }

    fn inspect(&self, cmd: &NodeCommand, d: &mut NodeDiagnostic) -> io::Result<()> {
        // Share the factory's one-observation-per-second limit with heartbeat readiness.
        let mut cache = self.remote.factory_status.lock().map_err(|_| error())?;
        if let Some(last) = cache.as_ref() {
            std::thread::sleep(
                Duration::from_millis(1250).saturating_sub(last.checked_at.elapsed()),
            );
        }
        let identity = cmd
            .language
            .map(|lang| smoke::runtime(self.c, lang).map(|cap| cap.toolchain.clone()))
            .transpose()?;
        let health = FactoryClient::new(self.c.socket.clone()).inspect(identity)?;
        let (digest, runs) = self.managed.factory.get().ok_or_else(error)?;
        if health.configuration_sha256 != digest.as_str() || health.max_concurrent_runs != *runs {
            d.image_matches = Some(false);
            d.error_code = Some(Failure::IdentityMismatch);
            return Err(error());
        }
        let reserve = health.remaining_requests >= super::super::FACTORY_JOB_REQUESTS
            && health.remaining_lifetime_seconds >= super::super::FACTORY_JOB_SECONDS;
        let busy = self.managed.active.load(Ordering::Acquire) > 0;
        *cache = Some(super::super::FactoryReadiness {
            checked_at: Instant::now(),
            available: busy || (health.cleanup_complete && reserve),
            claim_available: reserve,
        });
        d.remaining_requests = Some(health.remaining_requests.into());
        d.remaining_lifetime_seconds = Some(health.remaining_lifetime_seconds);
        if exclusive(cmd) {
            d.image_matches = Some(true);
            if !health.cleanup_complete || !reserve {
                return Err(error());
            }
        }
        Ok(())
    }

    fn probe(&self, cmd: &NodeCommand, d: &mut NodeDiagnostic) -> io::Result<()> {
        if !self.current(cmd) {
            d.error_code = Some(Failure::PolicyConflict);
            return Err(error());
        }
        match cmd.action {
            Action::ConfigSummary => {
                // Rebuild the actual typed configuration; only a matching immutable
                // registration may be used as the admin projection.
                let mut cache = self.remote.factory_status.lock().map_err(|_| error())?;
                if let Some(last) = cache.as_ref() {
                    std::thread::sleep(
                        Duration::from_millis(1250).saturating_sub(last.checked_at.elapsed()),
                    );
                }
                let cap = super::capabilities(self.c, self.settings, self.managed)?;
                if let Some(last) = cache.as_mut() {
                    last.checked_at = Instant::now();
                }
                if sha(&cap.canonical_bytes().map_err(|_| error())?)
                    != self
                        .managed
                        .session
                        .get()
                        .ok_or_else(error)?
                        .capability_digest
                {
                    d.error_code = Some(Failure::IdentityMismatch);
                    return Err(error());
                }
                Ok(())
            }
            Action::FactoryHealth | Action::RuntimeMount => self.inspect(cmd, d),
            Action::SandboxSmoke => {
                self.inspect(cmd, d)?;
                if !self.current(cmd) || !valid_until(cmd, 15000) {
                    d.error_code = Some(Failure::PolicyConflict);
                    return Err(error());
                }
                smoke::run(self.c, cmd, &mut d.stage, self.stop).inspect_err(|err| {
                    d.error_code = Some(match err.kind() {
                        io::ErrorKind::TimedOut => Failure::Timeout,
                        io::ErrorKind::PermissionDenied => Failure::IsolationFailed,
                        _ => Failure::Unavailable,
                    })
                })
            }
            _ => Err(error()),
        }
    }

    fn execute(&self, cmd: &NodeCommand) -> io::Result<()> {
        let _idle = if exclusive(cmd) {
            let guard = self.gate.try_write().map_err(|_| error())?;
            if self.managed.active.load(Ordering::Acquire) != 0
                || !self.remote.pending(false)?.is_empty()
                || !self.current(cmd)
            {
                return Err(error());
            }
            Some(guard)
        } else {
            None
        };
        self.receipt(cmd, Status::Running, None)?;
        if exclusive(cmd)
            && self
                .remote
                .post("/internal/diagnostics/start", cmd, None)?
                .status()
                .as_u16()
                != 204
        {
            return Err(error());
        }
        let start = Instant::now();
        let stage = match cmd.action {
            Action::FactoryHealth => Stage::Factory,
            Action::RuntimeMount => Stage::Mount,
            Action::SandboxSmoke => Stage::Compile,
            Action::ConfigSummary => Stage::Config,
            _ => return Err(error()),
        };
        let mut d = NodeDiagnostic {
            control_version: ControlVersion,
            stage,
            elapsed_ms: 0,
            error_code: None,
            language: cmd.language,
            image_matches: None,
            remaining_requests: None,
            remaining_lifetime_seconds: None,
        };
        if self.probe(cmd, &mut d).is_err() {
            d.error_code.get_or_insert(Failure::Unavailable);
        }
        if exclusive(cmd) && self.finish(cmd).is_err() {
            if cmd.action == Action::SandboxSmoke {
                d.stage = Stage::Cleanup;
            }
            d.error_code = Some(Failure::CleanupPending);
        }
        d.elapsed_ms = start.elapsed().as_millis() as u64;
        let status = if d.error_code.is_some() {
            Status::Failed
        } else {
            Status::Succeeded
        };
        // A lost final receipt must never cause a second execution.
        if self.receipt(cmd, status, Some(d.clone())).is_err() {
            let _ = self.receipt(cmd, status, Some(d));
        }
        Ok(())
    }

    pub(super) fn listen(&self, rx: Receiver<NodeCommand>) {
        let Some(identity) = &self.c.identity else {
            return;
        };
        let dir = &self.settings.identity_dir;
        let journal = dir.join("control.json");
        let mut seq = 0;
        if journal.exists() {
            match private(&journal)
                .and_then(|b| decode_wire::<NodeCommand>(&b).map_err(|_| error()))
            {
                Ok(cmd) if cmd.node_id == self.c.worker_id => {
                    if self
                        .managed
                        .session
                        .get()
                        .is_some_and(|s| s.session_epoch == cmd.session_epoch)
                    {
                        seq = cmd.command_seq;
                    }
                }
                _ => eprintln!("invalid control journal; reconciling with Coordinator"),
            }
        }
        let mut warned = false;
        while !self.stop.load(Ordering::Acquire) {
            if !self.recovered.load(Ordering::Acquire) {
                if self.recover().is_err() {
                    if !warned {
                        eprintln!("diagnostic recovery pending; admission suspended");
                        warned = true;
                    }
                    std::thread::sleep(Duration::from_secs(1));
                    continue;
                }
                warned = false;
                self.recovered.store(true, Ordering::Release);
            }
            if self.settings.supported_actions.is_empty() {
                break;
            }
            if self.managed.policy.lock().is_ok_and(|p| p.is_none()) {
                std::thread::sleep(Duration::from_millis(100));
                continue;
            }
            let cmd = match rx.try_recv() {
                Ok(c) => c,
                Err(_) => match self.poll(seq) {
                    Ok(Some(c)) => c,
                    Ok(None) => continue,
                    Err(_) => {
                        std::thread::sleep(Duration::from_secs(1));
                        continue;
                    }
                },
            };
            if cmd.command_seq <= seq || !self.current(&cmd) {
                continue;
            }
            if persist(&identity.directory, dir, "control.json", &cmd).is_err() {
                break;
            }
            seq = cmd.command_seq;
            if self.execute(&cmd).is_err() {
                let _ = self.receipt(&cmd, Status::Rejected, None);
            }
            if exclusive(&cmd) {
                self.recovered.store(false, Ordering::Release);
                self.managed.online.store(false, Ordering::Release);
            }
        }
    }
}

fn exclusive(cmd: &NodeCommand) -> bool {
    matches!(cmd.action, Action::RuntimeMount | Action::SandboxSmoke)
}
