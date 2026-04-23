"""Parser de sandbox.yaml — config user-editable.

Distinção crítica:
- sandbox.yaml: **o que** rodar (comando, sidecars, mounts) — escrito à mão.
- sandbox.lock.yaml: **com que** digests — gerado, commitado.

Validação é estrita no load: nomes duplicados de sidecar, paths relativos em
container (inválidos), timeout negativo, etc. são erros explícitos em vez
de bugs sutis que só aparecem depois.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from devflow_sandbox.errors import ManifestError

_RESERVED_NAMES = frozenset({"runner"})
_VALID_NETWORK_MODES = frozenset({"internal", "bridge"})


@dataclass(frozen=True, slots=True)
class HealthcheckConfig:
    cmd: list[str]
    retries: int = 10
    interval_seconds: int = 1

    def __post_init__(self) -> None:
        if not self.cmd:
            raise ManifestError("healthcheck.cmd não pode ser vazio.")
        if self.retries <= 0:
            raise ManifestError("healthcheck.retries deve ser > 0.")
        if self.interval_seconds < 0:
            raise ManifestError("healthcheck.interval_seconds deve ser >= 0.")


@dataclass(frozen=True, slots=True)
class MountConfig:
    host: str
    container: str
    readonly: bool = False

    def __post_init__(self) -> None:
        if not self.container.startswith("/"):
            raise ManifestError(
                f"mount.container precisa ser caminho absoluto, recebido: {self.container!r}"
            )


@dataclass(frozen=True, slots=True)
class RunnerConfig:
    image_ref: str
    command: list[str]
    workdir: str = "/app"
    user: str = "1000:1000"
    timeout_seconds: int = 300
    env: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.image_ref:
            raise ManifestError("runner.image_ref é obrigatório.")
        if not self.command:
            raise ManifestError("runner.command não pode ser vazio.")
        if self.timeout_seconds <= 0:
            raise ManifestError("runner.timeout_seconds deve ser > 0.")


@dataclass(frozen=True, slots=True)
class SidecarConfig:
    name: str
    image_ref: str
    env: dict[str, str] = field(default_factory=dict)
    healthcheck: HealthcheckConfig | None = None

    def __post_init__(self) -> None:
        if not self.name:
            raise ManifestError("sidecar.name é obrigatório.")
        if self.name in _RESERVED_NAMES:
            raise ManifestError(
                f"Nome {self.name!r} é reservado para o runner — não pode ser sidecar."
            )
        if not self.image_ref:
            raise ManifestError(f"sidecar {self.name!r}: image_ref é obrigatório.")


@dataclass(frozen=True, slots=True)
class SandboxConfig:
    runner: RunnerConfig
    sidecars: list[SidecarConfig] = field(default_factory=list)
    mounts: list[MountConfig] = field(default_factory=list)
    artifacts_dir: str = "./sandbox-output"
    network_mode: str = "internal"  # 'internal' (hermético) ou 'bridge' (c/ internet)

    def __post_init__(self) -> None:
        seen: set[str] = set()
        for s in self.sidecars:
            if s.name in seen:
                raise ManifestError(f"Nome de sidecar duplicado: {s.name!r}")
            seen.add(s.name)
        if self.network_mode not in _VALID_NETWORK_MODES:
            raise ManifestError(
                f"network_mode inválido: {self.network_mode!r}. "
                f"Valores aceitos: {sorted(_VALID_NETWORK_MODES)}"
            )

    @classmethod
    def load(cls, path: Path) -> SandboxConfig:
        if not path.exists():
            raise ManifestError(f"sandbox.yaml não encontrado: {path}")
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            raise ManifestError(f"YAML inválido em {path}: {e}") from e
        return cls._from_dict(raw or {})

    @classmethod
    def _from_dict(cls, raw: Any) -> SandboxConfig:
        if not isinstance(raw, dict):
            raise ManifestError("sandbox.yaml deve ter mapping no nível raiz.")
        runner_raw = raw.get("runner")
        if not runner_raw:
            raise ManifestError("Campo obrigatório 'runner' ausente.")
        runner = _parse_runner(runner_raw)
        sidecars = [_parse_sidecar(s) for s in raw.get("sidecars") or []]
        mounts = [_parse_mount(m) for m in raw.get("mounts") or []]
        artifacts_dir = raw.get("artifacts_dir", "./sandbox-output")
        network_mode = raw.get("network_mode", "internal")
        return cls(
            runner=runner,
            sidecars=sidecars,
            mounts=mounts,
            artifacts_dir=artifacts_dir,
            network_mode=network_mode,
        )


def _parse_runner(raw: dict[str, Any]) -> RunnerConfig:
    if "image_ref" not in raw:
        raise ManifestError("runner.image_ref ausente.")
    return RunnerConfig(
        image_ref=raw["image_ref"],
        command=list(raw.get("command") or []),
        workdir=raw.get("workdir", "/app"),
        user=raw.get("user", "1000:1000"),
        timeout_seconds=int(raw.get("timeout_seconds", 300)),
        env=dict(raw.get("env") or {}),
    )


def _parse_sidecar(raw: dict[str, Any]) -> SidecarConfig:
    hc_raw = raw.get("healthcheck")
    healthcheck: HealthcheckConfig | None = None
    if hc_raw:
        healthcheck = HealthcheckConfig(
            cmd=list(hc_raw["cmd"]),
            retries=int(hc_raw.get("retries", 10)),
            interval_seconds=int(hc_raw.get("interval_seconds", 1)),
        )
    return SidecarConfig(
        name=raw.get("name", ""),
        image_ref=raw.get("image_ref", ""),
        env=dict(raw.get("env") or {}),
        healthcheck=healthcheck,
    )


def _parse_mount(raw: dict[str, Any]) -> MountConfig:
    return MountConfig(
        host=raw["host"],
        container=raw["container"],
        readonly=bool(raw.get("readonly", False)),
    )
