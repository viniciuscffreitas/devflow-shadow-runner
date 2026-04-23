"""Testa rede hermética + sidecars + probe anti-vazamento.

Estratégia: mocks sobre docker-py validam que chamamos as APIs certas com
os parâmetros certos. Teste de integração real (com Docker daemon) fica
em test_integration.py.

Invariantes verificadas:
1. HermeticNetwork é criada com driver=bridge + internal=True
2. Nome da rede inclui snapshot_hash (evita colisão entre runs paralelos)
3. Sidecar com healthcheck faz polling até passar OU esgotar retries
4. HermeticProbe executa dentro do container e detecta DNS/TCP externos
"""

from unittest.mock import MagicMock

import docker.errors
import pytest

from devflow_sandbox.config import HealthcheckConfig, SidecarConfig
from devflow_sandbox.errors import DockerDaemonError, HermeticBreachError
from devflow_sandbox.network import (
    HermeticNetwork,
    HermeticProbe,
    Sidecar,
    SidecarUnhealthyError,
)


class TestHermeticNetwork:
    def test_create_calls_docker_with_internal_flag(self) -> None:
        sdk = MagicMock()
        fake_network = MagicMock()
        fake_network.id = "net-id-1234"
        sdk.networks.create.return_value = fake_network
        net = HermeticNetwork.create(sdk=sdk, snapshot_hash="sha256:abcd1234")
        sdk.networks.create.assert_called_once()
        kwargs = sdk.networks.create.call_args.kwargs
        assert kwargs["internal"] is True
        assert kwargs["driver"] == "bridge"
        assert "abcd1234" in kwargs["name"]  # snapshot hash in name
        assert net.name.startswith("shadow-net-")

    def test_destroy_removes_network(self) -> None:
        sdk = MagicMock()
        fake_network = MagicMock()
        fake_network.id = "net-id"
        fake_network.name = "shadow-net-abcd1234"
        sdk.networks.create.return_value = fake_network
        net = HermeticNetwork.create(sdk=sdk, snapshot_hash="sha256:abcd1234")
        net.destroy()
        fake_network.remove.assert_called_once()

    def test_destroy_is_idempotent_when_already_gone(self) -> None:
        sdk = MagicMock()
        fake_network = MagicMock()
        fake_network.remove.side_effect = docker.errors.NotFound("already gone")
        sdk.networks.create.return_value = fake_network
        net = HermeticNetwork.create(sdk=sdk, snapshot_hash="sha256:ab")
        net.destroy()  # não deve levantar

    def test_create_translates_docker_errors(self) -> None:
        sdk = MagicMock()
        sdk.networks.create.side_effect = docker.errors.APIError("daemon problem")
        with pytest.raises(DockerDaemonError):
            HermeticNetwork.create(sdk=sdk, snapshot_hash="sha256:ab")


class TestSidecar:
    def test_start_attaches_to_network_and_applies_env(self) -> None:
        sdk = MagicMock()
        container = MagicMock()
        container.id = "cid-123"
        sdk.containers.run.return_value = container
        cfg = SidecarConfig(
            name="postgres", image_ref="postgres", env={"POSTGRES_PASSWORD": "x"}
        )
        sidecar = Sidecar.start(
            sdk=sdk,
            config=cfg,
            image_digest="postgres@sha256:" + "a" * 64,
            network_name="shadow-net-test",
            platform="linux/amd64",
        )
        kwargs = sdk.containers.run.call_args.kwargs
        assert kwargs["network"] == "shadow-net-test"
        assert kwargs["environment"] == {"POSTGRES_PASSWORD": "x"}
        assert kwargs["detach"] is True
        assert kwargs["platform"] == "linux/amd64"
        assert kwargs["name"] == "postgres"  # DNS dentro da rede usa esse nome
        assert sidecar.name == "postgres"

    def test_wait_healthy_without_healthcheck_returns_ok(self) -> None:
        sdk = MagicMock()
        container = MagicMock()
        sdk.containers.run.return_value = container
        cfg = SidecarConfig(name="r", image_ref="redis", healthcheck=None)
        sidecar = Sidecar.start(
            sdk=sdk,
            config=cfg,
            image_digest="redis@sha256:" + "b" * 64,
            network_name="n",
            platform="linux/amd64",
        )
        sidecar.wait_healthy()  # noop sem healthcheck

    def test_wait_healthy_polls_until_success(self) -> None:
        sdk = MagicMock()
        container = MagicMock()
        # exec_run retorna (exit_code, output); primeiros 2 falham, 3o passa
        container.exec_run.side_effect = [
            (1, b"not ready"),
            (1, b"still not"),
            (0, b"accepting connections"),
        ]
        sdk.containers.run.return_value = container
        hc = HealthcheckConfig(cmd=["pg_isready"], retries=5, interval_seconds=0)
        cfg = SidecarConfig(name="db", image_ref="postgres", healthcheck=hc)
        sidecar = Sidecar.start(
            sdk=sdk,
            config=cfg,
            image_digest="postgres@sha256:" + "a" * 64,
            network_name="n",
            platform="linux/amd64",
        )
        sidecar.wait_healthy()
        assert container.exec_run.call_count == 3

    def test_wait_healthy_raises_after_retries(self) -> None:
        sdk = MagicMock()
        container = MagicMock()
        container.exec_run.return_value = (1, b"never ready")
        sdk.containers.run.return_value = container
        hc = HealthcheckConfig(cmd=["x"], retries=3, interval_seconds=0)
        cfg = SidecarConfig(name="db", image_ref="postgres", healthcheck=hc)
        sidecar = Sidecar.start(
            sdk=sdk,
            config=cfg,
            image_digest="postgres@sha256:" + "a" * 64,
            network_name="n",
            platform="linux/amd64",
        )
        with pytest.raises(SidecarUnhealthyError, match="db"):
            sidecar.wait_healthy()
        assert container.exec_run.call_count == 3

    def test_stop_removes_container(self) -> None:
        sdk = MagicMock()
        container = MagicMock()
        sdk.containers.run.return_value = container
        cfg = SidecarConfig(name="x", image_ref="r")
        sidecar = Sidecar.start(
            sdk=sdk,
            config=cfg,
            image_digest="r@sha256:" + "a" * 64,
            network_name="n",
            platform="linux/amd64",
        )
        sidecar.stop()
        container.remove.assert_called_once()

    def test_stop_ignores_already_removed(self) -> None:
        sdk = MagicMock()
        container = MagicMock()
        container.remove.side_effect = docker.errors.NotFound("gone")
        sdk.containers.run.return_value = container
        cfg = SidecarConfig(name="x", image_ref="r")
        sidecar = Sidecar.start(
            sdk=sdk,
            config=cfg,
            image_digest="r@sha256:" + "a" * 64,
            network_name="n",
            platform="linux/amd64",
        )
        sidecar.stop()  # não deve levantar


class TestHermeticProbe:
    """O probe roda DENTRO do container runner antes dos testes.

    Valida que:
    - Resolução DNS externa falha (google.com não resolve)
    - TCP para IP externo falha (1.1.1.1:443 não conecta)
    - Sidecars esperados resolvem (DNS interno funciona)
    """

    def test_passes_when_network_is_hermetic(self) -> None:
        sdk = MagicMock()
        container = MagicMock()
        # Probe script sai com 0 quando rede está hermética
        container.exec_run.return_value = (0, b"HERMETIC_OK\n")
        probe = HermeticProbe(sdk=sdk, container=container)
        probe.verify(expected_sidecars=["postgres"])  # não deve levantar

    def test_raises_when_external_dns_resolves(self) -> None:
        sdk = MagicMock()
        container = MagicMock()
        container.exec_run.return_value = (2, b"BREACH: external DNS resolved\n")
        probe = HermeticProbe(sdk=sdk, container=container)
        with pytest.raises(HermeticBreachError, match=r"(?i)dns"):
            probe.verify(expected_sidecars=[])

    def test_raises_when_sidecar_not_reachable(self) -> None:
        sdk = MagicMock()
        container = MagicMock()
        container.exec_run.return_value = (3, b"BREACH: sidecar postgres unreachable\n")
        probe = HermeticProbe(sdk=sdk, container=container)
        with pytest.raises(HermeticBreachError, match="postgres"):
            probe.verify(expected_sidecars=["postgres"])
