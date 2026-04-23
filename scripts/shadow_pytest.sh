#!/usr/bin/env bash
# Shadow-sandbox entrypoint. Resolves deps from pyproject, then runs pytest.
# Used by SHADOW_TEST_CMD in scripts/shadow_run.sh (devflow repo).
set -euo pipefail
uv sync --all-extras --quiet
exec uv run pytest -x -q
