from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

from healing.approval.approval_store import ApprovalStore
from tools.manage_approvals import main


def make_candidate():
    return {
        "candidate_id": "RC-CLI-TEST",
        "incident_id": "INC-CLI-TEST",
        "failure_type": "data_quality",
        "action": "impute_missing_values",
        "parameters": {"numeric_strategy": "median"},
        "requires_human_approval": True,
    }


def make_request(store):
    return store.create_request(
        make_candidate(),
        "source-revision-A",
        incident={"incident_id": "INC-CLI-TEST"},
        validation_report={"status": "passed"},
        ttl_seconds=3600,
    )


def test_cli_lists_empty_ledger(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")

    assert main(["list"], store=store) == 0
    assert "No approval requests" in capsys.readouterr().out


def test_cli_lists_pending_request(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = make_request(store)

    assert main(["list"], store=store) == 0
    output = capsys.readouterr().out

    assert request["approval_id"] in output
    assert "pending" in output


def test_cli_shows_full_request(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = make_request(store)

    assert main(
        ["show", request["approval_id"]],
        store=store,
    ) == 0

    output = capsys.readouterr().out
    assert "candidate_payload_sha256" in output
    assert "validation_report" in output
    assert "RC-CLI-TEST" in output


def test_cli_approval_requires_current_source_and_confirmation(
    tmp_path, capsys
):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = make_request(store)

    expected = f"APPROVE {request['approval_id']}"

    result = main(
        [
            "approve",
            request["approval_id"],
            "--reviewer", "local-reviewer",
            "--reason", "Reviewed candidate",
        ],
        store=store,
        revision_provider=lambda: "source-revision-A",
        confirm=lambda prompt: expected,
    )

    assert result == 0
    assert store.get_request(request["approval_id"])["status"] == "approved"
    assert "does not execute" in capsys.readouterr().out


def test_cli_refuses_approval_when_source_changed(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = make_request(store)

    confirmation_called = False

    def confirm(prompt):
        nonlocal confirmation_called
        confirmation_called = True
        return f"APPROVE {request['approval_id']}"

    result = main(
        [
            "approve",
            request["approval_id"],
            "--reviewer", "local-reviewer",
            "--reason", "Reviewed candidate",
        ],
        store=store,
        revision_provider=lambda: "source-revision-B",
        confirm=confirm,
    )

    assert result == 2
    assert confirmation_called is False
    assert store.get_request(request["approval_id"])["status"] == "pending"
    assert "source has changed" in capsys.readouterr().err


def test_cli_requires_exact_confirmation(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = make_request(store)

    result = main(
        [
            "approve",
            request["approval_id"],
            "--reviewer", "local-reviewer",
            "--reason", "Reviewed candidate",
        ],
        store=store,
        revision_provider=lambda: "source-revision-A",
        confirm=lambda prompt: "yes",
    )

    assert result == 2
    assert store.get_request(request["approval_id"])["status"] == "pending"
    assert "did not match" in capsys.readouterr().out


def test_cli_can_reject_even_if_runtime_source_changed(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = make_request(store)

    result = main(
        [
            "reject",
            request["approval_id"],
            "--reviewer", "local-reviewer",
            "--reason", "Insufficient evidence",
        ],
        store=store,
        revision_provider=lambda: "source-revision-B",
        confirm=lambda prompt: f"REJECT {request['approval_id']}",
    )

    assert result == 0
    assert store.get_request(request["approval_id"])["status"] == "rejected"


def test_cli_handles_unknown_request(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")

    result = main(
        ["show", "APR-DOES-NOT-EXIST"],
        store=store,
    )

    assert result == 2
    assert "Unknown approval request" in capsys.readouterr().err


def test_cli_direct_script_execution(tmp_path):
    ledger = tmp_path / "approvals.jsonl"

    result = subprocess.run(
        [
            sys.executable,
            "tools/manage_approvals.py",
            "--ledger",
            str(ledger),
            "list",
        ],
        cwd=Path.cwd(),
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "No approval requests found" in result.stdout


def test_cli_can_reject_expired_request(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")

    created = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    request = store.create_request(
        make_candidate(),
        "source-revision-A",
        ttl_seconds=60,
        now=created,
    )

    result = main(
        [
            "reject",
            request["approval_id"],
            "--reviewer", "local-operator",
            "--reason", "Closing expired synthetic request.",
        ],
        store=store,
        confirm=lambda prompt: f"REJECT {request['approval_id']}",
    )

    assert result == 0
    assert store.get_request(request["approval_id"])["status"] == "rejected"


def _approve_cli_request(store):
    request = make_request(store)
    store.approve_request(
        request["approval_id"],
        request["candidate"],
        request["source_revision"],
        "test-reviewer",
        "Approved for CLI resumption test.",
    )
    return request


class FakeResumeWorkflow:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or {"status": "recovered"}

    def resume(self, approval_id):
        self.calls.append(approval_id)
        return self.result


def test_cli_resume_requires_approved_request(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = make_request(store)
    workflow = FakeResumeWorkflow()
    confirmation_called = False

    def confirm(prompt):
        nonlocal confirmation_called
        confirmation_called = True
        return f"RESUME {request['approval_id']}"

    result = main(
        ["resume", request["approval_id"]],
        store=store,
        revision_provider=lambda: "source-revision-A",
        confirm=confirm,
        workflow=workflow,
    )

    assert result == 2
    assert confirmation_called is False
    assert workflow.calls == []
    assert "pending" in capsys.readouterr().err


def test_cli_resume_checks_source_before_confirmation(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = _approve_cli_request(store)
    workflow = FakeResumeWorkflow()
    confirmation_called = False

    def confirm(prompt):
        nonlocal confirmation_called
        confirmation_called = True
        return f"RESUME {request['approval_id']}"

    result = main(
        ["resume", request["approval_id"]],
        store=store,
        revision_provider=lambda: "different-source",
        confirm=confirm,
        workflow=workflow,
    )

    assert result == 2
    assert confirmation_called is False
    assert workflow.calls == []
    assert "source revision differs" in capsys.readouterr().err


def test_cli_resume_requires_exact_confirmation(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = _approve_cli_request(store)
    workflow = FakeResumeWorkflow()

    result = main(
        ["resume", request["approval_id"]],
        store=store,
        revision_provider=lambda: "source-revision-A",
        confirm=lambda prompt: "yes",
        workflow=workflow,
    )

    assert result == 2
    assert workflow.calls == []
    assert "did not match" in capsys.readouterr().out


def test_cli_resume_invokes_workflow_after_confirmation(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = _approve_cli_request(store)
    workflow = FakeResumeWorkflow()

    result = main(
        ["resume", request["approval_id"]],
        store=store,
        revision_provider=lambda: "source-revision-A",
        confirm=lambda prompt: f"RESUME {request['approval_id']}",
        workflow=workflow,
    )

    assert result == 0
    assert workflow.calls == [request["approval_id"]]
    assert "Recovery completed successfully" in capsys.readouterr().out


def test_cli_resume_reports_recovery_failure(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = _approve_cli_request(store)
    workflow = FakeResumeWorkflow({"status": "failed", "error": "synthetic failure"})

    result = main(
        ["resume", request["approval_id"]],
        store=store,
        revision_provider=lambda: "source-revision-A",
        confirm=lambda prompt: f"RESUME {request['approval_id']}",
        workflow=workflow,
    )

    assert result == 1
    assert workflow.calls == [request["approval_id"]]
    assert "synthetic failure" in capsys.readouterr().out


def test_cli_resume_refuses_rejected_request(tmp_path, capsys):
    store = ApprovalStore(tmp_path / "events.jsonl")
    request = make_request(store)
    store.reject_request(
        request["approval_id"],
        request["candidate"],
        request["source_revision"],
        "test-reviewer",
        "Rejected for CLI test.",
    )

    workflow = FakeResumeWorkflow()
    result = main(
        ["resume", request["approval_id"]],
        store=store,
        revision_provider=lambda: "source-revision-A",
        confirm=lambda prompt: f"RESUME {request['approval_id']}",
        workflow=workflow,
    )

    assert result == 2
    assert workflow.calls == []
    assert "rejected" in capsys.readouterr().err
