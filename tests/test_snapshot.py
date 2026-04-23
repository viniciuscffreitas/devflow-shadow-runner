"""Testa snapshot hashing — determinismo entre hosts.

Invariantes críticas:
1. Mesmo conteúdo + mesma config -> mesmo hash (idempotente)
2. Alteração em QUALQUER arquivo fonte muda o hash
3. Alteração na config OU lock muda o hash
4. Ordem de arquivos no filesystem não importa (sort determinístico)
5. Arquivos em .git, __pycache__, .pytest_cache são excluídos
6. Line endings CRLF vs LF produzem mesmo hash (Windows/Mac paridade)
"""

from pathlib import Path

import pytest

from devflow_sandbox.errors import SandboxError
from devflow_sandbox.snapshot import compute_snapshot_hash


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    (tmp_path / "sandbox.yaml").write_text("runner:\n  image_ref: r\n", encoding="utf-8")
    (tmp_path / "sandbox.lock.yaml").write_text("version: 1\nimages: {}\n", encoding="utf-8")
    src = tmp_path / "src"
    src.mkdir()
    (src / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text("def test_x(): pass\n", encoding="utf-8")
    return tmp_path


class TestSnapshotHashShape:
    def test_returns_sha256_string(self, project_dir: Path) -> None:
        h = compute_snapshot_hash(
            config=project_dir / "sandbox.yaml",
            lock=project_dir / "sandbox.lock.yaml",
            source_dirs=[project_dir / "src", project_dir / "tests"],
        )
        assert h.startswith("sha256:")
        assert len(h) == len("sha256:") + 64


class TestDeterminism:
    def test_same_input_same_hash(self, project_dir: Path) -> None:
        h1 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src", project_dir / "tests"],
        )
        h2 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src", project_dir / "tests"],
        )
        assert h1 == h2

    def test_source_change_changes_hash(self, project_dir: Path) -> None:
        h1 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src"],
        )
        (project_dir / "src" / "app.py").write_text("print('changed')\n", encoding="utf-8")
        h2 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src"],
        )
        assert h1 != h2

    def test_config_change_changes_hash(self, project_dir: Path) -> None:
        h1 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src"],
        )
        (project_dir / "sandbox.yaml").write_text(
            "runner:\n  image_ref: different\n", encoding="utf-8"
        )
        h2 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src"],
        )
        assert h1 != h2

    def test_lock_change_changes_hash(self, project_dir: Path) -> None:
        h1 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src"],
        )
        (project_dir / "sandbox.lock.yaml").write_text(
            "version: 1\nimages:\n  x: {}\n", encoding="utf-8"
        )
        h2 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src"],
        )
        assert h1 != h2


class TestExclusions:
    def test_git_dir_ignored(self, project_dir: Path) -> None:
        h1 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src"],
        )
        git = project_dir / "src" / ".git"
        git.mkdir()
        (git / "HEAD").write_text("ref: refs/heads/main", encoding="utf-8")
        h2 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src"],
        )
        assert h1 == h2

    def test_pycache_ignored(self, project_dir: Path) -> None:
        h1 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src"],
        )
        pc = project_dir / "src" / "__pycache__"
        pc.mkdir()
        (pc / "x.pyc").write_bytes(b"\x00\x01\x02")
        h2 = compute_snapshot_hash(
            project_dir / "sandbox.yaml",
            project_dir / "sandbox.lock.yaml",
            [project_dir / "src"],
        )
        assert h1 == h2


class TestLineEndingsNormalization:
    """CRLF (Windows) e LF (Mac/Linux) devem produzir mesmo hash."""

    def test_crlf_vs_lf_same_hash(self, tmp_path: Path) -> None:
        cfg_lf = tmp_path / "cfg_lf" / "sandbox.yaml"
        cfg_crlf = tmp_path / "cfg_crlf" / "sandbox.yaml"
        lock_lf = tmp_path / "cfg_lf" / "sandbox.lock.yaml"
        lock_crlf = tmp_path / "cfg_crlf" / "sandbox.lock.yaml"
        src_lf = tmp_path / "cfg_lf" / "src"
        src_crlf = tmp_path / "cfg_crlf" / "src"
        for p in (cfg_lf.parent, cfg_crlf.parent, src_lf, src_crlf):
            p.mkdir(parents=True, exist_ok=True)
        cfg_lf.write_bytes(b"runner:\n  image_ref: r\n")
        cfg_crlf.write_bytes(b"runner:\r\n  image_ref: r\r\n")
        lock_lf.write_bytes(b"version: 1\nimages: {}\n")
        lock_crlf.write_bytes(b"version: 1\r\nimages: {}\r\n")
        (src_lf / "a.py").write_bytes(b"print('hi')\n")
        (src_crlf / "a.py").write_bytes(b"print('hi')\r\n")

        h_lf = compute_snapshot_hash(cfg_lf, lock_lf, [src_lf])
        h_crlf = compute_snapshot_hash(cfg_crlf, lock_crlf, [src_crlf])
        assert h_lf == h_crlf


class TestErrors:
    def test_missing_config_raises(self, tmp_path: Path) -> None:
        with pytest.raises(SandboxError, match="não encontrado"):
            compute_snapshot_hash(
                tmp_path / "nope.yaml", tmp_path / "nope.lock", [tmp_path]
            )
