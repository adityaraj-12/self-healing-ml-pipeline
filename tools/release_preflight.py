#!/usr/bin/env python3
"""Research release preflight for the five audited V17 live benchmark runs."""
from __future__ import annotations

import argparse
import hashlib
import math
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import yaml

RUNS = ("full_01", "full_02_retry", "full_03_retry", "full_04", "full_05")
BASE = Path("research_artifacts/live_llm_v17")
METHODS = ("rule_based_gated", "llm_direct_isolated", "llm_validated")
# Fixed completeness expectation for the audited V17 capture archive.
EXPECTED_CAPTURE_RECORDS = 172
EXPECTED_CAPTURE_STATUS_COUNTS = {
    "response_received": 170,
    "request_failed": 2,
}

SOURCES = (
    "healing/repair/llm_repair_generator.py",
    "healing/rca/llm_rca.py",
    "healing/repair/repair_policy.py",
    "healing/validation/repair_validator.py",
    "benchmarks/repeated_trials.py",
    "benchmarks/experiment_runtime.py",
    "benchmarks/direct_llm_baseline.py",
    "benchmarks/scenarios/trial_cases.yaml",
    "pipeline/runner.py",
)

HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def git_commit_exists(root: Path, commit: str) -> bool:
    """Return whether a hexadecimal Git commit reference exists."""
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-fA-F]{7,40}", commit):
        return False
    try:
        result = subprocess.run(
            ["git", "cat-file", "-e", f"{commit}^{{commit}}"],
            cwd=root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return False
    return result.returncode == 0


def git_blob_sha(root: Path, relative_path: str, commit: str = "HEAD"):
    """Hash a repository-relative source file at an explicit Git commit."""
    try:
        result = subprocess.run(
            ["git", "show", f"{commit}:{relative_path}"],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return None

    if result.returncode != 0:
        return None

    return hashlib.sha256(result.stdout).hexdigest()


def jsonl(path: Path):
    rows, errors = [], []
    with path.open(encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
                if not isinstance(item, dict):
                    raise ValueError("JSONL item is not an object")
                rows.append(item)
            except Exception as exc:
                errors.append({
                    "line": line_no,
                    "type": type(exc).__name__
                })
    return rows, errors


def one(folder: Path, pattern: str):
    found = sorted(folder.glob(pattern))
    return found[0] if len(found) == 1 else None


def validate_run_artifact_shapes(rows, captures, summary, manifest):
    """Validate nested artifact structures before audit aggregation."""
    errors = []

    def finite_number(value):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        try:
            return math.isfinite(float(value))
        except (ValueError, TypeError, OverflowError):
            return False

    for index, row in enumerate(rows):
        for field in ("case_id", "method", "failure_type"):
            value = row.get(field)
            if not isinstance(value, str) or not value.strip():
                errors.append(
                    f"raw row {index}: {field} must be a nonempty string"
                )

        repeat = row.get("repeat_index")
        if (
            not isinstance(repeat, int)
            or isinstance(repeat, bool)
            or repeat < 0
        ):
            errors.append(
                f"raw row {index}: repeat_index must be a nonnegative integer"
            )

        result = row.get("result")
        if not isinstance(result, dict):
            errors.append(f"raw row {index}: result must be an object")
        elif not isinstance(result.get("status"), str) or not result["status"].strip():
            errors.append(
                f"raw row {index}: result.status must be a nonempty string"
            )

    for index, capture in enumerate(captures):
        status = capture.get("status")
        if not isinstance(status, str) or not status.strip():
            errors.append(
                f"capture row {index}: status must be a nonempty string"
            )

    methods = summary.get("methods")
    if not isinstance(methods, dict):
        errors.append("summary.methods must be an object")
    else:
        for name, item in methods.items():
            if not isinstance(name, str) or not isinstance(item, dict):
                errors.append(
                    "summary.methods must map method names to objects"
                )
                break

            for field in ("cases", "recovered", "human_review_required"):
                value = item.get(field)
                if (
                    not isinstance(value, int)
                    or isinstance(value, bool)
                    or value < 0
                ):
                    errors.append(
                        f"summary.methods.{name}.{field} must be a nonnegative integer"
                    )

            if not finite_number(item.get("mean_method_duration_seconds")):
                errors.append(
                    f"summary.methods.{name}.mean_method_duration_seconds must be finite"
                )

    metadata = summary.get("run_metadata")
    if not isinstance(metadata, dict):
        errors.append("summary.run_metadata must be an object")
    elif not isinstance(metadata.get("capture_audit"), dict):
        errors.append(
            "summary.run_metadata.capture_audit must be an object"
        )

    settings = manifest.get("benchmark_settings")
    if not isinstance(settings, dict):
        errors.append("manifest.benchmark_settings must be an object")

    hashes = manifest.get("source_sha256")
    if not isinstance(hashes, dict):
        errors.append("manifest.source_sha256 must be an object")

    return errors


def audit_run(root: Path, name: str, expected_cases=None, historical_source_commit=None):
    folder = root / BASE / name

    patterns = {
        "raw": "repeated_trials_*.jsonl",
        "summary": "repeated_trials_summary_*.json",
        "manifest": "llm_run_manifest_*.json",
        "capture": "llm_io.jsonl",
        "console": "console.log",
    }

    files = {k: one(folder, v) for k, v in patterns.items()}
    missing = [k for k, p in files.items() if p is None]

    if missing:
        return {
            "run": name,
            "status": "missing_or_ambiguous_files",
            "missing": missing,
        }

    rows, raw_errors = jsonl(files["raw"])
    captures, capture_errors = jsonl(files["capture"])

    try:
        summary = json.loads(
            files["summary"].read_text(encoding="utf-8")
        )
        manifest = json.loads(
            files["manifest"].read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {
            "run": name,
            "status": "invalid_summary_or_manifest",
            "error_type": type(exc).__name__,
        }

    if not isinstance(summary, dict) or not isinstance(manifest, dict):
        return {
            "run": name,
            "status": "invalid_summary_or_manifest_structure",
        }

    shape_errors = validate_run_artifact_shapes(
        rows, captures, summary, manifest
    )
    if shape_errors:
        return {
            "run": name,
            "status": "invalid_artifact_structure",
            "validation_errors": shape_errors,
            "raw_rows": len(rows),
            "capture_records": len(captures),
            "malformed_raw_rows": raw_errors,
            "malformed_capture_rows": capture_errors,
        }

    groups = defaultdict(list)
    cases = {}
    duplicate_keys = 0
    seen = set()

    for row in rows:
        groups[row.get("method")].append(row)

        key = (
            row.get("case_id"),
            row.get("repeat_index"),
            row.get("method"),
        )
        if key in seen:
            duplicate_keys += 1
        seen.add(key)

        cid = row.get("case_id")
        family = row.get("failure_type")

        if cid in cases and cases[cid] != family:
            cases[cid] = "__INCONSISTENT__"
        else:
            cases[cid] = family

    family_counts = Counter(cases.values())

    expected_ids = list(expected_cases) if expected_cases is not None else []
    expected_grid = {
        (case_id, 0, method)
        for case_id in expected_ids
        for method in METHODS
    }
    observed_grid = {
        (
            row.get("case_id"),
            row.get("repeat_index"),
            row.get("method"),
        )
        for row in rows
    }

    checks = {
        "96_raw_rows": len(rows) == 96,
        "32_unique_cases": len(cases) == 32,
        "case_family_mapping_matches_scenario_yaml": (
            expected_cases is not None and cases == expected_cases
        ),
        "repeat_index_is_exactly_zero": (
            len(rows) == 96
            and all(row.get("repeat_index") == 0 for row in rows)
        ),
        "exact_case_repeat_method_grid": (
            len(rows) == 96
            and len(observed_grid) == 96
            and observed_grid == expected_grid
        ),
        "8_cases_in_each_of_4_families": (
            set(family_counts.values()) == {8}
            and len(family_counts) == 4
            and "__INCONSISTENT__" not in family_counts
        ),
        "all_three_methods": set(groups) == set(METHODS),
        "no_duplicate_case_repeat_method": duplicate_keys == 0,
        "summary_trial_count": (
            summary.get("trial_records") == 96
            and summary.get("total_cases") == 32
        ),
        "valid_raw_and_capture_jsonl": (
            not raw_errors and not capture_errors
        ),
        "capture_records_nonempty_and_statused": (
            bool(captures)
            and all(
                x.get("status") not in (None, "")
                for x in captures
            )
        ),
    }

    method_report = {}

    for method in METHODS:
        group = groups.get(method, [])

        statuses = Counter(
            (r.get("result") or {}).get("status")
            for r in group
        )

        raw_times = [
            (r.get("result") or {}).get("method_duration_seconds")
            for r in group
        ]

        valid_times = (
            len(raw_times) == 32
            and all(
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(float(value))
                and float(value) >= 0
                for value in raw_times
            )
        )

        times = (
            [float(value) for value in raw_times]
            if valid_times else []
        )
        avg = statistics.mean(times) if times else None
        declared = (summary.get("methods") or {}).get(method, {})

        counts_ok = (
            len(group) == 32
            and statuses.get("recovered", 0) == 24
            and statuses.get("needs_human_approval", 0) == 8
            and sum(statuses.values()) == 32
        )

        summary_ok = (
            declared.get("cases") == len(group)
            and declared.get("recovered")
                == statuses.get("recovered", 0)
            and declared.get("human_review_required")
                == statuses.get("needs_human_approval", 0)
            and valid_times
            and avg is not None
            and abs(
                avg - float(
                    declared.get("mean_method_duration_seconds", -1)
                )
            ) <= 1e-5
        )

        method_report[method] = {
            "rows": len(group),
            "recovered": statuses.get("recovered", 0),
            "human_review": statuses.get("needs_human_approval", 0),
            "counts_ok": counts_ok,
            "summary_ok": summary_ok,
        }

    checks["method_counts_and_summary_match"] = all(
        x["counts_ok"] and x["summary_ok"]
        for x in method_report.values()
    )

    direct = {
        (r.get("case_id"), r.get("repeat_index")): r
        for r in groups.get("llm_direct_isolated", [])
    }

    validated = {
        (r.get("case_id"), r.get("repeat_index")): r
        for r in groups.get("llm_validated", [])
    }

    common = set(direct) & set(validated)

    checks["32_paired_llm_cases"] = len(common) == 32

    def candidate_fields_present(row):
        candidate_id = row.get("candidate_id")
        candidate_action = row.get("candidate_action")
        generation_seconds = row.get("llm_generation_seconds")

        return (
            isinstance(candidate_id, str)
            and bool(candidate_id.strip())
            and candidate_action is not None
            and candidate_action != ""
            and candidate_action != {}
            and candidate_action != []
            and isinstance(generation_seconds, (int, float))
            and not isinstance(generation_seconds, bool)
            and math.isfinite(float(generation_seconds))
            and float(generation_seconds) >= 0
        )

    checks["paired_candidate_action_generation_and_outcome"] = (
        len(common) == 32
        and all(
            candidate_fields_present(direct[k])
            and candidate_fields_present(validated[k])
            and direct[k].get("candidate_id")
                == validated[k].get("candidate_id")
            and direct[k].get("candidate_action")
                == validated[k].get("candidate_action")
            and direct[k].get("llm_generation_seconds")
                == validated[k].get("llm_generation_seconds")
            and (direct[k].get("result") or {}).get("status")
                == (validated[k].get("result") or {}).get("status")
            for k in common
        )
    )

    manifest_hashes = manifest.get("source_sha256") or {}
    recorded_commit = manifest.get("git_commit")

    # A run-time recorded commit takes precedence over the CLI fallback.
    if isinstance(recorded_commit, str) and recorded_commit.strip():
        source_reference_commit = recorded_commit.strip()
        source_reference_kind = "manifest_recorded"
    else:
        source_reference_commit = historical_source_commit
        source_reference_kind = (
            "reconstructed_cli" if historical_source_commit else None
        )

    reference_commit_exists = (
        git_commit_exists(root, source_reference_commit)
        if source_reference_commit else False
    )

    source_hash_map_valid = (
        isinstance(manifest_hashes, dict)
        and len(manifest_hashes) == len(SOURCES) == 9
        and all(
            isinstance(manifest_hashes.get(source), str)
            and HASH_RE.fullmatch(manifest_hashes[source])
            for source in SOURCES
        )
    )

    source_hashes_match_reference_commit = (
        source_hash_map_valid
        and reference_commit_exists
        and all(
            git_blob_sha(root, source, source_reference_commit)
            == manifest_hashes[source]
            for source in SOURCES
        )
    )

    working_tree_source_divergences = []
    if isinstance(manifest_hashes, dict):
        for source in SOURCES:
            source_path = root / source
            if (
                not source_path.is_file()
                or sha(source_path) != manifest_hashes.get(source)
            ):
                working_tree_source_divergences.append(source)
    else:
        working_tree_source_divergences = list(SOURCES)

    checks["nine_manifest_source_hashes_match_reference_commit"] = (
        source_hashes_match_reference_commit
    )

    cap_status = Counter(
        x.get("status", "missing") for x in captures
    )

    run_id = files["raw"].stem.removeprefix("repeated_trials_")
    run_meta = summary.get("run_metadata") or {}
    settings = manifest.get("benchmark_settings") or {}
    capture_audit = run_meta.get("capture_audit") or {}

    run_metadata_ok = (
        expected_cases is not None
        and run_meta.get("run_id") == run_id
        and run_meta.get("run_status") == "completed"
        and run_meta.get("stop_reason") is None
        and run_meta.get("repeats_requested") == 1
        and run_meta.get("scenario_templates_requested") == len(expected_ids)
        and run_meta.get("planned_case_executions") == len(expected_ids)
        and run_meta.get("completed_case_executions") == len(expected_ids)
        and run_meta.get("planned_trial_records") == len(expected_grid)
        and run_meta.get("written_trial_records") == len(rows)
        and run_meta.get("completion_fraction") == 1.0
        and run_meta.get("case_execution_errors") == 0
        and run_meta.get("capture_filename") == files["capture"].name
        and run_meta.get("raw_results_filename") == files["raw"].name
        and run_meta.get("manifest_filename") == files["manifest"].name
        and summary.get("llm_run_manifest") == files["manifest"].name
    )

    manifest_settings_ok = (
        expected_cases is not None
        and settings.get("runner") == "benchmarks.repeated_trials"
        and settings.get("run_id") == run_id
        and settings.get("repeats_requested") == 1
        and settings.get("scenario_count") == len(expected_ids)
        and settings.get("selected_case_ids") == expected_ids
        and settings.get("expected_trial_records") == len(expected_grid)
        and settings.get("capture_filename") == files["capture"].name
        and settings.get("raw_result_filename") == files["raw"].name
        and settings.get("summary_filename") == files["summary"].name
    )

    capture_audit_ok = (
        capture_audit.get("capture_filename") == files["capture"].name
        and capture_audit.get("records") == len(captures)
        and capture_audit.get("malformed_jsonl_lines") == len(capture_errors) == 0
        and capture_audit.get("status_counts") == dict(cap_status)
    )

    checks["completed_run_and_artifact_linkage"] = (
        run_metadata_ok and manifest_settings_ok
    )
    checks["summary_capture_audit_matches_raw_capture"] = capture_audit_ok

    return {
        "run": name,
        "status": "ok" if all(checks.values()) else "check_failed",
        "checks": checks,
        "raw_rows": len(rows),
        "malformed_raw_rows": raw_errors,
        "capture_records": len(captures),
        "capture_status_counts": dict(cap_status),
        "malformed_capture_rows": capture_errors,
        "methods": method_report,
        "manifest_git_commit_present": bool(
            manifest.get("git_commit")
        ),
        "manifest_source_hashes_match_reference_commit": source_hashes_match_reference_commit,
        "source_hash_reference_commit": source_reference_commit,
        "source_hash_reference_kind": source_reference_kind,
        "source_hash_reference_commit_exists": reference_commit_exists,
        "working_tree_source_divergences": working_tree_source_divergences,
        "source_file_count": (
            len(manifest_hashes)
            if isinstance(manifest_hashes, dict)
            else None
        ),
        "artifact_sha256": {
            k: sha(p) for k, p in files.items()
        },
        "paired_llm_cases": len(common),
    }


def audit_live(root: Path, historical_source_commit=None):
    scenario_errors = []
    expected_cases = {}

    scenario_path = root / "benchmarks/scenarios/trial_cases.yaml"
    try:
        document = yaml.safe_load(
            scenario_path.read_text(encoding="utf-8")
        )
        scenario_rows = document.get("cases") if isinstance(document, dict) else None

        if not isinstance(scenario_rows, list):
            raise ValueError("Scenario YAML must contain a cases list.")

        for item in scenario_rows:
            if not isinstance(item, dict):
                raise ValueError("Every scenario entry must be an object.")

            case_id = item.get("case_id")
            family = item.get("failure_type")

            if not isinstance(case_id, str) or not case_id.strip():
                raise ValueError("Scenario contains a missing or invalid case_id.")
            if not isinstance(family, str) or not family.strip():
                raise ValueError(f"{case_id}: missing or invalid failure_type.")
            if case_id in expected_cases:
                raise ValueError(f"Duplicate scenario case_id: {case_id}")

            expected_cases[case_id] = family

        expected_family_counts = Counter(expected_cases.values())
        expected_contract = {
            "schema_change": 8,
            "data_quality": 8,
            "configuration_error": 8,
            "dependency_error": 8,
        }

        if len(expected_cases) != 32 or dict(expected_family_counts) != expected_contract:
            raise ValueError(
                "Scenario YAML must define exactly 32 unique cases, "
                "with eight cases in each expected failure family."
            )

    except (OSError, UnicodeError, yaml.YAMLError, ValueError, AttributeError) as exc:
        scenario_errors.append(f"{type(exc).__name__}: {exc}")

    scenario_contract_ok = not scenario_errors
    runs = [
        audit_run(root, name, expected_cases if scenario_contract_ok else None, historical_source_commit=historical_source_commit)
        for name in RUNS
    ]

    totals = {
        m: {"rows": 0, "recovered": 0, "human_review": 0}
        for m in METHODS
    }

    paired = defaultdict(dict)
    all_rows = []
    capture_totals = Counter()
    capture_record_count = 0
    run_case_maps = {}
    invalid_artifact_structure_runs = []
    run_status_by_name = {
        item["run"]: item.get("status")
        for item in runs
        if isinstance(item, dict) and isinstance(item.get("run"), str)
    }

    for run_name in RUNS:
        if run_status_by_name.get(run_name) == "invalid_artifact_structure":
            invalid_artifact_structure_runs.append(run_name)
            continue

        folder = root / BASE / run_name
        raw = one(folder, "repeated_trials_*.jsonl")

        if raw is None:
            continue

        rows, errors = jsonl(raw)

        if errors:
            continue

        run_case_maps[run_name] = {
            row.get("case_id"): row.get("failure_type")
            for row in rows
        }

        for row in rows:
            all_rows.append(row)
            key = (
                run_name,
                row.get("case_id"),
                row.get("repeat_index"),
            )
            paired[key][row.get("method")] = row

        for method in METHODS:
            group = [
                r for r in rows if r.get("method") == method
            ]

            totals[method]["rows"] += len(group)
            totals[method]["recovered"] += sum(
                (r.get("result") or {}).get("status") == "recovered"
                for r in group
            )
            totals[method]["human_review"] += sum(
                (r.get("result") or {}).get("status")
                == "needs_human_approval"
                for r in group
            )

        capture = one(folder, "llm_io.jsonl")

        if capture:
            cap_rows, _ = jsonl(capture)
            capture_record_count += len(cap_rows)
            capture_totals.update(
                x.get("status", "missing") for x in cap_rows
            )

    complete = [
        v for v in paired.values()
        if set(v) == set(METHODS)
    ]

    same_outcome = (
        bool(complete)
        and all(
            len({
                (v[m].get("result") or {}).get("status")
                for m in METHODS
            }) == 1
            for v in complete
        )
    )

    totals_ok = all(
        v == {
            "rows": 160,
            "recovered": 120,
            "human_review": 40,
        }
        for v in totals.values()
    )

    case_maps = list(run_case_maps.values())
    same_templates_across_runs = (
        len(case_maps) == len(RUNS)
        and all(case_map == case_maps[0] for case_map in case_maps[1:])
    )
    capture_count_ok = capture_record_count == EXPECTED_CAPTURE_RECORDS
    capture_status_counts_ok = (
        dict(capture_totals) == EXPECTED_CAPTURE_STATUS_COUNTS
    )

    missing_git = [
        r["run"] for r in runs
        if not r.get("manifest_git_commit_present")
    ]
    working_tree_divergences = sorted({
        source
        for run in runs
        for source in run.get("working_tree_source_divergences", [])
    })
    source_reference_commits = sorted({
        run["source_hash_reference_commit"]
        for run in runs
        if run.get("source_hash_reference_commit")
    })
    source_reference_kinds = sorted({
        run["source_hash_reference_kind"]
        for run in runs
        if run.get("source_hash_reference_kind")
    })

    ok = (
        scenario_contract_ok
        and len(runs) == 5
        and all(r.get("status") == "ok" for r in runs)
        and not invalid_artifact_structure_runs
        and len(all_rows) == 480
        and len(complete) == 160
        and same_outcome
        and totals_ok
        and same_templates_across_runs
        and capture_count_ok
        and capture_status_counts_ok
    )

    return {
        "status": "ok" if ok else "check_failed",
        "scenario_contract": {
            "status": "ok" if scenario_contract_ok else "check_failed",
            "scenario_file": str(scenario_path),
            "case_count": len(expected_cases),
            "family_counts": dict(Counter(expected_cases.values())),
            "errors": scenario_errors,
        },
        "runs": runs,
        "invalid_artifact_structure_runs": invalid_artifact_structure_runs,
        "raw_rows": len(all_rows),
        "method_totals": totals,
        "complete_paired_case_run_groups": len(complete),
        "all_methods_same_outcome_per_case_run": same_outcome,
        "capture_status_totals": dict(capture_totals),
        "capture_record_count": capture_record_count,
        "expected_capture_record_count": EXPECTED_CAPTURE_RECORDS,
        "capture_count_ok": capture_count_ok,
        "capture_status_counts_ok": capture_status_counts_ok,
        "expected_capture_status_counts": EXPECTED_CAPTURE_STATUS_COUNTS,
        "same_templates_across_runs": same_templates_across_runs,
        "runs_missing_git_commit": missing_git,
        "working_tree_source_divergences": working_tree_divergences,
        "source_hash_reference_commits": source_reference_commits,
        "source_hash_reference_kinds": source_reference_kinds,
        "interpretation": (
            "Five repeats of 32 project-authored templates; not 160 "
            "independent incidents. Source hashes are checked against "
            "recorded commits where present, or an explicitly supplied "
            "reconstructed commit. A reconstructed reference is not "
            "run-time Git commit provenance."
        ),
    }


def audit_lock(root: Path):
    lock = root / "requirements-llm.lock.txt"

    if not lock.is_file():
        return {"status": "missing_lockfile"}

    entries = []
    current = None
    bad_hash_lines = []
    hash_count = 0

    for number, line in enumerate(
        lock.read_text(
            encoding="utf-8",
            errors="replace",
        ).splitlines(),
        1,
    ):
        value = line.strip()

        match = re.match(
            r"^([A-Za-z0-9_.-]+)==([^\s\\]+)",
            value,
        )

        if match:
            if current:
                entries.append(current)

            current = {
                "name": match.group(1).lower().replace("_", "-"),
                "version": match.group(2),
                "hashes": 0,
            }

        if value.startswith("--hash=sha256:"):
            digest = value.removeprefix(
                "--hash=sha256:"
            ).rstrip("\\ ")

            if not HASH_RE.fullmatch(digest):
                bad_hash_lines.append(number)
            elif current:
                current["hashes"] += 1
                hash_count += 1
            else:
                bad_hash_lines.append(number)

    if current:
        entries.append(current)

    locked_name_counts = Counter(entry["name"] for entry in entries)
    duplicate_locked_packages = sorted(
        name for name, count in locked_name_counts.items() if count > 1
    )
    locked = {
        entry["name"]: entry["version"] for entry in entries
    }

    no_hash = [
        x["name"] for x in entries
        if x["hashes"] == 0
    ]

    direct = {}
    direct_declarations = defaultdict(list)
    unpinned = []

    for filename in ("requirements.txt", "requirements-llm.txt"):
        path = root / filename

        if not path.is_file():
            unpinned.append(f"missing:{filename}")
            continue

        for n, line in enumerate(
            path.read_text(
                encoding="utf-8",
                errors="replace",
            ).splitlines(),
            1,
        ):
            value = line.strip()

            if (
                not value
                or value.startswith("#")
                or value.startswith("-")
            ):
                continue

            m = re.match(
                r"^([A-Za-z0-9_.-]+)==([^\s;]+)",
                value,
            )

            if m:
                package = m.group(1).lower().replace("_", "-")
                version = m.group(2)
                direct_declarations[package].append(
                    (filename, n, version)
                )
                direct.setdefault(package, version)
            else:
                unpinned.append(f"{filename}:{n}")

    duplicate_direct_entries = {
        package: [
            {"file": filename, "line": line, "version": version}
            for filename, line, version in declarations
        ]
        for package, declarations in direct_declarations.items()
        if len(declarations) > 1
    }

    conflicting_direct_versions = {
        package: sorted({version for _, _, version in declarations})
        for package, declarations in direct_declarations.items()
        if len({version for _, _, version in declarations}) > 1
    }

    mismatch = {
        k: {"direct": v, "lock": locked.get(k)}
        for k, v in direct.items()
        if locked.get(k) != v
    }

    ok = (
        bool(entries)
        and not no_hash
        and not bad_hash_lines
        and not unpinned
        and not mismatch
        and not duplicate_locked_packages
        and not duplicate_direct_entries
        and not conflicting_direct_versions
    )

    return {
        "status": "ok" if ok else "check_failed",
        "package_count": len(entries),
        "duplicate_locked_packages": duplicate_locked_packages,
        "duplicate_direct_entries": duplicate_direct_entries,
        "conflicting_direct_versions": conflicting_direct_versions,
        "sha256_hash_count": hash_count,
        "packages_without_hashes": no_hash,
        "invalid_hash_lines": bad_hash_lines,
        "unpinned_direct_entries": unpinned,
        "direct_version_mismatches": mismatch,
        "lockfile_sha256": sha(lock),
        "openai_version": locked.get("openai"),
        "note": (
            "Static lock audit only; a fresh network-enabled "
            "--require-hashes install is still required."
        ),
    }


def git(root: Path, args):
    try:
        return subprocess.check_output(
            ["git", *args],
            cwd=root,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def hygiene(root: Path):
    forbidden_dirs = {
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".ipynb_checkpoints",
    }

    skip_dirs = {
        ".git",
        ".venv",
        "venv",
        "node_modules",
    }

    bad, envs = [], []

    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in skip_dirs]

        rel = Path(base).relative_to(root)

        if rel.name in forbidden_dirs:
            bad.append(str(rel))

        for name in files:
            path = Path(base) / name

            if (
                name == ".DS_Store"
                or name.startswith("._")
                or path.suffix in {".pyc", ".pyo"}
            ):
                bad.append(str(path.relative_to(root)))

            if (
                name == ".env"
                or (
                    name.startswith(".env.")
                    and name != ".env.example"
                )
            ):
                envs.append(str(path.relative_to(root)))

    tracked = git(root, ["ls-files", "-z"]) or ""

    tracked_envs = [
        p for p in tracked.split("\0")
        if p and (
            Path(p).name == ".env"
            or (
                Path(p).name.startswith(".env.")
                and Path(p).name != ".env.example"
            )
        )
    ]

    return {
        "forbidden_cache_or_metadata_paths": sorted(set(bad)),
        "dotenv_paths_present": sorted(set(envs)),
        "dotenv_paths_tracked": sorted(set(tracked_envs)),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=".")
    ap.add_argument("--output", default=None)
    ap.add_argument("--skip-tests", action="store_true")
    ap.add_argument(
        "--strict-release",
        action="store_true",
        help="Fail if local dotenv files exist",
    )
    ap.add_argument(
        "--strict-provenance",
        action="store_true",
        help="Fail if historical manifests lack commit IDs",
    )
    ap.add_argument(
        "--historical-source-commit",
        default=None,
        help=(
            "Explicit reconstructed source commit for historical manifests "
            "that lack git_commit. Does not establish run-time provenance."
        ),
    )

    args = ap.parse_args()
    root = Path(args.root).resolve()

    if not (root / "README.md").is_file():
        ap.error(f"Not a repository root: {root}")

    required = (
        "README.md",
        "pytest.ini",
        "tests",
        "pipeline/runner.py",
        "healing/rca/rule_based_rca.py",
        "requirements.txt",
        "requirements-llm.txt",
        "requirements-llm.lock.txt",
    )

    missing = [
        p for p in required
        if not (root / p).exists()
    ]

    live = audit_live(root, args.historical_source_commit)
    lock = audit_lock(root)
    clean = hygiene(root)

    git_data = {
        "commit": git(root, ["rev-parse", "HEAD"]),
        "branch": git(root, ["branch", "--show-current"]),
        "status": git(root, ["status", "--short"]),
        "origin_configured": bool(
            git(root, ["config", "--get", "remote.origin.url"])
        ),
    }

    tests = {"skipped": True}

    if not args.skip_tests:
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
            ],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
        )

        tests = {
            "skipped": False,
            "returncode": result.returncode,
            "stdout_tail": result.stdout[-3000:],
            "stderr_tail": result.stderr[-1000:],
        }

    warnings = []

    if live.get("runs_missing_git_commit"):
        if args.historical_source_commit:
            warnings.append(
                "Historical V17 manifests lack run-time Git commit IDs. "
                "Their source hashes were checked against the explicitly "
                "supplied reconstructed source commit "
                f"{args.historical_source_commit}; this is retrospective "
                "file-level corroboration, not recorded run-time provenance."
            )
        else:
            warnings.append(
                "Historical V17 manifests lack Git commit IDs and no "
                "reconstructed source commit was supplied. Their source "
                "hash provenance could not be tied to a historical commit."
            )

    if live.get("working_tree_source_divergences"):
        warnings.append(
            "The current working tree differs from historical V17 source hashes "
            "for: "
            + ", ".join(live["working_tree_source_divergences"])
            + ". These working-tree changes are not attributed to the "
            "historical runs; source hashes are checked against the selected "
            "historical reference commit."
        )

    if (
        clean["dotenv_paths_present"]
        and not clean["dotenv_paths_tracked"]
    ):
        warnings.append(
            "Local dotenv file(s) exist but are not tracked; "
            "never include them in release artifacts."
        )

    failures = []

    if missing:
        failures.append("missing_required_paths")

    if live.get("status") != "ok":
        failures.append("live_v17_evidence_audit")

    if lock.get("status") != "ok":
        failures.append("dependency_lock_static_audit")

    if clean["forbidden_cache_or_metadata_paths"]:
        failures.append("cache_or_os_metadata")

    if clean["dotenv_paths_tracked"]:
        failures.append("tracked_dotenv")

    if args.strict_release and clean["dotenv_paths_present"]:
        failures.append("dotenv_present_in_strict_release_mode")

    if (
        args.strict_provenance
        and live.get("runs_missing_git_commit")
    ):
        failures.append("historical_git_provenance_missing")

    if args.skip_tests:
        warnings.append(
            "Repository tests were explicitly skipped; this is a diagnostic "
            "audit, not a passing release preflight."
        )
        failures.append("tests_skipped")
    elif tests.get("returncode") != 0:
        failures.append("pytest_failed")

    report = {
        "schema": "self-healing-ml-pipeline-release-preflight-v2",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "repository_root": str(root),
        "historical_source_commit_argument": args.historical_source_commit,
        "python": sys.version,
        "git": git_data,
        "checks": {
            "missing_required_paths": missing,
            "repository_hygiene": clean,
            "dependency_lock": lock,
            "live_v17_benchmark": live,
            "tests": tests,
        },
        "warnings": warnings,
        "failures": failures,
        "release_preflight_passed": not failures,
        "provenance_note": (
            "Original commit identifiers cannot be retroactively inserted "
            "into historical manifests. A supplied reconstructed source "
            "commit can corroborate file contents, but cannot establish "
            "the commit used at experiment run time."
        ),
    }

    output = (
        Path(args.output).expanduser()
        if args.output
        else Path(tempfile.gettempdir())
        / "shmlp_release_preflight_current.json"
    )

    if not output.is_absolute():
        output = root / output

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, indent=2) + "\n",
        encoding="utf-8",
    )

    print(json.dumps({
        "report": str(output),
        "git_commit": git_data["commit"],
        "historical_source_commit_argument": args.historical_source_commit,
        "live_v17_status": live.get("status"),
        "live_v17_rows": live.get("raw_rows"),
        "lock_status": lock.get("status"),
        "locked_packages": lock.get("package_count"),
        "lock_hashes": lock.get("sha256_hash_count"),
        "cache_metadata_count": len(
            clean["forbidden_cache_or_metadata_paths"]
        ),
        "tracked_dotenv": bool(clean["dotenv_paths_tracked"]),
        "local_dotenv_present": bool(clean["dotenv_paths_present"]),
        "tests_returncode": tests.get("returncode"),
        "warnings": warnings,
        "failures": failures,
        "release_preflight_passed": not failures,
    }, indent=2))

    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
