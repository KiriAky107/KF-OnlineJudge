//! Explicit v2 preparation and typed program execution; legacy wire stays separate.
//! Ports own clocks/cancellation/storage/execution; this module is pure domain.
use super::submission::{
    ControlPort, ExpectedPort, SkipReason, SkippedCase, StageFailure, classify, compare_expected,
};
use crate::{ExecutionKind, Observation};
use kf_contracts::judging::{InteractionTurn, SelfTestOutput};
use kf_contracts::judging_v2::*;
use serde::Serialize;
pub struct Compiled {
    pub report: CompilationReport,
    pub cleanup_complete: bool,
    pub failure: Option<FailureCode>,
}
pub trait PreparationPort {
    fn prepare(
        &mut self,
        manifest: &JobManifest,
        binding: &LeaseBinding,
        run_id: &str,
    ) -> Result<Compiled, StageFailure>;

    fn prepare_checker(&mut self, _: &Checker, _: &str) -> Result<(), StageFailure> {
        Err(failure(FailureCode::SandboxUnavailable))
    }
}
#[derive(Clone, Copy)]
pub enum InteractionEnd {
    Contestant,
    Interactor,
    Idle,
    ContestantTrafficLimit,
    InteractorTrafficLimit,
    Cancelled,
}

pub struct Interaction {
    pub contestant: Observation,
    pub interactor: Observation,
    pub end: InteractionEnd,
    pub contestant_sigpipe: bool,
    pub transcript: Option<(Vec<InteractionTurn>, bool)>,
}

pub trait RunPort {
    fn run_interactive(
        &mut self,
        _: &CompiledProgram,
        _: &TestCase,
        _: &RunLimits,
        _: &str,
    ) -> Result<Interaction, StageFailure> {
        Err(failure(FailureCode::SandboxUnavailable))
    }

    fn run(
        &mut self,
        program: &CompiledProgram,
        case: &TestCase,
        limits: &RunLimits,
        run_id: &str,
    ) -> Result<Observation, StageFailure>;

    fn run_checker(
        &mut self,
        _: &Checker,
        _: &TestCase,
        _: &[u8],
        _: &str,
    ) -> Result<Observation, StageFailure> {
        Err(failure(FailureCode::SandboxUnavailable))
    }
}
#[derive(Debug, Serialize)]
pub struct SubmissionResult {
    pub report: JudgementReport,
    pub compile_run_id: String,
    pub case_run_ids: Vec<String>,
    pub skipped: Vec<SkippedCase>,
}
fn empty_compile(status: CompilationStatus) -> CompilationReport {
    CompilationReport {
        status,
        program: None,
        diagnostics: String::new().try_into().expect("empty diagnostics"),
        diagnostics_truncated: false,
        cpu_time_us: None,
        memory_peak_bytes: None,
    }
}
fn failure(code: FailureCode) -> StageFailure {
    StageFailure {
        code,
        cleanup_complete: true,
    }
}
fn gate(p: &impl ControlPort, m: &JobManifest) -> Result<bool, StageFailure> {
    if p.elapsed_us() >= m.job_wall_time_us {
        return Err(failure(FailureCode::JobDeadline));
    }
    Ok(p.cancelled())
}

fn checker_result(
    kind: ExecutionKind,
    stderr: &[u8],
    oi: bool,
    unit: Option<ScoreUnit>,
) -> (Verdict, &'static str, Option<ScoreRatio>) {
    use ExecutionKind::Exited;
    match kind {
        Exited { code: 0 } => (Verdict::Accepted, "Checker accepted", None),
        Exited { code: 1 } => (Verdict::WrongAnswer, "Checker rejected the output", None),
        Exited { code: 2 } => (
            Verdict::PresentationError,
            "Checker reported a presentation error",
            None,
        ),
        Exited { code: 7 } if !oi => (Verdict::WrongAnswer, "Checker awarded partial points", None),
        Exited { code: 7 } => {
            // testlib prints a fixed prefix, then the numeric score and optional
            // free-form text. Only the bounded numeric token may leave this stage.
            let ratio = stderr
                .get(..stderr.len().min(4096))
                .and_then(|stderr| stderr.strip_prefix(b"points "))
                .and_then(|rest| rest.split(|byte| byte.is_ascii_whitespace()).next())
                .filter(|token| token.len() <= 32)
                .and_then(|token| std::str::from_utf8(token).ok()?.parse::<f64>().ok())
                .filter(|score| *score >= 0.0)
                .map(|score| match unit {
                    Some(ScoreUnit::Percent) => score / 100.0,
                    Some(ScoreUnit::Ratio) => score,
                    // Only pre-unit checker versions used mixed testlib conventions.
                    None if score > 1.0 => score / 100.0,
                    None => score,
                })
                .and_then(|score| ScoreRatio::try_from(score).ok());
            match ratio {
                Some(ratio) => (
                    if ratio.value() == 1.0 {
                        Verdict::Accepted
                    } else {
                        Verdict::WrongAnswer
                    },
                    "Checker awarded points",
                    Some(ratio),
                ),
                None => (
                    Verdict::SystemError,
                    "Checker returned an invalid score",
                    None,
                ),
            }
        }
        ExecutionKind::TimeLimit => (Verdict::SystemError, "Checker time limit exceeded", None),
        _ => (Verdict::SystemError, "Checker failed", None),
    }
}
fn interaction_result(
    interaction: &Interaction,
    oi: bool,
    unit: Option<ScoreUnit>,
) -> (Verdict, Option<ScoreRatio>) {
    use ExecutionKind::{Cancelled, Exited, InfrastructureFailure};
    use InteractionEnd::*;
    let user = interaction.contestant.kind;
    let judge = interaction.interactor.kind;
    let verdict = match interaction.end {
        _ if matches!(user, InfrastructureFailure) || matches!(judge, InfrastructureFailure) => {
            Verdict::SystemError
        }
        ContestantTrafficLimit => Verdict::OutputLimitExceeded,
        InteractorTrafficLimit => Verdict::SystemError,
        Idle => Verdict::TimeLimitExceeded,
        InteractionEnd::Cancelled => Verdict::Cancelled,
        Contestant if interaction.contestant_sigpipe => Verdict::WrongAnswer,
        Contestant if user != (Exited { code: 0 }) && user != Cancelled => {
            classify(&interaction.contestant, &[])
        }
        Contestant if user == Cancelled => Verdict::SystemError,
        // An interactor may reject the protocol without a reference output to compare.
        _ if judge == (Exited { code: 2 }) => Verdict::WrongAnswer,
        _ => {
            let (verdict, _, ratio) =
                checker_result(judge, &interaction.interactor.stderr, oi, unit);
            return (verdict, ratio);
        }
    };
    (verdict, None)
}

fn interactor_feedback(stderr: &[u8]) -> Option<String> {
    let stderr = String::from_utf8_lossy(stderr);
    let mut message = String::new();
    for c in stderr.trim().chars() {
        let c = if c.is_control() { ' ' } else { c };
        if message.len() + c.len_utf8() > 256 {
            break;
        }
        message.push(c);
    }
    let message = message.trim();
    (!message.is_empty()).then(|| message.to_owned())
}

enum RunObservation {
    Ordinary(Observation),
    Interactive(Interaction),
}

pub fn judge_submission<P: PreparationPort + RunPort + ExpectedPort + ControlPort>(
    p: &mut P,
    m: &JobManifest,
    binding: LeaseBinding,
    digest: Digest,
) -> Result<SubmissionResult, &'static str> {
    m.validate()?;
    binding.validate()?;
    if binding.evaluation_id != m.evaluation_id {
        return Err("submission binding differs");
    }
    let compile_run_id = format!("c-{}", binding.attempt_id.as_uuid());
    let mut checker_failed = false;
    let compilation = match gate(p, m) {
        Ok(true) => Ok(Compiled {
            report: empty_compile(CompilationStatus::Cancelled),
            cleanup_complete: true,
            failure: None,
        }),
        Err(e) => Err(e),
        Ok(false) => p
            .stage(Stage::Compiling, None)
            .and_then(|()| {
                if let Some(checker) = &m.checker {
                    let id = format!("pc-{}", binding.attempt_id.as_uuid());
                    if let Err(err) = p.prepare_checker(checker, &id) {
                        if p.cancelled() && err.cleanup_complete {
                            return Ok(false);
                        }
                        checker_failed = true;
                        return Err(err);
                    }
                    return Ok(!gate(p, m)?);
                }
                Ok(true)
            })
            .and_then(|running| {
                if running {
                    p.prepare(m, &binding, &compile_run_id)
                } else {
                    Ok(Compiled {
                        report: empty_compile(CompilationStatus::Cancelled),
                        cleanup_complete: true,
                        failure: None,
                    })
                }
            }),
    };
    let mut cleanup_complete;
    let mut failure_code;
    let mut compilation = match compilation {
        Ok(c) => {
            c.report.validate()?;
            if c.report.program.as_ref().is_some_and(|program| {
                program.binding != binding
                    || program.source != m.source
                    || program.toolchain != m.toolchain
                    || program.kind != m.language.contract().program_kind
                    || (program.kind != ProgramKind::PythonSource
                        && (program
                            .files
                            .iter()
                            .any(|f| f.artifact.bytes > m.compile_limits.file_bytes)
                            || program.bytes() > m.compile_limits.workdir_bytes))
            }) {
                return Err("preparation program differs from authorized manifest or lease");
            }
            cleanup_complete = c.cleanup_complete;
            failure_code = c.failure;
            if !cleanup_complete {
                failure_code = Some(FailureCode::CleanupFailed);
            }
            if failure_code.is_some() {
                empty_compile(CompilationStatus::SystemError)
            } else {
                c.report
            }
        }
        Err(e) => {
            cleanup_complete = e.cleanup_complete;
            failure_code = Some(if cleanup_complete {
                e.code
            } else {
                FailureCode::CleanupFailed
            });
            empty_compile(CompilationStatus::SystemError)
        }
    };
    if checker_failed {
        compilation.diagnostics = if m.judge_mode == JudgeMode::Interactive {
            "Interactor compilation failed"
        } else {
            "Checker compilation failed"
        }
        .to_owned()
        .try_into()?;
    }
    if failure_code.is_none() && p.elapsed_us() >= m.job_wall_time_us {
        failure_code = Some(FailureCode::JobDeadline);
        if compilation.status != CompilationStatus::Succeeded {
            compilation.status = CompilationStatus::SystemError;
            compilation.program = None;
        }
    }
    let mut self_test_output = None;
    let mut cases = Vec::with_capacity(m.cases.len());
    let mut run_ids = Vec::with_capacity(m.cases.len());
    if let Some(program) = &compilation.program {
        for (index, c) in m.cases.iter().enumerate() {
            match gate(p, m) {
                Ok(true) => break,
                Err(e) => {
                    failure_code = Some(e.code);
                    break;
                }
                Ok(false) => {}
            }
            let run_id = format!("r-{}-{index}", binding.attempt_id.as_uuid());
            let observation = p.stage(Stage::Running, Some(index as u16)).and_then(|()| {
                if m.judge_mode == JudgeMode::Interactive {
                    p.run_interactive(program, c, &m.run_limits, &run_id)
                        .map(RunObservation::Interactive)
                } else {
                    p.run(program, c, &m.run_limits, &run_id)
                        .map(RunObservation::Ordinary)
                }
            });
            run_ids.push(run_id.clone());
            let result = match observation {
                Err(e) => {
                    cleanup_complete = e.cleanup_complete;
                    failure_code = Some(if cleanup_complete {
                        e.code
                    } else {
                        FailureCode::CleanupFailed
                    });
                    CaseReport {
                        case_id: c.case_id,
                        verdict: Verdict::SystemError,
                        cpu_time_us: None,
                        memory_peak_bytes: None,
                        checker_message: None,
                        score_ratio: None,
                    }
                }
                Ok(RunObservation::Interactive(interaction)) => {
                    let (verdict, score_ratio) = match gate(p, m) {
                        Err(error) => {
                            failure_code = Some(error.code);
                            (Verdict::SystemError, None)
                        }
                        Ok(true) => (Verdict::Cancelled, None),
                        Ok(false) => interaction_result(
                            &interaction,
                            m.oi_scoring,
                            m.checker.as_ref().and_then(|checker| checker.score_unit),
                        ),
                    };
                    if verdict == Verdict::SystemError && failure_code.is_none() {
                        failure_code = Some(FailureCode::SandboxUnavailable);
                    }
                    if m.self_test
                        && let Some((turns, truncated)) = interaction.transcript
                    {
                        self_test_output = Some(SelfTestOutput {
                            interaction_transcript: Some(turns),
                            transcript_truncated: truncated,
                            ..SelfTestOutput::default()
                        });
                    }
                    let feedback = if m.self_test
                        && matches!(interaction.end, InteractionEnd::Interactor)
                        && matches!(verdict, Verdict::Accepted | Verdict::WrongAnswer)
                    {
                        interactor_feedback(&interaction.interactor.stderr)
                    } else {
                        None
                    };
                    CaseReport {
                        case_id: c.case_id,
                        verdict,
                        cpu_time_us: interaction.contestant.cpu_time_us,
                        memory_peak_bytes: interaction.contestant.memory_peak_bytes,
                        checker_message: feedback.or_else(|| match (interaction.end, verdict) {
                            (InteractionEnd::Interactor, Verdict::Accepted) => {
                                Some("Interactor accepted".into())
                            }
                            (InteractionEnd::Interactor, Verdict::WrongAnswer) => {
                                Some(if score_ratio.is_some() {
                                    "Interactor awarded points".into()
                                } else {
                                    "Interactor rejected the interaction".into()
                                })
                            }
                            (InteractionEnd::InteractorTrafficLimit, Verdict::SystemError) => {
                                Some("Interactor output limit exceeded".into())
                            }
                            (InteractionEnd::Interactor, Verdict::SystemError)
                                if failure_code == Some(FailureCode::SandboxUnavailable) =>
                            {
                                Some("Interactor failed".into())
                            }
                            _ => None,
                        }),
                        score_ratio,
                    }
                }
                Ok(RunObservation::Ordinary(o)) => {
                    let mut checker_message = None;
                    let mut score_ratio = None;
                    if m.self_test {
                        self_test_output = Some(crate::submission::capture_output(&o));
                    }
                    let verdict = if o.kind == ExecutionKind::InfrastructureFailure {
                        Verdict::SystemError
                    } else {
                        match gate(p, m) {
                            Err(e) => {
                                failure_code = Some(e.code);
                                Verdict::SystemError
                            }
                            Ok(true) => Verdict::Cancelled,
                            Ok(false) if !matches!(o.kind, ExecutionKind::Exited { code: 0 }) => {
                                classify(&o, &[])
                            }
                            Ok(false) if m.self_test => Verdict::Accepted,
                            Ok(false) if m.checker.is_some() => {
                                let checker = m.checker.as_ref().expect("checked above");
                                match p.run_checker(checker, c, &o.stdout, &format!("p{run_id}")) {
                                    Ok(observed)
                                        if observed.kind == ExecutionKind::Cancelled
                                            && p.cancelled() =>
                                    {
                                        Verdict::Cancelled
                                    }
                                    Ok(observed) => {
                                        let (verdict, message, ratio) = checker_result(
                                            observed.kind,
                                            &observed.stderr,
                                            m.oi_scoring,
                                            checker.score_unit,
                                        );
                                        checker_message = Some(message.to_owned());
                                        score_ratio = ratio;
                                        verdict
                                    }
                                    Err(error) => {
                                        cleanup_complete = error.cleanup_complete;
                                        failure_code = Some(if cleanup_complete {
                                            error.code
                                        } else {
                                            FailureCode::CleanupFailed
                                        });
                                        Verdict::SystemError
                                    }
                                }
                            }
                            Ok(false) => match p.expected(c) {
                                Ok(bytes)
                                    if bytes.len() as u64 == c.expected.bytes
                                        && bytes.len() as u64 <= m.run_limits.stdout_bytes =>
                                {
                                    compare_expected(p, &o, &bytes)
                                }
                                Ok(_) => {
                                    failure_code = Some(FailureCode::ArtifactUnavailable);
                                    Verdict::SystemError
                                }
                                Err(e) => {
                                    failure_code = Some(e.code);
                                    Verdict::SystemError
                                }
                            },
                        }
                    };
                    if verdict == Verdict::SystemError && failure_code.is_none() {
                        failure_code = Some(FailureCode::SandboxUnavailable);
                    }
                    CaseReport {
                        case_id: c.case_id,
                        verdict,
                        cpu_time_us: o.cpu_time_us,
                        memory_peak_bytes: o.memory_peak_bytes,
                        checker_message,
                        score_ratio,
                    }
                }
            };
            let stop = matches!(result.verdict, Verdict::SystemError | Verdict::Cancelled)
                || (m.judge_case_mode == JudgeCaseMode::FailFast
                    && result.verdict != Verdict::Accepted);
            cases.push(result);
            if stop {
                break;
            }
        }
    }
    let verdict = if failure_code.is_some() {
        Verdict::SystemError
    } else {
        match compilation.status {
            CompilationStatus::CompilationError | CompilationStatus::CompilationLimit => {
                Verdict::CompilationError
            }
            CompilationStatus::Cancelled => Verdict::Cancelled,
            CompilationStatus::SystemError => {
                failure_code = Some(FailureCode::SandboxUnavailable);
                Verdict::SystemError
            }
            CompilationStatus::Succeeded => {
                let first = cases.iter().find(|c| c.verdict != Verdict::Accepted);
                if cases.iter().any(|c| c.verdict == Verdict::Cancelled) {
                    Verdict::Cancelled
                } else if m.judge_case_mode == JudgeCaseMode::FailFast && first.is_some() {
                    first.expect("found non-accepted case").verdict
                } else if cases.len() != m.cases.len() {
                    Verdict::Cancelled
                } else {
                    first.map_or(Verdict::Accepted, |case| case.verdict)
                }
            }
        }
    };
    let cpu = if !cases.is_empty() && cases.iter().all(|c| c.cpu_time_us.is_some()) {
        Some(
            cases
                .iter()
                .try_fold(0_u64, |n, c| n.checked_add(c.cpu_time_us.unwrap_or(0)))
                .ok_or("CPU sum overflow")?,
        )
    } else {
        None
    };
    let memory = if !cases.is_empty() && cases.iter().all(|c| c.memory_peak_bytes.is_some()) {
        cases.iter().filter_map(|c| c.memory_peak_bytes).max()
    } else {
        None
    };
    let reason = if verdict == Verdict::Cancelled {
        SkipReason::Cancelled
    } else if verdict == Verdict::CompilationError {
        SkipReason::CompilationFailed
    } else if verdict != Verdict::SystemError && m.judge_case_mode == JudgeCaseMode::FailFast {
        SkipReason::FailFast
    } else {
        SkipReason::InfrastructureFailure
    };
    let skipped = m.cases[cases.len()..]
        .iter()
        .map(|c| SkippedCase {
            case_id: c.case_id,
            reason,
        })
        .collect();
    let mut report = JudgementReport {
        self_test_output,
        schema_version: SchemaVersion,
        kind: ResultKind::Value,
        binding,
        manifest_digest: digest,
        compilation,
        cases,
        verdict,
        cleanup_complete,
        failure_code,
        run_cpu_time_us: cpu,
        run_memory_peak_bytes: memory,
    };
    if report.self_test_output.is_some() {
        let original = report.compilation.diagnostics.as_str();
        if original.len() > 4096 {
            let mut end = 4096;
            while !original.is_char_boundary(end) {
                end -= 1;
            }
            report.compilation.diagnostics = original[..end].to_owned().try_into()?;
            report.compilation.diagnostics_truncated = true;
        }
    }
    report.validate_for_manifest(m, &report.manifest_digest)?;
    Ok(SubmissionResult {
        report,
        compile_run_id,
        case_run_ids: run_ids,
        skipped,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checker_exit_status_and_timeout_determine_the_result() {
        for (kind, expected) in [
            (ExecutionKind::Exited { code: 0 }, Verdict::Accepted),
            (ExecutionKind::Exited { code: 1 }, Verdict::WrongAnswer),
            (
                ExecutionKind::Exited { code: 2 },
                Verdict::PresentationError,
            ),
            (ExecutionKind::Exited { code: 3 }, Verdict::SystemError),
            (ExecutionKind::TimeLimit, Verdict::SystemError),
        ] {
            let (verdict, message, ratio) =
                checker_result(kind, b"\x00private test content", false, None);
            assert_eq!(verdict, expected);
            assert!(message.len() <= 256 && !message.contains("private"));
            assert_eq!(ratio, None);
        }
        let points = ExecutionKind::Exited { code: 7 };
        let (verdict, _, ratio) =
            checker_result(points, b"points 37.5 private test content\n", true, None);
        assert_eq!(verdict, Verdict::WrongAnswer);
        assert_eq!(ratio.unwrap().value(), 0.375);
        let (verdict, _, ratio) = checker_result(points, b"points 0.99999", true, None);
        assert_eq!(verdict, Verdict::WrongAnswer);
        assert_eq!(ratio.unwrap().value(), 0.99999);
        assert_eq!(checker_result(points, b"points 37.5", false, None).2, None);
        assert_eq!(
            checker_result(points, b"points inf", true, None).0,
            Verdict::SystemError
        );
    }
    #[test]
    fn checker_points_follow_the_version_unit_across_one() {
        use ScoreUnit::{Percent, Ratio};
        use Verdict::{Accepted, SystemError, WrongAnswer};
        for (unit, token, expected, ratio) in [
            (Percent, "0", WrongAnswer, Some(0.0)),
            (Percent, "1", WrongAnswer, Some(0.01)),
            (Percent, "1.01", WrongAnswer, Some(0.0101)),
            (Percent, "100", Accepted, Some(1.0)),
            (Percent, "100.01", SystemError, None),
            (Ratio, "-0.1", SystemError, None),
            (Ratio, "1", Accepted, Some(1.0)),
            (Ratio, "1.01", SystemError, None),
            (Ratio, "100", SystemError, None),
        ] {
            let (verdict, _, score) = checker_result(
                ExecutionKind::Exited { code: 7 },
                format!("points {token}").as_bytes(),
                true,
                Some(unit),
            );
            assert_eq!((verdict, score.map(ScoreRatio::value)), (expected, ratio));
        }
    }

    #[test]
    fn interactive_verdict_follows_terminal_evidence_without_exposing_transcript() {
        use ExecutionKind::{Cancelled, Exited, MemoryLimit, OutputLimit, Signaled, TimeLimit};
        use InteractionEnd::{Contestant, ContestantTrafficLimit, Idle, Interactor};
        let ok = Exited { code: 0 };
        let wa = Exited { code: 1 };
        let observe = |kind, text: &[u8]| Observation {
            kind,
            stdout: Vec::new(),
            stderr: text.to_vec(),
            stdout_truncated: false,
            stderr_truncated: false,
            cpu_time_us: None,
            memory_peak_bytes: None,
        };
        for (user, judge, end, sigpipe, verdict) in [
            (ok, ok, Interactor, false, Verdict::Accepted),
            (ok, wa, Interactor, false, Verdict::WrongAnswer),
            (
                ok,
                Exited { code: 2 },
                Interactor,
                false,
                Verdict::WrongAnswer,
            ),
            (Signaled, ok, Interactor, true, Verdict::Accepted),
            (Signaled, wa, Interactor, true, Verdict::WrongAnswer),
            (Cancelled, wa, Interactor, false, Verdict::WrongAnswer),
            (
                TimeLimit,
                Cancelled,
                Contestant,
                false,
                Verdict::TimeLimitExceeded,
            ),
            (
                MemoryLimit,
                Cancelled,
                Contestant,
                false,
                Verdict::MemoryLimitExceeded,
            ),
            (
                Signaled,
                Cancelled,
                Contestant,
                false,
                Verdict::RuntimeError,
            ),
            (
                OutputLimit,
                Cancelled,
                Contestant,
                false,
                Verdict::OutputLimitExceeded,
            ),
            (
                Cancelled,
                TimeLimit,
                Interactor,
                false,
                Verdict::SystemError,
            ),
            (ok, MemoryLimit, Interactor, false, Verdict::SystemError),
            (ok, Signaled, Interactor, false, Verdict::SystemError),
            (
                ok,
                Exited { code: 3 },
                Interactor,
                false,
                Verdict::SystemError,
            ),
            (
                Cancelled,
                Cancelled,
                InteractionEnd::InteractorTrafficLimit,
                false,
                Verdict::SystemError,
            ),
            (
                Cancelled,
                Cancelled,
                ContestantTrafficLimit,
                false,
                Verdict::OutputLimitExceeded,
            ),
            (
                Cancelled,
                Cancelled,
                Idle,
                false,
                Verdict::TimeLimitExceeded,
            ),
            (ok, wa, Contestant, false, Verdict::WrongAnswer),
        ] {
            let interaction = Interaction {
                contestant: observe(user, b""),
                interactor: observe(judge, b"private testcase data"),
                end,
                contestant_sigpipe: sigpipe,
                transcript: None,
            };
            assert_eq!(
                interaction_result(&interaction, false, None),
                (verdict, None)
            );
        }
        let points = Interaction {
            contestant: observe(ok, b""),
            interactor: observe(Exited { code: 7 }, b"points 0.375 private testcase data"),
            end: Interactor,
            contestant_sigpipe: false,
            transcript: None,
        };
        assert_eq!(
            interaction_result(&points, false, None),
            (Verdict::WrongAnswer, None)
        );
        let (verdict, ratio) = interaction_result(&points, true, None);
        assert_eq!(verdict, Verdict::WrongAnswer);
        assert_eq!(ratio.unwrap().value(), 0.375);
        let (_, ratio) = interaction_result(&points, true, Some(ScoreUnit::Percent));
        assert_eq!(ratio.unwrap().value(), 0.00375);
    }

    struct Port {
        prepared: CompiledProgram,
        observations: Vec<Observation>,
        prepare_status: CompilationStatus,
        prepares: usize,
        runs: usize,
        expected_reads: usize,
        compared_cases: usize,
        cancel_after: usize,
        clock: u64,
        advance_us: u64,
        fail_cleanup: bool,
    }
    impl PreparationPort for Port {
        fn prepare(
            &mut self,
            _: &JobManifest,
            _: &LeaseBinding,
            _: &str,
        ) -> Result<Compiled, StageFailure> {
            self.prepares += 1;
            Ok(Compiled {
                report: CompilationReport {
                    status: self.prepare_status,
                    program: (self.prepare_status == CompilationStatus::Succeeded)
                        .then(|| self.prepared.clone()),
                    diagnostics: String::new().try_into().unwrap(),
                    diagnostics_truncated: false,
                    cpu_time_us: None,
                    memory_peak_bytes: Some(4),
                },
                cleanup_complete: !self.fail_cleanup,
                failure: None,
            })
        }
    }
    impl RunPort for Port {
        fn run(
            &mut self,
            program: &CompiledProgram,
            _: &TestCase,
            _: &RunLimits,
            _: &str,
        ) -> Result<Observation, StageFailure> {
            assert_eq!(program, &self.prepared);
            self.runs += 1;
            Ok(self.observations.remove(0))
        }
    }
    impl ExpectedPort for Port {
        fn expected(&mut self, case: &TestCase) -> Result<Vec<u8>, StageFailure> {
            self.expected_reads += 1;
            Ok(vec![0; case.expected.bytes as usize])
        }
    }
    impl ControlPort for Port {
        fn elapsed_us(&self) -> u64 {
            self.clock
                .saturating_add(self.runs as u64 * self.advance_us)
        }
        fn cancelled(&self) -> bool {
            self.runs >= self.cancel_after
        }
        fn stage(&mut self, _: Stage, _: Option<u16>) -> Result<(), StageFailure> {
            Ok(())
        }
        fn comparison_completed(&mut self, _: u64) {
            self.compared_cases += 1;
        }
    }
    fn fixture(language: &str) -> (JobManifest, LeaseBinding, Digest, Port) {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../../tests/fixtures/contracts-v2");
        let m: JobManifest = kf_contracts::judging::decode_wire(
            &std::fs::read(root.join(format!("judge-manifest.valid-{language}.json"))).unwrap(),
        )
        .unwrap();
        let r: JudgementReport = kf_contracts::judging::decode_wire(
            &std::fs::read(root.join(format!("judge-result.valid-{language}.json"))).unwrap(),
        )
        .unwrap();
        let p = Port {
            prepared: r.compilation.program.unwrap(),
            observations: m
                .cases
                .iter()
                .map(|case| Observation {
                    stderr: Vec::new(),
                    stdout_truncated: false,
                    stderr_truncated: false,
                    kind: ExecutionKind::Exited { code: 0 },
                    stdout: vec![0; case.expected.bytes as usize],
                    cpu_time_us: Some(3),
                    memory_peak_bytes: None,
                })
                .collect(),
            prepare_status: CompilationStatus::Succeeded,
            prepares: 0,
            runs: 0,
            expected_reads: 0,
            compared_cases: 0,
            cancel_after: usize::MAX,
            clock: 0,
            advance_us: 0,
            fail_cleanup: false,
        };
        (m, r.binding, r.manifest_digest, p)
    }
    #[test]
    fn self_test_captures_output_without_reading_expected() {
        for language in ["c17", "cpp20", "python313", "java21"] {
            let (mut m, b, d, mut p) = fixture(language);
            m.self_test = true;
            m.cases.truncate(1);
            m.cases[0].case_id = m.submission_id;
            m.cases[0].expected.bytes = 0;
            p.observations[0].stdout = b"arbitrary\0output".to_vec();
            p.observations[0].stderr = b"diagnostic\0".to_vec();
            let r = judge_submission(&mut p, &m, b, d.clone()).unwrap();
            assert_eq!(p.expected_reads, 0);
            assert_eq!(p.compared_cases, 0);
            assert_eq!(r.report.verdict, Verdict::Accepted);
            let output = r.report.self_test_output.as_ref().unwrap();
            assert_eq!(output.stdout, "arbitrary�output");
            assert_eq!(output.stderr, "diagnostic�");
            m.self_test = false;
            assert!(r.report.validate_for_manifest(&m, &d).is_err());
        }
    }
    #[test]
    fn typed_prepare_once_same_program_every_point_and_unknown_measurements() {
        for language in ["c17", "cpp20", "python313", "java21"] {
            let (m, b, d, mut p) = fixture(language);
            let r = judge_submission(&mut p, &m, b, d).unwrap();
            assert_eq!(p.prepares, 1);
            assert_eq!(p.runs, m.cases.len());
            assert_eq!(p.compared_cases, m.cases.len());
            assert_eq!(r.report.verdict, Verdict::Accepted);
            assert_eq!(r.report.run_memory_peak_bytes, None);
            assert_eq!(r.report.compilation.cpu_time_us, None);
            assert_eq!(r.report.run_cpu_time_us, Some(3 * m.cases.len() as u64));
            assert!(r.skipped.is_empty());
        }
    }
    #[test]
    fn fail_fast_stops_after_first_failed_case_and_binds_the_prefix() {
        let (mut m, b, d, mut p) = fixture("cpp20");
        m.judge_case_mode = JudgeCaseMode::FailFast;
        let mut later = m.cases[0].clone();
        later.case_id = m.submission_id;
        m.cases.push(later);
        p.observations[0].stdout.push(1);
        let result = judge_submission(&mut p, &m, b, d.clone()).unwrap();
        assert_eq!(result.report.verdict, Verdict::WrongAnswer);
        assert_eq!(p.runs, 1);
        assert_eq!(p.expected_reads, 1);
        assert_eq!(result.report.cases[0].case_id, m.cases[0].case_id);
        assert_eq!(result.skipped.len(), m.cases.len() - 1);
        assert!(matches!(result.skipped[0].reason, SkipReason::FailFast));
        m.judge_case_mode = JudgeCaseMode::All;
        assert!(result.report.validate_for_manifest(&m, &d).is_err());
    }

    #[test]
    fn bad_program_is_refused_before_any_execution_or_expected_read() {
        let (m, b, d, mut p) = fixture("java21");
        p.prepared.source.digest = "f".repeat(64).try_into().unwrap();
        assert!(judge_submission(&mut p, &m, b, d).is_err());
        assert_eq!(p.runs, 0);
        assert_eq!(p.expected_reads, 0);
        let (m, b, d, mut p) = fixture("python313");
        p.prepared.binding.fencing_version += 1;
        assert!(judge_submission(&mut p, &m, b, d).is_err());
        assert_eq!(p.runs, 0);
    }
    #[test]
    fn preparation_failure_and_cleanup_precedence_never_fake_points() {
        for status in [
            CompilationStatus::CompilationError,
            CompilationStatus::CompilationLimit,
            CompilationStatus::Cancelled,
        ] {
            let (m, b, d, mut p) = fixture("java21");
            p.prepare_status = status;
            let r = judge_submission(&mut p, &m, b, d).unwrap();
            assert_eq!(p.runs, 0);
            assert_eq!(r.skipped.len(), m.cases.len());
            assert_eq!(
                r.report.verdict,
                if status == CompilationStatus::Cancelled {
                    Verdict::Cancelled
                } else {
                    Verdict::CompilationError
                }
            );
        }
        let (m, b, d, mut p) = fixture("python313");
        p.fail_cleanup = true;
        let r = judge_submission(&mut p, &m, b, d).unwrap();
        assert_eq!(r.report.failure_code, Some(FailureCode::CleanupFailed));
        assert!(!r.report.cleanup_complete);
        assert_eq!(p.runs, 0);
    }
    #[test]
    fn trusted_outcome_precedes_comparison_and_text_cannot_fake_memory_limit() {
        for (kind, verdict) in [
            (ExecutionKind::Exited { code: 1 }, Verdict::RuntimeError),
            (ExecutionKind::MemoryLimit, Verdict::MemoryLimitExceeded),
            (ExecutionKind::TimeLimit, Verdict::TimeLimitExceeded),
            (ExecutionKind::OutputLimit, Verdict::OutputLimitExceeded),
        ] {
            let (m, b, d, mut p) = fixture("java21");
            for o in &mut p.observations {
                o.kind = kind;
                o.stdout = b"OutOfMemoryError".to_vec();
            }
            let r = judge_submission(&mut p, &m, b, d).unwrap();
            assert_eq!(r.report.verdict, verdict);
            assert_eq!(p.expected_reads, 0);
        }
    }
    #[test]
    fn job_deadline_and_cancel_skip_tail_without_fabricated_grades() {
        let (m, b, d, mut p) = fixture("python313");
        p.advance_us = m.job_wall_time_us;
        let r = judge_submission(&mut p, &m, b, d).unwrap();
        assert_eq!(r.report.failure_code, Some(FailureCode::JobDeadline));
        assert_eq!(p.runs, 1);
        assert_eq!(p.expected_reads, 0);
        let (m, b, d, mut p) = fixture("java21");
        p.cancel_after = 1;
        let r = judge_submission(&mut p, &m, b, d).unwrap();
        assert_eq!(r.report.verdict, Verdict::Cancelled);
        assert_eq!(r.skipped.len(), m.cases.len() - 1);
        assert_eq!(p.runs, 1);
    }
}
