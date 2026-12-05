//! Closed compiler and interpreter commands. Operator image selection remains separate;
//! validation alone neither acquires authority nor proves OS isolation.
use crate::spec::{ExecutionProfile as P, ExecutionSpec, ResourceLimits};
use kf_contracts::{judging::RunLimits, judging_v2 as v2};

pub const TESTLIB_HEADER: &[u8] = include_bytes!("../../../assets/include/testlib.h");
pub const TESTLIB_CHECKSUM: &str = include_str!("../../../assets/include/testlib.h.sha256");
pub const CHECKER_COMPILE_ARGS: [&str; 10] = [
    "/usr/bin/g++",
    "-std=c++20",
    "-O2",
    "-pipe",
    "-I",
    "/work/include",
    "/work/checker.cpp",
    "-o",
    "/work/checker",
    "-fdiagnostics-color=never",
];
pub const CHECKER_RUN_ARGS: [&str; 4] = ["/work/checker", "case.in", "user.out", "case.ans"];
pub const CHECKER_COMPILE_INPUTS: [(&str, &str); 2] =
    [("source", "checker.cpp"), ("testlib", "include/testlib.h")];
pub const CHECKER_RUN_INPUTS: [(&str, &str); 4] = [
    ("checker", "checker"),
    ("input", "case.in"),
    ("user", "user.out"),
    ("answer", "case.ans"),
];

pub const INTERACTOR_RUN_ARGS: [&str; 4] = ["./interactor", "case.in", "dummy.out", "case.ans"];
pub const INTERACTOR_RUN_INPUTS: [(&str, &str); 3] = [
    ("checker", "interactor"),
    ("input", "case.in"),
    ("answer", "case.ans"),
];

pub(crate) fn extra_artifact_id(name: &str) -> bool {
    name.strip_prefix("extra-").is_some_and(|index| {
        !index.is_empty()
            && (index == "0" || !index.starts_with('0'))
            && index.bytes().all(|byte| byte.is_ascii_digit())
            && index
                .parse::<usize>()
                .is_ok_and(|index| index < v2::MAX_EXTRA_FILES)
    })
}

/// Additional files are identified independently of the fixed program inputs.
pub(crate) fn program_inputs(
    spec: &ExecutionSpec,
) -> impl Iterator<Item = &crate::spec::InputArtifact> {
    spec.inputs
        .iter()
        .filter(|input| !input.artifact_id.starts_with("extra-"))
}

pub(crate) fn matches_checker(spec: &ExecutionSpec) -> bool {
    let (argv, inputs, outputs): (&[&str], &[(&str, &str)], &[&str]) = match spec.profile {
        P::CompileChecker => (&CHECKER_COMPILE_ARGS, &CHECKER_COMPILE_INPUTS, &["checker"]),
        P::RunChecker | P::RunInteractor => {
            // The task cgroup includes the bootstrap, PID 1 and one checker payload.
            if spec.limits.processes != 3 || spec.limits.stderr_bytes > 4096 {
                return false;
            }
            if spec.profile == P::RunInteractor {
                (&INTERACTOR_RUN_ARGS, &INTERACTOR_RUN_INPUTS, &[])
            } else {
                (&CHECKER_RUN_ARGS, &CHECKER_RUN_INPUTS, &[])
            }
        }
        _ => return false,
    };
    spec.argv == argv
        && spec.cwd == "."
        && spec.env.is_empty()
        && spec.stdin_artifact.is_none()
        && spec.answer_file.is_none()
        && spec.outputs == outputs
        && program_inputs(spec)
            .map(|f| (f.artifact_id.as_str(), f.path.as_str()))
            .eq(inputs.iter().copied())
}

/// Return the prepared command and the input path relative to /work.
pub fn gnu_compile_command(profile: P) -> Option<(Vec<&'static str>, &'static str)> {
    let (compiler, standard, source, path) = match profile {
        P::CompileC | P::CompileCDiagnostic | P::CompileCUbsan => {
            ("/usr/bin/gcc", "-std=c17", "/work/main.c", "main.c")
        }
        P::CompileCpp | P::CompileCppDiagnostic | P::CompileCppUbsan => {
            ("/usr/bin/g++", "-std=c++20", "/work/main.cpp", "main.cpp")
        }
        _ => return None,
    };
    let optimization = if profile.diagnostic_compiler() || profile.ubsan_compiler() {
        "-O0"
    } else {
        "-O2"
    };
    let mut argv = vec![compiler, standard, optimization, "-pipe"];
    if profile.ubsan_compiler() {
        argv.extend(["-fsanitize=undefined", "-fno-sanitize-recover=undefined"]);
    }
    argv.extend([source, "-o", "/work/main"]);
    Some((argv, path))
}

pub(crate) fn matches_diagnostic_compile(spec: &ExecutionSpec) -> bool {
    let Some((argv, source)) = gnu_compile_command(spec.profile) else {
        return false;
    };
    spec.argv == argv
        && spec.env.is_empty()
        && spec.cwd == "."
        && matches!(spec.inputs.as_slice(), [input] if input.path == source)
        && spec.stdin_artifact.is_none()
        && spec.outputs == ["main"]
}

fn contract_limits(r: &ResourceLimits) -> RunLimits {
    RunLimits {
        cpu_time_us: r.cpu_time_us,
        wall_time_us: r.wall_time_us,
        memory_bytes: r.memory_bytes,
        stack_bytes: r.stack_bytes,
        processes: r.processes,
        open_files: r.open_files,
        stdout_bytes: r.stdout_bytes,
        stderr_bytes: r.stderr_bytes,
        file_bytes: r.file_bytes,
        workdir_bytes: r.workdir_bytes,
    }
}

/// Explicit heap, native overhead and fixed CPU/thread ergonomics. The kernel
/// still bounds the complete JVM; printed OOM text is never kernel evidence.
fn jvm_options(limits: &ResourceLimits) -> Result<Vec<String>, &'static str> {
    let heap = v2::jvm_heap_bytes(&contract_limits(limits))? / (1024 * 1024);
    Ok(vec![
        "-XX:+UseSerialGC".into(),
        "-XX:ActiveProcessorCount=1".into(),
        "-XX:-UseContainerSupport".into(),
        "-XX:CICompilerCount=2".into(),
        "-XX:-UsePerfData".into(),
        "-XX:+DisableAttachMechanism".into(),
        "-XX:MaxMetaspaceSize=64m".into(),
        "-XX:CompressedClassSpaceSize=32m".into(),
        "-XX:ReservedCodeCacheSize=32m".into(),
        "-Xss256k".into(),
        "-Xms16m".into(),
        format!("-Xmx{heap}m"),
        "-Djava.io.tmpdir=/tmp".into(),
        "-Dfile.encoding=UTF-8".into(),
        // JDK 21's standard streams have their own encoding properties. A
        // cleared POSIX environment otherwise selects ASCII for piped output.
        "-Dstdout.encoding=UTF-8".into(),
        "-Dstderr.encoding=UTF-8".into(),
        "-Duser.language=en".into(),
        "-Duser.country=US".into(),
        "-Duser.timezone=UTC".into(),
    ])
}

pub fn argv(profile: P, limits: &ResourceLimits) -> Result<Vec<String>, &'static str> {
    let (language, preparing) = match profile {
        P::PythonCheck => (v2::Language::Python313, true),
        P::PythonRun => (v2::Language::Python313, false),
        P::JavaCompile => (v2::Language::Java21, true),
        P::JavaRun => (v2::Language::Java21, false),
        _ => return Err("profile has no managed command"),
    };
    v2::validate_startup_budget(language, &contract_limits(limits), preparing)?;
    match profile {
        P::PythonCheck | P::PythonRun => Ok([
            "/usr/bin/python3.13",
            "-I",
            "-S",
            "-B",
            if profile == P::PythonCheck {
                "/usr/lib/kf/python_check.py"
            } else {
                "/work/main.py"
            },
        ]
        .map(String::from)
        .to_vec()),
        P::JavaCompile => {
            let mut args = vec!["/usr/lib/jvm/bin/javac".into()];
            args.extend(jvm_options(limits)?.into_iter().map(|a| format!("-J{a}")));
            // javac is short-lived; avoid C2 work in the compiler's own JVM.
            args.push("-J-XX:TieredStopAtLevel=1".into());
            args.extend(
                [
                    "-proc:none",
                    "-implicit:none",
                    "-encoding",
                    "UTF-8",
                    "--release",
                    "21",
                    "-classpath",
                    "/work",
                    "-sourcepath",
                    "/work",
                    "-d",
                    "/work",
                    "/work/Main.java",
                ]
                .map(String::from),
            );
            Ok(args)
        }
        P::JavaRun => {
            let mut args = vec!["/usr/lib/jvm/bin/java".into()];
            args.extend(jvm_options(limits)?);
            args.extend(["-cp", "/work", "Main"].map(String::from));
            Ok(args)
        }
        _ => unreachable!(),
    }
}

pub(crate) fn validate(spec: &ExecutionSpec) -> Result<(), &'static str> {
    if spec.argv != argv(spec.profile, &spec.limits)?
        || !spec.env.is_empty()
        || spec.cwd != "."
        || !spec.outputs.is_empty()
    {
        return Err("managed profile differs from trusted command");
    }
    let mut inputs: Vec<_> = program_inputs(spec).collect();
    if spec.answer_file.is_some() {
        inputs.pop().ok_or("missing file input")?;
    }
    if spec.profile == P::JavaRun {
        if inputs.is_empty()
            || inputs.len() > v2::MAX_CLASS_FILES
            || !inputs.iter().any(|f| f.path == "Main.class")
            || inputs.iter().any(|f| !v2::class_name(&f.path))
            || inputs.windows(2).any(|f| f[0].path >= f[1].path)
        {
            return Err("invalid Java class input set");
        }
    } else {
        let expected = if spec.profile == P::JavaCompile {
            "Main.java"
        } else {
            "main.py"
        };
        if inputs.len() != 1 || inputs[0].path != expected {
            return Err("managed profile requires fixed source");
        }
    }
    if spec.profile.prepares_program() && spec.stdin_artifact.is_some() {
        return Err("preparation does not consume test input");
    }
    Ok(())
}
