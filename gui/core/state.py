"""Lectura del estado real de la máquina: Docker, GPU, .env y modelos.

Todo son lecturas: `docker ps` (no privilegiado gracias al grupo docker),
`nvidia-smi`, `stat` de ficheros. Nada escribe y nada usa sudo.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import downloads
from .downloads import Download
from .env_file import EnvFile

TIMEOUT = 10


def _run(argv: list[str]) -> tuple[int, str, str]:
    """Ejecuta sin shell y sin heredar stdin. Devuelve (código, stdout, stderr)."""
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return 127, "", f"no existe el ejecutable {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"tiempo agotado en {' '.join(argv)}"
    return proc.returncode, proc.stdout, proc.stderr


# --- Docker -----------------------------------------------------------------


@dataclass(frozen=True)
class DockerState:
    installed: bool = False
    daemon_ok: bool = False
    permission_denied: bool = False
    compose_ok: bool = False
    version: str = ""
    detail: str = ""


@dataclass(frozen=True)
class ContainerState:
    exists: bool = False
    running: bool = False
    status: str = ""
    image: str = ""
    started_at: str = ""


def docker_state() -> DockerState:
    code, out, err = _run(["docker", "info", "--format", "{{.ServerVersion}}"])
    if code == 127:
        return DockerState(detail="El ejecutable 'docker' no está en el PATH.")
    if code != 0:
        if "permission denied" in err.lower() or "permission denied" in out.lower():
            return DockerState(
                installed=True,
                permission_denied=True,
                detail=(
                    "Docker está instalado, pero tu usuario no puede hablar con el "
                    "socket. Te falta pertenecer al grupo 'docker' o cerrar la sesión."
                ),
            )
        return DockerState(
            installed=True,
            detail=err.strip().splitlines()[-1] if err.strip() else "El daemon no responde.",
        )
    version = out.strip()
    compose_code, compose_out, _ = _run(["docker", "compose", "version", "--short"])
    return DockerState(
        installed=True,
        daemon_ok=True,
        compose_ok=compose_code == 0,
        version=version,
        detail=(
            f"Docker {version} · Compose {compose_out.strip()}"
            if compose_code == 0
            else f"Docker {version}, pero falta el plugin 'docker compose'."
        ),
    )


def container_state(name: str = "forge-neo") -> ContainerState:
    code, out, _ = _run(
        ["docker", "inspect", name, "--format", "{{json .State}}"]
    )
    if code != 0 or not out.strip():
        return ContainerState()
    try:
        state = json.loads(out)
    except json.JSONDecodeError:
        return ContainerState(exists=True)
    code2, out2, _ = _run(["docker", "inspect", name, "--format", "{{.Config.Image}}"])
    return ContainerState(
        exists=True,
        running=bool(state.get("Running")),
        status=state.get("Status", ""),
        image=out2.strip() if code2 == 0 else "",
        started_at=state.get("StartedAt", ""),
    )


def image_info(tag: str = "forge-neo:latest") -> tuple[bool, str]:
    """(existe, tamaño legible). Cadena vacía si no se puede averiguar."""
    code, out, _ = _run(["docker", "image", "inspect", tag, "--format", "{{.Size}}"])
    if code != 0:
        return False, ""
    try:
        size = int(out.strip())
    except ValueError:
        return True, ""
    return True, _human_bytes(size)


# Lo que `docker compose build` mete en forge-neo:latest. Un commit que no toca
# esta lista (docs, GUI, semilla de extensions/) no deja la imagen vieja.
_IMAGE_INPUTS = (
    "Dockerfile",
    "entrypoint.sh",
    "ensure_config_then_launch.py",
    "patches",
    "builtin-extensions",
)
_SKIP_DIRS = {"__pycache__", ".git", "node_modules"}
_MESES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
# Docker escribe Created un instante después de leer el contexto.
_MTIME_SLACK_S = 2.0


def image_created(tag: str = "forge-neo:latest") -> datetime | None:
    """Fecha en que Docker terminó de construir la imagen, o None si no existe."""
    code, out, _ = _run(["docker", "image", "inspect", tag, "--format", "{{.Created}}"])
    if code != 0:
        return None
    return _parse_docker_time(out)


def _parse_docker_time(raw: str) -> datetime | None:
    """Created de Docker trae nanosegundos; datetime solo acepta microsegundos."""
    text = raw.strip().replace("Z", "+00:00")
    if not text:
        return None
    text = re.sub(r"\.(\d+)", lambda match: "." + match.group(1)[:6], text, count=1)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed


def newest_image_input(repo_root: Path) -> float | None:
    """mtime más reciente de los ficheros que entran en la imagen."""
    root = Path(repo_root)
    newest: float | None = None
    for relative in _IMAGE_INPUTS:
        path = root / relative
        if not path.exists():
            continue
        if path.is_file():
            newest = _later(newest, path.stat().st_mtime)
            continue
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = [name for name in dirnames if name not in _SKIP_DIRS]
            for name in filenames:
                try:
                    mtime = os.stat(os.path.join(dirpath, name)).st_mtime
                except OSError:
                    continue
                newest = _later(newest, mtime)
    return newest


def _later(current: float | None, candidate: float) -> float:
    if current is None or candidate > current:
        return candidate
    return current


def _format_local(moment: datetime) -> str:
    local = moment.astimezone()
    return f"{local.day} {_MESES[local.month - 1]} {local.year}, {local:%H:%M}"


def describe_image(
    exists: bool,
    created: datetime | None,
    inputs_mtime: float | None,
) -> tuple[bool, str, str]:
    """(conviene construir o reconstruir, subtítulo, fecha legible).

    Compara la imagen con los ficheros que el Dockerfile copia, no con la fecha
    del último commit: un cambio de documentación no pide otra imagen.
    """
    when = _format_local(created) if created is not None else ""
    if not exists:
        return (
            True,
            "Se va a construir forge-neo:latest desde este repositorio, con Forge Neo, "
            "los parches y las extensiones horneadas. Todavía no existe: la primera vez "
            "tarda 20-30 minutos.",
            "",
        )
    if created is None or inputs_mtime is None:
        return (
            False,
            "forge-neo:latest ya está en Docker, con Forge Neo, los parches y las "
            "extensiones horneadas. No pude comparar su fecha con esos ficheros: "
            "reconstrúyela solo si acabas de cambiar el Dockerfile, los parches o "
            "builtin-extensions.",
            when,
        )
    if inputs_mtime > created.timestamp() + _MTIME_SLACK_S:
        return (
            True,
            f"forge-neo:latest se construyó el {when}, pero el Dockerfile, los parches "
            "o las extensiones horneadas han cambiado después. Conviene reconstruirla.",
            when,
        )
    return (
        False,
        f"forge-neo:latest se construyó el {when} y, con los ficheros que hay ahora "
        "en este repositorio, no hace falta reconstruirla.",
        when,
    )


@dataclass(frozen=True)
class RemoteUpdate:
    """Qué dice el último fetch sobre la rama actual. No habla con la red."""

    known: bool = False
    upstream: str = ""
    behind: int = 0
    ahead: int = 0
    dirty: bool = False
    image_changes: tuple[str, ...] = ()
    can_update: bool = False
    advice: str = ""


def _remote(
    *,
    upstream: str,
    ahead: int,
    behind: int,
    dirty: bool,
    image_changes: tuple[str, ...],
    can_update: bool,
    advice: str,
) -> RemoteUpdate:
    return RemoteUpdate(
        known=True,
        upstream=upstream,
        ahead=ahead,
        behind=behind,
        dirty=dirty,
        image_changes=image_changes,
        can_update=can_update,
        advice=advice,
    )


def describe_remote(
    *,
    git_ok: bool,
    upstream: str,
    ahead: int,
    behind: int,
    dirty: bool,
    image_changes: tuple[str, ...],
    reason: str = "",
) -> RemoteUpdate:
    """Traduce el estado de git a la frase del paso y a si el pull es seguro.

    `can_update` exige las tres cosas a la vez: commits que entran en la imagen,
    árbol limpio (los ficheros sin seguimiento no cuentan) y avance rápido.
    """
    changes = tuple(image_changes)
    if not git_ok:
        return RemoteUpdate(advice=reason or "No pude consultar git en este directorio.")
    if not upstream:
        return RemoteUpdate(
            advice="Esta rama no sigue a un remoto. No hay una versión de la que traer commits.",
        )
    if reason:
        return _remote(
            upstream=upstream, ahead=ahead, behind=behind, dirty=dirty,
            image_changes=changes, can_update=False, advice=reason,
        )
    name = upstream
    if ahead and behind:
        return _remote(
            upstream=upstream, ahead=ahead, behind=behind, dirty=dirty, image_changes=changes,
            can_update=False,
            advice=(
                f"Tu rama y {name} han divergido. No traigo cambios: un pull no sería "
                "un avance rápido."
            ),
        )
    if behind and changes and dirty:
        return _remote(
            upstream=upstream, ahead=ahead, behind=behind, dirty=dirty, image_changes=changes,
            can_update=False,
            advice=(
                f"Según el último fetch, {name} tiene cambios que entran en la imagen, "
                "pero hay modificaciones locales. No traigo nada hasta que el árbol esté limpio."
            ),
        )
    if behind and changes and ahead == 0:
        return _remote(
            upstream=upstream, ahead=ahead, behind=behind, dirty=dirty, image_changes=changes,
            can_update=True,
            advice=(
                f"Según el último fetch, {name} tiene cambios que entran en la imagen. "
                "Puedes traerlos y reconstruir."
            ),
        )
    if behind:
        cuantos = "1 commit nuevo" if behind == 1 else f"{behind} commits nuevos"
        return _remote(
            upstream=upstream, ahead=ahead, behind=behind, dirty=dirty, image_changes=changes,
            can_update=False,
            advice=f"Según el último fetch, hay {cuantos} en {name} y no cambian la imagen.",
        )
    if ahead:
        return _remote(
            upstream=upstream, ahead=ahead, behind=behind, dirty=dirty, image_changes=changes,
            can_update=False,
            advice=f"Según el último fetch, esta rama va por delante de {name}. No hay nada que traer.",
        )
    return _remote(
        upstream=upstream, ahead=ahead, behind=behind, dirty=dirty, image_changes=changes,
        can_update=False,
        advice=f"Según el último fetch, {name} no tiene commits nuevos.",
    )


def remote_update(repo_root: Path) -> RemoteUpdate:
    """Lee HEAD, el upstream y el árbol. Hace falta un fetch previo para que esté al día."""
    root = str(Path(repo_root))
    code, out, err = _run(["git", "-C", root, "rev-parse", "--is-inside-work-tree"])
    if code == 127:
        return describe_remote(
            git_ok=False, upstream="", ahead=0, behind=0, dirty=False, image_changes=(),
            reason="Git no está instalado, así que no puedo buscar una versión nueva.",
        )
    if code != 0 or out.strip() != "true":
        return describe_remote(
            git_ok=False, upstream="", ahead=0, behind=0, dirty=False, image_changes=(),
            reason="Este directorio no es un repositorio git.",
        )

    code, out, _ = _run(["git", "-C", root, "rev-parse", "--abbrev-ref", "@{upstream}"])
    if code != 0:
        return describe_remote(
            git_ok=True, upstream="", ahead=0, behind=0, dirty=False, image_changes=(),
        )
    upstream = out.strip()

    status_code, status_out, _ = _run(["git", "-C", root, "status", "--porcelain"])
    dirty = status_code != 0 or any(
        line and not line.startswith("??") for line in status_out.splitlines()
    )

    count_code, count_out, _ = _run(
        ["git", "-C", root, "rev-list", "--left-right", "--count", "HEAD...@{upstream}"]
    )
    parts = count_out.split() if count_code == 0 else []
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        return describe_remote(
            git_ok=True, upstream=upstream, ahead=0, behind=0, dirty=dirty, image_changes=(),
            reason=f"No pude comparar esta rama con {upstream}.",
        )
    ahead, behind = int(parts[0]), int(parts[1])

    diff_code, diff_out, _ = _run(
        ["git", "-C", root, "diff", "--name-only", "HEAD..@{upstream}", "--", *_IMAGE_INPUTS]
    )
    changes = tuple(diff_out.splitlines()) if diff_code == 0 else ()
    if diff_code != 0:
        return describe_remote(
            git_ok=False, upstream=upstream, ahead=ahead, behind=behind, dirty=dirty,
            image_changes=(), reason=f"No pude ver qué ficheros trae {upstream}.",
        )
    return describe_remote(
        git_ok=True,
        upstream=upstream,
        ahead=ahead,
        behind=behind,
        dirty=dirty,
        image_changes=changes,
    )


def _human_bytes(num: int) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


# --- GPU --------------------------------------------------------------------


@dataclass(frozen=True)
class GpuState:
    available: bool = False
    name: str = ""
    vram_mb: int = 0
    driver: str = ""
    cuda: str = ""
    detail: str = ""
    persistenced: bool = False

    @property
    def profile_hint(self) -> str:
        """Qué perfil elegiría `make` con esta VRAM (espejo de `resolve_vram`)."""
        if not self.available:
            return ""
        if self.vram_mb >= 20000:
            return "high"
        if self.vram_mb >= 12000:
            return "normal"
        return "8gb"


def nvidia_runtime_present() -> bool:
    """True si `docker info` tiene registrado el runtime `nvidia`.

    No es lo mismo que `nvidia-persistenced`: el daemon solo evita un fallo al
    arrancar la GPU; el runtime es lo que monta el dispositivo dentro del
    contenedor.
    """
    code, out, _ = _run(["docker", "info", "--format", "{{json .Runtimes}}"])
    if code != 0 or not out.strip():
        return False
    try:
        runtimes = json.loads(out)
    except json.JSONDecodeError:
        return False
    return isinstance(runtimes, dict) and "nvidia" in runtimes


def gpu_state() -> GpuState:
    code, out, err = _run(
        [
            "nvidia-smi",
            "--query-gpu=name,memory.total,driver_version",
            "--format=csv,noheader,nounits",
        ]
    )
    if code != 0:
        detail = "No se pudo consultar la GPU con nvidia-smi."
        # nvidia-smi escribe este fallo en stdout, no en stderr: hay que mirar
        # los dos o el usuario se queda con un mensaje genérico.
        combined = f"{err or ''}\n{out or ''}".lower()
        if "driver/library version mismatch" in combined:
            detail = (
                "El driver cargado en memoria no coincide con el instalado en disco. "
                "El módulo no se recarga en caliente mientras el escritorio usa la GPU: "
                "hay que reiniciar la máquina."
            )
        elif code == 18:
            detail = "nvidia-smi arrancó pero no pudo hablar con el driver (código 18)."
        return GpuState(detail=detail)
    first = out.strip().splitlines()[0] if out.strip() else ""
    parts = [p.strip() for p in first.split(",")]
    if len(parts) < 3:
        return GpuState(detail="nvidia-smi devolvió un formato inesperado.")
    try:
        vram = int(float(parts[1]))
    except ValueError:
        vram = 0
    persistenced = Path("/run/nvidia-persistenced/socket").exists()
    return GpuState(
        available=True,
        name=parts[0],
        vram_mb=vram,
        driver=parts[2],
        persistenced=persistenced,
        detail=f"{parts[0]} · {vram} MB · driver {parts[2]}",
    )


# --- .env y rutas -----------------------------------------------------------


@dataclass(frozen=True)
class ProjectPaths:
    data_path: Path
    extensions_path: Path
    models_dir: Path
    checkpoints_dir: Path
    text_encoders_dir: Path
    loras_dir: Path
    controlnet_dir: Path
    vae_dir: Path

    def as_rows(self) -> list[tuple[str, Path, str]]:
        """(etiqueta, ruta, para qué sirve) para pintar en la vista de modelos."""
        return [
            ("Checkpoints", self.checkpoints_dir, "El modelo principal (.safetensors)"),
            ("Text encoder", self.text_encoders_dir, "Qwen3-VL, para las referencias de Krea 2"),
            ("LoRA", self.loras_dir, "Identity Edit y estilos"),
            ("VAE", self.vae_dir, "Decodifica la imagen final de Krea 2"),
            ("ControlNet", self.controlnet_dir, "Depth / Pose de Krea 2"),
            ("Salidas", self.data_path / "output", "Las imágenes que generes"),
        ]


def first_install_paths(repo_root: Path) -> tuple[Path, Path]:
    """Carpetas de la primera instalación: `models` y `extensions` junto al repo.

    Son absolutas para que no dependan del directorio desde el que se arranque
    la GUI o `make`. Compose, si no hay `.env`, sigue cayendo a
    `/workspace/forge-data` (RunPod).
    """
    root = Path(repo_root).resolve()
    return root / "models", root / "extensions"


def _against_repo(value: str, repo_root: Path) -> Path:
    """Una ruta relativa del `.env` se ancla al repo, no al cwd del proceso."""
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path(repo_root).resolve() / path
    return path


def project_paths(env: EnvFile, repo_root: Path) -> ProjectPaths:
    """Resuelve las rutas del .env. Si faltan, usa las de la primera instalación."""
    values = env.values()
    data_default, extensions_default = first_install_paths(repo_root)
    data = _against_repo(values.get("DATA_PATH", str(data_default)), repo_root)
    extensions = _against_repo(values.get("EXTENSIONS_PATH", str(extensions_default)), repo_root)
    models = data / values.get("MODELS_SUBDIR", "models")
    return ProjectPaths(
        data_path=data,
        extensions_path=extensions,
        models_dir=models,
        checkpoints_dir=models / values.get("CHECKPOINT_SUBDIR", "Stable-diffusion"),
        text_encoders_dir=models / values.get("TEXT_ENCODER_SUBDIR", "text_encoder"),
        loras_dir=models / "Lora",
        controlnet_dir=models / "ControlNet" / "Krea2",
        vae_dir=models / "VAE",
    )


# Lo que cuenta como "un modelo" en cada carpeta.
MODEL_SUFFIXES = (".safetensors", ".gguf")


@dataclass
class Asset:
    key: str
    title: str
    path: Path
    what: str
    how: str
    # Pesos que la vista ofrece descargar en esta carpeta.
    downloads: tuple[Download, ...] = ()
    # True: se ofrecen solo si la carpeta no tiene ningún modelo.
    # False: se ofrece cada fichero que todavía no esté.
    offer_only_if_empty: bool = True

    def present(self) -> list[Path]:
        """Modelos de la carpeta y sus subcarpetas, siguiendo enlaces simbólicos."""
        if not self.path.is_dir():
            return []
        found: list[Path] = []
        seen: set[str] = set()
        for dirpath, dirnames, filenames in os.walk(self.path, followlinks=True):
            real = os.path.realpath(dirpath)
            if real in seen:  # un enlace que apunta hacia arriba haría un bucle
                dirnames[:] = []
                continue
            seen.add(real)
            for name in filenames:
                if name.lower().endswith(MODEL_SUFFIXES):
                    found.append(Path(dirpath) / name)
        return sorted(found)

    def file_count(self) -> int:
        return len(self.present())

    def offered(self) -> list[tuple[Download, bool]]:
        """(descarga, ya está el fichero) de lo que se puede ofrecer ahora."""
        if not self.downloads:
            return []
        if self.offer_only_if_empty and self.file_count():
            return []
        return [(item, (self.path / item.filename).exists()) for item in self.downloads]


def assets(paths: ProjectPaths) -> list[Asset]:
    return [
        Asset(
            key="checkpoint",
            title="Modelos",
            path=paths.checkpoints_dir,
            what="El modelo que dibuja. Sin él no se genera nada.",
            how="Si no tienes ninguno, descarga Krea2 int4 convrot.",
            downloads=downloads.CHECKPOINT,
        ),
        Asset(
            key="text_encoder",
            title="Text encoder",
            path=paths.text_encoders_dir,
            what="Qwen3-VL: lee el prompt y las imágenes de referencia de Moodboard e Identity Edit.",
            how="Si no tienes ninguno, descarga la versión int4 convrot.",
            downloads=downloads.TEXT_ENCODER,
        ),
        Asset(
            key="lora",
            title="LoRA de Identity Edit",
            path=paths.loras_dir,
            what="Mantiene la misma cara (Identity) o edita la imagen de referencia (General).",
            how="Opcional. r64 y r128 pesan menos que la versión completa.",
            downloads=downloads.LORA,
            offer_only_if_empty=False,
        ),
        Asset(
            key="vae",
            title="VAE",
            path=paths.vae_dir,
            what="Convierte el resultado del modelo en la imagen final.",
            how="Si no tienes ninguno, descarga el VAE de Qwen Image.",
            downloads=downloads.VAE,
        ),
        Asset(
            key="controlnet",
            title="ControlNet",
            path=paths.controlnet_dir,
            what="Controla la composición con un mapa de profundidad o un esqueleto.",
            how="Opcional. Son ~862 MB; descárgalos con el navegador.",
        ),
    ]


# --- Vista agregada ---------------------------------------------------------


@dataclass
class Snapshot:
    docker: DockerState
    container: ContainerState
    gpu: GpuState
    paths: ProjectPaths
    env_exists: bool
    image_exists: bool = False
    image_size: str = ""
    image_created: str = ""
    image_rebuild: bool = False
    image_advice: str = ""
    remote: RemoteUpdate = field(default_factory=RemoteUpdate)
    sage_image_exists: bool = False
    nvidia_runtime: bool = False
    assets: list[Asset] = field(default_factory=list)

    @property
    def ready_to_start(self) -> bool:
        return self.docker.daemon_ok and self.image_exists

    @property
    def webui_url(self) -> str:
        return "http://localhost:7860"


def snapshot(env: EnvFile, repo_root: Path) -> Snapshot:
    docker = docker_state()
    paths = project_paths(env, repo_root)
    image_exists, image_size = image_info()
    created = image_created() if image_exists else None
    inputs_mtime = newest_image_input(repo_root) if image_exists else None
    rebuild, advice, created_label = describe_image(image_exists, created, inputs_mtime)
    remote = remote_update(repo_root)
    sage_exists, _ = image_info("forge-neo:sage")
    return Snapshot(
        docker=docker,
        container=container_state(),
        gpu=gpu_state(),
        paths=paths,
        env_exists=env.exists(),
        image_exists=image_exists,
        image_size=image_size,
        image_created=created_label,
        image_rebuild=rebuild,
        image_advice=advice,
        remote=remote,
        sage_image_exists=sage_exists,
        nvidia_runtime=nvidia_runtime_present(),
        assets=assets(paths),
    )
