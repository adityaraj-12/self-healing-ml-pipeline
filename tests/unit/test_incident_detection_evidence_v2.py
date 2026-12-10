import sys
import types

from healing.incidents.context_builder import ContextBuilder
from healing.incidents.incident_builder import IncidentBuilder


def test_context_builder_captures_missing_module_and_traceback(monkeypatch):
    parent = types.ModuleType("v2_evidence_parent")
    parent.__file__ = "/tmp/v2_evidence_parent.py"
    monkeypatch.setitem(sys.modules, "v2_evidence_parent", parent)

    try:
        raise ModuleNotFoundError(
            "No module named 'v2_evidence_parent.child'",
            name="v2_evidence_parent.child",
        )
    except ModuleNotFoundError as exc:
        context = ContextBuilder().build(
            exception=exc,
            monitor_state={"current_stage": "initialization"},
            config={"model": {}, "split": {}},
        )

    evidence = context["import_evidence"]

    assert evidence["missing_module"] == "v2_evidence_parent.child"
    assert evidence["parent_module"] == "v2_evidence_parent"
    assert evidence["parent_module_loaded"] is True
    assert evidence["parent_is_package"] is False
    assert evidence["non_package_parent_module"] == "v2_evidence_parent"

    frames = context["exception"]["traceback_frames"]
    assert frames
    assert len(frames) <= 8
    assert all(set(frame) == {"file", "function", "line"} for frame in frames)
    assert all("/" not in frame["file"] for frame in frames)


def test_context_builder_does_not_invent_missing_module():
    context = ContextBuilder().build(
        exception=ValueError("Invalid parameter C"),
        monitor_state={"current_stage": "model_training"},
        config={"model": {"name": "test_model"}, "split": {}},
    )

    assert context["import_evidence"]["missing_module"] is None
    assert context["import_evidence"]["parent_module_loaded"] is False


def test_context_builder_preserves_existing_context_fields():
    context = ContextBuilder().build(
        exception=ValueError("Schema mismatch"),
        monitor_state={"current_stage": "feature_validation"},
        config={
            "model": {"name": "model_a"},
            "split": {"test_size": 0.2},
        },
        failure_type="schema_change",
        failure_case_id="case_1",
        failure_parameters={"column": "x"},
        ground_truth={"failure_type": "schema_change"},
        repeat_index=2,
    )

    assert context["runtime"]["current_stage"] == "feature_validation"
    assert context["failure_injection"]["case_id"] == "case_1"
    assert context["failure_injection"]["repeat_index"] == 2
    assert context["failure_injection"]["ground_truth"]["failure_type"] == "schema_change"
    assert context["model"]["name"] == "model_a"
    assert context["split"]["test_size"] == 0.2


def test_incident_builder_persists_detection_evidence():
    original_context = {
        "runtime": {"current_stage": "initialization"},
        "import_evidence": {"missing_module": "feature_store_client"},
    }

    detection = {
        "failure_type": "unknown_runtime_failure",
        "confidence": 0.35,
        "reason": "Ambiguous import evidence",
        "evidence": ["import_exception_without_missing_dependency_proof"],
        "abstained": True,
    }

    incident = IncidentBuilder().build(
        detection=detection,
        exception=ImportError("Cannot import component"),
        stage="initialization",
        config={"model": {"name": "test_model"}},
        context=original_context,
    )

    stored = incident.context["failure_detection"]

    assert stored["failure_type"] == "unknown_runtime_failure"
    assert stored["confidence"] == 0.35
    assert stored["reason"] == "Ambiguous import evidence"
    assert stored["evidence"] == [
        "import_exception_without_missing_dependency_proof"
    ]
    assert stored["abstained"] is True

    # The original mapping remains unchanged.
    assert "failure_detection" not in original_context
    assert incident.context["import_evidence"]["missing_module"] == "feature_store_client"


def test_incident_builder_handles_legacy_detection_result():
    incident = IncidentBuilder().build(
        detection={
            "failure_type": "schema_change",
            "confidence": 0.95,
        },
        exception=ValueError("Schema mismatch"),
        stage="preprocessing",
        config={"model": {}},
        context={},
    )

    assert incident.context["failure_detection"]["evidence"] == []
    assert incident.context["failure_detection"]["abstained"] is False
