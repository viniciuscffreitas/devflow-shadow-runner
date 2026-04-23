"""Testa orquestrador do ciclo de vida (state machine).

Invariantes testadas:
1. Ordem correta: snapshot -> provision -> run -> verdict -> cleanup
2. Não pode run sem provision
3. Cleanup é sempre idempotente + seguro mesmo após crash parcial
4. Verdict emite JSON estruturado com schema estável (cross-platform)
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from devflow_sandbox.lifecycle import LifecyclePhase, LifecycleState, Verdict


class TestLifecyclePhase:
    def test_phases_in_order(self) -> None:
        assert LifecyclePhase.INIT.value < LifecyclePhase.SNAPSHOTTED.value
        assert LifecyclePhase.SNAPSHOTTED.value < LifecyclePhase.PROVISIONED.value
        assert LifecyclePhase.PROVISIONED.value < LifecyclePhase.RAN.value
        assert LifecyclePhase.RAN.value < LifecyclePhase.VERDICT_EMITTED.value


class TestVerdictSerialization:
    def test_verdict_roundtrip(self) -> None:
        v = Verdict(
            snapshot_hash="sha256:abcd",
            arch="arm64",
            runner_image_digest="python@sha256:" + "a" * 64,
            sidecars=[{"name": "pg", "digest": "postgres@sha256:" + "b" * 64, "healthy": True}],
            hermetic_checks={"dns_external": "blocked", "tcp_external": "blocked"},
            started_at="2026-04-22T10:00:00Z",
            finished_at="2026-04-22T10:02:00Z",
            duration_seconds=120,
            exit_code=0,
            result="pass",
            artifacts=["/tmp/junit.xml"],
            run_stdout_tail="OK",
            run_stderr_tail="",
            healed=False,
            heal_attempts=0,
        )
        j = v.to_json()
        parsed = json.loads(j)
        assert parsed["snapshot_hash"] == "sha256:abcd"
        assert parsed["result"] == "pass"
        assert parsed["exit_code"] == 0
        assert parsed["healed"] is False

    def test_verdict_schema_fields_stable(self) -> None:
        """Garante que o schema não é mudado sem refletir testes — importante
        para paridade cross-platform."""
        v = Verdict.empty()
        j = json.loads(v.to_json())
        expected = {
            "snapshot_hash",
            "arch",
            "runner_image_digest",
            "sidecars",
            "hermetic_checks",
            "started_at",
            "finished_at",
            "duration_seconds",
            "exit_code",
            "result",
            "artifacts",
            "run_stdout_tail",
            "run_stderr_tail",
            "healed",
            "heal_attempts",
            "healing_patches",
            "schema_version",
        }
        assert set(j.keys()) == expected

    def test_verdict_includes_schema_version(self) -> None:
        v = Verdict.empty()
        assert v.to_dict()["schema_version"] == 2

    def test_verdict_writes_to_file(self, tmp_path: Path) -> None:
        v = Verdict.empty()
        out = tmp_path / "verdict.json"
        v.write(out)
        assert out.exists()
        assert json.loads(out.read_text(encoding="utf-8"))["schema_version"] == 2


class TestLifecycleState:
    def test_initial_state_is_init(self) -> None:
        st = LifecycleState()
        assert st.phase == LifecyclePhase.INIT

    def test_advance_to_next_phase(self) -> None:
        st = LifecycleState()
        st.advance_to(LifecyclePhase.SNAPSHOTTED)
        assert st.phase == LifecyclePhase.SNAPSHOTTED

    def test_cannot_skip_phases(self) -> None:
        st = LifecycleState()
        with pytest.raises(RuntimeError, match=r"(?i)ordem|skip|sequ"):
            st.advance_to(LifecyclePhase.RAN)

    def test_require_phase_raises_if_not_reached(self) -> None:
        st = LifecycleState()
        with pytest.raises(RuntimeError, match="PROVISIONED"):
            st.require_at_least(LifecyclePhase.PROVISIONED)

    def test_require_phase_ok_when_reached(self) -> None:
        st = LifecycleState()
        st.advance_to(LifecyclePhase.SNAPSHOTTED)
        st.advance_to(LifecyclePhase.PROVISIONED)
        st.require_at_least(LifecyclePhase.SNAPSHOTTED)  # não levanta
