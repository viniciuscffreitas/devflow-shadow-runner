"""Smoke test for ``python -m devflow_sandbox``.

The devflow bridge (``hooks/shadow_runner.py``) depends on the ``python -m``
invocation form as its last-resort fallback when ``devflow_sandbox`` is not
on PATH. Losing ``__main__.py`` silently broke this fallback once — guard
against regression with a subprocess-level smoke test.
"""
from __future__ import annotations

import subprocess
import sys


class TestPackageMainEntrypoint:
    def test_python_dash_m_prints_version(self):
        """``python -m devflow_sandbox --version`` must exit 0 and emit the
        package version — the shape the bridge relies on."""
        result = subprocess.run(
            [sys.executable, "-m", "devflow_sandbox", "--version"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, (
            f"python -m devflow_sandbox must exit 0. "
            f"stdout={result.stdout!r} stderr={result.stderr!r}"
        )
        assert "devflow_sandbox" in result.stdout

    def test_python_dash_m_help_does_not_crash(self):
        """Same fallback path, but for ``--help`` — sanity-check Typer wiring."""
        result = subprocess.run(
            [sys.executable, "-m", "devflow_sandbox", "--help"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0
        assert "test" in result.stdout  # 'test' subcommand listed
