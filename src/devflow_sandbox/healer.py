"""Self-healing loop para o Shadow Runner.

Estratégia **Workspace Copy**: patches experimentais nunca tocam arquivos
originais. Uma cópia (config + lock + sources) é materializada em diretório
temporário. O healer aplica patches a essa cópia e re-executa o orchestrator
apontando para ela.

Arquitetura:
- PatchProposer: protocolo callable (HealContext) -> PatchResponse | None
- SelfHealer: loop de até N tentativas (default 3)
- WorkspaceCopy: isolamento dos arquivos

Separation of concerns:
- Proposer decide **o que** mudar (política, pode ser determinístico ou LLM)
- Healer decide **quando** parar (sucesso, sem patch disponível, ou max atingido)
- Orchestrator roda o ciclo de vida (sem saber do healing)
"""

from __future__ import annotations

import difflib
import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from devflow_sandbox.lifecycle import Verdict
from devflow_sandbox.memory import ResolutionRecord, SandboxMemory
from devflow_sandbox.orchestrator import HealContext, Orchestrator
from devflow_sandbox.workspace import FileRewrite, WorkspaceCopy


@dataclass(frozen=True, slots=True)
class PatchResponse:
    """Resposta do PatchProposer — arquivos a reescrever + raciocínio."""

    files_to_update: list[FileRewrite]
    reasoning: str


class PatchProposer(Protocol):
    """Callable que propõe um patch dado um HealContext.

    Retorna ``None`` quando não sabe como consertar (healer para o loop).
    """

    def __call__(self, context: HealContext) -> PatchResponse | None: ...


@dataclass(slots=True)
class DeterministicPatchProposer:
    """Proposer determinístico — útil para testes + fallback off-line.

    Rules: dict de substring (no stderr) -> PatchResponse. Primeira regra
    cuja chave é encontrada no stderr ganha. Insertion order preservada
    (Python 3.7+).
    """

    rules: dict[str, PatchResponse]

    def __call__(self, context: HealContext) -> PatchResponse | None:
        for needle, patch in self.rules.items():
            if needle in context.stderr_tail or needle in context.stdout_tail:
                return patch
        return None


@dataclass(slots=True)
class HealResult:
    """Resultado do loop de cura."""

    final_verdict: Verdict
    healed: bool
    attempts: int
    patches_applied: int

    def merge_into(self, base: Verdict) -> Verdict:
        """Copia campos do final_verdict + healed + attempts para ``base``."""
        merged = self.final_verdict
        merged.healed = self.healed
        merged.heal_attempts = self.attempts
        return merged


OrchestratorFactory = Callable[..., Any]


@dataclass(slots=True)
class SelfHealer:
    """Loop Observe -> Diagnose -> Plan -> Act até N tentativas."""

    proposer: PatchProposer
    workspace_root: Path
    max_attempts: int = 3
    orchestrator_factory: OrchestratorFactory = Orchestrator.from_paths

    def heal(
        self,
        *,
        config_path: Path,
        lock_path: Path,
        source_dirs: list[Path],
        wiki_dir: Path,
        artifacts_dir: Path,
    ) -> HealResult:
        """Executa loop de cura. Retorna HealResult com verdict final.

        Contrato:
        1. Primeira tentativa (attempt=1) é o run inicial, sem patch prévio.
        2. Se primeira passa: ``healed=False`` (não precisou), ``attempts=1``.
        3. Se falha, materializa workspace e entra no loop:
           - Proposer recebe HealContext, retorna patch ou None
           - None -> para, healed=False
           - Patch -> aplica no workspace, re-run, incrementa attempts
        4. Limite ``max_attempts`` alcançado: healed=False, verdict é o último.
        """
        memory = SandboxMemory(root=wiki_dir)
        memory.ensure_initialized()

        workspace = WorkspaceCopy(
            root=self.workspace_root,
            original_config=config_path,
            original_lock=lock_path,
            original_sources=source_dirs,
        )

        try:
            # Attempt 1: roda contra workspace (materializa antes para manter
            # consistência entre attempts)
            workspace.materialize()

            last_verdict = self._run_attempt(
                workspace=workspace,
                wiki_dir=wiki_dir,
                artifacts_dir=artifacts_dir,
            )
            if last_verdict.result == "pass":
                _finalize_verdict(
                    verdict=last_verdict,
                    healed=False,
                    heal_attempts=0,
                    patches=[],
                    artifacts_dir=artifacts_dir,
                )
                return HealResult(
                    final_verdict=last_verdict,
                    healed=False,
                    attempts=1,
                    patches_applied=0,
                )

            # Loop de cura
            patches_applied = 0
            attempts = 1
            patch_entries: list[dict[str, Any]] = []
            for heal_i in range(2, self.max_attempts + 1):
                ctx = HealContext(
                    snapshot_hash=last_verdict.snapshot_hash,
                    arch=last_verdict.arch,
                    exit_code=last_verdict.exit_code,
                    stderr_tail=last_verdict.run_stderr_tail,
                    stdout_tail=last_verdict.run_stdout_tail,
                    attempt=heal_i,
                    memory_index=memory.consult(),
                )
                patch = self.proposer(ctx)
                if patch is None:
                    break
                workspace.apply_file_rewrites(patch.files_to_update)
                patches_applied += 1
                attempts = heal_i
                patch_entries.append(
                    _persist_patch(
                        patch=patch,
                        attempt=heal_i,
                        artifacts_dir=artifacts_dir,
                        source_dirs=source_dirs,
                    )
                )
                last_verdict = self._run_attempt(
                    workspace=workspace,
                    wiki_dir=wiki_dir,
                    artifacts_dir=artifacts_dir,
                )
                if last_verdict.result == "pass":
                    memory.record_resolution(
                        ResolutionRecord(
                            snapshot_hash=last_verdict.snapshot_hash,
                            arch=last_verdict.arch,
                            attempt=heal_i,
                            patch_summary=patch.reasoning,
                            timestamp=last_verdict.finished_at or "",
                        )
                    )
                    # Auto-curadoria: promove padrão ao index.md
                    # (idempotente, não duplica se já existir)
                    memory.promote_pattern(
                        failure_signature=_extract_signature(ctx.stderr_tail),
                        resolution_summary=patch.reasoning,
                    )
                    _finalize_verdict(
                        verdict=last_verdict,
                        healed=True,
                        heal_attempts=heal_i,
                        patches=patch_entries,
                        artifacts_dir=artifacts_dir,
                    )
                    return HealResult(
                        final_verdict=last_verdict,
                        healed=True,
                        attempts=heal_i,
                        patches_applied=patches_applied,
                    )

            _finalize_verdict(
                verdict=last_verdict,
                healed=False,
                heal_attempts=attempts,
                patches=patch_entries,
                artifacts_dir=artifacts_dir,
            )
            return HealResult(
                final_verdict=last_verdict,
                healed=False,
                attempts=attempts,
                patches_applied=patches_applied,
            )
        finally:
            workspace.cleanup()

    def _run_attempt(
        self,
        *,
        workspace: WorkspaceCopy,
        wiki_dir: Path,
        artifacts_dir: Path,
    ) -> Verdict:
        orc = self.orchestrator_factory(
            config_path=workspace.config_path,
            lock_path=workspace.lock_path,
            source_dirs=workspace.source_paths,
            wiki_dir=wiki_dir,
            artifacts_dir=artifacts_dir,
        )
        with orc:
            orc.snapshot()
            orc.provision()
            orc.run(verify_hermetic=False)
            v: Verdict = orc.verdict()
            return v


def _finalize_verdict(
    *,
    verdict: Verdict,
    healed: bool,
    heal_attempts: int,
    patches: list[dict[str, Any]],
    artifacts_dir: Path,
) -> None:
    """Stamp heal outcome on the Verdict and persist to disk.

    Orchestrator writes verdict.json during each attempt, so the on-disk
    copy is stale by the time the heal loop finishes. Re-write here so
    consumers see healed / heal_attempts / healing_patches reflected.
    """
    verdict.healed = healed
    verdict.heal_attempts = heal_attempts
    verdict.healing_patches = list(patches)
    verdict.write(artifacts_dir / "verdict.json")


def _persist_patch(
    *,
    patch: PatchResponse,
    attempt: int,
    artifacts_dir: Path,
    source_dirs: list[Path],
) -> dict[str, Any]:
    """Serialize an applied patch to ``<artifacts>/patches/attempt-<n>/``.

    Layout:
        attempt-<n>/diff.patch         concatenated unified diff (all files)
        attempt-<n>/summary.md         reasoning + file list
        attempt-<n>/files/<relpath>    rewritten file content (bytes verbatim)

    Returns a dict entry suitable for ``Verdict.healing_patches``. Path fields
    are stored as strings relative to ``artifacts_dir`` for portability.
    """
    base = artifacts_dir / "patches" / f"attempt-{attempt}"
    files_root = base / "files"
    files_root.mkdir(parents=True, exist_ok=True)

    diff_chunks: list[str] = []
    files_out: list[dict[str, Any]] = []
    for rewrite in patch.files_to_update:
        rel = Path(rewrite.path)
        parts = rel.parts
        if not parts:
            continue
        first, *rest = parts
        original_bytes = b""
        original_path: Path | None = None
        src_dir = next((s for s in source_dirs if s.name == first), None)
        if src_dir is not None and rest:
            original_path = src_dir.joinpath(*rest)
        elif src_dir is None and source_dirs:
            original_path = source_dirs[0].joinpath(*parts)
        if original_path is not None and original_path.is_file():
            original_bytes = original_path.read_bytes()
        original_text = original_bytes.decode("utf-8", errors="replace")
        new_text = rewrite.content
        diff_lines = difflib.unified_diff(
            original_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{rewrite.path}",
            tofile=f"b/{rewrite.path}",
        )
        diff_chunks.append("".join(diff_lines))
        target = files_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(new_text.encode("utf-8"))

        files_out.append({
            "path": rewrite.path,
            "stored_relpath": str(target.relative_to(artifacts_dir)),
            "baseline_sha256": hashlib.sha256(original_bytes).hexdigest(),
        })

    diff_path = base / "diff.patch"
    diff_path.write_text("".join(diff_chunks), encoding="utf-8")

    summary_lines = [
        f"# Heal attempt {attempt}",
        "",
        "## Reasoning",
        patch.reasoning or "(no reasoning provided)",
        "",
        "## Files changed",
    ]
    for rewrite in patch.files_to_update:
        summary_lines.append(f"- `{rewrite.path}`")
    summary_path = base / "summary.md"
    summary_path.write_text("\n".join(summary_lines) + "\n", encoding="utf-8")

    return {
        "attempt": attempt,
        "diff_path": str(diff_path.relative_to(artifacts_dir)),
        "summary_path": str(summary_path.relative_to(artifacts_dir)),
        "reasoning": patch.reasoning,
        "file_count": len(patch.files_to_update),
        "files": files_out,
    }


def _extract_signature(stderr: str) -> str:
    """Extrai assinatura condensada do stderr para usar como chave no index.

    Primeira linha não-vazia, truncada a 120 chars. Deliberadamente simples —
    padrões sutis são detectados pelo search_similar_failures (substring),
    não pela signature.
    """
    for line in stderr.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:120]
    return "(stderr vazio)"
