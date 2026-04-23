"""Detecção de arquitetura do host.

O runner usa isso para escolher qual digest do manifesto usar (linux/arm64
ou linux/amd64) e para passar --platform explícito ao Docker, evitando
emulação QEMU silenciosa.
"""

from __future__ import annotations

import platform
from dataclasses import dataclass

from devflow_sandbox.errors import UnsupportedArchError

_ARM64_ALIASES = frozenset({"arm64", "aarch64"})
_X86_64_ALIASES = frozenset({"x86_64", "amd64"})


@dataclass(frozen=True, slots=True)
class Arch:
    """Arquitetura resolvida + plataforma Docker correspondente."""

    name: str
    docker_platform: str


def detect_host_arch() -> Arch:
    """Detecta arquitetura do host a partir de platform.machine().

    Raises:
        UnsupportedArchError: se o valor retornado não estiver em um dos
            aliases conhecidos para arm64 ou x86_64.
    """
    machine = platform.machine().lower()
    if machine in _ARM64_ALIASES:
        return Arch(name="arm64", docker_platform="linux/arm64")
    if machine in _X86_64_ALIASES:
        return Arch(name="x86_64", docker_platform="linux/amd64")
    raise UnsupportedArchError(machine)
