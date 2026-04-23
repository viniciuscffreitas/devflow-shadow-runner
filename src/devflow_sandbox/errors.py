"""Hierarquia de exceções do Shadow Runner.

Todas as exceções derivam de SandboxError. Isso permite que consumidores
capturem toda a família em um único ``except SandboxError:`` sem depender
de detalhes de cada camada.
"""


class SandboxError(Exception):
    """Raiz de todas as exceções do Shadow Runner."""


class UnsupportedArchError(SandboxError):
    """Arquitetura do host não é suportada (esperado: arm64 ou x86_64)."""

    def __init__(self, arch_name: str) -> None:
        super().__init__(
            f"Arquitetura não suportada: {arch_name}. "
            "Shadow Runner V3 suporta apenas arm64 (Mac M3) e x86_64 (Windows/Linux)."
        )
        self.arch_name = arch_name


class ManifestError(SandboxError):
    """Problema em sandbox.lock.yaml — schema inválido, digest malformado, etc."""


class DockerDaemonError(SandboxError):
    """Daemon do Docker inacessível ou falhando."""


class HermeticBreachError(SandboxError):
    """Self-check detectou vazamento de rede externa durante execução."""


class SidecarUnhealthyError(SandboxError):
    """Sidecar não ficou healthy dentro do número de retries configurado."""
