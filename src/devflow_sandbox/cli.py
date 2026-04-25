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
from devflow_sandbox.arch import Arch, detect_host_arch
from devflow_sandbox.claude_proposer import ClaudeSubprocessProposer
from devflow_sandbox.errors import SandboxError
from devflow_sandbox.healer import SelfHealer
from devflow_sandbox.orchestrator import Orchestrator
from devflow_sandbox.scaffold import scaffold_sandbox_yaml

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
    auto_promote_flag: Annotated[
        bool,
        typer.Option(
            "--auto-promote/--no-auto-promote",
            help=(
                "Se o healer fechar com pass+healed, aplica os patches no host "
                "automaticamente (com guarda de drift sha256). Default: off."
            ),
        ),
    ] = False,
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

    if auto_promote_flag:
        from devflow_sandbox.auto_promote import auto_promote

        outcome = auto_promote(
            verdict=v.to_dict(),
            artifacts_dir=artifacts,
            source_roots=list(source),
        )
        typer.echo(f"auto-promote: {outcome.value}")

    raise typer.Exit(code=v.exit_code)


@app.command()
def lock(
    config: Annotated[
        Path, typer.Option("--config", help="Caminho do sandbox.yaml")
    ] = Path("sandbox.yaml"),
    output: Annotated[
        Path, typer.Option("--output", help="Caminho destino do sandbox.lock.yaml")
    ] = Path("sandbox.lock.yaml"),
    image: Annotated[
        list[str] | None,
        typer.Option(
            "--image",
            help=(
                "Override KEY=REF para mapear image_ref lógico (ex.: runner) "
                "ao ref real resolvível (ex.: alpine:3.19). Pode repetir."
            ),
        ),
    ] = None,
    arch: Annotated[
        list[str] | None,
        typer.Option(
            "--arch",
            help=(
                "Arquiteturas a resolver (ex.: arm64, x86_64). "
                "Default: apenas o arch do host."
            ),
        ),
    ] = None,
    scaffold: Annotated[
        bool,
        typer.Option(
            "--scaffold/--no-scaffold",
            help=(
                "Se sandbox.yaml não existir, gera um stub básico "
                "(stack auto-detectada) antes de resolver o lock."
            ),
        ),
    ] = False,
) -> None:
    """Resolve tags -> digests e escreve sandbox.lock.yaml.

    Para cada image_ref em sandbox.yaml (runner + sidecars):
      * ``repo@sha256:...`` já pinado é copiado direto.
      * Tags (``alpine:3.19``) são resolvidas via ``docker pull`` por arch.
      * Nomes lógicos (``runner``) exigem ``--image KEY=REF`` para apontar
        qual imagem real o lock deve pinar.
    """
    from devflow_sandbox.lock import parse_image_override, resolve_and_write

    if not config.exists():
        if not scaffold and not _stdin_can_prompt():
            typer.echo(
                f"[lock] {config} não existe. Re-execute com --scaffold para "
                "gerar um stub básico baseado nos arquivos do diretório.",
                err=True,
            )
            raise typer.Exit(code=2)
        if not scaffold:
            answer = typer.prompt(
                f"{config} não encontrado. Gerar stub agora?",
                default="y", show_default=True,
            )
            if answer.strip().lower() not in ("y", "yes", "s", "sim"):
                typer.echo("[lock] cancelado.", err=True)
                raise typer.Exit(code=2)
        scaffold_path, image_default, notes = scaffold_sandbox_yaml(config)
        typer.echo(f"[lock] scaffold escrito: {scaffold_path}")
        for note in notes:
            typer.echo(f"[lock] {note}")
        if not (image or []):
            image = [f"runner={image_default}"]
            typer.echo(
                f"[lock] usando override default --image runner={image_default}"
            )

    image_list = image or []
    arch_list = arch or []
    overrides = [parse_image_override(item) for item in image_list]

    arches: list[Arch] = (
        [_arch_from_name(name) for name in arch_list]
        if arch_list
        else [detect_host_arch()]
    )

    try:
        resolved = resolve_and_write(
            config_path=config,
            lock_path=output,
            overrides=overrides,
            arches=arches,
        )
    except SandboxError as e:
        typer.echo(f"[sandbox error] {e}", err=True)
        raise typer.Exit(code=70) from e

    typer.echo(
        f"lock written: {output} "
        f"(images={len(resolved.images)}, arches={[a.name for a in arches]})"
    )


def _stdin_can_prompt() -> bool:
    """True iff stdin is a TTY — guards interactive prompts in CI."""
    import sys
    try:
        return sys.stdin.isatty()
    except (AttributeError, OSError):
        return False


def _arch_from_name(name: str) -> Arch:
    canonical = name.lower()
    if canonical in ("arm64", "aarch64"):
        return Arch(name="arm64", docker_platform="linux/arm64")
    if canonical in ("x86_64", "amd64"):
        return Arch(name="x86_64", docker_platform="linux/amd64")
    raise typer.BadParameter(
        f"arch {name!r} não suportado. Use 'arm64' ou 'x86_64'."
    )


@app.command("apply-last-heal")
def apply_last_heal_cmd(
    artifacts: Annotated[
        Path,
        typer.Option(
            "--artifacts",
            help="Diretório com verdict.json (mesmo usado por test/heal).",
        ),
    ],
    source: Annotated[
        list[Path],
        typer.Option(
            "--source",
            help="Diretórios de fonte do host (repetir para múltiplos).",
        ),
    ],
    attempt: Annotated[
        int | None,
        typer.Option(
            "--attempt",
            help=(
                "Índice específico em healing_patches (1-based). "
                "Default: última entrada com 'files' não-vazio."
            ),
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run/--no-dry-run",
            help="Mostra o plano sem escrever no host.",
        ),
    ] = False,
) -> None:
    """Aplica patches propostos pelo healer no host (feedback loop do V3)."""
    from devflow_sandbox.apply_heal import (
        MissingPatchArtifactError,
        NoVerdictFoundError,
        PatchDriftError,
        apply_heal_entry,
        load_last_verdict,
    )

    try:
        verdict = load_last_verdict(artifacts)
    except NoVerdictFoundError as e:
        typer.echo(f"[apply-last-heal] no verdict.json: {e}", err=True)
        raise typer.Exit(code=1) from e

    entries = [e for e in verdict.get("healing_patches", []) if e.get("files")]
    if not entries:
        typer.echo(
            "[apply-last-heal] no healing_patches with 'files' — nothing to apply",
            err=True,
        )
        raise typer.Exit(code=1)

    if attempt is None:
        entry = entries[-1]
    else:
        match = [e for e in entries if e.get("attempt") == attempt]
        if not match:
            typer.echo(f"[apply-last-heal] attempt {attempt} not found", err=True)
            raise typer.Exit(code=1)
        entry = match[0]

    n_files = len(entry["files"])
    typer.echo(f"Applying patch to {n_files} files (Attempt {entry['attempt']})")
    if dry_run:
        typer.echo("--- dry-run: planned writes ---")
        for f in entry["files"]:
            typer.echo(f"  {f['path']} <- {f['stored_relpath']}")

    try:
        plan = apply_heal_entry(
            entry,
            artifacts_dir=artifacts,
            source_roots=list(source),
            dry_run=dry_run,
        )
    except PatchDriftError as e:
        typer.echo(f"[apply-last-heal] drift detected: {e}", err=True)
        raise typer.Exit(code=2) from e
    except MissingPatchArtifactError as e:
        typer.echo(f"[apply-last-heal] artifact error: {e}", err=True)
        raise typer.Exit(code=3) from e

    if dry_run:
        typer.echo(f"dry-run complete: would apply {plan.planned_count} files")
    else:
        for af in plan.applied:
            typer.echo(f"  wrote {af.host_path}")
        typer.echo(f"done: applied {len(plan.applied)} files")


if __name__ == "__main__":  # pragma: no cover
    app()
