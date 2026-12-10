
from copy import deepcopy


ALLOWED_ACTIONS = {
    "schema_change": {"rename_column"},
    "data_quality": {"impute_missing_values"},
    "configuration_error": {"restore_configuration"},
    "dependency_error": {"verify_dependency"},
}


def enforce_repair_policy(candidate):
    candidate = deepcopy(candidate)

    failure_type = candidate.get("failure_type")
    action = candidate.get("action")

    allowed = ALLOWED_ACTIONS.get(failure_type, set())

    if action not in allowed:
        raise ValueError(
            f"Action {action!r} is not permitted "
            f"for failure type {failure_type!r}."
        )

    # Preserve the proposal's review request, but independently
    # recompute the mandatory system-policy requirement.
    generator_requested = candidate.get(
        "generator_requests_human_review",
        candidate.get("requires_human_approval", False),
    )

    if not isinstance(generator_requested, bool):
        raise ValueError(
            "Generator review request must be a boolean."
        )

    policy_required = failure_type == "dependency_error"

    candidate["generator_requests_human_review"] = generator_requested
    candidate["policy_requires_human_approval"] = policy_required
    candidate["requires_human_approval"] = (
        generator_requested or policy_required
    )

    candidate["status"] = "proposed"

    return candidate
