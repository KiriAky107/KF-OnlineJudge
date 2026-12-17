"""Export deterministic public contracts without opening DB or queue connections."""

import argparse
import json
from pathlib import Path

from kf_oj.api.app import create_app
from kf_oj.contracts.admin_problems import (
    CreateProblemImport,
    ProblemImportCapabilities,
    ProblemImportDetail,
)
from kf_oj.contracts.availability import AvailabilityRecord
from kf_oj.contracts.diagnostic import DiagnosticResult, DiagnosticRun
from kf_oj.contracts.diagnostic_batch import (
    BoundaryEvidence,
    DiagnosticBatchManifest,
    DiagnosticBoundaryReport,
)
from kf_oj.contracts.judge import JudgeTaskNotification
from kf_oj.contracts.judge_control import CONTROL_MODELS
from kf_oj.contracts.judge_nodes import NodeHeartbeat, NodeHeartbeatReply
from kf_oj.contracts.judge_status import JudgeStatus
from kf_oj.contracts.judging import WIRE_MODELS
from kf_oj.contracts.judging_v2 import WIRE_MODELS as WIRE_MODELS_V2
from kf_oj.contracts.problem_maintenance import (
    ChangeProblemAvailability,
    MaintenanceAuditPage,
    MaintenanceReceipt,
    PublishCandidate,
    ReviseProblem,
)
from kf_oj.contracts.restore_io import RestoreIOReply, RestoreIORequest
from kf_oj.contracts.submission_performance import SubmissionPerformance
from kf_oj.core.settings import Settings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail if checked-in files are stale")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[4]
    schema = JudgeTaskNotification.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "urn:kf-oj:judge-task:v1"
    outputs = {
        root / "contracts/schemas/judge-task.v1.schema.json": schema,
        root / "contracts/openapi/platform.v1.json": create_app(
            Settings(_env_file=None, environment="test")
        ).openapi(),
    }
    for name, model in WIRE_MODELS.items():
        document = model.model_json_schema()
        document["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        document["$id"] = f"urn:kf-oj:{name}:v1"
        document["$comment"] = (
            "Structural schema; also run versioned model validation for cross-field "
            "budgets, result consistency, UUID canonical form and UTF-8 byte limits."
        )
        outputs[root / f"contracts/schemas/{name}.v1.schema.json"] = document
    performance = SubmissionPerformance.model_json_schema()
    performance["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    performance["$id"] = "urn:kf-oj:submission-performance:v1"
    performance["$comment"] = (
        "Anonymous bounded aggregates, decimal raw units and strict same-snapshot "
        "counts; also run model validation and server-side ownership/environment checks."
    )
    outputs[root / "contracts/schemas/submission-performance.v1.schema.json"] = performance
    for name, model in {
        "delivery-availability": AvailabilityRecord,
        "judge-status": JudgeStatus,
        "judge-node-heartbeat": NodeHeartbeat,
        "judge-node-heartbeat-reply": NodeHeartbeatReply,
        "diagnostic-run": DiagnosticRun,
        "diagnostic-result": DiagnosticResult,
        "diagnostic-batch-inputs": DiagnosticBatchManifest,
        "diagnostic-boundary-evidence": BoundaryEvidence,
        "diagnostic-boundary-measurements": DiagnosticBoundaryReport,
        "restore-io-request": RestoreIORequest,
        "restore-io-reply": RestoreIOReply,
        "problem-publish": PublishCandidate,
        "problem-revise": ReviseProblem,
        "problem-availability": ChangeProblemAvailability,
        "problem-maintenance": MaintenanceReceipt,
        "problem-maintenance-audit": MaintenanceAuditPage,
        "problem-import-create": CreateProblemImport,
        "problem-import": ProblemImportDetail,
        "problem-import-capabilities": ProblemImportCapabilities,
    }.items():
        document = model.model_json_schema()
        document["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        document["$id"] = f"urn:kf-oj:{name}:v1"
        outputs[root / f"contracts/schemas/{name}.v1.schema.json"] = document
    for name, model in WIRE_MODELS_V2.items():
        document = model.model_json_schema()
        document["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        document["$id"] = f"urn:kf-oj:{name}:v2"
        document["$comment"] = (
            "Multi-runtime protocol. Also validate runtime/source/attempt bindings, startup "
            "and node budgets, canonical bounded class sets and result consistency."
        )
        outputs[root / f"contracts/schemas/{name}.v2.schema.json"] = document
    for name, model in CONTROL_MODELS.items():
        document = model.model_json_schema()
        document["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        document["$id"] = f"urn:kf-oj:{name}:v2"
        document["$comment"] = "Control v2. Validate cross-field constraints with the wire models."
        outputs[root / f"contracts/schemas/{name}.v2.schema.json"] = document
    stale = []
    for path, document in outputs.items():
        content = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                stale.append(str(path.relative_to(root)))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            print(f"Exported {path.relative_to(root)}")
    if stale:
        parser.exit(1, "Stale contracts: " + ", ".join(stale) + "; run make contracts\n")


if __name__ == "__main__":
    main()
