import hashlib
import importlib.util
import json
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "release_preflight_test_module",
    ROOT / "tools/release_preflight.py",
)
preflight = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(preflight)


def build_run(tmp_path, monkeypatch):
    run_name = "test_run"
    run_id = "20261031_120000_000000"
    base = tmp_path / preflight.BASE / run_name
    base.mkdir(parents=True)

    monkeypatch.setattr(
        preflight,
        "SOURCES",
        tuple(f"fixture/source_{i}.py" for i in range(9)),
    )

    hashes = {}
    for name in preflight.SOURCES:
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# fixture {name}\n", encoding="utf-8")
        hashes[name] = hashlib.sha256(p.read_bytes()).hexdigest()

    monkeypatch.setattr(
        preflight,
        "git_commit_exists",
        lambda root, commit: True,
    )
    monkeypatch.setattr(
        preflight,
        "git_blob_sha",
        lambda root, relative_path, commit: hashes.get(relative_path),
    )

    expected = {}
    for family in (
        "schema_change",
        "data_quality",
        "configuration_error",
        "dependency_error",
    ):
        prefix = {
            "schema_change": "schema",
            "data_quality": "data",
            "configuration_error": "config",
            "dependency_error": "dependency",
        }[family]
        for i in range(1, 9):
            expected[f"{prefix}_{i:02d}"] = family

    action = {
        "schema_change": "rename_column",
        "data_quality": "impute_missing_values",
        "configuration_error": "restore_configuration",
        "dependency_error": "verify_dependency",
    }

    rows = []
    for case_id, family in expected.items():
        for method in preflight.METHODS:
            status = (
                "needs_human_approval"
                if family == "dependency_error"
                else "recovered"
            )
            candidate_id = f"candidate-{case_id}"
            row = {
                "case_id": case_id,
                "incident_id": f"incident-{case_id}",
                "failure_type": family,
                "method": method,
                "repeat_index": 0,
                "candidate_id": candidate_id,
                "candidate_action": action[family],
                "llm_generation_seconds": (
                    0.2 if method in (
                        "llm_direct_isolated",
                        "llm_validated",
                    ) else None
                ),
                "result": {
                    "status": status,
                    "method_duration_seconds": 0.1,
                },
            }
            rows.append(row)

    raw_name = f"repeated_trials_{run_id}.jsonl"
    summary_name = f"repeated_trials_summary_{run_id}.json"
    manifest_name = f"llm_run_manifest_{run_id}.json"
    capture_name = "llm_io.jsonl"

    (base / raw_name).write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )
    (base / "console.log").write_text("fixture console\n", encoding="utf-8")

    capture_rows = [{"status": "response_received"}]
    (base / capture_name).write_text(
        "".join(json.dumps(row) + "\n" for row in capture_rows),
        encoding="utf-8",
    )

    methods = {
        method: {
            "cases": 32,
            "recovered": 24,
            "human_review_required": 8,
            "mean_method_duration_seconds": 0.1,
        }
        for method in preflight.METHODS
    }

    summary = {
        "trial_records": 96,
        "total_cases": 32,
        "methods": methods,
        "llm_run_manifest": manifest_name,
        "run_metadata": {
            "run_id": run_id,
            "run_status": "completed",
            "stop_reason": None,
            "repeats_requested": 1,
            "scenario_templates_requested": 32,
            "planned_case_executions": 32,
            "completed_case_executions": 32,
            "planned_trial_records": 96,
            "written_trial_records": 96,
            "completion_fraction": 1.0,
            "case_execution_errors": 0,
            "capture_filename": capture_name,
            "raw_results_filename": raw_name,
            "manifest_filename": manifest_name,
            "capture_audit": {
                "capture_filename": capture_name,
                "records": 1,
                "malformed_jsonl_lines": 0,
                "status_counts": {"response_received": 1},
            },
        },
    }

    manifest = {
        "git_commit": "fixture-commit",
        "source_sha256": hashes,
        "benchmark_settings": {
            "runner": "benchmarks.repeated_trials",
            "run_id": run_id,
            "repeats_requested": 1,
            "scenario_count": 32,
            "selected_case_ids": list(expected),
            "expected_trial_records": 96,
            "capture_filename": capture_name,
            "raw_result_filename": raw_name,
            "summary_filename": summary_name,
        },
    }

    (base / summary_name).write_text(
        json.dumps(summary), encoding="utf-8"
    )
    (base / manifest_name).write_text(
        json.dumps(manifest), encoding="utf-8"
    )

    return base, expected, rows, summary, manifest, raw_name, summary_name, manifest_name


def rewrite_jsonl(path, rows):
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )


def rewrite_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def test_audit_run_accepts_complete_historical_contract(tmp_path, monkeypatch):
    base, expected, *_ = build_run(tmp_path, monkeypatch)
    result = preflight.audit_run(tmp_path, "test_run", expected)

    assert result["status"] == "ok"
    assert all(result["checks"].values())


def test_audit_run_rejects_unexpected_repeat_index(tmp_path, monkeypatch):
    base, expected, rows, *_ = build_run(tmp_path, monkeypatch)
    rows[0]["repeat_index"] = 1
    rewrite_jsonl(next(base.glob("repeated_trials_*.jsonl")), rows)

    result = preflight.audit_run(tmp_path, "test_run", expected)

    assert result["status"] == "check_failed"
    assert not result["checks"]["repeat_index_is_exactly_zero"]
    assert not result["checks"]["exact_case_repeat_method_grid"]


def test_audit_run_rejects_case_family_not_in_scenario_yaml(tmp_path, monkeypatch):
    base, expected, rows, *_ = build_run(tmp_path, monkeypatch)
    for row in rows:
        if row["case_id"] == "schema_01":
            row["failure_type"] = "dependency_error"
    rewrite_jsonl(next(base.glob("repeated_trials_*.jsonl")), rows)

    result = preflight.audit_run(tmp_path, "test_run", expected)

    assert result["status"] == "check_failed"
    assert not result["checks"]["case_family_mapping_matches_scenario_yaml"]


def test_audit_run_rejects_manifest_run_id_mismatch(tmp_path, monkeypatch):
    base, expected, _, _, manifest, *_ = build_run(tmp_path, monkeypatch)
    manifest["benchmark_settings"]["run_id"] = "wrong-run-id"
    rewrite_json(next(base.glob("llm_run_manifest_*.json")), manifest)

    result = preflight.audit_run(tmp_path, "test_run", expected)

    assert result["status"] == "check_failed"
    assert not result["checks"]["completed_run_and_artifact_linkage"]


def test_audit_run_rejects_capture_summary_mismatch(tmp_path, monkeypatch):
    base, expected, _, summary, *_ = build_run(tmp_path, monkeypatch)
    summary["run_metadata"]["capture_audit"]["records"] = 999
    rewrite_json(next(base.glob("repeated_trials_summary_*.json")), summary)

    result = preflight.audit_run(tmp_path, "test_run", expected)

    assert result["status"] == "check_failed"
    assert not result["checks"]["summary_capture_audit_matches_raw_capture"]

def test_audit_run_reports_worktree_divergence_without_invalidating_head_provenance(
    tmp_path, monkeypatch
):
    base, expected, *_ = build_run(tmp_path, monkeypatch)
    source = preflight.SOURCES[0]

    (tmp_path / source).write_text(
        "# changed working tree version\\n", encoding="utf-8"
    )

    result = preflight.audit_run(tmp_path, "test_run", expected)

    assert result["status"] == "ok"
    assert result["checks"]["nine_manifest_source_hashes_match_reference_commit"]
    assert result["working_tree_source_divergences"] == [source]


def test_audit_run_rejects_manifest_source_hash_that_differs_from_head(
    tmp_path, monkeypatch
):
    base, expected, *_ = build_run(tmp_path, monkeypatch)

    monkeypatch.setattr(
        preflight,
        "git_blob_sha",
        lambda root, relative_path, commit: "0" * 64,
    )

    result = preflight.audit_run(tmp_path, "test_run", expected)

    assert result["status"] == "check_failed"
    assert not result["checks"]["nine_manifest_source_hashes_match_reference_commit"]


def test_audit_run_uses_explicit_reconstructed_commit_when_manifest_has_none(
    tmp_path, monkeypatch
):
    base, expected, _, _, manifest, *_ = build_run(tmp_path, monkeypatch)
    manifest.pop("git_commit")
    rewrite_json(next(base.glob("llm_run_manifest_*.json")), manifest)

    result = preflight.audit_run(
        tmp_path,
        "test_run",
        expected,
        historical_source_commit="807a9471a23da437e2a38f59056b1235ac4aeaae",
    )

    assert result["status"] == "ok"
    assert not result["manifest_git_commit_present"]
    assert result["source_hash_reference_kind"] == "reconstructed_cli"
    assert result["source_hash_reference_commit"] == (
        "807a9471a23da437e2a38f59056b1235ac4aeaae"
    )
    assert result["checks"]["nine_manifest_source_hashes_match_reference_commit"]


def test_audit_run_prefers_manifest_recorded_commit_over_cli_fallback(
    tmp_path, monkeypatch
):
    base, expected, *_ = build_run(tmp_path, monkeypatch)

    result = preflight.audit_run(
        tmp_path,
        "test_run",
        expected,
        historical_source_commit="b" * 40,
    )

    assert result["status"] == "ok"
    assert result["source_hash_reference_kind"] == "manifest_recorded"
    assert result["source_hash_reference_commit"] == "fixture-commit"


def test_audit_run_rejects_unavailable_reconstructed_commit(
    tmp_path, monkeypatch
):
    base, expected, _, _, manifest, *_ = build_run(tmp_path, monkeypatch)
    manifest.pop("git_commit")
    rewrite_json(next(base.glob("llm_run_manifest_*.json")), manifest)
    monkeypatch.setattr(
        preflight,
        "git_commit_exists",
        lambda root, commit: False,
    )

    result = preflight.audit_run(
        tmp_path,
        "test_run",
        expected,
        historical_source_commit="807a9471a23da437e2a38f59056b1235ac4aeaae",
    )

    assert result["status"] == "check_failed"
    assert not result["checks"]["nine_manifest_source_hashes_match_reference_commit"]
    assert not result["source_hash_reference_commit_exists"]


# Additional V2 regression coverage.

@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("candidate_id", "different-candidate"),
        ("candidate_action", "different-action"),
        ("llm_generation_seconds", 0.3),
        ("result.status", "needs_human_approval"),
    ],
)
def test_audit_run_rejects_mismatched_paired_llm_metadata(
    tmp_path, monkeypatch, field, bad_value
):
    base, expected, rows, *_ = build_run(tmp_path, monkeypatch)

    validated = next(
        row for row in rows
        if row["case_id"] == "schema_01"
        and row["method"] == "llm_validated"
    )

    if field == "result.status":
        validated["result"]["status"] = bad_value
    else:
        validated[field] = bad_value

    rewrite_jsonl(next(base.glob("repeated_trials_*.jsonl")), rows)

    result = preflight.audit_run(tmp_path, "test_run", expected)

    assert result["status"] == "check_failed"
    assert not result["checks"][
        "paired_candidate_action_generation_and_outcome"
    ]


def _write_lock_fixture(
    root,
    *,
    alpha_version="1.0",
    alpha_hash="a" * 64,
):
    (root / "requirements.txt").write_text(
        "alpha==1.0\n", encoding="utf-8"
    )
    (root / "requirements-llm.txt").write_text(
        "beta==2.0\n", encoding="utf-8"
    )

    lines = [f"alpha=={alpha_version}"]
    if alpha_hash is not None:
        lines.append(f"    --hash=sha256:{alpha_hash}")

    lines.extend([
        "beta==2.0",
        f"    --hash=sha256:{'b' * 64}",
    ])

    (root / "requirements-llm.lock.txt").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


def test_audit_lock_accepts_pinned_hashed_dependencies(tmp_path):
    _write_lock_fixture(tmp_path)

    result = preflight.audit_lock(tmp_path)

    assert result["status"] == "ok"
    assert result["package_count"] == 2
    assert result["sha256_hash_count"] == 2


@pytest.mark.parametrize(
    ("alpha_hash", "expected_without_hash", "expected_invalid_lines"),
    [
        (None, ["alpha"], []),
        ("not-a-sha256-digest", ["alpha"], [2]),
    ],
)
def test_audit_lock_rejects_missing_or_invalid_hashes(
    tmp_path, alpha_hash, expected_without_hash, expected_invalid_lines
):
    _write_lock_fixture(tmp_path, alpha_hash=alpha_hash)

    result = preflight.audit_lock(tmp_path)

    assert result["status"] == "check_failed"
    assert result["packages_without_hashes"] == expected_without_hash
    assert result["invalid_hash_lines"] == expected_invalid_lines


def test_audit_lock_preserves_post_release_version_suffix(tmp_path):
    lock_text = (
        "python-dateutil==2.9.0.post0\n"
        + "    --hash=sha256:" + ("a" * 64) + "\n"
    )
    (tmp_path / "requirements-llm.lock.txt").write_text(
        lock_text, encoding="utf-8"
    )
    (tmp_path / "requirements.txt").write_text(
        "python-dateutil==2.9.0.post0\n", encoding="utf-8"
    )
    (tmp_path / "requirements-llm.txt").write_text(
        "", encoding="utf-8"
    )

    result = preflight.audit_lock(tmp_path)

    assert result["status"] == "ok"
    assert result["package_count"] == 1
    assert result["direct_version_mismatches"] == {}


def test_audit_lock_rejects_direct_dependency_version_mismatch(tmp_path):
    _write_lock_fixture(tmp_path)

    (tmp_path / "requirements.txt").write_text(
        "alpha==9.9\n", encoding="utf-8"
    )

    result = preflight.audit_lock(tmp_path)

    assert result["status"] == "check_failed"
    assert result["direct_version_mismatches"]["alpha"] == {
        "direct": "9.9",
        "lock": "1.0",
    }


def test_hygiene_detects_metadata_caches_and_local_dotenv(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(preflight, "git", lambda root, args: "")

    (tmp_path / ".DS_Store").write_text("metadata")
    (tmp_path / "._metadata").write_text("metadata")
    (tmp_path / ".env").write_text("DO_NOT_READ=secret")
    (tmp_path / ".env.example").write_text("EXAMPLE=value")

    cache = tmp_path / "pkg" / "__pycache__"
    cache.mkdir(parents=True)
    (tmp_path / "pkg" / "sample.pyc").write_bytes(b"bytecode")

    ignored = tmp_path / "node_modules" / "__pycache__"
    ignored.mkdir(parents=True)

    result = preflight.hygiene(tmp_path)
    bad = set(result["forbidden_cache_or_metadata_paths"])

    assert ".DS_Store" in bad
    assert "._metadata" in bad
    assert "pkg/__pycache__" in bad
    assert "pkg/sample.pyc" in bad
    assert not any("node_modules" in path for path in bad)
    assert result["dotenv_paths_present"] == [".env"]
    assert result["dotenv_paths_tracked"] == []


def test_audit_live_fails_when_any_per_run_audit_fails(
    tmp_path, monkeypatch
):
    scenario_path = (
        tmp_path / "benchmarks" / "scenarios" / "trial_cases.yaml"
    )
    scenario_path.parent.mkdir(parents=True)

    families = (
        ["schema_change"] * 8
        + ["data_quality"] * 8
        + ["configuration_error"] * 8
        + ["dependency_error"] * 8
    )
    cases = [
        {"case_id": f"case_{i:02d}", "failure_type": family}
        for i, family in enumerate(families)
    ]
    scenario_path.write_text(
        preflight.yaml.safe_dump({"cases": cases}, sort_keys=False),
        encoding="utf-8",
    )

    capture_sizes = [34, 34, 34, 35, 35]

    for run_index, (run_name, capture_size) in enumerate(
        zip(preflight.RUNS, capture_sizes)
    ):
        folder = tmp_path / preflight.BASE / run_name
        folder.mkdir(parents=True)

        rows = []
        for case in cases:
            for method in preflight.METHODS:
                status = (
                    "needs_human_approval"
                    if case["failure_type"] == "dependency_error"
                    else "recovered"
                )
                rows.append({
                    "case_id": case["case_id"],
                    "failure_type": case["failure_type"],
                    "method": method,
                    "repeat_index": 0,
                    "result": {"status": status},
                })

        raw_path = folder / f"repeated_trials_fixture_{run_index}.jsonl"
        raw_path.write_text(
            "".join(json.dumps(row) + "\n" for row in rows),
            encoding="utf-8",
        )

        capture_rows = []
        for i in range(capture_size):
            status = (
                "request_failed"
                if run_index == 0 and i < 2
                else "response_received"
            )
            capture_rows.append({"status": status})

        (folder / "llm_io.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in capture_rows),
            encoding="utf-8",
        )

    def fake_audit_run(root, name, expected_cases=None,
                       historical_source_commit=None):
        return {
            "run": name,
            "status": (
                "check_failed" if name == preflight.RUNS[0] else "ok"
            ),
        }

    monkeypatch.setattr(preflight, "audit_run", fake_audit_run)

    result = preflight.audit_live(tmp_path)

    assert result["status"] == "check_failed"
    assert result["raw_rows"] == 480
    assert result["complete_paired_case_run_groups"] == 160
    assert result["same_templates_across_runs"]
    assert result["capture_count_ok"]
    assert result["capture_status_counts_ok"]

@pytest.mark.parametrize(
    "case",
    [
        "unhashable_method",
        "invalid_result_shape",
        "invalid_summary_methods",
        "invalid_run_metadata",
        "invalid_capture_status",
    ],
)
def test_audit_run_rejects_malformed_artifact_shapes(
    tmp_path, monkeypatch, case
):
    base, expected, rows, summary, *_ = build_run(tmp_path, monkeypatch)

    if case == "unhashable_method":
        rows[0]["method"] = []
        rewrite_jsonl(next(base.glob("repeated_trials_*.jsonl")), rows)

    elif case == "invalid_result_shape":
        rows[0]["result"] = "not-a-result-object"
        rewrite_jsonl(next(base.glob("repeated_trials_*.jsonl")), rows)

    elif case == "invalid_summary_methods":
        summary["methods"] = ["invalid"]
        rewrite_json(next(base.glob("repeated_trials_summary_*.json")), summary)

    elif case == "invalid_run_metadata":
        summary["run_metadata"] = ["invalid"]
        rewrite_json(next(base.glob("repeated_trials_summary_*.json")), summary)

    elif case == "invalid_capture_status":
        (base / "llm_io.jsonl").write_text(
            '{"status": []}\n', encoding="utf-8"
        )

    result = preflight.audit_run(tmp_path, "test_run", expected)

    assert result["status"] == "invalid_artifact_structure"
    assert result["validation_errors"]
    assert result["run"] == "test_run"

def test_audit_lock_rejects_duplicate_locked_package(tmp_path):
    _write_lock_fixture(tmp_path)
    lock = tmp_path / "requirements-llm.lock.txt"

    with lock.open("a", encoding="utf-8") as stream:
        stream.write(
            "alpha==1.0\n"
            + "    --hash=sha256:"
            + "c" * 64
            + "\n"
        )

    result = preflight.audit_lock(tmp_path)

    assert result["status"] == "check_failed"
    assert result["duplicate_locked_packages"] == ["alpha"]


def test_audit_lock_rejects_duplicate_direct_package(tmp_path):
    _write_lock_fixture(tmp_path)
    (tmp_path / "requirements.txt").write_text(
        "alpha==1.0\nalpha==1.0\n",
        encoding="utf-8",
    )

    result = preflight.audit_lock(tmp_path)

    assert result["status"] == "check_failed"
    assert "alpha" in result["duplicate_direct_entries"]


def test_audit_lock_rejects_conflicting_direct_versions(tmp_path):
    _write_lock_fixture(tmp_path)
    (tmp_path / "requirements-llm.txt").write_text(
        "alpha==9.9\n",
        encoding="utf-8",
    )

    result = preflight.audit_lock(tmp_path)

    assert result["status"] == "check_failed"
    assert result["conflicting_direct_versions"]["alpha"] == [
        "1.0", "9.9"
    ]

