from __future__ import annotations

import argparse
import builtins
import hashlib
import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from healing.detector.failure_detector import FailureDetector
from healing.rca.rule_based_rca import RuleBasedRCA

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "benchmarks/data/rca_public_source_posthoc_v2.json"
HASH_FILE = DATA.with_suffix(".sha256")
RULE = ROOT / "healing/rca/rule_based_rca.py"
DETECTOR = ROOT / "healing/detector/failure_detector.py"
RESULTS = ROOT / "benchmarks/results"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wilson(k: int, n: int):
    if n == 0:
        return None
    z = 1.959963984540054
    p = k / n
    d = 1 + z * z / n
    center = (p + z * z / (2 * n)) / d
    half = z * math.sqrt((p * (1 - p) / n) + z * z / (4 * n * n)) / d
    return [round(max(0, center - half), 4), round(min(1, center + half), 4)]


def metrics(gold, pred):
    if len(gold) != len(pred):
        raise ValueError("Gold/prediction lengths differ.")
    if not gold:
        return {"n": 0, "correct": 0, "accuracy": None, "macro_f1": None}

    labels = sorted(set(gold) | set(pred))
    per_label = {}
    f1s = []
    for label in labels:
        tp = sum(g == label and p == label for g, p in zip(gold, pred))
        fp = sum(g != label and p == label for g, p in zip(gold, pred))
        fn = sum(g == label and p != label for g, p in zip(gold, pred))
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        if label in set(gold):
            f1s.append(f1)
        per_label[label] = {
            "support": sum(g == label for g in gold),
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
        }

    correct = sum(g == p for g, p in zip(gold, pred))
    cm = {
        g: {p: sum(gg == g and pp == p for gg, pp in zip(gold, pred)) for p in labels}
        for g in labels
    }
    counts = Counter(gold)
    majority = max(counts, key=lambda x: (counts[x], x))
    return {
        "n": len(gold),
        "correct": correct,
        "accuracy": round(correct / len(gold), 4),
        "wilson_95_descriptive": wilson(correct, len(gold)),
        "macro_f1": round(sum(f1s) / len(f1s), 4) if f1s else None,
        "majority_class_baseline_accuracy": round(counts[majority] / len(gold), 4),
        "majority_class": majority,
        "per_class": per_label,
        "confusion_matrix": cm,
    }


def exception_instance(type_name: str, message: str):
    cls = getattr(builtins, type_name, None)
    if not isinstance(cls, type) or not issubclass(cls, BaseException):
        cls = type(type_name, (Exception,), {})
    return cls(message)


def score_cases(cases, detector, rca):
    rows = []
    for case in cases:
        exc = exception_instance(case["exception_type"], case["evidence_text"])
        context = {"runtime": {"current_stage": case.get("runtime_stage", "")}}
        detection = detector.detect(exc, context)
        predicted_family = detection["failure_type"]

        conditional = rca.analyze(SimpleNamespace(
            failure_type=case["reference_failure_family"],
            error_message=case["evidence_text"],
        ))
        combined = rca.analyze(SimpleNamespace(
            failure_type=predicted_family,
            error_message=case["evidence_text"],
        ))
        rows.append({
            "case_id": case["case_id"],
            "cohort": case["cohort"],
            "include_primary_metrics": case["include_primary_metrics"],
            "source_project": case["source_project"],
            "source_issue": case["source_issue"],
            "source_url": case["source_url"],
            "reference_failure_family": case["reference_failure_family"],
            "predicted_failure_family": predicted_family,
            "family_correct": predicted_family == case["reference_failure_family"],
            "reference_root_cause_code": case["reference_root_cause_code"],
            "conditional_predicted_code": conditional.root_cause_code,
            "conditional_code_correct": conditional.root_cause_code == case["reference_root_cause_code"],
            "combined_predicted_code": combined.root_cause_code,
            "combined_code_correct": combined.root_cause_code == case["reference_root_cause_code"],
            "detector_confidence": detection.get("confidence"),
            "detector_reason": detection.get("reason"),
            "label_confidence": case["label_confidence"],
            "label_basis": case["label_basis"],
            "source_resolution": case["source_resolution"],
        })
    return rows


def summarize(rows, cohort):
    if not rows:
        return {"cohort": cohort, "n": 0}
    fg = [r["reference_failure_family"] for r in rows]
    fp = [r["predicted_failure_family"] for r in rows]
    cg = [r["reference_root_cause_code"] for r in rows]
    cp = [r["conditional_predicted_code"] for r in rows]
    bp = [r["combined_predicted_code"] for r in rows]
    return {
        "cohort": cohort,
        "n": len(rows),
        "family_detection_metrics": metrics(fg, fp),
        "conditional_subcode_metrics": metrics(cg, cp),
        "combined_two_stage_subcode_metrics": metrics(cg, bp),
        "joint_family_and_subcode_accuracy": round(
            sum(r["family_correct"] and r["combined_code_correct"] for r in rows) / len(rows), 4
        ),
    }


def main():
    parser = argparse.ArgumentParser(description="Assistant-curated post-hoc public-source RCA V2 evaluation.")
    parser.add_argument("--output", default=None)
    args = parser.parse_args()

    expected_hash = HASH_FILE.read_text(encoding="utf-8").split()[0]
    actual_data_hash = sha(DATA)
    if actual_data_hash != expected_hash:
        raise SystemExit(f"Dataset hash mismatch: expected {expected_hash}, got {actual_data_hash}")

    data = json.loads(DATA.read_text(encoding="utf-8"))
    actual_rule_hash = sha(RULE)
    actual_detector_hash = sha(DETECTOR)
    frozen = data["implementation_hashes"]
    if actual_rule_hash != frozen["rule_based_rca_sha256"]:
        raise SystemExit("RuleBasedRCA hash changed. Create a new evaluation version.")
    if actual_detector_hash != frozen["failure_detector_sha256"]:
        raise SystemExit("FailureDetector hash changed. Create a new evaluation version.")

    cases = data["cases"]
    ids = [c["case_id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise SystemExit("Duplicate case IDs.")
    if len([c for c in cases if c["include_primary_metrics"]]) != 13:
        raise SystemExit("Unexpected primary scored-case count. Review dataset/version before running.")

    detector = FailureDetector()
    rca = RuleBasedRCA()
    case_results = score_cases(cases, detector, rca)
    scored = [r for r in case_results if r["include_primary_metrics"]]
    legacy = [r for r in scored if r["cohort"] == "legacy_v1_overlap"]
    new = [r for r in scored if r["cohort"] == "newly_added"]

    report = {
        "dataset_id": data["dataset_id"],
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset_sha256": actual_data_hash,
        "rule_based_rca_sha256": actual_rule_hash,
        "failure_detector_sha256": actual_detector_hash,
        "selection_method": data["selection_method"],
        "label_provenance": data["label_provenance"],
        "n_primary_scored": len(scored),
        "n_legacy_v1_overlap": len(legacy),
        "n_newly_added_scored": len(new),
        "n_diagnostic_only_not_scored": len(data["diagnostic_only_cases"]),
        "n_non_exception_events_out_of_scope": len(data["out_of_scope_non_exception_events"]),
        "primary_metrics": summarize(scored, "all_primary_scored"),
        "legacy_v1_overlap_metrics": summarize(legacy, "legacy_v1_overlap"),
        "newly_added_only_metrics": summarize(new, "newly_added_only"),
        "case_results": case_results,
        "diagnostic_only_cases": data["diagnostic_only_cases"],
        "out_of_scope_non_exception_events": data["out_of_scope_non_exception_events"],
        "limitations": data["limitations"],
        "interpretation": (
            "Assistant-curated, post-hoc, source-grounded diagnostic evaluation. Not independent, "
            "not blinded and not human-annotated. Legacy V1 overlap and newly added metrics are separate. "
            "Silent/non-exception correctness failures are excluded from exception-based metrics."
        ),
        "human_annotation": "not performed",
        "cohen_kappa": None,
    }

    RESULTS.mkdir(parents=True, exist_ok=True)
    if args.output:
        out = Path(args.output)
        if not out.is_absolute():
            out = ROOT / out
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        out = RESULTS / f"rca_public_source_posthoc_v2_{stamp}.json"
    if out.exists():
        raise SystemExit(f"Refusing to overwrite: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({
        "report": str(out),
        "dataset_sha256": actual_data_hash,
        "rule_hash_match": True,
        "detector_hash_match": True,
        "n_primary_scored": len(scored),
        "n_legacy_v1_overlap": len(legacy),
        "n_newly_added_scored": len(new),
        "primary_family_accuracy": report["primary_metrics"]["family_detection_metrics"]["accuracy"],
        "newly_added_family_accuracy": report["newly_added_only_metrics"]["family_detection_metrics"]["accuracy"],
        "primary_joint_accuracy": report["primary_metrics"]["joint_family_and_subcode_accuracy"],
        "newly_added_joint_accuracy": report["newly_added_only_metrics"]["joint_family_and_subcode_accuracy"],
        "diagnostic_only_not_scored": len(data["diagnostic_only_cases"]),
        "non_exception_events_out_of_scope": len(data["out_of_scope_non_exception_events"]),
        "human_annotation": "not performed; assistant source-grounded labels",
    }, indent=2))


if __name__ == "__main__":
    main()
