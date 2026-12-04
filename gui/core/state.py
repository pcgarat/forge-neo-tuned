"""Lectura del estado real de la máquina: Docker, GPU, .env y modelos.

Todo son lecturas: `docker ps` (no privilegiado gracias al grupo docker),
`nvidia-smi`, `stat` de ficheros. Nada escribe y nada usa sudo.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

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

    def as_rows(self) -> list[tuple[str, Path, str]]:
        """(etiqueta, ruta, para qué sirve) para pintar en la vista de modelos."""
        return [
            ("Checkpoints", self.checkpoints_dir, "El modelo principal (.safetensors)"),
            ("Text encoder", self.text_encoders_dir, "Qwen3-VL, para las referencias de Krea 2"),
            ("LoRA", self.loras_dir, "Identity Edit y estilos"),
            ("ControlNet", self.controlnet_dir, "Depth / Pose de Krea 2"),
            ("Salidas", self.data_path / "output", "Las imágenes que generes"),
        ]


def project_paths(env: EnvFile, repo_root: Path) -> ProjectPaths:
    """Resuelve las rutas del .env con los mismos defaults que docker-compose.yml."""
    values = env.values()
    data = Path(values.get("DATA_PATH", "/workspace/forge-data")).expanduser()
    extensions = Path(values.get("EXTENSIONS_PATH", str(data / "extensions"))).expanduser()
    models = data / values.get("MODELS_SUBDIR", "models")
    return ProjectPaths(
        data_path=data,
        extensions_path=extensions,
        models_dir=models,
        checkpoints_dir=models / values.get("CHECKPOINT_SUBDIR", "Stable-diffusion"),
        text_encoders_dir=models / values.get("TEXT_ENCODER_SUBDIR", "text_encoder"),
        loras_dir=models / "Lora",
        controlnet_dir=models / "ControlNet" / "Krea2",
    )


@dataclass
class Asset:
    title: str
    path: Path
    what: str
    how: str
    # Extensiones que cuentan como "hay algo aquí".
    patterns: tuple[str, ...] = ("*.safetensors", "*.ckpt", "*.pt", "*.pth", "*.gguf")

    def present(self) -> list[Path]:
        if not self.path.is_dir():
            return []
        found: list[Path] = []
        for pattern in self.patterns:
            found.extend(sorted(self.path.glob(pattern)))
        return found

    def file_count(self) -> int:
        return len(self.present())


def assets(paths: ProjectPaths) -> list[Asset]:
    return [
        Asset(
            title="Checkpoint de Krea 2",
            path=paths.checkpoints_dir,
            what="El modelo que dibuja. Sin él no se genera nada.",
            how="Descárgalo en tu navegador y suéltalo en esta carpeta.",
        ),
        Asset(
            title="Text encoder Qwen3-VL",
            path=paths.text_encoders_dir,
            what="Lee las imágenes de referencia de Moodboard e Identity Edit.",
            how="Necesario solo si vas a usar referencias.",
        ),
        Asset(
            title="LoRA de Identity Edit",
            path=paths.loras_dir,
            what="Mantiene la misma cara entre imágenes.",
            how="Opcional; solo para Identity Edit.",
        ),
        Asset(
            title="ControlNet Depth / Pose",
            path=paths.controlnet_dir,
            what="Controla la composición con un mapa de profundidad o un esqueleto.",
            how="Opcional. Son ~862 MB.",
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
    sage_exists, _ = image_info("forge-neo:sage")
    return Snapshot(
        docker=docker,
        container=container_state(),
        gpu=gpu_state(),
        paths=paths,
        env_exists=env.exists(),
        image_exists=image_exists,
        image_size=image_size,
        sage_image_exists=sage_exists,
        nvidia_runtime=nvidia_runtime_present(),
        assets=assets(paths),
    )
