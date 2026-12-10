import fcntl
import hashlib
import json
import os
import subprocess
import uuid

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path


_ZERO_HASH = "0" * 64


def _canonical_json(value):
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "Approval data must contain only finite JSON-compatible values."
        ) from exc


def candidate_payload_sha256(candidate):
    if not isinstance(candidate, dict):
        raise ValueError("Candidate must be a dictionary.")

    if not candidate.get("candidate_id"):
        raise ValueError("Candidate ID is required.")

    if not candidate.get("incident_id"):
        raise ValueError("Incident ID is required.")

    payload = _canonical_json(candidate).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def current_source_revision(repo_root=None):
    """
    Fingerprint the current runtime source tree, including dirty and
    non-ignored untracked files.

    A Git commit ID alone is insufficient when the working tree is dirty.
    """
    root = Path(repo_root or Path.cwd()).resolve()

    commit_result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )

    if commit_result.returncode != 0:
        raise RuntimeError(
            "Cannot determine Git HEAD for approval source binding: "
            + commit_result.stderr.strip()
        )

    commit = commit_result.stdout.strip()

    files_result = subprocess.run(
        [
            "git", "ls-files",
            "-c", "-o",
            "--exclude-standard",
            "-z",
            "--",
            "healing",
            "pipeline",
            "failures",
            "configs",
            "requirements.txt",
            "requirements-llm.txt",
            "requirements-llm.lock.txt",
            "tools/manage_approvals.py",
        ],
        cwd=root,
        capture_output=True,
        check=False,
    )

    if files_result.returncode != 0:
        raise RuntimeError(
            "Cannot enumerate runtime source files: "
            + files_result.stderr.decode("utf-8", errors="replace")
        )

    paths = sorted(set(
        item for item in files_result.stdout.split(b"\0") if item
    ))

    tree_hash = hashlib.sha256()
    tree_hash.update(commit.encode("utf-8"))
    tree_hash.update(b"\0")

    for raw_path in paths:
        relative = os.fsdecode(raw_path)
        path = root / relative

        if path.is_symlink():
            content = b"SYMLINK:" + os.fsencode(os.readlink(path))
        elif path.is_file():
            content = path.read_bytes()
        else:
            content = b"MISSING"

        tree_hash.update(raw_path)
        tree_hash.update(b"\0")
        tree_hash.update(content)
        tree_hash.update(b"\0")

    return f"git:{commit}:tree:{tree_hash.hexdigest()}"


def _utc_datetime(value=None):
    if value is None:
        return datetime.now(timezone.utc)

    if not isinstance(value, datetime):
        raise ValueError("Timestamp must be a datetime.")

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must include a timezone.")

    return value.astimezone(timezone.utc)


class ApprovalStore:
    """
    Local append-only approval request ledger.

    This component creates and reads approval requests only.
    It does not authenticate reviewer identities or authorize recovery.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.lock_path = self.path.with_name(
            self.path.name + ".lock"
        )

        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _locked(self):
        fd = os.open(
            str(self.lock_path),
            os.O_CREAT | os.O_RDWR,
            0o600,
        )

        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def _read_events_locked(self):
        if not self.path.exists():
            return []

        events = []
        previous_hash = _ZERO_HASH

        with self.path.open("r", encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, start=1):
                if not line.strip():
                    raise ValueError(
                        f"Blank event at ledger line {line_number}."
                    )

                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"Invalid JSON at ledger line {line_number}."
                    ) from exc

                if not isinstance(record, dict):
                    raise ValueError(
                        f"Invalid event type at ledger line {line_number}."
                    )

                stored_hash = record.get("event_sha256")
                previous = record.get("previous_event_sha256")

                if previous != previous_hash:
                    raise ValueError(
                        f"Approval ledger chain mismatch at line {line_number}."
                    )

                body = {
                    key: value
                    for key, value in record.items()
                    if key != "event_sha256"
                }

                expected_hash = hashlib.sha256(
                    _canonical_json(body).encode("utf-8")
                ).hexdigest()

                if stored_hash != expected_hash:
                    raise ValueError(
                        f"Approval ledger integrity failure at line {line_number}."
                    )

                events.append(record)
                previous_hash = stored_hash

        return events

    def _append_event_locked(self, event_type, approval_id, data, events):
        previous_hash = (
            events[-1]["event_sha256"] if events else _ZERO_HASH
        )

        body = {
            "event_id": str(uuid.uuid4()),
            "event_type": event_type,
            "approval_id": approval_id,
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "data": data,
            "previous_event_sha256": previous_hash,
        }

        event_hash = hashlib.sha256(
            _canonical_json(body).encode("utf-8")
        ).hexdigest()

        record = {
            **body,
            "event_sha256": event_hash,
        }

        encoded = (_canonical_json(record) + "\n").encode("utf-8")

        fd = os.open(
            str(self.path),
            os.O_CREAT | os.O_WRONLY | os.O_APPEND,
            0o600,
        )

        try:
            written = os.write(fd, encoded)

            if written != len(encoded):
                raise OSError("Incomplete approval ledger event write.")

            os.fsync(fd)
        finally:
            os.close(fd)

        return record

    def create_request(
        self,
        candidate,
        source_revision,
        *,
        incident=None,
        validation_report=None,
        requested_by="healing_orchestrator",
        ttl_seconds=3600,
        now=None,
    ):
        """
        Persist a review request bound to an exact candidate and source tree.

        requested_by is descriptive metadata, not authenticated identity.
        """
        if not isinstance(source_revision, str) or not source_revision.strip():
            raise ValueError("A non-empty source revision is required.")

        if (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, (int, float))
            or ttl_seconds <= 0
        ):
            raise ValueError("TTL must be a positive number of seconds.")

        if not isinstance(requested_by, str) or not requested_by.strip():
            raise ValueError("A non-empty request origin is required.")

        candidate_json = _canonical_json(candidate)
        candidate_snapshot = json.loads(candidate_json)
        digest = candidate_payload_sha256(candidate_snapshot)

        incident_snapshot = (
            None if incident is None
            else json.loads(_canonical_json(incident))
        )
        validation_snapshot = (
            None if validation_report is None
            else json.loads(_canonical_json(validation_report))
        )
        incident_digest = (
            hashlib.sha256(
                _canonical_json(incident_snapshot).encode("utf-8")
            ).hexdigest()
            if incident_snapshot is not None
            else None
        )

        created = _utc_datetime(now)
        expires = created + timedelta(seconds=ttl_seconds)

        approval_id = "APR-" + uuid.uuid4().hex.upper()

        data = {
            "candidate_id": candidate_snapshot["candidate_id"],
            "incident_id": candidate_snapshot["incident_id"],
            "candidate_payload_sha256": digest,
            "incident_payload_sha256": incident_digest,
            "source_revision": source_revision,
            "requested_by": requested_by.strip(),
            "requested_at": created.isoformat(),
            "expires_at": expires.isoformat(),
            "candidate": candidate_snapshot,
            "incident": incident_snapshot,
            "validation_report": validation_snapshot,
        }

        with self._locked():
            events = self._read_events_locked()

            existing_ids = {
                event["data"].get("candidate_id")
                for event in events
                if event["event_type"] == "request_created"
            }

            if data["candidate_id"] in existing_ids:
                raise ValueError(
                    "An approval request already exists for this candidate ID."
                )

            self._append_event_locked(
                "request_created",
                approval_id,
                data,
                events,
            )

        return {
            "approval_id": approval_id,
            "status": "pending",
            **data,
        }

    def _materialize_requests(self, events, now=None):
        current_time = _utc_datetime(now)
        requests = {}

        for event in events:
            approval_id = event["approval_id"]
            event_type = event["event_type"]
            data = event["data"]

            if event_type == "request_created":
                if approval_id in requests:
                    raise ValueError("Duplicate approval request event.")

                requests[approval_id] = {
                    "approval_id": approval_id,
                    "status": "pending",
                    **data,
                }
                continue

            if approval_id not in requests:
                raise ValueError("Approval event has no preceding request.")

            request = requests[approval_id]
            status = request["status"]

            if event_type in ("approved", "rejected"):
                if status != "pending":
                    raise ValueError("Invalid approval decision transition.")

                if (
                    data.get("candidate_payload_sha256")
                    != request["candidate_payload_sha256"]
                    or data.get("source_revision")
                    != request["source_revision"]
                ):
                    raise ValueError("Decision binding does not match request.")

                request["status"] = event_type
                request["last_event"] = data

            elif event_type == "consumed":
                if status != "approved":
                    raise ValueError("Only an approved request can be consumed.")

                if (
                    data.get("candidate_payload_sha256")
                    != request["candidate_payload_sha256"]
                    or data.get("source_revision")
                    != request["source_revision"]
                ):
                    raise ValueError("Consumption binding does not match approval.")

                request["status"] = "consumed"
                request["last_event"] = data

            else:
                raise ValueError(
                    f"Unsupported approval event type: {event_type!r}"
                )

        for request in requests.values():
            if request["status"] in ("pending", "approved"):
                expires = _utc_datetime(
                    datetime.fromisoformat(request["expires_at"])
                )
                if current_time >= expires:
                    request["status"] = "expired"

        return list(requests.values())

    def list_requests(self, now=None):
        with self._locked():
            events = self._read_events_locked()

        return self._materialize_requests(events, now=now)

    def get_request(self, approval_id, now=None):
        for request in self.list_requests(now=now):
            if request["approval_id"] == approval_id:
                return request

        raise KeyError(f"Unknown approval request: {approval_id}")

    def _validate_decision_binding(
        self,
        request,
        candidate,
        source_revision,
        now,
    ):
        if request["status"] != "pending":
            raise ValueError(
                f"Request cannot be decided from status {request['status']!r}."
            )

        if (
            isinstance(source_revision, str) is False
            or not source_revision.strip()
        ):
            raise ValueError("A non-empty current source revision is required.")

        digest = candidate_payload_sha256(candidate)

        if candidate.get("candidate_id") != request["candidate_id"]:
            raise ValueError("Candidate ID does not match approval request.")

        if candidate.get("incident_id") != request["incident_id"]:
            raise ValueError("Incident ID does not match approval request.")

        if digest != request["candidate_payload_sha256"]:
            raise ValueError("Candidate payload changed after request creation.")

        if source_revision != request["source_revision"]:
            raise ValueError("Source revision changed after request creation.")

        current_time = _utc_datetime(now)
        expiry = _utc_datetime(
            datetime.fromisoformat(request["expires_at"])
        )

        if current_time >= expiry:
            raise ValueError("Approval request has expired.")

        return digest, current_time

    def _validate_rejection_binding(
        self, request, candidate, source_revision, now
    ):
        # Expired requests may be administratively rejected, but never approved.
        if request["status"] not in ("pending", "expired"):
            raise ValueError(
                f"Request cannot be rejected from status {request['status']!r}."
            )

        digest = candidate_payload_sha256(candidate)

        if (
            candidate.get("candidate_id") != request["candidate_id"]
            or candidate.get("incident_id") != request["incident_id"]
            or digest != request["candidate_payload_sha256"]
        ):
            raise ValueError("Candidate does not match rejection request.")

        if source_revision != request["source_revision"]:
            raise ValueError("Source revision does not match rejection request.")

        return digest, _utc_datetime(now)

    def _record_decision(
        self,
        approval_id,
        decision,
        candidate,
        source_revision,
        reviewer,
        reason,
        now=None,
    ):
        if decision not in ("approved", "rejected"):
            raise ValueError("Decision must be approved or rejected.")

        if not isinstance(reviewer, str) or not reviewer.strip():
            raise ValueError("A reviewer label is required.")

        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A decision reason is required.")

        current_time = _utc_datetime(now)

        with self._locked():
            events = self._read_events_locked()
            requests = self._materialize_requests(
                events,
                now=current_time,
            )

            request = next(
                (
                    item for item in requests
                    if item["approval_id"] == approval_id
                ),
                None,
            )

            if request is None:
                raise KeyError(f"Unknown approval request: {approval_id}")

            if decision == "rejected":
                digest, decided_at = self._validate_rejection_binding(
                    request,
                    candidate,
                    source_revision,
                    current_time,
                )
            else:
                digest, decided_at = self._validate_decision_binding(
                    request,
                    candidate,
                    source_revision,
                    current_time,
                )

            event = self._append_event_locked(
                decision,
                approval_id,
                {
                    "reviewer": reviewer.strip(),
                    "reason": reason.strip(),
                    "decided_at": decided_at.isoformat(),
                    "candidate_payload_sha256": digest,
                    "source_revision": source_revision,
                },
                events,
            )

        return {
            "approval_id": approval_id,
            "status": decision,
            "event_id": event["event_id"],
            "reviewer": reviewer.strip(),
            "reason": reason.strip(),
        }

    def approve_request(
        self,
        approval_id,
        candidate,
        source_revision,
        reviewer,
        reason,
        now=None,
    ):
        """
        Record an approval for the exact requested candidate and source tree.

        Reviewer is an audit label only, not an authenticated identity.
        """
        return self._record_decision(
            approval_id,
            "approved",
            candidate,
            source_revision,
            reviewer,
            reason,
            now=now,
        )

    def reject_request(
        self,
        approval_id,
        candidate,
        source_revision,
        reviewer,
        reason,
        now=None,
    ):
        """Record an explicit rejection bound to the requested candidate."""
        return self._record_decision(
            approval_id,
            "rejected",
            candidate,
            source_revision,
            reviewer,
            reason,
            now=now,
        )

    def consume_approval(
        self,
        approval_id,
        candidate,
        source_revision,
        now=None,
    ):
        """
        Mark a matching approval as consumed exactly once.

        This records consumption only; recovery integration is a later step.
        """
        current_time = _utc_datetime(now)

        with self._locked():
            events = self._read_events_locked()
            requests = self._materialize_requests(
                events,
                now=current_time,
            )

            request = next(
                (
                    item for item in requests
                    if item["approval_id"] == approval_id
                ),
                None,
            )

            if request is None:
                raise KeyError(f"Unknown approval request: {approval_id}")

            if request["status"] != "approved":
                raise ValueError(
                    f"Approval cannot be consumed from status "
                    f"{request['status']!r}."
                )

            digest = candidate_payload_sha256(candidate)

            if (
                candidate.get("candidate_id") != request["candidate_id"]
                or candidate.get("incident_id") != request["incident_id"]
                or digest != request["candidate_payload_sha256"]
            ):
                raise ValueError("Candidate does not match approved payload.")

            if source_revision != request["source_revision"]:
                raise ValueError("Source revision does not match approval.")

            event = self._append_event_locked(
                "consumed",
                approval_id,
                {
                    "consumed_at": current_time.isoformat(),
                    "candidate_payload_sha256": digest,
                    "source_revision": source_revision,
                },
                events,
            )

        return {
            "approval_id": approval_id,
            "status": "consumed",
            "event_id": event["event_id"],
        }

    def read_events(self):
        with self._locked():
            return self._read_events_locked()
