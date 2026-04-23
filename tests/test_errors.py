"""Testa hierarquia de exceções.

Motivação: toda camada (arch, manifest, docker_client, cli) deve levantar
exceções tipadas derivadas de SandboxError, para que consumidores possam
capturar em um ponto só sem acoplar a detalhes internos.
"""

import pytest

from devflow_sandbox.errors import (
    DockerDaemonError,
    HermeticBreachError,
    ManifestError,
    SandboxError,
    UnsupportedArchError,
)


def test_sandbox_error_is_base_exception() -> None:
    assert issubclass(SandboxError, Exception)


class TestUnsupportedArchError:
    def test_inherits_from_sandbox_error(self) -> None:
        assert issubclass(UnsupportedArchError, SandboxError)

    def test_message_includes_offending_arch(self) -> None:
        err = UnsupportedArchError("mips64")
        assert "mips64" in str(err)


class TestManifestError:
    def test_inherits_from_sandbox_error(self) -> None:
        assert issubclass(ManifestError, SandboxError)

    def test_accepts_message(self) -> None:
        err = ManifestError("invalid schema version")
        assert "invalid schema version" in str(err)


class TestDockerDaemonError:
    def test_inherits_from_sandbox_error(self) -> None:
        assert issubclass(DockerDaemonError, SandboxError)


class TestHermeticBreachError:
    def test_inherits_from_sandbox_error(self) -> None:
        assert issubclass(HermeticBreachError, SandboxError)


def test_all_specific_errors_catchable_as_sandbox_error() -> None:
    """Garante que capturar SandboxError pega toda a família."""
    specific_errors: list[type[SandboxError]] = [
        UnsupportedArchError,
        ManifestError,
        DockerDaemonError,
        HermeticBreachError,
    ]
    for exc_cls in specific_errors:
        with pytest.raises(SandboxError):
            raise exc_cls("test")
