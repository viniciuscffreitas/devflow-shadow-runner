"""End-to-end acceptance with the REAL ClaudeSubprocessProposer.

This is the Model Quality counterpart to ``test_acceptance_broken_patient.py``.
The deterministic test validates the *mechanical* loop (workspace isolation,
re-provisioning, verdict semantics). This one validates that a real ``claude``
invocation, given the same broken value.txt, can propose a patch that heals
the sandbox.

Skip rules (strict by design — a flaky heal-by-LLM must never bleed into CI):
  * Docker daemon must be reachable.
  * ``claude`` binary must be on PATH.
  * ``DEVFLOW_SHADOW_RUN_CLAUDE_E2E=1`` must be set. This opt-in gate is the
    third safety — even on a fully-equipped host, the test is silent unless
    an operator explicitly requested it. Keeps ``uv run pytest`` under 1s by
    default and prevents accidental API-cost runs in background agents.
"""

from __future__ import annotations

import os
import shutil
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


from devflow_sandbox.claude_proposer import ClaudeSubprocessProposer
from devflow_sandbox.healer import SelfHealer

_CLAUDE_ON_PATH = shutil.which("claude") is not None
_E2E_OPTED_IN = os.environ.get("DEVFLOW_SHADOW_RUN_CLAUDE_E2E") == "1"

pytestmark = [
    pytest.mark.docker,
    pytest.mark.claude_cli,
    pytest.mark.skipif(
        not (_DOCKER_AVAILABLE and _DOCKER_RUNNING),
        reason="Docker daemon não está disponível",
    ),
    pytest.mark.skipif(
        not _CLAUDE_ON_PATH,
        reason="binário 'claude' não está no PATH",
    ),
    pytest.mark.skipif(
        not _E2E_OPTED_IN,
        reason=(
            "Set DEVFLOW_SHADOW_RUN_CLAUDE_E2E=1 para rodar o acceptance real "
            "com claude -p (custo de API)."
        ),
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


# Flat-layout bunker (2026-04-24): mount `.` at `/app`, read `/app/value.txt`.
_TEST_CMD = (
    'test "$(cat /app/value.txt)" = "42" '
    '|| { echo "FAIL expected=42 got=$(cat /app/value.txt)" >&2; exit 1; }'
)


@pytest.fixture
def broken_patient_claude(tmp_path: Path) -> dict[str, Path]:
    """Same Broken Patient shape as the deterministic acceptance, with the
    workspace and wiki rooted in tmp_path so Claude's proposal history is
    isolated per test run."""
    arch = _host_arch()
    project = tmp_path / "project"
    project.mkdir()
    (project / "sandbox.yaml").write_text(
        "runner:\n"
        "  image_ref: runner\n"
        f'  command: ["sh", "-c", {_TEST_CMD!r}]\n'
        "  timeout_seconds: 60\n"
        "mounts:\n"
        "  - host: .\n"
        "    container: /app\n"
        "    readonly: true\n",
        encoding="utf-8",
    )
    (project / "sandbox.lock.yaml").write_text(
        f"version: 1\nimages:\n  runner:\n    {arch}: alpine@{_ALPINE_DIGEST}\n",
        encoding="utf-8",
    )
    (project / "value.txt").write_text("0\n", encoding="utf-8")
    return {
        "config": project / "sandbox.yaml",
        "lock": project / "sandbox.lock.yaml",
        "src": project,
        "wiki": tmp_path / "wiki",
        "artifacts": tmp_path / "out",
        "workspace": tmp_path / "workspace",
    }


class TestBrokenPatientHealsViaClaude:
    """Proves the end-to-end loop: real claude -p → PatchResponse → workspace
    rewrite → re-run → PASS. The deterministic proposer gets us to GREEN
    reliably; this test gets us to GREEN via an actual model call."""

    def test_heals_with_real_claude_subprocess(
        self, broken_patient_claude: dict[str, Path]
    ) -> None:
        proposer = ClaudeSubprocessProposer(
            source_dirs=[broken_patient_claude["src"]],
            workspace_root=broken_patient_claude["workspace"],
        )
        healer = SelfHealer(
            proposer=proposer,
            workspace_root=broken_patient_claude["workspace"],
            max_attempts=3,
        )
        result = healer.heal(
            config_path=broken_patient_claude["config"],
            lock_path=broken_patient_claude["lock"],
            source_dirs=[broken_patient_claude["src"]],
            wiki_dir=broken_patient_claude["wiki"],
            artifacts_dir=broken_patient_claude["artifacts"],
        )
        assert result.healed is True, (
            f"Broken Patient NÃO foi curado pelo claude real. "
            f"Attempts={result.attempts}, "
            f"patches={result.patches_applied}, "
            f"result={result.final_verdict.result}, "
            f"stderr={result.final_verdict.run_stderr_tail!r}"
        )
        assert result.final_verdict.exit_code == 0
        # Original arquivo intocado — workspace copy isolou o patch.
        assert (
            broken_patient_claude["src"] / "value.txt"
        ).read_text(encoding="utf-8") == "0\n"
