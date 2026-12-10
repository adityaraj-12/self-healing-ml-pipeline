"""Compatibility helper backed by the canonical failure detector."""

from .failure_detector import FailureDetector


def is_configuration_failure(exception):
    return FailureDetector().detect(exception, {})["failure_type"] == "configuration_error"
