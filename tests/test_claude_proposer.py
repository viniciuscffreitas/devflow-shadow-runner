"""Testa ClaudeSubprocessProposer — proposer que chama 'claude -p'.

Mockamos subprocess.run — não queremos dependência de claude CLI nem
internet em testes unitários. Um smoke test de integração real com
claude CLI fica fora dos gates obrigatórios (marked manual).

Cobrimos:
1. Prompt contém HealContext + memory + source files
2. Parse de JSON estruturado da resposta
3. Defensivo: JSON malformado retorna None em vez de crashar
4. Timeout traduz em None (não mata o healer)
5. Safety: paths absolutos/escape na resposta são filtrados
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from devflow_sandbox.claude_proposer import ClaudeSubprocessProposer
from devflow_sandbox.healer import PatchResponse
from devflow_sandbox.orchestrator import HealContext


def _make_ctx(stderr: str = "assert 2 + 2 == 5") -> HealContext:
    return HealContext(
        snapshot_hash="sha256:abc",
        arch="x86_64",
        exit_code=1,
        stderr_tail=stderr,
        stdout_tail="",
        attempt=2,
        memory_index="## Known Issues\nNone yet\n",
    )


def _make_valid_response(
    path: str = "src/value.txt", content: str = "42\n"
) -> str:
    return json.dumps(
        {
            "files_to_update": [{"path": path, "content": content}],
            "reasoning": "Ajustar valor esperado",
        }
    )


class TestPromptConstruction:
    def test_prompt_includes_stderr_and_memory(self, tmp_path: Path) -> None:
        captured: list[str] = []

        def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
            # primeiro argumento posicional é a lista de comando
            cmd = args[0] if args else kwargs.get("args")
            # O prompt é o último elemento do comando
            captured.append(cmd[-1])  # type: ignore[index]
            return subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout=_make_valid_response(), stderr=""
            )

        with patch("subprocess.run", side_effect=fake_run):
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path],  # vazio é ok para este teste
                workspace_root=tmp_path,
            )
            proposer(_make_ctx(stderr="very_specific_error_token"))

        assert captured, "subprocess.run não foi chamado"
        prompt = captured[0]
        assert "very_specific_error_token" in prompt
        assert "Known Issues" in prompt  # memory_index repassado

    def test_prompt_includes_source_files_content(self, tmp_path: Path) -> None:
        (tmp_path / "value.txt").write_text("current_value_token\n", encoding="utf-8")
        captured: list[str] = []

        def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess:
            cmd = args[0] if args else kwargs.get("args")
            captured.append(cmd[-1])  # type: ignore[index]
            return subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout=_make_valid_response(), stderr=""
            )

        with patch("subprocess.run", side_effect=fake_run):
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path],
                workspace_root=tmp_path,
            )
            proposer(_make_ctx())

        assert "current_value_token" in captured[0]


class TestResponseParsing:
    def test_parses_valid_json_response(self, tmp_path: Path) -> None:
        with patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=_make_valid_response(), stderr=""
            )
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path], workspace_root=tmp_path
            )
            result = proposer(_make_ctx())
        assert result is not None
        assert isinstance(result, PatchResponse)
        assert result.files_to_update[0].path == "src/value.txt"
        assert result.files_to_update[0].content == "42\n"
        assert result.reasoning == "Ajustar valor esperado"

    def test_extracts_json_from_surrounding_text(self, tmp_path: Path) -> None:
        """Claude pode prefaciar com texto antes do JSON. Extrair o bloco."""
        response = "Claro, vou ajudar. Aqui está:\n" + _make_valid_response() + "\nfim."
        with patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=response, stderr=""
            )
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path], workspace_root=tmp_path
            )
            result = proposer(_make_ctx())
        assert result is not None
        assert result.files_to_update[0].path == "src/value.txt"

    def test_extracts_json_from_code_fence(self, tmp_path: Path) -> None:
        response = f"```json\n{_make_valid_response()}\n```\n"
        with patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=response, stderr=""
            )
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path], workspace_root=tmp_path
            )
            result = proposer(_make_ctx())
        assert result is not None

    def test_malformed_json_returns_none(self, tmp_path: Path) -> None:
        with patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="this is not json at all", stderr=""
            )
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path], workspace_root=tmp_path
            )
            result = proposer(_make_ctx())
        assert result is None

    def test_missing_required_keys_returns_none(self, tmp_path: Path) -> None:
        with patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout=json.dumps({"wrong_shape": True}),
                stderr="",
            )
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path], workspace_root=tmp_path
            )
            result = proposer(_make_ctx())
        assert result is None


class TestErrorHandling:
    def test_timeout_returns_none(self, tmp_path: Path) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = subprocess.TimeoutExpired(cmd="claude", timeout=120)
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path], workspace_root=tmp_path
            )
            result = proposer(_make_ctx())
        assert result is None

    def test_subprocess_error_returns_none(self, tmp_path: Path) -> None:
        with patch("subprocess.run") as run:
            run.side_effect = FileNotFoundError("claude not found")
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path], workspace_root=tmp_path
            )
            result = proposer(_make_ctx())
        assert result is None

    def test_nonzero_exit_returns_none(self, tmp_path: Path) -> None:
        with patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=[], returncode=1, stdout="", stderr="claude crashed"
            )
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path], workspace_root=tmp_path
            )
            result = proposer(_make_ctx())
        assert result is None


class TestSafetyFilters:
    def test_filters_absolute_paths_from_response(self, tmp_path: Path) -> None:
        """Claude comprometido tentando escrever em /etc/passwd é filtrado."""
        dangerous_response = json.dumps(
            {
                "files_to_update": [
                    {"path": "/etc/passwd", "content": "EVIL"},
                    {"path": "src/good.txt", "content": "OK"},
                ],
                "reasoning": "mixed",
            }
        )
        with patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=dangerous_response, stderr=""
            )
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path], workspace_root=tmp_path
            )
            result = proposer(_make_ctx())
        assert result is not None
        # Absolute path foi removido, good ficou
        paths = [r.path for r in result.files_to_update]
        assert "/etc/passwd" not in paths
        assert "src/good.txt" in paths

    def test_filters_dotdot_escapes(self, tmp_path: Path) -> None:
        response = json.dumps(
            {
                "files_to_update": [
                    {"path": "../outside.txt", "content": "EVIL"},
                    {"path": "src/good.txt", "content": "OK"},
                ],
                "reasoning": "mixed",
            }
        )
        with patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=response, stderr=""
            )
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path], workspace_root=tmp_path
            )
            result = proposer(_make_ctx())
        assert result is not None
        paths = [r.path for r in result.files_to_update]
        assert "../outside.txt" not in paths
        assert "src/good.txt" in paths

    def test_all_files_filtered_returns_none(self, tmp_path: Path) -> None:
        """Se TUDO foi filtrado, melhor retornar None do que PatchResponse vazio."""
        response = json.dumps(
            {
                "files_to_update": [
                    {"path": "/etc/passwd", "content": "X"},
                    {"path": "../escape", "content": "Y"},
                ],
                "reasoning": "all dangerous",
            }
        )
        with patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=response, stderr=""
            )
            proposer = ClaudeSubprocessProposer(
                source_dirs=[tmp_path], workspace_root=tmp_path
            )
            result = proposer(_make_ctx())
        assert result is None
