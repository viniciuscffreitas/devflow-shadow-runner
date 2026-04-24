"""Teste de aceite: Broken Patient.

Cenário ground-truth:
- sandbox.yaml roda ``sh -c '[ "$(cat /app/src/value.txt)" = "42" ]'``
- value.txt começa com conteúdo "0\n" (BROKEN)
- Primeira tentativa: run falha com exit 1
- DeterministicPatchProposer reescreve value.txt para "42\n"
- Segunda tentativa: run passa
- verdict.healed=True, heal_attempts=2

Este teste é a **demonstração empírica** do critério de aceite:
"consertar um erro proposital de forma 100% autônoma". O proposer aqui
é determinístico (não LLM), mas o loop, o workspace copy, o re-provision
e o verdict são reais — a única variação para colocar o ClaudeSubprocessProposer
é trocar a instância do proposer.
"""

from __future__ import annotations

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

from devflow_sandbox.healer import (
    DeterministicPatchProposer,
    PatchResponse,
    SelfHealer,
)
from devflow_sandbox.workspace import FileRewrite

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


def _host_arch() -> str:
    import platform

    m = platform.machine().lower()
    if m in ("arm64", "aarch64"):
        return "arm64"
    return "x86_64"


# Flat-layout test: sandbox.yaml mounts the workspace root (`.`) at `/app`,
# so the command reads `/app/value.txt` — matches the new 1:1 bunker layout
# where single-source workspaces copy contents directly into the root
# instead of under a named subdir.
_TEST_CMD = (
    'test "$(cat /app/value.txt)" = "42" '
    '|| { echo "FAIL expected=42 got=$(cat /app/value.txt)" >&2; exit 1; }'
)


@pytest.fixture
def broken_patient(tmp_path: Path) -> dict[str, Path]:
    """Projeto paciente com value.txt deliberadamente errado."""
    arch = _host_arch()
    sandbox_yaml = (
        "runner:\n"
        "  image_ref: runner\n"
        f'  command: ["sh", "-c", {_TEST_CMD!r}]\n'
        "  timeout_seconds: 30\n"
        "mounts:\n"
        "  - host: .\n"
        "    container: /app\n"
        "    readonly: true\n"
    )
    project = tmp_path / "project"
    project.mkdir()
    (project / "sandbox.yaml").write_text(sandbox_yaml, encoding="utf-8")
    (project / "sandbox.lock.yaml").write_text(
        f"version: 1\nimages:\n  runner:\n    {arch}: alpine@{_ALPINE_DIGEST}\n",
        encoding="utf-8",
    )
    (project / "value.txt").write_text("0\n", encoding="utf-8")  # BROKEN
    return {
        "config": project / "sandbox.yaml",
        "lock": project / "sandbox.lock.yaml",
        "src": project,
        "wiki": tmp_path / "wiki",
        "artifacts": tmp_path / "out",
        "workspace": tmp_path / "workspace",
    }


class TestBrokenPatientHeals:
    """O teste que responde a pergunta que abre o projeto:
    'O Shadow Runner consegue consertar um erro proposital sozinho?'"""

    def test_heals_broken_value_on_second_attempt(
        self, broken_patient: dict[str, Path]
    ) -> None:
        proposer = DeterministicPatchProposer(
            rules={
                "expected=42 got=0": PatchResponse(
                    files_to_update=[
                        FileRewrite(path="value.txt", content="42\n")
                    ],
                    reasoning=(
                        "value.txt precisa ser '42' para o teste passar — "
                        "diff entre expected e got no stderr."
                    ),
                ),
            }
        )
        healer = SelfHealer(
            proposer=proposer,
            workspace_root=broken_patient["workspace"],
            max_attempts=3,
        )
        result = healer.heal(
            config_path=broken_patient["config"],
            lock_path=broken_patient["lock"],
            source_dirs=[broken_patient["src"]],
            wiki_dir=broken_patient["wiki"],
            artifacts_dir=broken_patient["artifacts"],
        )

        # Critério de aceite: self-cura autônoma
        assert result.healed is True, (
            f"Broken Patient NÃO foi curado. "
            f"Attempts={result.attempts}, "
            f"patches={result.patches_applied}, "
            f"final_verdict.result={result.final_verdict.result}, "
            f"stderr={result.final_verdict.run_stderr_tail!r}"
        )
        assert result.attempts == 2, "Deveria curar na segunda tentativa"
        assert result.patches_applied == 1
        assert result.final_verdict.result == "pass"
        assert result.final_verdict.exit_code == 0

        # Arquivo ORIGINAL intocado (workspace copy garantiu isolamento)
        original_value = (broken_patient["src"] / "value.txt").read_text(
            encoding="utf-8"
        )
        assert original_value == "0\n", (
            "Healer alterou arquivo original do usuário — workspace copy falhou!"
        )

        # Workspace foi limpo após cura
        assert not broken_patient["workspace"].exists()

        # Memória registrou a resolução
        log = (broken_patient["wiki"] / "log.md").read_text(encoding="utf-8")
        assert "RESOLUTION" in log
        assert "value.txt" in log or "42" in log

    def test_gives_up_when_proposer_cant_fix(
        self, broken_patient: dict[str, Path]
    ) -> None:
        """Proposer sem regras -> healer desiste cedo, verdict=fail."""
        proposer = DeterministicPatchProposer(rules={})
        healer = SelfHealer(
            proposer=proposer,
            workspace_root=broken_patient["workspace"],
            max_attempts=3,
        )
        result = healer.heal(
            config_path=broken_patient["config"],
            lock_path=broken_patient["lock"],
            source_dirs=[broken_patient["src"]],
            wiki_dir=broken_patient["wiki"],
            artifacts_dir=broken_patient["artifacts"],
        )
        assert result.healed is False
        assert result.attempts == 1
        assert result.patches_applied == 0
        assert result.final_verdict.result == "fail"


class TestWorkspaceIsolation:
    def test_failed_heal_attempts_dont_pollute_original(
        self, broken_patient: dict[str, Path]
    ) -> None:
        """Mesmo com 3 patches errados, arquivo original fica intacto."""
        bad_proposer = DeterministicPatchProposer(
            rules={
                "FAIL": PatchResponse(
                    files_to_update=[
                        # patch "errado": valor que ainda não passa
                        FileRewrite(path="value.txt", content="999\n")
                    ],
                    reasoning="tentativa errada",
                )
            }
        )
        healer = SelfHealer(
            proposer=bad_proposer,
            workspace_root=broken_patient["workspace"],
            max_attempts=3,
        )
        result = healer.heal(
            config_path=broken_patient["config"],
            lock_path=broken_patient["lock"],
            source_dirs=[broken_patient["src"]],
            wiki_dir=broken_patient["wiki"],
            artifacts_dir=broken_patient["artifacts"],
        )
        assert result.healed is False
        # Arquivo original INTACTO apesar de 2 tentativas de patch "999"
        assert (broken_patient["src"] / "value.txt").read_text(
            encoding="utf-8"
        ) == "0\n"
