"""CLI do Shadow Runner — M2.

UX unificada: ``test`` roda snapshot -> provision -> run -> verdict -> cleanup
como uma operação atômica. Subcomandos individuais de ciclo de vida não
são expostos no CLI porque precisariam de Orchestrator persistente entre
invocações (complicação de UX sem benefício real).

``info`` e ``lock`` (futuro M4) permanecem como utilitários independentes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

import devflow_sandbox
from devflow_sandbox.arch import detect_host_arch
from devflow_sandbox.claude_proposer import ClaudeSubprocessProposer
from devflow_sandbox.errors import SandboxError
from devflow_sandbox.healer import SelfHealer
from devflow_sandbox.orchestrator import Orchestrator

app = typer.Typer(
    name="devflow_sandbox",
    help="Shadow Runner V3 — The Hermetic Gate.",
    no_args_is_help=True,
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"devflow_sandbox {devflow_sandbox.__version__}")
        raise typer.Exit()


@app.callback()
def _root(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Mostra versão e sai.",
        ),
    ] = False,
) -> None:
    """Root callback."""


@app.command()
def info() -> None:
    """Imprime arch detectado e versão (smoke test sem Docker)."""
    arch = detect_host_arch()
    typer.echo(f"devflow_sandbox {devflow_sandbox.__version__}")
    typer.echo(f"host arch: {arch.name}")
    typer.echo(f"docker platform: {arch.docker_platform}")


@app.command("test")
def test_cmd(
    config: Annotated[Path, typer.Option("--config", help="Caminho do sandbox.yaml")],
    lock: Annotated[Path, typer.Option("--lock", help="Caminho do sandbox.lock.yaml")],
    source: Annotated[
        list[Path],
        typer.Option("--source", help="Diretórios de fonte (repetir para múltiplos)."),
    ],
    wiki: Annotated[
        Path, typer.Option("--wiki", help="Diretório docs/wiki/ (memória Karpathy).")
    ],
    artifacts: Annotated[
        Path, typer.Option("--artifacts", help="Diretório de saída (verdict.json, etc).")
    ],
    verify_hermetic: Annotated[
        bool,
        typer.Option(
            "--verify-hermetic/--no-verify-hermetic",
            help="Executa probe anti-vazamento dentro do runner.",
        ),
    ] = True,
) -> None:
    """Roda snapshot -> provision -> run -> verdict -> cleanup como ciclo único.

    Exit code = exit code do runner (passa pra CI decidir pass/fail).
    Verdict completo em ``{artifacts}/verdict.json``.
    """
    try:
        with Orchestrator.from_paths(
            config_path=config,
            lock_path=lock,
            source_dirs=source,
            wiki_dir=wiki,
            artifacts_dir=artifacts,
        ) as orc:
            orc.snapshot()
            orc.provision()
            exit_code = orc.run(verify_hermetic=verify_hermetic)
            v = orc.verdict()
            typer.echo(f"verdict: {v.result} (exit_code={exit_code})")
            typer.echo(f"snapshot: {v.snapshot_hash}")
            typer.echo(f"artifacts: {artifacts / 'verdict.json'}")
            raise typer.Exit(code=exit_code)
    except SandboxError as e:
        typer.echo(f"[sandbox error] {e}", err=True)
        raise typer.Exit(code=70) from e


@app.command("heal")
def heal_cmd(
    config: Annotated[Path, typer.Option("--config", help="Caminho do sandbox.yaml")],
    lock: Annotated[Path, typer.Option("--lock", help="Caminho do sandbox.lock.yaml")],
    source: Annotated[
        list[Path],
        typer.Option("--source", help="Diretórios de fonte."),
    ],
    wiki: Annotated[Path, typer.Option("--wiki")],
    artifacts: Annotated[Path, typer.Option("--artifacts")],
    max_attempts: Annotated[
        int,
        typer.Option(
            "--max-attempts",
            min=1,
            max=10,
            help="Número máximo de tentativas de cura (default: 3).",
        ),
    ] = 3,
    claude_binary: Annotated[
        str,
        typer.Option(
            "--claude-binary",
            help="Binário claude a invocar (default: 'claude' no PATH).",
        ),
    ] = "claude",
) -> None:
    """Roda test + self-healing loop com ClaudeSubprocessProposer.

    Se o primeiro run falhar, o healer invoca ``claude -p`` para propor
    patches, aplica no workspace copy (não polui os arquivos originais),
    e re-executa até max_attempts vezes ou até passar.
    """
    workspace_root = artifacts / "workspace"
    proposer = ClaudeSubprocessProposer(
        source_dirs=source,
        workspace_root=workspace_root,
        claude_binary=claude_binary,
    )
    healer = SelfHealer(
        proposer=proposer,
        workspace_root=workspace_root,
        max_attempts=max_attempts,
    )
    try:
        result = healer.heal(
            config_path=config,
            lock_path=lock,
            source_dirs=list(source),
            wiki_dir=wiki,
            artifacts_dir=artifacts,
        )
    except SandboxError as e:
        typer.echo(f"[sandbox error] {e}", err=True)
        raise typer.Exit(code=70) from e

    v = result.final_verdict
    healed_marker = "✨ HEALED" if result.healed else "—"
    typer.echo(
        f"verdict: {v.result} (exit_code={v.exit_code}) "
        f"attempts={result.attempts} patches={result.patches_applied} "
        f"{healed_marker}"
    )
    typer.echo(f"snapshot: {v.snapshot_hash}")
    typer.echo(f"artifacts: {artifacts / 'verdict.json'}")
    raise typer.Exit(code=v.exit_code)


@app.command()
def lock() -> None:
    """[M4] Resolve tags -> digests e escreve sandbox.lock.yaml."""
    raise NotImplementedError("lock será implementado em M4.")


if __name__ == "__main__":  # pragma: no cover
    app()
