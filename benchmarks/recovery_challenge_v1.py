"""Run a frozen, project-authored compound-fault recovery challenge.

The challenge is deliberately separate from the historical trial_cases.yaml.
It compares no-healing, retry-once, deterministic gated repair, direct isolated
LLM repair, and LLM repair with sandbox validation. The LLM sees incident data
with benchmark ground-truth labels removed. Raw prompts/responses are captured
in a run-specific, owner-readable file and must be reviewed before release.

This is an engineering stress challenge, not an independent or production
benchmark. Repeated runs reuse the same ten fixed templates.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import Any

import numpy as np
import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "benchmarks" / "scenarios" / "recovery_challenge_v1.yaml"
RESULT_DIR = ROOT / "benchmarks" / "results" / "recovery_challenge_v1"
ALLOWED_FAMILIES = {"data_quality", "configuration_error"}
SUCCESS_STATUS = "recovered"
EXPECTED_PRIMARY_RCA_CODES = {
    "data_quality": "missing_feature_values",
    "configuration_error": "invalid_parameter:C",
}
REFERENCE_SKLEARN_VERSION = "1.8.0"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_cases(path: Path = FIXTURE_PATH) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as stream:
        payload = yaml.safe_load(stream)
    if not isinstance(payload, dict) or not isinstance(payload.get("cases"), list):
        raise ValueError("Challenge fixture must contain a top-level cases list.")
    cases = payload["cases"]
    case_ids: set[str] = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("Every challenge case must be an object.")
        case_id = case.get("case_id")
        family = case.get("failure_type")
        params = case.get("parameters")
        truth = case.get("ground_truth")
        if not isinstance(case_id, str) or not case_id.strip() or case_id in case_ids:
            raise ValueError(f"Missing or duplicate case_id: {case_id!r}")
        case_ids.add(case_id)
        if family not in ALLOWED_FAMILIES:
            raise ValueError(f"Unsupported challenge family in {case_id}: {family!r}")
        if not isinstance(params, dict) or not isinstance(truth, dict):
            raise ValueError(f"Case {case_id} needs parameters and ground_truth objects.")
        if truth.get("expected_failure_family") != family:
            raise ValueError(f"Ground-truth family mismatch in {case_id}.")
        expected_primary = EXPECTED_PRIMARY_RCA_CODES[family]
        if truth.get("expected_primary_root_cause_code") != expected_primary:
            raise ValueError(
                f"Case {case_id} has a missing or invalid "
                "expected_primary_root_cause_code."
            )
        if truth.get("automatic_repair_expected") is not True:
            raise ValueError(f"Case {case_id} is not predeclared as automatically repairable.")
        if family == "data_quality":
            columns = params.get("columns")
            if not isinstance(columns, list) or len(columns) < 2:
                raise ValueError(f"{case_id} must contain at least two affected feature columns.")
            seen_columns: set[str] = set()
            for item in columns:
                if not isinstance(item, dict) or set(item) - {"column", "missing_fraction", "random_seed"}:
                    raise ValueError(f"Malformed column specification in {case_id}.")
                name = item.get("column")
                fraction = item.get("missing_fraction")
                if not isinstance(name, str) or not name.strip() or name in seen_columns:
                    raise ValueError(f"Missing or duplicate feature column in {case_id}.")
                seen_columns.add(name)
                if not isinstance(fraction, (int, float)) or isinstance(fraction, bool) or not 0 < fraction < 0.7:
                    raise ValueError(f"Missing fraction out of permitted range in {case_id}.")
                if not isinstance(item.get("random_seed"), int) or isinstance(item.get("random_seed"), bool):
                    raise ValueError(f"A fixed integer random_seed is required for {case_id}.")
        elif family == "configuration_error":
            changes = params.get("changes")
            if not isinstance(changes, list) or len(changes) < 2:
                raise ValueError(f"{case_id} must contain at least two configuration changes.")
            seen_parameters: set[str] = set()
            for change in changes:
                if not isinstance(change, dict) or set(change) != {"parameter", "invalid_value"}:
                    raise ValueError(f"Malformed configuration change in {case_id}.")
                parameter = change["parameter"]
                if parameter not in {"C", "max_iter"} or parameter in seen_parameters:
                    raise ValueError(f"Unsupported or duplicate parameter in {case_id}.")
                value = change["invalid_value"]
                if parameter == "C":
                    valid = (
                        isinstance(value, (int, float))
                        and not isinstance(value, bool)
                        and np.isfinite(float(value))
                        and float(value) > 0
                    )
                else:
                    valid = (
                        isinstance(value, int)
                        and not isinstance(value, bool)
                        and value > 0
                    )
                if valid:
                    raise ValueError(f"{case_id} does not actually invalidate {parameter}.")
                seen_parameters.add(parameter)
            if seen_parameters != {"C", "max_iter"}:
                raise ValueError(f"{case_id} must invalidate C and max_iter together.")
            parameter_order = [item["parameter"] for item in changes]
            if parameter_order != ["C", "max_iter"]:
                raise ValueError(
                    f"{case_id} must declare C before max_iter for the "
                    "documented primary-error check."
                )
            if truth.get("expected_secondary_invalid_parameters") != ["max_iter"]:
                raise ValueError(
                    f"{case_id} must retain max_iter as a secondary injected fault."
                )
            import sklearn
            if sklearn.__version__ != REFERENCE_SKLEARN_VERSION:
                raise ValueError(
                    f"Configuration RCA reference labels were verified with "
                    f"scikit-learn {REFERENCE_SKLEARN_VERSION}; found "
                    f"{sklearn.__version__}."
                )
    # Confirm that every named feature exists in the selected dataset.
    data_cases = [case for case in cases if case["failure_type"] == "data_quality"]
    if data_cases:
        from pipeline.ingestion import load_data
        x, _ = load_data()
        available_columns = set(x.columns)
        for case in data_cases:
            missing_columns = sorted(
                {item["column"] for item in case["parameters"]["columns"]} - available_columns
            )
            if missing_columns:
                raise ValueError(f"Unknown feature columns in {case['case_id']}: {missing_columns}")
    return cases


def compound_inject_failure(failure_type: str, x, config):
    """Extend only the two compound challenge shapes; delegate legacy cases."""
    from failures.injector import inject_failure as base_inject_failure

    settings = config.get("failures", {}).get(failure_type, {})
    if failure_type == "data_quality" and isinstance(settings.get("columns"), list):
        out = x.copy(deep=True)
        for item in settings["columns"]:
            column = item["column"]
            fraction = float(item["missing_fraction"])
            if column not in out.columns:
                raise KeyError(f"Column {column!r} not found for compound data-quality injection.")
            if not 0 < fraction < 0.7:
                raise ValueError(f"Invalid missing fraction for {column!r}.")
            n_missing = max(1, int(len(out) * fraction))
            rng = np.random.default_rng(int(item["random_seed"]))
            selected = rng.choice(out.index.to_numpy(), size=n_missing, replace=False)
            out.loc[selected, column] = np.nan
        return out, config

    if failure_type == "configuration_error" and isinstance(settings.get("changes"), list):
        updated = copy.deepcopy(config)
        for change in settings["changes"]:
            parameter = change["parameter"]
            if parameter not in {"C", "max_iter"}:
                raise ValueError(f"Unsupported compound configuration parameter: {parameter!r}.")
            updated["model"][parameter] = change["invalid_value"]
        return x, updated

    return base_inject_failure(failure_type, x, config)


class IncidentPromptView:
    """Delegate incident attributes while excluding evaluator labels from LLM input."""
    def __init__(self, incident):
        self._incident = incident

    def __getattr__(self, name):
        return getattr(self._incident, name)

    def to_dict(self):
        payload = self._incident.to_dict()
        payload = copy.deepcopy(payload)
        context = payload.get("context")
        if isinstance(context, dict):
            failure_injection = context.get("failure_injection")
            if isinstance(failure_injection, dict):
                failure_injection.pop("ground_truth", None)
        return payload


def install_runtime_overrides(case: dict[str, Any]):
    """Temporarily route the existing pipeline through this frozen case."""
    import pipeline.runner as pipeline_runner
    import healing.validation.repair_validator as validator_module
    import healing.recovery.recovery_engine as recovery_module
    import benchmarks.direct_llm_baseline as direct_module

    original_loader = pipeline_runner.load_trial_case
    modules = [pipeline_runner, validator_module, recovery_module, direct_module]
    old_injectors = [module.inject_failure for module in modules]

    def case_loader(case_id, failure_type):
        if case_id != case["case_id"] or failure_type != case["failure_type"]:
            raise ValueError("Challenge runner received an unexpected case identity or family.")
        return copy.deepcopy(case)

    pipeline_runner.load_trial_case = case_loader
    for module in modules:
        module.inject_failure = compound_inject_failure

    def restore():
        pipeline_runner.load_trial_case = original_loader
        for module, original in zip(modules, old_injectors):
            module.inject_failure = original

    return restore


def run_pipeline_attempt(case: dict[str, Any]):
    """Run exactly the same deterministic injected fault once without healing."""
    import pipeline.runner as pipeline_runner
    from healing.incidents.incident_store import IncidentStore

    from_yaml = yaml.safe_load((ROOT / "configs" / "pipeline.yaml").read_text(encoding="utf-8"))
    incident_path = ROOT / from_yaml["artifacts"]["incidents"]
    store = IncidentStore(str(incident_path))
    prior_ids = {item.incident_id for item in store.get_all()}
    started = perf_counter()
    error = None
    succeeded = False
    try:
        pipeline_runner.run_pipeline(
            failure_type=case["failure_type"],
            case_id=case["case_id"],
            # Keep the injected data mask identical across paired methods and repeats.
            # Repeats therefore measure execution repeatability, not new fault samples.
            repeat_index=0,
            auto_heal=False,
        )
        succeeded = True
    except Exception as exc:  # the expected path for these persistent injected faults
        error = f"{type(exc).__name__}: {exc}"
    new_incidents = [item for item in store.get_all() if item.incident_id not in prior_ids]
    return {
        "pipeline_succeeded": succeeded,
        "error": error,
        "elapsed_seconds": round(perf_counter() - started, 6),
        "incident": new_incidents[-1] if new_incidents else None,
    }


def _append_jsonl(path: Path, record: dict[str, Any]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def _persist_case_rows(path: Path, rows: list[dict[str, Any]], start_index: int):
    """Persist every row produced by one case, including partial failed cases."""
    pending_rows = rows[start_index:]
    for row in pending_rows:
        _append_jsonl(path, row)
    return len(pending_rows)


def _candidate_generation(incident, rca, max_attempts: int, max_wait: float):
    from healing.repair.llm_repair_generator import LLMRepairGenerator
    from healing.repair.repair_policy import enforce_repair_policy
    from benchmarks.experiment_runtime import run_with_rate_limit_retry

    safe_incident = IncidentPromptView(incident)
    generator = LLMRepairGenerator()
    candidate_obj = run_with_rate_limit_retry(
        lambda: generator.generate(safe_incident, rca),
        max_attempts=max_attempts,
        max_wait_seconds=max_wait,
    )
    return enforce_repair_policy(candidate_obj.to_dict())


def _diagnosis_fields(case, rca):
    expected = case["ground_truth"]["expected_primary_root_cause_code"]
    actual = getattr(rca, "root_cause_code", None) if rca is not None else None
    return {
        "expected_root_cause_code": expected,
        "expected_primary_root_cause_code": expected,
        "predicted_root_cause_code": actual,
        "diagnosis_correct": (actual == expected) if actual is not None else None,
    }


def _record_method_row(case, incident, repeat_index, method, result, candidate=None,
                       rca=None, llm_generation_seconds=None, rule_planning_seconds=None):
    return {
        "case_id": case["case_id"],
        "incident_id": incident.incident_id,
        "failure_type": case["failure_type"],
        "detected_failure_type": incident.failure_type,
        "failure_family_correct": incident.failure_type == case["ground_truth"]["expected_failure_family"],
        "method": method,
        "candidate_id": candidate.get("candidate_id") if candidate else None,
        "candidate_action": candidate.get("action") if candidate else None,
        **_diagnosis_fields(case, rca),
        "result": result,
        "repeat_index": repeat_index,
        "llm_generation_seconds": llm_generation_seconds,
        "rule_planning_seconds": rule_planning_seconds,
    }


def _case_level_rate(rows, method, case_id):
    matches = [row for row in rows if row.get("method") == method and row.get("case_id") == case_id]
    if not matches:
        return None
    return sum((row.get("result") or {}).get("status") == SUCCESS_STATUS for row in matches) / len(matches)


def _cluster_bootstrap_difference(rows, method_a, method_b, samples=5000, seed=20261103):
    cases_a = {row["case_id"] for row in rows if row.get("method") == method_a}
    cases_b = {row["case_id"] for row in rows if row.get("method") == method_b}
    case_ids = sorted(cases_a & cases_b)
    if len(case_ids) < 2:
        return {"method_a": method_a, "method_b": method_b, "paired_cases": len(case_ids), "difference": None, "wilson": None}
    diffs = [
        _case_level_rate(rows, method_a, case_id) - _case_level_rate(rows, method_b, case_id)
        for case_id in case_ids
    ]
    point = sum(diffs) / len(diffs)
    rng = random.Random(seed)
    boot = []
    for _ in range(samples):
        picked = [diffs[rng.randrange(len(diffs))] for _ in diffs]
        boot.append(sum(picked) / len(picked))
    boot.sort()
    lo = boot[int(0.025 * (samples - 1))]
    hi = boot[int(0.975 * (samples - 1))]
    return {
        "method_a": method_a,
        "method_b": method_b,
        "paired_cases": len(case_ids),
        "case_cluster_mean_difference": round(point, 4),
        "cluster_bootstrap_95_percentile_interval": [round(lo, 4), round(hi, 4)],
        "interpretation": "Descriptive case-cluster bootstrap over ten project-authored templates; not a population-level confidence interval.",
    }


def pairwise_analysis(rows):
    pairs = [
        ("rule_based_gated", "no_healing"),
        ("rule_based_gated", "retry_once"),
        ("llm_direct_isolated", "llm_validated"),
        ("rule_based_gated", "llm_validated"),
    ]
    output = []
    for method_a, method_b in pairs:
        case_ids = sorted(
            {r["case_id"] for r in rows if r.get("method") == method_a}
            & {r["case_id"] for r in rows if r.get("method") == method_b}
        )
        wins = ties = losses = 0
        for case_id in case_ids:
            a = _case_level_rate(rows, method_a, case_id)
            b = _case_level_rate(rows, method_b, case_id)
            if a > b:
                wins += 1
            elif a < b:
                losses += 1
            else:
                ties += 1
        output.append({
            "method_a": method_a,
            "method_b": method_b,
            "paired_case_wins_ties_losses": {"a_wins": wins, "ties": ties, "b_wins": losses},
            "cluster_bootstrap": _cluster_bootstrap_difference(rows, method_a, method_b),
        })
    return output



def _diagnosis_summary(rows):
    """Score each fixed case template once, collapsing methods and repeats."""
    observations = {}
    for row in rows:
        case_id = row.get("case_id")
        repeat_index = row.get("repeat_index")
        if case_id is None or repeat_index is None:
            continue

        expected = row.get(
            "expected_primary_root_cause_code",
            row.get("expected_root_cause_code"),
        )
        predicted = row.get("predicted_root_cause_code")
        signature = (row.get("failure_type"), expected, predicted)
        observations.setdefault((case_id, repeat_index), set()).add(signature)

    by_case = {}
    method_disagreements = 0

    for (case_id, repeat_index), signatures in observations.items():
        conflict = len(signatures) != 1
        if conflict:
            method_disagreements += 1
            families = {item[0] for item in signatures}
            expected_codes = {item[1] for item in signatures}
            family = next(iter(families)) if len(families) == 1 else None
            expected = next(iter(expected_codes)) if len(expected_codes) == 1 else None
            predicted = None
        else:
            family, expected, predicted = next(iter(signatures))

        by_case.setdefault(case_id, []).append({
            "repeat_index": repeat_index,
            "family": family,
            "expected": expected,
            "predicted": predicted,
            "method_disagreement": conflict,
        })

    case_results = []
    family_counts = {}

    for case_id, repeat_rows in sorted(by_case.items()):
        families = {item["family"] for item in repeat_rows}
        expected_codes = {item["expected"] for item in repeat_rows}
        predictions = [item["predicted"] for item in repeat_rows]

        stable = (
            not any(item["method_disagreement"] for item in repeat_rows)
            and len(families) == 1
            and len(expected_codes) == 1
            and None not in expected_codes
            and all(code is not None for code in predictions)
            and len(set(predictions)) == 1
        )

        family = next(iter(families)) if len(families) == 1 else "inconsistent"
        expected = next(iter(expected_codes)) if len(expected_codes) == 1 else None
        predicted = predictions[0] if stable else None
        correct = (predicted == expected) if stable else None

        case_results.append({
            "case_id": case_id,
            "failure_family": family,
            "expected_primary_root_cause_code": expected,
            "predicted_primary_root_cause_code": predicted,
            "repeat_observations": len(repeat_rows),
            "scored": stable,
            "correct": correct,
        })

        counts = family_counts.setdefault(
            family,
            {"case_templates": 0, "scored": 0, "correct": 0},
        )
        counts["case_templates"] += 1
        if stable:
            counts["scored"] += 1
            counts["correct"] += int(correct)

    scored = [item for item in case_results if item["scored"]]
    correct_count = sum(item["correct"] for item in scored)

    for counts in family_counts.values():
        counts["accuracy"] = (
            counts["correct"] / counts["scored"] if counts["scored"] else None
        )

    return {
        "unit": "unique_case_template",
        "unique_case_templates": len(case_results),
        "case_repeat_observations": len(observations),
        "method_rows_collapsed": max(0, len(rows) - len(observations)),
        "method_disagreement_case_repeat_units": method_disagreements,
        "scored_case_templates": len(scored),
        "correct_case_templates": correct_count,
        "unscored_case_templates": len(case_results) - len(scored),
        "accuracy": correct_count / len(scored) if scored else None,
        "by_failure_family": family_counts,
        "case_results": case_results,
        "interpretation": (
            "Each fixed case template is counted once. Method rows are collapsed "
            "because paired methods share the same incident diagnosis. Repeated "
            "executions are used to check prediction consistency, not to inflate "
            "the diagnosis sample size."
        ),
    }


def run_rule_only_smoke(cases, repeats, output_dir):
    """Run no-heal, retry, and deterministic gated repair without any LLM/API calls."""
    os.chdir(ROOT)
    output_dir.mkdir(parents=True, exist_ok=False)
    raw_path = output_dir / "rule_only_smoke.jsonl"
    summary_path = output_dir / "rule_only_smoke_summary.json"
    rows = []
    case_errors = 0
    started = perf_counter()

    from benchmarks import repeated_trials as historical_runner
    from healing.repair.repair_generator import RepairGenerator
    from healing.repair.repair_policy import enforce_repair_policy
    from healing.rca.rule_based_rca import RuleBasedRCA

    for repeat_index in range(repeats):
        for case_position, case in enumerate(cases, start=1):
            print(
                f"SMOKE CASE {case_position}/{len(cases)} | {case['case_id']} | "
                f"repeat={repeat_index + 1}/{repeats}",
                flush=True,
            )
            restore = install_runtime_overrides(case)
            case_rows = []
            try:
                initial = run_pipeline_attempt(case)
                incident = initial["incident"]
                if incident is None:
                    case_errors += 1
                    failure = {
                        "status": "case_execution_error",
                        "error": initial.get("error") or "No incident was captured.",
                    }
                    for method in ("no_healing", "retry_once", "rule_based_gated"):
                        case_rows.append({
                            "case_id": case["case_id"],
                            "incident_id": None,
                            "failure_type": case["failure_type"],
                            "detected_failure_type": None,
                            "failure_family_correct": False,
                            **_diagnosis_fields(case, None),
                            "method": method,
                            "candidate_id": None,
                            "candidate_action": None,
                            "result": failure,
                            "repeat_index": repeat_index,
                        })
                else:
                    rca = RuleBasedRCA().analyze(incident)
                    family_correct = incident.failure_type == case["ground_truth"]["expected_failure_family"]
                    case_rows.append({
                        "case_id": case["case_id"],
                        "incident_id": incident.incident_id,
                        "failure_type": case["failure_type"],
                        "detected_failure_type": incident.failure_type,
                        "failure_family_correct": family_correct,
                        **_diagnosis_fields(case, rca),
                        "method": "no_healing",
                        "candidate_id": None,
                        "candidate_action": None,
                        "result": {
                            "status": "recovered" if initial["pipeline_succeeded"] else "failed",
                            "method_duration_seconds": initial["elapsed_seconds"],
                        },
                        "repeat_index": repeat_index,
                    })

                    retry = run_pipeline_attempt(case)
                    case_rows.append({
                        "case_id": case["case_id"],
                        "incident_id": incident.incident_id,
                        "failure_type": case["failure_type"],
                        "detected_failure_type": incident.failure_type,
                        "failure_family_correct": family_correct,
                        **_diagnosis_fields(case, rca),
                        "method": "retry_once",
                        "candidate_id": None,
                        "candidate_action": None,
                        "result": {
                            "status": "recovered" if retry["pipeline_succeeded"] else "failed",
                            "method_duration_seconds": initial["elapsed_seconds"] + retry["elapsed_seconds"],
                        },
                        "repeat_index": repeat_index,
                    })

                    plan_started = perf_counter()
                    try:
                        candidate = enforce_repair_policy(
                            RepairGenerator().generate(incident, rca).to_dict()
                        )
                        planning_seconds = round(perf_counter() - plan_started, 6)
                        result = historical_runner.run_gated(candidate, incident)
                    except Exception as exc:
                        candidate = None
                        planning_seconds = round(perf_counter() - plan_started, 6)
                        result = {
                            "status": "candidate_planning_failed",
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    case_rows.append(_record_method_row(
                        case, incident, repeat_index, "rule_based_gated", result,
                        candidate=candidate, rca=rca, rule_planning_seconds=planning_seconds,
                    ))

            except Exception as exc:
                case_errors += 1
                print(f"SMOKE CASE ERROR | {case['case_id']} | {type(exc).__name__}: {exc}", flush=True)
                seen = {row["method"] for row in case_rows}
                for method in ("no_healing", "retry_once", "rule_based_gated"):
                    if method not in seen:
                        case_rows.append({
                            "case_id": case["case_id"],
                            "incident_id": None,
                            "failure_type": case["failure_type"],
                            "detected_failure_type": None,
                            "failure_family_correct": False,
                            **_diagnosis_fields(case, None),
                            "method": method,
                            "candidate_id": None,
                            "candidate_action": None,
                            "result": {
                                "status": "case_execution_error",
                                "error": f"{type(exc).__name__}: {exc}",
                            },
                            "repeat_index": repeat_index,
                        })
            finally:
                restore()

            rows.extend(case_rows)
            for row in case_rows:
                _append_jsonl(raw_path, row)
            print(
                "SMOKE RESULT | " + case["case_id"] + " | " + ", ".join(
                    f"{row['method']}={row['result'].get('status')}" for row in case_rows
                ),
                flush=True,
            )

    summary = historical_runner.summarize(rows)
    summary["primary_rca_diagnosis"] = _diagnosis_summary(rows)
    summary["dataset"] = {
        "dataset_id": "recovery_challenge_v1",
        "dataset_sha256": sha256_file(FIXTURE_PATH),
        "requested_cases": len(cases),
        "requested_repeats": repeats,
        "project_authored": True,
        "independent_or_external": False,
    }
    summary["run_metadata"] = {
        "run_status": "completed" if not case_errors and len(rows) == len(cases) * repeats * 3 else "incomplete",
        "case_errors": case_errors,
        "planned_case_executions": len(cases) * repeats,
        "written_method_rows": len(rows),
        "expected_method_rows": len(cases) * repeats * 3,
        "elapsed_seconds": round(perf_counter() - started, 3),
        "raw_results": raw_path.name,
    }
    summary["interpretation_limits"] = [
        "Offline smoke run includes no_healing, retry_once, and deterministic rule-based gated repair only; it is not the full five-arm comparison.",
        "The ten compound cases are project-authored fixed templates, not independent or external incident samples.",
        "The run checks integration behavior and does not establish broad generalization or production reliability.",
    ]
    historical_runner._write_json(summary_path, summary)
    print(json.dumps({
        "run_status": summary["run_metadata"]["run_status"],
        "methods": summary.get("methods", {}),
        "run_metadata": summary["run_metadata"],
        "summary_path": str(summary_path),
        "note": "No LLM/API requests were sent.",
    }, indent=2, default=str))
    return 0 if summary["run_metadata"]["run_status"] == "completed" else 1

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=1, help="Execution repeats per fixed challenge template.")
    parser.add_argument("--case-ids", nargs="+", default=None, help="Optional explicit case subset for a pilot run.")
    parser.add_argument("--output-dir", type=Path, default=None, help="Run-specific output directory; existing outputs are never overwritten.")
    parser.add_argument("--max-rate-limit-attempts", type=int, default=4)
    parser.add_argument("--max-rate-limit-wait-seconds", type=float, default=30.0)
    parser.add_argument("--preflight-only", action="store_true", help="Check model/SDK/capture configuration without issuing an API request.")
    parser.add_argument("--rule-only-smoke", action="store_true", help="Run no-heal, retry, and deterministic gated repair only; no API configuration or LLM calls are needed.")
    args = parser.parse_args(argv)
    if args.repeats < 1 or args.max_rate_limit_attempts < 1 or args.max_rate_limit_wait_seconds < 0:
        parser.error("repeats and rate-limit attempts must be positive; wait seconds cannot be negative.")

    os.chdir(ROOT)
    load_dotenv(ROOT / ".env", override=False)
    cases = load_cases()
    if args.case_ids:
        requested = set(args.case_ids)
        unknown = sorted(requested - {case["case_id"] for case in cases})
        if unknown:
            parser.error("Unknown case IDs: " + ", ".join(unknown))
        cases = [case for case in cases if case["case_id"] in requested]
    if not cases:
        parser.error("No cases selected.")

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
    output_dir = args.output_dir or (RESULT_DIR / run_id)
    if not output_dir.is_absolute():
        output_dir = ROOT / output_dir
    if args.rule_only_smoke:
        return run_rule_only_smoke(cases, args.repeats, output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_path = output_dir / f"recovery_challenge_{run_id}.jsonl"
    summary_path = output_dir / f"recovery_challenge_summary_{run_id}.json"
    manifest_path = output_dir / f"recovery_challenge_manifest_{run_id}.json"
    candidate_path = output_dir / f"llm_candidates_{run_id}.jsonl"

    # Protect captured prompts and model responses. No API key is printed or copied.
    capture_path = output_dir / f"llm_capture_{run_id}.jsonl"
    os.environ["SHMLP_LLM_IO_LOG_PATH"] = str(capture_path)
    from benchmarks import repeated_trials as historical_runner
    capture_path = historical_runner._prepare_capture_path()
    manifest = historical_runner.write_manifest(manifest_path, root=ROOT)
    manifest["benchmark_settings"] = {
        "runner": "benchmarks.recovery_challenge_v1",
        "dataset_id": "recovery_challenge_v1",
        "dataset_sha256": sha256_file(FIXTURE_PATH),
        "challenge_runner_sha256": sha256_file(Path(__file__)),
        "scenario_templates": len(cases),
        "selected_case_ids": [case["case_id"] for case in cases],
        "repeats_requested": args.repeats,
        "planned_case_executions": len(cases) * args.repeats,
        "planned_method_rows": len(cases) * args.repeats * 5,
        "methods": ["no_healing", "retry_once", "rule_based_gated", "llm_direct_isolated", "llm_validated"],
        "llm_ground_truth_redacted_from_prompt": True,
        "capture_file": capture_path.name,
    }
    historical_runner._write_json(manifest_path, manifest)
    if manifest.get("status") != "ready_to_attempt_live_run" or not manifest.get("llm_io_capture_enabled"):
        print(json.dumps({"status": "preflight_failed", "missing_items": manifest.get("missing_items", []), "manifest": str(manifest_path)}, indent=2))
        return 2
    if args.preflight_only:
        print(json.dumps({"status": "preflight_passed", "api_requests_sent": 0, "model_identifier": manifest.get("model_identifier"), "scenario_count": len(cases), "scenario_sha256": manifest["benchmark_settings"]["dataset_sha256"], "manifest": str(manifest_path), "capture": str(capture_path)}, indent=2))
        return 0

    raw_path.touch(exist_ok=False)
    candidate_path.touch(exist_ok=False)
    rows: list[dict[str, Any]] = []
    started_run = perf_counter()
    stop_reason = None
    case_errors = 0
    from healing.repair.repair_generator import RepairGenerator
    from healing.repair.repair_policy import enforce_repair_policy
    from healing.rca.rule_based_rca import RuleBasedRCA
    from benchmarks.experiment_runtime import ProviderQuotaExhausted, ProviderRateLimitDeferred, safe_error_summary

    for repeat_index in range(args.repeats):
        for case_position, case in enumerate(cases, start=1):
            print(f"CASE {case_position}/{len(cases)} | {case['case_id']} | repeat={repeat_index + 1}/{args.repeats}", flush=True)
            restore = install_runtime_overrides(case)
            case_row_start = len(rows)
            try:
                initial = run_pipeline_attempt(case)
                incident = initial["incident"]
                if incident is None:
                    case_errors += 1
                    print(f"CASE ERROR | no incident created | {initial['error']}", flush=True)
                    continue

                rca = RuleBasedRCA().analyze(incident)
                expected_family = case["ground_truth"]["expected_failure_family"]
                family_correct = incident.failure_type == expected_family

                # The first failed execution is the no-healing baseline.
                rows.append({
                    "case_id": case["case_id"], "incident_id": incident.incident_id,
                    "failure_type": case["failure_type"], "detected_failure_type": incident.failure_type,
                    "failure_family_correct": family_correct, "method": "no_healing",
                    "candidate_id": None, "candidate_action": None,
                    **_diagnosis_fields(case, rca),
                    "result": {"status": "recovered" if initial["pipeline_succeeded"] else "failed", "attempts": [
                        {k: v for k, v in initial.items() if k != "incident"}
                    ], "method_duration_seconds": initial["elapsed_seconds"]},
                    "repeat_index": repeat_index,
                })

                # A retry repeats the same persistent fault without changing data/config.
                retry = run_pipeline_attempt(case)
                rows.append({
                    "case_id": case["case_id"], "incident_id": incident.incident_id,
                    "failure_type": case["failure_type"], "detected_failure_type": incident.failure_type,
                    "failure_family_correct": family_correct, "method": "retry_once",
                    "candidate_id": None, "candidate_action": None,
                    **_diagnosis_fields(case, rca),
                    "result": {"status": "recovered" if retry["pipeline_succeeded"] else "failed", "attempts": [
                        {k: v for k, v in initial.items() if k != "incident"},
                        {k: v for k, v in retry.items() if k != "incident"},
                    ], "method_duration_seconds": initial["elapsed_seconds"] + retry["elapsed_seconds"]},
                    "repeat_index": repeat_index,
                })

                # Deterministic candidate and policy-gated validation/recovery.
                rule_plan_started = perf_counter()
                try:
                    rule_candidate = enforce_repair_policy(RepairGenerator().generate(incident, rca).to_dict())
                    rule_planning_seconds = round(perf_counter() - rule_plan_started, 6)
                    rule_result = historical_runner.run_gated(rule_candidate, incident)
                except Exception as exc:
                    rule_candidate = None
                    rule_planning_seconds = round(perf_counter() - rule_plan_started, 6)
                    rule_result = {"status": "candidate_planning_failed", "error": safe_error_summary(exc)}
                rows.append(_record_method_row(case, incident, repeat_index, "rule_based_gated", rule_result, rule_candidate, rca=rca, rule_planning_seconds=rule_planning_seconds))

                llm_started = perf_counter()
                llm_candidate = None
                llm_error = None
                try:
                    llm_candidate = _candidate_generation(
                        incident, rca,
                        max_attempts=args.max_rate_limit_attempts,
                        max_wait=args.max_rate_limit_wait_seconds,
                    )
                    _append_jsonl(candidate_path, llm_candidate)
                except ProviderQuotaExhausted as exc:
                    llm_error = safe_error_summary(exc)
                    stop_reason = "provider_quota_exhausted"
                except ProviderRateLimitDeferred as exc:
                    llm_error = safe_error_summary(exc)
                    stop_reason = "provider_rate_limit_deferred"
                except Exception as exc:
                    llm_error = safe_error_summary(exc)
                llm_seconds = round(perf_counter() - llm_started, 6)

                if llm_candidate is None:
                    failed_result = {
                        "status": "candidate_generation_failed",
                        "failure_kind": "provider_quota" if stop_reason else "candidate_generation",
                        "error": llm_error,
                        "method_duration_seconds": 0.0,
                    }
                    rows.append(_record_method_row(case, incident, repeat_index, "llm_direct_isolated", failed_result, rca=rca, llm_generation_seconds=llm_seconds))
                    rows.append(_record_method_row(case, incident, repeat_index, "llm_validated", failed_result, rca=rca, llm_generation_seconds=llm_seconds))
                else:
                    direct_result = historical_runner.run_direct(llm_candidate, incident)
                    gated_result = historical_runner.run_gated(llm_candidate, incident)
                    rows.append(_record_method_row(case, incident, repeat_index, "llm_direct_isolated", direct_result, llm_candidate, rca=rca, llm_generation_seconds=llm_seconds))
                    rows.append(_record_method_row(case, incident, repeat_index, "llm_validated", gated_result, llm_candidate, rca=rca, llm_generation_seconds=llm_seconds))

                print(
                    f"CASE COMPLETE | {case['case_id']} | detector={incident.failure_type} | "
                    f"rule={rule_result.get('status')} | llm={None if llm_candidate is None else llm_candidate.get('action')}",
                    flush=True,
                )
            except Exception as exc:
                case_errors += 1
                print(f"CASE ERROR | {case['case_id']} | {safe_error_summary(exc)}", flush=True)
            finally:
                try:
                    restore()
                finally:
                    _persist_case_rows(raw_path, rows, case_row_start)
            if stop_reason:
                break
        if stop_reason:
            break

    # Summaries use every saved method row, including failed candidate generation.
    summary = historical_runner.summarize(rows)
    summary["primary_rca_diagnosis"] = _diagnosis_summary(rows)
    summary["dataset"] = {
        "dataset_id": "recovery_challenge_v1",
        "dataset_sha256": sha256_file(FIXTURE_PATH),
        "requested_cases": len(cases),
        "requested_repeats": args.repeats,
        "project_authored": True,
        "independent_or_external": False,
    }
    summary["pairwise_case_cluster_analysis"] = pairwise_analysis(rows)
    summary["run_metadata"] = {
        "run_id": run_id,
        "run_status": "completed" if not stop_reason and not case_errors and len(rows) == len(cases) * args.repeats * 5 else "incomplete",
        "stop_reason": stop_reason,
        "planned_case_executions": len(cases) * args.repeats,
        "written_method_rows": len(rows),
        "expected_method_rows": len(cases) * args.repeats * 5,
        "case_errors": case_errors,
        "elapsed_seconds": round(perf_counter() - started_run, 3),
        "raw_results": raw_path.name,
        "candidate_file": candidate_path.name,
        "capture_file": capture_path.name,
        "manifest_file": manifest_path.name,
    }
    summary["interpretation_limits"] = [
        "The ten cases are project-authored compound variants in two existing supported failure families; they are harder combinations, not independent real-world fault samples.",
        "Repeats reuse the same deterministic fault mask/parameter values; resampling is clustered by case template and must not be described as independent-trial uncertainty.",
        "The direct isolated LLM arm omits the separate preflight validator but retains LLM-side structural validation, action policy, and bounded executor checks. It is not an unrestricted no-policy/no-safety arm.",
        "The LLM receives no ground-truth labels. Reference labels remain in the evaluator fixture and are used only for scoring.",
        "The challenge does not establish production reliability, broad generalization, or a causal safety guarantee.",
    ]
    capture_audit = historical_runner._audit_capture_log(capture_path)
    summary["run_metadata"]["capture_audit"] = capture_audit
    historical_runner._write_json(summary_path, summary)
    print(json.dumps({
        "run_status": summary["run_metadata"]["run_status"],
        "methods": summary.get("methods", {}),
        "pairwise_case_cluster_analysis": summary["pairwise_case_cluster_analysis"],
        "run_metadata": summary["run_metadata"],
        "summary_path": str(summary_path),
    }, indent=2, default=str))
    return 0 if summary["run_metadata"]["run_status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
