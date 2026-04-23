"""Lock resolver — converts tag-based sandbox.yaml into a pinned sandbox.lock.yaml.

Flow:
  1. Load sandbox.yaml (config.py handles parsing + validation).
  2. For each image_ref (runner + sidecars):
     * If already ``repo@sha256:<digest>`` → keep as-is, no pull.
     * Else → for every requested arch, ``docker pull`` with ``--platform`` and
       extract the matching ``RepoDigest`` from ``image.attrs``.
  3. Write a YAML manifest that ``Manifest.load`` can consume.

Overrides via ``--image KEY=REF`` allow logical names in sandbox.yaml to map
to real tagged images at lock time. The KEY preserved in the lock matches
the ``image_ref`` literal from sandbox.yaml — that is what ``orchestrator``
looks up at runtime, so the two schemas must agree on keys.

Daemon-live tests live in the acceptance suite; this module is built to be
fully unit-testable against a stubbed SDK.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from devflow_sandbox.arch import Arch, detect_host_arch
from devflow_sandbox.config import SandboxConfig
from devflow_sandbox.errors import ManifestError
from devflow_sandbox.manifest import ImageRef

_PINNED_RE = re.compile(r"^(?P<repo>[^@\s]+)@(?P<digest>sha256:[0-9a-f]{64})$")


@dataclass(frozen=True, slots=True)
class ImageSource:
    """CLI ``--image KEY=REF`` override pair."""

    key: str
    reference: str


@dataclass(frozen=True, slots=True)
class ResolvedLock:
    """In-memory representation of a ``sandbox.lock.yaml``."""

    version: int = 1
    images: dict[str, dict[str, ImageRef]] = field(default_factory=dict)


def parse_image_override(raw: str) -> ImageSource:
    if "=" not in raw:
        raise ManifestError(
            f"Override inválido {raw!r}. Esperado formato KEY=REF "
            "(ex.: runner=alpine:3.19)."
        )
    key, _, ref = raw.partition("=")
    key = key.strip()
    ref = ref.strip()
    if not key or not ref:
        raise ManifestError(
            f"Override com lado vazio: {raw!r}. Ambos KEY e REF são obrigatórios."
        )
    return ImageSource(key=key, reference=ref)


def _split_tag_ref(raw: str) -> tuple[str, str]:
    """Split ``repo:tag`` → (repo, tag). ``:latest`` default when absent.

    Handles registries with a port: ``registry:5000/foo:1.2`` → ``registry:5000/foo``,
    ``1.2``. The rsplit-after-last-slash rule is the canonical Docker parse.
    """
    last_segment = raw.rsplit("/", 1)[-1]
    if ":" in last_segment:
        repo, _, tag = raw.rpartition(":")
        return repo, tag
    return raw, "latest"


def resolve_lock(
    *,
    config_path: Path,
    overrides: Iterable[ImageSource],
    arches: Iterable[Arch],
    sdk: Any,
) -> ResolvedLock:
    """Resolve every image_ref in ``config_path`` into per-arch ``ImageRef``.

    ``sdk`` is a docker-py client; tests pass a stub to avoid a daemon round-trip.
    """
    cfg = SandboxConfig.load(config_path)
    arch_list = list(arches)
    if not arch_list:
        raise ManifestError("É necessário ao menos uma arquitetura para resolver.")
    overrides_by_key = {o.key: o.reference for o in overrides}

    logical_keys = _collect_logical_keys(cfg)
    images: dict[str, dict[str, ImageRef]] = {}
    for key in logical_keys:
        source_ref = overrides_by_key.get(key, key)
        images[key] = _resolve_single(source_ref, arch_list, sdk)
    return ResolvedLock(version=1, images=images)


def _collect_logical_keys(cfg: SandboxConfig) -> list[str]:
    """Preserve insertion order (runner first, then sidecars) for deterministic output."""
    keys = [cfg.runner.image_ref]
    for s in cfg.sidecars:
        if s.image_ref not in keys:
            keys.append(s.image_ref)
    return keys


def _resolve_single(
    source_ref: str, arches: list[Arch], sdk: Any
) -> dict[str, ImageRef]:
    """Return ``{arch_name: ImageRef}`` for a single logical image."""
    pinned = _PINNED_RE.match(source_ref)
    if pinned:
        repo = pinned.group("repo")
        digest = pinned.group("digest")
        pinned_ref = ImageRef(repository=repo, digest=digest)
        return {arch.name: pinned_ref for arch in arches}

    repo, tag = _split_tag_ref(source_ref)
    resolved: dict[str, ImageRef] = {}
    for arch in arches:
        image = sdk.images.pull(
            repository=repo, tag=tag, platform=arch.docker_platform
        )
        digest = _extract_digest(image, repo, arch)
        resolved[arch.name] = ImageRef(repository=repo, digest=digest)
    return resolved


def _extract_digest(image: Any, repo: str, arch: Arch) -> str:
    repo_digests = image.attrs.get("RepoDigests") or []
    for rd in repo_digests:
        if rd.startswith(f"{repo}@"):
            _, _, digest = rd.partition("@")
            if digest.startswith("sha256:"):
                return str(digest)
    raise ManifestError(
        f"Daemon não retornou digest compatível para {repo!r} em "
        f"{arch.docker_platform}. RepoDigests: {repo_digests!r}."
    )


def write_lock_yaml(resolved: ResolvedLock, path: Path) -> None:
    """Serialize ResolvedLock to YAML in a format ``Manifest.load`` accepts."""
    images_out: dict[str, dict[str, str]] = {}
    for key, arch_map in resolved.images.items():
        images_out[key] = {arch_name: ref.full for arch_name, ref in arch_map.items()}
    body = {
        "version": resolved.version,
        "images": images_out,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(body, sort_keys=False), encoding="utf-8")


def resolve_and_write(
    *,
    config_path: Path,
    lock_path: Path,
    overrides: Iterable[ImageSource] = (),
    arches: Iterable[Arch] | None = None,
    sdk: Any | None = None,
) -> ResolvedLock:
    """Top-level convenience: resolve then write. Used by the CLI."""
    from devflow_sandbox.docker_client import DockerClient

    effective_arches = list(arches) if arches is not None else [detect_host_arch()]
    if sdk is None:
        sdk = DockerClient.from_env().sdk
    resolved = resolve_lock(
        config_path=config_path,
        overrides=list(overrides),
        arches=effective_arches,
        sdk=sdk,
    )
    write_lock_yaml(resolved, lock_path)
    return resolved
