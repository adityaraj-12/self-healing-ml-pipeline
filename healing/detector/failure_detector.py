"""Conservative, evidence-based failure-family classification."""

import re


class FailureDetector:
    """Classify supported failures, or abstain when the evidence is weak."""

    _MISSING_MODULE_RE = re.compile(
        r"\bno module named\s+['\"](?P<name>[^'\"]+)['\"]",
        re.IGNORECASE,
    )

    _DEPENDENCY_PATTERNS = (
        r"\bdependency conflict\b",
        r"\bincompatible (?:package|dependency) version\b",
        r"\bversion conflict between (?:installed )?packages\b",
        r"\bcannot open shared object file:\s*no such file or directory\b",
        r"\bshared object file not found\b",
        r"\bshared library\b.{0,100}\bnot found\b",
        r"\bundefined library dependency\b",
    )

    _IMPORT_STATE_PATTERNS = (
        r"\bis not a package\b",
        r"\bpartially initialized module\b",
        r"\bmost likely due to a circular import\b",
        r"\bcircular import\b",
        r"\battempted relative import with no known parent package\b",
        r"\bnamespace package\b",
        r"\bmodule shadow(?:ing|ed)?\b",
        r"\bshadowed by (?:a )?local (?:file|module|directory)\b",
        r"\b(?:fork|thread|concurrent|concurrency|race condition|import lock)\b",
        r"\bundefined symbol\b",
        r"\bwrong elf class\b",
        r"\bincompatible architecture\b",
        r"\babi (?:mismatch|incompatib(?:le|ility))\b",
    )

    _SCHEMA_PATTERNS = (
        r"\bschema mismatch\b",
        r"\bmissing\s*=\s*\[.*\]\s*\|\s*unexpected\s*=\s*\[.*\]",
        r"\bcolumn\b.*\bnot found\b",
        r"\bfeature names?\b.*\b(?:must|should) match\b",
        r"\b(?:expected|unexpected) feature names?\b",
        r"\bcolumns? (?:are )?(?:missing|unexpected)\b",
        r"\binput columns? do not match\b",
        r"\bnumber of features? (?:does not|do not|doesn't|don't) match\b",
        r"\bX has \d+ features?, but .{0,100} expecting \d+\b",
        r"\bfeature dimension(?:s)? mismatch\b",
        r"\bexpected input (?:shape|dimension).{0,100}\b(?:feature|column)\b",
    )

    _DATA_QUALITY_PATTERNS = (
        r"\bcontains?\s+(?:nan|nans|na|nas|null|nulls|none values)\b",
        r"\bcontains?\s*<na>(?:\W|$)",
        r"\bpd\.na\b",
        r"\bmissing values?\b",
        r"\bnull values?\b",
        r"\b(?:positive |negative )?infinity\b",
        r"\bnon[- ]?finite\b",
        r"\bobject dtype\b",
        r"\bdtype object\b",
        r"\bstring values?\b.*\bnumeric\b",
        r"\bstring token\b.*\bnumeric\b",
        r"\bcould not convert string to float\b",
        r"\bfailed to parse\b",
        r"\bincompatible dtype\b",
        r"\btype mismatch\b",
        r"\bnot of numeric type\b",
        r"\bexpected numeric\b",
        r"\bnullable (?:target|label|feature|column)\b",
        r"\btarget (?:contains?|has) (?:missing|null|nan|na) values?\b",
        r"\b(?:missing|null|nan|na) (?:target|label) values?\b",
        r"\bNAType\b",
        r"\bboolean value of NA is ambiguous\b",
        r"\bcannot convert (?:float )?nan to integer\b",
        r"\bcannot convert <na> to integer\b",
    )

    _CONFIG_PATTERNS = (
        r"\binvalid parameter\b",
        r"\bparameter\b.*\bmust be\b",
        r"\bparameter\b.*\bmust be one of\b",
        r"\bunexpected keyword argument\b",
        r"\bunsupported parameter\b",
        r"\binvalid configuration\b",
        r"\bunknown parameter\b",
    )

    @staticmethod
    def _result(
        failure_type,
        confidence,
        reason,
        evidence=None,
        abstained=False,
    ):
        return {
            "failure_type": failure_type,
            "confidence": confidence,
            "reason": reason,
            "evidence": list(evidence or []),
            "abstained": bool(abstained),
        }

    @staticmethod
    def _matches(patterns, message):
        return any(
            re.search(pattern, message, flags=re.IGNORECASE)
            for pattern in patterns
        )

    @staticmethod
    def _runtime_stage(context):
        if not isinstance(context, dict):
            return ""
        runtime = context.get("runtime", {})
        if not isinstance(runtime, dict):
            return ""
        return str(runtime.get("current_stage", "")).strip().lower()

    @staticmethod
    def _missing_module_name(exception, message):
        name = getattr(exception, "name", None)
        if isinstance(name, str) and name.strip():
            return name.strip()
        match = FailureDetector._MISSING_MODULE_RE.search(message)
        return match.group("name").strip() if match else None

    @staticmethod
    def _import_context(context):
        if not isinstance(context, dict):
            return {}
        extra = context.get("import_evidence", {})
        return extra if isinstance(extra, dict) else {}

    def _classify_import(self, exception, message, context):
        exception_type = type(exception).__name__
        extra = self._import_context(context)
        missing_name = self._missing_module_name(exception, message)

        evidence = [f"exception_type={exception_type}"]
        if missing_name:
            evidence.append(f"missing_module={missing_name}")

        if self._matches(self._IMPORT_STATE_PATTERNS, message):
            return self._result(
                "unknown_runtime_failure",
                0.35,
                "Import evidence indicates an ambiguous namespace, shadowing, circular-import, concurrency, or ABI state.",
                evidence + ["import_state_ambiguity_detected"],
                abstained=True,
            )

        if extra.get("non_package_parent_module"):
            return self._result(
                "unknown_runtime_failure",
                0.30,
                "The dotted import has a non-package parent module; a missing distribution is not established.",
                evidence + [
                    f"non_package_parent_module={extra['non_package_parent_module']}"
                ],
                abstained=True,
            )

        if extra.get("local_shadow_detected") is True:
            return self._result(
                "unknown_runtime_failure",
                0.30,
                "A local module/package shadow signal prevents attributing the failure to a missing dependency.",
                evidence + ["local_shadow_detected=true"],
                abstained=True,
            )

        if extra.get("concurrent_import_state") is True:
            return self._result(
                "unknown_runtime_failure",
                0.30,
                "Import concurrency may explain the failure; a missing dependency is not established.",
                evidence + ["concurrent_import_state=true"],
                abstained=True,
            )

        if self._matches(self._DEPENDENCY_PATTERNS, message):
            return self._result(
                "dependency_error",
                0.90,
                "The message explicitly identifies a missing shared library or incompatible dependency version.",
                evidence + ["explicit_binary_or_version_dependency_evidence"],
            )

        if exception_type == "ModuleNotFoundError" and missing_name:
            if "." not in missing_name:
                return self._result(
                    "dependency_error",
                    0.99,
                    "A top-level module is explicitly reported missing without contradictory import-state evidence.",
                    evidence + ["top_level_module_missing"],
                )

            return self._result(
                "unknown_runtime_failure",
                0.40,
                "A nested module is missing, but package API, namespace, and import-path causes remain possible.",
                evidence + ["nested_module_missing_ambiguous"],
                abstained=True,
            )

        return self._result(
            "unknown_runtime_failure",
            0.35,
            "An import exception occurred, but the evidence does not prove that a dependency is missing.",
            evidence + ["import_exception_without_missing_dependency_proof"],
            abstained=True,
        )

    def detect(self, exception, context=None):
        """Classify from runtime evidence; ignore injected labels and ground truth."""
        context = context if isinstance(context, dict) else {}
        exception_type = type(exception).__name__
        message = str(exception).strip().lower()
        stage = self._runtime_stage(context)

        if exception_type in {"ModuleNotFoundError", "ImportError"}:
            return self._classify_import(exception, message, context)

        if (
            exception_type in {"OSError", "RuntimeError"}
            and self._matches(self._DEPENDENCY_PATTERNS, message)
        ):
            return self._result(
                "dependency_error",
                0.90,
                "The runtime message explicitly identifies a missing shared library or dependency-version conflict.",
                [f"exception_type={exception_type}", "explicit_dependency_message"],
            )

        if self._matches(self._SCHEMA_PATTERNS, message):
            return self._result(
                "schema_change",
                0.95,
                "Explicit column, feature-name, or feature-dimension evidence indicates a schema mismatch.",
                ["schema_or_feature_contract_message", f"stage={stage or 'unknown'}"],
            )

        key_text = message.strip(" '\"`[]") if exception_type == "KeyError" else ""
        if exception_type == "KeyError" and (
            any(token in key_text for token in ("feature", "column", "schema"))
            or any(token in stage for token in ("schema", "feature", "preprocess"))
        ):
            return self._result(
                "schema_change",
                0.78,
                "KeyError has feature/schema evidence in the key or execution stage.",
                [f"key={key_text}", f"stage={stage or 'unknown'}"],
            )

        if self._matches(self._DATA_QUALITY_PATTERNS, message):
            confidence = 0.95 if self._matches(
                (
                    r"contains nan",
                    r"missing values",
                    r"nullable target",
                    r"target contains.*(?:missing|null|nan|na)",
                ),
                message,
            ) else 0.88

            return self._result(
                "data_quality",
                confidence,
                "The message identifies missing, nullable, non-finite, or incompatible feature/target values.",
                ["data_value_or_dtype_message", f"stage={stage or 'unknown'}"],
            )

        if exception_type == "InvalidParameterError" or self._matches(
            self._CONFIG_PATTERNS, message
        ):
            confidence = 0.97 if "invalid parameter" in message else 0.95
            return self._result(
                "configuration_error",
                confidence,
                "The exception identifies an invalid or unsupported pipeline/model parameter.",
                [f"exception_type={exception_type}", f"stage={stage or 'unknown'}"],
            )

        return self._result(
            "unknown_runtime_failure",
            0.40,
            "Runtime failure detected, but the available evidence does not support a known failure family.",
            [f"exception_type={exception_type}", f"stage={stage or 'unknown'}"],
            abstained=True,
        )
