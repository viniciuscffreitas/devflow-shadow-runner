"""Tests for auto_promote — post-heal host application with safety gates."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from devflow_sandbox.auto_promote import (
    AutoPromoteOutcome,
    auto_promote,
    should_auto_promote,
)


def _verdict_dict(**kw: object) -> dict:
    base = {
        "result": "pass",
        "healed": True,
        "exit_code": 0,
        "heal_attempts": 1,
        "healing_patches": [],
    }
    base.update(kw)
    return base


class TestShouldAutoPromote:
    def test_all_conditions_met(self) -> None:
        v = _verdict_dict(
            healing_patches=[{"attempt": 1, "files": [{"path": "p"}]}]
        )
        assert should_auto_promote(v) is True

    def test_off_when_not_healed(self) -> None:
        v = _verdict_dict(healed=False)
        assert should_auto_promote(v) is False

    def test_off_when_result_not_pass(self) -> None:
        v = _verdict_dict(result="fail")
        assert should_auto_promote(v) is False

    def test_off_when_exit_code_nonzero(self) -> None:
        v = _verdict_dict(exit_code=1)
        assert should_auto_promote(v) is False

    def test_off_when_no_files_in_patches(self) -> None:
        v = _verdict_dict(healing_patches=[{"attempt": 1, "files": []}])
        assert should_auto_promote(v) is False

    def test_off_when_exit_code_is_none(self) -> None:
        """None must NOT pass as zero — spec says exit_code == 0, not 'falsy'."""
        v = _verdict_dict(
            healing_patches=[{"attempt": 1, "files": [{"path": "p"}]}]
        )
        v["exit_code"] = None
        assert should_auto_promote(v) is False


class TestAutoPromote:
    def test_records_applied_outcome(self, tmp_path: Path) -> None:
        source_root = tmp_path / "pkg"
        source_root.mkdir()
        (source_root / "app.py").write_text("x = 1\n", encoding="utf-8")
        artifacts = tmp_path / "artifacts"
        stored = artifacts / "patches" / "attempt-1" / "files" / "pkg" / "app.py"
        stored.parent.mkdir(parents=True)
        stored.write_bytes(b"x = 2\n")

        verdict = _verdict_dict(healing_patches=[{
            "attempt": 1,
            "files": [{
                "path": "pkg/app.py",
                "stored_relpath": "patches/attempt-1/files/pkg/app.py",
                "baseline_sha256": hashlib.sha256(b"x = 1\n").hexdigest(),
            }],
        }])

        outcome = auto_promote(
            verdict=verdict,
            artifacts_dir=artifacts,
            source_roots=[source_root],
        )

        assert outcome == AutoPromoteOutcome.APPLIED
        assert (source_root / "app.py").read_text() == "x = 2\n"

        log_path = artifacts / "apply_heal.log.jsonl"
        assert log_path.is_file()
        line = log_path.read_text(encoding="utf-8").strip()
        entry = json.loads(line)
        assert entry["outcome"] == "applied"
        assert entry["attempt"] == 1
        assert entry["files"] == ["pkg/app.py"]

    def test_logs_drift(self, tmp_path: Path) -> None:
        source_root = tmp_path / "pkg"
        source_root.mkdir()
        (source_root / "app.py").write_text("x = 99\n", encoding="utf-8")  # drift
        artifacts = tmp_path / "artifacts"
        stored = artifacts / "patches" / "attempt-1" / "files" / "pkg" / "app.py"
        stored.parent.mkdir(parents=True)
        stored.write_bytes(b"x = 2\n")

        verdict = _verdict_dict(healing_patches=[{
            "attempt": 1,
            "files": [{
                "path": "pkg/app.py",
                "stored_relpath": "patches/attempt-1/files/pkg/app.py",
                "baseline_sha256": hashlib.sha256(b"x = 1\n").hexdigest(),
            }],
        }])

        outcome = auto_promote(
            verdict=verdict,
            artifacts_dir=artifacts,
            source_roots=[source_root],
        )

        assert outcome == AutoPromoteOutcome.DRIFT
        assert (source_root / "app.py").read_text() == "x = 99\n"
        entry = json.loads(
            (artifacts / "apply_heal.log.jsonl").read_text(encoding="utf-8").strip()
        )
        assert entry["outcome"] == "drift"
        assert "reason" in entry

    def test_skipped_logs_when_conditions_not_met(self, tmp_path: Path) -> None:
        artifacts = tmp_path / "artifacts"
        artifacts.mkdir()
        verdict = _verdict_dict(healed=False)

        outcome = auto_promote(
            verdict=verdict,
            artifacts_dir=artifacts,
            source_roots=[],
        )

        assert outcome == AutoPromoteOutcome.SKIPPED
        entry = json.loads(
            (artifacts / "apply_heal.log.jsonl").read_text(encoding="utf-8").strip()
        )
        assert entry["outcome"] == "skipped"
