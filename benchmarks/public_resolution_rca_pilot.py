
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
DATA = ROOT / "benchmarks/data/rca_public_resolution_pilot_v1.json"
HASH_FILE = ROOT / "benchmarks/data/rca_public_resolution_pilot_v1.sha256"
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
    d = 1 + z*z/n
    center = (p + z*z/(2*n))/d
    half = z*math.sqrt((p*(1-p)/n) + z*z/(4*n*n))/d
    return [round(max(0, center-half), 4),
            round(min(1, center+half), 4)]

def metrics(gold, pred):
    if len(gold) != len(pred):
        raise ValueError("Gold/prediction lengths differ.")
    if not gold:
        return {"n": 0, "accuracy": None, "macro_f1": None}

    labels = sorted(set(gold) | set(pred))
    per_label = {}
    f1s = []

    for label in labels:
        tp = sum(g == label and p == label for g, p in zip(gold, pred))
        fp = sum(g != label and p == label for g, p in zip(gold, pred))
        fn = sum(g == label and p != label for g, p in zip(gold, pred))
        precision = tp/(tp+fp) if tp+fp else 0.0
        recall = tp/(tp+fn) if tp+fn else 0.0
        f1 = (
            2*precision*recall/(precision+recall)
            if precision+recall else 0.0
        )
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
        g: {
            p: sum(gg == g and pp == p for gg, pp in zip(gold, pred))
            for p in labels
        }
        for g in labels
    }
    counts = Counter(gold)
    majority = max(counts, key=lambda x: (counts[x], x))
    return {
        "n": len(gold),
        "correct": correct,
        "accuracy": round(correct/len(gold), 4),
        "wilson_95_descriptive": wilson(correct, len(gold)),
        "macro_f1": round(sum(f1s)/len(f1s), 4) if f1s else None,
        "majority_class_baseline_accuracy": round(
            sum(p == majority for p in gold)/len(gold), 4
        ),
        "majority_class": majority,
        "per_class": per_label,
        "confusion_matrix": cm,
    }

def exception_instance(type_name: str, message: str):
    cls = getattr(builtins, type_name, None)
    if not isinstance(cls, type) or not issubclass(cls, BaseException):
        cls = type(type_name, (Exception,), {})
    return cls(message)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=None)
    args = parser.parse_args()

    expected_hash = HASH_FILE.read_text(encoding="utf-8").split()[0]
    actual_data_hash = sha(DATA)
    if actual_data_hash != expected_hash:
        raise SystemExit(
            f"Dataset hash mismatch: expected {expected_hash}, got {actual_data_hash}"
        )

    data = json.loads(DATA.read_text(encoding="utf-8"))
    actual_rule_hash = sha(RULE)
    actual_detector_hash = sha(DETECTOR)

    frozen = data["implementation_hashes"]
    if actual_rule_hash != frozen["rule_based_rca_sha256"]:
        raise SystemExit("RuleBasedRCA hash changed. Create a new pilot version.")
    if actual_detector_hash != frozen["failure_detector_sha256"]:
        raise SystemExit("FailureDetector hash changed. Create a new pilot version.")

    cases = data["cases"]
    ids = [c["case_id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise SystemExit("Duplicate case IDs.")
    if not cases:
        raise SystemExit("Empty pilot dataset.")

    detector = FailureDetector()
    rca = RuleBasedRCA()
    rows = []

    for case in cases:
        exc = exception_instance(case["exception_type"], case["evidence_text"])
        context = {
            "runtime": {"current_stage": case.get("runtime_stage", "")}
        }
        detection = detector.detect(exc, context)
        predicted_family = detection["failure_type"]

        conditional = rca.analyze(SimpleNamespace(
            failure_type=case["gold_failure_family"],
            error_message=case["evidence_text"],
        ))
        combined = rca.analyze(SimpleNamespace(
            failure_type=predicted_family,
            error_message=case["evidence_text"],
        ))

        rows.append({
            "case_id": case["case_id"],
            "source_project": case["source_project"],
            "source_url": case["source_url"],
            "gold_failure_family": case["gold_failure_family"],
            "predicted_failure_family": predicted_family,
            "family_correct": predicted_family == case["gold_failure_family"],
            "gold_root_cause_code": case["gold_root_cause_code"],
            "conditional_predicted_code": conditional.root_cause_code,
            "conditional_code_correct": (
                conditional.root_cause_code == case["gold_root_cause_code"]
            ),
            "combined_predicted_code": combined.root_cause_code,
            "combined_code_correct": (
                combined.root_cause_code == case["gold_root_cause_code"]
            ),
            "detector_confidence": detection.get("confidence"),
            "detector_reason": detection.get("reason"),
            "label_basis_type": case["label_basis_type"],
            "label_strength": case["label_strength"],
        })

    family_gold = [r["gold_failure_family"] for r in rows]
    family_pred = [r["predicted_failure_family"] for r in rows]
    code_gold = [r["gold_root_cause_code"] for r in rows]
    conditional_pred = [r["conditional_predicted_code"] for r in rows]
    combined_pred = [r["combined_predicted_code"] for r in rows]

    report = {
        "dataset_id": data["dataset_id"],
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "dataset_sha256": actual_data_hash,
        "rule_based_rca_sha256": actual_rule_hash,
        "failure_detector_sha256": actual_detector_hash,
        "label_provenance": data["reference_label_method"],
        "selection_method": data["selection_method"],
        "n_cases": len(rows),
        "family_detection_metrics": metrics(family_gold, family_pred),
        "conditional_subcode_metrics": metrics(code_gold, conditional_pred),
        "combined_two_stage_subcode_metrics": metrics(code_gold, combined_pred),
        "joint_family_and_subcode_accuracy": round(
            sum(
                r["family_correct"] and r["combined_code_correct"]
                for r in rows
            ) / len(rows), 4
        ),
        "false_known_on_unknown_family": sum(
            r["gold_failure_family"] == "unknown_runtime_failure"
            and r["predicted_failure_family"] != "unknown_runtime_failure"
            for r in rows
        ),
        "limitations": data["limitations"],
        "case_results": rows,
        "interpretation": (
            "Exploratory source-resolution-grounded diagnostic pilot. "
            "Not a blinded independent sample and not a two-human-annotator "
            "benchmark. Wilson intervals are descriptive only."
        ),
    }

    RESULTS.mkdir(parents=True, exist_ok=True)
    if args.output:
        out = Path(args.output)
        if not out.is_absolute():
            out = ROOT / out
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        out = RESULTS / f"rca_public_resolution_pilot_v1_{stamp}.json"

    if out.exists():
        raise SystemExit(f"Refusing to overwrite: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({
        "report": str(out),
        "dataset_sha256": actual_data_hash,
        "rule_hash_match": True,
        "detector_hash_match": True,
        "cases": len(rows),
        "family_accuracy": report["family_detection_metrics"]["accuracy"],
        "conditional_subcode_accuracy": report["conditional_subcode_metrics"]["accuracy"],
        "combined_accuracy": report["combined_two_stage_subcode_metrics"]["accuracy"],
        "joint_accuracy": report["joint_family_and_subcode_accuracy"],
        "false_known_on_unknown_family": report["false_known_on_unknown_family"],
        "human_annotation": "not performed; source-resolution-grounded labels",
    }, indent=2))

if __name__ == "__main__":
    main()
