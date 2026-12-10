from healing.approval.approval_store import (
    candidate_payload_sha256,
    current_source_revision,
)
from healing.incidents.incident import Incident
from healing.repair.repair_policy import enforce_repair_policy


class ApprovalWorkflow:
    """
    Resume a model-review-required repair after a matching human approval.

    Mandatory system review and validator decisions are not waivable here.
    Reviewer identity authentication is outside this local workflow.
    """

    def __init__(
        self,
        approval_store,
        *,
        validator=None,
        recovery_engine=None,
        source_revision_provider=None,
    ):
        self.approval_store = approval_store
        self.validator = validator
        self.recovery_engine = recovery_engine
        self.source_revision_provider = (
            source_revision_provider or current_source_revision
        )

    def resume(self, approval_id):
        request = self.approval_store.get_request(approval_id)

        if request["status"] != "approved":
            raise ValueError(
                f"Request must be approved before resumption; "
                f"current status is {request['status']!r}."
            )

        source_revision = self.source_revision_provider()

        if source_revision != request["source_revision"]:
            raise ValueError(
                "Source revision changed after approval. "
                "The request cannot be resumed."
            )

        candidate = request.get("candidate")
        incident_data = request.get("incident")

        if not isinstance(candidate, dict):
            raise ValueError("Approval request has no valid candidate snapshot.")

        if not isinstance(incident_data, dict):
            raise ValueError("Approval request has no valid incident snapshot.")

        # Verify both persisted snapshots before reconstructing anything.
        candidate_digest = candidate_payload_sha256(candidate)

        if candidate_digest != request["candidate_payload_sha256"]:
            raise ValueError("Candidate snapshot digest does not match request.")

        incident_digest = request.get("incident_payload_sha256")

        if not incident_digest:
            raise ValueError(
                "Approval request has no incident payload digest. "
                "Create a new request using the current workflow."
            )

        from hashlib import sha256
        from healing.approval.approval_store import _canonical_json

        actual_incident_digest = sha256(
            _canonical_json(incident_data).encode("utf-8")
        ).hexdigest()

        if actual_incident_digest != incident_digest:
            raise ValueError("Incident snapshot digest does not match request.")

        # Only the generator-owned review signal is releasable.
        if (
            candidate.get("generator_requests_human_review") is not True
            or candidate.get("policy_requires_human_approval") is not False
            or candidate.get("requires_human_approval") is not True
            or candidate.get("failure_type") == "dependency_error"
        ):
            raise ValueError(
                "This approval request is not eligible for automatic release "
                "under the current system policy."
            )

        # Recompute system policy and require the normalized object to be
        # byte-for-byte equivalent under canonical JSON to the approved one.
        normalized_candidate = enforce_repair_policy(candidate)

        if (
            candidate_payload_sha256(normalized_candidate)
            != request["candidate_payload_sha256"]
        ):
            raise ValueError(
                "Candidate differs from its policy-enforced approved snapshot."
            )

        try:
            incident = Incident(**incident_data)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Saved incident cannot be reconstructed: {exc}"
            ) from exc

        if (
            incident.incident_id != candidate["incident_id"]
            or incident.incident_id != request["incident_id"]
            or incident.failure_type != candidate["failure_type"]
        ):
            raise ValueError(
                "Saved incident does not match the approved candidate."
            )

        validator = self.validator
        if validator is None:
            from healing.validation.repair_validator import RepairValidator
            validator = RepairValidator()

        # Always perform a fresh validation after the human decision.
        report = validator.validate(candidate, incident)

        if not isinstance(report, dict):
            raise ValueError("Validator did not return a report object.")

        if (
            report.get("candidate_id") != candidate["candidate_id"]
            or report.get("incident_id") != incident.incident_id
            or report.get("failure_type") != incident.failure_type
        ):
            raise ValueError(
                "Fresh validation report does not match the approved candidate."
            )

        if report.get("status") != "passed":
            return {
                "status": (
                    "needs_human_approval"
                    if report.get("status") == "needs_human_approval"
                    else "blocked"
                ),
                "approval_id": approval_id,
                "approval_consumed": False,
                "reason": (
                    "Fresh validation did not pass. "
                    "The approval remains unused."
                ),
                "validation_report": report,
            }

        # Close the validation-to-execution source-change window.
        if self.source_revision_provider() != request["source_revision"]:
            raise ValueError(
                "Source revision changed during fresh validation. "
                "The approval cannot be consumed."
            )

        recovery_engine = self.recovery_engine

        if recovery_engine is None:
            from healing.recovery.recovery_engine import RecoveryEngine

            recovery_engine = RecoveryEngine(
                approval_store=self.approval_store,
                source_revision_provider=self.source_revision_provider,
            )

        # RecoveryEngine verifies and consumes the one-time approval
        # immediately before proceeding into its recovery pipeline.
        return recovery_engine.recover(
            incident,
            candidate,
            report,
            approval_id=approval_id,
        )
