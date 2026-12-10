from datetime import datetime, timezone

import pytest

from healing.approval.approval_store import ApprovalStore
from healing.approval.approval_workflow import ApprovalWorkflow
from healing.incidents.incident import Incident


def make_incident():
    return Incident(
        incident_id="INC-WORKFLOW-TEST",
        timestamp="2026-12-07T10:00:00+00:00",
        failure_type="data_quality",
        confidence=0.95,
        stage="preprocessing",
        exception_type="ValueError",
        error_message="Synthetic missing-value failure",
        severity="medium",
        pipeline_config={},
        context={
            "failure_injection": {
                "parameters": {},
            }
        },
    )


def make_candidate(incident):
    return {
        "candidate_id": "RC-WORKFLOW-TEST",
        "incident_id": incident.incident_id,
        "failure_type": "data_quality",
        "action": "impute_missing_values",
        "target": "input_data",
        "parameters": {
            "column_scope": "columns_with_missing_values",
            "numeric_strategy": "median",
            "categorical_strategy": "most_frequent",
            "exclude_target_column": True,
        },
        "rationale": "Synthetic workflow test.",
        "evidence": ["Synthetic missing-value evidence."],
        "validation_checks": ["Check missing-value removal."],
        "risks": ["Potential distribution distortion."],
        "requires_human_approval": True,
        "generator_requests_human_review": True,
        "policy_requires_human_approval": False,
        "status": "proposed",
        "generator": "llm",
    }


class FakeValidator:
    def __init__(self, status="passed"):
        self.status = status
        self.calls = 0

    def validate(self, candidate, incident):
        self.calls += 1
        return {
            "candidate_id": candidate["candidate_id"],
            "incident_id": incident.incident_id,
            "failure_type": incident.failure_type,
            "status": self.status,
        }


class FakeRecovery:
    def __init__(self):
        self.calls = []

    def recover(
        self,
        incident,
        candidate,
        validation_report,
        approval_id=None,
    ):
        self.calls.append({
            "incident": incident,
            "candidate": candidate,
            "report": validation_report,
            "approval_id": approval_id,
        })
        return {
            "status": "simulated_recovery",
            "approval_id": approval_id,
        }


def make_approved_workflow(
    tmp_path,
    *,
    validator=None,
    recovery=None,
    source_provider=None,
    failure_type="data_quality",
):
    incident = make_incident()

    candidate = make_candidate(incident)

    if failure_type == "dependency_error":
        incident.failure_type = "dependency_error"
        candidate.update({
            "failure_type": "dependency_error",
            "action": "verify_dependency",
            "target": "runtime_dependencies",
            "generator_requests_human_review": False,
            "policy_requires_human_approval": True,
            "requires_human_approval": True,
        })

    source = "test-source-revision"

    store = ApprovalStore(tmp_path / "approval-events.jsonl")

    request = store.create_request(
        candidate,
        source,
        incident=incident.to_dict(),
        validation_report={
            "candidate_id": candidate["candidate_id"],
            "incident_id": incident.incident_id,
            "failure_type": incident.failure_type,
            "status": "passed",
        },
        ttl_seconds=3600,
    )

    store.approve_request(
        request["approval_id"],
        candidate,
        source,
        "test-reviewer",
        "Approved the exact saved candidate.",
    )

    validator = validator or FakeValidator()
    recovery = recovery or FakeRecovery()
    source_provider = source_provider or (lambda: source)

    workflow = ApprovalWorkflow(
        store,
        validator=validator,
        recovery_engine=recovery,
        source_revision_provider=source_provider,
    )

    return workflow, store, request, incident, candidate, validator, recovery


def test_resume_revalidates_and_passes_exact_approval_to_recovery(tmp_path):
    (
        workflow,
        store,
        request,
        incident,
        candidate,
        validator,
        recovery,
    ) = make_approved_workflow(tmp_path)

    result = workflow.resume(request["approval_id"])

    assert result["status"] == "simulated_recovery"
    assert result["approval_id"] == request["approval_id"]
    assert validator.calls == 1
    assert len(recovery.calls) == 1
    assert recovery.calls[0]["approval_id"] == request["approval_id"]
    assert recovery.calls[0]["candidate"] == candidate
    assert recovery.calls[0]["incident"].incident_id == incident.incident_id


def test_pending_request_cannot_resume(tmp_path):
    incident = make_incident()
    candidate = make_candidate(incident)
    store = ApprovalStore(tmp_path / "pending.jsonl")

    request = store.create_request(
        candidate,
        "test-source-revision",
        incident=incident.to_dict(),
    )

    validator = FakeValidator()
    recovery = FakeRecovery()

    workflow = ApprovalWorkflow(
        store,
        validator=validator,
        recovery_engine=recovery,
        source_revision_provider=lambda: "test-source-revision",
    )

    with pytest.raises(ValueError, match="must be approved"):
        workflow.resume(request["approval_id"])

    assert validator.calls == 0
    assert recovery.calls == []


def test_stale_source_is_refused_before_validation(tmp_path):
    (
        workflow,
        store,
        request,
        incident,
        candidate,
        validator,
        recovery,
    ) = make_approved_workflow(
        tmp_path,
        source_provider=lambda: "different-source",
    )

    with pytest.raises(ValueError, match="Source revision changed"):
        workflow.resume(request["approval_id"])

    assert validator.calls == 0
    assert recovery.calls == []


@pytest.mark.parametrize("status", ["failed", "rejected", "needs_human_approval"])
def test_fresh_validation_failure_does_not_consume_or_recover(tmp_path, status):
    validator = FakeValidator(status)
    recovery = FakeRecovery()

    (
        workflow,
        store,
        request,
        incident,
        candidate,
        validator,
        recovery,
    ) = make_approved_workflow(
        tmp_path,
        validator=validator,
        recovery=recovery,
    )

    result = workflow.resume(request["approval_id"])

    assert result["approval_consumed"] is False
    assert recovery.calls == []
    assert store.get_request(request["approval_id"])["status"] == "approved"


def test_mandatory_dependency_policy_cannot_be_released(tmp_path):
    (
        workflow,
        store,
        request,
        incident,
        candidate,
        validator,
        recovery,
    ) = make_approved_workflow(
        tmp_path,
        failure_type="dependency_error",
    )

    with pytest.raises(ValueError, match="not eligible"):
        workflow.resume(request["approval_id"])

    assert validator.calls == 0
    assert recovery.calls == []
    assert store.get_request(request["approval_id"])["status"] == "approved"


def test_source_change_during_validation_refuses_recovery(tmp_path):
    revisions = iter([
        "test-source-revision",
        "changed-during-validation",
    ])
    validator = FakeValidator()
    recovery = FakeRecovery()

    (
        workflow,
        store,
        request,
        incident,
        candidate,
        validator,
        recovery,
    ) = make_approved_workflow(
        tmp_path,
        validator=validator,
        recovery=recovery,
        source_provider=lambda: next(revisions),
    )

    with pytest.raises(ValueError, match="changed during fresh validation"):
        workflow.resume(request["approval_id"])

    assert validator.calls == 1
    assert recovery.calls == []
    assert store.get_request(request["approval_id"])["status"] == "approved"


def test_missing_incident_snapshot_is_refused(tmp_path):
    incident = make_incident()
    candidate = make_candidate(incident)
    store = ApprovalStore(tmp_path / "missing-incident.jsonl")

    request = store.create_request(
        candidate,
        "test-source-revision",
        incident=None,
    )
    store.approve_request(
        request["approval_id"],
        candidate,
        "test-source-revision",
        "reviewer",
        "Approved candidate without incident snapshot.",
    )

    validator = FakeValidator()
    recovery = FakeRecovery()

    workflow = ApprovalWorkflow(
        store,
        validator=validator,
        recovery_engine=recovery,
        source_revision_provider=lambda: "test-source-revision",
    )

    with pytest.raises(ValueError, match="incident snapshot"):
        workflow.resume(request["approval_id"])

    assert validator.calls == 0
    assert recovery.calls == []


def test_non_approved_status_cannot_be_resumed(tmp_path):
    incident = make_incident()
    candidate = make_candidate(incident)
    store = ApprovalStore(tmp_path / "rejected.jsonl")

    request = store.create_request(
        candidate,
        "test-source-revision",
        incident=incident.to_dict(),
    )
    store.reject_request(
        request["approval_id"],
        candidate,
        "test-source-revision",
        "reviewer",
        "Rejected.",
    )

    workflow = ApprovalWorkflow(
        store,
        validator=FakeValidator(),
        recovery_engine=FakeRecovery(),
        source_revision_provider=lambda: "test-source-revision",
    )

    with pytest.raises(ValueError, match="must be approved"):
        workflow.resume(request["approval_id"])
