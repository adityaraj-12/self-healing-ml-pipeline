from datetime import datetime, timezone
from uuid import uuid4

from .incident import Incident


class IncidentBuilder:
    """Create incidents while retaining the detector's audit evidence."""

    @staticmethod
    def _detection_summary(detection):
        evidence = detection.get("evidence", [])
        if not isinstance(evidence, (list, tuple)):
            evidence = []

        return {
            "failure_type": detection.get(
                "failure_type", "unknown_runtime_failure"
            ),
            "confidence": detection.get("confidence", 0.0),
            "reason": detection.get("reason", ""),
            "evidence": list(evidence),
            "abstained": bool(detection.get("abstained", False)),
        }

    def build(
        self,
        detection,
        exception,
        stage,
        config,
        context,
    ):
        # Copy the outer mapping so incident enrichment does not mutate the
        # caller's context object.
        incident_context = dict(context) if isinstance(context, dict) else {}
        incident_context["failure_detection"] = self._detection_summary(
            detection
        )

        return Incident(
            incident_id=f"INC-{uuid4().hex[:8].upper()}",
            timestamp=datetime.now(timezone.utc).isoformat(),
            failure_type=detection["failure_type"],
            confidence=detection["confidence"],
            stage=stage,
            exception_type=type(exception).__name__,
            error_message=str(exception),
            severity="high",
            pipeline_config=config.get("model", {}),
            context=incident_context,
        )
