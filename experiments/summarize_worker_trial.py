"""Recalculate published metrics from a recorded two-Worker trial."""

import argparse
import hashlib
import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import mean

PREFILLED_QUEUE = "workers_started_with_prefilled_queue"


class InvalidTrial(ValueError):
    """The recorded trial did not meet its required controls."""


def require(condition, message):
    if not condition:
        raise InvalidTrial(message)


def seconds_between(start, finish):
    start_time = datetime.fromisoformat(start)
    finish_time = datetime.fromisoformat(finish)
    require(
        start_time.utcoffset() is not None and finish_time.utcoffset() is not None,
        "recorded timestamps must contain a time zone",
    )
    seconds = (finish_time - start_time).total_seconds()
    require(seconds >= 0, "event timestamps are out of order")
    return seconds


def parallel_stage_observations(evaluations, expected_source):
    operations = (
        "compiling_preparation_us",
        "compiling_factory_rpc_us",
        "running_preparation_us",
        "running_factory_rpc_us",
        "answer_comparison_us",
        "report_round_trip_us",
    )
    require(
        all(row["source_digest"] == expected_source for row in evaluations),
        "stage samples were recorded for different workloads",
    )
    phases = {}
    for operation in operations:
        values = [row["worker_phases"][operation] for row in evaluations]
        require(
            all(type(value) is int and value >= 0 for value in values),
            f"invalid duration for {operation}",
        )
        phases[operation] = mean(values)
    memory = [row["run_memory_peak_bytes"] for row in evaluations]
    require(
        all(value is None or (type(value) is int and value >= 0) for value in memory),
        "invalid run memory reading",
    )
    peaks = [value for value in memory if value is not None]
    return {
        "worker_phase_mean_microseconds": phases,
        "run_memory_peak_max_bytes": max(peaks, default=None),
    }


def peak_overlap(intervals):
    events = []
    for start, end in intervals:
        require(start <= end, "overlap window ends before it begins")
        if start < end:
            events.extend(((start, 1), (end, -1)))
    active = peak = 0
    for _, delta in sorted(events):
        active += delta
        peak = max(peak, active)
    return peak


def summarize_parallel(record):
    design = record["design"]
    batch_size = design["count_per_measured_batch"]
    require(type(batch_size) is int and batch_size > 0, "invalid batch size")
    timing_origin = design.get("timing_origin")
    require(
        timing_origin in (None, PREFILLED_QUEUE), "unsupported parallel timing origin"
    )
    if timing_origin == PREFILLED_QUEUE:
        require(
            design["coordinator_slots"] == 2 and design["per_worker_slots"] == 1,
            "pre-filled comparison requires two coordinator slots and one slot per Worker",
        )
    order = ["single_1", "dual_1", "dual_2", "single_2"]
    batches = [batch for batch in record["batches"] if batch["measured"] is True]
    require(
        design["order"] == order and [batch["label"] for batch in batches] == order,
        "measured runs do not match the paired trial order",
    )
    require(
        all(
            design[key] is True
            for key in (
                "same_source_all_jobs",
                "invalid_if_measured_retry",
                "no_fault_injection",
            )
        ),
        "record does not attest the required parallel trial controls",
    )

    rows = []
    seen_evaluations = set()
    topology = {}
    for batch in batches:
        label = batch["label"]
        mode = label.split("_", 1)[0]
        elapsed = batch["elapsed_seconds"]
        require(
            type(elapsed) in (int, float) and math.isfinite(elapsed) and elapsed > 0,
            f"{label}: invalid elapsed time",
        )
        require(
            len(batch["evaluations"]) == len(batch["attempts"]) == batch_size,
            f"{label}: expected one attempt per evaluation",
        )
        attempts = {attempt["evaluation_id"]: attempt for attempt in batch["attempts"]}
        waiting, response = [], []
        running_windows = []
        if timing_origin == PREFILLED_QUEUE:
            require(
                batch["queue_ready_before_release"] == batch_size
                and type(batch["consumers_before_release"]) is int
                and batch["consumers_before_release"] == 0
                and type(batch["prefill_seconds"]) in (int, float)
                and math.isfinite(batch["prefill_seconds"])
                and batch["prefill_seconds"] > 0,
                f"{label}: queue was not fully prefilled before consumers started",
            )
        workers = Counter()
        for evaluation in batch["evaluations"]:
            evaluation_id = evaluation["id"]
            require(
                evaluation_id not in seen_evaluations, f"{label}: repeated evaluation"
            )
            seen_evaluations.add(evaluation_id)
            attempt = attempts[evaluation_id]
            require(
                evaluation["state"] == "finished"
                and evaluation["verdict"] == "accepted"
                and evaluation["failure_code"] is None
                and evaluation["attempts_count"] == 1
                and attempt["number"] == 1
                and attempt["report_received"] is True,
                f"{label}: found a failed, retried, or unreported evaluation",
            )
            require(bool(attempt["worker_id"]), f"{label}: missing Worker identity")
            queue_origin = evaluation["created_at"]
            if timing_origin == PREFILLED_QUEUE:
                queue_origin = batch["drain_started_at"]
                seconds_between(evaluation["created_at"], evaluation["delivered_at"])
                seconds_between(evaluation["delivered_at"], queue_origin)
                window = evaluation["running_rpc_window"]
                start = seconds_between(queue_origin, window["inputs_ready_at"])
                end = seconds_between(queue_origin, window["rpc_returned_at"])
                running_windows.append((start, end))
            waiting.append(seconds_between(queue_origin, attempt["created_at"]))
            response.append(seconds_between(queue_origin, evaluation["updated_at"]))
            require(
                waiting[-1] <= response[-1] <= elapsed,
                f"{label}: event timestamps fall outside the measured batch",
            )
            if timing_origin == PREFILLED_QUEUE:
                require(
                    waiting[-1] <= start <= end <= response[-1],
                    f"{label}: worker execution window is outside its attempt",
                )
            workers[attempt["worker_id"]] += 1
        require(
            len(workers) == (1 if mode == "single" else 2),
            f"{label}: unexpected observed Worker count",
        )
        require(
            topology.setdefault(mode, set(workers)) == set(workers),
            f"{label}: Worker identities changed within the same trial mode",
        )
        row = {
            "label": label,
            "jobs": batch_size,
            "elapsed_seconds": elapsed,
            "throughput_jobs_per_second": batch_size / elapsed,
            "queue_mean_seconds": mean(waiting),
            "response_mean_seconds": mean(response),
            "worker_job_counts": sorted(workers.values(), reverse=True),
        }
        if design.get("stage_observations") is True:
            row.update(
                parallel_stage_observations(
                    batch["evaluations"], design["compiler_source_sha256"]
                )
            )
        if timing_origin == PREFILLED_QUEUE:
            running_peak = peak_overlap(running_windows)
            require(
                1 <= running_peak <= len(workers),
                f"{label}: execution overlap exceeds the observed worker slots",
            )
            row.update(
                prefill_seconds=batch["prefill_seconds"],
                peak_overlapping_running_rpc=running_peak,
            )
        rows.append(row)

    require(
        topology["single"] < topology["dual"], "single Worker is missing in dual mode"
    )
    aggregate = {}
    for mode in ("single", "dual"):
        selected = [row for row in rows if row["label"].startswith(mode + "_")]
        jobs = sum(row["jobs"] for row in selected)
        total = sum(row["elapsed_seconds"] for row in selected)
        aggregate[mode] = {
            "batches": len(selected),
            "jobs": jobs,
            "mean_batch_seconds": total / len(selected),
            "throughput_jobs_per_second": jobs / total,
            "queue_mean_seconds": mean(row["queue_mean_seconds"] for row in selected),
            "response_mean_seconds": mean(
                row["response_mean_seconds"] for row in selected
            ),
        }
    ratio = (
        aggregate["dual"]["throughput_jobs_per_second"]
        / aggregate["single"]["throughput_jobs_per_second"]
    )
    return {
        "batches": rows,
        "aggregate": aggregate,
        "observed_throughput_ratio": ratio,
        **({"timing_origin": timing_origin} if timing_origin else {}),
    }


def summarize_recovery(record):
    fault = record["fault"]
    require(
        "real_two_node_and_fault_completed" in record["steps"],
        "fault run did not complete",
    )
    require(
        len(fault["evaluations"]) == 1 and len(fault["attempts"]) == 2,
        "expected one fault-run evaluation and two attempts",
    )
    (evaluation,) = fault["evaluations"]
    first, second = sorted(fault["attempts"], key=lambda attempt: attempt["number"])
    require(first["number"] == 1 and second["number"] == 2, "invalid attempt numbers")
    require(
        first["worker_id"]
        and second["worker_id"]
        and first["worker_id"] != second["worker_id"],
        "fault run did not transfer to a different Worker",
    )
    require(
        first["cleanup_complete"] is True
        and first["report_received"] is False
        and second["cleanup_complete"] is True
        and second["report_received"] is True,
        "fault run lacks the expected cleanup and report evidence",
    )
    require(
        evaluation["state"] == "finished"
        and evaluation["verdict"] == "accepted"
        and evaluation["attempts_count"] == 2
        and evaluation["failure_code"] is None,
        "fault run lacks an accepted terminal evaluation",
    )
    return {
        "observed_evaluations": 1,
        "attempts": 2,
        "distinct_workers": 2,
        "cleanup_complete": [True, True],
        "report_received": [False, True],
        "verdict": evaluation["verdict"],
        "evaluation_elapsed_seconds": seconds_between(
            evaluation["created_at"], evaluation["updated_at"]
        ),
    }


def summarize_live_recovery(raw):
    serial = raw.decode("utf-8", errors="replace")
    require(
        "ED04_GUEST_EXIT=0" in serial and "reboot: Power down" in serial,
        "isolated run lacks a successful guest shutdown",
    )
    fault, result = [
        json.loads(line.removeprefix("ED04 "))
        for line in serial.splitlines()
        if line.startswith("ED04 ")
    ]
    require(
        fault["step"] == "fault_injected"
        and fault["ordinary_payload_observed"] is True
        and fault["worker_exit_signal"] == 9
        and result["step"] == "takeover_verified",
        "expected Worker exit while an ordinary payload was live",
    )
    evaluation = result["database"]
    old, new = evaluation["attempts"]
    require(
        evaluation["state"] == "finished"
        and evaluation["verdict"] == "accepted"
        and evaluation["failure_code"] is None
        and evaluation["attempts_count"] == 2
        and old["number"] == 1
        and new["number"] == 2
        and old["worker_id"] != new["worker_id"]
        and old["fencing_version"] < new["fencing_version"]
        and old["report_received"] is False
        and new["report_received"] is True
        and old["cleanup_complete"] is True
        and new["cleanup_complete"] is True
        and new["report_digest"] == evaluation["final_report_digest"]
        and bool(evaluation["final_report_digest"]),
        "database lacks a unique accepted replacement report and both cleanup proofs",
    )
    events = result["coordinator"]
    operations = [
        "claim",
        "stage",
        "stage",
        "stopped",
        "claim",
        "stage",
        "stage",
        "report",
    ]
    require(
        [event["fields"]["operation"] for event in events] == operations,
        "required transitions must commit once with stop before reclaim",
    )
    old_stopped, new_claim, new_report = (events[index] for index in (3, 4, 7))
    require(
        old_stopped["fields"]["state"] == "queued"
        and old_stopped["fields"]["cleanup_complete"] is True
        and new_report["fields"]["state"] == "finished"
        and new_report["fields"]["cleanup_complete"] is True,
        "commit observations lack the stopped or terminal state",
    )
    worker = result["worker_b"]
    require(
        worker[-1]["fields"]["operation"] == "attempt_transport_finished"
        and worker[-1]["fields"]["success"] is True
        and any(event["fields"]["operation"] == "answer_compared" for event in worker),
        "replacement Worker lacks comparison and report confirmation",
    )
    for attempt, observations in ((old, events[:4]), (new, events[4:] + worker)):
        binding = {
            key: attempt[key] for key in ("attempt_id", "worker_id", "fencing_version")
        }
        binding["evaluation_id"] = result["evaluation_id"]
        require(
            all(
                all(event["fields"][key] == value for key, value in binding.items())
                for event in observations
            ),
            "observation belongs to a different attempt",
        )
    times = {
        "worker_exit": result["old_exit_us"],
        "lease_revocation_observed": result["old_revocation_observed_us"],
        "stop_commit_observed": result["stop_commit_observed_us"],
        "terminal_commit_observed": result["final_commit_observed_us"],
    }
    require(
        all(type(value) is int and value >= 0 for value in times.values())
        and list(times.values()) == sorted(times.values())
        and result["stale_report_status"] == 409
        and result["factory_resources_empty"] is True
        and result["queue_ready"] == 0,
        "failure observations, stale report rejection, or final resource state differ",
    )
    return {
        "attempts": 2,
        "verdict": evaluation["verdict"],
        "old_report_status": result["stale_report_status"],
        "monotonic_microseconds_from_signal": times,
        "coordinator_stop_commit_to_reclaim_seconds": seconds_between(
            old_stopped["timestamp"], new_claim["timestamp"]
        ),
        "coordinator_reclaim_to_report_seconds": seconds_between(
            new_claim["timestamp"], new_report["timestamp"]
        ),
        "factory_resources_empty": True,
        "queue_ready": 0,
    }


def sampled_phases(samples, evaluation_id, worker_id):
    stages = {None: 0, "compiling": 1, "running": 2}
    labels = ("claimed", "compiling", "running", "cleanup_confirmed")
    origin = samples[0]["monotonic"]
    previous_time = None
    last_stage = -1
    evidence = []
    for sample in samples:
        timestamp = sample["monotonic"]
        require(
            math.isfinite(timestamp)
            and (previous_time is None or timestamp > previous_time),
            "phase samples are not in monotonic order",
        )
        (phase,) = (
            row for row in sample["phases"] if row["evaluation_id"] == evaluation_id
        )
        require(
            phase["worker_id"] == worker_id and phase["number"] == 1,
            "phase sample belongs to a different attempt",
        )
        clean = phase["cleanup_complete"]
        require(clean is None or clean is True, "phase reports failed cleanup")
        stage = stages[phase["stage"]]
        if clean is True:
            require(
                stage == stages["running"], "cleanup observed before any running stage"
            )
            stage = 3
        require(stage >= last_stage, "phase samples move backward")
        if stage > last_stage:
            evidence.append(
                {
                    "phase": labels[stage],
                    "first_sample_offset_seconds": timestamp - origin,
                    "previous_sample_offset_seconds": (
                        None if previous_time is None else previous_time - origin
                    ),
                }
            )
            last_stage = stage
        previous_time = timestamp
    return evidence


def summarize_stage_trace(record):
    (batch,) = (row for row in record["batches"] if row["label"] == "ready_short")
    (evaluation,) = batch["evaluations"]
    (attempt,) = batch["attempts"]
    report = json.loads(attempt["report"])
    binding = report["binding"]
    require(
        report["kind"] == "judge.result"
        and report["schema_version"] == 1
        and binding["evaluation_id"] == attempt["evaluation_id"] == evaluation["id"]
        and binding["worker_id"] == attempt["worker_id"]
        and bool(binding["attempt_id"])
        and binding["fencing_version"]
        == attempt["number"]
        == evaluation["attempts_count"]
        == 1,
        "final report is not bound to the archived attempt",
    )
    require(
        evaluation["state"] == "finished"
        and evaluation["verdict"] == report["verdict"] == "accepted"
        and evaluation["failure_code"] is None
        and report["failure_code"] is None
        and report["compilation"]["status"] == "succeeded"
        and attempt["cleanup_complete"] is True
        and report["cleanup_complete"] is True
        and datetime.fromisoformat(attempt["terminal_observed_at"])
        == datetime.fromisoformat(evaluation["updated_at"]),
        "archive lacks a matching successful terminal report and cleanup",
    )
    elapsed = seconds_between(evaluation["created_at"], evaluation["updated_at"])
    queued = seconds_between(evaluation["created_at"], attempt["created_at"])
    require(queued <= elapsed, "attempt was created after the evaluation finished")
    samples = batch["stage_observations"]
    require(bool(samples), "archive lacks phase samples")
    measurements = {
        "compilation_cpu_microseconds": report["compilation"]["cpu_time_us"],
        "compilation_peak_memory_bytes": report["compilation"]["memory_peak_bytes"],
        "run_cpu_microseconds": report["run_cpu_time_us"],
        "run_peak_memory_bytes": report["run_memory_peak_bytes"],
    }
    require(
        all(
            value is None or (type(value) is int and value >= 0)
            for value in measurements.values()
        ),
        "execution report contains an invalid resource measurement",
    )
    return {
        "batch": "ready_short",
        "verdict": evaluation["verdict"],
        "database": {
            "evaluation_created_at": evaluation["created_at"],
            "attempt_created_at": attempt["created_at"],
            "evaluation_terminal_updated_at": evaluation["updated_at"],
            "created_to_claim_seconds": queued,
            "created_to_terminal_seconds": elapsed,
        },
        "poller": {
            "clock": "monotonic",
            "offset_origin": "first recorded phase sample",
            "sample_count": len(samples),
            "observations": sampled_phases(
                samples, evaluation["id"], attempt["worker_id"]
            ),
        },
        "final_execution_report": {**measurements, "cleanup_complete": True},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    summarizers = {
        "parallel": summarize_parallel,
        "worker-recovery": summarize_recovery,
        "stage-trace": summarize_stage_trace,
    }
    parser.add_argument("trial", choices=(*summarizers, "live-worker-recovery"))
    parser.add_argument("record", type=Path, help="path to the archived trial record")
    args = parser.parse_args()
    try:
        raw = args.record.read_bytes()
        if args.trial == "live-worker-recovery":
            summary = summarize_live_recovery(raw)
        else:
            record = json.loads(raw)
            require(record["passed"] is True, "archived run did not pass")
            summary = summarizers[args.trial](record)
    except InvalidTrial as error:
        parser.exit(1, f"invalid trial: {error}\n")
    except (IndexError, KeyError, OSError, OverflowError, TypeError, ValueError):
        parser.exit(1, "invalid, incomplete, or failed trial record\n")
    print(
        json.dumps(
            {
                "trial": args.trial,
                "source_sha256": hashlib.sha256(raw).hexdigest(),
                **summary,
            },
            indent=2,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
