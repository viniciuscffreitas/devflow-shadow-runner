"""Testa detecção de arquitetura do host.

Motivação: o runner precisa saber se pedir imagem linux/arm64 ou linux/amd64
ao Docker. Rodar sob emulação QEMU silenciosa quebra determinismo (perf
divergente + possíveis bugs só em emulação).

Estratégia de teste: patch em platform.machine() para simular hosts diferentes
sem dependência da máquina real.
"""

import dataclasses
from unittest.mock import patch

import pytest

from devflow_sandbox.arch import Arch, detect_host_arch
from devflow_sandbox.errors import UnsupportedArchError


class TestArchDataclass:
    def test_is_frozen(self) -> None:
        a = Arch(name="arm64", docker_platform="linux/arm64")
        with pytest.raises(dataclasses.FrozenInstanceError):
            a.name = "x86_64"  # type: ignore[misc]

    def test_stores_name_and_docker_platform(self) -> None:
        a = Arch(name="x86_64", docker_platform="linux/amd64")
        assert a.name == "x86_64"
        assert a.docker_platform == "linux/amd64"


class TestDetectHostArch:
    @pytest.mark.parametrize("machine_value", ["arm64", "aarch64", "ARM64", "AArch64"])
    def test_detects_arm64(self, machine_value: str) -> None:
        with patch("platform.machine", return_value=machine_value):
            arch = detect_host_arch()
        assert arch.name == "arm64"
        assert arch.docker_platform == "linux/arm64"

    @pytest.mark.parametrize("machine_value", ["x86_64", "amd64", "AMD64", "X86_64"])
    def test_detects_x86_64(self, machine_value: str) -> None:
        with patch("platform.machine", return_value=machine_value):
            arch = detect_host_arch()
        assert arch.name == "x86_64"
        assert arch.docker_platform == "linux/amd64"

    def test_raises_on_unsupported(self) -> None:
        with (
            patch("platform.machine", return_value="mips64"),
            pytest.raises(UnsupportedArchError) as exc_info,
        ):
            detect_host_arch()
        assert "mips64" in str(exc_info.value)
        assert exc_info.value.arch_name == "mips64"

    def test_raises_on_empty_machine(self) -> None:
        with (
            patch("platform.machine", return_value=""),
            pytest.raises(UnsupportedArchError),
        ):
            detect_host_arch()

    def test_raises_on_unknown_arm_variant(self) -> None:
        with (
            patch("platform.machine", return_value="armv7l"),
            pytest.raises(UnsupportedArchError),
        ):
            detect_host_arch()
