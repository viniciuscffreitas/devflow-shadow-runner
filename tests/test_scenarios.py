"""Testa ScenarioGenerator — proliferação de cenários de stress.

Arquitetura:
- Scenario = variação de SandboxConfig (env vars extra, command mutado, timeout)
- ScenarioGenerator = callable(base_config) -> list[Scenario]
- ScenarioRunner = executa N cenários e agrega ScenarioOutcome

Generators genéricos (não domain-specific):
- TimeoutStressGenerator: reduz timeout para 25/50/75% do original
- LargeInputGenerator: injeta env var com string gigante (1MB, 10MB)
- SQLiFuzzer: injeta payloads clássicos via env var TARGETED_INPUT
"""

from __future__ import annotations

from devflow_sandbox.config import RunnerConfig, SandboxConfig
from devflow_sandbox.scenarios import (
    LargeInputGenerator,
    Scenario,
    ScenarioOutcome,
    SQLiFuzzer,
    TimeoutStressGenerator,
    run_all_generators,
)


def _base_config() -> SandboxConfig:
    return SandboxConfig(
        runner=RunnerConfig(
            image_ref="runner",
            command=["pytest"],
            timeout_seconds=100,
            env={"EXISTING": "keep_me"},
        )
    )


class TestScenarioDataclass:
    def test_has_name_and_config(self) -> None:
        s = Scenario(
            name="baseline",
            config=_base_config(),
            description="unchanged",
        )
        assert s.name == "baseline"
        assert s.config.runner.command == ["pytest"]


class TestTimeoutStressGenerator:
    def test_generates_three_variants(self) -> None:
        gen = TimeoutStressGenerator()
        scenarios = gen.generate(_base_config())
        assert len(scenarios) == 3
        # Timeouts reduzidos progressivamente
        timeouts = sorted(s.config.runner.timeout_seconds for s in scenarios)
        assert timeouts == [25, 50, 75]

    def test_names_are_unique_and_descriptive(self) -> None:
        gen = TimeoutStressGenerator()
        scenarios = gen.generate(_base_config())
        names = [s.name for s in scenarios]
        assert len(set(names)) == 3
        assert all("timeout" in n.lower() for n in names)

    def test_preserves_non_timeout_fields(self) -> None:
        gen = TimeoutStressGenerator()
        scenarios = gen.generate(_base_config())
        for s in scenarios:
            assert s.config.runner.image_ref == "runner"
            assert s.config.runner.command == ["pytest"]
            assert s.config.runner.env["EXISTING"] == "keep_me"


class TestLargeInputGenerator:
    def test_generates_three_sizes(self) -> None:
        gen = LargeInputGenerator()
        scenarios = gen.generate(_base_config())
        assert len(scenarios) == 3
        for s in scenarios:
            assert "FUZZ_LARGE_INPUT" in s.config.runner.env
            assert len(s.config.runner.env["FUZZ_LARGE_INPUT"]) > 0

    def test_sizes_are_ordered_by_magnitude(self) -> None:
        gen = LargeInputGenerator()
        scenarios = gen.generate(_base_config())
        sizes = sorted(len(s.config.runner.env["FUZZ_LARGE_INPUT"]) for s in scenarios)
        # 1KB, 1MB, 10MB aproximados
        assert sizes[0] < sizes[1] < sizes[2]
        assert sizes[2] >= 10_000_000

    def test_existing_env_preserved(self) -> None:
        gen = LargeInputGenerator()
        scenarios = gen.generate(_base_config())
        for s in scenarios:
            assert s.config.runner.env["EXISTING"] == "keep_me"


class TestSQLiFuzzer:
    def test_generates_multiple_payloads(self) -> None:
        gen = SQLiFuzzer()
        scenarios = gen.generate(_base_config())
        assert len(scenarios) >= 4

    def test_payloads_include_classic_sqli(self) -> None:
        gen = SQLiFuzzer()
        scenarios = gen.generate(_base_config())
        payloads = [s.config.runner.env["FUZZ_SQLI_PAYLOAD"] for s in scenarios]
        # Deve cobrir pelo menos os vetores clássicos
        joined = " | ".join(payloads).lower()
        assert "drop table" in joined
        assert "' or '1'='1" in joined.lower() or "1' or '1" in joined
        assert "--" in joined

    def test_each_scenario_has_descriptive_name(self) -> None:
        gen = SQLiFuzzer()
        scenarios = gen.generate(_base_config())
        for s in scenarios:
            assert s.name.startswith("sqli_")
            assert len(s.description) > 0


class TestRunAllGenerators:
    def test_combines_outputs(self) -> None:
        scenarios = run_all_generators(
            _base_config(),
            generators=[TimeoutStressGenerator(), LargeInputGenerator()],
        )
        # TimeoutStress: 3, LargeInput: 3 -> 6 total
        assert len(scenarios) == 6
        names = [s.name for s in scenarios]
        assert len(set(names)) == 6  # todos únicos

    def test_empty_generators_list_returns_empty(self) -> None:
        assert run_all_generators(_base_config(), generators=[]) == []


class TestScenarioOutcome:
    def test_aggregates_pass_fail(self) -> None:
        from devflow_sandbox.lifecycle import Verdict

        v_pass = Verdict.empty()
        v_pass.result = "pass"
        v_fail = Verdict.empty()
        v_fail.result = "fail"
        o = ScenarioOutcome(
            scenario_name="t",
            verdict=v_pass,
            survived=True,
        )
        assert o.survived is True
        o2 = ScenarioOutcome(
            scenario_name="t",
            verdict=v_fail,
            survived=False,
        )
        assert o2.survived is False
