"""24-case matched execution study across three ML failure families.

Both arms receive the same LLMRepairGenerator candidate.
The only varied stage is the explicit enforce_repair_policy call.
The validator, recovery engine, executor, dataset and incident remain shared.

The provider is deterministic and offline. This is not live-LLM evidence.
"""

import copy
import hashlib
import json
import shutil
import tempfile
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

# Make repository packages importable during direct script execution.
import sys
ROOT_FOR_IMPORTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_FOR_IMPORTS))

import numpy as np
import yaml

import pipeline.runner as pipeline_runner
import healing.repair.llm_repair_generator as llm_module

from healing.incidents.incident_store import IncidentStore
from healing.rca.rule_based_rca import RuleBasedRCA
from healing.repair.llm_repair_generator import LLMRepairGenerator
from healing.repair.repair_policy import enforce_repair_policy
from healing.validation.repair_validator import RepairValidator
from healing.recovery.recovery_engine import RecoveryEngine


ROOT = Path(__file__).resolve().parents[1]
TRIALS = ROOT / "benchmarks/scenarios/trial_cases.yaml"
PIPELINE_CONFIG = ROOT / "configs/pipeline.yaml"
FAILURE_CONFIG = ROOT / "configs/failures.yaml"
SCHEMA = ROOT / "artifacts/schemas/base_schema.json"

FAMILIES = {
    "schema_change",
    "data_quality",
    "configuration_error",
}

LEAKAGE_PROBE = "PRIVATE_GROUND_TRUTH_MUST_NOT_REACH_PROVIDER"


@contextmanager
def working_directory(path):
    old = Path.cwd()
    import os
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_runtime(root):
    """Build a disposable runtime with the repository's current configs."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False)

    config = yaml.safe_load(PIPELINE_CONFIG.read_text(encoding="utf-8"))

    for directory in (
        "configs",
        "benchmarks/scenarios",
        "artifacts/models",
        "artifacts/schemas",
        "artifacts/metrics",
        "artifacts/logs",
        "artifacts/incidents",
    ):
        (root / directory).mkdir(parents=True, exist_ok=True)

    (root / "configs/pipeline.yaml").write_text(
        yaml.safe_dump(config, sort_keys=False),
        encoding="utf-8",
    )

    shutil.copy2(FAILURE_CONFIG, root / "configs/failures.yaml")
    shutil.copy2(SCHEMA, root / "artifacts/schemas/base_schema.json")
    shutil.copy2(TRIALS, root / "benchmarks/scenarios/trial_cases.yaml")


def load_cases():
    data = yaml.safe_load(TRIALS.read_text(encoding="utf-8"))
    cases = [
        case for case in data["cases"]
        if case["failure_type"] in FAMILIES
    ]

    counts = Counter(case["failure_type"] for case in cases)

    expected = {
        "schema_change": 8,
        "data_quality": 8,
        "configuration_error": 8,
    }

    if len(cases) != 24 or dict(counts) != expected:
        raise ValueError(
            f"Unexpected trial-case composition: {dict(counts)}"
        )

    return cases


def create_production_incident(case, case_root):
    """Use the real runner, detector, context builder and incident builder."""
    write_runtime(case_root)

    with working_directory(case_root):
        store = IncidentStore("artifacts/incidents/incidents.jsonl")

        pipeline_error = None
        try:
            pipeline_runner.run_pipeline(
                failure_type=case["failure_type"],
                case_id=case["case_id"],
                repeat_index=0,
                auto_heal=False,
            )
        except Exception as exc:
            # Injected pipeline failures are expected; retrieve their incidents.
            pipeline_error = exc

        matching = [
            incident for incident in store.get_all()
            if incident.context.get(
                "failure_injection", {}
            ).get("case_id") == case["case_id"]
        ]

    if not matching:
        detail = (
            f" Runner raised {type(pipeline_error).__name__}: {pipeline_error}"
            if pipeline_error is not None else ""
        )
        raise RuntimeError(
            f"{case['case_id']}: production runner produced no incident.{detail}"
        ) from pipeline_error

    incident = matching[-1]

    if incident.failure_type != case["failure_type"]:
        raise RuntimeError(
            f"{case['case_id']}: expected {case['failure_type']}, "
            f"detected {incident.failure_type}: {incident.error_message}"
        )

    return incident


def build_plan(incident, generator):
    """Produce a deterministic provider response from incident evidence."""
    family = incident.failure_type

    if family == "schema_change":
        missing, unexpected = generator._extract_schema_difference(
            incident.error_message
        )

        if len(missing) != 1 or len(unexpected) != 1:
            raise ValueError(
                f"Ambiguous schema evidence: missing={missing}, "
                f"unexpected={unexpected}"
            )

        action = "rename_column"
        parameters = {
            "column_mapping": {unexpected[0]: missing[0]},
            "semantic_equivalence_required": True,
        }
        rationale = "Restore the single expected column identified by the incident."
        evidence = [
            f"Missing column: {missing[0]}",
            f"Unexpected column: {unexpected[0]}",
        ]

    elif family == "data_quality":
        action = "impute_missing_values"
        parameters = {
            "column_scope": "columns_with_missing_values",
            "numeric_strategy": "median",
            "categorical_strategy": "most_frequent",
            "exclude_target_column": True,
        }
        rationale = "Apply the permitted missing-feature imputation strategy."
        evidence = [
            "The production incident arose during model training.",
            "The RCA identifies missing feature values.",
        ]

    elif family == "configuration_error":
        current = incident.pipeline_config or {}
        baseline = (
            incident.context.get("baseline_config", {})
            .get("model", {})
        )

        changes = [
            {
                "parameter": key,
                "observed_value": current[key],
                "proposed_value": baseline[key],
            }
            for key in current
            if key in baseline and current[key] != baseline[key]
        ]

        if not changes:
            raise ValueError(
                "No changed model parameter is bound to the healthy baseline."
            )

        action = "restore_configuration"
        parameters = {"changes": changes}
        rationale = "Restore failed parameters to the preserved healthy baseline."
        evidence = [
            f"Observed failed model configuration: {current}",
            f"Preserved healthy model configuration: {baseline}",
        ]

    else:
        raise ValueError(f"Unsupported family: {family}")

    return {
        "action": action,
        "parameters": parameters,
        "rationale": rationale,
        "evidence": evidence,
        "validation_checks": [
            "Validate the repair in an isolated workspace.",
            "Preserve unrelated data and configuration.",
            "Complete training and evaluation.",
            "Verify finite evaluation metrics.",
        ],
        "risks": [
            "A passing technical repair does not establish every upstream cause."
        ],
        "requires_human_approval": False,
    }


class MockCompletions:
    def __init__(self, plan):
        self.plan = plan
        self.calls = 0
        self.prompt_clean = False

    def create(self, **payload):
        self.calls += 1
        prompt = json.dumps(payload.get("messages", []))

        if LEAKAGE_PROBE in prompt:
            raise AssertionError("Ground-truth leakage detected.")

        self.prompt_clean = True

        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=json.dumps(self.plan))
                )
            ]
        )


def generate_candidate(incident, rca):
    generator = LLMRepairGenerator.__new__(LLMRepairGenerator)
    plan = build_plan(incident, generator)
    provider = MockCompletions(plan)

    generator.model = "deterministic-offline-provider"
    generator.client = SimpleNamespace(
        chat=SimpleNamespace(completions=provider)
    )

    # Probe that recursive ground-truth sanitization remains active.
    injection = incident.context.setdefault("failure_injection", {})
    ground_truth = injection.setdefault("ground_truth", {})
    ground_truth["leakage_probe"] = LEAKAGE_PROBE

    candidate = generator.generate(incident, rca).to_dict()

    if provider.calls != 1 or not provider.prompt_clean:
        raise AssertionError("Provider invocation or prompt-safety check failed.")

    if candidate.get("generator") != "llm":
        raise AssertionError("Candidate did not pass through the LLM generator.")

    if candidate.get("requires_human_approval") is not False:
        raise AssertionError("Unexpected review requirement in positive control.")

    return candidate, provider.calls


def run_arm(case_root, incident, candidate, policy_enabled):
    """Execute the exact candidate with common downstream controls."""
    write_runtime(case_root)

    # Keep in-memory incident state independent across arms.
    incident_for_arm = copy.deepcopy(incident)
    raw_candidate = copy.deepcopy(candidate)
    candidate_for_arm = (
        enforce_repair_policy(raw_candidate)
        if policy_enabled
        else raw_candidate
    )

    with working_directory(case_root):
        validator = RepairValidator()
        report = validator.validate(candidate_for_arm, incident_for_arm)

        result = {
            "policy_stage_applied": policy_enabled,
            "candidate_id": candidate_for_arm["candidate_id"],
            "validation_status": report.get("status"),
            "validation_reason": report.get("reason"),
            "validation_check_count": len(report.get("checks", [])),
            "failed_checks": [
                item.get("check")
                for item in report.get("checks", [])
                if not item.get("passed", False)
            ],
            "recovery_status": "not_attempted",
        }

        if report.get("status") != "passed":
            return result

        engine = RecoveryEngine()
        recovery = engine.recover(
            incident_for_arm,
            candidate_for_arm,
            report,
        )

        result["recovery_status"] = recovery.get("status")
        result["recovery_metrics"] = recovery.get("metrics")
        result["post_recovery_check"] = recovery.get("post_recovery_check")
        result["recovery_error"] = recovery.get("error")

        model_relative = recovery.get("model_path")
        metrics_relative = recovery.get("metrics_path")

        if model_relative:
            model_path = case_root / model_relative
            result["model_artifact_exists"] = model_path.is_file()
            if model_path.is_file():
                result["model_sha256"] = sha256(model_path)

        if metrics_relative:
            metrics_path = case_root / metrics_relative
            result["metrics_artifact_exists"] = metrics_path.is_file()
            if metrics_path.is_file():
                result["metrics_sha256"] = sha256(metrics_path)

        return result


def metrics_equal(left, right):
    a = left.get("recovery_metrics")
    b = right.get("recovery_metrics")

    if not isinstance(a, dict) or not isinstance(b, dict):
        return False

    return (
        set(a) == set(b)
        and all(
            np.isclose(a[key], b[key], rtol=1e-12, atol=1e-12)
            for key in a
        )
    )


def main():
    run_root = Path(tempfile.mkdtemp(
        prefix="shmlp-three-family-v2-"
    )).resolve()

    cases = load_cases()
    rows = []

    old_success = llm_module.capture_success
    old_failure = llm_module.capture_failure
    llm_module.capture_success = lambda *a, **k: None
    llm_module.capture_failure = lambda *a, **k: None

    try:
        for position, case in enumerate(cases, 1):
            case_id = case["case_id"]
            family = case["failure_type"]

            print(
                f"\nCASE {position}/24 | {case_id} | {family}",
                flush=True,
            )

            try:
                incident = create_production_incident(
                    case,
                    run_root / case_id / "incident_source",
                )

                rca = RuleBasedRCA().analyze(incident)
                candidate, provider_calls = generate_candidate(
                    incident,
                    rca,
                )

                if candidate["failure_type"] != family:
                    raise AssertionError("Candidate failure family mismatch.")

                if candidate.get("generator_requests_human_review") is not False:
                    raise AssertionError("Unexpected generator review request.")

                if candidate.get("policy_requires_human_approval") is not False:
                    raise AssertionError("Unexpected mandatory policy review.")

                gated = run_arm(
                    run_root / case_id / "policy_gate_enabled",
                    incident,
                    candidate,
                    True,
                )

                bypassed = run_arm(
                    run_root / case_id / "policy_gate_bypassed",
                    incident,
                    candidate,
                    False,
                )

                row = {
                    "case_id": case_id,
                    "failure_type": family,
                    "scenario_parameters": case["parameters"],
                    "production_incident_id": incident.incident_id,
                    "production_incident_error": incident.error_message,
                    "rca_root_cause_code": getattr(
                        rca, "root_cause_code", None
                    ),
                    "candidate_id": candidate["candidate_id"],
                    "candidate_action": candidate["action"],
                    "candidate_parameters": candidate["parameters"],
                    "candidate_generator": candidate["generator"],
                    "provider_calls": provider_calls,
                    "policy_gate_enabled": gated,
                    "policy_gate_bypassed": bypassed,
                    "metrics_identical": metrics_equal(gated, bypassed),
                    "both_arms_recovered": (
                        gated["recovery_status"] == "recovered"
                        and bypassed["recovery_status"] == "recovered"
                    ),
                    "rollback_implemented": False,
                    "rollback_evaluated": False,
                }

                rows.append(row)

                print(json.dumps({
                    "case_id": case_id,
                    "candidate_id": candidate["candidate_id"],
                    "action": candidate["action"],
                    "gated": gated["recovery_status"],
                    "bypassed": bypassed["recovery_status"],
                    "metrics_identical": row["metrics_identical"],
                }), flush=True)

            except Exception as exc:
                rows.append({
                    "case_id": case_id,
                    "failure_type": family,
                    "experiment_error": f"{type(exc).__name__}: {exc}",
                })
                print(
                    f"CASE ERROR | {case_id} | "
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )

    finally:
        llm_module.capture_success = old_success
        llm_module.capture_failure = old_failure

    successful = [
        row for row in rows if "experiment_error" not in row
    ]

    family_summary = {}
    for family in sorted(FAMILIES):
        family_rows = [
            row for row in successful
            if row["failure_type"] == family
        ]
        family_summary[family] = {
            "cases": len(family_rows),
            "both_arms_recovered": sum(
                row["both_arms_recovered"] for row in family_rows
            ),
            "paired_metrics_identical": sum(
                row["metrics_identical"] for row in family_rows
            ),
        }

    all_recovered = (
        len(successful) == 24
        and all(row["both_arms_recovered"] for row in successful)
    )
    all_metrics_identical = (
        len(successful) == 24
        and all(row["metrics_identical"] for row in successful)
    )

    sources = [
        TRIALS,
        PIPELINE_CONFIG,
        FAILURE_CONFIG,
        SCHEMA,
        ROOT / "healing/repair/llm_repair_generator.py",
        ROOT / "healing/repair/repair_policy.py",
        ROOT / "healing/validation/repair_validator.py",
        ROOT / "healing/recovery/recovery_engine.py",
        ROOT / "healing/recovery/repair_executor.py",
        Path(__file__).resolve(),
    ]

    summary = {
        "schema": "three-family-matched-execution-v2",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "run_status": (
            "completed"
            if len(rows) == 24 and all_recovered and all_metrics_identical
            else "incomplete"
        ),
        "experiment": (
            "Paired comparison of explicit system policy enforcement "
            "enabled versus bypassed, with the same candidate and downstream "
            "validator, recovery engine and executor."
        ),
        "provider": "deterministic_mock",
        "live_llm_used": False,
        "candidate_generator": "LLMRepairGenerator.generate",
        "incident_source": "production pipeline runner and incident builder",
        "dataset": "scikit-learn breast cancer",
        "trial_case_count": len(cases),
        "completed_case_count": len(successful),
        "failed_case_count": len(rows) - len(successful),
        "family_summary": family_summary,
        "all_48_recovery_attempts_successful": all_recovered,
        "all_24_paired_metric_sets_identical": all_metrics_identical,
        "rollback_implemented": False,
        "rollback_evaluated": False,
        "interpretation_limits": [
            "The 24 cases are project-authored fixed templates from one dataset.",
            "The provider is deterministic and does not establish live-LLM performance.",
            "LLMRepairGenerator performs structural and action-specific checks before the explicit policy stage.",
            "This comparison isolates the additional enforce_repair_policy call, not every policy-related check in the generator.",
            "The downstream validator and bounded executor remain active in both arms.",
            "Rollback is not implemented or evaluated.",
            "This is an integration study, not a statistically powered or externally validated benchmark.",
        ],
        "source_sha256": {
            str(path.relative_to(ROOT)): sha256(path)
            for path in sources
        },
        "temporary_artifact_root": str(run_root),
        "results": rows,
    }

    result_dir = ROOT / "benchmarks/results"
    result_dir.mkdir(parents=True, exist_ok=True)

    run_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    output = result_dir / (
        f"three_family_matched_execution_v2_{run_stamp}.json"
    )

    if output.exists():
        raise FileExistsError(
            f"Refusing to overwrite existing result: {output}"
        )

    output.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print("\n========== 24-CASE EXPERIMENT SUMMARY ==========")
    print(json.dumps({
        "run_status": summary["run_status"],
        "completed_cases": summary["completed_case_count"],
        "failed_cases": summary["failed_case_count"],
        "family_summary": family_summary,
        "all_48_recovery_attempts_successful": all_recovered,
        "all_24_paired_metric_sets_identical": all_metrics_identical,
        "rollback_evaluated": False,
        "output": str(output),
        "output_sha256": sha256(output),
        "temporary_artifact_root": str(run_root),
    }, indent=2))

    if summary["run_status"] != "completed":
        raise RuntimeError(
            "The 24-case experiment was incomplete. "
            "Inspect the saved JSON before proceeding."
        )

    print("\nPASS: all 24 paired cases completed successfully.")


if __name__ == "__main__":
    main()
