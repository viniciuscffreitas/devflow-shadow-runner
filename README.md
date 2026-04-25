<div align="center">

# Shadow Runner V3

**Your code doesn't touch your Mac. It heals in the dark.**

*Hermetic Docker sandbox + self-healing loop for [devflow](https://github.com/viniciuscffreitas/devflow). Snapshot → provision → run → verdict → heal. One atomic CLI call.*

[![Python](https://img.shields.io/badge/python-3.12+-blue.svg)](https://python.org)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Hermetic](https://img.shields.io/badge/runtime-hermetic-purple.svg)](#hermeticity)
[![Shadow V3](https://img.shields.io/badge/engine-V3-orange.svg)](#)

</div>

---

## L1 — Why a separate runner

You ran the test suite locally. It passed. CI ran the same suite. It failed. Different libc, different Flutter cache, different timezone, different file permissions, different network. The work was right; the environment lied.

Now multiply that by an agent that proposes patches you didn't write and runs them on your machine.

**Shadow V3 takes the agent off your laptop.**

---

## L2 — Three guarantees

| # | Guarantee | How |
|---|-----------|-----|
| 1 | **Hermeticity** | Docker. Pinned image digest. `network_mode: internal`. Bind mounts read-only. Anti-leak probe per run. |
| 2 | **Reproducibility** | `sandbox.lock.yaml` pins `arm64`/`x86_64` digests. Two machines, same bytes. |
| 3 | **Self-healing** | On failure, `ClaudeProposer` proposes patches in a workspace copy — never the real source. Up to N attempts. |

---

## L3 — Core concepts

### Hermeticity

The runner enforces:

- **Pinned digest**: `sandbox.lock.yaml` resolves `image_ref` → SHA256 per arch. No `:latest`. No drift.
- **Bind mounts read-only**: source is mounted RO; only `artifacts_dir` is writable.
- **Network isolation**: `network_mode: internal` blocks egress by default. `--verify-hermetic` runs a probe to assert no leak.
- **Non-root user**: container runs as `1000:1000`.
- **Single Dockerfile per stack**: [`Dockerfile.flutter`](Dockerfile.flutter) ships Flutter SDK pre-bootstrapped + warm pub cache + licenses pre-accepted.

### Reproducibility

```yaml
# sandbox.lock.yaml
version: 1
images:
  runner:
    arm64:  ghcr.io/viniciuscffreitas/devflow-shadow-runner@sha256:dc69a3a...
    x86_64: ghcr.io/viniciuscffreitas/devflow-shadow-runner@sha256:dc69a3a...
```

### Self-healing — `ClaudeProposer`

```
run → FAIL → WorkspaceCopy materialized → ClaudeProposer (claude -p subprocess)
                                            ↓
                                     PatchResponse {files_to_update, reasoning}
                                            ↓
                                     workspace patched (NOT real source)
                                            ↓
                                     re-run → PASS? promote artifact / FAIL? next attempt
```

Separation of concerns:
- **Proposer** decides *what* to change (any callable matching the protocol — deterministic or LLM).
- **Healer** decides *when* to stop (success / no patch / max attempts).
- **Orchestrator** runs the lifecycle (no knowledge of healing).

Safety: absolute paths and `..` traversal are filtered from proposer output before write. Empty `PatchResponse` after filtering → `None`. Any exception in the proposer → `None`. The healer continues or gives up gracefully.

---

## L4 — Schema + commands

### `sandbox.yaml` — what to run

```yaml
runner:
  image_ref: runner             # logical name resolved via sandbox.lock.yaml
  command:
    - pytest
    - -q
    - --tb=short
    - tests/
  workdir: /app
  user: "1000:1000"
  timeout_seconds: 900
  env:
    PYTHONDONTWRITEBYTECODE: "1"
    PYTHONUNBUFFERED: "1"

mounts:
  - host: .
    container: /app
    readonly: true

artifacts_dir: ./sandbox-output
network_mode: internal          # internal | bridge — internal blocks egress
```

### CLI

```bash
# one-shot test (no healing) — atomic snapshot → provision → run → verdict → cleanup
devflow_sandbox test \
  --config   sandbox.yaml \
  --lock     sandbox.lock.yaml \
  --source   . \
  --wiki     docs/wiki \
  --artifacts ./sandbox-output

# heal mode — run, on FAIL invoke ClaudeProposer up to N attempts
devflow_sandbox test --heal \
  --config sandbox.yaml --lock sandbox.lock.yaml \
  --source . --wiki docs/wiki --artifacts ./sandbox-output

# heal + auto-promote — write proposed patches back to real source if drift guard passes
devflow_sandbox test --heal --auto-promote ...

# apply the last accepted heal (drift-guarded)
devflow_sandbox apply-last-heal --artifacts ./sandbox-output

# smoke test (no Docker)
devflow_sandbox info
```

`exit code = runner exit code` so CI decides pass/fail. Full verdict in `{artifacts}/verdict.json`:

```json
{
  "session_id": "...",
  "timestamp": "...",
  "verdict": "pass",
  "healed": true,
  "heal_attempts": 2,
  "healing_patches": ["--- a/...\n+++ b/...\n@@..."]
}
```

---

## L5 — Quickstart

**Prereqs:** Python 3.12+, Docker daemon running, optional `claude` CLI on PATH for self-heal.

```bash
git clone https://github.com/viniciuscffreitas/devflow-shadow-runner.git
cd devflow-shadow-runner
uv sync --all-extras
devflow_sandbox info
```

### Wire to devflow

devflow's `shadow_runner` hook dispatches automatically on HIGH-risk tasks. Once both are installed, no extra config — failures write a `shadow_error` signal that the next `post_task_judge` invocation reads as a forced-fail reason.

For manual dispatch from any IDE: call `apply_devflow_governance` over MCP. Shadow starts in background; the agent never blocks.

### Drift guard

`apply-last-heal` refuses to write if the real source has changed since the heal was produced (sha256 baseline mismatch). Patches stale → exit non-zero, no overwrite.

---

## Architecture

```
src/devflow_sandbox/
  cli.py                  # typer entrypoint: test / info / apply-last-heal
  orchestrator.py         # snapshot → provision → run → verdict → cleanup
  lifecycle.py            # Verdict, run states
  healer.py               # SelfHealer: PatchProposer protocol + N-attempt loop
  claude_proposer.py      # ClaudeSubprocessProposer: claude -p over stdin/stdout
  workspace.py            # WorkspaceCopy + FileRewrite + path safety filter
  apply_heal.py           # load_last_verdict + drift guard
  auto_promote.py         # promote workspace patches to real source
  docker_client.py        # docker SDK wrapper
  lock.py                 # sandbox.lock.yaml resolver
  arch.py                 # host arch detection (arm64 / x86_64)
  network.py              # network_mode enforcement
  snapshot.py             # source snapshot helpers
  manifest.py             # config + lock parsing
  memory.py               # SandboxMemory: ResolutionRecord persistence
  config.py               # sandbox.yaml schema
  scenarios.py            # scaffold / dogfood scenarios
  errors.py               # SandboxError hierarchy
```

---

## Tests

```bash
uv run pytest                              # full suite
uv run pytest -m "not docker"              # skip Docker-required tests
uv run pytest -m "not claude_cli"          # skip claude CLI tests
uv run pytest tests/test_acceptance_*      # E2E "broken patient" scenarios
```

Markers `docker` and `claude_cli` auto-skip when the dependency is missing.

---

## License

MIT.

<div align="center">

*Run untrusted code in the dark. Promote what works.*

</div>
