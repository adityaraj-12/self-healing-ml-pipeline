import json
from copy import deepcopy
from pathlib import Path

import pandas as pd
import pytest
import yaml

from benchmarks.recovery_challenge_v1 import (
    FIXTURE_PATH,
    IncidentPromptView,
    _diagnosis_summary,
    _record_method_row,
    compound_inject_failure,
    load_cases,
)


def test_fixture_has_ten_unique_compound_cases():
    cases = load_cases()
    assert len(cases) == 10
    assert len({case["case_id"] for case in cases}) == 10
    assert sum(case["failure_type"] == "data_quality" for case in cases) == 5
    assert sum(case["failure_type"] == "configuration_error" for case in cases) == 5


def test_every_case_has_explicit_primary_and_secondary_rca_labels():
    expected = {
        "data_quality": "missing_feature_values",
        "configuration_error": "invalid_parameter:C",
    }
    for case in load_cases():
        truth = case["ground_truth"]
        assert truth["expected_primary_root_cause_code"] == expected[case["failure_type"]]
        if case["failure_type"] == "configuration_error":
            assert truth["expected_secondary_invalid_parameters"] == ["max_iter"]


def test_loader_rejects_missing_primary_rca_label(tmp_path):
    payload = yaml.safe_load(FIXTURE_PATH.read_text(encoding="utf-8"))
    payload["cases"][0]["ground_truth"].pop("expected_primary_root_cause_code")
    fixture = tmp_path / "missing_primary_rca.yaml"
    fixture.write_text(yaml.safe_dump(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="expected_primary_root_cause_code"):
        load_cases(fixture)


def test_diagnosis_summary_counts_unique_templates_not_method_rows_or_repeats():
    rows = []
    methods = ("no_healing", "retry_once", "rule_based_gated")
    for repeat in (0, 1):
        for method in methods:
            rows.append({
                "case_id": "data_case",
                "repeat_index": repeat,
                "failure_type": "data_quality",
                "method": method,
                "expected_primary_root_cause_code": "missing_feature_values",
                "predicted_root_cause_code": "missing_feature_values",
            })
            rows.append({
                "case_id": "config_case",
                "repeat_index": repeat,
                "failure_type": "configuration_error",
                "method": method,
                "expected_primary_root_cause_code": "invalid_parameter:C",
                "predicted_root_cause_code": "invalid_parameter:max_iter",
            })

    result = _diagnosis_summary(rows)
    assert result["unique_case_templates"] == 2
    assert result["case_repeat_observations"] == 4
    assert result["method_rows_collapsed"] == 8
    assert result["scored_case_templates"] == 2
    assert result["correct_case_templates"] == 1
    assert result["unscored_case_templates"] == 0
    assert result["accuracy"] == 0.5


def test_diagnosis_summary_marks_missing_or_inconsistent_predictions_unscored():
    rows = [
        {
            "case_id": "data_case",
            "repeat_index": 0,
            "failure_type": "data_quality",
            "method": "no_healing",
            "expected_primary_root_cause_code": "missing_feature_values",
            "predicted_root_cause_code": "missing_feature_values",
        },
        {
            "case_id": "data_case",
            "repeat_index": 0,
            "failure_type": "data_quality",
            "method": "rule_based_gated",
            "expected_primary_root_cause_code": "missing_feature_values",
            "predicted_root_cause_code": None,
        },
    ]
    result = _diagnosis_summary(rows)
    assert result["scored_case_templates"] == 0
    assert result["unscored_case_templates"] == 1
    assert result["accuracy"] is None


def test_record_method_row_populates_family_and_primary_rca_score():
    case = next(
        item for item in load_cases()
        if item["failure_type"] == "data_quality"
    )

    class FakeIncident:
        incident_id = "INC-TEST"
        failure_type = "data_quality"

    correct_rca = type(
        "FakeRCA", (), {"root_cause_code": "missing_feature_values"}
    )()

    row = _record_method_row(
        case,
        FakeIncident(),
        0,
        "no_healing",
        {"status": "failed"},
        rca=correct_rca,
    )

    assert row["failure_family_correct"] is True
    assert row["expected_primary_root_cause_code"] == "missing_feature_values"
    assert row["predicted_root_cause_code"] == "missing_feature_values"
    assert row["diagnosis_correct"] is True

    wrong_rca = type(
        "FakeRCA", (), {"root_cause_code": "invalid_feature_types"}
    )()

    wrong_row = _record_method_row(
        case,
        FakeIncident(),
        0,
        "no_healing",
        {"status": "failed"},
        rca=wrong_rca,
    )
    assert wrong_row["diagnosis_correct"] is False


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


def test_persist_case_rows_flushes_partial_case_records(tmp_path):
    from benchmarks.recovery_challenge_v1 import _persist_case_rows

    path = tmp_path / "partial_case.jsonl"
    rows = [
        {"case_id": "previous", "method": "rule_based_gated"},
        {"case_id": "current", "method": "no_healing"},
        {"case_id": "current", "method": "retry_once"},
    ]

    written = _persist_case_rows(path, rows, 1)
    saved = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
    ]

    assert written == 2
    assert saved == rows[1:]

