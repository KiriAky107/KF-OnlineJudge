//! Fixed source and fixed stage budgets. No submission, attempt or scoring path.
use super::{Config, error};
use crate::pipeline::{compiler_spec, limits};
use kf_contracts::{
    judge_control::{NodeCommand, Stage},
    judging::{self as v1, RunLimits},
    judging_v2::{self as v2, Language, RuntimeCapability},
    judging_versions::NodeAdmission,
};
use kf_sandbox::{
    artifacts::{SnapshotFile, StagePublication},
    factory::FactoryClient,
    outcome::ExecutionOutcome,
    profiles,
    rpc::Executed,
    spec::{ExecutionProfile as Profile, ExecutionSpec, InputArtifact, SpecPolicy},
};
use std::{
    io::{self, Read},
    sync::atomic::AtomicBool,
    time::{Duration, Instant},
};

pub(super) fn runtime(c: &Config, language: Language) -> io::Result<&RuntimeCapability> {
    let policy = match &c.admission {
        NodeAdmission::Legacy(_) => None,
        NodeAdmission::Multi(p) => Some(p),
        NodeAdmission::Registry(r) => r.multi_runtime.as_ref(),
    }
    .ok_or_else(error)?;
    c.admission.validate().map_err(|_| error())?;
    policy
        .capabilities
        .iter()
        .find(|r| r.language == language)
        .ok_or_else(error)
}

fn budget(language: Language, compile: bool) -> RunLimits {
    let java = language == Language::Java21;
    RunLimits {
        cpu_time_us: if compile { 5_000_000 } else { 1_000_000 },
        wall_time_us: if compile { 10_000_000 } else { 3_000_000 },
        memory_bytes: if java || compile { 512 << 20 } else { 64 << 20 },
        stack_bytes: 8 << 20,
        processes: if java { 32 } else { 8 },
        open_files: 64,
        stdout_bytes: 4096,
        stderr_bytes: 4096,
        file_bytes: 8 << 20,
        workdir_bytes: 32 << 20,
    }
}

fn input(language: Language) -> &'static [u8] {
    match language {
        Language::C17 | Language::Cpp20 => b"#include <stdio.h>\nint main(void){puts(\"KF_OK\");return 0;}\n",
        Language::Python313 => b"print('KF_OK')\n",
        Language::Java21 => b"public class Main { public static void main(String[] a){ System.out.println(\"KF_OK\"); } }\n",
    }
}

fn spec(cap: &RuntimeCapability, compile: bool, run_id: String) -> io::Result<ExecutionSpec> {
    let lang = cap.language;
    let budget = budget(lang, compile);
    v2::validate_startup_budget(lang, &budget, compile).map_err(|_| error())?;
    if !budget.fits(if compile {
        &cap.compile_ceiling
    } else {
        &cap.run_ceiling
    }) {
        return Err(error());
    }
    let profile = match (lang, compile) {
        (Language::C17 | Language::Cpp20, true) => {
            let mut spec = compiler_spec(
                if lang == Language::C17 {
                    v1::Language::C17
                } else {
                    v1::Language::Cpp20
                },
                "source".into(),
                run_id,
                &budget,
            );
            spec.runtime_identity = Some(cap.toolchain.clone());
            return Ok(spec);
        }
        (Language::Python313, true) => Profile::PythonCheck,
        (Language::Java21, true) => Profile::JavaCompile,
        (Language::Python313, false) => Profile::PythonRun,
        (Language::Java21, false) => Profile::JavaRun,
        (_, false) => Profile::Native,
    };
    let path = if compile {
        lang.contract().source_name
    } else {
        match lang {
            Language::Java21 => "Main.class",
            Language::Python313 => "main.py",
            _ => "main",
        }
    };
    let limits = limits(&budget);
    Ok(ExecutionSpec {
        schema_version: kf_contracts::SchemaVersion,
        runtime_identity: Some(cap.toolchain.clone()),
        run_id,
        profile,
        argv: if profile == Profile::Native {
            vec!["/work/main".into()]
        } else {
            profiles::argv(profile, &limits).map_err(|_| error())?
        },
        env: Default::default(),
        cwd: ".".into(),
        inputs: vec![InputArtifact {
            artifact_id: if compile { "source" } else { "program-000" }.into(),
            path: path.into(),
        }],
        stdin_artifact: None,
        answer_file: None,
        outputs: vec![],
        limits,
    })
}

fn execute(
    c: &Config,
    spec: ExecutionSpec,
    file: &SnapshotFile,
    deadline: Instant,
    stop: &AtomicBool,
) -> io::Result<Executed> {
    let validated = spec
        .clone()
        .validate(&SpecPolicy::default())
        .map_err(|_| error())?;
    let mut publication = StagePublication::create(&c.staging, &spec.run_id)?;
    let result = (|| {
        publication.put(
            &spec.inputs[0].artifact_id,
            &mut file.reader()?,
            file.bytes(),
        )?;
        let (result, _) = FactoryClient::new(c.socket.clone()).execute_controlled(
            spec,
            publication.root(),
            Some(deadline),
            Some(stop),
        )?;
        if !matches!(
            result.report.classify(&validated),
            Ok(ExecutionOutcome::Exited { code: 0 })
        ) {
            return Err(error());
        }
        Ok(result)
    })();
    publication.cleanup()?;
    result
}

pub(super) fn run(
    c: &Config,
    command: &NodeCommand,
    stage: &mut Stage,
    stop: &AtomicBool,
) -> io::Result<()> {
    let cap = runtime(c, command.language.ok_or_else(error)?)?;
    let id = command.command_id.as_uuid();
    let compile = spec(cap, true, format!("dc-{id}"))?;
    let run = spec(cap, false, format!("dr-{id}"))?;
    let settings = c.shadow_registration.as_ref().ok_or_else(error)?;
    let policy = match &c.admission {
        NodeAdmission::Multi(p) => p,
        NodeAdmission::Registry(r) => r.multi_runtime.as_ref().ok_or_else(error)?,
        _ => return Err(error()),
    };
    if compile.limits.memory_bytes.max(run.limits.memory_bytes)
        > settings.resource_budget.memory_bytes
        || policy.max_job_wall_time_us < 13_000_000
        || policy.max_package_bytes < input(cap.language).len() as u64
    {
        return Err(error());
    }
    let deadline =
        Instant::now() + Duration::from_micros(policy.max_job_wall_time_us.min(15_000_000));
    let source = SnapshotFile::from_bytes(input(cap.language))?;
    let compiled = execute(c, compile, &source, deadline, stop)?;
    let program = match compiled.outputs.as_slice() {
        [] if cap.language == Language::Python313 => &source,
        [file] if file.path == run.inputs[0].path && cap.language != Language::Python313 => {
            &file.file
        }
        _ => return Err(error()),
    };
    *stage = Stage::Run;
    let result = execute(c, run, program, deadline, stop)?;
    let mut bytes = Vec::new();
    result.stdout.reader()?.take(7).read_to_end(&mut bytes)?;
    if bytes != b"KF_OK\n" || result.report.stdout.truncated {
        return Err(error());
    }
    Ok(())
}

#[test]
fn fixed_smoke_stages_require_admitted_runtime_and_budgets() {
    let registry: v2::AdmissionRegistry = serde_json::from_slice(include_bytes!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../../deploy/judge.admission.example.json"
    )))
    .unwrap();
    for mut cap in registry.multi_runtime.unwrap().capabilities {
        for compile in [true, false] {
            let stage = spec(&cap, compile, "fixed-smoke".into()).unwrap();
            assert_eq!(stage.runtime_identity.as_ref(), Some(&cap.toolchain));
            stage.validate(&SpecPolicy::default()).unwrap();
        }
        cap.compile_ceiling.memory_bytes = 1;
        assert!(spec(&cap, true, "too-small".into()).is_err());
    }
}
