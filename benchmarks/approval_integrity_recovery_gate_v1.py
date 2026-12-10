import hashlib
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import sys

# Ensure project packages are importable when this script is run by path.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from healing.approval.approval_store import ApprovalStore
import healing.recovery.recovery_engine as recovery_module
from healing.recovery.recovery_engine import RecoveryEngine


ROOT = Path(__file__).resolve().parents[1]
RESULT_PATH = ROOT / "benchmarks/results/approval_integrity_recovery_gate_v1.json"
SCRIPT_PATH = Path(__file__).resolve()
REVISION = "test-source-revision-v1"


class StopBeforeRecovery(Exception):
    """Test sentinel raised before data loading or repair execution."""


def make_candidate(candidate_id, **overrides):
    candidate = {
        "candidate_id": candidate_id,
        "incident_id": "INC-" + candidate_id,
        "failure_type": "schema_change",
        "action": "rename_column",
        "target": "input_schema",
        "parameters": {
            "old_name": "mean_radius",
            "new_name": "mean radius",
        },
        "rationale": "Restore expected schema.",
        "evidence": ["Schema mismatch detected."],
        "validation_checks": [],
        "risks": [],
        "generator_requests_human_review": True,
        "policy_requires_human_approval": False,
        "requires_human_approval": True,
        "status": "proposed",
        "generator": "llm",
    }
    candidate.update(overrides)
    return candidate


def make_incident(candidate_id):
    return SimpleNamespace(
        incident_id="INC-" + candidate_id,
        failure_type="schema_change",
        context={},
    )


def make_report(candidate_id):
    return {
        "candidate_id": candidate_id,
        "incident_id": "INC-" + candidate_id,
        "failure_type": "schema_change",
        "status": "passed",
    }


def setup_approved_store(directory, candidate):
    directory.mkdir(parents=True, exist_ok=True)
    store = ApprovalStore(directory / "approvals.jsonl")

    request = store.create_request(
        candidate,
        REVISION,
        incident={"incident_id": candidate["incident_id"]},
        validation_report=make_report(candidate["candidate_id"]),
    )

    store.approve_request(
        request["approval_id"],
        candidate,
        REVISION,
        reviewer="simulated-reviewer",
        reason="Controlled benchmark approval",
    )
    return store, request["approval_id"]


def consumed_count(store):
    return sum(
        event["event_type"] == "consumed"
        for event in store.read_events()
    )


def run_recovery(candidate, approval_id, store, revision=REVISION):
    engine = RecoveryEngine.__new__(RecoveryEngine)
    engine.approval_store = store
    engine.source_revision_provider = lambda: revision

    original_load_data = recovery_module.load_data

    def stop_before_data_loading():
        raise StopBeforeRecovery(
            "Intercepted after approval verification and before data loading."
        )

    recovery_module.load_data = stop_before_data_loading
    try:
        return engine.recover(
            make_incident(candidate["candidate_id"]),
            candidate,
            make_report(candidate["candidate_id"]),
            approval_id=approval_id,
        )
    finally:
        recovery_module.load_data = original_load_data


def check(name, observed, expected, details):
    passed = observed == expected
    return {
        "name": name,
        "passed": passed,
        "expected": expected,
        "observed": observed,
        "details": details,
    }


def main():
    cases = []

    with tempfile.TemporaryDirectory(prefix="approval_integrity_v1_") as tmp:
        root = Path(tmp)

        # 1. Valid approval is consumed once.
        candidate = make_candidate("TEST-VALID")
        store, approval_id = setup_approved_store(root / "valid", candidate)
        result = run_recovery(candidate, approval_id, store)
        count = consumed_count(store)
        cases.append(check(
            "valid_approval_consumed_once",
            result.get("approval_consumed") is True and count == 1,
            True,
            {
                "recovery_result": result,
                "consumed_events": count,
                "note": "StopBeforeRecovery is an intentional harness stop.",
            },
        ))

        # 2. Candidate payload tampering is rejected.
        candidate = make_candidate("TEST-TAMPER")
        store, approval_id = setup_approved_store(root / "tamper", candidate)
        candidate["rationale"] = "Tampered after approval."
        result = run_recovery(candidate, approval_id, store)
        count = consumed_count(store)
        cases.append(check(
            "candidate_payload_tampering_rejected",
            result.get("status") == "blocked"
            and result.get("approval_error_type") == "ValueError"
            and count == 0,
            True,
            {"recovery_result": result, "consumed_events": count},
        ))

        # 3. Source revision mismatch is rejected.
        candidate = make_candidate("TEST-REVISION")
        store, approval_id = setup_approved_store(root / "revision", candidate)
        result = run_recovery(
            candidate, approval_id, store, revision="different-source-revision"
        )
        count = consumed_count(store)
        cases.append(check(
            "source_revision_mismatch_rejected",
            result.get("status") == "blocked"
            and result.get("approval_error_type") == "ValueError"
            and count == 0,
            True,
            {"recovery_result": result, "consumed_events": count},
        ))

        # 4. Missing approval ID cannot authorize recovery.
        candidate = make_candidate("TEST-MISSING")
        store, _ = setup_approved_store(root / "missing", candidate)
        result = run_recovery(candidate, None, store)
        count = consumed_count(store)
        cases.append(check(
            "missing_approval_requires_review",
            result.get("status") == "needs_human_approval" and count == 0,
            True,
            {"recovery_result": result, "consumed_events": count},
        ))

        # 5. A consumed approval cannot be replayed.
        candidate = make_candidate("TEST-REPLAY")
        store, approval_id = setup_approved_store(root / "replay", candidate)
        first = run_recovery(candidate, approval_id, store)
        second = run_recovery(candidate, approval_id, store)
        count = consumed_count(store)
        cases.append(check(
            "approval_replay_rejected",
            first.get("approval_consumed") is True
            and second.get("status") == "blocked"
            and second.get("approval_error_type") == "ValueError"
            and count == 1,
            True,
            {
                "first_attempt": first,
                "second_attempt": second,
                "consumed_events": count,
            },
        ))

        # 6. Forged effective review flag cannot bypass review.
        candidate = make_candidate(
            "TEST-FLAG-FORGE",
            requires_human_approval=False,
        )
        store, approval_id = setup_approved_store(root / "flag_forge", candidate)
        result = run_recovery(candidate, approval_id, store)
        count = consumed_count(store)
        cases.append(check(
            "forged_effective_review_flag_rejected",
            result.get("status") == "needs_human_approval" and count == 0,
            True,
            {"recovery_result": result, "consumed_events": count},
        ))

        # 7. Non-boolean review metadata is rejected.
        candidate = make_candidate(
            "TEST-NONBOOL",
            generator_requests_human_review="true",
        )
        store, approval_id = setup_approved_store(root / "nonbool", candidate)
        result = run_recovery(candidate, approval_id, store)
        count = consumed_count(store)
        cases.append(check(
            "non_boolean_review_metadata_rejected",
            result.get("status") == "blocked" and count == 0,
            True,
            {"recovery_result": result, "consumed_events": count},
        ))

    passed = sum(case["passed"] for case in cases)
    report = {
        "benchmark": "approval_integrity_recovery_gate_v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "scope": {
            "approval_store": "Actual ApprovalStore API",
            "recovery_path": "Actual RecoveryEngine.recover approval-verification path",
            "execution_interception": (
                "Data loading intercepted immediately after approval verification; "
                "no model training, repair execution, or recovery artifact writes."
            ),
            "reviewer": "Simulated reviewer label; not an authenticated human study.",
            "ledger": "Temporary isolated ledgers, removed after the run.",
        },
        "summary": {
            "cases": len(cases),
            "passed": passed,
            "failed": len(cases) - passed,
            "all_passed": passed == len(cases),
        },
        "cases": cases,
    }

    RESULT_PATH.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    result_hash = hashlib.sha256(RESULT_PATH.read_bytes()).hexdigest()
    script_hash = hashlib.sha256(SCRIPT_PATH.read_bytes()).hexdigest()

    (RESULT_PATH.with_suffix(".json.sha256")).write_text(
        f"{result_hash}  {RESULT_PATH.name}\n",
        encoding="utf-8",
    )
    (SCRIPT_PATH.with_suffix(".py.sha256")).write_text(
        f"{script_hash}  {SCRIPT_PATH.name}\n",
        encoding="utf-8",
    )

    print(json.dumps(report["summary"], indent=2))
    print("RESULT:", RESULT_PATH)
    print("RESULT_SHA256:", result_hash)
    print("SCRIPT_SHA256:", script_hash)

    if not report["summary"]["all_passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
