"""Rede hermética (--internal), sidecars e probe anti-vazamento.

A rede hermética é criada com ``--internal=True`` do Docker — remove o
default gateway e bloqueia egressão externa. Sidecars se juntam à mesma
rede e ficam acessíveis ao runner por nome DNS.

O probe é executado DENTRO do container runner (via ``exec_run``) e tenta
deliberadamente acessar recursos externos. Exit codes convencionais:

- 0: HERMETIC_OK
- 2: BREACH - external DNS resolved
- 3: BREACH - sidecar unreachable
- 4: BREACH - external TCP connected
- 5: unknown breach
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import docker.errors

from devflow_sandbox.config import SidecarConfig
from devflow_sandbox.errors import (
    DockerDaemonError,
    HermeticBreachError,
    SidecarUnhealthyError,
)

_NETWORK_NAME_PREFIX = "shadow-net-"


@dataclass(slots=True)
class HermeticNetwork:
    """Rede Docker com flag --internal (bloqueia saída externa)."""

    name: str
    id: str
    _network: Any  # docker.models.networks.Network

    @classmethod
    def create(
        cls,
        sdk: Any,
        snapshot_hash: str,
        *,
        mode: str = "internal",
    ) -> HermeticNetwork:
        """Cria rede para o sandbox.

        mode='internal' (default): --internal=True, bloqueia saída externa.
        mode='bridge': permite internet (necessário para runners que resolvem
        deps em runtime — uv sync, pip install, npm install). USE COM
        CONSCIÊNCIA: compromete hermeticidade.
        """
        short = snapshot_hash.split(":", 1)[-1][:12]
        name = f"{_NETWORK_NAME_PREFIX}{short}"
        try:
            net = sdk.networks.create(
                name=name,
                driver="bridge",
                internal=(mode == "internal"),
                check_duplicate=True,
            )
        except docker.errors.DockerException as e:
            raise DockerDaemonError(f"Falha ao criar rede hermética {name!r}: {e}") from e
        return cls(name=name, id=net.id, _network=net)

    def destroy(self) -> None:
        try:
            self._network.remove()
        except docker.errors.NotFound:
            pass  # já removida
        except docker.errors.DockerException as e:
            raise DockerDaemonError(f"Falha ao remover rede {self.name!r}: {e}") from e


@dataclass(slots=True)
class Sidecar:
    """Container sidecar (ex.: postgres, redis) dentro da rede hermética."""

    name: str
    config: SidecarConfig
    _container: Any

    @classmethod
    def start(
        cls,
        sdk: Any,
        config: SidecarConfig,
        image_digest: str,
        network_name: str,
        platform: str,
    ) -> Sidecar:
        try:
            container = sdk.containers.run(
                image=image_digest,
                name=config.name,
                network=network_name,
                environment=dict(config.env),
                detach=True,
                platform=platform,
            )
        except docker.errors.DockerException as e:
            raise DockerDaemonError(
                f"Falha ao iniciar sidecar {config.name!r}: {e}"
            ) from e
        return cls(name=config.name, config=config, _container=container)

    def wait_healthy(self) -> None:
        """Polla healthcheck até passar ou esgotar retries."""
        hc = self.config.healthcheck
        if hc is None:
            return
        last_out: bytes = b""
        for _ in range(hc.retries):
            exit_code, out = self._container.exec_run(hc.cmd)
            last_out = out if isinstance(out, bytes) else bytes(out)
            if exit_code == 0:
                return
            time.sleep(hc.interval_seconds)
        raise SidecarUnhealthyError(
            f"Sidecar {self.name!r} não ficou healthy após {hc.retries} tentativas. "
            f"Última saída: {last_out.decode('utf-8', errors='replace')[:200]!r}"
        )

    def stop(self) -> None:
        try:
            self._container.remove(force=True)
        except docker.errors.NotFound:
            pass
        except docker.errors.DockerException as e:
            raise DockerDaemonError(f"Falha ao remover sidecar {self.name!r}: {e}") from e


@dataclass(slots=True)
class HermeticProbe:
    """Valida hermeticidade via exec_run dentro do container runner."""

    sdk: Any
    container: Any

    def verify(self, expected_sidecars: list[str]) -> None:
        """Executa o script de probe e interpreta exit code.

        Exit 0 = OK, qualquer outro = HermeticBreachError com detalhe.
        """
        script = _build_probe_script(expected_sidecars)
        exit_code, out = self.container.exec_run(["sh", "-c", script])
        stdout = out.decode("utf-8", errors="replace") if isinstance(out, bytes) else str(out)
        if exit_code == 0:
            return
        raise HermeticBreachError(
            f"Probe hermético falhou (exit={exit_code}). Saída: {stdout.strip()!r}"
        )


def _build_probe_script(expected_sidecars: list[str]) -> str:
    """Gera script sh que valida hermeticidade.

    Usa utilitários POSIX (getent, nc) disponíveis em Debian/Alpine base.
    """
    sidecar_checks = "\n".join(
        f'getent hosts {s} > /dev/null 2>&1 || {{ '
        f'echo "BREACH: sidecar {s} unreachable"; exit 3; }}'
        for s in expected_sidecars
    )
    return f"""set -e
# 1. DNS externo DEVE falhar
if getent hosts google.com > /dev/null 2>&1; then
  echo "BREACH: external DNS resolved"
  exit 2
fi
# 2. TCP externo DEVE falhar (timeout 2s)
if nc -z -w 2 1.1.1.1 443 2>/dev/null; then
  echo "BREACH: external TCP connected"
  exit 4
fi
# 3. Sidecars DEVEM resolver
{sidecar_checks}
echo "HERMETIC_OK"
exit 0
"""
