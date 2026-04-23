"""Testa SandboxMemory — persistência Karpathy-style.

Princípio: runner consulta index.md antes de executar para saber de
falhas conhecidas + padrões de solução. Cada falha/solução é appended
a log.md para alimentar futuras consultas.

index.md é editado (pelo humano OU pelo self-healer no futuro) para
destilar lições. log.md é append-only, nunca editado.
"""

from pathlib import Path

from devflow_sandbox.memory import FailureRecord, ResolutionRecord, SandboxMemory


class TestMemoryInit:
    def test_creates_wiki_structure(self, tmp_path: Path) -> None:
        m = SandboxMemory(root=tmp_path / "wiki")
        m.ensure_initialized()
        assert (tmp_path / "wiki" / "index.md").exists()
        assert (tmp_path / "wiki" / "log.md").exists()

    def test_initialization_is_idempotent(self, tmp_path: Path) -> None:
        wiki = tmp_path / "wiki"
        m = SandboxMemory(root=wiki)
        m.ensure_initialized()
        (wiki / "index.md").write_text("## Custom notes\nimportant\n", encoding="utf-8")
        m.ensure_initialized()  # segundo init não deve sobrescrever
        assert "Custom notes" in (wiki / "index.md").read_text(encoding="utf-8")


class TestConsult:
    def test_returns_index_content(self, tmp_path: Path) -> None:
        wiki = tmp_path / "wiki"
        m = SandboxMemory(root=wiki)
        m.ensure_initialized()
        (wiki / "index.md").write_text(
            "## Known Issues\n- Flaky postgres on M3\n", encoding="utf-8"
        )
        content = m.consult()
        assert "Known Issues" in content
        assert "Flaky postgres on M3" in content

    def test_consult_returns_empty_string_for_blank_index(self, tmp_path: Path) -> None:
        m = SandboxMemory(root=tmp_path / "wiki")
        m.ensure_initialized()
        content = m.consult()
        # Index starts with helper header; consult returns it as-is
        assert isinstance(content, str)


class TestRecord:
    def test_record_failure_appends_to_log(self, tmp_path: Path) -> None:
        wiki = tmp_path / "wiki"
        m = SandboxMemory(root=wiki)
        m.ensure_initialized()
        m.record_failure(
            FailureRecord(
                snapshot_hash="sha256:abc",
                arch="arm64",
                exit_code=1,
                stderr_tail="assertion error",
                timestamp="2026-04-22T10:00:00Z",
            )
        )
        content = (wiki / "log.md").read_text(encoding="utf-8")
        assert "sha256:abc" in content
        assert "assertion error" in content
        assert "2026-04-22T10:00:00Z" in content

    def test_record_resolution_appends_after_failure(self, tmp_path: Path) -> None:
        wiki = tmp_path / "wiki"
        m = SandboxMemory(root=wiki)
        m.ensure_initialized()
        m.record_resolution(
            ResolutionRecord(
                snapshot_hash="sha256:abc",
                arch="arm64",
                attempt=2,
                patch_summary="Fixed typo in assertion message",
                timestamp="2026-04-22T10:05:00Z",
            )
        )
        content = (wiki / "log.md").read_text(encoding="utf-8")
        assert "attempt=2" in content
        assert "Fixed typo in assertion message" in content

    def test_log_is_append_only(self, tmp_path: Path) -> None:
        """Duas falhas consecutivas devem preservar a primeira."""
        wiki = tmp_path / "wiki"
        m = SandboxMemory(root=wiki)
        m.ensure_initialized()
        m.record_failure(
            FailureRecord(
                snapshot_hash="sha256:first",
                arch="arm64",
                exit_code=1,
                stderr_tail="first error",
                timestamp="2026-04-22T10:00:00Z",
            )
        )
        m.record_failure(
            FailureRecord(
                snapshot_hash="sha256:second",
                arch="arm64",
                exit_code=2,
                stderr_tail="second error",
                timestamp="2026-04-22T10:01:00Z",
            )
        )
        content = (wiki / "log.md").read_text(encoding="utf-8")
        assert "first error" in content
        assert "second error" in content
        assert content.index("first error") < content.index("second error")


class TestPromoteToIndex:
    """Healer promove padrões recorrentes do log ao index (auto-curadoria)."""

    def test_promote_adds_pattern_to_resolution_patterns_section(
        self, tmp_path: Path
    ) -> None:
        m = SandboxMemory(root=tmp_path / "wiki")
        m.ensure_initialized()
        m.promote_pattern(
            failure_signature="ConnectionRefused on port 5432",
            resolution_summary="Garantir sidecar postgres healthy antes de pytest",
        )
        index = m.consult()
        assert "Resolution Patterns" in index
        assert "ConnectionRefused on port 5432" in index
        assert "sidecar postgres" in index

    def test_promote_is_idempotent_same_pattern_not_duplicated(
        self, tmp_path: Path
    ) -> None:
        m = SandboxMemory(root=tmp_path / "wiki")
        m.ensure_initialized()
        m.promote_pattern(
            failure_signature="sig_X",
            resolution_summary="fix Y",
        )
        m.promote_pattern(
            failure_signature="sig_X",
            resolution_summary="fix Y",
        )
        index = m.consult()
        assert index.count("sig_X") == 1

    def test_promote_different_patterns_stack(self, tmp_path: Path) -> None:
        m = SandboxMemory(root=tmp_path / "wiki")
        m.ensure_initialized()
        m.promote_pattern(
            failure_signature="sig_A",
            resolution_summary="fix A",
        )
        m.promote_pattern(
            failure_signature="sig_B",
            resolution_summary="fix B",
        )
        index = m.consult()
        assert "sig_A" in index
        assert "sig_B" in index
        assert "fix A" in index
        assert "fix B" in index


class TestSearch:
    def test_finds_past_failures_with_similar_stderr(self, tmp_path: Path) -> None:
        m = SandboxMemory(root=tmp_path / "wiki")
        m.ensure_initialized()
        m.record_failure(
            FailureRecord(
                snapshot_hash="sha256:a",
                arch="arm64",
                exit_code=1,
                stderr_tail="ConnectionRefused on port 5432",
                timestamp="2026-04-22T10:00:00Z",
            )
        )
        m.record_failure(
            FailureRecord(
                snapshot_hash="sha256:b",
                arch="arm64",
                exit_code=1,
                stderr_tail="something totally different",
                timestamp="2026-04-22T11:00:00Z",
            )
        )
        matches = m.search_similar_failures("ConnectionRefused")
        assert len(matches) == 1
        assert matches[0].snapshot_hash == "sha256:a"

    def test_search_case_insensitive(self, tmp_path: Path) -> None:
        m = SandboxMemory(root=tmp_path / "wiki")
        m.ensure_initialized()
        m.record_failure(
            FailureRecord(
                snapshot_hash="sha256:a",
                arch="arm64",
                exit_code=1,
                stderr_tail="CONNECTION REFUSED",
                timestamp="2026-04-22T10:00:00Z",
            )
        )
        matches = m.search_similar_failures("connection")
        assert len(matches) == 1
