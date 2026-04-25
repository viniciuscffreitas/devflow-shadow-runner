"""Host-side application of healing patches produced by the Shadow Runner.

Separation of concerns:
- Shadow Runner proposes and persists patches into <artifacts>/patches/attempt-N/.
- apply-last-heal reads the persisted artifacts and applies them to the host
  working tree with sha256 drift detection.

The Shadow Runner itself never writes to the host source — that responsibility
lives here. Keeps the hermetic guarantee intact.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class NoVerdictFoundError(FileNotFoundError):
    """No verdict.json found anywhere under the given root."""


class PatchDriftError(RuntimeError):
    """A target file's sha256 no longer matches the baseline captured at patch time."""


class MissingPatchArtifactError(FileNotFoundError):
    """A file referenced by a healing_patches entry is missing on disk."""


def load_last_verdict(artifacts_root: Path) -> dict[str, Any]:
    """Return the parsed newest verdict.json found at or below ``artifacts_root``.

    Selection: file with the largest mtime. Ties broken lexicographically.
    """
    candidates = list(artifacts_root.rglob("verdict.json"))
    if not candidates:
        raise NoVerdictFoundError(f"no verdict.json under {artifacts_root}")
    candidates.sort(key=lambda p: (p.stat().st_mtime, str(p)))
    newest = candidates[-1]
    data: dict[str, Any] = json.loads(newest.read_text(encoding="utf-8"))
    return data


@dataclass(frozen=True, slots=True)
class AppliedFile:
    host_path: Path
    baseline_sha256: str


@dataclass(frozen=True, slots=True)
class ApplyPlan:
    applied: list[AppliedFile]
    planned_count: int


def _resolve_host_path(path_field: str, source_roots: list[Path]) -> Path:
    """Resolve a verdict ``path`` field to an absolute host path.

    Resolution order (the healer + ClaudeProposer emit any of these shapes):

    1. ``<source_root_name>/<rel>`` — first segment matches a source root by
       name; remainder is joined onto that root.
    2. ``<rel>`` — no segment matches any source root. Joined onto the FIRST
       source root if it resolves to an existing file.
    3. Heuristic fallback — if neither (1) nor (2) lands on an existing
       file, walk every source root recursively and match by basename. The
       first file whose name equals the patch basename wins. Resolves the
       common "patch path uses a synthetic prefix the host doesn't know"
       case (e.g. patch says ``project/app.py``, host has ``app.py`` only).
    """
    rel = Path(path_field)
    parts = rel.parts
    if not parts:
        raise MissingPatchArtifactError(f"empty path field in entry: {path_field!r}")
    if not source_roots:
        raise MissingPatchArtifactError(
            f"no source roots configured for path {path_field!r}"
        )

    first, *rest = parts
    root = next((s for s in source_roots if s.name == first), None)
    if root is not None:
        candidate = root.joinpath(*rest) if rest else root
        if candidate.is_file() or not candidate.exists():
            return candidate

    direct = source_roots[0].joinpath(*parts)
    if direct.is_file():
        return direct

    basename = rel.name
    for src in source_roots:
        if not src.is_dir():
            continue
        for found in src.rglob(basename):
            if found.is_file():
                return found

    return direct


def apply_heal_entry(
    entry: dict[str, Any],
    *,
    artifacts_dir: Path,
    source_roots: list[Path],
    dry_run: bool = False,
) -> ApplyPlan:
    """Apply one ``healing_patches`` entry onto the host source tree.

    Integrity guard: sha256 of current host bytes must match ``baseline_sha256``
    recorded when the patch was proposed. Abort-on-first-drift — never apply a
    partial set. Writes are atomic per file (tmp + rename).
    """
    files = entry.get("files") or []
    if not files:
        raise MissingPatchArtifactError(
            f"entry attempt={entry.get('attempt')!r} has no 'files' — "
            f"regenerate the verdict with the current healer and retry."
        )

    plans: list[tuple[Path, Path, str]] = []
    artifacts_root_resolved = artifacts_dir.resolve()
    for f in files:
        host_path = _resolve_host_path(f["path"], source_roots)
        stored = (artifacts_dir / f["stored_relpath"]).resolve()
        if not stored.is_relative_to(artifacts_root_resolved):
            raise MissingPatchArtifactError(
                f"stored_relpath escapes artifacts_dir: {f['stored_relpath']!r}"
            )
        if not stored.is_file():
            raise MissingPatchArtifactError(f"stored patch file missing: {stored}")
        current_bytes = host_path.read_bytes() if host_path.is_file() else b""
        current_sha = hashlib.sha256(current_bytes).hexdigest()
        if current_sha != f["baseline_sha256"]:
            raise PatchDriftError(
                f"{f['path']}: host sha256 {current_sha[:12]} differs from "
                f"baseline {f['baseline_sha256'][:12]} — refuse to overwrite"
            )
        plans.append((host_path, stored, f["baseline_sha256"]))

    if dry_run:
        return ApplyPlan(applied=[], planned_count=len(plans))

    applied: list[AppliedFile] = []
    for host_path, stored, baseline_sha in plans:
        host_path.parent.mkdir(parents=True, exist_ok=True)
        new_bytes = stored.read_bytes()
        tmp = host_path.with_suffix(host_path.suffix + ".devflow-tmp")
        tmp.write_bytes(new_bytes)
        os.replace(tmp, host_path)
        applied.append(AppliedFile(host_path=host_path, baseline_sha256=baseline_sha))
    return ApplyPlan(applied=applied, planned_count=len(plans))
