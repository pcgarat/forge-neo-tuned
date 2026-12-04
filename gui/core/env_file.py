"""Lectura y escritura del `.env` del repo.

Se trabaja sobre el fichero y no sobre el entorno del proceso: compose lo lee de
disco y `make` lo recarga con `ENV_LOAD` en cada receta, que además **pisa** lo
que se pase por línea de comandos:

    ENV_LOAD = set -a && [ -f .env ] && . ./.env && set +a

Por eso el modo avanzado guarda en `.env` en lugar de inyectar variables al
invocar `make`: lo que se escribe aquí es lo que de verdad se aplica.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_KEY_RE = re.compile(r"^(?P<key>[A-Za-z_][A-Za-z0-9_]*)=(?P<value>.*)$")


@dataclass(frozen=True)
class Entry:
    key: str
    value: str
    raw: str
    line_no: int


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _quote(value: str) -> str:
    """Comillas dobles si el valor tiene espacios; el Makefile las necesita.

    Se escapan `$`, `"` y `\\` para que `. ./.env` no expanda variables al cargar.
    """
    if not any(ch in value for ch in " \t\"'$\\"):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return f'"{escaped}"'


class EnvFile:
    def __init__(self, path: Path):
        self.path = Path(path)

    def exists(self) -> bool:
        return self.path.is_file()

    def read(self) -> tuple[str, list[Entry]]:
        """Devuelve el contenido íntegro y las claves reconocidas con su línea."""
        if not self.exists():
            return "", []
        # newline="" para no traducir finales de línea al reescribir.
        text = self.path.read_text(encoding="utf-8")
        entries: list[Entry] = []
        for index, raw in enumerate(text.splitlines()):
            match = _KEY_RE.match(raw)
            if not match or raw.lstrip().startswith("#"):
                continue
            entries.append(
                Entry(
                    key=match.group("key"),
                    value=_unquote(match.group("value")),
                    raw=raw,
                    line_no=index,
                )
            )
        return text, entries

    def values(self) -> dict[str, str]:
        _, entries = self.read()
        return {entry.key: entry.value for entry in entries}

    def get(self, key: str, default: str = "") -> str:
        return self.values().get(key, default)

    def set_many(self, changes: dict[str, str]) -> None:
        """Actualiza líneas existentes y añade al final las claves nuevas.

        No reescribe las líneas que no cambian, para conservar comentarios y orden
        y que el diff resulte legible si el usuario mira el fichero.
        """
        text, entries = self.read()
        lines = text.splitlines()
        by_key = {entry.key: entry for entry in entries}

        for key, value in changes.items():
            replacement = f"{key}={_quote(value)}"
            if key in by_key:
                lines[by_key[key].line_no] = replacement
            else:
                lines.append(replacement)

        trailing = "\n" if lines else ""
        self.path.write_text("\n".join(lines) + trailing, encoding="utf-8")


def copy_example(example: Path, target: Path) -> bool:
    """Crea el `.env` a partir del ejemplo. Devuelve False si ya existía."""
    if target.exists():
        return False
    target.write_text(Path(example).read_text(encoding="utf-8"), encoding="utf-8")
    return True
