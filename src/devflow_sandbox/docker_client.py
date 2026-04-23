"""Wrapper fino sobre docker-py.

Escopo M1: apenas daemon check e pull por digest. Ciclo de vida completo
(containers, redes, sidecars) vive em M2/M3, empilhando em cima desta
interface sem refactor.

Princípio de design: cada método do wrapper traduz exceções docker-py em
``DockerDaemonError`` para que consumidores não precisem conhecer o SDK.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import docker
import docker.errors

from devflow_sandbox.arch import Arch
from devflow_sandbox.errors import DockerDaemonError, ManifestError
from devflow_sandbox.manifest import ImageRef


@dataclass(frozen=True, slots=True)
class DockerClient:
    """Wrapper mínimo sobre docker-py para operações do sandbox."""

    sdk: Any  # docker.DockerClient — Any evita acoplar tipagem ao SDK

    @classmethod
    def from_env(cls) -> DockerClient:
        try:
            return cls(sdk=docker.from_env())
        except docker.errors.DockerException as e:
            raise DockerDaemonError(
                f"Não foi possível conectar ao daemon Docker: {e}"
            ) from e

    def ping(self) -> None:
        """Valida que o daemon está acessível. Levanta DockerDaemonError se não."""
        try:
            self.sdk.ping()
        except docker.errors.DockerException as e:
            raise DockerDaemonError(f"Daemon Docker não responde ao ping: {e}") from e

    def pull_by_digest(self, ref: ImageRef, arch: Arch) -> Any:
        """Puxa imagem pinada por digest com --platform explícito.

        Valida que o digest retornado pelo daemon bate com o requisitado —
        se não bater, levanta ManifestError (registry pode ter mudado ou
        cache local corrupto).
        """
        try:
            image = self.sdk.images.pull(
                repository=ref.repository,
                tag=ref.digest,
                platform=arch.docker_platform,
            )
        except docker.errors.DockerException as e:
            raise DockerDaemonError(
                f"Falha ao puxar {ref.full} ({arch.docker_platform}): {e}"
            ) from e

        repo_digests: list[str] = image.attrs.get("RepoDigests", []) or []
        if not any(d.endswith(f"@{ref.digest}") for d in repo_digests):
            raise ManifestError(
                f"Digest retornado pelo daemon não bate com o requisitado. "
                f"Esperado: {ref.digest}. Recebido: {repo_digests}."
            )
        return image
