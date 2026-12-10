from copy import deepcopy
from pathlib import Path

import pandas as pd
import pytest
import yaml

from benchmarks.recovery_challenge_v1 import (
    FIXTURE_PATH,
    IncidentPromptView,
    compound_inject_failure,
    load_cases,
)


def test_fixture_has_ten_unique_compound_cases():
    cases = load_cases()
    assert len(cases) == 10
    assert len({case["case_id"] for case in cases}) == 10
    assert sum(case["failure_type"] == "data_quality" for case in cases) == 5
    assert sum(case["failure_type"] == "configuration_error" for case in cases) == 5


def test_every_case_contains_multiple_fault_parameters():
    for case in load_cases():
        if case["failure_type"] == "data_quality":
            assert len(case["parameters"]["columns"]) >= 2
        else:
            assert {item["parameter"] for item in case["parameters"]["changes"]} == {"C", "max_iter"}


def test_config_challenge_rejects_a_value_that_is_not_actually_invalid(tmp_path):
    payload = yaml.safe_load(FIXTURE_PATH.read_text(encoding="utf-8"))
    payload["cases"][5]["parameters"]["changes"][0]["invalid_value"] = 0.5
    fixture = tmp_path / "invalid_challenge.yaml"
    fixture.write_text(yaml.safe_dump(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="does not actually invalidate C"):
        load_cases(fixture)


def test_incident_prompt_view_removes_ground_truth_without_mutating_incident():
    class FakeIncident:
        incident_id = "INC-TEST"
        failure_type = "data_quality"

        def __init__(self):
            self.payload = {
                "incident_id": self.incident_id,
                "failure_type": self.failure_type,
                "context": {
                    "failure_injection": {
                        "case_id": "rcv1_data_01",
                        "parameters": {"columns": ["mean radius", "worst texture"]},
                        "ground_truth": {"expected_failure_family": "data_quality"},
                    }
                },
            }

        def to_dict(self):
            return deepcopy(self.payload)

    incident = FakeIncident()
    prompt_view = IncidentPromptView(incident)
    result = prompt_view.to_dict()

    assert result["context"]["failure_injection"]["case_id"] == "rcv1_data_01"
    assert result["context"]["failure_injection"]["parameters"] == {
        "columns": ["mean radius", "worst texture"]
    }
    assert "ground_truth" not in result["context"]["failure_injection"]
    assert "ground_truth" in incident.payload["context"]["failure_injection"]
    assert prompt_view.incident_id == "INC-TEST"


def test_compound_data_injection_changes_each_declared_column_deterministically():
    frame = pd.DataFrame({
        "mean radius": range(100),
        "worst texture": range(100, 200),
        "untouched": range(200, 300),
    })
    original = frame.copy(deep=True)
    config = {
        "failures": {
            "data_quality": {
                "columns": [
                    {"column": "mean radius", "missing_fraction": 0.20, "random_seed": 11},
                    {"column": "worst texture", "missing_fraction": 0.30, "random_seed": 12},
                ]
            }
        }
    }

    changed_a, returned_config_a = compound_inject_failure("data_quality", frame, config)
    changed_b, _ = compound_inject_failure("data_quality", frame, config)

    assert changed_a["mean radius"].isna().sum() == 20
    assert changed_a["worst texture"].isna().sum() == 30
    assert changed_a["untouched"].isna().sum() == 0
    pd.testing.assert_frame_equal(changed_a, changed_b)
    pd.testing.assert_frame_equal(frame, original)
    assert returned_config_a is config


def test_compound_configuration_injection_applies_both_parameters_without_mutating_source():
    frame = pd.DataFrame({"x": [1.0, 2.0]})
    config = {
        "model": {"C": 1.0, "max_iter": 1000},
        "failures": {
            "configuration_error": {
                "changes": [
                    {"parameter": "C", "invalid_value": 0.0},
                    {"parameter": "max_iter", "invalid_value": -1},
                ]
            }
        },
    }
    original = deepcopy(config)

    same_frame, changed_config = compound_inject_failure("configuration_error", frame, config)

    assert same_frame is frame
    assert changed_config["model"] == {"C": 0.0, "max_iter": -1}
    assert config == original


def test_data_case_columns_are_checked_against_dataset(tmp_path):
    payload = yaml.safe_load(FIXTURE_PATH.read_text(encoding="utf-8"))
    payload["cases"][0]["parameters"]["columns"][0]["column"] = "not_a_real_feature"
    # Use a separate fixture path; all other fixture validation stays active.
    fixture = tmp_path / "invalid_recovery_challenge.yaml"
    fixture.write_text(yaml.safe_dump(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="Unknown feature columns"):
        load_cases(fixture)
