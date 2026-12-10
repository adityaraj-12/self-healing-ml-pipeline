import pytest

from healing.detector.failure_detector import FailureDetector
from healing.detector.runtime_detector import is_dependency_failure
from healing.detector.schema_detector import is_schema_failure
from healing.detector.data_quality_detector import is_data_quality_failure
from healing.detector.config_detector import is_configuration_failure


def detect(exception, context=None):
    return FailureDetector().detect(exception, context or {})


def test_explicit_top_level_missing_module_is_dependency():
    result = detect(ModuleNotFoundError("No module named 'feature_store_client'"))
    assert result["failure_type"] == "dependency_error"
    assert result["abstained"] is False
    assert "top_level_module_missing" in result["evidence"]


@pytest.mark.parametrize(
    "exception",
    [
        ImportError("cannot import name 'PipelineClient' from 'ml_pipeline_sdk'"),
        ImportError("Cannot import required component"),
        ImportError("Failed to import optional runtime extension"),
        ImportError("DLL load failed while importing _native_ops"),
        ModuleNotFoundError("No module named 'package.submodule'"),
        ImportError("partially initialized module 'x' most likely due to a circular import"),
        ImportError("attempted relative import with no known parent package"),
        ImportError("module is not a package"),
        ImportError("undefined symbol: _ZN4test"),
    ],
)
def test_ambiguous_imports_abstain(exception):
    result = detect(exception)
    assert result["failure_type"] == "unknown_runtime_failure"
    assert result["abstained"] is True
    assert result["evidence"]


def test_import_context_can_force_abstention():
    exception = ModuleNotFoundError("No module named 'parent.child'")
    result = detect(
        exception,
        {"import_evidence": {"non_package_parent_module": "parent"}},
    )
    assert result["failure_type"] == "unknown_runtime_failure"
    assert result["abstained"] is True


@pytest.mark.parametrize(
    "exception",
    [
        OSError("libcustom_runtime.so: shared object file not found"),
        OSError("libnative.so: cannot open shared object file: No such file or directory"),
        RuntimeError("Dependency conflict: installed library version is incompatible"),
    ],
)
def test_explicit_binary_or_version_dependency(exception):
    assert detect(exception)["failure_type"] == "dependency_error"


@pytest.mark.parametrize(
    "message",
    [
        "Schema mismatch: expected 30 feature columns but received 29",
        "X has 29 features, but model is expecting 30",
        "Feature dimension mismatch during model inference",
        "Feature names must match those that were passed during fit",
    ],
)
def test_schema_and_feature_dimension_evidence(message):
    assert detect(ValueError(message))["failure_type"] == "schema_change"


def test_generic_key_error_abstains():
    result = detect(KeyError("artifact_id"))
    assert result["failure_type"] == "unknown_runtime_failure"
    assert result["abstained"] is True


def test_feature_key_error_is_schema_evidence():
    assert detect(KeyError("feature_17"))["failure_type"] == "schema_change"


@pytest.mark.parametrize(
    "exception",
    [
        ValueError("Target contains missing values"),
        ValueError("Nullable target encountered during training"),
        TypeError("boolean value of NA is ambiguous"),
        TypeError("Expected NAType but got a numeric value"),
        ValueError("Input contains <NA> values"),
        ValueError("Cannot convert float NaN to integer"),
        ValueError("Input contains infinity"),
    ],
)
def test_nullable_and_invalid_data_evidence(exception):
    assert detect(exception)["failure_type"] == "data_quality"


@pytest.mark.parametrize(
    "exception",
    [
        TypeError("__init__() got an unexpected keyword argument 'warm_start_mode'"),
        ValueError("Unknown parameter max_leaves"),
        ValueError("Unsupported parameter max_leaves in this estimator"),
        ValueError("Invalid configuration: n_estimators cannot be zero"),
    ],
)
def test_invalid_configuration_evidence(exception):
    assert detect(exception)["failure_type"] == "configuration_error"


def test_injected_ground_truth_does_not_change_classification():
    exception = ValueError("Remote request timed out after 30 seconds")
    context = {
        "runtime": {"current_stage": "data_loading"},
        "failure_injection": {
            "requested_type": "schema_change",
            "ground_truth": {"failure_type": "schema_change"},
        },
    }
    result = detect(exception, context)
    assert result["failure_type"] == "unknown_runtime_failure"
    assert result["abstained"] is True


def test_unknown_result_contains_audit_fields():
    result = detect(RuntimeError("unrecognized internal error"))
    assert {
        "failure_type", "confidence", "reason", "evidence", "abstained"
    } <= set(result)
    assert isinstance(result["evidence"], list)
    assert result["abstained"] is True


def test_helper_detectors_share_the_conservative_policy():
    assert not is_dependency_failure(ImportError("cannot import name 'X'"))
    assert not is_dependency_failure(ImportError("DLL load failed while importing X"))
    assert is_dependency_failure(ModuleNotFoundError("No module named 'missing_pkg'"))

    assert is_schema_failure(KeyError("feature_2"))
    assert not is_schema_failure(KeyError("artifact_id"))

    assert is_data_quality_failure(ValueError("Target contains missing values"))
    assert is_configuration_failure(ValueError("Unknown parameter x"))
