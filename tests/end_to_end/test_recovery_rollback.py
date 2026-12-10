import numpy as np
import pytest
from pathlib import Path
from types import SimpleNamespace

import healing.recovery.recovery_engine as recovery_module
import healing.validation.repair_validator as validation_module

from healing.rca.rule_based_rca import RuleBasedRCA
from healing.repair.repair_generator import RepairGenerator
from healing.repair.repair_policy import enforce_repair_policy
from healing.validation.repair_validator import RepairValidator
from healing.recovery.recovery_engine import RecoveryEngine


@pytest.mark.parametrize("preexisting", [True, False])
def test_recovery_rolls_back_partial_artifact_publication(
    monkeypatch, tmp_path, preexisting
):
    validator = RepairValidator()
    engine = RecoveryEngine()
    monkeypatch.chdir(tmp_path)

    def inject_one_missing_value(failure_type, x, config):
        changed = x.copy(deep=True)
        if failure_type == "data_quality":
            changed.iloc[0, 0] = np.nan
        return changed, config

    monkeypatch.setattr(
        validation_module, "inject_failure", inject_one_missing_value
    )
    monkeypatch.setattr(
        recovery_module, "inject_failure", inject_one_missing_value
    )

    incident = SimpleNamespace(
        incident_id="INC-ROLLBACK-TEST",
        failure_type="data_quality",
        error_message="Input contains NaN values",
        context={
            "failure_injection": {
                "parameters": {
                    "fraction": 0.05,
                    "random_seed": 42,
                }
            }
        },
    )

    rca = RuleBasedRCA().analyze(incident)
    candidate = enforce_repair_policy(
        RepairGenerator().generate(incident, rca).to_dict()
    )
    report = validator.validate(candidate, incident)
    assert report["status"] == "passed", report

    output_dir = (
        tmp_path
        / "artifacts"
        / "recovered"
        / incident.incident_id
        / candidate["candidate_id"]
    )
    output_dir.mkdir(parents=True)

    model_path = output_dir / "model.joblib"
    metrics_path = output_dir / "metrics.json"
    unrelated_path = output_dir / "unrelated.txt"
    unrelated_path.write_text("leave untouched", encoding="utf-8")

    original_model = b"previous-model-artifact"
    original_metrics = '{"previous": true}'

    if preexisting:
        model_path.write_bytes(original_model)
        metrics_path.write_text(original_metrics, encoding="utf-8")

    def fail_metrics_write(*args, **kwargs):
        raise OSError("injected metrics publication failure")

    monkeypatch.setattr(recovery_module.json, "dump", fail_metrics_write)

    result = engine.recover(incident, candidate, report)

    assert result["status"] == "failed"
    assert result["error_type"] == "OSError"
    assert "injected metrics publication failure" in result["error"]

    if preexisting:
        assert model_path.read_bytes() == original_model
        assert metrics_path.read_text(encoding="utf-8") == original_metrics
    else:
        assert not model_path.exists()
        assert not metrics_path.exists()

    assert unrelated_path.read_text(encoding="utf-8") == "leave untouched"
