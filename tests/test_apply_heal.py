"""Tests for apply_heal — host-side application of healing patches."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from devflow_sandbox.apply_heal import (
    AppliedFile,
    ApplyPlan,
    MissingPatchArtifactError,
    NoVerdictFoundError,
    PatchDriftError,
    apply_heal_entry,
    load_last_verdict,
)


def _write_verdict(path: Path, result: str = "pass") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"result": result, "healing_patches": [], "schema_version": 1}),
        encoding="utf-8",
    )


class TestLoadLastVerdict:
    def test_single_file(self, tmp_path: Path) -> None:
        verdict = tmp_path / "verdict.json"
        _write_verdict(verdict, result="pass")
        data = load_last_verdict(tmp_path)
        assert data["result"] == "pass"

    def test_picks_newest_by_mtime(self, tmp_path: Path) -> None:
        older = tmp_path / "session-a" / "verdict.json"
        newer = tmp_path / "session-b" / "verdict.json"
        _write_verdict(older, result="fail")
        time.sleep(0.02)
        _write_verdict(newer, result="pass")
        data = load_last_verdict(tmp_path)
        assert data["result"] == "pass"

    def test_missing_raises(self, tmp_path: Path) -> None:
        with pytest.raises(NoVerdictFoundError):
            load_last_verdict(tmp_path)


def _build_artifacts(
    tmp_path: Path,
    source_name: str,
    rel: str,
    original: str,
    rewritten: str,
    attempt: int = 1,
) -> tuple[Path, Path, dict]:
    source_root = tmp_path / source_name
    (source_root / Path(rel).parent).mkdir(parents=True, exist_ok=True)
    (source_root / rel).write_text(original, encoding="utf-8")

    artifacts = tmp_path / "artifacts"
    stored = artifacts / "patches" / f"attempt-{attempt}" / "files" / source_name / rel
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(rewritten.encode("utf-8"))

    entry = {
        "attempt": attempt,
        "files": [{
            "path": f"{source_name}/{rel}",
            "stored_relpath": str(stored.relative_to(artifacts)),
            "baseline_sha256": hashlib.sha256(original.encode("utf-8")).hexdigest(),
        }],
    }
    return source_root, artifacts, entry


class TestApplyHealEntry:
    def test_applies_on_matching_sha(self, tmp_path: Path) -> None:
        source_root, artifacts, entry = _build_artifacts(
            tmp_path, "src_root", "app.py",
            original="def f():\n    return 1\n",
            rewritten="def f():\n    return 2\n",
        )
        result = apply_heal_entry(
            entry, artifacts_dir=artifacts, source_roots=[source_root]
        )
        assert isinstance(result, ApplyPlan)
        assert result.applied == [
            AppliedFile(
                host_path=source_root / "app.py",
                baseline_sha256=entry["files"][0]["baseline_sha256"],
            )
        ]
        assert (source_root / "app.py").read_text() == "def f():\n    return 2\n"

    def test_detects_drift(self, tmp_path: Path) -> None:
        source_root, artifacts, entry = _build_artifacts(
            tmp_path, "src_root", "app.py",
            original="def f():\n    return 1\n",
            rewritten="def f():\n    return 2\n",
        )
        (source_root / "app.py").write_text(
            "def f():\n    return 99\n", encoding="utf-8"
        )
        with pytest.raises(PatchDriftError) as excinfo:
            apply_heal_entry(
                entry, artifacts_dir=artifacts, source_roots=[source_root]
            )
        assert "app.py" in str(excinfo.value)
        assert (source_root / "app.py").read_text() == "def f():\n    return 99\n"

    def test_dry_run_no_writes(self, tmp_path: Path) -> None:
        source_root, artifacts, entry = _build_artifacts(
            tmp_path, "src_root", "app.py",
            original="def f():\n    return 1\n",
            rewritten="def f():\n    return 2\n",
        )
        plan = apply_heal_entry(
            entry, artifacts_dir=artifacts, source_roots=[source_root],
            dry_run=True,
        )
        assert plan.planned_count == 1
        assert plan.applied == []
        assert (source_root / "app.py").read_text() == "def f():\n    return 1\n"

    def test_missing_stored_file(self, tmp_path: Path) -> None:
        source_root, artifacts, entry = _build_artifacts(
            tmp_path, "src_root", "app.py",
            original="x\n", rewritten="y\n",
        )
        (artifacts / entry["files"][0]["stored_relpath"]).unlink()
        with pytest.raises(MissingPatchArtifactError):
            apply_heal_entry(
                entry, artifacts_dir=artifacts, source_roots=[source_root]
            )

    def test_unknown_first_segment_falls_back_to_first_source_root(
        self, tmp_path: Path,
    ) -> None:
        """Path whose first segment doesn't match any source-root name resolves
        relative to the FIRST source root. Common case: ClaudeProposer emits
        ``app.py`` (workspace-relative) instead of ``src_root/app.py``.
        """
        source_root = tmp_path / "src_root"
        (source_root).mkdir()
        target_rel = "unknown_root/app.py"
        (source_root / "unknown_root").mkdir()
        (source_root / target_rel).write_text("x\n", encoding="utf-8")

        artifacts = tmp_path / "artifacts"
        stored = artifacts / "patches" / "attempt-1" / "files" / target_rel
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_bytes(b"y\n")
        entry = {
            "attempt": 1,
            "files": [{
                "path": target_rel,
                "stored_relpath": str(stored.relative_to(artifacts)),
                "baseline_sha256": hashlib.sha256(b"x\n").hexdigest(),
            }],
        }
        result = apply_heal_entry(
            entry, artifacts_dir=artifacts, source_roots=[source_root]
        )
        assert result.applied[0].host_path == source_root / target_rel
        assert (source_root / target_rel).read_text() == "y\n"

    def test_no_source_roots_raises(self, tmp_path: Path) -> None:
        artifacts = tmp_path / "artifacts"
        artifacts.mkdir()
        entry = {
            "attempt": 1,
            "files": [{
                "path": "app.py",
                "stored_relpath": "patches/attempt-1/files/app.py",
                "baseline_sha256": "0" * 64,
            }],
        }
        with pytest.raises(MissingPatchArtifactError):
            apply_heal_entry(
                entry, artifacts_dir=artifacts, source_roots=[]
            )

    def test_empty_files_list_raises(self, tmp_path: Path) -> None:
        source_root = tmp_path / "src_root"
        source_root.mkdir()
        artifacts = tmp_path / "artifacts"
        entry = {"attempt": 1, "files": []}
        with pytest.raises(MissingPatchArtifactError):
            apply_heal_entry(
                entry, artifacts_dir=artifacts, source_roots=[source_root]
            )

    def test_rejects_stored_relpath_escape(self, tmp_path: Path) -> None:
        """stored_relpath is verdict-provided data — must not escape artifacts_dir."""
        source_root, artifacts, entry = _build_artifacts(
            tmp_path, "src_root", "app.py",
            original="x\n", rewritten="y\n",
        )
        entry["files"][0]["stored_relpath"] = "../outside.py"
        (tmp_path / "outside.py").write_bytes(b"y\n")
        with pytest.raises(MissingPatchArtifactError):
            apply_heal_entry(
                entry, artifacts_dir=artifacts, source_roots=[source_root]
            )

    def test_rejects_absolute_stored_relpath(self, tmp_path: Path) -> None:
        source_root, artifacts, entry = _build_artifacts(
            tmp_path, "src_root", "app.py",
            original="x\n", rewritten="y\n",
        )
        malicious = tmp_path / "elsewhere.py"
        malicious.write_bytes(b"y\n")
        entry["files"][0]["stored_relpath"] = str(malicious)
        with pytest.raises(MissingPatchArtifactError):
            apply_heal_entry(
                entry, artifacts_dir=artifacts, source_roots=[source_root]
            )
