"""Requisitos del sistema: qué hace falta, por qué, y cómo se arregla.

Ninguno se instala desde la GUI. El objetivo es que alguien que abre la app por
primera vez sepa en diez segundos qué le falta y cuál es el comando exacto; el
`sudo` lo ejecuta él en su terminal.

Niveles:
  - `blocking`: sin esto no se puede instalar ni arrancar.
  - `degraded`: se puede arrancar, pero algo no va a funcionar.
  - `info`: informativo.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass

from .state import Snapshot


@dataclass(frozen=True)
class Requirement:
    key: str
    title: str
    ok: bool
    level: str  # blocking | degraded | info
    why: str  # por qué importa
    fix: str = ""  # comando o acción concreta
    fix_docs: str = ""  # URL si el arreglo está documentado

    @property
    def blocking(self) -> bool:
        return self.level == "blocking" and not self.ok


def evaluate(snap: Snapshot) -> list[Requirement]:
    reqs: list[Requirement] = []

    # Docker instalado y hablando.
    if not snap.docker.installed:
        reqs.append(
            Requirement(
                key="docker",
                title="Docker Engine",
                ok=False,
                level="blocking",
                why="Todo el proyecto corre dentro de un contenedor. Sin Docker no hay nada.",
                fix="make install-docker",
                fix_docs="https://docs.docker.com/engine/install/ubuntu/",
            )
        )
    elif snap.docker.permission_denied:
        reqs.append(
            Requirement(
                key="docker",
                title="Permiso sobre el socket de Docker",
                ok=False,
                level="blocking",
                why=(
                    "Docker está instalado, pero tu usuario no está en el grupo 'docker'. "
                    "Es el fallo más habitual tras instalarlo."
                ),
                fix="sudo usermod -aG docker $USER y vuelve a iniciar sesión",
            )
        )
    else:
        reqs.append(
            Requirement(
                key="docker",
                title="Docker Engine",
                ok=snap.docker.daemon_ok,
                level="blocking",
                why="Todo el proyecto corre dentro de un contenedor.",
                fix="Arranca el daemon: sudo systemctl start docker",
            )
        )

    # Docker Compose plugin.
    reqs.append(
        Requirement(
            key="compose",
            title="Docker Compose (plugin v2)",
            ok=snap.docker.compose_ok,
            level="blocking",
            why="El arranque se describe en docker-compose.yml y lo ejecuta 'docker compose'.",
            fix="make install-docker instala el plugin docker-compose-plugin",
            fix_docs="https://docs.docker.com/compose/install/linux/",
        )
    )

    # GPU.
    if snap.gpu.available:
        detail = snap.gpu.detail
        if not snap.gpu.persistenced:
            reqs.append(
                Requirement(
                    key="persistenced",
                    title="nvidia-persistenced",
                    ok=False,
                    level="degraded",
                    why=(
                        "El contenedor necesita el socket de nvidia-persistenced para ver "
                        "la GPU. Sin él, 'docker compose up' falla con un error poco claro."
                    ),
                    fix="sudo systemctl enable --now nvidia-persistenced",
                )
            )
        reqs.append(
            Requirement(
                key="gpu",
                title="GPU NVIDIA",
                ok=True,
                level="blocking",
                why=f"{detail}. Con esta VRAM, el perfil automático es '{snap.gpu.profile_hint}'.",
            )
        )
    else:
        reqs.append(
            Requirement(
                key="gpu",
                title="GPU NVIDIA",
                ok=False,
                level="blocking",
                why=snap.gpu.detail or "No se detecta ninguna GPU NVIDIA utilizable.",
                # El mensaje ya explica la causa concreta; el comando solo tiene
                # sentido cuando el problema es que falta el driver.
                fix=(
                    "sudo reboot"
                    if "no coincide" in (snap.gpu.detail or "")
                    else "Comprueba el driver con: nvidia-smi"
                ),
                fix_docs="https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/",
            )
        )

    # El runtime `nvidia` de Docker, no el daemon de persistencia: son cosas distintas.
    toolkit_ok = snap.nvidia_runtime
    reqs.append(
        Requirement(
            key="toolkit",
            title="NVIDIA Container Toolkit",
            ok=toolkit_ok,
            level="degraded",
            why=(
                "Docker tiene el runtime nvidia, que monta la GPU dentro del contenedor."
                if toolkit_ok
                else (
                    "Docker no tiene registrado el runtime nvidia. Sin él el contenedor "
                    "arranca sin GPU y Forge falla al cargar el modelo."
                )
            ),
            fix=(
                "Si no lo tienes, instálalo así y reinicia Docker:\n"
                "sudo apt-get install -y nvidia-container-toolkit\n"
                "sudo nvidia-ctk runtime configure --runtime=docker\n"
                "sudo systemctl restart docker"
            ),
            fix_docs="https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html",
        )
    )

    # Fichero .env.
    reqs.append(
        Requirement(
            key="env",
            title="Fichero .env",
            ok=snap.env_exists,
            level="blocking",
            why="Guarda las rutas de datos y el usuario con el que corre el contenedor.",
            fix="El asistente de instalación lo crea a partir de .env.example",
        )
    )

    # Imagen construida.
    reqs.append(
        Requirement(
            key="image",
            title="Imagen forge-neo",
            ok=snap.image_exists,
            level="blocking",
            why=(
                f"Ya existe ({snap.image_size})." if snap.image_exists
                else "Es el contenedor con Forge Neo y las extensiones horneadas."
            ),
            fix="El asistente de instalación la construye (20-30 min la primera vez)",
        )
    )

    # Espacio en disco: la imagen + modelos piden bastante.
    free_gb = _free_gb(snap.paths.data_path)
    if free_gb is not None:
        ok = free_gb >= 40
        reqs.append(
            Requirement(
                key="disk",
                title="Espacio en disco",
                ok=ok,
                level="degraded",
                why=(
                    f"Quedan {free_gb:.0f} GB libres donde van los datos. "
                    "La imagen ocupa ~12 GB y los modelos de Krea 2, decenas de GB."
                ),
                fix="Libera espacio antes de descargar modelos",
            )
        )

    return reqs


def blockers(reqs: list[Requirement]) -> list[Requirement]:
    return [req for req in reqs if req.blocking]


def _free_gb(path) -> float | None:
    probe = path
    while True:
        try:
            usage = shutil.disk_usage(probe)
        except OSError:
            parent = probe.parent
            if parent == probe:
                return None
            probe = parent
            continue
        return usage.free / (1024**3)


def daemon_hint() -> str:
    """Texto para entornos sin systemd (WSL), donde 'systemctl' no existe."""
    return "En WSL2 sin systemd, arranca el daemon a mano: sudo dockerd &" if os.environ.get("WSL_DISTRO_NAME") else ""
