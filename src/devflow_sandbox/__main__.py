"""Package entry point — enables ``python -m devflow_sandbox``.

The bridge in devflow (``hooks/shadow_runner.py``) falls back to this form
when no ``devflow_sandbox`` script is on PATH.
"""
from devflow_sandbox.cli import app

if __name__ == "__main__":
    app()
