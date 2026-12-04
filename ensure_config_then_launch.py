#!/usr/bin/env python3
"""Prepara el estado de Forge en el data dir y lanza launch.py.

`verify_version` de Forge siembra config.json solo cuando no existe. Si el
fichero existe pero sin el VERSION_UID de la imagen (restos de otra versión)
pide confirmación por terminal y en un contenedor sin TTY muere con EOFError,
así que no arranca. Esa comprobación se adelanta aquí, sin terminal:

- sin fichero: no se toca, lo siembra Forge con el VERSION_UID correcto.
- ilegible (vacío, JSON roto o que no es un objeto): se aparta a tmp/ y lo
  siembra Forge. Un config.json truncado rompía el arranque siguiente.
- de otra versión: se conserva la configuración y se fija el VERSION_UID
  actual, con copia en tmp/. Pulsar Enter haría lo mismo pero el aviso
  volvería en cada arranque.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

LAUNCH_UTILS = Path("modules") / "launch_utils.py"
_VERSION_RE = re.compile(r"""^VERSION_UID\b[^=\n]*=\s*["']([^"']+)["']""", re.M)


def arg_value(argv: list[str], name: str) -> str | None:
    """Valor de `--name valor` o `--name=valor`, las dos formas que acepta argparse."""
    for i, arg in enumerate(argv):
        if arg == name and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith(name + "="):
            return arg[len(name) + 1 :]
    return None


def expected_version_uid(launch_utils: Path) -> str | None:
    """VERSION_UID que espera la imagen, leído del propio Forge.

    Se lee del código en vez de duplicar la constante aquí: si upstream la sube
    (PY314…), este paso la sigue sin cambios.
    """
    try:
        text = launch_utils.read_text(encoding="utf-8")
    except OSError:
        return None
    match = _VERSION_RE.search(text)
    return match.group(1) if match else None


def load_json_object(path: Path) -> dict | None:
    """Contenido del fichero si es un objeto JSON; None si es cualquier otra cosa.

    Forge hace `settings.get(...)` sobre lo que devuelve json.load: una lista o
    un número revientan con AttributeError, no con el aviso de versión.
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else None


def write_json_object(path: Path, data: dict) -> None:
    """Escritura atómica: un config.json a medias es justo lo que dejaba el arranque roto."""
    partial = path.with_name(path.name + ".part")
    with open(partial, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.write("\n")
    os.replace(partial, path)


def move_to_tmp(path: Path, tmp_dir: Path) -> Path:
    tmp_dir.mkdir(parents=True, exist_ok=True)
    target = tmp_dir / (path.name + ".bak")
    os.replace(path, target)
    return target


def copy_to_tmp(path: Path, tmp_dir: Path) -> Path:
    tmp_dir.mkdir(parents=True, exist_ok=True)
    target = tmp_dir / (path.name + ".bak")
    shutil.copy2(path, target)
    return target


def ensure_settings_file(path: Path, version: str | None, tmp_dir: Path) -> str | None:
    """Deja config.json en un estado del que verify_version no pregunte nada."""
    if not path.exists():
        return f"[config] {path.name}: no existe; lo siembra Forge"

    try:
        settings = load_json_object(path)
    except OSError as exc:
        return f"[config] {path.name}: no se pudo leer ({exc}); se deja como está"
    except ValueError:
        settings = None

    if settings is None:
        moved = move_to_tmp(path, tmp_dir)
        return f"[config] {path.name}: ilegible; apartado en {moved}; Forge siembra uno nuevo"

    if version is None:
        return f"[config] {path.name}: no hay VERSION_UID en {LAUNCH_UTILS}; se deja como está"

    if settings.get("VERSION_UID") == version:
        return None

    previous = settings.get("VERSION_UID") or "ausente"
    backup = copy_to_tmp(path, tmp_dir)
    settings["VERSION_UID"] = version
    write_json_object(path, settings)
    return (
        f"[config] {path.name}: VERSION_UID {previous} -> {version}; "
        f"se conserva la configuración (copia en {backup})"
    )


def ensure_ui_config_file(path: Path, tmp_dir: Path) -> str | None:
    """Aparta un ui-config.json ilegible.

    UiLoadsave no muere con él, pero tampoco lo reescribe (`dump_defaults` se
    salta el fichero si falló al leerlo), así que se queda roto para siempre.
    """
    if not path.exists():
        return None
    try:
        if load_json_object(path) is not None:
            return None
    except OSError:
        return None
    except ValueError:
        pass
    moved = move_to_tmp(path, tmp_dir)
    return f"[ui-config] {path.name}: ilegible; apartado en {moved}; la UI lo regenera"


def main() -> None:
    argv = shlex.split(os.environ.get("COMMANDLINE_ARGS", ""))
    webui_dir = Path(__file__).resolve().parent
    # Mismo default que paths_internal: sin --data-dir, el propio dir de webui.
    data_dir = Path(arg_value(argv, "--data-dir") or webui_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = data_dir / "tmp"

    settings = Path(arg_value(argv, "--ui-settings-file") or (data_dir / "config.json"))
    ui_config = Path(arg_value(argv, "--ui-config-file") or (data_dir / "ui-config.json"))

    messages = (
        ensure_settings_file(settings, expected_version_uid(webui_dir / LAUNCH_UTILS), tmp_dir),
        ensure_ui_config_file(ui_config, tmp_dir),
    )
    for message in messages:
        if message:
            print(message, flush=True)

    os.execv(sys.executable, [sys.executable, str(webui_dir / "launch.py")])


if __name__ == "__main__":
    main()
