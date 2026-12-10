import json
from pathlib import Path

from benchmarks.public_source_posthoc_rca_v2 import metrics

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "benchmarks/data/rca_public_source_posthoc_v2.json"


def test_dataset_has_expected_cohorts_and_no_duplicate_ids():
    data = json.loads(DATA.read_text(encoding="utf-8"))
    cases = data["cases"]
    ids = [c["case_id"] for c in cases]
    assert len(ids) == len(set(ids))
    assert sum(c["include_primary_metrics"] for c in cases) == 13
    assert sum(c["cohort"] == "legacy_v1_overlap" for c in cases) == 6
    assert sum(c["cohort"] == "newly_added" for c in cases) == 7
    assert len(data["diagnostic_only_cases"]) == 1
    assert len(data["out_of_scope_non_exception_events"]) == 5


def test_every_scored_case_has_source_and_evidence_fields():
    data = json.loads(DATA.read_text(encoding="utf-8"))
    for row in data["cases"]:
        if row["include_primary_metrics"]:
            assert row["source_url"].startswith("https://github.com/")
            assert row["exception_type"]
            assert row["evidence_text"]
            assert row["runtime_stage"]
            assert row["reference_failure_family"]
            assert row["reference_root_cause_code"]


def test_metrics_counts_accuracy_confusion_and_macro_f1():
    result = metrics(["a", "a", "b"], ["a", "b", "b"])
    assert result["n"] == 3
    assert result["correct"] == 2
    assert result["accuracy"] == round(2 / 3, 4)
    assert result["confusion_matrix"]["a"]["b"] == 1
    assert result["confusion_matrix"]["b"]["b"] == 1
    assert result["macro_f1"] is not None
