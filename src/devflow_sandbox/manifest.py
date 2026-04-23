"""Parser do sandbox.lock.yaml — imutabilidade inspirada em Nix.

Regra dura: nenhuma tag mutável (`:latest`, `:3.12`, etc). Toda referência
é ``repository@sha256:<64 hex>``. O parser rejeita qualquer formato diferente
para que o lock não possa silenciosamente virar mutável.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from devflow_sandbox.arch import Arch
from devflow_sandbox.errors import ManifestError

_SUPPORTED_SCHEMA_VERSION = 1
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_REFERENCE_RE = re.compile(r"^(?P<repo>[^@\s]+)@(?P<digest>[^\s]+)$")


@dataclass(frozen=True, slots=True)
class ImageRef:
    """Referência de imagem pinada por digest (nunca por tag)."""

    repository: str
    digest: str

    @classmethod
    def parse(cls, raw: str) -> ImageRef:
        if "@" not in raw:
            raise ManifestError(
                f"Referência sem digest: {raw!r}. "
                "Esperado formato 'repository@sha256:<64 hex>'."
            )
        m = _REFERENCE_RE.match(raw)
        if m is None:
            raise ManifestError(f"Formato de referência inválido: {raw!r}")
        repository = m.group("repo")
        digest = m.group("digest")
        if not digest.startswith("sha256:"):
            raise ManifestError(
                f"Apenas digests sha256 são aceitos, recebido: {digest!r}"
            )
        if not _DIGEST_RE.match(digest):
            raise ManifestError(
                f"Digest sha256 inválido: {digest!r}. "
                "Esperado 'sha256:' seguido de 64 caracteres hex."
            )
        return cls(repository=repository, digest=digest)

    @property
    def full(self) -> str:
        return f"{self.repository}@{self.digest}"


@dataclass(frozen=True, slots=True)
class Manifest:
    """Manifesto resolvido: imagens pinadas por nome lógico -> arch -> ImageRef."""

    version: int
    images: dict[str, dict[str, ImageRef]]

    @classmethod
    def load(cls, path: Path) -> Manifest:
        if not path.exists():
            raise ManifestError(f"Arquivo de lock não encontrado: {path}")
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            raise ManifestError(f"YAML inválido em {path}: {e}") from e
        return cls._from_dict(raw)

    @classmethod
    def _from_dict(cls, raw: Any) -> Manifest:
        if not isinstance(raw, dict):
            raise ManifestError("Lock file deve ter um mapping no nível raiz.")
        version = raw.get("version")
        if version is None:
            raise ManifestError("Campo obrigatório 'version' ausente no lock.")
        if version != _SUPPORTED_SCHEMA_VERSION:
            raise ManifestError(
                f"Schema version não suportada: {version!r}. "
                f"Esperado: {_SUPPORTED_SCHEMA_VERSION}."
            )
        images_raw = raw.get("images") or {}
        if not isinstance(images_raw, dict):
            raise ManifestError("Campo 'images' deve ser um mapping.")
        images: dict[str, dict[str, ImageRef]] = {}
        for image_key, arch_map in images_raw.items():
            if not isinstance(arch_map, dict):
                raise ManifestError(
                    f"Esperado mapping arch -> reference para {image_key!r}."
                )
            images[image_key] = {
                arch_name: ImageRef.parse(ref_str)
                for arch_name, ref_str in arch_map.items()
            }
        return cls(version=version, images=images)

    def resolve(self, image_key: str, arch: Arch) -> ImageRef:
        """Resolve (image_key, arch) -> ImageRef, levantando ManifestError se faltar."""
        if image_key not in self.images:
            raise ManifestError(
                f"Imagem {image_key!r} não encontrada no lock. "
                f"Disponíveis: {sorted(self.images)}"
            )
        arch_map = self.images[image_key]
        if arch.name not in arch_map:
            raise ManifestError(
                f"Imagem {image_key!r} não tem digest para arch {arch.name!r}. "
                f"Disponíveis: {sorted(arch_map)}"
            )
        return arch_map[arch.name]
