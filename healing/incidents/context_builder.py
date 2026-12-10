"""Build structured incident context without performing import probes."""

import re
import sys
import traceback
from pathlib import Path


class ContextBuilder:
    """Capture runtime, exception, and conservative import evidence."""

    _MISSING_MODULE_RE = re.compile(
        r"\bno module named\s+['\"]([^'\"]+)['\"]",
        re.IGNORECASE,
    )

    @classmethod
    def _missing_module(cls, exception):
        name = getattr(exception, "name", None)
        if isinstance(name, str) and name.strip():
            return name.strip()

        match = cls._MISSING_MODULE_RE.search(str(exception))
        return match.group(1).strip() if match else None

    @staticmethod
    def _traceback_frames(exception, limit=8):
        frames = traceback.extract_tb(exception.__traceback__)
        return [
            {
                "file": Path(frame.filename).name,
                "function": frame.name,
                "line": frame.lineno,
            }
            for frame in frames[-limit:]
        ]

    @staticmethod
    def _loaded_parent_evidence(missing_module):
        evidence = {
            "missing_module": missing_module,
            "parent_module": None,
            "parent_module_loaded": False,
            "parent_is_package": None,
            "parent_module_file_basename": None,
            "non_package_parent_module": None,
        }

        if not isinstance(missing_module, str) or "." not in missing_module:
            return evidence

        parent_name = missing_module.rpartition(".")[0]
        evidence["parent_module"] = parent_name

        # Inspect only modules already loaded by the process. Do not import,
        # call find_spec(), or execute package initialization code.
        parent = sys.modules.get(parent_name)
        if parent is None:
            return evidence

        is_package = getattr(parent, "__path__", None) is not None
        evidence["parent_module_loaded"] = True
        evidence["parent_is_package"] = is_package

        parent_file = getattr(parent, "__file__", None)
        if isinstance(parent_file, str) and parent_file:
            evidence["parent_module_file_basename"] = Path(parent_file).name

        if not is_package:
            evidence["non_package_parent_module"] = parent_name

        return evidence

    def build(
        self,
        exception,
        monitor_state,
        config,
        failure_type=None,
        baseline_config=None,
        failure_case_id=None,
        failure_parameters=None,
        ground_truth=None,
        repeat_index=0,
    ):
        missing_module = self._missing_module(exception)
        frames = self._traceback_frames(exception)

        return {
            "runtime": monitor_state,
            "failure_injection": {
                "requested_type": failure_type,
                "case_id": failure_case_id,
                "repeat_index": repeat_index,
                "parameters": failure_parameters or {},
                "ground_truth": ground_truth or {},
            },
            "exception": {
                "type": type(exception).__name__,
                "message": str(exception),
                "missing_module": missing_module,
                "traceback_frames": frames,
            },
            "import_evidence": self._loaded_parent_evidence(
                missing_module
            ),
            "model": config.get("model", {}),
            "baseline_config": baseline_config or {},
            "split": config.get("split", {}),
        }
