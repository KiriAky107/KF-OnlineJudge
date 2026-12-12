use super::{RuntimeAttempt, artifact_error, failure, publish_extra_files, with_publication};
use crate::pipeline::{ArtifactPort, kind, limits, verify};
use crate::{pipeline::metric, runtime_specs::append_extra_inputs};
use kf_contracts::{SchemaVersion, judging as v1, judging_v2 as v2};
use kf_engine::{
    Observation,
    submission::StageFailure,
    submission_v2::{Interaction, InteractionEnd},
};
use kf_sandbox::{
    artifacts::{SnapshotFile, StagePublication},
    interactive::PairEnd,
    outcome::ExecutionOutcome,
    profiles::{
        CHECKER_COMPILE_ARGS, CHECKER_COMPILE_INPUTS, CHECKER_RUN_ARGS, CHECKER_RUN_INPUTS,
        INTERACTOR_RUN_ARGS, INTERACTOR_RUN_INPUTS, TESTLIB_CHECKSUM, TESTLIB_HEADER,
    },
    rpc::Executed,
    spec::{ExecutionProfile, ExecutionSpec, InputArtifact},
};
use sha2::{Digest, Sha256};
use std::{
    collections::VecDeque,
    io::Read,
    sync::{Arc, Mutex},
};

type CacheKey = [u8; 32];
type CacheEntry = (CacheKey, Arc<SnapshotFile>);
static CACHE: Mutex<VecDeque<CacheEntry>> = Mutex::new(VecDeque::new());
const CACHE_BYTES: u64 = 64 * v1::MIB;
const CACHE_ENTRIES: usize = 64;

fn unavailable() -> StageFailure {
    failure(v1::FailureCode::SandboxUnavailable, true)
}

fn cache_key(checker: &v2::Checker, files: &v2::ExtraFiles) -> Result<CacheKey, StageFailure> {
    let header = Sha256::digest(TESTLIB_HEADER);
    if format!("{header:x}")
        != TESTLIB_CHECKSUM
            .split_ascii_whitespace()
            .next()
            .unwrap_or("")
    {
        return Err(unavailable());
    }
    let mut key = Sha256::new();
    key.update(checker.source.digest.as_str());
    key.update(serde_json::to_vec(&checker.toolchain).map_err(|_| unavailable())?);
    key.update(serde_json::to_vec(&checker.compile_limits).map_err(|_| unavailable())?);
    key.update(serde_json::to_vec(files).map_err(|_| unavailable())?);
    key.update(header);
    Ok(key.finalize().into())
}

fn checker_spec(
    checker: &v2::Checker,
    run_id: &str,
    compiling: bool,
    interactive: bool,
    extras: &v2::ExtraFiles,
) -> ExecutionSpec {
    let (profile, argv, files, outputs, budget): (_, &[&str], &[_], Vec<_>, _) = if compiling {
        (
            ExecutionProfile::CompileChecker,
            &CHECKER_COMPILE_ARGS,
            &CHECKER_COMPILE_INPUTS,
            vec!["checker".into()],
            &checker.compile_limits,
        )
    } else if interactive {
        (
            ExecutionProfile::RunInteractor,
            &INTERACTOR_RUN_ARGS,
            &INTERACTOR_RUN_INPUTS,
            Vec::new(),
            &checker.run_limits,
        )
    } else {
        (
            ExecutionProfile::RunChecker,
            &CHECKER_RUN_ARGS,
            &CHECKER_RUN_INPUTS,
            Vec::new(),
            &checker.run_limits,
        )
    };
    let mut inputs = files
        .iter()
        .map(|&(id, path)| InputArtifact {
            artifact_id: id.into(),
            path: path.into(),
        })
        .collect();
    append_extra_inputs(&mut inputs, extras);
    ExecutionSpec {
        schema_version: SchemaVersion,
        runtime_identity: Some(checker.toolchain.clone()),
        run_id: run_id.into(),
        profile,
        argv: argv.iter().map(|arg| (*arg).into()).collect(),
        env: Default::default(),
        cwd: ".".into(),
        inputs,
        stdin_artifact: None,
        answer_file: None,
        outputs,
        limits: limits(budget),
    }
}

impl<A: ArtifactPort> RuntimeAttempt<'_, A> {
    pub(super) fn prepare_special_judge(
        &mut self,
        checker: &v2::Checker,
        run_id: &str,
    ) -> Result<(), StageFailure> {
        if self.authorized.manifest().checker.as_deref() != Some(checker) {
            return Err(unavailable());
        }
        let source = self
            .io
            .artifacts
            .read(&checker.source)
            .map_err(artifact_error)?;
        verify(&checker.source, &source).map_err(artifact_error)?;
        let extras = &self.authorized.manifest().judge_extra_files;
        let key = cache_key(checker, extras)?;
        {
            let mut cache = CACHE.lock().map_err(|_| unavailable())?;
            if let Some(index) = cache.iter().position(|(existing, _)| *existing == key) {
                let entry = cache.remove(index).expect("index in cache");
                self.checker = Some(Arc::clone(&entry.1));
                cache.push_back(entry);
                return Ok(());
            }
        }
        let spec = checker_spec(checker, run_id, true, false, extras);
        let validated = spec
            .clone()
            .validate_for_factory_client()
            .map_err(|_| unavailable())?;
        let publication = StagePublication::create(self.io.staging_path(), run_id)
            .map_err(|_| failure(v1::FailureCode::ArtifactUnavailable, false))?;
        let binary = with_publication(publication, |publication| {
            publication
                .put("source", &mut source.as_slice(), checker.source.bytes)
                .map_err(artifact_error)?;
            publication
                .put(
                    "testlib",
                    &mut &TESTLIB_HEADER[..],
                    TESTLIB_HEADER.len() as u64,
                )
                .map_err(artifact_error)?;
            publish_extra_files(publication, extras)?;
            let result = self.io.execute(spec, publication)?;
            let outcome = result
                .report
                .classify(&validated)
                .map_err(|_| failure(v1::FailureCode::SandboxUnavailable, false))?;
            if outcome != (ExecutionOutcome::Exited { code: 0 }) {
                return Err(unavailable());
            }
            let mut files = result.outputs.into_iter();
            let output = files.next().ok_or_else(unavailable)?;
            if output.path != "checker" || output.file.bytes() == 0 || files.next().is_some() {
                return Err(unavailable());
            }
            Ok(Arc::new(output.file))
        })?;
        let mut cache = CACHE.lock().map_err(|_| unavailable())?;
        cache.retain(|(existing, _)| *existing != key);
        cache.push_back((key, Arc::clone(&binary)));
        let mut bytes: u64 = cache.iter().map(|(_, file)| file.bytes()).sum();
        while bytes > CACHE_BYTES || cache.len() > CACHE_ENTRIES {
            let (_, removed) = cache.pop_front().expect("cache over budget");
            bytes -= removed.bytes();
        }
        self.checker = Some(binary);
        Ok(())
    }

    pub(super) fn run_special_judge(
        &mut self,
        checker: &v2::Checker,
        case: &v1::TestCase,
        output: &[u8],
        run_id: &str,
    ) -> Result<Observation, StageFailure> {
        if self.authorized.manifest().checker.as_deref() != Some(checker)
            || !self.authorized.manifest().cases.contains(case)
        {
            return Err(unavailable());
        }
        let extras = &self.authorized.manifest().judge_extra_files;
        let spec = checker_spec(checker, run_id, false, false, extras);
        let validated = spec
            .clone()
            .validate_for_factory_client()
            .map_err(|_| unavailable())?;
        let publication = StagePublication::create(self.io.staging_path(), run_id)
            .map_err(|_| failure(v1::FailureCode::ArtifactUnavailable, false))?;
        with_publication(publication, |publication| {
            self.publish_checker(publication, case)?;
            publication
                .put("user", &mut &output[..], output.len() as u64)
                .map_err(artifact_error)?;
            let result = self.io.execute(spec, publication)?;
            observation(&result, &validated, true).map(|(observation, _)| observation)
        })
    }

    fn publish_checker(
        &mut self,
        publication: &mut StagePublication,
        case: &v1::TestCase,
    ) -> Result<(), StageFailure> {
        let binary = self.checker.as_ref().ok_or_else(unavailable)?;
        publication
            .put(
                "checker",
                &mut binary.reader().map_err(artifact_error)?,
                binary.bytes(),
            )
            .map_err(artifact_error)?;
        for (id, reference) in [("input", &case.input), ("answer", &case.expected)] {
            let payload = self.io.artifacts.read(reference).map_err(artifact_error)?;
            verify(reference, &payload).map_err(artifact_error)?;
            publication
                .put(id, &mut payload.as_slice(), reference.bytes)
                .map_err(artifact_error)?;
        }
        publish_extra_files(publication, &self.authorized.manifest().judge_extra_files)
    }

    pub(super) fn run_interaction(
        &mut self,
        program: &v2::CompiledProgram,
        case: &v1::TestCase,
        limits: &v1::RunLimits,
        run_id: &str,
    ) -> Result<Interaction, StageFailure> {
        let manifest = self.authorized.manifest();
        if manifest.judge_mode != v2::JudgeMode::Interactive || limits != &manifest.run_limits {
            return Err(unavailable());
        }
        let capture_transcript = manifest.self_test;
        let case_index = manifest
            .cases
            .iter()
            .position(|item| item == case)
            .ok_or_else(unavailable)?;
        let user = self
            .authorized
            .run_spec(program, case_index, run_id.into())
            .map_err(|_| unavailable())?;
        let judge_id = format!("i{run_id}");
        let judge = checker_spec(
            manifest.checker.as_ref().ok_or_else(unavailable)?,
            &judge_id,
            false,
            true,
            &manifest.judge_extra_files,
        );
        let user_spec = user
            .clone()
            .validate_for_factory_client()
            .map_err(|_| unavailable())?;
        let judge_spec = judge
            .clone()
            .validate_for_factory_client()
            .map_err(|_| unavailable())?;
        let user_publication = StagePublication::create(self.io.staging_path(), run_id)
            .map_err(|_| failure(v1::FailureCode::ArtifactUnavailable, false))?;
        with_publication(user_publication, |user_pub| {
            self.publish_program(user_pub, program)?;
            let judge_publication = StagePublication::create(self.io.staging_path(), &judge_id)
                .map_err(|_| failure(v1::FailureCode::ArtifactUnavailable, false))?;
            with_publication(judge_publication, |judge_pub| {
                self.publish_checker(judge_pub, case)?;
                let pair = self.io.execute_interactive(
                    (user, user_pub),
                    (judge, judge_pub),
                    capture_transcript,
                )?;
                let (contestant, contestant_sigpipe) =
                    observation(&pair.contestant.0, &user_spec, false)?;
                let (interactor, _) = observation(&pair.interactor.0, &judge_spec, true)?;
                let end = match pair.end {
                    PairEnd::Contestant => InteractionEnd::Contestant,
                    PairEnd::Interactor => InteractionEnd::Interactor,
                    PairEnd::Idle => InteractionEnd::Idle,
                    PairEnd::ContestantTrafficLimit => InteractionEnd::ContestantTrafficLimit,
                    PairEnd::InteractorTrafficLimit => InteractionEnd::InteractorTrafficLimit,
                    PairEnd::Cancelled => InteractionEnd::Cancelled,
                };
                Ok(Interaction {
                    contestant,
                    interactor,
                    end,
                    contestant_sigpipe,
                    transcript: pair.transcript,
                })
            })
        })
    }
}

fn observation(
    result: &Executed,
    spec: &kf_sandbox::spec::ValidatedSpec,
    capture_stderr: bool,
) -> Result<(Observation, bool), StageFailure> {
    let outcome = result
        .report
        .classify(spec)
        .map_err(|_| failure(v1::FailureCode::SandboxUnavailable, false))?;
    let mut stderr = Vec::new();
    if capture_stderr {
        result
            .stderr
            .reader()
            .map_err(artifact_error)?
            .take(4096)
            .read_to_end(&mut stderr)
            .map_err(artifact_error)?;
    }
    let sigpipe = matches!(outcome, ExecutionOutcome::Signaled { signal: 13, .. });
    Ok((
        Observation {
            kind: kind(outcome),
            stderr,
            stdout: Vec::new(),
            stdout_truncated: result.report.stdout.truncated,
            stderr_truncated: result.report.stderr.truncated,
            cpu_time_us: metric(&result.report.usage.cpu_time_us),
            memory_peak_bytes: metric(&result.report.usage.memory_peak_bytes),
        },
        sigpipe,
    ))
}
