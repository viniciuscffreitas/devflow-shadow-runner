"""Operation Zero Trust acceptance test.

Validates the four success criteria of the autonomous self-healing loop:

  a) NO manual intervention — pipeline runs end-to-end programmatically.
  b) ``app.py`` on the host is updated to ``a + b`` automatically.
  c) ``log.md`` records a RESOLUTION entry for the healed attempt.
  d) Baseline SHA256 in verdict is the real hash of the broken file —
     NEVER the empty-string hash ``e3b0c44...``.

Exercises both fixes:
  * ``healer._persist_patch`` falls back to the first source root when the
    proposer emits workspace-relative paths (e.g. ``app.py`` instead of
    ``project/app.py``) — this is the exact shape ``ClaudeProposer``
    produces under the prompt currently in repo.
  * ``apply_heal._resolve_host_path`` mirrors the same fallback so the
    persisted patch resolves back to the same host file.
"""

from __future__ import annotations

import hashlib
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

from devflow_sandbox.apply_heal import apply_heal_entry, load_last_verdict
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
_EMPTY_SHA = hashlib.sha256(b"").hexdigest()
_BROKEN_APP = "def add(a, b):\n    return a - b\n"
_HEALED_APP = "def add(a, b):\n    return a + b\n"
# Validation in alpine (no python): the file body must contain ``a + b``.
# This is the literal Zero Trust acceptance criterion (b).
_TEST_CMD = (
    'grep -q "a + b" /app/app.py '
    '|| { echo "FAIL: app.py does not contain a + b" >&2; '
    'cat /app/app.py >&2; exit 1; }'
)


def _host_arch() -> str:
    import platform

    m = platform.machine().lower()
    return "arm64" if m in ("arm64", "aarch64") else "x86_64"


@pytest.fixture
def zero_trust_project(tmp_path: Path) -> dict[str, Path]:
    arch = _host_arch()
    project = tmp_path / "project"
    project.mkdir()
    (project / "sandbox.yaml").write_text(
        "runner:\n"
        "  image_ref: runner\n"
        f'  command: ["sh", "-c", {_TEST_CMD!r}]\n'
        "  timeout_seconds: 30\n"
        "mounts:\n"
        "  - host: .\n"
        "    container: /app\n"
        "    readonly: true\n",
        encoding="utf-8",
    )
    (project / "sandbox.lock.yaml").write_text(
        "version: 1\nimages:\n"
        f"  runner:\n    {arch}: alpine@{_ALPINE_DIGEST}\n",
        encoding="utf-8",
    )
    (project / "app.py").write_text(_BROKEN_APP, encoding="utf-8")
    return {
        "config": project / "sandbox.yaml",
        "lock": project / "sandbox.lock.yaml",
        "src": project,
        "wiki": tmp_path / "wiki",
        "artifacts": tmp_path / "out",
        "workspace": tmp_path / "workspace",
    }


def test_zero_trust_autonomous_heal_applies_to_host(
    zero_trust_project: dict[str, Path],
) -> None:
    """End-to-end self-heal with host apply — no manual intervention.

    Crucial detail: proposer emits ``path="app.py"`` (workspace-relative,
    no source-root prefix) — the exact shape ClaudeProposer produces. The
    healer must still record the REAL baseline_sha256 of the host file
    via the new fallback path resolution.
    """
    # --- Phase 1: proposer + healer (in-sandbox) -------------------------
    proposer = DeterministicPatchProposer(
        rules={
            "": PatchResponse(  # match-all: any failing run
                files_to_update=[FileRewrite(path="app.py", content=_HEALED_APP)],
                reasoning="add() returned a-b instead of a+b — flip the operator.",
            ),
        }
    )
    healer = SelfHealer(
        proposer=proposer,
        workspace_root=zero_trust_project["workspace"],
        max_attempts=3,
    )
    result = healer.heal(
        config_path=zero_trust_project["config"],
        lock_path=zero_trust_project["lock"],
        source_dirs=[zero_trust_project["src"]],
        wiki_dir=zero_trust_project["wiki"],
        artifacts_dir=zero_trust_project["artifacts"],
    )
    assert result.healed is True, (
        f"heal failed: attempts={result.attempts}, "
        f"verdict={result.final_verdict.result}, "
        f"stderr={result.final_verdict.run_stderr_tail!r}"
    )

    verdict = load_last_verdict(zero_trust_project["artifacts"])
    patches = verdict.get("healing_patches") or []
    assert patches, "no healing_patches recorded"
    files = patches[-1].get("files") or []
    assert len(files) == 1
    file_entry = files[0]

    # --- Criterion (d): baseline_sha256 must NOT be empty-string hash ---
    expected_sha = hashlib.sha256(_BROKEN_APP.encode("utf-8")).hexdigest()
    assert file_entry["baseline_sha256"] == expected_sha
    assert file_entry["baseline_sha256"] != _EMPTY_SHA

    # --- Phase 2: host apply (separation of concerns) -------------------
    plan = apply_heal_entry(
        patches[-1],
        artifacts_dir=zero_trust_project["artifacts"],
        source_roots=[zero_trust_project["src"]],
    )
    assert plan.applied, "apply_heal produced no writes"

    # --- Criterion (b): host app.py updated to a + b automatically ------
    host_app = zero_trust_project["src"] / "app.py"
    assert host_app.read_text(encoding="utf-8") == _HEALED_APP

    # --- Criterion (c): log.md healed entry -----------------------------
    log = (zero_trust_project["wiki"] / "log.md").read_text(encoding="utf-8")
    assert "RESOLUTION" in log
    assert "app.py" in log


def test_zero_trust_baseline_sha_never_empty_for_nonempty_file(
    zero_trust_project: dict[str, Path],
) -> None:
    """Regression guard: even with the proposer emitting a path that doesn't
    start with the source-root name, the baseline must hash the actual host
    bytes — never silently degrade to ``hashlib.sha256(b"").hexdigest()``.
    """
    proposer = DeterministicPatchProposer(
        rules={
            "": PatchResponse(
                files_to_update=[FileRewrite(path="app.py", content=_HEALED_APP)],
                reasoning="bug-fix",
            )
        }
    )
    healer = SelfHealer(
        proposer=proposer,
        workspace_root=zero_trust_project["workspace"],
        max_attempts=2,
    )
    healer.heal(
        config_path=zero_trust_project["config"],
        lock_path=zero_trust_project["lock"],
        source_dirs=[zero_trust_project["src"]],
        wiki_dir=zero_trust_project["wiki"],
        artifacts_dir=zero_trust_project["artifacts"],
    )
    verdict = load_last_verdict(zero_trust_project["artifacts"])
    for patch in verdict.get("healing_patches") or []:
        for f in patch.get("files") or []:
            assert f["baseline_sha256"] != _EMPTY_SHA, (
                f"baseline for {f['path']!r} is the empty-string hash — "
                "path resolution fell through to b'' fallback"
            )
