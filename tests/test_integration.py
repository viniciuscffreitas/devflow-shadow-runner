"""Testes de integração contra Docker daemon real.

Marked com ``pytest.mark.docker`` para permitir skip em CI sem Docker.
Usam alpine:3.20 minimalista — pull rápido, imagem leve (~5MB).

Paridade cross-platform: este teste DEVE produzir verdict.json com
mesmo schema + mesmos campos independente de rodar no Mac M3 ou Windows.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

try:
    import docker  # type: ignore[import-untyped]

    _DOCKER_AVAILABLE = True
    try:
        docker.from_env().ping()
        _DOCKER_RUNNING = True
    except Exception:
        _DOCKER_RUNNING = False
except Exception:
    _DOCKER_AVAILABLE = False
    _DOCKER_RUNNING = False

from devflow_sandbox.orchestrator import Orchestrator

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(
        not (_DOCKER_AVAILABLE and _DOCKER_RUNNING),
        reason="Docker daemon não está disponível",
    ),
]

_ALPINE_DIGEST = (
    "sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc"
)


def _detect_arch_for_lock() -> str:
    import platform

    m = platform.machine().lower()
    if m in ("arm64", "aarch64"):
        return "arm64"
    return "x86_64"


@pytest.fixture
def alpine_project(tmp_path: Path) -> dict[str, Path]:
    host_arch = _detect_arch_for_lock()
    (tmp_path / "sandbox.yaml").write_text(
        """\
runner:
  image_ref: runner
  command: ["sh", "-c", "echo shadow-runner-alive"]
  timeout_seconds: 30
""",
        encoding="utf-8",
    )
    lock_content = (
        "version: 1\n"
        "images:\n"
        "  runner:\n"
        f"    {host_arch}: alpine@{_ALPINE_DIGEST}\n"
    )
    (tmp_path / "sandbox.lock.yaml").write_text(lock_content, encoding="utf-8")
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("hi\n", encoding="utf-8")
    return {
        "root": tmp_path,
        "config": tmp_path / "sandbox.yaml",
        "lock": tmp_path / "sandbox.lock.yaml",
        "src": src,
        "wiki": tmp_path / "wiki",
        "artifacts": tmp_path / "out",
    }


class TestEndToEndHappyPath:
    def test_full_lifecycle_against_real_docker(
        self, alpine_project: dict[str, Path]
    ) -> None:
        with Orchestrator.from_paths(
            config_path=alpine_project["config"],
            lock_path=alpine_project["lock"],
            source_dirs=[alpine_project["src"]],
            wiki_dir=alpine_project["wiki"],
            artifacts_dir=alpine_project["artifacts"],
        ) as orc:
            orc.snapshot()
            orc.provision()
            # skip hermetic verify — alpine minimal não tem 'nc' por default
            # e queremos validar o chassi core primeiro
            exit_code = orc.run(verify_hermetic=False)
            v = orc.verdict()

        assert exit_code == 0, f"Runner falhou: stderr={v.run_stderr_tail}"
        assert v.result == "pass"
        assert "shadow-runner-alive" in v.run_stdout_tail

        verdict_path = alpine_project["artifacts"] / "verdict.json"
        data = json.loads(verdict_path.read_text(encoding="utf-8"))
        assert data["schema_version"] == 2
        assert data["result"] == "pass"
        assert data["exit_code"] == 0


class TestVerdictSchemaInvariant:
    """Garante cross-platform: verdict.json tem MESMO set de campos em
    qualquer arch/OS. Campos com valores variáveis (timestamps, duração)
    são ignorados — comparamos apenas o shape."""

    def test_verdict_has_exact_expected_keys(
        self, alpine_project: dict[str, Path]
    ) -> None:
        with Orchestrator.from_paths(
            config_path=alpine_project["config"],
            lock_path=alpine_project["lock"],
            source_dirs=[alpine_project["src"]],
            wiki_dir=alpine_project["wiki"],
            artifacts_dir=alpine_project["artifacts"],
        ) as orc:
            orc.snapshot()
            orc.provision()
            orc.run(verify_hermetic=False)
            orc.verdict()

        verdict_path = alpine_project["artifacts"] / "verdict.json"
        data = json.loads(verdict_path.read_text(encoding="utf-8"))
        expected_keys = {
            "snapshot_hash",
            "arch",
            "runner_image_digest",
            "sidecars",
            "hermetic_checks",
            "started_at",
            "finished_at",
            "duration_seconds",
            "exit_code",
            "result",
            "artifacts",
            "run_stdout_tail",
            "run_stderr_tail",
            "healed",
            "heal_attempts",
            "healing_patches",
            "schema_version",
        }
        assert set(data.keys()) == expected_keys


class TestFailurePath:
    def test_runner_nonzero_exit_produces_fail(
        self, tmp_path: Path
    ) -> None:
        host_arch = _detect_arch_for_lock()
        (tmp_path / "sandbox.yaml").write_text(
            """\
runner:
  image_ref: runner
  command: ["sh", "-c", "echo oops >&2; exit 7"]
  timeout_seconds: 30
""",
            encoding="utf-8",
        )
        (tmp_path / "sandbox.lock.yaml").write_text(
            "version: 1\n"
            "images:\n"
            "  runner:\n"
            f"    {host_arch}: alpine@{_ALPINE_DIGEST}\n",
            encoding="utf-8",
        )
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.txt").write_text("x\n", encoding="utf-8")

        with Orchestrator.from_paths(
            config_path=tmp_path / "sandbox.yaml",
            lock_path=tmp_path / "sandbox.lock.yaml",
            source_dirs=[src],
            wiki_dir=tmp_path / "wiki",
            artifacts_dir=tmp_path / "out",
        ) as orc:
            orc.snapshot()
            orc.provision()
            exit_code = orc.run(verify_hermetic=False)
            v = orc.verdict()

        assert exit_code == 7
        assert v.result == "fail"
        # memória deve ter registrado a falha
        log = (tmp_path / "wiki" / "log.md").read_text(encoding="utf-8")
        assert "FAILURE" in log
        assert "exit_code: `7`" in log


class TestHermeticNetworkBlocksEgress:
    """Critério duro: com rede --internal, o container NÃO consegue atingir
    a internet externa. Isso valida o coração da hermeticidade."""

    def test_external_dns_blocked_in_internal_network(
        self, tmp_path: Path
    ) -> None:
        host_arch = _detect_arch_for_lock()
        (tmp_path / "sandbox.yaml").write_text(
            """\
runner:
  image_ref: runner
  command: ["sh", "-c", "getent hosts google.com > /dev/null 2>&1 && echo LEAK || echo HERMETIC"]
  timeout_seconds: 15
""",
            encoding="utf-8",
        )
        (tmp_path / "sandbox.lock.yaml").write_text(
            "version: 1\n"
            "images:\n"
            "  runner:\n"
            f"    {host_arch}: alpine@{_ALPINE_DIGEST}\n",
            encoding="utf-8",
        )
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.txt").write_text("x\n", encoding="utf-8")

        with Orchestrator.from_paths(
            config_path=tmp_path / "sandbox.yaml",
            lock_path=tmp_path / "sandbox.lock.yaml",
            source_dirs=[src],
            wiki_dir=tmp_path / "wiki",
            artifacts_dir=tmp_path / "out",
        ) as orc:
            orc.snapshot()
            orc.provision()
            orc.run(verify_hermetic=False)
            v = orc.verdict()

        # Runner imprime HERMETIC quando DNS externo não resolve
        assert "HERMETIC" in v.run_stdout_tail, (
            f"Rede vazou — DNS externo resolveu dentro do sandbox. "
            f"Saída: {v.run_stdout_tail!r}"
        )
        assert "LEAK" not in v.run_stdout_tail
