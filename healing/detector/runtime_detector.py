"""Compatibility helper backed by the canonical failure detector."""

from .failure_detector import FailureDetector


def is_dependency_failure(exception):
    return FailureDetector().detect(exception, {})["failure_type"] == "dependency_error"
