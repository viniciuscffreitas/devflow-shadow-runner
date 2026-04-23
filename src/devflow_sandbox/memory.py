"""Memória de longo prazo Karpathy-style — docs/wiki/ no projeto paciente.

Estrutura:
- ``index.md``: curado (humano ou self-healer), destila lições. Consultado
  antes de cada run — alimenta decisões do Shadow Runner (e da cura).
- ``log.md``: append-only, registra falhas e resoluções na ordem em que
  aconteceram. Nunca editado.

Princípio: separar **memória crua** (log) de **conhecimento destilado**
(index) evita que o index inche e perca utilidade com o tempo. O mesmo
padrão que CHANGELOG.md vs commit history.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_INDEX_TEMPLATE = """# Shadow Runner — Wiki Index

Este arquivo é consultado pelo runner antes de cada execução. Curadoria
manual (ou via self-healer) destila padrões recorrentes de ``log.md``
em lições acionáveis.

## Known Issues
_Sem issues registradas ainda._

## Resolution Patterns
_Sem padrões identificados ainda._

## Environment Notes
_Notas específicas do ambiente (arch, OS, Docker config)._
"""

_LOG_HEADER = """# Shadow Runner — Run Log (append-only)

Cada entrada é imutável. Resoluções referenciam falhas por snapshot_hash.
NÃO EDITE ENTRADAS PASSADAS — apenas acrescente no final.

---
"""


@dataclass(frozen=True, slots=True)
class FailureRecord:
    snapshot_hash: str
    arch: str
    exit_code: int
    stderr_tail: str
    timestamp: str

    def to_markdown(self) -> str:
        return (
            f"### FAILURE {self.timestamp}\n"
            f"- snapshot: `{self.snapshot_hash}`\n"
            f"- arch: `{self.arch}`\n"
            f"- exit_code: `{self.exit_code}`\n"
            f"- stderr_tail:\n"
            f"```\n{self.stderr_tail}\n```\n"
        )


@dataclass(frozen=True, slots=True)
class ResolutionRecord:
    snapshot_hash: str
    arch: str
    attempt: int
    patch_summary: str
    timestamp: str

    def to_markdown(self) -> str:
        return (
            f"### RESOLUTION {self.timestamp}\n"
            f"- snapshot: `{self.snapshot_hash}` (attempt={self.attempt})\n"
            f"- arch: `{self.arch}`\n"
            f"- patch_summary: {self.patch_summary}\n"
        )


@dataclass(slots=True)
class SandboxMemory:
    """Gerencia docs/wiki/ do projeto paciente."""

    root: Path

    @property
    def index_path(self) -> Path:
        return self.root / "index.md"

    @property
    def log_path(self) -> Path:
        return self.root / "log.md"

    def ensure_initialized(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        if not self.index_path.exists():
            self.index_path.write_text(_INDEX_TEMPLATE, encoding="utf-8")
        if not self.log_path.exists():
            self.log_path.write_text(_LOG_HEADER, encoding="utf-8")

    def consult(self) -> str:
        """Retorna conteúdo atual do index — consumido antes de cada run."""
        self.ensure_initialized()
        return self.index_path.read_text(encoding="utf-8")

    def record_failure(self, record: FailureRecord) -> None:
        self.ensure_initialized()
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write("\n" + record.to_markdown())

    def record_resolution(self, record: ResolutionRecord) -> None:
        self.ensure_initialized()
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write("\n" + record.to_markdown())

    def search_similar_failures(self, needle: str) -> list[FailureRecord]:
        """Varre log.md por falhas cujo stderr_tail contém ``needle`` (case-insensitive)."""
        self.ensure_initialized()
        content = self.log_path.read_text(encoding="utf-8")
        return [
            rec
            for rec in _iter_failure_records(content)
            if needle.lower() in rec.stderr_tail.lower()
        ]

    def promote_pattern(
        self,
        *,
        failure_signature: str,
        resolution_summary: str,
    ) -> None:
        """Promove padrão recorrente do log para seção 'Resolution Patterns' do index.

        Idempotente: se a signature já está no index, não duplica. Isso permite
        o healer chamar promote_pattern após toda cura sem inchar o index com
        variantes sutis do mesmo problema.
        """
        self.ensure_initialized()
        content = self.index_path.read_text(encoding="utf-8")
        # Signature já presente? idempotente.
        if failure_signature in content:
            return

        marker = "## Resolution Patterns"
        placeholder = "_Sem padrões identificados ainda._"
        entry = (
            f"- **Padrão**: `{failure_signature}`\n"
            f"  **Fix**: {resolution_summary}\n"
        )

        if placeholder in content:
            content = content.replace(placeholder, entry.rstrip())
        elif marker in content:
            # Insere entry logo após a linha do header
            content = content.replace(
                marker + "\n",
                marker + "\n" + entry,
                1,
            )
        else:
            # index corrompido/customizado: apenas anexa uma nova seção
            content += f"\n{marker}\n{entry}"

        self.index_path.write_text(content, encoding="utf-8")


_FAILURE_RE = re.compile(
    r"### FAILURE (?P<ts>[^\n]+)\n"
    r"- snapshot: `(?P<snap>[^`]+)`\n"
    r"- arch: `(?P<arch>[^`]+)`\n"
    r"- exit_code: `(?P<ec>\d+)`\n"
    r"- stderr_tail:\n"
    r"```\n(?P<body>.*?)\n```",
    re.DOTALL,
)


def _iter_failure_records(content: str) -> list[FailureRecord]:
    records: list[FailureRecord] = []
    for m in _FAILURE_RE.finditer(content):
        records.append(
            FailureRecord(
                snapshot_hash=m.group("snap"),
                arch=m.group("arch"),
                exit_code=int(m.group("ec")),
                stderr_tail=m.group("body"),
                timestamp=m.group("ts"),
            )
        )
    return records
