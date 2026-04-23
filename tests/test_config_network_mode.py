"""Testa network_mode em SandboxConfig.

Trade-off explícito: 'internal' (padrão) bloqueia rede externa; 'bridge'
permite. Usar 'bridge' é aceitar que dependências são resolvidas em runtime
(uv sync, pip install, npm install), o que quebra reprodutibilidade pura
mas é necessário até que imagens custom com deps pinadas sejam geradas.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from devflow_sandbox.config import SandboxConfig
from devflow_sandbox.errors import ManifestError


def _write(tmp_path: Path, content: str) -> Path:
    p = tmp_path / "sandbox.yaml"
    p.write_text(content, encoding="utf-8")
    return p


class TestNetworkMode:
    def test_defaults_to_internal(self, tmp_path: Path) -> None:
        p = _write(tmp_path, "runner:\n  image_ref: r\n  command: [pytest]\n")
        cfg = SandboxConfig.load(p)
        assert cfg.network_mode == "internal"

    def test_accepts_bridge(self, tmp_path: Path) -> None:
        p = _write(
            tmp_path,
            "runner:\n  image_ref: r\n  command: [pytest]\nnetwork_mode: bridge\n",
        )
        cfg = SandboxConfig.load(p)
        assert cfg.network_mode == "bridge"

    def test_rejects_unknown_mode(self, tmp_path: Path) -> None:
        p = _write(
            tmp_path,
            "runner:\n  image_ref: r\n  command: [pytest]\nnetwork_mode: chaos\n",
        )
        with pytest.raises(ManifestError, match=r"(?i)network_mode"):
            SandboxConfig.load(p)
