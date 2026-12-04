"""Los comandos que la GUI puede lanzar, uno por intención.

Cada función devuelve un `Command` listo para el runner. La UI nunca compone
argumentos: pide "construye la imagen" o "arranca Krea 2" y recibe el argv.
"""

from __future__ import annotations

from pathlib import Path

from .commands import IMAGE_TAG_RE, Command, Repo


def compose_path(repo: Repo) -> str:
    return str(repo.compose_file)


def compose(repo: Repo, *args: str) -> list[str]:
    """`docker compose` apuntando al fichero del repo, no al cwd del usuario."""
    return ["docker", "compose", "-f", compose_path(repo), *args]


# Sin esto, un fetch o un pull sin credenciales se queda esperando una contraseña
# que la GUI no puede preguntar. Falla enseguida y el usuario lo ve en el log.
_GIT_ENV = {"GIT_TERMINAL_PROMPT": "0"}


def fetch(repo: Repo) -> Command:
    """Actualiza las referencias remotas. No toca el árbol de trabajo."""
    return Command(
        argv=["git", "fetch", "--prune"],
        cwd=repo.root,
        title="Buscar versión nueva",
        detail="Consulta el remoto y actualiza sus referencias. Tus ficheros no cambian.",
        env=dict(_GIT_ENV),
    )


def pull_ff(repo: Repo) -> Command:
    """Trae commits solo si el avance es rápido. No mezcla ni reescribe."""
    return Command(
        argv=["git", "pull", "--ff-only", "--no-rebase"],
        cwd=repo.root,
        title="Traer cambios y reconstruir",
        detail="Avance rápido de la rama actual y, si sale bien, reconstrucción de forge-neo:latest.",
        env=dict(_GIT_ENV),
    )


# --- Imagen -----------------------------------------------------------------


def build(repo: Repo, no_cache: bool = False, variant: str = "latest") -> Command:
    if variant == "cuda12":
        argv = ["docker", "build", "-f", "Dockerfile.cuda12", "-t", "forge-neo:cuda12", "."]
        detail = "Variante CUDA 12.4, para hosts donde el driver no llega a CUDA 13."
    elif variant == "slim":
        argv = ["docker", "build", "--build-arg", "BUILD_SLIM=1", "-t", "forge-neo:slim", "."]
        detail = "Variante sin onnxruntime-gpu ni nunchaku. Ocupa menos y pierde ReActor."
    elif variant == "sage":
        argv = ["docker", "build", "--build-arg", "INSTALL_SAGE=1", "-t", "forge-neo:sage", "."]
        detail = "Añade SageAttention a la imagen. Solo hace falta para ATTN=sage."
    else:
        argv = compose(repo, "build", *(["--no-cache"] if no_cache else []))
        detail = (
            "La primera vez descarga varios GB y tarda 20-30 minutos. "
            "Con la caché caliente, unos minutos."
            if not no_cache
            else "Ignora la caché: reconstruye todo. Tarda 20-30 minutos."
        )
    return Command(
        argv=argv,
        cwd=repo.root,
        title="Construir la imagen" + (" (sin caché)" if no_cache else ""),
        detail=detail,
        long_running=True,
    )


# --- Arranque y parada ------------------------------------------------------


# Sin esto, `make` se queda en `docker compose logs -f` y la GUI no puede
# lanzar otra orden: el hueco de la tarea no se libera nunca.
_DETACH = "BENCH_DETACH=1"


def start(
    repo: Repo,
    preset: str | None,
    make_vars: list[str] | None = None,
    *,
    from_env: bool = False,
) -> Command:
    """Arranca con un perfil del Makefile, o con el `.env` si `from_env`.

    Los perfiles (`klein`, `krea2`, `wan`, `run`) pasan por `_launch-model` y
    sustituyen `EXTRA_ARGS`. `make up` no: es el camino del modo avanzado.
    """
    if from_env:
        return up(repo)
    target = preset or "run"
    argv = ["make", "--no-print-directory", target, _DETACH]
    if make_vars:
        argv += list(make_vars)
    return Command(
        argv=argv,
        cwd=repo.root,
        title=f"Arrancar ({target})",
        detail=(
            "Comprueba la GPU, resuelve el perfil de memoria y levanta el contenedor. "
            "Cuando termine, la WebUI está en http://localhost:7860."
        ),
        long_running=True,
    )


def up(repo: Repo) -> Command:
    return Command(
        argv=["make", "--no-print-directory", "up", _DETACH],
        cwd=repo.root,
        title="Arrancar con el .env",
        detail="Sin ejes: usa el EXTRA_ARGS que ya esté guardado en .env.",
        long_running=True,
    )


def down(repo: Repo) -> Command:
    return Command(
        argv=["make", "--no-print-directory", "down"],
        cwd=repo.root,
        title="Parar",
        detail="Para y elimina el contenedor. Los modelos y las salidas no se tocan.",
    )


def restart(repo: Repo) -> Command:
    return Command(
        argv=["make", "--no-print-directory", "restart", _DETACH],
        cwd=repo.root,
        title="Reiniciar",
        detail=(
            "Recrea el contenedor con la imagen y los argumentos del que está en marcha. "
            "No relee el .env: para aplicar cambios, para y arranca."
        ),
    )


def preflight(repo: Repo) -> Command:
    return Command(
        argv=["make", "--no-print-directory", "preflight-gpu"],
        cwd=repo.root,
        title="Comprobar la GPU",
        detail="Verifica el driver NVIDIA y el socket de nvidia-persistenced.",
    )


# --- Desinstalación ---------------------------------------------------------


def remove_container(repo: Repo) -> Command:
    return Command(
        argv=compose(repo, "down", "--remove-orphans"),
        cwd=repo.root,
        title="Eliminar el contenedor",
        detail="Reversible: el siguiente arranque lo vuelve a crear.",
    )


def remove_image(tag: str = "forge-neo:latest") -> Command:
    if not IMAGE_TAG_RE.match(tag):
        raise ValueError(f"nombre de imagen no válido: {tag!r}")
    return Command(
        argv=["docker", "image", "rm", tag],
        cwd=Path("."),
        title=f"Eliminar la imagen {tag}",
        detail="Reversible, pero reconstruirla tarda 20-30 minutos.",
        long_running=True,
    )


def image_tags(repo: Repo) -> list[str]:
    """Tags locales de forge-neo que la UI puede ofrecer para borrar."""
    return ["forge-neo:latest", "forge-neo:cuda12", "forge-neo:slim", "forge-neo:sage"]
