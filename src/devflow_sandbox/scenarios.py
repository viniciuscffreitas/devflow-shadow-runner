"""Scenario Proliferation — gera variações de stress sobre SandboxConfig.

Cada generator recebe o SandboxConfig base e retorna uma lista de Scenario
(name + config mutado + descrição). O ScenarioRunner executa cada cenário
via Orchestrator e agrega ScenarioOutcome.

Generators atuais (todos genéricos, não domain-specific):
- TimeoutStressGenerator: reduz timeout agressivamente
- LargeInputGenerator: injeta env var com string gigante
- SQLiFuzzer: injeta payloads clássicos de SQL injection

Generators consomem SandboxConfig (imutável) e retornam versões modificadas
via dataclasses.replace. Não mutam o original.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from devflow_sandbox.config import SandboxConfig
from devflow_sandbox.lifecycle import Verdict


@dataclass(frozen=True, slots=True)
class Scenario:
    """Uma variação de teste com nome + config + descrição humana."""

    name: str
    config: SandboxConfig
    description: str


@dataclass(frozen=True, slots=True)
class ScenarioOutcome:
    """Resultado de executar um Scenario."""

    scenario_name: str
    verdict: Verdict
    survived: bool  # True se o sistema sob teste sobreviveu (pass OU fail esperado)


class ScenarioGenerator(Protocol):
    """Callable que gera lista de Scenarios a partir de um config base."""

    def generate(self, base: SandboxConfig) -> list[Scenario]: ...


def _tweak_runner(cfg: SandboxConfig, **runner_changes: object) -> SandboxConfig:
    """Retorna novo SandboxConfig com runner modificado (imutável-safe)."""
    new_runner = dataclasses.replace(cfg.runner, **runner_changes)  # type: ignore[arg-type]
    return dataclasses.replace(cfg, runner=new_runner)


def _add_env(cfg: SandboxConfig, key: str, value: str) -> SandboxConfig:
    new_env = {**cfg.runner.env, key: value}
    return _tweak_runner(cfg, env=new_env)


@dataclass(slots=True)
class TimeoutStressGenerator:
    """Gera cenários com timeout reduzido para detectar regressões de perf."""

    fractions: tuple[float, ...] = (0.25, 0.50, 0.75)

    def generate(self, base: SandboxConfig) -> list[Scenario]:
        original_timeout = base.runner.timeout_seconds
        scenarios: list[Scenario] = []
        for fraction in self.fractions:
            new_timeout = max(1, int(original_timeout * fraction))
            cfg = _tweak_runner(base, timeout_seconds=new_timeout)
            scenarios.append(
                Scenario(
                    name=f"timeout_stress_{int(fraction * 100)}pct",
                    config=cfg,
                    description=(
                        f"Timeout reduzido para {int(fraction * 100)}% do original "
                        f"({new_timeout}s em vez de {original_timeout}s). "
                        f"Detecta regressões de latência."
                    ),
                )
            )
        return scenarios


@dataclass(slots=True)
class LargeInputGenerator:
    """Gera cenários com payload gigante via env var FUZZ_LARGE_INPUT."""

    sizes_bytes: tuple[int, ...] = (1_024, 1_000_000, 10_000_000)

    def generate(self, base: SandboxConfig) -> list[Scenario]:
        scenarios: list[Scenario] = []
        for size in self.sizes_bytes:
            payload = "A" * size
            cfg = _add_env(base, "FUZZ_LARGE_INPUT", payload)
            scenarios.append(
                Scenario(
                    name=f"large_input_{size}b",
                    config=cfg,
                    description=(
                        f"FUZZ_LARGE_INPUT contém {size:,} bytes de 'A'. "
                        f"Testa buffer overflow, memory exhaustion, timeouts."
                    ),
                )
            )
        return scenarios


@dataclass(slots=True)
class SQLiFuzzer:
    """Injeta payloads clássicos de SQL injection via FUZZ_SQLI_PAYLOAD.

    O projeto sob teste é responsável por ler essa env var e incluí-la
    nos inputs que queremos fuzzar. Intencionalmente desacoplado: o
    shadow-runner não sabe quais endpoints atacar, o projeto define.
    """

    payloads: tuple[tuple[str, str, str], ...] = (
        (
            "or_1_1",
            "' OR '1'='1",
            "Bypass clássico — condição sempre verdadeira fecha quote e OR-a",
        ),
        (
            "drop_table",
            "'; DROP TABLE users; --",
            "Tentativa de destruição de tabela via segunda statement",
        ),
        (
            "union_select",
            "' UNION SELECT NULL, username, password FROM users --",
            "Extração via UNION — típico de information disclosure",
        ),
        (
            "comment_out",
            "admin' --",
            "Comenta resto da query após login — bypass de auth",
        ),
        (
            "boolean_blind",
            "' AND (SELECT COUNT(*) FROM users) > 0 --",
            "Boolean-based blind SQLi — inferência de schema",
        ),
        (
            "time_based",
            "'; SELECT pg_sleep(5) --",
            "Time-based blind SQLi — detecta vulnerabilidade por latência",
        ),
    )

    def generate(self, base: SandboxConfig) -> list[Scenario]:
        scenarios: list[Scenario] = []
        for slug, payload, desc in self.payloads:
            cfg = _add_env(base, "FUZZ_SQLI_PAYLOAD", payload)
            scenarios.append(
                Scenario(
                    name=f"sqli_{slug}",
                    config=cfg,
                    description=desc,
                )
            )
        return scenarios


def run_all_generators(
    base: SandboxConfig,
    *,
    generators: Iterable[ScenarioGenerator],
) -> list[Scenario]:
    """Invoca cada generator e concatena resultados na ordem."""
    out: list[Scenario] = []
    for gen in generators:
        out.extend(gen.generate(base))
    return out
