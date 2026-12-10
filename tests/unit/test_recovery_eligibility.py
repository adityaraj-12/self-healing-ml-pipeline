from types import SimpleNamespace

import pytest

from healing.recovery.recovery_engine import RecoveryEngine


def make_inputs():
    incident = SimpleNamespace(
        incident_id="INC-POLICY-TEST",
        failure_type="data_quality",
    )

    candidate = {
        "candidate_id": "RC-POLICY-TEST",
        "incident_id": incident.incident_id,
        "failure_type": incident.failure_type,
        "requires_human_approval": False,
    }

    report = {
        "candidate_id": candidate["candidate_id"],
        "incident_id": incident.incident_id,
        "failure_type": incident.failure_type,
        "status": "passed",
    }

    # The method under test must not need initialized recovery components.
    engine = RecoveryEngine.__new__(RecoveryEngine)
    return engine, incident, candidate, report


def test_matching_validated_candidate_is_eligible_without_recovery_side_effects():
    engine, incident, candidate, report = make_inputs()

    decision = engine.assess_recovery_eligibility(
        incident, candidate, report
    )

    assert decision["eligible"] is True
    assert decision["status"] == "eligible"


@pytest.mark.parametrize(
    "mutation, expected_status",
    [
        ("candidate_incident_id", "blocked"),
        ("candidate_failure_type", "blocked"),
        ("report_candidate_id", "blocked"),
        ("report_incident_id", "blocked"),
        ("report_failure_type", "blocked"),
        ("candidate_approval", "needs_human_approval"),
        ("generator_review_signal", "needs_human_approval"),
        ("policy_review_signal", "needs_human_approval"),
        ("dependency_false_approval", "needs_human_approval"),
        ("validator_review", "needs_human_approval"),
        ("validator_failed", "blocked"),
    ],
)
def test_recovery_eligibility_preserves_existing_safety_decisions(
    mutation, expected_status
):
    engine, incident, candidate, report = make_inputs()

    if mutation == "candidate_incident_id":
        candidate["incident_id"] = "INC-OTHER"
    elif mutation == "candidate_failure_type":
        candidate["failure_type"] = "schema_change"
        report["failure_type"] = "schema_change"
    elif mutation == "report_candidate_id":
        report["candidate_id"] = "RC-OTHER"
    elif mutation == "report_incident_id":
        report["incident_id"] = "INC-OTHER"
    elif mutation == "report_failure_type":
        report["failure_type"] = "schema_change"
    elif mutation == "candidate_approval":
        candidate["requires_human_approval"] = True
    elif mutation == "generator_review_signal":
        candidate["requires_human_approval"] = False
        candidate["generator_requests_human_review"] = True
    elif mutation == "policy_review_signal":
        candidate["requires_human_approval"] = False
        candidate["policy_requires_human_approval"] = True
    elif mutation == "dependency_false_approval":
        incident.failure_type = "dependency_error"
        candidate["failure_type"] = "dependency_error"
        candidate["requires_human_approval"] = False
        report["failure_type"] = "dependency_error"
    elif mutation == "validator_review":
        report["status"] = "needs_human_approval"
    elif mutation == "validator_failed":
        report["status"] = "failed"

    decision = engine.assess_recovery_eligibility(
        incident, candidate, report
    )

    assert decision["eligible"] is False
    assert decision["status"] == expected_status


def make_approved_recovery(tmp_path):
    from healing.approval.approval_store import ApprovalStore

    engine, incident, candidate, report = make_inputs()

    candidate["generator_requests_human_review"] = True
    candidate["policy_requires_human_approval"] = False
    candidate["requires_human_approval"] = True

    report["status"] = "passed"

    source = "test-source-revision"
    store = ApprovalStore(tmp_path / "approval-events.jsonl")

    request = store.create_request(
        candidate,
        source,
        incident={"incident_id": incident.incident_id},
        validation_report=report,
    )
    store.approve_request(
        request["approval_id"],
        candidate,
        source,
        "test-reviewer",
        "Approved exact test candidate.",
    )

    engine.approval_store = store
    engine.source_revision_provider = lambda: source

    return engine, incident, candidate, report, store, request, source


def test_recovery_consumes_matching_approval_once(
    tmp_path, monkeypatch
):
    import healing.recovery.recovery_engine as recovery_module

    engine, incident, candidate, report, store, request, source = (
        make_approved_recovery(tmp_path)
    )

    calls = []

    def stop_before_pipeline():
        calls.append("load_data")
        raise RuntimeError("Synthetic stop after approval consumption.")

    monkeypatch.setattr(
        recovery_module,
        "load_data",
        stop_before_pipeline,
    )

    first = engine.recover(
        incident,
        candidate,
        report,
        approval_id=request["approval_id"],
    )

    assert first["status"] == "failed"
    assert first["approval_consumed"] is True
    assert store.get_request(request["approval_id"])["status"] == "consumed"

    second = engine.recover(
        incident,
        candidate,
        report,
        approval_id=request["approval_id"],
    )

    assert second["status"] == "blocked"
    assert "consumed" in second["approval_error"]
    assert calls == ["load_data"]


def test_recovery_without_approval_does_not_execute(tmp_path, monkeypatch):
    import healing.recovery.recovery_engine as recovery_module

    engine, incident, candidate, report, store, request, source = (
        make_approved_recovery(tmp_path)
    )

    calls = []
    monkeypatch.setattr(
        recovery_module,
        "load_data",
        lambda: calls.append("load_data"),
    )

    result = engine.recover(incident, candidate, report)

    assert result["status"] == "needs_human_approval"
    assert calls == []
    assert store.get_request(request["approval_id"])["status"] == "approved"


def test_tampered_candidate_cannot_consume_approval(
    tmp_path, monkeypatch
):
    import healing.recovery.recovery_engine as recovery_module

    engine, incident, candidate, report, store, request, source = (
        make_approved_recovery(tmp_path)
    )

    candidate["parameters"] = {"numeric_strategy": "mean"}

    calls = []
    monkeypatch.setattr(
        recovery_module,
        "load_data",
        lambda: calls.append("load_data"),
    )

    result = engine.recover(
        incident,
        candidate,
        report,
        approval_id=request["approval_id"],
    )

    assert result["status"] == "blocked"
    assert "payload" in result["approval_error"].lower()
    assert calls == []
    assert store.get_request(request["approval_id"])["status"] == "approved"


def test_changed_source_cannot_consume_approval(tmp_path, monkeypatch):
    import healing.recovery.recovery_engine as recovery_module

    engine, incident, candidate, report, store, request, source = (
        make_approved_recovery(tmp_path)
    )
    engine.source_revision_provider = lambda: "different-source-revision"

    calls = []
    monkeypatch.setattr(
        recovery_module,
        "load_data",
        lambda: calls.append("load_data"),
    )

    result = engine.recover(
        incident,
        candidate,
        report,
        approval_id=request["approval_id"],
    )

    assert result["status"] == "blocked"
    assert "Source revision" in result["approval_error"]
    assert calls == []
    assert store.get_request(request["approval_id"])["status"] == "approved"


def test_validator_failure_cannot_be_overridden_by_approval(
    tmp_path, monkeypatch
):
    import healing.recovery.recovery_engine as recovery_module

    engine, incident, candidate, report, store, request, source = (
        make_approved_recovery(tmp_path)
    )
    report["status"] = "failed"

    calls = []
    monkeypatch.setattr(
        recovery_module,
        "load_data",
        lambda: calls.append("load_data"),
    )

    result = engine.recover(
        incident,
        candidate,
        report,
        approval_id=request["approval_id"],
    )

    assert result["status"] == "blocked"
    assert calls == []
    assert store.get_request(request["approval_id"])["status"] == "approved"


def test_dependency_policy_cannot_be_overridden_by_approval(
    tmp_path, monkeypatch
):
    import healing.recovery.recovery_engine as recovery_module

    from healing.approval.approval_store import ApprovalStore

    engine, incident, candidate, report = make_inputs()

    incident.failure_type = "dependency_error"
    candidate.update({
        "failure_type": "dependency_error",
        "action": "verify_dependency",
        "generator_requests_human_review": False,
        "policy_requires_human_approval": True,
        "requires_human_approval": True,
    })
    report["failure_type"] = "dependency_error"
    report["status"] = "needs_human_approval"

    source = "test-source-revision"
    store = ApprovalStore(tmp_path / "dependency-events.jsonl")
    request = store.create_request(candidate, source)
    store.approve_request(
        request["approval_id"],
        candidate,
        source,
        "test-reviewer",
        "This approval must not release mandatory policy.",
    )

    engine.approval_store = store
    engine.source_revision_provider = lambda: source

    calls = []
    monkeypatch.setattr(
        recovery_module,
        "load_data",
        lambda: calls.append("load_data"),
    )

    result = engine.recover(
        incident,
        candidate,
        report,
        approval_id=request["approval_id"],
    )

    assert result["status"] == "needs_human_approval"
    assert calls == []
    assert store.get_request(request["approval_id"])["status"] == "approved"
