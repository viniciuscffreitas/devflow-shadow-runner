"""Testa CLI real (M2) via typer.testing.

Mudança vs M1: subcomandos individuais (snapshot, provision, run, etc.)
não fazem sentido como entradas CLI porque precisam de Orchestrator
persistente em memória. Substituímos por um comando unificado ``test``
que roda o pipeline completo e emite verdict.json.

Para testes de CLI que invocariam Docker real, usamos mocks via
monkeypatch no Orchestrator.from_paths.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from devflow_sandbox.cli import app

runner = CliRunner()

_VALID_CONFIG = """\
runner:
  image_ref: runner
  command: ["echo", "hi"]
  timeout_seconds: 5
"""

_VALID_LOCK = (
    "version: 1\n"
    "images:\n"
    "  runner:\n"
    f"    x86_64: python@sha256:{'a' * 64}\n"
    f"    arm64: python@sha256:{'b' * 64}\n"
)


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    (tmp_path / "sandbox.yaml").write_text(_VALID_CONFIG, encoding="utf-8")
    (tmp_path / "sandbox.lock.yaml").write_text(_VALID_LOCK, encoding="utf-8")
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("x = 1\n", encoding="utf-8")
    return tmp_path


def _make_happy_sdk(exit_code: int = 0) -> MagicMock:
    sdk = MagicMock()
    sdk.ping.return_value = True
    image = MagicMock()
    image.attrs = {"RepoDigests": [f"python@sha256:{'a' * 64}"]}
    sdk.images.pull.return_value = image
    net = MagicMock()
    net.id = "n"
    sdk.networks.create.return_value = net
    runner_c = MagicMock()
    runner_c.wait.return_value = {"StatusCode": exit_code}
    runner_c.logs.return_value = b"OK\n"
    runner_c.exec_run.return_value = (0, b"HERMETIC_OK\n")
    sdk.containers.run.return_value = runner_c
    return sdk


class TestVersion:
    def test_version_flag_exits_zero(self) -> None:
        result = runner.invoke(app, ["--version"])
        assert result.exit_code == 0

    def test_version_flag_prints_version_string(self) -> None:
        import devflow_sandbox

        result = runner.invoke(app, ["--version"])
        assert devflow_sandbox.__version__ in result.stdout


class TestInfo:
    def test_info_prints_host_arch(self) -> None:
        result = runner.invoke(app, ["info"])
        assert result.exit_code == 0
        assert "arch" in result.stdout.lower()


class TestHelp:
    def test_root_help_lists_info_and_test(self) -> None:
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "info" in result.stdout
        assert "test" in result.stdout

    def test_root_help_lists_heal(self) -> None:
        result = runner.invoke(app, ["--help"])
        assert result.exit_code == 0
        assert "heal" in result.stdout


class TestHealCommand:
    """Comando heal = test + SelfHealer com ClaudeSubprocessProposer."""

    def test_heal_accepts_same_args_as_test_plus_max_attempts(
        self, tmp_path: Path, project_dir: Path
    ) -> None:
        """Sanity: heal command existe e aceita os flags esperados."""
        result = runner.invoke(app, ["heal", "--help"])
        assert result.exit_code == 0
        assert "--config" in result.stdout
        assert "--lock" in result.stdout
        assert "--max-attempts" in result.stdout


class TestTestCommand:
    """Comando unificado que roda snapshot -> provision -> run -> verdict -> cleanup."""

    def test_happy_path_exits_with_runner_exit_code(
        self, project_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sdk = _make_happy_sdk(exit_code=0)
        from devflow_sandbox import docker_client as dc_module

        monkeypatch.setattr(dc_module.docker, "from_env", lambda: sdk)
        with patch("platform.machine", return_value="x86_64"):
            result = runner.invoke(
                app,
                [
                    "test",
                    "--config",
                    str(project_dir / "sandbox.yaml"),
                    "--lock",
                    str(project_dir / "sandbox.lock.yaml"),
                    "--source",
                    str(project_dir / "src"),
                    "--wiki",
                    str(project_dir / "wiki"),
                    "--artifacts",
                    str(project_dir / "out"),
                    "--no-verify-hermetic",
                ],
            )
        assert result.exit_code == 0
        verdict_path = project_dir / "out" / "verdict.json"
        assert verdict_path.exists()
        data = json.loads(verdict_path.read_text(encoding="utf-8"))
        assert data["result"] == "pass"

    def test_runner_failure_propagates_exit_code(
        self, project_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sdk = _make_happy_sdk(exit_code=42)
        from devflow_sandbox import docker_client as dc_module

        monkeypatch.setattr(dc_module.docker, "from_env", lambda: sdk)
        with patch("platform.machine", return_value="x86_64"):
            result = runner.invoke(
                app,
                [
                    "test",
                    "--config",
                    str(project_dir / "sandbox.yaml"),
                    "--lock",
                    str(project_dir / "sandbox.lock.yaml"),
                    "--source",
                    str(project_dir / "src"),
                    "--wiki",
                    str(project_dir / "wiki"),
                    "--artifacts",
                    str(project_dir / "out"),
                    "--no-verify-hermetic",
                ],
            )
        assert result.exit_code == 42

    def test_missing_config_exits_nonzero(self, tmp_path: Path) -> None:
        result = runner.invoke(
            app,
            [
                "test",
                "--config",
                str(tmp_path / "nope.yaml"),
                "--lock",
                str(tmp_path / "nope.lock"),
                "--source",
                str(tmp_path),
                "--wiki",
                str(tmp_path / "wiki"),
                "--artifacts",
                str(tmp_path / "out"),
            ],
        )
        assert result.exit_code != 0
