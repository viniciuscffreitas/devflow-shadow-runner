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


def test_heal_auto_promote_end_to_end(
    tmp_path: Path, monkeypatch
) -> None:
    """`heal --auto-promote` wires through to auto_promote and writes host."""
    from devflow_sandbox import cli as cli_mod
    from devflow_sandbox.healer import HealResult
    from devflow_sandbox.lifecycle import Verdict

    source_root = tmp_path / "pkg"
    source_root.mkdir()
    (source_root / "app.py").write_text("x = 1\n", encoding="utf-8")
    artifacts = tmp_path / "artifacts"
    stored = artifacts / "patches" / "attempt-2" / "files" / "pkg" / "app.py"
    stored.parent.mkdir(parents=True)
    stored.write_bytes(b"x = 2\n")

    fake_verdict = Verdict(
        snapshot_hash="deadbeef",
        exit_code=0,
        result="pass",
        healed=True,
        heal_attempts=2,
        healing_patches=[
            {
                "attempt": 2,
                "files": [{
                    "path": "pkg/app.py",
                    "stored_relpath": "patches/attempt-2/files/pkg/app.py",
                    "baseline_sha256": _sha(b"x = 1\n"),
                }],
            }
        ],
    )

    class _FakeHealer:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def heal(self, **kwargs) -> HealResult:
            return HealResult(
                final_verdict=fake_verdict,
                healed=True,
                attempts=2,
                patches_applied=1,
            )

    class _FakeProposer:
        def __init__(self, *args, **kwargs) -> None:
            pass

    monkeypatch.setattr(cli_mod, "SelfHealer", _FakeHealer)
    monkeypatch.setattr(cli_mod, "ClaudeSubprocessProposer", _FakeProposer)

    config = tmp_path / "sandbox.yaml"
    config.write_text("", encoding="utf-8")
    lock = tmp_path / "sandbox.lock.yaml"
    lock.write_text("", encoding="utf-8")
    wiki = tmp_path / "wiki"
    wiki.mkdir()

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "heal",
            "--config", str(config),
            "--lock", str(lock),
            "--source", str(source_root),
            "--wiki", str(wiki),
            "--artifacts", str(artifacts),
            "--auto-promote",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "auto-promote: applied" in result.output
    assert (source_root / "app.py").read_text() == "x = 2\n"

    log_path = artifacts / "apply_heal.log.jsonl"
    entry = json.loads(log_path.read_text(encoding="utf-8").strip())
    assert entry["outcome"] == "applied"
    assert entry["attempt"] == 2
