"""Testa SelfHealer — loop de 3 tentativas com workspace copy.

Estratégia de teste:
- Unit: DeterministicPatchProposer + fake orchestrator (sem Docker)
- PatchProposer protocol é duck-typed (callable aceitando HealContext)

Integração Docker-real vive em test_integration.py (Broken Patient).
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from devflow_sandbox.healer import (
    DeterministicPatchProposer,
    HealResult,
    PatchResponse,
    SelfHealer,
)
from devflow_sandbox.lifecycle import Verdict
from devflow_sandbox.orchestrator import HealContext
from devflow_sandbox.workspace import FileRewrite


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    (tmp_path / "sandbox.yaml").write_text(
        """\
runner:
  image_ref: runner
  command: ["true"]
""",
        encoding="utf-8",
    )
    (tmp_path / "sandbox.lock.yaml").write_text(
        "version: 1\nimages: {}\n", encoding="utf-8"
    )
    src = tmp_path / "src"
    src.mkdir()
    (src / "value.txt").write_text("0\n", encoding="utf-8")
    return tmp_path


def _make_ctx(
    stderr: str = "expected 42, got 0",
    attempt: int = 1,
    exit_code: int = 1,
) -> HealContext:
    return HealContext(
        snapshot_hash="sha256:abc",
        arch="x86_64",
        exit_code=exit_code,
        stderr_tail=stderr,
        stdout_tail="",
        attempt=attempt,
        memory_index="",
    )


class TestDeterministicProposer:
    def test_returns_matching_patch(self) -> None:
        proposer = DeterministicPatchProposer(
            rules={
                "expected 42": PatchResponse(
                    files_to_update=[FileRewrite(path="src/value.txt", content="42\n")],
                    reasoning="Força valor esperado",
                )
            }
        )
        result = proposer(_make_ctx("expected 42, got 0"))
        assert result is not None
        assert len(result.files_to_update) == 1
        assert result.files_to_update[0].content == "42\n"

    def test_returns_none_for_unknown_error(self) -> None:
        proposer = DeterministicPatchProposer(rules={})
        assert proposer(_make_ctx("mystery failure")) is None

    def test_first_matching_rule_wins(self) -> None:
        proposer = DeterministicPatchProposer(
            rules={
                "first_match": PatchResponse(
                    files_to_update=[FileRewrite(path="a", content="A")],
                    reasoning="first",
                ),
                "second_match": PatchResponse(
                    files_to_update=[FileRewrite(path="b", content="B")],
                    reasoning="second",
                ),
            }
        )
        result = proposer(_make_ctx("this has first_match and second_match"))
        assert result is not None
        # Primeiro match (ordem de inserção) vence
        assert result.files_to_update[0].path == "a"


class TestHealResult:
    def test_to_verdict_merge_healed_true(self) -> None:
        base = Verdict.empty()
        base.exit_code = 1
        base.result = "fail"
        healed = Verdict.empty()
        healed.exit_code = 0
        healed.result = "pass"
        result = HealResult(
            final_verdict=healed,
            healed=True,
            attempts=2,
            patches_applied=1,
        )
        merged = result.merge_into(base)
        assert merged.result == "pass"
        assert merged.healed is True
        assert merged.heal_attempts == 2

    def test_to_verdict_merge_healed_false_preserves_original_fail(self) -> None:
        base = Verdict.empty()
        base.exit_code = 1
        base.result = "fail"
        result = HealResult(
            final_verdict=base,
            healed=False,
            attempts=3,
            patches_applied=2,
        )
        merged = result.merge_into(base)
        assert merged.result == "fail"
        assert merged.healed is False
        assert merged.heal_attempts == 3


class TestSelfHealerLoop:
    """SelfHealer orquestra: workspace -> propose -> apply -> re-run."""

    def _make_orchestrator_factory(
        self, run_outcomes: list[int]
    ) -> tuple[MagicMock, list[MagicMock]]:
        """Factory retorna orchestrators cujo run() produz os exit codes listados."""
        made: list[MagicMock] = []
        idx = [0]

        def factory(
            *, config_path: Path, lock_path: Path, source_dirs: list[Path], **kwargs: object
        ) -> MagicMock:
            orc = MagicMock()
            orc.snapshot.return_value = f"sha256:attempt{idx[0]}"
            orc.provision.return_value = None
            exit_code = run_outcomes[idx[0]] if idx[0] < len(run_outcomes) else 1
            orc.run.return_value = exit_code
            verdict = Verdict.empty()
            verdict.exit_code = exit_code
            verdict.result = "pass" if exit_code == 0 else "fail"
            verdict.run_stderr_tail = f"attempt {idx[0]} stderr"
            orc.verdict.return_value = verdict
            orc._verdict = verdict
            orc.cleanup.return_value = None
            orc.__enter__ = MagicMock(return_value=orc)
            orc.__exit__ = MagicMock(return_value=None)
            made.append(orc)
            idx[0] += 1
            return orc

        mock_factory = MagicMock(side_effect=factory)
        return mock_factory, made

    def test_heals_on_first_attempt(self, project_dir: Path, tmp_path: Path) -> None:
        """Run inicial falha (exit 1), proposer fornece fix, segundo run passa."""
        factory, made = self._make_orchestrator_factory(run_outcomes=[1, 0])
        proposer = DeterministicPatchProposer(
            rules={
                "attempt 0 stderr": PatchResponse(
                    files_to_update=[FileRewrite(path="src/value.txt", content="42\n")],
                    reasoning="fix",
                )
            }
        )
        healer = SelfHealer(
            proposer=proposer,
            workspace_root=tmp_path / "ws",
            max_attempts=3,
            orchestrator_factory=factory,
        )
        result = healer.heal(
            config_path=project_dir / "sandbox.yaml",
            lock_path=project_dir / "sandbox.lock.yaml",
            source_dirs=[project_dir / "src"],
            wiki_dir=tmp_path / "wiki",
            artifacts_dir=tmp_path / "out",
        )
        assert result.healed is True
        assert result.attempts == 2
        assert result.patches_applied == 1
        assert len(made) == 2  # 2 orchestrator instances

    def test_passes_without_heal_if_first_run_succeeds(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        factory, made = self._make_orchestrator_factory(run_outcomes=[0])
        proposer = DeterministicPatchProposer(rules={})
        healer = SelfHealer(
            proposer=proposer,
            workspace_root=tmp_path / "ws",
            max_attempts=3,
            orchestrator_factory=factory,
        )
        result = healer.heal(
            config_path=project_dir / "sandbox.yaml",
            lock_path=project_dir / "sandbox.lock.yaml",
            source_dirs=[project_dir / "src"],
            wiki_dir=tmp_path / "wiki",
            artifacts_dir=tmp_path / "out",
        )
        assert result.healed is False  # NÃO precisou curar
        assert result.attempts == 1
        assert result.patches_applied == 0
        assert result.final_verdict.result == "pass"
        assert len(made) == 1

    def test_gives_up_after_max_attempts(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        factory, made = self._make_orchestrator_factory(run_outcomes=[1, 1, 1])
        # Proposer sempre retorna algum patch para forçar uso das tentativas
        proposer = DeterministicPatchProposer(
            rules={
                "attempt": PatchResponse(
                    files_to_update=[FileRewrite(path="src/x.txt", content="x")],
                    reasoning="tentar",
                )
            }
        )
        healer = SelfHealer(
            proposer=proposer,
            workspace_root=tmp_path / "ws",
            max_attempts=3,
            orchestrator_factory=factory,
        )
        result = healer.heal(
            config_path=project_dir / "sandbox.yaml",
            lock_path=project_dir / "sandbox.lock.yaml",
            source_dirs=[project_dir / "src"],
            wiki_dir=tmp_path / "wiki",
            artifacts_dir=tmp_path / "out",
        )
        assert result.healed is False
        assert result.attempts == 3
        assert len(made) == 3

    def test_stops_if_proposer_returns_none(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        """Se proposer não sabe como curar, parar cedo em vez de rodar max_attempts vazio."""
        factory, made = self._make_orchestrator_factory(run_outcomes=[1])
        proposer = DeterministicPatchProposer(rules={})  # não bate com nada
        healer = SelfHealer(
            proposer=proposer,
            workspace_root=tmp_path / "ws",
            max_attempts=3,
            orchestrator_factory=factory,
        )
        result = healer.heal(
            config_path=project_dir / "sandbox.yaml",
            lock_path=project_dir / "sandbox.lock.yaml",
            source_dirs=[project_dir / "src"],
            wiki_dir=tmp_path / "wiki",
            artifacts_dir=tmp_path / "out",
        )
        assert result.healed is False
        assert result.attempts == 1
        assert result.patches_applied == 0
        assert len(made) == 1

    def test_workspace_is_cleaned_up_after_heal(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        factory, _ = self._make_orchestrator_factory(run_outcomes=[0])
        proposer = DeterministicPatchProposer(rules={})
        ws_root = tmp_path / "ws"
        healer = SelfHealer(
            proposer=proposer,
            workspace_root=ws_root,
            max_attempts=3,
            orchestrator_factory=factory,
        )
        healer.heal(
            config_path=project_dir / "sandbox.yaml",
            lock_path=project_dir / "sandbox.lock.yaml",
            source_dirs=[project_dir / "src"],
            wiki_dir=tmp_path / "wiki",
            artifacts_dir=tmp_path / "out",
        )
        assert not ws_root.exists()


class TestSelfHealerIntegratesWorkspace:
    def test_patches_are_applied_to_workspace_copy(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        """Crucial: patch modifica WORKSPACE, não arquivo original."""
        applied_paths: list[Path] = []

        def factory(
            *,
            config_path: Path,
            lock_path: Path,
            source_dirs: list[Path],
            **kwargs: object,
        ) -> MagicMock:
            # Grava que caminhos foram passados ao orchestrator
            applied_paths.extend(source_dirs)
            orc = MagicMock()
            orc.snapshot.return_value = "sha256:x"
            # Primeira run falha, segunda passa
            orc.run.side_effect = [1, 0]
            verdicts = [Verdict.empty(), Verdict.empty()]
            verdicts[0].exit_code = 1
            verdicts[0].result = "fail"
            verdicts[0].run_stderr_tail = "attempt stderr"
            verdicts[1].exit_code = 0
            verdicts[1].result = "pass"
            orc.verdict.side_effect = verdicts
            orc.__enter__ = MagicMock(return_value=orc)
            orc.__exit__ = MagicMock(return_value=None)
            return orc

        proposer = DeterministicPatchProposer(
            rules={
                "attempt stderr": PatchResponse(
                    files_to_update=[FileRewrite(path="src/value.txt", content="42\n")],
                    reasoning="fix",
                )
            }
        )

        ws_root = tmp_path / "ws"
        healer = SelfHealer(
            proposer=proposer,
            workspace_root=ws_root,
            max_attempts=3,
            orchestrator_factory=factory,
        )
        healer.heal(
            config_path=project_dir / "sandbox.yaml",
            lock_path=project_dir / "sandbox.lock.yaml",
            source_dirs=[project_dir / "src"],
            wiki_dir=tmp_path / "wiki",
            artifacts_dir=tmp_path / "out",
        )
        # Orchestrator foi invocado com source_dirs apontando para workspace
        assert all(ws_root in p.parents or ws_root == p for p in applied_paths)
        # Arquivo ORIGINAL intocado
        assert (project_dir / "src" / "value.txt").read_text(encoding="utf-8") == "0\n"


class TestSelfHealerPersistsToMemory:
    def test_resolution_recorded_on_successful_heal(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        """Cura bem-sucedida deve adicionar entry ao log.md."""
        call_counter = [0]

        def factory(
            *,
            config_path: Path,
            lock_path: Path,
            source_dirs: list[Path],
            **kwargs: object,
        ) -> MagicMock:
            orc = MagicMock()
            orc.snapshot.return_value = "sha256:x"
            attempt_idx = call_counter[0]
            call_counter[0] += 1
            if attempt_idx == 0:
                orc.run.return_value = 1
                v = Verdict.empty()
                v.exit_code = 1
                v.result = "fail"
                v.run_stderr_tail = "bang"
                orc.verdict.return_value = v
            else:
                orc.run.return_value = 0
                v = Verdict.empty()
                v.exit_code = 0
                v.result = "pass"
                v.snapshot_hash = "sha256:x"
                v.arch = "x86_64"
                orc.verdict.return_value = v
            orc.__enter__ = MagicMock(return_value=orc)
            orc.__exit__ = MagicMock(return_value=None)
            return orc

        proposer = DeterministicPatchProposer(
            rules={
                "bang": PatchResponse(
                    files_to_update=[FileRewrite(path="src/x", content="ok")],
                    reasoning="ajuste pontual",
                )
            }
        )
        healer = SelfHealer(
            proposer=proposer,
            workspace_root=tmp_path / "ws",
            max_attempts=3,
            orchestrator_factory=factory,
        )
        healer.heal(
            config_path=project_dir / "sandbox.yaml",
            lock_path=project_dir / "sandbox.lock.yaml",
            source_dirs=[project_dir / "src"],
            wiki_dir=tmp_path / "wiki",
            artifacts_dir=tmp_path / "out",
        )
        log = (tmp_path / "wiki" / "log.md").read_text(encoding="utf-8")
        assert "RESOLUTION" in log
        assert "ajuste pontual" in log
