import json
import pytest
from copy import deepcopy
from types import SimpleNamespace

from healing.repair.llm_repair_generator import LLMRepairGenerator


INCIDENT_SENTINEL = "PROMPT_LEAK_SENTINEL_INCIDENT_94F2"
RCA_SENTINEL = "PROMPT_LEAK_SENTINEL_RCA_17C8"


class FakeIncident:
    def __init__(self):
        self.incident_id = "INC-PROMPT-SAFETY"
        self.failure_type = "data_quality"
        self.error_message = "Input contains missing values"
        self.pipeline_config = {}
        self.payload = {
            "incident_id": self.incident_id,
            "failure_type": self.failure_type,
            "error_message": self.error_message,
            "context": {
                "failure_injection": {
                    "case_id": "synthetic-case-17",
                    "ground_truth": {
                        "expected_root_cause": INCIDENT_SENTINEL,
                    },
                },
                "failure_detection": {
                    "evidence": ["incident-diagnostic-evidence-retained"],
                    "abstained": False,
                },
            },
        }
        self.context = self.payload["context"]

    def to_dict(self):
        return deepcopy(self.payload)


class FakeRCA:
    def __init__(self):
        self.root_cause_code = "missing_feature_values"
        self.payload = {
            "root_cause_code": self.root_cause_code,
            "evidence": ["rca-diagnostic-evidence-retained"],
            "metadata": {
                "ground_truth": {
                    "expected_root_cause": RCA_SENTINEL,
                },
            },
        }

    def to_dict(self):
        return deepcopy(self.payload)


class FakeResponse:
    def __init__(self):
        content = {
            "action": "impute_missing_values",
            "parameters": {
                "column_scope": "columns_with_missing_values",
                "numeric_strategy": "median",
                "categorical_strategy": "most_frequent",
                "exclude_target_column": True,
            },
            "rationale": "Synthetic offline regression response",
            "evidence": ["missing-value evidence"],
            "validation_checks": ["check that target values remain unchanged"],
            "risks": ["imputation may affect feature distributions"],
            "requires_human_approval": False,
        }
        self.choices = [
            SimpleNamespace(
                message=SimpleNamespace(content=json.dumps(content))
            )
        ]


def test_llm_request_recursively_excludes_ground_truth_without_mutation(
    monkeypatch,
):
    monkeypatch.delenv("SHMLP_LLM_IO_LOG_PATH", raising=False)

    incident = FakeIncident()
    rca = FakeRCA()
    captured_requests = []

    def fake_create(**request):
        captured_requests.append(request)
        return FakeResponse()

    generator = LLMRepairGenerator.__new__(LLMRepairGenerator)
    generator.model = "offline-test-model"
    generator.client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=fake_create)
        )
    )

    candidate = generator.generate(incident, rca)

    assert candidate.action == "impute_missing_values"
    assert len(captured_requests) == 1

    request_text = json.dumps(captured_requests[0], sort_keys=True)

    # Neither incident nor RCA evaluation labels may reach the provider.
    assert INCIDENT_SENTINEL not in request_text
    assert RCA_SENTINEL not in request_text
    assert "ground_truth" not in request_text.casefold()

    # Legitimate diagnosis and runtime evidence must remain available.
    assert "synthetic-case-17" in request_text
    assert "incident-diagnostic-evidence-retained" in request_text
    assert "rca-diagnostic-evidence-retained" in request_text
    assert "missing_feature_values" in request_text

    # Sanitization must not mutate the original internal research records.
    assert (
        incident.payload["context"]["failure_injection"]["ground_truth"]
        ["expected_root_cause"]
        == INCIDENT_SENTINEL
    )
    assert (
        rca.payload["metadata"]["ground_truth"]["expected_root_cause"]
        == RCA_SENTINEL
    )


def _review_test_plan(failure_type, requested_review):
    if failure_type == "dependency_error":
        action = "verify_dependency"
        parameters = {
            "missing_module": "missing_pkg",
            "automatic_install": False,
        }
        error_message = "No module named 'missing_pkg'"
    else:
        action = "impute_missing_values"
        parameters = {
            "column_scope": "columns_with_missing_values",
            "numeric_strategy": "median",
            "categorical_strategy": "most_frequent",
            "exclude_target_column": True,
        }
        error_message = "Input contains missing values"

    incident = SimpleNamespace(
        failure_type=failure_type,
        error_message=error_message,
        pipeline_config={},
        context={},
    )

    plan = {
        "action": action,
        "parameters": parameters,
        "rationale": "Synthetic approval regression test",
        "evidence": ["synthetic evidence"],
        "validation_checks": ["synthetic validation"],
        "risks": ["synthetic risk"],
        "requires_human_approval": requested_review,
    }

    return incident, plan


@pytest.mark.parametrize(
    "failure_type,requested,policy_required,effective",
    [
        ("data_quality", True, False, True),
        ("data_quality", False, False, False),
        ("dependency_error", False, True, True),
        ("dependency_error", True, True, True),
    ],
)
def test_llm_plan_validation_preserves_review_signals(
    failure_type, requested, policy_required, effective
):
    generator = LLMRepairGenerator.__new__(LLMRepairGenerator)
    incident, plan = _review_test_plan(failure_type, requested)

    validated = generator._validate_plan(incident, plan)

    assert validated["generator_requests_human_review"] is requested
    assert validated["policy_requires_human_approval"] is policy_required
    assert validated["requires_human_approval"] is effective


def test_llm_plan_validation_rejects_non_boolean_review_request():
    generator = LLMRepairGenerator.__new__(LLMRepairGenerator)
    incident, plan = _review_test_plan("data_quality", "false")

    with pytest.raises(ValueError, match="must be a boolean"):
        generator._validate_plan(incident, plan)


def test_llm_cannot_inject_system_policy_decision():
    generator = LLMRepairGenerator.__new__(LLMRepairGenerator)
    incident, plan = _review_test_plan("data_quality", False)

    plan["policy_requires_human_approval"] = False

    with pytest.raises(ValueError, match="Unrecognized repair-plan fields"):
        generator._validate_plan(incident, plan)
