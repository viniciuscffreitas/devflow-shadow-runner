"""Testa parser do sandbox.lock.yaml.

O lock file é o coração da imutabilidade: digests SHA256 pinados por imagem
e por arquitetura. Se o parser aceita tags mutáveis (:latest, :3.12) ou
digests malformados, toda a garantia de reprodutibilidade cai.
"""

from pathlib import Path

import pytest

from devflow_sandbox.arch import Arch
from devflow_sandbox.errors import ManifestError
from devflow_sandbox.manifest import ImageRef, Manifest

_ARM64 = Arch(name="arm64", docker_platform="linux/arm64")
_X86_64 = Arch(name="x86_64", docker_platform="linux/amd64")


def _write_yaml(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "sandbox.lock.yaml"
    p.write_text(content, encoding="utf-8")
    return p


_VALID_YAML = """\
version: 1
generated_at: 2026-04-22T10:00:00Z
images:
  runner:
    arm64:   python@sha256:c8a4ef3bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
    x86_64:  python@sha256:a1b2c3d4bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
  postgres:
    arm64:   postgres@sha256:9f8e7d6cbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
    x86_64:  postgres@sha256:1f2e3d4cbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
"""


class TestImageRefParsing:
    def test_parses_valid_digest_reference(self) -> None:
        ref = ImageRef.parse("python@sha256:c8a4ef3b" + "0" * 56)
        assert ref.repository == "python"
        assert ref.digest == "sha256:c8a4ef3b" + "0" * 56

    def test_parses_reference_with_registry_and_namespace(self) -> None:
        ref = ImageRef.parse("docker.io/library/postgres@sha256:" + "a" * 64)
        assert ref.repository == "docker.io/library/postgres"
        assert ref.digest == "sha256:" + "a" * 64

    def test_rejects_tag_reference(self) -> None:
        with pytest.raises(ManifestError, match="digest"):
            ImageRef.parse("python:3.12-slim")

    def test_rejects_latest_tag(self) -> None:
        with pytest.raises(ManifestError, match="digest"):
            ImageRef.parse("python:latest")

    def test_rejects_bare_repository(self) -> None:
        with pytest.raises(ManifestError):
            ImageRef.parse("python")

    def test_rejects_non_sha256_digest(self) -> None:
        with pytest.raises(ManifestError, match="sha256"):
            ImageRef.parse("python@md5:abcdef")

    def test_rejects_short_digest(self) -> None:
        with pytest.raises(ManifestError):
            ImageRef.parse("python@sha256:abc")

    def test_rejects_non_hex_digest(self) -> None:
        with pytest.raises(ManifestError):
            ImageRef.parse("python@sha256:" + "z" * 64)


class TestManifestLoad:
    def test_loads_valid_manifest(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, _VALID_YAML)
        m = Manifest.load(path)
        assert m.version == 1
        assert set(m.images.keys()) == {"runner", "postgres"}

    def test_resolves_image_by_arch(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, _VALID_YAML)
        m = Manifest.load(path)
        arm_ref = m.resolve("runner", _ARM64)
        x86_ref = m.resolve("runner", _X86_64)
        assert arm_ref.repository == "python"
        assert arm_ref.digest.startswith("sha256:c8a4ef3b")
        assert x86_ref.digest.startswith("sha256:a1b2c3d4")

    def test_resolve_raises_for_unknown_image_key(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, _VALID_YAML)
        m = Manifest.load(path)
        with pytest.raises(ManifestError, match="redis"):
            m.resolve("redis", _ARM64)

    def test_resolve_raises_when_arch_missing(self, tmp_path: Path) -> None:
        yaml_missing_arm = """\
version: 1
images:
  runner:
    x86_64: python@sha256:""" + "a" * 64 + "\n"
        path = _write_yaml(tmp_path, yaml_missing_arm)
        m = Manifest.load(path)
        with pytest.raises(ManifestError, match="arm64"):
            m.resolve("runner", _ARM64)

    def test_rejects_missing_version(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, "images:\n  runner:\n    arm64: python@sha256:" + "a" * 64)
        with pytest.raises(ManifestError, match="version"):
            Manifest.load(path)

    def test_rejects_unknown_version(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, "version: 99\nimages: {}\n")
        with pytest.raises(ManifestError, match="version"):
            Manifest.load(path)

    def test_rejects_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(ManifestError, match="não encontrado"):
            Manifest.load(tmp_path / "nope.yaml")

    def test_rejects_malformed_yaml(self, tmp_path: Path) -> None:
        path = _write_yaml(tmp_path, "version: 1\nimages:\n  runner:\n    arm64: [unclosed")
        with pytest.raises(ManifestError):
            Manifest.load(path)

    def test_rejects_tag_in_manifest(self, tmp_path: Path) -> None:
        bad = """\
version: 1
images:
  runner:
    arm64: python:3.12-slim
    x86_64: python:3.12-slim
"""
        path = _write_yaml(tmp_path, bad)
        with pytest.raises(ManifestError, match="digest"):
            Manifest.load(path)
