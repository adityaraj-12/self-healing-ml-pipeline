"""Run the locked, developer-authored Failure Family Regression V2 fixture."""

import argparse
import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from benchmarks.failure_family_regression import classify_case
from healing.detector.failure_detector import FailureDetector


ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = ROOT / "benchmarks/data/failure_family_regression_v2.json"
MANIFEST_PATH = ROOT / "benchmarks/data/failure_family_regression_v2_manifest.json"
CHECKSUM_PATH = ROOT / "benchmarks/data/failure_family_regression_v2.sha256"
V1_PATH = ROOT / "benchmarks/data/failure_family_regression_v1.json"
RESULT_DIR = ROOT / "benchmarks/results"

UNKNOWN = "unknown_runtime_failure"


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_inputs():
    """Fail closed if the fixture, checksum, or locked sources have drifted."""
    for path in (DATA_PATH, MANIFEST_PATH, CHECKSUM_PATH, V1_PATH):
        if not path.is_file():
            raise FileNotFoundError(f"Required benchmark file missing: {path}")

    fixture = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))

    dataset_hash = sha256(DATA_PATH)
    v1_hash = sha256(V1_PATH)
    sidecar_hash = CHECKSUM_PATH.read_text(encoding="utf-8").split()[0]

    checks = {
        "dataset_manifest_hash": dataset_hash == manifest.get("dataset_sha256"),
        "dataset_sidecar_hash": dataset_hash == sidecar_hash,
        "v1_historical_hash": v1_hash == manifest.get("v1_dataset_sha256"),
        "dataset_id": fixture.get("dataset_id") == manifest.get("dataset_id"),
        "case_count": len(fixture.get("cases", [])) == manifest.get("case_count") == 55,
    }

    detector_path = ROOT / "healing/detector/failure_detector.py"
    current_detector_hash = sha256(detector_path)

    checks["fixture_detector_hash"] = (
        current_detector_hash
        == fixture.get("detector_implementation_sha256")
    )
    checks["manifest_detector_hash"] = (
        current_detector_hash
        == manifest.get("detector_implementation_sha256")
    )

    verified_sources = {}
    for rel, expected_hash in manifest.get("source_sha256", {}).items():
        path = ROOT / rel
        actual_hash = sha256(path) if path.is_file() else None
        verified_sources[rel] = {
            "expected": expected_hash,
            "actual": actual_hash,
            "matched": actual_hash == expected_hash,
        }
        checks[f"source:{rel}"] = actual_hash == expected_hash

    ids = [case.get("case_id") for case in fixture.get("cases", [])]
    checks["unique_case_ids"] = len(ids) == len(set(ids))

    failures = [name for name, passed in checks.items() if not passed]
    if failures:
        raise ValueError(
            "Benchmark integrity verification failed: "
            + ", ".join(failures)
        )

    return fixture, manifest, {
        "dataset_sha256": dataset_hash,
        "v1_dataset_sha256": v1_hash,
        "detector_sha256": current_detector_hash,
        "source_hashes": verified_sources,
        "checks": checks,
    }


def calculate_metrics(rows):
    """Calculate single-label metrics, including the unknown class."""
    if not rows:
        raise ValueError("Cannot calculate metrics for an empty result set.")

    labels = sorted(
        {row["expected"] for row in rows}
        | {row["predicted"] for row in rows}
    )

    per_class = {}
    for label in labels:
        tp = sum(
            row["expected"] == label and row["predicted"] == label
            for row in rows
        )
        fp = sum(
            row["expected"] != label and row["predicted"] == label
            for row in rows
        )
        fn = sum(
            row["expected"] == label and row["predicted"] != label
            for row in rows
        )
        support = sum(row["expected"] == label for row in rows)

        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = (
            2 * precision * recall / (precision + recall)
            if precision + recall else 0.0
        )

        per_class[label] = {
            "support": support,
            "true_positive": tp,
            "false_positive": fp,
            "false_negative": fn,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
        }

    confusion = [
        [
            sum(
                row["expected"] == actual
                and row["predicted"] == predicted
                for row in rows
            )
            for predicted in labels
        ]
        for actual in labels
    ]

    total = len(rows)
    correct = sum(row["correct"] for row in rows)
    abstained = sum(bool(row["abstained"]) for row in rows)

    unknown_rows = [
        row for row in rows if row["expected"] == UNKNOWN
    ]
    known_rows = [
        row for row in rows if row["expected"] != UNKNOWN
    ]

    false_known = sum(
        row["predicted"] != UNKNOWN for row in unknown_rows
    )
    abstained_on_known = sum(
        bool(row["abstained"]) for row in known_rows
    )

    all_macro_f1 = (
        sum(item["f1"] for item in per_class.values()) / len(per_class)
    )
    known_labels = [label for label in labels if label != UNKNOWN]
    known_macro_f1 = (
        sum(per_class[label]["f1"] for label in known_labels)
        / len(known_labels)
        if known_labels else None
    )

    metrics = {
        "case_count": total,
        "correct": correct,
        "incorrect": total - correct,
        "accuracy": round(correct / total, 4),
        "macro_f1_including_unknown": round(all_macro_f1, 4),
        "macro_f1_known_families_only": (
            round(known_macro_f1, 4)
            if known_macro_f1 is not None else None
        ),
        "per_class": per_class,
        "abstained_count": abstained,
        "abstention_rate": round(abstained / total, 4),
        "known_case_count": len(known_rows),
        "abstained_on_known_case_count": abstained_on_known,
        "abstention_on_known_case_rate": (
            round(abstained_on_known / len(known_rows), 4)
            if known_rows else None
        ),
        "unknown_reference_case_count": len(unknown_rows),
        "false_known_count_on_unknown_reference_cases": false_known,
        "false_known_rate_on_unknown_reference_cases": (
            round(false_known / len(unknown_rows), 4)
            if unknown_rows else None
        ),
    }

    confusion_matrix = {
        "labels": labels,
        "rows_are_actual_columns_are_predicted": True,
        "matrix": confusion,
    }

    return metrics, confusion_matrix


def run_benchmark(fixture):
    detector = FailureDetector()
    rows = []

    for case in fixture["cases"]:
        prediction = classify_case(detector, case)
        predicted = prediction["failure_type"]
        expected = case["expected"]

        rows.append({
            "case_id": case["case_id"],
            "stage": case.get("stage", ""),
            "exception_type": case["exception_type"],
            "message": case["message"],
            "expected": expected,
            "predicted": predicted,
            "confidence": prediction["confidence"],
            "correct": predicted == expected,
            "abstained": bool(prediction.get("abstained", False)),
            "reason": prediction["reason"],
            "evidence": prediction.get("evidence", []),
        })

    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional result path. Existing files are never overwritten.",
    )
    args = parser.parse_args()

    fixture, manifest, integrity = validate_inputs()
    rows = run_benchmark(fixture)
    metrics, confusion_matrix = calculate_metrics(rows)

    commit_result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    commit = commit_result.stdout.strip() if commit_result.returncode == 0 else None

    output = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "benchmark_id": "failure_family_regression_v2",
        "dataset_id": fixture["dataset_id"],
        "dataset_version": fixture.get("dataset_version"),
        "dataset_sha256": integrity["dataset_sha256"],
        "manifest_path": str(MANIFEST_PATH.relative_to(ROOT)),
        "git_commit_at_run": commit,
        "integrity_verification": integrity,
        "metrics": metrics,
        "confusion_matrix": confusion_matrix,
        "interpretation": (
            "Developer-authored regression results only. This fixture is not "
            "independent, blind, externally annotated, or a production "
            "generalization evaluation. Confidence values are heuristic, "
            "not calibrated probabilities. Unknown/abstained predictions "
            "are retained as an explicit class."
        ),
        "results": rows,
    }

    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    if args.output is None:
        name = (
            "failure_family_regression_v2_"
            + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            + ".json"
        )
        output_path = RESULT_DIR / name
    else:
        output_path = args.output
        if not output_path.is_absolute():
            output_path = ROOT / output_path

    if output_path.exists():
        raise FileExistsError(
            f"Refusing to overwrite existing benchmark result: {output_path}"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(output, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    print("Failure Family Regression V2 completed.")
    print("Dataset cases:", metrics["case_count"])
    print("Correct:", metrics["correct"])
    print("Incorrect:", metrics["incorrect"])
    print("Accuracy:", metrics["accuracy"])
    print("Macro-F1 including unknown:", metrics["macro_f1_including_unknown"])
    print("Macro-F1 known families only:", metrics["macro_f1_known_families_only"])
    print("Abstention rate:", metrics["abstention_rate"])
    print(
        "False-known rate on unknown reference cases:",
        metrics["false_known_rate_on_unknown_reference_cases"],
    )
    print("Dataset SHA-256:", integrity["dataset_sha256"])
    print("Result:", output_path)
    print("Result SHA-256:", sha256(output_path))


if __name__ == "__main__":
    main()
