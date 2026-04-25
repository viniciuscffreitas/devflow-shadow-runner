"""Behavioral tests for ``devflow_sandbox.scaffold``.

Covers stack detection precedence and the side effects of writing
``sandbox.yaml`` + ``Dockerfile.shadow``:

  * uv.lock + pyproject.toml → uv multi-stage Dockerfile + uv-bootstrap yaml.
  * requirements.txt → pip-target multi-stage Dockerfile.
  * pyproject.toml or *.py only → bare pytest bootstrap, no Dockerfile.
  * package.json → node stub, no Dockerfile.
  * pubspec.yaml / fallback → generic stub, no Dockerfile.
  * Existing ``Dockerfile.shadow`` is never overwritten — advisory note instead.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from devflow_sandbox import scaffold as sc


def _touch(p: Path, body: str = "") -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")


def test_uv_lock_picks_uv_plan(tmp_path: Path) -> None:
    _touch(tmp_path / "uv.lock", "")
    _touch(tmp_path / "pyproject.toml", "[project]\nname='x'\n")
    plan = sc.detect_stack(tmp_path)
    assert plan.dockerfile is not None
    assert "uv sync --frozen" in plan.dockerfile
    assert "uv sync --frozen" in plan.yaml
    assert plan.image_default == "python:3.11-slim"


def test_requirements_picks_multistage_dockerfile(tmp_path: Path) -> None:
    _touch(tmp_path / "requirements.txt", "pytest\n")
    plan = sc.detect_stack(tmp_path)
    assert plan.dockerfile is not None
    assert "COPY requirements.txt" in plan.dockerfile
    assert "-r requirements.txt" in plan.yaml
    assert plan.notes  # advisory present


def test_pyproject_only_uses_bare_bootstrap(tmp_path: Path) -> None:
    _touch(tmp_path / "pyproject.toml", "[project]\nname='x'\n")
    plan = sc.detect_stack(tmp_path)
    assert plan.dockerfile is None
    assert "pip install" in plan.yaml
    assert "uv sync" not in plan.yaml
    assert "-r requirements.txt" not in plan.yaml


def test_loose_python_files_use_bare_bootstrap(tmp_path: Path) -> None:
    _touch(tmp_path / "main.py", "print(1)\n")
    plan = sc.detect_stack(tmp_path)
    assert plan.dockerfile is None
    assert "pytest" in plan.yaml


def test_node_project_picks_node_image(tmp_path: Path) -> None:
    _touch(tmp_path / "package.json", "{}")
    plan = sc.detect_stack(tmp_path)
    assert plan.dockerfile is None
    assert plan.image_default == "node:20-alpine"
    assert "npm" in plan.yaml


def test_pubspec_falls_back_to_generic(tmp_path: Path) -> None:
    _touch(tmp_path / "pubspec.yaml", "name: x\n")
    plan = sc.detect_stack(tmp_path)
    assert plan.dockerfile is None
    assert plan.image_default == "alpine:3.19"


def test_unknown_stack_uses_generic(tmp_path: Path) -> None:
    plan = sc.detect_stack(tmp_path)
    assert plan.dockerfile is None
    assert "configure your test command" in plan.yaml


def test_scaffold_writes_yaml_and_dockerfile(tmp_path: Path) -> None:
    _touch(tmp_path / "requirements.txt", "pytest\n")
    config = tmp_path / "sandbox.yaml"
    written, image, notes = sc.scaffold_sandbox_yaml(config)
    assert written == config
    assert config.is_file()
    df = tmp_path / "Dockerfile.shadow"
    assert df.is_file()
    assert "COPY requirements.txt" in df.read_text(encoding="utf-8")
    assert image == "python:3.11-slim"
    assert any("Dockerfile.shadow scaffolded" in n for n in notes)


def test_scaffold_preserves_existing_dockerfile(tmp_path: Path) -> None:
    _touch(tmp_path / "requirements.txt", "pytest\n")
    df = tmp_path / "Dockerfile.shadow"
    df.write_text("# user-edited\n", encoding="utf-8")
    config = tmp_path / "sandbox.yaml"
    _, _, notes = sc.scaffold_sandbox_yaml(config)
    assert df.read_text(encoding="utf-8") == "# user-edited\n"
    assert any("already present" in n for n in notes)


def test_scaffold_creates_parent_dir(tmp_path: Path) -> None:
    config = tmp_path / "nested" / "sandbox.yaml"
    written, _, _ = sc.scaffold_sandbox_yaml(config)
    assert written.is_file()


def test_scaffold_generic_stack_emits_no_dockerfile(tmp_path: Path) -> None:
    config = tmp_path / "sandbox.yaml"
    _, image, notes = sc.scaffold_sandbox_yaml(config)
    assert not (tmp_path / "Dockerfile.shadow").exists()
    assert image == "alpine:3.19"
    assert notes == ()


def test_plan_is_frozen_dataclass() -> None:
    plan = sc.ScaffoldPlan(yaml="x", image_default="y")
    with pytest.raises(AttributeError):
        plan.image_default = "z"  # type: ignore[misc]
