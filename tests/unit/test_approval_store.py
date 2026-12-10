import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from healing.approval.approval_store import (
    ApprovalStore,
    candidate_payload_sha256,
    current_source_revision,
)


def make_candidate(candidate_id="RC-TEST"):
    return {
        "candidate_id": candidate_id,
        "incident_id": "INC-TEST",
        "failure_type": "data_quality",
        "action": "impute_missing_values",
        "target": "input_data",
        "parameters": {
            "numeric_strategy": "median",
            "exclude_target_column": True,
        },
        "requires_human_approval": True,
        "generator_requests_human_review": True,
        "policy_requires_human_approval": False,
    }


def test_candidate_digest_is_deterministic():
    first = make_candidate()
    second = dict(reversed(list(first.items())))

    assert candidate_payload_sha256(first) == candidate_payload_sha256(second)


def test_request_persists_candidate_incident_and_validation_snapshots(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()

    request = store.create_request(
        candidate,
        "git:test:tree:abc",
        incident={"incident_id": "INC-TEST"},
        validation_report={"status": "passed"},
        requested_by="local_reviewer_queue",
    )

    assert request["approval_id"].startswith("APR-")
    assert request["status"] == "pending"
    assert request["candidate_id"] == candidate["candidate_id"]
    assert request["incident_id"] == candidate["incident_id"]
    assert request["candidate"] == candidate
    assert request["incident"] == {"incident_id": "INC-TEST"}
    assert request["validation_report"] == {"status": "passed"}
    assert request["candidate_payload_sha256"] == candidate_payload_sha256(candidate)
    assert request["source_revision"] == "git:test:tree:abc"

    loaded = store.get_request(request["approval_id"])
    assert loaded["status"] == "pending"
    assert loaded["candidate"] == candidate

    events = store.read_events()
    assert len(events) == 1
    assert events[0]["event_type"] == "request_created"


def test_duplicate_candidate_id_cannot_create_second_request(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()

    store.create_request(candidate, "source-1")

    with pytest.raises(ValueError, match="already exists"):
        store.create_request(candidate, "source-1")


def test_invalid_candidate_or_ttl_is_rejected(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")

    with pytest.raises(ValueError, match="Candidate ID"):
        store.create_request(
            {"incident_id": "INC-TEST"},
            "source-1",
        )

    with pytest.raises(ValueError, match="TTL"):
        store.create_request(
            make_candidate(),
            "source-1",
            ttl_seconds=0,
        )

    assert store.read_events() == []


def test_request_expiry_is_recorded_in_utc(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)

    request = store.create_request(
        make_candidate(),
        "source-1",
        ttl_seconds=600,
        now=now,
    )

    assert request["requested_at"] == "2026-12-02T12:00:00+00:00"
    assert request["expires_at"] == "2026-12-02T12:10:00+00:00"


def test_hash_chain_detects_modified_ledger_event(tmp_path):
    ledger = tmp_path / "events.jsonl"
    store = ApprovalStore(ledger)

    store.create_request(
        make_candidate(),
        "source-1",
    )

    record = json.loads(ledger.read_text(encoding="utf-8"))
    record["data"]["candidate"]["parameters"]["numeric_strategy"] = "mean"
    ledger.write_text(json.dumps(record) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="integrity failure"):
        store.list_requests()


def test_source_revision_tracks_dirty_and_untracked_runtime_files(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()

    subprocess.run(
        ["git", "init", "-q"],
        cwd=root,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.email", "approval-test@example.invalid"],
        cwd=root,
        check=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Approval Store Test"],
        cwd=root,
        check=True,
    )

    source = root / "healing" / "example.py"
    source.parent.mkdir()
    source.write_text("VALUE = 1\n", encoding="utf-8")

    subprocess.run(
        ["git", "add", "healing/example.py"],
        cwd=root,
        check=True,
    )
    subprocess.run(
        ["git", "commit", "-qm", "initial source"],
        cwd=root,
        check=True,
    )

    initial = current_source_revision(root)

    source.write_text("VALUE = 2\n", encoding="utf-8")
    dirty = current_source_revision(root)

    assert initial != dirty

    untracked = root / "pipeline" / "extra.py"
    untracked.parent.mkdir()
    untracked.write_text("EXTRA = True\n", encoding="utf-8")

    with_untracked = current_source_revision(root)

    assert dirty != with_untracked
    assert initial.startswith("git:")


def make_request(store, candidate=None, now=None):
    candidate = candidate or make_candidate()
    return store.create_request(
        candidate,
        "source-revision-A",
        ttl_seconds=600,
        now=now,
    )


def test_approval_requires_exact_candidate_and_source(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()
    request = make_request(store, candidate)

    modified = dict(candidate)
    modified["parameters"] = {"numeric_strategy": "mean"}

    with pytest.raises(ValueError, match="payload changed"):
        store.approve_request(
            request["approval_id"],
            modified,
            "source-revision-A",
            "reviewer-1",
            "Reviewed candidate",
        )

    with pytest.raises(ValueError, match="Source revision changed"):
        store.approve_request(
            request["approval_id"],
            candidate,
            "source-revision-B",
            "reviewer-1",
            "Reviewed candidate",
        )

    assert store.get_request(request["approval_id"])["status"] == "pending"


def test_approval_records_explicit_reviewer_and_reason(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()
    request = make_request(store, candidate)

    decision = store.approve_request(
        request["approval_id"],
        candidate,
        "source-revision-A",
        "local-reviewer",
        "Reviewed the exact proposed repair.",
    )

    assert decision["status"] == "approved"
    loaded = store.get_request(request["approval_id"])
    assert loaded["status"] == "approved"
    assert loaded["last_event"]["reviewer"] == "local-reviewer"
    assert loaded["last_event"]["reason"] == (
        "Reviewed the exact proposed repair."
    )


def test_expired_request_cannot_be_approved(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()
    created = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)

    request = make_request(store, candidate, now=created)
    expired_at = datetime(2026, 12, 2, 12, 11, tzinfo=timezone.utc)

    with pytest.raises(ValueError, match="expired"):
        store.approve_request(
            request["approval_id"],
            candidate,
            "source-revision-A",
            "reviewer-1",
            "Too late",
            now=expired_at,
        )

    assert store.get_request(
        request["approval_id"],
        now=expired_at,
    )["status"] == "expired"


def test_rejection_is_terminal_and_cannot_be_reapproved(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()
    request = make_request(store, candidate)

    result = store.reject_request(
        request["approval_id"],
        candidate,
        "source-revision-A",
        "reviewer-1",
        "Repair rationale is insufficient.",
    )

    assert result["status"] == "rejected"
    assert store.get_request(request["approval_id"])["status"] == "rejected"

    with pytest.raises(ValueError, match="status 'rejected'"):
        store.approve_request(
            request["approval_id"],
            candidate,
            "source-revision-A",
            "reviewer-2",
            "Changing decision",
        )


def test_approved_request_can_be_consumed_only_once(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()
    request = make_request(store, candidate)

    store.approve_request(
        request["approval_id"],
        candidate,
        "source-revision-A",
        "reviewer-1",
        "Reviewed.",
    )

    consumed = store.consume_approval(
        request["approval_id"],
        candidate,
        "source-revision-A",
    )

    assert consumed["status"] == "consumed"
    assert store.get_request(request["approval_id"])["status"] == "consumed"

    with pytest.raises(ValueError, match="status 'consumed'"):
        store.consume_approval(
            request["approval_id"],
            candidate,
            "source-revision-A",
        )


def test_approved_request_rejects_changed_candidate_at_consumption(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()
    request = make_request(store, candidate)

    store.approve_request(
        request["approval_id"],
        candidate,
        "source-revision-A",
        "reviewer-1",
        "Reviewed.",
    )

    changed = dict(candidate)
    changed["action"] = "different_action"

    with pytest.raises(ValueError, match="does not match approved payload"):
        store.consume_approval(
            request["approval_id"],
            changed,
            "source-revision-A",
        )

    assert store.get_request(request["approval_id"])["status"] == "approved"


def test_approved_request_rejects_changed_source_at_consumption(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()
    request = make_request(store, candidate)

    store.approve_request(
        request["approval_id"],
        candidate,
        "source-revision-A",
        "reviewer-1",
        "Reviewed.",
    )

    with pytest.raises(ValueError, match="Source revision"):
        store.consume_approval(
            request["approval_id"],
            candidate,
            "source-revision-B",
        )

    assert store.get_request(request["approval_id"])["status"] == "approved"


def test_approval_requires_nonempty_reviewer_and_reason(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()
    request = make_request(store, candidate)

    with pytest.raises(ValueError, match="reviewer label"):
        store.approve_request(
            request["approval_id"],
            candidate,
            "source-revision-A",
            "",
            "Reviewed.",
        )

    with pytest.raises(ValueError, match="decision reason"):
        store.approve_request(
            request["approval_id"],
            candidate,
            "source-revision-A",
            "reviewer-1",
            "",
        )

    assert store.get_request(request["approval_id"])["status"] == "pending"


def test_expired_request_can_be_administratively_rejected(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()

    created = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    expired_at = datetime(2026, 12, 2, 12, 2, tzinfo=timezone.utc)

    request = store.create_request(
        candidate,
        "source-revision-A",
        ttl_seconds=60,
        now=created,
    )

    result = store.reject_request(
        request["approval_id"],
        candidate,
        "source-revision-A",
        "local-operator",
        "Synthetic request closed after expiration.",
        now=expired_at,
    )

    assert result["status"] == "rejected"
    assert store.get_request(
        request["approval_id"]
    )["status"] == "rejected"

    event_types = [
        event["event_type"] for event in store.read_events()
    ]
    assert event_types == ["request_created", "rejected"]


def test_expired_request_cannot_be_approved(tmp_path):
    store = ApprovalStore(tmp_path / "events.jsonl")
    candidate = make_candidate()

    created = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    expired_at = datetime(2026, 12, 2, 12, 2, tzinfo=timezone.utc)

    request = store.create_request(
        candidate,
        "source-revision-A",
        ttl_seconds=60,
        now=created,
    )

    with pytest.raises(ValueError, match="status 'expired'"):
        store.approve_request(
            request["approval_id"],
            candidate,
            "source-revision-A",
            "reviewer",
            "Must not approve after expiration.",
            now=expired_at,
        )

