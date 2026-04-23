"""Testa wrapper mínimo sobre docker-py.

Escopo M1: apenas (1) ping do daemon e (2) pull por digest com platform
explícito + validação que o digest retornado bate com o requisitado.

Testes usam mocks sobre docker-py — integração real fica para M5
(matriz cross-platform). Aqui garantimos que o wrapper chama os métodos
certos com os argumentos certos.
"""

from unittest.mock import MagicMock

import docker.errors
import pytest

from devflow_sandbox.arch import Arch
from devflow_sandbox.docker_client import DockerClient
from devflow_sandbox.errors import DockerDaemonError, ManifestError
from devflow_sandbox.manifest import ImageRef

_ARM64 = Arch(name="arm64", docker_platform="linux/arm64")
_X86_64 = Arch(name="x86_64", docker_platform="linux/amd64")
_DIGEST_A = "sha256:" + "a" * 64
_DIGEST_B = "sha256:" + "b" * 64


class TestPing:
    def test_ok_when_daemon_responds(self) -> None:
        sdk = MagicMock()
        sdk.ping.return_value = True
        client = DockerClient(sdk=sdk)
        client.ping()
        sdk.ping.assert_called_once()

    def test_raises_when_daemon_unreachable(self) -> None:
        sdk = MagicMock()
        sdk.ping.side_effect = docker.errors.APIError("daemon down")
        client = DockerClient(sdk=sdk)
        with pytest.raises(DockerDaemonError, match="daemon"):
            client.ping()

    def test_raises_on_docker_exception(self) -> None:
        sdk = MagicMock()
        sdk.ping.side_effect = docker.errors.DockerException("socket error")
        client = DockerClient(sdk=sdk)
        with pytest.raises(DockerDaemonError):
            client.ping()


class TestPullByDigest:
    def _make_sdk_with_image(self, digest: str) -> MagicMock:
        sdk = MagicMock()
        image = MagicMock()
        image.attrs = {"RepoDigests": [f"python@{digest}"]}
        sdk.images.pull.return_value = image
        return sdk

    def test_pulls_with_explicit_platform_arm64(self) -> None:
        sdk = self._make_sdk_with_image(_DIGEST_A)
        client = DockerClient(sdk=sdk)
        ref = ImageRef(repository="python", digest=_DIGEST_A)
        client.pull_by_digest(ref, arch=_ARM64)
        sdk.images.pull.assert_called_once()
        kwargs = sdk.images.pull.call_args.kwargs
        assert kwargs["platform"] == "linux/arm64"
        assert kwargs["repository"] == "python"

    def test_pulls_with_explicit_platform_x86_64(self) -> None:
        sdk = self._make_sdk_with_image(_DIGEST_A)
        client = DockerClient(sdk=sdk)
        ref = ImageRef(repository="python", digest=_DIGEST_A)
        client.pull_by_digest(ref, arch=_X86_64)
        kwargs = sdk.images.pull.call_args.kwargs
        assert kwargs["platform"] == "linux/amd64"

    def test_passes_digest_in_reference(self) -> None:
        sdk = self._make_sdk_with_image(_DIGEST_A)
        client = DockerClient(sdk=sdk)
        ref = ImageRef(repository="python", digest=_DIGEST_A)
        client.pull_by_digest(ref, arch=_ARM64)
        kwargs = sdk.images.pull.call_args.kwargs
        assert kwargs["tag"] == _DIGEST_A or _DIGEST_A in str(kwargs.get("repository", ""))

    def test_verifies_returned_digest_matches(self) -> None:
        """Se o daemon retornar imagem com digest diferente, abortar."""
        sdk = self._make_sdk_with_image(_DIGEST_B)
        client = DockerClient(sdk=sdk)
        ref = ImageRef(repository="python", digest=_DIGEST_A)
        with pytest.raises(ManifestError, match=r"(?i)digest"):
            client.pull_by_digest(ref, arch=_ARM64)

    def test_accepts_when_digest_matches(self) -> None:
        sdk = self._make_sdk_with_image(_DIGEST_A)
        client = DockerClient(sdk=sdk)
        ref = ImageRef(repository="python", digest=_DIGEST_A)
        result = client.pull_by_digest(ref, arch=_ARM64)
        assert result.attrs["RepoDigests"][0].endswith(_DIGEST_A)

    def test_raises_docker_daemon_error_on_api_failure(self) -> None:
        sdk = MagicMock()
        sdk.images.pull.side_effect = docker.errors.APIError("not found")
        client = DockerClient(sdk=sdk)
        ref = ImageRef(repository="python", digest=_DIGEST_A)
        with pytest.raises(DockerDaemonError):
            client.pull_by_digest(ref, arch=_ARM64)


class TestFromEnv:
    def test_creates_client_from_environment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fake_sdk = MagicMock()
        monkeypatch.setattr("docker.from_env", lambda: fake_sdk)
        client = DockerClient.from_env()
        assert client.sdk is fake_sdk

    def test_raises_when_from_env_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom() -> object:
            raise docker.errors.DockerException("no daemon")

        monkeypatch.setattr("docker.from_env", boom)
        with pytest.raises(DockerDaemonError):
            DockerClient.from_env()
