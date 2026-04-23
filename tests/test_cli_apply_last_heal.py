"""CLI integration tests for ``devflow_sandbox apply-last-heal``."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from typer.testing import CliRunner

from devflow_sandbox.cli import app


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _scaffold(tmp_path: Path) -> tuple[Path, Path]:
    source_root = tmp_path / "pkg"
    source_root.mkdir()
    (source_root / "app.py").write_text("x = 1\n", encoding="utf-8")

    artifacts = tmp_path / "artifacts"
    files_dir = artifacts / "patches" / "attempt-2" / "files" / "pkg"
    files_dir.mkdir(parents=True)
    (files_dir / "app.py").write_bytes(b"x = 2\n")

    verdict = {
        "result": "pass",
        "healed": True,
        "heal_attempts": 2,
        "healing_patches": [
            {"attempt": 1, "files": []},
            {
                "attempt": 2,
                "files": [{
                    "path": "pkg/app.py",
                    "stored_relpath": "patches/attempt-2/files/pkg/app.py",
                    "baseline_sha256": _sha(b"x = 1\n"),
                }],
            },
        ],
        "schema_version": 1,
    }
    (artifacts / "verdict.json").write_text(
        json.dumps(verdict), encoding="utf-8"
    )
    return source_root, artifacts


def test_apply_last_heal_applies_latest_attempt(tmp_path: Path) -> None:
    source_root, artifacts = _scaffold(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "apply-last-heal",
            "--artifacts", str(artifacts),
            "--source", str(source_root),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Applying patch to 1 files (Attempt 2)" in result.output
    assert (source_root / "app.py").read_text() == "x = 2\n"


def test_apply_last_heal_dry_run(tmp_path: Path) -> None:
    source_root, artifacts = _scaffold(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "apply-last-heal",
            "--artifacts", str(artifacts),
            "--source", str(source_root),
            "--dry-run",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "dry-run" in result.output.lower()
    assert (source_root / "app.py").read_text() == "x = 1\n"


def test_apply_last_heal_exits_nonzero_on_drift(tmp_path: Path) -> None:
    source_root, artifacts = _scaffold(tmp_path)
    (source_root / "app.py").write_text("x = 99\n", encoding="utf-8")
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "apply-last-heal",
            "--artifacts", str(artifacts),
            "--source", str(source_root),
        ],
    )
    assert result.exit_code != 0
    assert "drift" in result.output.lower()
    assert (source_root / "app.py").read_text() == "x = 99\n"


def test_apply_last_heal_no_verdict_found(tmp_path: Path) -> None:
    source_root = tmp_path / "pkg"
    source_root.mkdir()
    artifacts = tmp_path / "empty"
    artifacts.mkdir()
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "apply-last-heal",
            "--artifacts", str(artifacts),
            "--source", str(source_root),
        ],
    )
    assert result.exit_code != 0
    assert "verdict" in result.output.lower()
