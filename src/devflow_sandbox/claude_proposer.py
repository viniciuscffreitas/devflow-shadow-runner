"""ClaudeSubprocessProposer — proposer que invoca ``claude -p`` via subprocess.

Separado de healer.py porque: (a) healer.py ultrapassou 400 linhas;
(b) é uma implementação concreta do protocolo PatchProposer que não
precisa estar no mesmo módulo que o contrato + loop.

Segurança: paths absolutos e ``..`` são filtrados da resposta antes de
retornar. Não confiamos que o LLM ou sua resposta sejam bem-comportados.
PatchResponse vazio após filtragem vira ``None``.

Robustez: qualquer erro (timeout, claude crasha, JSON malformado, schema
divergente) retorna ``None`` em vez de propagar — o healer continua com
o próximo patch ou desiste graciosamente.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from devflow_sandbox.healer import PatchResponse
from devflow_sandbox.orchestrator import HealContext
from devflow_sandbox.workspace import FileRewrite


def _debug_log(stage: str, payload: str) -> None:
    """Append diagnostic to ``$DEVFLOW_HEAL_DEBUG`` when set. No-op otherwise."""
    dest = os.environ.get("DEVFLOW_HEAL_DEBUG")
    if not dest:
        return
    try:
        with open(dest, "a", encoding="utf-8") as fh:
            fh.write(f"\n===== {stage} =====\n")
            fh.write(payload)
            fh.write("\n")
    except OSError:
        pass


@dataclass(slots=True)
class ClaudeSubprocessProposer:
    """Proposer que invoca ``claude -p`` como subprocess."""

    source_dirs: list[Path]
    workspace_root: Path
    claude_binary: str = "claude"
    # Large source trees (Flutter repos hit the 512 KiB prompt cap routinely)
    # need several minutes of inference wall-clock. 120s was the cause of the
    # 2026-04-24 mom-ease heal failure (prompt 522 KB → timed out mid-response).
    timeout_seconds: int = 600

    def __call__(self, context: HealContext) -> PatchResponse | None:
        prompt = _build_prompt(context=context, source_dirs=self.source_dirs)
        # Null bytes in file content (valid UTF-8 but rare in source) confuse
        # the CLI's line-based prompt reader. Strip them from stdin — the
        # healer never needs to transmit literal NULs.
        prompt = prompt.replace("\x00", "")
        # ``claude -p -`` reads the prompt from stdin instead of argv. argv
        # rejects embedded null bytes and has a kernel-imposed size cap
        # (ARG_MAX, ~256 KiB on macOS). Flutter source trees and compile-error
        # dumps trip both limits; stdin has neither constraint.
        _debug_log("PROMPT", f"len={len(prompt)}\n{prompt[:2000]}\n...\n{prompt[-1000:]}")
        try:
            result = subprocess.run(
                [self.claude_binary, "-p", "-"],
                input=prompt,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            _debug_log("TIMEOUT", f"after {self.timeout_seconds}s: {exc}")
            return None
        except (FileNotFoundError, OSError) as exc:
            _debug_log("SPAWN_FAIL", f"{type(exc).__name__}: {exc}")
            return None

        _debug_log(
            "SUBPROCESS_RESULT",
            f"rc={result.returncode}\n---stdout---\n{result.stdout}\n---stderr---\n{result.stderr}",
        )

        if result.returncode != 0:
            return None

        parsed = _extract_json_object(result.stdout)
        if parsed is None:
            _debug_log("JSON_PARSE_FAIL", result.stdout[:4000])
            return None
        patch = _parse_and_filter_patch(parsed)
        if patch is None:
            _debug_log("PATCH_FILTER_FAIL", json.dumps(parsed)[:4000])
        return patch


_PROMPT_TEMPLATE = """Você é um agente de self-healing de testes em sandbox hermético.

Uma execução falhou. Abaixo está o contexto. Proponha patches que consertem o \
teste aplicando mudanças MÍNIMAS e precisas.

## Contexto da falha
- snapshot_hash: {snapshot_hash}
- arch: {arch}
- exit_code: {exit_code}
- attempt: {attempt}

## stderr
```
{stderr}
```

## stdout
```
{stdout}
```

## Memória do sandbox (wiki/index.md)
```
{memory}
```

## Arquivos fonte atuais
{files_block}

## Instruções de output

Responda EXCLUSIVAMENTE com um objeto JSON válido com este schema:

```json
{{
  "files_to_update": [
    {{"path": "caminho/relativo.py", "content": "conteúdo completo do arquivo"}}
  ],
  "reasoning": "explicação curta do que foi alterado e por quê"
}}
```

Regras:
- ``path`` é RELATIVO à raiz do workspace (ex.: "src/value.txt"). Nunca absoluto, nunca com ``..``.
- ``content`` é o conteúdo COMPLETO do arquivo após o patch (não diff, não fragmento).
- Reescreva apenas os arquivos necessários para consertar a falha.
- Sem texto fora do JSON.
"""


_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)


def _build_prompt(*, context: HealContext, source_dirs: list[Path]) -> str:
    referenced = _extract_referenced_paths(
        context.stderr_tail + "\n" + context.stdout_tail,
    )
    files_block = _render_files_block(source_dirs, referenced=referenced)
    return _PROMPT_TEMPLATE.format(
        snapshot_hash=context.snapshot_hash,
        arch=context.arch,
        exit_code=context.exit_code,
        attempt=context.attempt,
        stderr=context.stderr_tail[-4000:],
        stdout=context.stdout_tail[-2000:],
        memory=context.memory_index[-4000:],
        files_block=files_block,
    )


# Matches common compile-error path forms:
#   packages/me_core/lib/.../file.dart:96:17
#   /app/test/unit/foo_test.dart:12:3
#   lib/src/widget.dart line 63
# The leading segment may or may not have /app/ (sandbox mount) — strip it.
_PATH_REF_RE = re.compile(
    r"(?:/app/)?((?:[\w./-]+)\.(?:dart|py|ts|tsx|js|jsx|go|rs))(?::\d+)?",
)


def _extract_referenced_paths(log: str) -> set[str]:
    """Pull file paths cited in compile/test errors. Empty set → render full tree."""
    hits: set[str] = set()
    for match in _PATH_REF_RE.finditer(log):
        raw = match.group(1)
        if ".." in raw or raw.startswith("/"):
            continue
        hits.add(raw.lstrip("./"))
    return hits


# Directories that explode the prompt without helping the model: build outputs,
# vendored deps, local caches. Kept as path segments so we match at any depth.
_EXCLUDED_DIR_SEGMENTS = frozenset({
    ".git",
    ".dart_tool",
    "build",
    "node_modules",
    ".pub-cache",
    "dist",
    "coverage",
    ".next",
    ".venv",
    "__pycache__",
    ".devflow",
})

_MAX_FILE_BYTES = 64 * 1024
_MAX_BLOCK_BYTES = 512 * 1024


def _render_files_block(
    source_dirs: list[Path],
    *,
    referenced: set[str] | None = None,
) -> str:
    """Render source block. When ``referenced`` is non-empty, only include files
    whose relative path matches (keeps Flutter prompts well under the cap +
    focuses the model on the files the compiler complained about).
    """
    chunks: list[str] = []
    total = 0
    for src_dir in source_dirs:
        if not src_dir.exists():
            continue
        if src_dir.is_file():
            chunks.append(_render_single_file(src_dir, src_dir.name))
            continue
        for p in sorted(src_dir.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(src_dir).as_posix()
            if any(seg in _EXCLUDED_DIR_SEGMENTS for seg in rel.split("/")):
                continue
            if referenced and not any(rel.endswith(r) or r.endswith(rel) for r in referenced):
                continue
            try:
                if p.stat().st_size > _MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            label = f"{src_dir.name}/{rel}"
            rendered = _render_single_file(p, label)
            total += len(rendered)
            if total > _MAX_BLOCK_BYTES:
                chunks.append("_(remaining files truncated — prompt budget)_\n")
                return "\n".join(chunks)
            chunks.append(rendered)
    return "\n".join(chunks) if chunks else "_(nenhum arquivo fonte)_"


def _render_single_file(path: Path, label: str) -> str:
    try:
        body = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return f"### {label}\n_(binary or unreadable, omitted)_\n"
    return f"### {label}\n```\n{body}\n```\n"


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    """Tenta parsear JSON do output. Estratégias em ordem:

    1. Todo o stdout é JSON puro
    2. JSON dentro de code fence ```json ... ```
    3. Primeiro bloco balanceado { ... } encontrado
    """
    try:
        return json.loads(raw)  # type: ignore[no-any-return]
    except json.JSONDecodeError:
        pass

    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    if fence:
        try:
            return json.loads(fence.group(1))  # type: ignore[no-any-return]
        except json.JSONDecodeError:
            pass

    match = _JSON_BLOCK_RE.search(raw)
    if match:
        try:
            return json.loads(match.group(0))  # type: ignore[no-any-return]
        except json.JSONDecodeError:
            pass
    return None


def _parse_and_filter_patch(parsed: dict[str, Any]) -> PatchResponse | None:
    files_raw = parsed.get("files_to_update")
    reasoning = parsed.get("reasoning", "")
    if not isinstance(files_raw, list):
        return None
    safe_files: list[FileRewrite] = []
    for item in files_raw:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        content = item.get("content")
        if not isinstance(path, str) or not isinstance(content, str):
            continue
        if _is_unsafe_path(path):
            continue
        safe_files.append(FileRewrite(path=path, content=content))
    if not safe_files:
        return None
    return PatchResponse(files_to_update=safe_files, reasoning=str(reasoning))


def _is_unsafe_path(path: str) -> bool:
    if path.startswith(("/", "\\")):
        return True
    if Path(path).is_absolute():
        return True
    normalized = path.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p]
    return any(p == ".." for p in parts)
