"""Orquestrador do ciclo de vida do sandbox.

State machine: INIT -> SNAPSHOTTED -> PROVISIONED -> RAN -> VERDICT_EMITTED.
Cada fase só pode ser alcançada em sequência. ``cleanup`` pode rodar em
qualquer fase e é sempre idempotente.

Verdict é o artefato final — JSON com schema_version 1, invariante cross-platform.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Any

_VERDICT_SCHEMA_VERSION = 2


class LifecyclePhase(IntEnum):
    INIT = 0
    SNAPSHOTTED = 1
    PROVISIONED = 2
    RAN = 3
    VERDICT_EMITTED = 4


@dataclass
class LifecycleState:
    phase: LifecyclePhase = LifecyclePhase.INIT

    def advance_to(self, next_phase: LifecyclePhase) -> None:
        if next_phase != self.phase + 1:
            raise RuntimeError(
                f"Ordem de fases violada: atual={self.phase.name}, "
                f"tentando {next_phase.name}."
            )
        self.phase = next_phase

    def require_at_least(self, minimum: LifecyclePhase) -> None:
        if self.phase < minimum:
            raise RuntimeError(
                f"Fase {minimum.name} ainda não alcançada — "
                f"estado atual: {self.phase.name}."
            )


@dataclass(slots=True)
class Verdict:
    """Veredito estruturado — schema estável cross-platform."""

    snapshot_hash: str = ""
    arch: str = ""
    runner_image_digest: str = ""
    sidecars: list[dict[str, Any]] = field(default_factory=list)
    hermetic_checks: dict[str, str] = field(default_factory=dict)
    started_at: str = ""
    finished_at: str = ""
    duration_seconds: int = 0
    exit_code: int = -1
    result: str = "unknown"  # 'pass' | 'fail' | 'error' | 'unknown'
    artifacts: list[str] = field(default_factory=list)
    run_stdout_tail: str = ""
    run_stderr_tail: str = ""
    healed: bool = False
    heal_attempts: int = 0
    healing_patches: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def empty(cls) -> Verdict:
        return cls()

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["schema_version"] = _VERDICT_SCHEMA_VERSION
        return d

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False)

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_json() + "\n", encoding="utf-8")
