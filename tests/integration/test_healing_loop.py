from types import SimpleNamespace

import pytest

from healing.recovery.recovery_engine import RecoveryEngine


def make_incident(
    incident_id="INC-TEST",
    failure_type="data_quality",
):
    return SimpleNamespace(
        incident_id=incident_id,
        failure_type=failure_type,
        context={},
    )



def make_candidate(
    incident_id="INC-TEST",
    failure_type="data_quality",
    candidate_id="RC-TEST",
    requires_human_approval=False,
):
    actions = {
        "schema_change": "rename_column",
        "data_quality": "impute_missing_values",
        "configuration_error": "restore_configuration",
        "dependency_error": "verify_dependency",
    }

    return {
        "candidate_id": candidate_id,
        "incident_id": incident_id,
        "failure_type": failure_type,
        "action": actions[failure_type],
        "parameters": {},
        "requires_human_approval": requires_human_approval,
    }



def test_recovery_blocks_candidate_when_validation_fails():
    engine = RecoveryEngine()
    incident = make_incident()
    candidate = make_candidate()

    report = {
        "status": "failed",
        "candidate_id": candidate["candidate_id"],
        "incident_id": incident.incident_id,
        "failure_type": incident.failure_type,
        "reason": "Sandbox checks failed.",
    }

    result = engine.recover(incident, candidate, report)

    assert result["status"] == "blocked"


@pytest.mark.parametrize(
    ("candidate_incident_id", "candidate_failure_type", "expected_reason"),
    [
        ("INC-OTHER", "data_quality", "incident_id"),
        ("INC-TEST", "schema_change", "Failure type mismatch"),
    ],
)
def test_recovery_blocks_candidate_identity_mismatch(
    candidate_incident_id,
    candidate_failure_type,
    expected_reason,
):
    engine = RecoveryEngine()
    incident = make_incident()

    candidate = make_candidate(
        incident_id=candidate_incident_id,
        failure_type=candidate_failure_type,
    )

    # Simulate a passed report that matches the candidate ID and records
    # the candidate family, but cannot override the candidate's own binding.
    report = {
        "status": "passed",
        "candidate_id": candidate["candidate_id"],
        "incident_id": incident.incident_id,
        "failure_type": candidate["failure_type"],
    }

    result = engine.recover(incident, candidate, report)

    assert result["status"] == "blocked"
    assert expected_reason in result["reason"]


def test_recovery_blocks_validation_report_with_wrong_failure_type():
    engine = RecoveryEngine()
    incident = make_incident()
    candidate = make_candidate()

    report = {
        "status": "passed",
        "candidate_id": candidate["candidate_id"],
        "incident_id": incident.incident_id,
        "failure_type": "schema_change",
    }

    result = engine.recover(incident, candidate, report)

    assert result["status"] == "blocked"
    assert "does not match" in result["reason"]


def test_recovery_blocks_mismatched_validation_report():
    engine = RecoveryEngine()
    incident = make_incident()
    candidate = make_candidate()

    report = {
        "status": "passed",
        "candidate_id": "RC-OTHER",
        "incident_id": incident.incident_id,
        "failure_type": incident.failure_type,
    }

    result = engine.recover(incident, candidate, report)

    assert result["status"] == "blocked"
    assert "does not match" in result["reason"]


def test_dependency_repair_requires_human_approval():
    engine = RecoveryEngine()
    incident = make_incident(
        failure_type="dependency_error"
    )
    candidate = make_candidate(
        failure_type="dependency_error",
        requires_human_approval=True,
    )

    report = {
        "status": "needs_human_approval",
        "candidate_id": candidate["candidate_id"],
        "incident_id": incident.incident_id,
        "failure_type": incident.failure_type,
    }

    result = engine.recover(incident, candidate, report)

    assert result["status"] == "needs_human_approval"


def test_candidate_policy_can_require_approval():
    engine = RecoveryEngine()
    incident = make_incident()
    candidate = make_candidate(
        requires_human_approval=True
    )

    report = {
        "status": "passed",
        "candidate_id": candidate["candidate_id"],
        "incident_id": incident.incident_id,
        "failure_type": incident.failure_type,
    }

    result = engine.recover(incident, candidate, report)

    assert result["status"] == "needs_human_approval"


def test_orchestrator_does_not_execute_unvalidated_candidate():
    from healing.orchestrator import HealingOrchestrator

    incident = make_incident()
    candidate = make_candidate()

    class FakeRCA:
        def analyze(self, incident):
            return SimpleNamespace(
                to_dict=lambda: {"failure_type": incident.failure_type}
            )

    class FakeGenerator:
        def generate(self, incident, rca):
            return SimpleNamespace(to_dict=lambda: candidate)

    class FakeValidator:
        def validate(self, candidate, incident):
            return {
                "candidate_id": candidate["candidate_id"],
                "incident_id": incident.incident_id,
                "failure_type": incident.failure_type,
                "status": "failed",
                "reason": "Deliberately failed safety check.",
            }

    class FakeRecovery:
        called = False

        def recover(self, incident, candidate, report):
            self.called = True
            return {"status": "recovered"}

    recovery = FakeRecovery()

    orchestrator = HealingOrchestrator(
        rca=FakeRCA(),
        repair_generator=FakeGenerator(),
        validator=FakeValidator(),
        recovery_engine=recovery,
    )

    result = orchestrator.run(incident)

    assert result["status"] == "blocked"
    assert result["recovery_result"]["status"] == "blocked"
    assert recovery.called is False


def test_orchestrator_executes_only_after_validation_passes():
    from healing.orchestrator import HealingOrchestrator

    incident = make_incident()
    candidate = make_candidate()

    class FakeRCA:
        def analyze(self, incident):
            return SimpleNamespace(
                to_dict=lambda: {"failure_type": incident.failure_type}
            )

    class FakeGenerator:
        def generate(self, incident, rca):
            return SimpleNamespace(to_dict=lambda: candidate)

    class FakeValidator:
        def validate(self, candidate, incident):
            return {
                "candidate_id": candidate["candidate_id"],
                "incident_id": incident.incident_id,
                "failure_type": incident.failure_type,
                "status": "passed",
            }

    class FakeRecovery:
        called = False

        def recover(self, incident, candidate, report):
            self.called = True
            return {"status": "recovered"}

    recovery = FakeRecovery()

    orchestrator = HealingOrchestrator(
        rca=FakeRCA(),
        repair_generator=FakeGenerator(),
        validator=FakeValidator(),
        recovery_engine=recovery,
    )

    result = orchestrator.run(incident)

    assert result["status"] == "recovered"
    assert recovery.called is True


def test_orchestrator_never_executes_dependency_repair():
    from healing.orchestrator import HealingOrchestrator

    incident = make_incident(
        failure_type="dependency_error"
    )
    candidate = make_candidate(
        failure_type="dependency_error",
        requires_human_approval=True,
    )

    class FakeRCA:
        def analyze(self, incident):
            return SimpleNamespace(
                to_dict=lambda: {"failure_type": incident.failure_type}
            )

    class FakeGenerator:
        def generate(self, incident, rca):
            return SimpleNamespace(to_dict=lambda: candidate)

    class FakeValidator:
        def validate(self, candidate, incident):
            return {
                "candidate_id": candidate["candidate_id"],
                "incident_id": incident.incident_id,
                "failure_type": incident.failure_type,
                "status": "needs_human_approval",
            }

    class FakeRecovery:
        called = False

        def recover(self, incident, candidate, report):
            self.called = True
            return {"status": "recovered"}

    recovery = FakeRecovery()

    orchestrator = HealingOrchestrator(
        rca=FakeRCA(),
        repair_generator=FakeGenerator(),
        validator=FakeValidator(),
        recovery_engine=recovery,
    )

    result = orchestrator.run(incident)

    assert result["status"] == "needs_human_approval"
    assert recovery.called is False


def test_orchestrator_honors_independent_review_signals():
    from healing.orchestrator import HealingOrchestrator

    scenarios = [
        ("data_quality", "generator_requests_human_review"),
        ("dependency_error", "policy_requires_human_approval"),
    ]

    for failure_type, expected_signal in scenarios:
        incident = make_incident(failure_type=failure_type)
        candidate = make_candidate(
            failure_type=failure_type,
            requires_human_approval=False,
        )

        # Only the generator-owned signal is supplied by the proposal.
        if expected_signal == "generator_requests_human_review":
            candidate[expected_signal] = True

        class FakeRCA:
            def analyze(self, incident):
                return SimpleNamespace(
                    to_dict=lambda: {
                        "failure_type": incident.failure_type
                    }
                )

        class FakeGenerator:
            def generate(self, incident, rca):
                return SimpleNamespace(
                    to_dict=lambda: candidate
                )

        class FakeValidator:
            def validate(self, candidate, incident):
                return {
                    "candidate_id": candidate["candidate_id"],
                    "incident_id": incident.incident_id,
                    "failure_type": candidate["failure_type"],
                    "status": "passed",
                }

        class FakeRecovery:
            called = False

            def recover(self, incident, candidate, report):
                self.called = True
                return {"status": "recovered"}

        recovery = FakeRecovery()

        orchestrator = HealingOrchestrator(
            rca=FakeRCA(),
            repair_generator=FakeGenerator(),
            validator=FakeValidator(),
            recovery_engine=recovery,
        )

        result = orchestrator.run(incident)

        assert result["candidate"][expected_signal] is True
        assert result["candidate"]["requires_human_approval"] is True
        assert result["status"] == "needs_human_approval"
        assert recovery.called is False, failure_type


def test_orchestrator_persists_approval_request(tmp_path):
    from healing.approval.approval_store import ApprovalStore
    from healing.orchestrator import HealingOrchestrator

    incident = make_incident()
    candidate = make_candidate()
    candidate["requires_human_approval"] = True
    candidate["generator_requests_human_review"] = True

    class FakeRCA:
        def analyze(self, incident):
            return SimpleNamespace(
                to_dict=lambda: {"failure_type": incident.failure_type}
            )

    class FakeGenerator:
        def generate(self, incident, rca):
            return SimpleNamespace(to_dict=lambda: candidate)

    class FakeValidator:
        def validate(self, candidate, incident):
            return {
                "candidate_id": candidate["candidate_id"],
                "incident_id": incident.incident_id,
                "failure_type": candidate["failure_type"],
                "status": "passed",
            }

    class FakeRecovery:
        called = False

        def recover(self, incident, candidate, report):
            self.called = True
            return {"status": "recovered"}

    store = ApprovalStore(tmp_path / "approvals" / "events.jsonl")
    recovery = FakeRecovery()

    orchestrator = HealingOrchestrator(
        rca=FakeRCA(),
        repair_generator=FakeGenerator(),
        validator=FakeValidator(),
        recovery_engine=recovery,
        approval_store=store,
        source_revision_provider=lambda: "test-source-revision",
    )

    result = orchestrator.run(incident)

    assert result["status"] == "needs_human_approval"
    assert result["recovery_result"]["approval_status"] == "pending"
    assert recovery.called is False

    approval_id = result["recovery_result"]["approval_id"]
    request = store.get_request(approval_id)

    assert request["status"] == "pending"
    assert request["candidate_id"] == candidate["candidate_id"]
    assert request["incident_id"] == incident.incident_id
    assert request["candidate"] == {
        **candidate,
        "policy_requires_human_approval": False,
        "status": "proposed",
    }
    assert request["source_revision"] == "test-source-revision"


def test_orchestrator_fails_closed_when_approval_persistence_fails():
    from healing.orchestrator import HealingOrchestrator

    incident = make_incident()
    candidate = make_candidate()
    candidate["requires_human_approval"] = True

    class FakeRCA:
        def analyze(self, incident):
            return SimpleNamespace(
                to_dict=lambda: {"failure_type": incident.failure_type}
            )

    class FakeGenerator:
        def generate(self, incident, rca):
            return SimpleNamespace(to_dict=lambda: candidate)

    class FakeValidator:
        def validate(self, candidate, incident):
            return {
                "candidate_id": candidate["candidate_id"],
                "incident_id": incident.incident_id,
                "failure_type": candidate["failure_type"],
                "status": "passed",
            }

    class FailingApprovalStore:
        def create_request(self, **kwargs):
            raise OSError("Synthetic approval-ledger failure")

    class FakeRecovery:
        called = False

        def recover(self, incident, candidate, report):
            self.called = True
            return {"status": "recovered"}

    recovery = FakeRecovery()

    orchestrator = HealingOrchestrator(
        rca=FakeRCA(),
        repair_generator=FakeGenerator(),
        validator=FakeValidator(),
        recovery_engine=recovery,
        approval_store=FailingApprovalStore(),
        source_revision_provider=lambda: "test-source-revision",
    )

    result = orchestrator.run(incident)

    assert result["status"] == "approval_request_failed"
    assert "Synthetic approval-ledger failure" in result["recovery_result"]["error"]
    assert recovery.called is False
