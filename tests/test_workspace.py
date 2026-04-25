"""Testa WorkspaceCopy — árvore temporária para self-healing.

O workspace é uma cópia completa de (config, lock, source_dirs) em um
diretório temporário. O Orchestrator roda a partir dele; o healer aplica
patches AO WORKSPACE, nunca aos arquivos originais do usuário.

Invariantes críticas:
1. Após materialize(), workspace contém config + lock + copia 1:1 das sources
2. Arquivos originais do usuário NUNCA são modificados
3. Patches só podem tocar arquivos dentro do workspace (segurança: rejeitar '..')
4. apply_file_rewrites cria diretórios pai ausentes
5. Cleanup remove o workspace inteiro
"""

from __future__ import annotations

from pathlib import Path

import pytest

from devflow_sandbox.errors import SandboxError
from devflow_sandbox.workspace import FileRewrite, WorkspaceCopy


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    (tmp_path / "sandbox.yaml").write_text("runner:\n  image_ref: r\n", encoding="utf-8")
    (tmp_path / "sandbox.lock.yaml").write_text(
        "version: 1\nimages: {}\n", encoding="utf-8"
    )
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("VALUE = 0\n", encoding="utf-8")
    nested = src / "pkg"
    nested.mkdir()
    (nested / "b.py").write_text("x = 1\n", encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "t.py").write_text("assert True\n", encoding="utf-8")
    return tmp_path


class TestMaterialize:
    def test_copies_config_and_lock(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src", project_dir / "tests"],
        )
        ws.materialize()
        assert (ws.root / "sandbox.yaml").read_text(encoding="utf-8") == (
            project_dir / "sandbox.yaml"
        ).read_text(encoding="utf-8")
        assert (ws.root / "sandbox.lock.yaml").exists()

    def test_copies_sources_preserving_structure(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src", project_dir / "tests"],
        )
        ws.materialize()
        assert (ws.root / "src" / "a.py").read_text(encoding="utf-8") == "VALUE = 0\n"
        assert (ws.root / "src" / "pkg" / "b.py").exists()
        assert (ws.root / "tests" / "t.py").exists()

    def test_original_files_untouched_after_materialize(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
            flatten_single_source=False,
        )
        ws.materialize()
        # Mutate workspace copy
        (ws.root / "src" / "a.py").write_text("MUTATED", encoding="utf-8")
        # Original inviolado
        assert (project_dir / "src" / "a.py").read_text(encoding="utf-8") == "VALUE = 0\n"

    def test_workspace_paths_relative_to_root(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
            flatten_single_source=False,
        )
        ws.materialize()
        assert ws.config_path == ws.root / "sandbox.yaml"
        assert ws.lock_path == ws.root / "sandbox.lock.yaml"
        assert ws.source_paths == [ws.root / "src"]


class TestApplyFileRewrites:
    def test_applies_single_rewrite(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
            flatten_single_source=False,
        )
        ws.materialize()
        ws.apply_file_rewrites(
            [FileRewrite(path="src/a.py", content="VALUE = 42\n")]
        )
        assert (ws.root / "src" / "a.py").read_text(encoding="utf-8") == "VALUE = 42\n"

    def test_applies_multiple_rewrites(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
            flatten_single_source=False,
        )
        ws.materialize()
        ws.apply_file_rewrites(
            [
                FileRewrite(path="src/a.py", content="A\n"),
                FileRewrite(path="src/pkg/b.py", content="B\n"),
            ]
        )
        assert (ws.root / "src" / "a.py").read_text(encoding="utf-8") == "A\n"
        assert (ws.root / "src" / "pkg" / "b.py").read_text(encoding="utf-8") == "B\n"

    def test_creates_parent_directories_for_new_file(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
            flatten_single_source=False,
        )
        ws.materialize()
        ws.apply_file_rewrites(
            [FileRewrite(path="src/new/deep/file.py", content="NEW\n")]
        )
        assert (ws.root / "src" / "new" / "deep" / "file.py").read_text(
            encoding="utf-8"
        ) == "NEW\n"

    def test_rejects_parent_directory_escape(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
            flatten_single_source=False,
        )
        ws.materialize()
        with pytest.raises(SandboxError, match=r"(?i)fora|escape|\.\."):
            ws.apply_file_rewrites(
                [FileRewrite(path="../outside.py", content="EVIL\n")]
            )

    def test_rejects_absolute_path(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
            flatten_single_source=False,
        )
        ws.materialize()
        with pytest.raises(SandboxError, match=r"(?i)absolut"):
            ws.apply_file_rewrites(
                [FileRewrite(path="/etc/passwd", content="X\n")]
            )

    def test_rejects_rewrite_before_materialize(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
            flatten_single_source=False,
        )
        with pytest.raises(SandboxError, match=r"(?i)materialize"):
            ws.apply_file_rewrites(
                [FileRewrite(path="src/a.py", content="X\n")]
            )


class TestCleanup:
    def test_cleanup_removes_workspace(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
        )
        ws.materialize()
        assert ws.root.exists()
        ws.cleanup()
        assert not ws.root.exists()

    def test_cleanup_is_idempotent(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
        )
        ws.materialize()
        ws.cleanup()
        ws.cleanup()  # não deve levantar


class TestContextManager:
    def test_context_manager_materializes_and_cleans_up(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws_root = tmp_path / "ws"
        with WorkspaceCopy(
            root=ws_root,
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
            flatten_single_source=False,
        ) as ws:
            assert ws.root.exists()
            assert (ws.root / "src" / "a.py").exists()
        assert not ws_root.exists()


class TestFlattenSingleSource:
    """Since 2026-04-24 the default single-source layout is flat: contents of
    the user's source directory land directly at workspace root. Makes
    ``sandbox.yaml`` authored for the repo's real layout (``command:
    hooks/tests``, ``mounts.host: '.'``) work 1:1 inside the bunker.
    """

    def test_single_source_flat_by_default(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
        )
        ws.materialize()
        # contents of src land at root — no `src/` subdir
        assert (ws.root / "a.py").read_text(encoding="utf-8") == "VALUE = 0\n"
        assert (ws.root / "pkg" / "b.py").exists()
        assert not (ws.root / "src").exists()

    def test_single_source_source_paths_points_at_root(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
        )
        ws.materialize()
        assert ws.source_paths == [ws.root]

    def test_single_source_legacy_namespaced_when_flag_disabled(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
            flatten_single_source=False,
        )
        ws.materialize()
        assert (ws.root / "src" / "a.py").exists()
        assert ws.source_paths == [ws.root / "src"]

    def test_multi_source_stays_namespaced_regardless_of_flag(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        # flatten_single_source=True but two sources → named subdirs preserved.
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src", project_dir / "tests"],
        )
        ws.materialize()
        assert (ws.root / "src" / "a.py").exists()
        assert (ws.root / "tests" / "t.py").exists()
        assert ws.source_paths == [ws.root / "src", ws.root / "tests"]

    def test_flat_rewrites_use_repo_relative_paths(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
        )
        ws.materialize()
        ws.apply_file_rewrites([FileRewrite(path="a.py", content="VALUE = 9\n")])
        assert (ws.root / "a.py").read_text(encoding="utf-8") == "VALUE = 9\n"

    def test_flat_does_not_copy_lock_into_source_tree(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        # sandbox.yaml/lock stay at workspace root (not duplicated into flat tree).
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
        )
        ws.materialize()
        assert (ws.root / "sandbox.yaml").exists()
        assert (ws.root / "sandbox.lock.yaml").exists()

    def test_workspace_nested_in_source_does_not_recurse(
        self, project_dir: Path
    ) -> None:
        # Regression: devflow-init places the workspace at
        # ``<project>/.devflow/artifacts/workspace``. Materialize must not copy
        # the workspace into itself (previously ate the disk in seconds).
        nested_root = project_dir / ".devflow" / "artifacts" / "workspace"
        ws = WorkspaceCopy(
            root=nested_root,
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir],
        )
        ws.materialize()
        assert (nested_root / "sandbox.yaml").exists()
        assert (nested_root / "src" / "a.py").exists()
        # The ``.devflow`` parent is copied, but the workspace directory itself
        # is pruned so the tree does not contain itself.
        inner = nested_root / ".devflow" / "artifacts" / "workspace"
        assert not inner.exists(), "workspace was copied into itself"


class TestResolveRewritePathHeuristics:
    """Regressions for the proposer-path resolver.

    The Claude proposer often emits ``<source_basename>/<rel>`` even when
    the workspace is flat (single-source flattened to root). Without the
    strip-prefix + rglob heuristic, the rewrite would land at the synthetic
    path and fail to fix the real file. These tests pin the heuristic in
    place for both flat and nested layouts.
    """

    def test_flat_strips_synthetic_source_prefix(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
        )
        ws.materialize()
        # Proposer emits "src/a.py" but workspace is flat → real path is "a.py".
        ws.apply_file_rewrites(
            [FileRewrite(path="src/a.py", content="VALUE = 99\n")]
        )
        assert (ws.root / "a.py").read_text(encoding="utf-8") == "VALUE = 99\n"
        assert not (ws.root / "src").exists()

    def test_flat_rglob_fallback_matches_basename(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
        )
        ws.materialize()
        # Proposer emits "wrong/path/b.py" — basename matches pkg/b.py via rglob.
        ws.apply_file_rewrites(
            [FileRewrite(path="wrong/path/b.py", content="x = 99\n")]
        )
        assert (ws.root / "pkg" / "b.py").read_text(encoding="utf-8") == "x = 99\n"

    def test_flat_literal_path_matches_when_exact(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
        )
        ws.materialize()
        # Literal path resolves directly — heuristic is a no-op when file exists.
        ws.apply_file_rewrites([FileRewrite(path="a.py", content="V = 7\n")])
        assert (ws.root / "a.py").read_text(encoding="utf-8") == "V = 7\n"

    def test_flat_unknown_path_creates_literal(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
        )
        ws.materialize()
        # New file with no basename match: heuristic falls through to literal.
        ws.apply_file_rewrites(
            [FileRewrite(path="brand_new_module.py", content="NEW\n")]
        )
        assert (
            ws.root / "brand_new_module.py"
        ).read_text(encoding="utf-8") == "NEW\n"

    def test_nested_layout_keeps_literal_semantics(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        # flatten_single_source=False → heuristic must NOT strip the prefix,
        # because "src/a.py" really is the right path under the namespaced layout.
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src"],
            flatten_single_source=False,
        )
        ws.materialize()
        ws.apply_file_rewrites(
            [FileRewrite(path="src/a.py", content="VALUE = 5\n")]
        )
        assert (ws.root / "src" / "a.py").read_text(encoding="utf-8") == "VALUE = 5\n"
        assert not (ws.root / "a.py").exists()

    def test_multi_source_layout_stays_literal(
        self, project_dir: Path, tmp_path: Path
    ) -> None:
        # Two sources → namespaced regardless of flag. Heuristic must
        # preserve "src/a.py" as the real target.
        ws = WorkspaceCopy(
            root=tmp_path / "ws",
            original_config=project_dir / "sandbox.yaml",
            original_lock=project_dir / "sandbox.lock.yaml",
            original_sources=[project_dir / "src", project_dir / "tests"],
        )
        ws.materialize()
        ws.apply_file_rewrites(
            [
                FileRewrite(path="src/a.py", content="A2\n"),
                FileRewrite(path="tests/t.py", content="T2\n"),
            ]
        )
        assert (ws.root / "src" / "a.py").read_text(encoding="utf-8") == "A2\n"
        assert (ws.root / "tests" / "t.py").read_text(encoding="utf-8") == "T2\n"
