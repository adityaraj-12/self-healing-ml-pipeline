from pathlib import Path

import pytest

from healing.recovery.rollback_manager import RollbackManager


def test_rollback_restores_existing_files(tmp_path):
    model = tmp_path / "model.joblib"
    metrics = tmp_path / "metrics.json"

    model.write_bytes(b"original-model")
    metrics.write_text('{"original": true}', encoding="utf-8")

    transaction = RollbackManager([model, metrics]).begin()

    model.write_bytes(b"replacement-model")
    metrics.write_text('{"replacement": true}', encoding="utf-8")

    transaction.rollback()

    assert model.read_bytes() == b"original-model"
    assert metrics.read_text(encoding="utf-8") == '{"original": true}'


def test_rollback_removes_new_files(tmp_path):
    model = tmp_path / "model.joblib"
    metrics = tmp_path / "metrics.json"

    transaction = RollbackManager([model, metrics]).begin()

    model.write_bytes(b"new-model")
    metrics.write_text('{"new": true}', encoding="utf-8")

    transaction.rollback()

    assert not model.exists()
    assert not metrics.exists()


def test_commit_keeps_published_files(tmp_path):
    model = tmp_path / "model.joblib"
    metrics = tmp_path / "metrics.json"

    transaction = RollbackManager([model, metrics]).begin()

    model.write_bytes(b"committed-model")
    metrics.write_text('{"committed": true}', encoding="utf-8")

    transaction.commit()
    transaction.rollback()

    assert model.read_bytes() == b"committed-model"
    assert metrics.read_text(encoding="utf-8") == '{"committed": true}'


def test_symlink_target_is_rejected(tmp_path):
    target = tmp_path / "target.txt"
    target.write_text("keep", encoding="utf-8")

    link = tmp_path / "artifact.txt"
    link.symlink_to(target)

    with pytest.raises(ValueError, match="symlink"):
        RollbackManager([link]).begin()

    assert target.read_text(encoding="utf-8") == "keep"


def test_rollback_attempts_all_files_and_preserves_backup_on_error(
    monkeypatch, tmp_path
):
    model = tmp_path / "model.joblib"
    metrics = tmp_path / "metrics.json"

    model.write_bytes(b"original-model")
    metrics.write_bytes(b"original-metrics")

    transaction = RollbackManager([model, metrics]).begin()

    model.write_bytes(b"replacement-model")
    metrics.write_bytes(b"replacement-metrics")

    original_copy2 = __import__(
        "healing.recovery.rollback_manager",
        fromlist=["shutil"],
    ).shutil.copy2

    calls = []

    def fail_first_restore(src, dst, *args, **kwargs):
        calls.append(Path(dst))

        if Path(dst) == model:
            raise OSError("injected restore failure")

        return original_copy2(src, dst, *args, **kwargs)

    monkeypatch.setattr(
        "healing.recovery.rollback_manager.shutil.copy2",
        fail_first_restore,
    )

    with pytest.raises(RuntimeError, match="Rollback incomplete"):
        transaction.rollback()

    assert model.read_bytes() == b"replacement-model"
    assert metrics.read_bytes() == b"original-metrics"
    assert calls == [model, metrics]
    assert transaction._active is True
    assert transaction._backup_dir is not None
    assert Path(transaction._backup_dir.name).exists()

    monkeypatch.setattr(
        "healing.recovery.rollback_manager.shutil.copy2",
        original_copy2,
    )

    transaction.rollback()

    assert model.read_bytes() == b"original-model"
    assert metrics.read_bytes() == b"original-metrics"
    assert transaction._active is False
    assert transaction._backup_dir is None



def test_backup_cleanup_failure_does_not_reverse_commit(
    monkeypatch, tmp_path
):
    model = tmp_path / "model.joblib"
    model.write_bytes(b"published-model")

    transaction = RollbackManager([model]).begin()

    def fail_cleanup():
        raise OSError("injected cleanup failure")

    monkeypatch.setattr(transaction._backup_dir, "cleanup", fail_cleanup)

    transaction.commit()

    assert transaction._committed is True
    assert transaction._active is False
    assert model.read_bytes() == b"published-model"
    assert transaction._backup_dir is None
