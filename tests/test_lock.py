"""Tests for the M4 lock resolver — resolves tags to pinned digests.

Two input shapes supported:
  * Inline ref: ``image_ref: alpine:3.19`` in sandbox.yaml → pulled as-is.
  * Logical name + override: ``image_ref: runner`` + CLI ``--image runner=alpine:3.19``.

Already-pinned refs (``repo@sha256:...``) are kept as-is without a pull.

Unit tests stub the docker SDK. Daemon-live flow is exercised by the
acceptance suite; here we validate the resolver logic in isolation.
"""
from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from devflow_sandbox.arch import Arch
from devflow_sandbox.errors import ManifestError
from devflow_sandbox.lock import (
    ImageSource,
    parse_image_override,
    resolve_lock,
    write_lock_yaml,
)


class _FakeImage:
    def __init__(self, repo_digests: list[str]):
        self.attrs = {"RepoDigests": repo_digests}


class _FakeImages:
    def __init__(self, mapping: dict[tuple[str, str, str], _FakeImage]):
        self._mapping = mapping
        self.calls: list[tuple[str, str, str]] = []

    def pull(self, *, repository: str, tag: str, platform: str) -> _FakeImage:
        self.calls.append((repository, tag, platform))
        key = (repository, tag, platform)
        if key not in self._mapping:
            raise KeyError(f"no fake image for {key!r}")
        return self._mapping[key]


class _FakeSdk:
    def __init__(self, images: _FakeImages):
        self.images = images


_ARM = Arch(name="arm64", docker_platform="linux/arm64")
_AMD = Arch(name="x86_64", docker_platform="linux/amd64")
_DIGEST_A = "sha256:" + "a" * 64
_DIGEST_B = "sha256:" + "b" * 64


class TestParseImageOverride:
    def test_parses_key_equals_ref(self):
        src = parse_image_override("runner=alpine:3.19")
        assert src.key == "runner"
        assert src.reference == "alpine:3.19"

    def test_rejects_missing_equals(self):
        with pytest.raises(ManifestError, match="KEY=REF"):
            parse_image_override("runner alpine:3.19")

    def test_rejects_empty_sides(self):
        with pytest.raises(ManifestError):
            parse_image_override("=alpine:3.19")
        with pytest.raises(ManifestError):
            parse_image_override("runner=")


class TestResolveLockPullsTagsForEveryArch:
    def test_inline_tag_pulled_per_arch(self, tmp_path: Path):
        config = tmp_path / "sandbox.yaml"
        config.write_text(
            textwrap.dedent(
                """
                runner:
                  image_ref: alpine:3.19
                  command: ["true"]
                """
            ).strip()
            + "\n",
            encoding="utf-8",
        )
        sdk = _FakeSdk(
            _FakeImages(
                {
                    ("alpine", "3.19", "linux/arm64"): _FakeImage(
                        [f"alpine@{_DIGEST_A}"]
                    ),
                    ("alpine", "3.19", "linux/amd64"): _FakeImage(
                        [f"alpine@{_DIGEST_B}"]
                    ),
                }
            )
        )

        resolved = resolve_lock(
            config_path=config,
            overrides=[],
            arches=[_ARM, _AMD],
            sdk=sdk,
        )

        assert resolved.version == 1
        assert set(resolved.images) == {"alpine:3.19"}
        arch_map = resolved.images["alpine:3.19"]
        assert arch_map["arm64"].full == f"alpine@{_DIGEST_A}"
        assert arch_map["x86_64"].full == f"alpine@{_DIGEST_B}"

    def test_override_maps_logical_name_to_real_ref(self, tmp_path: Path):
        config = tmp_path / "sandbox.yaml"
        config.write_text(
            textwrap.dedent(
                """
                runner:
                  image_ref: runner
                  command: ["true"]
                """
            ).strip()
            + "\n",
            encoding="utf-8",
        )
        sdk = _FakeSdk(
            _FakeImages(
                {
                    ("alpine", "3.19", "linux/arm64"): _FakeImage(
                        [f"alpine@{_DIGEST_A}"]
                    ),
                }
            )
        )

        resolved = resolve_lock(
            config_path=config,
            overrides=[ImageSource(key="runner", reference="alpine:3.19")],
            arches=[_ARM],
            sdk=sdk,
        )

        # The logical key from sandbox.yaml wins — orchestrator looks up by it.
        assert set(resolved.images) == {"runner"}
        assert resolved.images["runner"]["arm64"].full == f"alpine@{_DIGEST_A}"

    def test_already_pinned_ref_skips_pull(self, tmp_path: Path):
        config = tmp_path / "sandbox.yaml"
        config.write_text(
            textwrap.dedent(
                f"""
                runner:
                  image_ref: alpine@{_DIGEST_A}
                  command: ["true"]
                """
            ).strip()
            + "\n",
            encoding="utf-8",
        )
        fake_images = _FakeImages({})
        sdk = _FakeSdk(fake_images)

        resolved = resolve_lock(
            config_path=config,
            overrides=[],
            arches=[_ARM, _AMD],
            sdk=sdk,
        )

        # Already-pinned refs must NOT trigger a pull. The digest is copied
        # verbatim to every arch in the lock (caller's responsibility if they
        # want arch-specific digests — they should pass tags to be resolved).
        assert fake_images.calls == []
        assert resolved.images[f"alpine@{_DIGEST_A}"]["arm64"].digest == _DIGEST_A
        assert resolved.images[f"alpine@{_DIGEST_A}"]["x86_64"].digest == _DIGEST_A

    def test_digest_mismatch_raises(self, tmp_path: Path):
        """Daemon returned RepoDigests without the requested repo — treat as
        corrupted local cache and bail instead of silently writing garbage."""
        config = tmp_path / "sandbox.yaml"
        config.write_text(
            textwrap.dedent(
                """
                runner:
                  image_ref: alpine:3.19
                  command: ["true"]
                """
            ).strip()
            + "\n",
            encoding="utf-8",
        )
        sdk = _FakeSdk(
            _FakeImages(
                {
                    ("alpine", "3.19", "linux/arm64"): _FakeImage(
                        ["wrong_repo@" + _DIGEST_A]
                    ),
                }
            )
        )

        with pytest.raises(ManifestError, match="digest"):
            resolve_lock(
                config_path=config,
                overrides=[],
                arches=[_ARM],
                sdk=sdk,
            )

    def test_sidecars_resolved_alongside_runner(self, tmp_path: Path):
        config = tmp_path / "sandbox.yaml"
        config.write_text(
            textwrap.dedent(
                """
                runner:
                  image_ref: alpine:3.19
                  command: ["true"]
                sidecars:
                  - name: db
                    image_ref: postgres:16
                """
            ).strip()
            + "\n",
            encoding="utf-8",
        )
        sdk = _FakeSdk(
            _FakeImages(
                {
                    ("alpine", "3.19", "linux/arm64"): _FakeImage(
                        [f"alpine@{_DIGEST_A}"]
                    ),
                    ("postgres", "16", "linux/arm64"): _FakeImage(
                        [f"postgres@{_DIGEST_B}"]
                    ),
                }
            )
        )

        resolved = resolve_lock(
            config_path=config,
            overrides=[],
            arches=[_ARM],
            sdk=sdk,
        )

        assert set(resolved.images) == {"alpine:3.19", "postgres:16"}


class TestWriteLockYaml:
    def test_roundtrip_via_manifest_load(self, tmp_path: Path):
        """Output must be consumable by ``Manifest.load`` — the resolver and
        the consumer share the same schema contract."""
        config = tmp_path / "sandbox.yaml"
        config.write_text(
            textwrap.dedent(
                """
                runner:
                  image_ref: alpine:3.19
                  command: ["true"]
                """
            ).strip()
            + "\n",
            encoding="utf-8",
        )
        sdk = _FakeSdk(
            _FakeImages(
                {
                    ("alpine", "3.19", "linux/arm64"): _FakeImage(
                        [f"alpine@{_DIGEST_A}"]
                    ),
                }
            )
        )
        resolved = resolve_lock(
            config_path=config, overrides=[], arches=[_ARM], sdk=sdk
        )
        lock_path = tmp_path / "sandbox.lock.yaml"
        write_lock_yaml(resolved, lock_path)

        from devflow_sandbox.manifest import Manifest

        loaded = Manifest.load(lock_path)
        assert loaded.version == 1
        got = loaded.resolve("alpine:3.19", _ARM)
        assert got.full == f"alpine@{_DIGEST_A}"
