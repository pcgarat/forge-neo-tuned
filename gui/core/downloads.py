"""Descarga de los pesos que ofrece la vista de modelos.

El navegador solo puede pedir un `id` de este catálogo: la URL y el nombre del
fichero los pone el servidor, y la carpeta de destino sale del estado. Así una
web ajena no puede convertir la GUI en un descargador de cualquier cosa a
cualquier ruta.

Cada descarga va a `<nombre>.part` y se renombra al terminar: un fichero a
medias nunca cuenta como modelo ni lo carga Forge.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

CHUNK = 1 << 20
TIMEOUT = 60
# Margen para no dejar el disco a cero bytes.
FREE_MARGIN = 512 * 1024 * 1024
USER_AGENT = "forge-neo-gui"


@dataclass(frozen=True)
class Download:
    id: str
    label: str
    url: str
    filename: str
    size: str = ""


def _hf(repo: str, path: str) -> str:
    return f"https://huggingface.co/{repo}/resolve/main/{path}?download=true"


CHECKPOINT = (
    Download(
        id="krea2-int4-convrot",
        label="Krea2 int4 convrot",
        url=_hf("milo01/INT4-Convrot-Comfy-Models", "krea2_turbo-int4_convrot.safetensors"),
        filename="krea2_turbo-int4_convrot.safetensors",
        size="6,4 GB",
    ),
)

TEXT_ENCODER = (
    Download(
        id="qwen3vl-4b-int4-convrot",
        label="Merserk/qwen3vl-4b-int4-convrot",
        url=_hf("Merserk/qwen3vl-4b-int4-convrot", "qwen3vl_4b_int4_convrot.safetensors"),
        filename="qwen3vl_4b_int4_convrot.safetensors",
        size="2,6 GB",
    ),
)

_IDENTITY_REPO = "conradlocke/krea2-identity-edit"
LORA = tuple(
    Download(
        id=f"krea2-{kind}-edit-v2{suffix.replace('_', '-')}",
        label=f"{kind.capitalize()} Edit v2 · {rank}",
        url=_hf(_IDENTITY_REPO, f"krea2_{kind}_edit_v2{suffix}.safetensors"),
        filename=f"krea2_{kind}_edit_v2{suffix}.safetensors",
        size=size,
    )
    for kind in ("identity", "general")
    for suffix, rank, size in (("_r64", "r64", "440 MB"), ("_r128", "r128", "870 MB"), ("", "completo", "1,7 GB"))
)

VAE = (
    Download(
        id="qwen-image-vae",
        label="Comfy-Org/Krea-2 · qwen_image_vae",
        url=_hf("Comfy-Org/Krea-2", "vae/qwen_image_vae.safetensors"),
        filename="qwen_image_vae.safetensors",
        size="243 MB",
    ),
)

CATALOG: dict[str, Download] = {item.id: item for item in (*CHECKPOINT, *TEXT_ENCODER, *LORA, *VAE)}


class Cancelled(Exception):
    pass


@dataclass
class Job:
    item: Download
    dest: Path
    status: str = "running"  # running | done | error | cancelled
    received: int = 0
    total: int = 0
    error: str = ""
    started_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event)

    @property
    def running(self) -> bool:
        return self.status == "running"

    def as_dict(self) -> dict:
        return {
            "id": self.item.id,
            "label": self.item.label,
            "status": self.status,
            "received": self.received,
            "total": self.total,
            "error": self.error,
        }


class Downloader:
    """Descargas en hilos, una por fichero. El estado lo lee el sondeo de la UI."""

    def __init__(self, opener=urllib.request.urlopen):
        self._opener = opener
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}

    @property
    def active(self) -> bool:
        with self._lock:
            return any(job.running for job in self._jobs.values())

    def snapshot(self) -> dict[str, dict]:
        with self._lock:
            return {key: job.as_dict() for key, job in self._jobs.items()}

    def start(self, item: Download, dest_dir: Path) -> Job:
        final = Path(dest_dir) / item.filename
        with self._lock:
            current = self._jobs.get(item.id)
            if current is not None and current.running:
                raise RuntimeError(f"{item.label} ya se está descargando")
            if final.exists():
                raise RuntimeError(f"{item.filename} ya está en {dest_dir}")
            job = Job(item=item, dest=final)
            self._jobs[item.id] = job
        threading.Thread(target=self._run, args=(job,), daemon=True).start()
        return job

    def cancel(self, download_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(download_id)
            if job is None or not job.running:
                return False
            job.cancel_event.set()
            return True

    def _run(self, job: Job) -> None:
        part = job.dest.with_name(job.dest.name + ".part")
        try:
            job.dest.parent.mkdir(parents=True, exist_ok=True)
            request = urllib.request.Request(job.item.url, headers={"User-Agent": USER_AGENT})
            with self._opener(request, timeout=TIMEOUT) as response:
                job.total = int(response.headers.get("Content-Length") or 0)
                free = shutil.disk_usage(job.dest.parent).free
                if job.total and free < job.total + FREE_MARGIN:
                    raise OSError(
                        f"no hay sitio: hacen falta {_gb(job.total)} y quedan {_gb(free)} libres"
                    )
                with open(part, "wb") as fh:
                    while True:
                        if job.cancel_event.is_set():
                            raise Cancelled()
                        chunk = response.read(CHUNK)
                        if not chunk:
                            break
                        fh.write(chunk)
                        job.received += len(chunk)
            if job.total and job.received != job.total:
                raise OSError("la descarga se cortó antes de terminar")
            os.replace(part, job.dest)
            job.status = "done"
        except Cancelled:
            part.unlink(missing_ok=True)
            job.status = "cancelled"
        except Exception as exc:  # noqa: BLE001 - la UI necesita un mensaje legible
            part.unlink(missing_ok=True)
            job.error = _describe(exc)
            job.status = "error"


def _gb(size: int) -> str:
    return f"{size / 1024**3:.1f} GB"


def _describe(exc: Exception) -> str:
    code = getattr(exc, "code", None)
    if code in (401, 403):
        return f"Hugging Face respondió {code}: el repositorio pide aceptar la licencia o iniciar sesión."
    if code == 404:
        return "Hugging Face respondió 404: el fichero ya no está en esa dirección."
    reason = getattr(exc, "reason", None)
    if reason:
        return f"sin conexión con Hugging Face ({reason})"
    return str(exc) or type(exc).__name__
