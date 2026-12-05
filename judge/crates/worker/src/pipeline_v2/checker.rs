use super::{RuntimeAttempt, artifact_error, failure, with_publication};
use crate::pipeline::{ArtifactPort, kind, limits, verify};
use kf_contracts::{SchemaVersion, judging as v1, judging_v2 as v2};
use kf_engine::{Observation, submission::StageFailure};
use kf_sandbox::{
    artifacts::{SnapshotFile, StagePublication},
    outcome::ExecutionOutcome,
    profiles::{
        CHECKER_COMPILE_ARGS, CHECKER_COMPILE_INPUTS, CHECKER_RUN_ARGS, CHECKER_RUN_INPUTS,
        TESTLIB_CHECKSUM, TESTLIB_HEADER,
    },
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

fn cache_key(checker: &v2::Checker) -> Result<CacheKey, StageFailure> {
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
    key.update(header);
    Ok(key.finalize().into())
}

fn checker_spec(checker: &v2::Checker, run_id: &str, compiling: bool) -> ExecutionSpec {
    let (profile, argv, files, outputs, budget): (_, &[&str], &[_], Vec<_>, _) = if compiling {
        (
            ExecutionProfile::CompileChecker,
            &CHECKER_COMPILE_ARGS,
            &CHECKER_COMPILE_INPUTS,
            vec!["checker".into()],
            &checker.compile_limits,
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
    ExecutionSpec {
        schema_version: SchemaVersion,
        runtime_identity: Some(checker.toolchain.clone()),
        run_id: run_id.into(),
        profile,
        argv: argv.iter().map(|arg| (*arg).into()).collect(),
        env: Default::default(),
        cwd: ".".into(),
        inputs: files
            .iter()
            .map(|&(id, path)| InputArtifact {
                artifact_id: id.into(),
                path: path.into(),
            })
            .collect(),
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
        let key = cache_key(checker)?;
        {
            let mut cache = CACHE.lock().map_err(|_| unavailable())?;
            if let Some(index) = cache.iter().position(|(existing, _)| *existing == key) {
                let entry = cache.remove(index).expect("index in cache");
                self.checker = Some(Arc::clone(&entry.1));
                cache.push_back(entry);
                return Ok(());
            }
        }
        let spec = checker_spec(checker, run_id, true);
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
        let binary = self.checker.as_ref().ok_or_else(unavailable)?;
        let spec = checker_spec(checker, run_id, false);
        let validated = spec
            .clone()
            .validate_for_factory_client()
            .map_err(|_| unavailable())?;
        let publication = StagePublication::create(self.io.staging_path(), run_id)
            .map_err(|_| failure(v1::FailureCode::ArtifactUnavailable, false))?;
        with_publication(publication, |publication| {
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
            publication
                .put("user", &mut &output[..], output.len() as u64)
                .map_err(artifact_error)?;
            let result = self.io.execute(spec, publication)?;
            let outcome = result
                .report
                .classify(&validated)
                .map_err(|_| failure(v1::FailureCode::SandboxUnavailable, false))?;
            let mut stderr = Vec::new();
            result
                .stderr
                .reader()
                .map_err(artifact_error)?
                .take(4096)
                .read_to_end(&mut stderr)
                .map_err(artifact_error)?;
            Ok(Observation {
                kind: kind(outcome),
                stderr,
                stdout: Vec::new(),
                stdout_truncated: result.report.stdout.truncated,
                stderr_truncated: result.report.stderr.truncated,
                cpu_time_us: None,
                memory_peak_bytes: None,
            })
        })
    }
}
