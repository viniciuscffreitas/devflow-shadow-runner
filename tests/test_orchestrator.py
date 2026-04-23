"""Testa Orchestrator — state machine + chamadas Docker certas (mocked).

Integração real com Docker daemon vive em test_integration.py. Aqui
cobrimos a lógica de orquestração: ordem de fases, pulls, criação de
rede, wiring de verdict, cleanup idempotente.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import docker.errors
import pytest

from devflow_sandbox.docker_client import DockerClient
from devflow_sandbox.errors import HermeticBreachError
from devflow_sandbox.orchestrator import Orchestrator

_VALID_CONFIG = """\
runner:
  image_ref: runner
  command: ["echo", "hi"]
  timeout_seconds: 5
"""

_VALID_LOCK = """\
version: 1
images:
  runner:
    x86_64: python@sha256:""" + "a" * 64 + "\n    arm64: python@sha256:" + "b" * 64 + "\n"


@pytest.fixture
def project_paths(tmp_path: Path) -> dict[str, Path]:
    (tmp_path / "sandbox.yaml").write_text(_VALID_CONFIG, encoding="utf-8")
    (tmp_path / "sandbox.lock.yaml").write_text(_VALID_LOCK, encoding="utf-8")
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("x = 1\n", encoding="utf-8")
    return {
        "config": tmp_path / "sandbox.yaml",
        "lock": tmp_path / "sandbox.lock.yaml",
        "sources": [src],
        "wiki": tmp_path / "wiki",
        "artifacts": tmp_path / "out",
    }


def _make_orchestrator(
    paths: dict[str, Path], sdk_mock: MagicMock
) -> Orchestrator:
    """Orchestrator com SDK mockado; força arch=x86_64 para determinismo."""
    docker = DockerClient(sdk=sdk_mock)
    return Orchestrator(
        config_path=paths["config"],
        lock_path=paths["lock"],
        source_dirs=paths["sources"],
        wiki_dir=paths["wiki"],
        artifacts_dir=paths["artifacts"],
        docker=docker,
    )


def _setup_happy_sdk(exit_code: int = 0) -> MagicMock:
    """Configura um SDK mock que aceita todo o fluxo feliz."""
    sdk = MagicMock()
    sdk.ping.return_value = True

    image = MagicMock()
    image.attrs = {"RepoDigests": ["python@sha256:" + "a" * 64]}
    sdk.images.pull.return_value = image

    network = MagicMock()
    network.id = "netid"
    sdk.networks.create.return_value = network

    runner_c = MagicMock()
    runner_c.id = "runner-cid"
    runner_c.wait.return_value = {"StatusCode": exit_code}
    runner_c.logs.return_value = b"OK\n"
    # probe sempre passa
    runner_c.exec_run.return_value = (0, b"HERMETIC_OK\n")
    sdk.containers.run.return_value = runner_c
    return sdk


class TestSnapshot:
    def test_snapshot_returns_deterministic_hash(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk()
            orc = _make_orchestrator(project_paths, sdk)
            h = orc.snapshot()
        assert h.startswith("sha256:")
        assert len(h) == 71

    def test_snapshot_is_first_phase_required(
        self, project_paths: dict[str, Path]
    ) -> None:
        sdk = _setup_happy_sdk()
        orc = _make_orchestrator(project_paths, sdk)
        with pytest.raises(RuntimeError, match=r"(?i)snapshotted"):
            orc.provision()


class TestProvision:
    def test_provision_pulls_runner_image(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk()
            orc = _make_orchestrator(project_paths, sdk)
            orc.snapshot()
            orc.provision()
        sdk.images.pull.assert_called()
        kwargs = sdk.images.pull.call_args.kwargs
        assert kwargs["platform"] == "linux/amd64"

    def test_provision_creates_internal_network(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk()
            orc = _make_orchestrator(project_paths, sdk)
            orc.snapshot()
            orc.provision()
        sdk.networks.create.assert_called_once()
        kwargs = sdk.networks.create.call_args.kwargs
        assert kwargs["internal"] is True
        assert kwargs["driver"] == "bridge"

    def test_cannot_run_before_provision(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk()
            orc = _make_orchestrator(project_paths, sdk)
            orc.snapshot()
            with pytest.raises(RuntimeError, match=r"(?i)provisioned"):
                orc.run(verify_hermetic=False)


class TestRun:
    def test_happy_path_returns_exit_zero(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk(exit_code=0)
            orc = _make_orchestrator(project_paths, sdk)
            orc.snapshot()
            orc.provision()
            ec = orc.run()
        assert ec == 0

    def test_non_zero_exit_produces_fail_result(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk(exit_code=1)
            orc = _make_orchestrator(project_paths, sdk)
            orc.snapshot()
            orc.provision()
            orc.run(verify_hermetic=False)
            verdict = orc.verdict()
        assert verdict.result == "fail"
        assert verdict.exit_code == 1

    def test_hermetic_breach_raises_before_wait(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk()
            # Configure probe to detect external DNS resolution
            sdk.containers.run.return_value.exec_run.return_value = (
                2,
                b"BREACH: external DNS resolved\n",
            )
            orc = _make_orchestrator(project_paths, sdk)
            orc.snapshot()
            orc.provision()
            with pytest.raises(HermeticBreachError):
                orc.run(verify_hermetic=True)


class TestVerdict:
    def test_verdict_writes_json_file(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk()
            orc = _make_orchestrator(project_paths, sdk)
            orc.snapshot()
            orc.provision()
            orc.run(verify_hermetic=False)
            v = orc.verdict()
        verdict_path = project_paths["artifacts"] / "verdict.json"
        assert verdict_path.exists()
        data = json.loads(verdict_path.read_text(encoding="utf-8"))
        assert data["schema_version"] == 2
        assert data["result"] == "pass"
        assert data["arch"] == "x86_64"
        assert v.snapshot_hash.startswith("sha256:")

    def test_failure_is_recorded_in_memory(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk(exit_code=3)
            orc = _make_orchestrator(project_paths, sdk)
            orc.snapshot()
            orc.provision()
            orc.run(verify_hermetic=False)
            orc.verdict()
        log = (project_paths["wiki"] / "log.md").read_text(encoding="utf-8")
        assert "FAILURE" in log
        assert "exit_code: `3`" in log


class TestCleanup:
    def test_cleanup_removes_network_and_runner(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk()
            orc = _make_orchestrator(project_paths, sdk)
            orc.snapshot()
            orc.provision()
            orc.run(verify_hermetic=False)
            runner_container = sdk.containers.run.return_value
            network = sdk.networks.create.return_value
            orc.cleanup()
        runner_container.remove.assert_called()
        network.remove.assert_called()

    def test_cleanup_is_idempotent(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk()
            orc = _make_orchestrator(project_paths, sdk)
            orc.snapshot()
            orc.provision()
            orc.cleanup()
            orc.cleanup()  # segunda chamada não deve levantar

    def test_cleanup_tolerates_already_removed_network(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk()
            sdk.networks.create.return_value.remove.side_effect = (
                docker.errors.NotFound("gone")
            )
            orc = _make_orchestrator(project_paths, sdk)
            orc.snapshot()
            orc.provision()
            orc.cleanup()  # tolera NotFound

    def test_context_manager_cleans_up(
        self, project_paths: dict[str, Path]
    ) -> None:
        with patch("platform.machine", return_value="x86_64"):
            sdk = _setup_happy_sdk()
            with _make_orchestrator(project_paths, sdk) as orc:
                orc.snapshot()
                orc.provision()
                orc.run(verify_hermetic=False)
            # __exit__ chamou cleanup
            sdk.networks.create.return_value.remove.assert_called()
