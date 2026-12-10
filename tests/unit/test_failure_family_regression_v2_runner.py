from benchmarks.failure_family_regression_v2 import calculate_metrics


def test_metrics_report_confusion_and_abstention_separately():
    rows = [
        {
            "expected": "schema_change",
            "predicted": "schema_change",
            "correct": True,
            "abstained": False,
        },
        {
            "expected": "dependency_error",
            "predicted": "unknown_runtime_failure",
            "correct": False,
            "abstained": True,
        },
        {
            "expected": "unknown_runtime_failure",
            "predicted": "configuration_error",
            "correct": False,
            "abstained": False,
        },
    ]

    metrics, confusion = calculate_metrics(rows)

    assert metrics["case_count"] == 3
    assert metrics["correct"] == 1
    assert metrics["accuracy"] == round(1 / 3, 4)
    assert metrics["abstained_count"] == 1
    assert metrics["abstention_rate"] == round(1 / 3, 4)
    assert metrics["known_case_count"] == 2
    assert metrics["abstained_on_known_case_count"] == 1
    assert metrics["abstention_on_known_case_rate"] == 0.5
    assert metrics["unknown_reference_case_count"] == 1
    assert metrics["false_known_count_on_unknown_reference_cases"] == 1
    assert metrics["false_known_rate_on_unknown_reference_cases"] == 1.0

    assert confusion["rows_are_actual_columns_are_predicted"] is True
    assert sum(sum(row) for row in confusion["matrix"]) == 3


def test_metrics_handle_no_unknown_reference_cases():
    rows = [
        {
            "expected": "schema_change",
            "predicted": "schema_change",
            "correct": True,
            "abstained": False,
        }
    ]

    metrics, _ = calculate_metrics(rows)

    assert metrics["accuracy"] == 1.0
    assert metrics["false_known_rate_on_unknown_reference_cases"] is None
