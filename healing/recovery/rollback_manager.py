"""File-level rollback for recovery artifact publication."""

import shutil
import tempfile
from pathlib import Path


class RollbackManager:
    """Restore the original state of a bounded set of files on failure."""

    def __init__(self, paths):
        self.paths = [Path(path) for path in paths]
        self._backup_dir = None
        self._originals = {}
        self._active = False
        self._committed = False

    def begin(self):
        if self._active:
            raise RuntimeError("Rollback transaction is already active.")

        self._backup_dir = tempfile.TemporaryDirectory(
            prefix="recovery-rollback-"
        )
        backup_root = Path(self._backup_dir.name)

        try:
            for index, path in enumerate(self.paths):
                if path.is_symlink():
                    raise ValueError(
                        f"Refusing to transact on symlink: {path}"
                    )

                existed = path.exists()

                if existed and not path.is_file():
                    raise ValueError(
                        f"Recovery artifact is not a regular file: {path}"
                    )

                backup_path = backup_root / str(index)

                if existed:
                    shutil.copy2(path, backup_path)

                self._originals[path] = {
                    "existed": existed,
                    "backup": backup_path,
                }

            self._active = True

        except Exception:
            self._backup_dir.cleanup()
            self._backup_dir = None
            raise

        return self

    def _cleanup_backup(self):
        backup_dir = self._backup_dir
        self._backup_dir = None

        if backup_dir is not None:
            try:
                backup_dir.cleanup()
            except OSError:
                # Artifact publication/restoration has already completed.
                # TemporaryDirectory will make a best-effort final cleanup.
                pass

    def commit(self):
        if not self._active:
            raise RuntimeError("No active rollback transaction.")

        self._committed = True
        self._active = False
        self._originals.clear()
        self._cleanup_backup()

    def rollback(self):
        if self._committed or not self._active:
            return

        errors = []

        for path, original in self._originals.items():
            try:
                if original["existed"]:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(original["backup"], path)
                else:
                    path.unlink(missing_ok=True)
            except Exception as exc:
                errors.append(
                    f"{path}: {type(exc).__name__}: {exc}"
                )

        if errors:
            # Keep the transaction active and preserve backups.
            # A later rollback() call can retry restoration.
            raise RuntimeError(
                "Rollback incomplete: " + " | ".join(errors)
            )

        self._active = False
        self._originals.clear()
        self._cleanup_backup()
