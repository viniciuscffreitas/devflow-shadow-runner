"""Auto-promotion: apply healing patches to the host after a successful heal.

The healer runs inside the sandbox and produces a verdict. When the user
opts in (``heal --auto-promote``), this module decides whether the verdict
qualifies for automatic host application, then delegates to
:func:`devflow_sandbox.apply_heal.apply_heal_entry`.

Safety gates (all must be true before applying):
  * ``result == "pass"``
  * ``healed is True``
  * ``exit_code == 0``
  * at least one ``healing_patches`` entry has a non-empty ``files`` list

The sha256 drift guard from ``apply_heal_entry`` still fires — if any host
file moved between patch proposal and auto-promote, the apply aborts without
partial writes.

Every invocation writes one line to ``<artifacts>/apply_heal.log.jsonl`` so
the dashboard can distinguish proposed-only vs applied-on-host heals.
"""

from __future__ import annotations

import enum
import json
import time
from pathlib import Path
from typing import Any

from devflow_sandbox.apply_heal import (
    MissingPatchArtifactError,
    PatchDriftError,
    apply_heal_entry,
)


class AutoPromoteOutcome(enum.StrEnum):
    APPLIED = "applied"
    DRIFT = "drift"
    ERROR = "error"
    SKIPPED = "skipped"


def should_auto_promote(verdict: dict[str, Any]) -> bool:
    """Return True iff the verdict is safe to auto-apply to the host."""
    if verdict.get("result") != "pass":
        return False
    if not verdict.get("healed"):
        return False
    if verdict.get("exit_code") != 0:
        return False
    patches = verdict.get("healing_patches") or []
    return any(p.get("files") for p in patches)


def _pick_entry(verdict: dict[str, Any]) -> dict[str, Any]:
    candidates: list[dict[str, Any]] = [
        p for p in verdict.get("healing_patches") or [] if p.get("files")
    ]
    if not candidates:
        raise MissingPatchArtifactError(
            "auto_promote invariant violated: no healing_patches entry with files"
        )
    return candidates[-1]


def _log(
    artifacts_dir: Path,
    *,
    attempt: int,
    files: list[str],
    outcome: AutoPromoteOutcome,
    reason: str | None = None,
) -> None:
    path = artifacts_dir / "apply_heal.log.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "attempt": attempt,
        "files": files,
        "outcome": outcome.value,
    }
    if reason is not None:
        record["reason"] = reason
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def auto_promote(
    *,
    verdict: dict[str, Any],
    artifacts_dir: Path,
    source_roots: list[Path],
) -> AutoPromoteOutcome:
    """Apply the last healing_patches entry to the host. Log outcome."""
    if not should_auto_promote(verdict):
        _log(
            artifacts_dir,
            attempt=-1,
            files=[],
            outcome=AutoPromoteOutcome.SKIPPED,
            reason="conditions not met",
        )
        return AutoPromoteOutcome.SKIPPED

    entry = _pick_entry(verdict)
    file_paths = [f["path"] for f in entry["files"]]

    try:
        apply_heal_entry(
            entry,
            artifacts_dir=artifacts_dir,
            source_roots=source_roots,
        )
    except PatchDriftError as e:
        _log(
            artifacts_dir,
            attempt=entry["attempt"],
            files=file_paths,
            outcome=AutoPromoteOutcome.DRIFT,
            reason=str(e),
        )
        return AutoPromoteOutcome.DRIFT
    except (MissingPatchArtifactError, OSError) as e:
        _log(
            artifacts_dir,
            attempt=entry["attempt"],
            files=file_paths,
            outcome=AutoPromoteOutcome.ERROR,
            reason=str(e),
        )
        return AutoPromoteOutcome.ERROR

    _log(
        artifacts_dir,
        attempt=entry["attempt"],
        files=file_paths,
        outcome=AutoPromoteOutcome.APPLIED,
    )
    return AutoPromoteOutcome.APPLIED
