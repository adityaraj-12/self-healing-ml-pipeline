import hashlib
import json
from pathlib import Path

import pytest

from benchmarks.failure_family_regression import classify_case
from healing.detector.failure_detector import FailureDetector

ROOT = Path(__file__).resolve().parents[2]
DATA_PATH = ROOT / "benchmarks/data/failure_family_regression_v2.json"
MANIFEST_PATH = ROOT / "benchmarks/data/failure_family_regression_v2_manifest.json"

FIXTURE = json.loads(DATA_PATH.read_text(encoding="utf-8"))
MANIFEST = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_v2_fixture_has_expected_provenance_and_size():
    assert FIXTURE["dataset_id"] == "failure_family_regression_v2"
    assert len(FIXTURE["cases"]) == 55
    assert FIXTURE["provenance"]["inherited_v1_cases"] == 34
    assert FIXTURE["provenance"]["new_v2_cases"] == 21
    assert FIXTURE["provenance"]["external_annotation"] is False
    assert MANIFEST["case_count"] == 55
    assert MANIFEST["dataset_sha256"] == sha256(DATA_PATH)


def test_v2_detector_source_hash_is_locked():
    source = ROOT / "healing/detector/failure_detector.py"
    assert FIXTURE["detector_implementation_sha256"] == sha256(source)
    assert MANIFEST["detector_implementation_sha256"] == sha256(source)


@pytest.mark.parametrize(
    "case",
    FIXTURE["cases"],
    ids=lambda case: case["case_id"],
)
def test_v2_regression_case(case):
    result = classify_case(FailureDetector(), case)
    assert result["failure_type"] == case["expected"], (
        f"{case['case_id']}: expected {case['expected']}, "
        f"got {result['failure_type']}; evidence={result.get('evidence')}"
    )


@pytest.mark.parametrize(
    "case_id",
    [
        "dependency_cannot_import_name",
        "dependency_dll_load",
        "dependency_import_failed",
        "import_v2_nested_module_ambiguous",
        "import_v2_relative_without_parent",
        "import_v2_circular_partial",
        "import_v2_not_package",
        "import_v2_namespace_package",
        "import_v2_concurrent_import",
        "import_v2_abi_mismatch",
    ],
)
def test_ambiguous_import_cases_abstain(case_id):
    case = next(row for row in FIXTURE["cases"] if row["case_id"] == case_id)
    result = classify_case(FailureDetector(), case)
    assert result["failure_type"] == "unknown_runtime_failure"
    assert result["abstained"] is True
