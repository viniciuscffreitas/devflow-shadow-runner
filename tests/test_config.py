"""Testa parser de sandbox.yaml (user-editable, diferente do lock).

sandbox.yaml descreve o que rodar (runner + sidecars + mounts + command).
O lock.yaml descreve com que digests. São arquivos complementares.
"""

from pathlib import Path

import pytest

from devflow_sandbox.config import (
    HealthcheckConfig,
    MountConfig,
    RunnerConfig,
    SandboxConfig,
    SidecarConfig,
)
from devflow_sandbox.errors import ManifestError


def _write(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "sandbox.yaml"
    p.write_text(content, encoding="utf-8")
    return p


_MINIMAL = """\
runner:
  image_ref: runner
  command: ["pytest", "-v"]
"""

_FULL = """\
runner:
  image_ref: runner
  workdir: /app
  user: "1000:1000"
  command: ["pytest", "-v", "--junitxml=/artifacts/junit.xml"]
  timeout_seconds: 600
  env:
    PYTHONDONTWRITEBYTECODE: "1"

sidecars:
  - name: postgres
    image_ref: postgres
    env:
      POSTGRES_PASSWORD: test
    healthcheck:
      cmd: ["pg_isready", "-U", "postgres"]
      retries: 10
      interval_seconds: 1

mounts:
  - host: ./src
    container: /app/src
    readonly: true
  - host: ./tests
    container: /app/tests

artifacts_dir: ./sandbox-output
"""


class TestSandboxConfigLoad:
    def test_loads_minimal(self, tmp_path: Path) -> None:
        p = _write(tmp_path, _MINIMAL)
        cfg = SandboxConfig.load(p)
        assert cfg.runner.image_ref == "runner"
        assert cfg.runner.command == ["pytest", "-v"]
        assert cfg.sidecars == []
        assert cfg.mounts == []

    def test_loads_full(self, tmp_path: Path) -> None:
        p = _write(tmp_path, _FULL)
        cfg = SandboxConfig.load(p)
        assert cfg.runner.workdir == "/app"
        assert cfg.runner.user == "1000:1000"
        assert cfg.runner.timeout_seconds == 600
        assert cfg.runner.env == {"PYTHONDONTWRITEBYTECODE": "1"}
        assert len(cfg.sidecars) == 1
        assert cfg.sidecars[0].name == "postgres"
        assert cfg.sidecars[0].healthcheck is not None
        assert cfg.sidecars[0].healthcheck.retries == 10
        assert len(cfg.mounts) == 2
        assert cfg.mounts[0].readonly is True
        assert cfg.mounts[1].readonly is False  # default
        assert cfg.artifacts_dir == "./sandbox-output"

    def test_rejects_missing_runner(self, tmp_path: Path) -> None:
        p = _write(tmp_path, "sidecars: []\n")
        with pytest.raises(ManifestError, match="runner"):
            SandboxConfig.load(p)

    def test_rejects_missing_runner_image_ref(self, tmp_path: Path) -> None:
        p = _write(tmp_path, "runner:\n  command: [pytest]\n")
        with pytest.raises(ManifestError, match="image_ref"):
            SandboxConfig.load(p)

    def test_rejects_empty_command(self, tmp_path: Path) -> None:
        p = _write(tmp_path, "runner:\n  image_ref: runner\n  command: []\n")
        with pytest.raises(ManifestError, match="command"):
            SandboxConfig.load(p)

    def test_rejects_negative_timeout(self, tmp_path: Path) -> None:
        bad = "runner:\n  image_ref: runner\n  command: [pytest]\n  timeout_seconds: -5\n"
        p = _write(tmp_path, bad)
        with pytest.raises(ManifestError, match="timeout"):
            SandboxConfig.load(p)

    def test_rejects_duplicate_sidecar_names(self, tmp_path: Path) -> None:
        bad = """\
runner:
  image_ref: runner
  command: [pytest]
sidecars:
  - name: db
    image_ref: postgres
  - name: db
    image_ref: redis
"""
        p = _write(tmp_path, bad)
        with pytest.raises(ManifestError, match="duplicad"):
            SandboxConfig.load(p)

    def test_rejects_sidecar_name_conflict_with_runner(self, tmp_path: Path) -> None:
        bad = """\
runner:
  image_ref: runner
  command: [pytest]
sidecars:
  - name: runner
    image_ref: postgres
"""
        p = _write(tmp_path, bad)
        with pytest.raises(ManifestError, match=r"(?i)reservad|runner"):
            SandboxConfig.load(p)

    def test_rejects_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(ManifestError, match="não encontrado"):
            SandboxConfig.load(tmp_path / "nope.yaml")


class TestMountConfigValidation:
    def test_readonly_defaults_to_false(self) -> None:
        m = MountConfig(host="./src", container="/app/src")
        assert m.readonly is False

    def test_rejects_non_absolute_container_path(self) -> None:
        with pytest.raises(ManifestError, match=r"(?i)absolut"):
            MountConfig(host="./src", container="app/src")


class TestHealthcheckConfig:
    def test_defaults(self) -> None:
        hc = HealthcheckConfig(cmd=["true"])
        assert hc.retries == 10
        assert hc.interval_seconds == 1

    def test_rejects_empty_cmd(self) -> None:
        with pytest.raises(ManifestError, match="cmd"):
            HealthcheckConfig(cmd=[])


class TestRunnerConfig:
    def test_defaults(self) -> None:
        r = RunnerConfig(image_ref="runner", command=["pytest"])
        assert r.workdir == "/app"
        assert r.user == "1000:1000"
        assert r.timeout_seconds == 300
        assert r.env == {}


class TestSidecarConfig:
    def test_optional_healthcheck(self) -> None:
        s = SidecarConfig(name="cache", image_ref="redis")
        assert s.healthcheck is None
        assert s.env == {}
