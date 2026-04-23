"""Hash determinístico de snapshot (config + lock + fontes).

Garantias:
1. Idempotente: mesmo input → mesmo hash.
2. Sensível: mudança em config, lock ou qualquer fonte altera o hash.
3. Cross-platform: CRLF (Windows) e LF (Mac/Linux) produzem mesmo hash.
4. Robusto: ignora lixo (.git, __pycache__, caches de teste).

O hash é a chave de cache do ``provision`` — reruns idênticos reusam
containers. Também é o identificador do snapshot no verdict.json.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from pathlib import Path

from devflow_sandbox.errors import SandboxError

_EXCLUDED_DIRS = frozenset(
    {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "node_modules"}
)


def compute_snapshot_hash(
    config: Path,
    lock: Path,
    source_dirs: Iterable[Path],
) -> str:
    """Retorna 'sha256:<64hex>' identificando (config + lock + fontes)."""
    if not config.exists():
        raise SandboxError(f"Arquivo não encontrado: {config}")
    if not lock.exists():
        raise SandboxError(f"Arquivo não encontrado: {lock}")

    h = hashlib.sha256()
    _update_with_file(h, config, label="config")
    _update_with_file(h, lock, label="lock")
    for src_dir in source_dirs:
        if not src_dir.exists():
            raise SandboxError(f"Diretório de fonte não encontrado: {src_dir}")
        for file_path in _walk_sorted(src_dir):
            rel = file_path.relative_to(src_dir).as_posix()
            h.update(f"src:{src_dir.name}:{rel}\n".encode())
            _update_with_file(h, file_path, label=None)
    return f"sha256:{h.hexdigest()}"


def _update_with_file(h: hashlib._Hash, path: Path, label: str | None) -> None:
    if label is not None:
        h.update(f"{label}:{path.name}\n".encode())
    raw = path.read_bytes()
    normalized = raw.replace(b"\r\n", b"\n")
    h.update(normalized)
    h.update(b"\n\x00\n")  # separator


def _walk_sorted(root: Path) -> list[Path]:
    """Walk determinístico — ordenado, exclui dirs tóxicos."""
    result: list[Path] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if entry.name in _EXCLUDED_DIRS:
            continue
        if entry.is_dir():
            result.extend(_walk_sorted(entry))
        elif entry.is_file():
            result.append(entry)
    return result
