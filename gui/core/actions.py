"""Operaciones de sistema de ficheros que la GUI hace en Python, sin shell.

Aquí está todo lo que borra o crea algo. Se separa de `make_commands` porque no
son procesos externos y porque son las únicas operaciones con capacidad real de
hacer daño: llevan guardas de seguridad explícitas y devuelven un informe de lo
que se hizo, para que la UI lo pueda enseñar en vez de decir "hecho".
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .env_file import EnvFile, copy_example
from .state import first_install_paths


class UnsafePathError(Exception):
    """La ruta pedida es demasiado amplia para borrarla desde la GUI."""


# Rutas que nunca se borran: la raíz, el home, el propio repo y cualquier
# ancestro de estos. Un `rm -rf "$HOME"` por un campo mal rellenado no es
# recuperable, así que se comprueba en vez de confiar en el diálogo.
def _is_dangerous(target: Path, repo_root: Path) -> bool:
    resolved = target.expanduser().resolve()
    home = Path.home().resolve()
    dangerous = {Path("/"), home, repo_root.resolve(), Path("/home"), Path("/usr"), Path("/etc")}
    if resolved in dangerous:
        return True
    # Tampoco vale un ancestro del repo ni de home: ../.. desde el repo sería /home.
    for guard in (repo_root.resolve(), home):
        if guard.is_relative_to(resolved):
            return True
    # Y debe tener al menos dos niveles: "/home/x" sí, "/home" no.
    return len(resolved.parts) < 3


@dataclass
class ActionResult:
    title: str
    removed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = []
        if self.removed:
            parts.append(f"{len(self.removed)} eliminados")
        if self.skipped:
            parts.append(f"{len(self.skipped)} omitidos")
        if self.errors:
            parts.append(f"{len(self.errors)} errores")
        return f"{self.title}: " + (", ".join(parts) if parts else "nada que hacer")

    @property
    def ok(self) -> bool:
        return not self.errors


def create_env(repo_root: Path) -> ActionResult:
    """Copia .env.example a .env si no existe. Nunca sobrescribe."""
    repo_root = Path(repo_root)
    target = repo_root / ".env"
    result = ActionResult(title="Crear .env")
    if target.exists():
        result.skipped.append(str(target))
        return result
    try:
        copy_example(repo_root / ".env.example", target)
        data, extensions = first_install_paths(repo_root)
        EnvFile(target).set_many(
            {"DATA_PATH": str(data), "EXTENSIONS_PATH": str(extensions)}
        )
    except OSError as exc:
        result.errors.append(f"{target}: {exc}")
        return result
    result.removed.append(str(target))  # "tocado", no borrado; el resumen lo cuenta igual
    return result


def seeded_extension_names(repo_root: Path) -> list[str]:
    """Extensiones que el repo siembra: las subcarpetas de `extensions/`.

    Respeta `.no-seed`: las que lo llevan no se copian, así que tampoco se borran.
    """
    src = Path(repo_root) / "extensions"
    if not src.is_dir():
        return []
    return sorted(
        child.name
        for child in src.iterdir()
        if child.is_dir() and not (child / ".no-seed").exists()
    )


def remove_seeded_extensions(repo_root: Path, extensions_dir: Path, names: list[str]) -> ActionResult:
    """Borra de `extensions_dir` solo las carpetas que el repo sembró."""
    result = ActionResult(title="Eliminar extensiones sembradas")
    allowed = set(seeded_extension_names(repo_root))
    root = Path(extensions_dir)

    if not root.is_dir():
        result.errors.append(f"no existe la carpeta {root}")
        return result
    if _is_dangerous(root, Path(repo_root)):
        raise UnsafePathError(f"ruta de extensiones demasiado amplia: {root}")
    # La primera instalación apunta aquí por defecto, y esta carpeta es también
    # el código versionado que se siembra. Borrarla no desinstala: borra el repo.
    seed = (Path(repo_root) / "extensions").resolve()
    if root.resolve() == seed:
        raise UnsafePathError(
            f"{root} es la semilla de extensiones del repo; borrarla eliminaría código versionado"
        )

    for name in names:
        # Solo nombres que el repo conoce y sin separadores: nada de "../../etc".
        if name not in allowed or "/" in name or name in ("", ".", ".."):
            result.skipped.append(f"{name} (no la sembró el repo)")
            continue
        target = root / name
        if not target.exists():
            result.skipped.append(f"{name} (no existe)")
            continue
        try:
            shutil.rmtree(target)
        except OSError as exc:
            result.errors.append(f"{name}: {exc}")
        else:
            result.removed.append(name)
    return result


def directory_size(path: Path) -> int | None:
    """Tamaño en bytes, o None si no se puede leer. Se usa para el preview."""
    total = 0
    try:
        for dirpath, _dirnames, filenames in os.walk(path, onerror=lambda _e: None):
            for name in filenames:
                try:
                    total += os.lstat(os.path.join(dirpath, name)).st_size
                except OSError:
                    continue
    except OSError:
        return None
    return total


def human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


# Un árbol de Forge tiene alguna de estas piezas. Sin ellas, y con ficheros
# dentro, no se borra: DATA_PATH podría apuntar a una carpeta personal.
_DATA_MARKERS = ("models", "output", "config.json", "extensions")


def _looks_like_forge_data(root: Path) -> bool:
    try:
        children = list(root.iterdir())
    except OSError:
        return False
    if not children:
        return True
    return any((root / name).exists() for name in _DATA_MARKERS)


def remove_data(data_dir: Path, repo_root: Path) -> ActionResult:
    """Borra el árbol de datos completo. La operación más destructiva de la GUI."""
    result = ActionResult(title="Eliminar el árbol de datos")
    root = Path(data_dir)
    if not root.exists():
        result.skipped.append(f"{root} (no existe)")
        return result
    if _is_dangerous(root, Path(repo_root)):
        raise UnsafePathError(f"ruta de datos demasiado amplia: {root}")
    if not _looks_like_forge_data(root):
        raise UnsafePathError(
            f"{root} tiene ficheros y no parece un árbol de Forge "
            "(falta models/, output/, extensions/ o config.json)"
        )
    try:
        shutil.rmtree(root)
    except OSError as exc:
        result.errors.append(f"{root}: {exc}")
    else:
        result.removed.append(str(root))
    return result
