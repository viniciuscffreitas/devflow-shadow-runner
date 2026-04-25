"""Workspace temporário para self-healing.

Princípio: patches experimentais NUNCA tocam arquivos originais do usuário.
O WorkspaceCopy cria uma cópia independente (config + lock + sources) em
diretório temporário, onde o healer pode experimentar livremente.

Se o usuário usar git, isso evita polluição do working tree com patches
falhos. Se não usar, evita destruição acidental.

Segurança: ``apply_file_rewrites`` rejeita paths com ``..`` ou absolutos
para prevenir patch injection (LLM comprometido tentando escrever em
``/etc/passwd`` é bloqueado aqui, não confiamos na boa-fé do proposer).

Layout (2026-04-24): para single-source, contents são copiados direto para
``root/*`` — garante que sandbox.yaml authored para o layout real do repo
(ex.: ``command: hooks/tests``, ``mounts.host: '.'``) funcione 1:1 dentro
do bunker. Multi-source continua namespaced (``root/<src_name>/...``).
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

from devflow_sandbox.errors import SandboxError


@dataclass(frozen=True, slots=True)
class FileRewrite:
    """Instrução atômica: sobrescrever ``path`` com ``content``.

    ``path`` é relativo à raiz do workspace. Paths absolutos ou com ``..``
    são rejeitados em apply.
    """

    path: str
    content: str


@dataclass(slots=True)
class WorkspaceCopy:
    """Árvore temporária com config + lock + sources.

    Single-source (default, ``flatten_single_source=True``):
        root/
          sandbox.yaml
          sandbox.lock.yaml
          <contents-of-original_sources[0]>/...

    Multi-source OR ``flatten_single_source=False``:
        root/
          sandbox.yaml
          sandbox.lock.yaml
          <src_name>/        <- cópia namespaced de cada original_sources[i]
    """

    root: Path
    original_config: Path
    original_lock: Path
    original_sources: list[Path]
    flatten_single_source: bool = True
    _materialized: bool = field(default=False)

    @property
    def config_path(self) -> Path:
        return self.root / self.original_config.name

    @property
    def lock_path(self) -> Path:
        return self.root / self.original_lock.name

    @property
    def _is_flat(self) -> bool:
        return self.flatten_single_source and len(self.original_sources) == 1

    @property
    def source_paths(self) -> list[Path]:
        if self._is_flat:
            return [self.root]
        return [self.root / s.name for s in self.original_sources]

    def materialize(self) -> None:
        if self._materialized:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.original_config, self.config_path)
        shutil.copy2(self.original_lock, self.lock_path)
        # The workspace root frequently lives inside a source dir (e.g.
        # ``<project>/.devflow/artifacts/workspace``). Without this guard,
        # ``copytree`` happily descends into itself and fills the disk.
        root_resolved = self.root.resolve()

        def _is_self(entry: Path) -> bool:
            try:
                return entry.resolve() == root_resolved
            except OSError:
                return False

        def _ignore_self(dir_path: str, names: list[str]) -> list[str]:
            dir_resolved = Path(dir_path).resolve()
            return [n for n in names if (dir_resolved / n).resolve() == root_resolved]

        if self._is_flat:
            src = self.original_sources[0]
            for entry in src.iterdir():
                if _is_self(entry):
                    continue
                dest = self.root / entry.name
                if entry.is_dir():
                    if dest.exists():
                        shutil.rmtree(dest)
                    shutil.copytree(entry, dest, ignore=_ignore_self)
                else:
                    shutil.copy2(entry, dest)
        else:
            for src in self.original_sources:
                if _is_self(src):
                    continue
                dest = self.root / src.name
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.copytree(src, dest, ignore=_ignore_self)
        self._materialized = True

    def apply_file_rewrites(self, rewrites: list[FileRewrite]) -> None:
        if not self._materialized:
            raise SandboxError(
                "apply_file_rewrites chamado antes de materialize()."
            )
        for r in rewrites:
            target = self._resolve_rewrite_path(r.path)
            target.parent.mkdir(parents=True, exist_ok=True)
            # IMPORTANTE: escrevemos bytes crus para evitar tradução
            # automática \n -> \r\n do Python no Windows. O container
            # Linux consome o arquivo com regras POSIX, então CRLF
            # vazaria bugs sutis (ex.: 'test "$(cat x)" = "42"' vira
            # comparação com "42\r").
            target.write_bytes(r.content.encode("utf-8"))

    def _resolve_rewrite_path(self, raw: str) -> Path:
        """Resolve a proposer-emitted path to a workspace-absolute path.

        The model frequently emits ``<source_basename>/<rel>`` even when
        the workspace is flat (single source flattened to the root). When
        that synthetic prefix doesn't match an existing file, strip it
        and retry against the workspace root before falling through to
        the literal resolution. Heuristic last resort: search by basename.
        """
        candidate = _safe_resolve(self.root, raw)
        if candidate.exists() or self._is_flat is False:
            return candidate
        rel = Path(raw)
        parts = rel.parts
        if len(parts) >= 2:
            stripped = _safe_resolve(self.root, str(Path(*parts[1:])))
            if stripped.exists():
                return stripped
        for found in self.root.rglob(rel.name):
            if found.is_file():
                return found
        return candidate

    def cleanup(self) -> None:
        if self.root.exists():
            shutil.rmtree(self.root, ignore_errors=True)
        self._materialized = False

    def __enter__(self) -> WorkspaceCopy:
        self.materialize()
        return self

    def __exit__(self, *exc: object) -> None:
        self.cleanup()


def _safe_resolve(root: Path, relative: str) -> Path:
    """Resolve ``relative`` dentro de ``root``. Levanta SandboxError se escapar."""
    # Rejeita paths absolutos POSIX (/) E Windows (C:/) antes de qualquer outra coisa.
    if relative.startswith(("/", "\\")) or Path(relative).is_absolute():
        raise SandboxError(
            f"Path absoluto proibido em FileRewrite: {relative!r}"
        )
    rel = Path(relative)
    candidate = (root / rel).resolve()
    root_resolved = root.resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as e:
        raise SandboxError(
            f"Path escapa do workspace (tentativa de ..): {relative!r}"
        ) from e
    return candidate
