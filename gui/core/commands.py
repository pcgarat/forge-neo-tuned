"""Composición de los comandos que ejecuta la GUI.

Ningún comando usa shell: se construyen como listas de argumentos y se lanzan
con `subprocess` sin `shell=True`. Así no hay sorpresas con espacios en rutas ni
inyección desde los campos de texto de la UI.

Solo se compone lo que es un proceso externo (`make`, `docker`). Las operaciones
de sistema de ficheros (crear el `.env`, borrar carpetas) viven en `actions.py`.

Deliberadamente **no** hay ningún `sudo` aquí: la GUI verifica requisitos y
explica cómo resolverlos, pero no instala software del sistema. Lo privilegiado
lo decide el usuario en su terminal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# Nombres de imagen que la GUI puede borrar. Se valida contra esta lista en vez
# de confiar en el texto de la UI: un `docker image rm` acepta cualquier cosa.
IMAGE_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]*:[a-zA-Z0-9._-]+$")


@dataclass(frozen=True)
class Command:
    argv: list[str]
    cwd: Path
    # Texto humano para la UI: "Construir la imagen", no "docker compose build".
    title: str
    # Qué va a pasar y cuánto puede tardar. Se muestra antes de lanzar.
    detail: str = ""
    # Si es largo (build de 20-30 min) la UI necesita barra y botón de cancelar.
    long_running: bool = False
    # Variables extra del proceso. Vacío hereda el entorno tal cual.
    env: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.argv, list) or not self.argv:
            raise ValueError("argv debe ser una lista no vacía")
        if "sudo" in self.argv:
            raise ValueError("la GUI no ejecuta nada con sudo")

    def display(self) -> str:
        """Representación copiable. Cita solo lo que tiene espacios."""
        return " ".join(f'"{t}"' if " " in t else t for t in self.argv)


class Repo:
    """Rutas del proyecto. Se resuelve una vez y se pasa a la UI."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    @property
    def env_file(self) -> Path:
        return self.root / ".env"

    @property
    def env_example(self) -> Path:
        return self.root / ".env.example"

    @property
    def compose_file(self) -> Path:
        return self.root / "docker-compose.yml"

    @property
    def seeded_extensions(self) -> Path:
        return self.root / "extensions"

    @property
    def makefile(self) -> Path:
        return self.root / "Makefile"
