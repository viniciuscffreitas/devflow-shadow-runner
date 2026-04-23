"""Orquestrador de alto nível — amarra config + snapshot + network + verdict.

Esta é a API consumida pelo CLI. Mantém estado em memória para o ciclo
de vida e garante teardown via context manager.

Escopo M2/M3: integração com Docker real. Self-healing e scenario
proliferation ficam como hooks (callables opcionais) que a próxima
sessão preenche.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from devflow_sandbox.arch import Arch, detect_host_arch
from devflow_sandbox.config import SandboxConfig
from devflow_sandbox.docker_client import DockerClient
from devflow_sandbox.lifecycle import LifecyclePhase, LifecycleState, Verdict
from devflow_sandbox.manifest import Manifest
from devflow_sandbox.memory import SandboxMemory
from devflow_sandbox.network import HermeticNetwork, HermeticProbe, Sidecar
from devflow_sandbox.snapshot import compute_snapshot_hash

# Hook opcionais para extensão em sessão futura:
# - patch_proposer: (ctx) -> str | None, propõe patch para tentativa de cura
# - scenario_generator: (config) -> list[SandboxConfig], gera variações
PatchProposer = Callable[["HealContext"], str | None]
ScenarioGenerator = Callable[[SandboxConfig], list[SandboxConfig]]


@dataclass(slots=True)
class HealContext:
    snapshot_hash: str
    arch: str
    exit_code: int
    stderr_tail: str
    stdout_tail: str
    attempt: int
    memory_index: str


@dataclass(slots=True)
class Orchestrator:
    """Orquestra snapshot -> provision -> run -> verdict -> cleanup."""

    config_path: Path
    lock_path: Path
    source_dirs: list[Path]
    wiki_dir: Path
    artifacts_dir: Path
    docker: DockerClient
    _config: SandboxConfig | None = None
    _manifest: Manifest | None = None
    _arch: Arch | None = None
    _snapshot_hash: str | None = None
    _network: HermeticNetwork | None = None
    _sidecars: list[Sidecar] = field(default_factory=list)
    _runner_container: Any | None = None
    _state: LifecycleState = field(default_factory=LifecycleState)
    _verdict: Verdict = field(default_factory=Verdict.empty)
    _started_at: float = 0.0
    _memory: SandboxMemory | None = None

    @classmethod
    def from_paths(
        cls,
        *,
        config_path: Path,
        lock_path: Path,
        source_dirs: list[Path],
        wiki_dir: Path,
        artifacts_dir: Path,
    ) -> Orchestrator:
        docker = DockerClient.from_env()
        return cls(
            config_path=config_path,
            lock_path=lock_path,
            source_dirs=source_dirs,
            wiki_dir=wiki_dir,
            artifacts_dir=artifacts_dir,
            docker=docker,
        )

    @property
    def memory(self) -> SandboxMemory:
        if self._memory is None:
            self._memory = SandboxMemory(root=self.wiki_dir)
            self._memory.ensure_initialized()
        return self._memory

    def snapshot(self) -> str:
        self._config = SandboxConfig.load(self.config_path)
        self._manifest = Manifest.load(self.lock_path)
        self._arch = detect_host_arch()
        self._snapshot_hash = compute_snapshot_hash(
            self.config_path, self.lock_path, self.source_dirs
        )
        self._verdict.snapshot_hash = self._snapshot_hash
        self._verdict.arch = self._arch.name
        self._state.advance_to(LifecyclePhase.SNAPSHOTTED)
        return self._snapshot_hash

    def provision(self) -> None:
        self._state.require_at_least(LifecyclePhase.SNAPSHOTTED)
        assert self._config is not None
        assert self._manifest is not None
        assert self._arch is not None
        assert self._snapshot_hash is not None

        self.docker.ping()

        runner_ref = self._manifest.resolve(self._config.runner.image_ref, self._arch)
        self.docker.pull_by_digest(runner_ref, self._arch)
        self._verdict.runner_image_digest = runner_ref.full

        self._network = HermeticNetwork.create(
            sdk=self.docker.sdk,
            snapshot_hash=self._snapshot_hash,
            mode=self._config.network_mode,
        )

        for sc_cfg in self._config.sidecars:
            sc_ref = self._manifest.resolve(sc_cfg.image_ref, self._arch)
            self.docker.pull_by_digest(sc_ref, self._arch)
            sidecar = Sidecar.start(
                sdk=self.docker.sdk,
                config=sc_cfg,
                image_digest=sc_ref.full,
                network_name=self._network.name,
                platform=self._arch.docker_platform,
            )
            sidecar.wait_healthy()
            self._sidecars.append(sidecar)
            self._verdict.sidecars.append(
                {"name": sc_cfg.name, "digest": sc_ref.full, "healthy": True}
            )

        self._state.advance_to(LifecyclePhase.PROVISIONED)

    def run(self, *, verify_hermetic: bool = True) -> int:
        """Executa runner container. Retorna exit_code."""
        self._state.require_at_least(LifecyclePhase.PROVISIONED)
        assert self._config is not None
        assert self._arch is not None
        assert self._network is not None
        assert self._manifest is not None

        self._started_at = time.time()
        self._verdict.started_at = _iso_now()

        runner_ref = self._manifest.resolve(self._config.runner.image_ref, self._arch)

        volumes = _build_volume_binds(
            self._config.mounts, base_dir=self.config_path.parent
        )

        runner = self.docker.sdk.containers.run(
            image=runner_ref.full,
            command=self._config.runner.command,
            network=self._network.name,
            environment=dict(self._config.runner.env),
            working_dir=self._config.runner.workdir,
            user=self._config.runner.user,
            volumes=volumes,
            platform=self._arch.docker_platform,
            detach=True,
            stderr=True,
            stdout=True,
        )
        self._runner_container = runner

        if verify_hermetic:
            probe = HermeticProbe(sdk=self.docker.sdk, container=runner)
            try:
                probe.verify(expected_sidecars=[s.name for s in self._sidecars])
                self._verdict.hermetic_checks = {
                    "dns_external": "blocked",
                    "tcp_external": "blocked",
                    "sidecars_reachable": "ok",
                }
            except Exception:
                self._verdict.hermetic_checks = {"status": "breach"}
                raise

        timeout = self._config.runner.timeout_seconds
        try:
            result = runner.wait(timeout=timeout)
            exit_code = int(result.get("StatusCode", -1))
        except Exception as e:
            exit_code = 124  # timeout convention
            self._verdict.run_stderr_tail = f"[runner wait error] {e}"

        logs = runner.logs(stdout=True, stderr=False, tail=100)
        err_logs = runner.logs(stdout=False, stderr=True, tail=100)
        self._verdict.run_stdout_tail = _decode_tail(logs)
        self._verdict.run_stderr_tail = (
            _decode_tail(err_logs) or self._verdict.run_stderr_tail
        )
        self._verdict.exit_code = exit_code
        self._verdict.finished_at = _iso_now()
        self._verdict.duration_seconds = int(time.time() - self._started_at)
        self._verdict.result = "pass" if exit_code == 0 else "fail"

        self._state.advance_to(LifecyclePhase.RAN)
        return exit_code

    def verdict(self) -> Verdict:
        self._state.require_at_least(LifecyclePhase.RAN)
        path = self.artifacts_dir / "verdict.json"
        self._verdict.write(path)
        self._verdict.artifacts.append(str(path))

        if self._verdict.result == "fail":
            from devflow_sandbox.memory import FailureRecord

            self.memory.record_failure(
                FailureRecord(
                    snapshot_hash=self._verdict.snapshot_hash,
                    arch=self._verdict.arch,
                    exit_code=self._verdict.exit_code,
                    stderr_tail=self._verdict.run_stderr_tail[:500],
                    timestamp=self._verdict.finished_at or _iso_now(),
                )
            )

        self._state.advance_to(LifecyclePhase.VERDICT_EMITTED)
        return self._verdict

    def cleanup(self) -> None:
        """Idempotente — seguro rodar em qualquer fase, incluindo após crash."""
        if self._runner_container is not None:
            with contextlib.suppress(Exception):
                self._runner_container.remove(force=True)
            self._runner_container = None
        for sc in self._sidecars:
            with contextlib.suppress(Exception):
                sc.stop()
        self._sidecars.clear()
        if self._network is not None:
            with contextlib.suppress(Exception):
                self._network.destroy()
            self._network = None

    def __enter__(self) -> Orchestrator:
        return self

    def __exit__(self, *exc: object) -> None:
        self.cleanup()


def _iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _decode_tail(logs: bytes | str) -> str:
    if isinstance(logs, bytes):
        return logs.decode("utf-8", errors="replace")
    return str(logs)


def _build_volume_binds(
    mounts: list[Any],
    *,
    base_dir: Path,
) -> dict[str, dict[str, str]]:
    """Converte MountConfig para o formato docker-py.

    ``mount.host`` relativo é resolvido contra ``base_dir`` (diretório do
    sandbox.yaml), NÃO contra o CWD do processo — isso é crítico para
    workspace copies, onde o CWD é arbitrário mas o config vive no workspace.
    """
    binds: dict[str, dict[str, str]] = {}
    for m in mounts:
        host_path = Path(m.host)
        if not host_path.is_absolute():
            host_path = base_dir / host_path
        host_abs = str(host_path.resolve())
        binds[host_abs] = {
            "bind": m.container,
            "mode": "ro" if m.readonly else "rw",
        }
    return binds
