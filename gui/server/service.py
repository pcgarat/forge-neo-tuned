"""Estado compartido del servidor: contexto, tareas y registro de salida.

Un solo `Service` por proceso. La UI web es de un usuario y un escritorio, así
que no hay concurrencia real que gestionar: se serializa la ejecución de
comandos y el resto es leer estado.

Esto **no** es un servidor multiusuario. Escucha en 127.0.0.1, valida el Host y
exige un testigo de sesión en cada escritura (ver `server.py`).
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..core import state
from ..core.commands import Command, Repo
from ..core.downloads import Downloader
from ..core.env_file import EnvFile
from ..core.runner import Runner


@dataclass
class Task:
    """Un comando en marcha o terminado, con su salida acumulada."""

    id: str
    command: Command
    title: str
    started_at: float
    lines: list[dict] = field(default_factory=list)
    dropped: int = 0
    finished_at: float | None = None
    returncode: int | None = None
    cancelled: bool = False
    # Si el comando sale bien, se lanza este otro sobre la misma tarea.
    follow_up: Command | None = None

    @property
    def running(self) -> bool:
        return self.finished_at is None

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.cancelled

    def append(self, stream: str, text: str) -> None:
        self.lines.append({"stream": stream, "text": text})

    def trim(self, limit: int) -> None:
        """Recorta por delante y recuerda cuántas líneas se perdieron.

        El cliente pide `since` como índice absoluto. Si se borra el principio
        sin contarlo, un cliente que ya iba al día se queda mudo: su cursor
        cae más allá del buffer recortado.
        """
        overflow = len(self.lines) - limit
        if overflow > 0:
            del self.lines[:overflow]
            self.dropped += overflow

    def view_since(self, since: int) -> tuple[list[dict], int]:
        start = max(0, since - self.dropped)
        return self.lines[start:], self.dropped + len(self.lines)


MAX_LINES = 6000


class Service:
    def __init__(self, repo_root: Path):
        self.repo = Repo(repo_root)
        self.env = EnvFile(self.repo.env_file)
        self.token = secrets.token_urlsafe(24)
        self._runner = Runner()
        self.downloads = Downloader()
        self._lock = threading.Lock()
        self._task: Task | None = None
        self._last_snapshot: state.Snapshot | None = None
        self._last_snapshot_at = 0.0

    # --- estado ------------------------------------------------------------

    def snapshot(self, force: bool = False) -> state.Snapshot:
        """Estado real de la máquina, cacheado un segundo.

        `docker inspect` + `nvidia-smi` tardan; el navegador consulta cada dos
        segundos y no tiene sentido repetir la consulta en cada petición.
        """
        now = time.monotonic()
        if force or self._last_snapshot is None or now - self._last_snapshot_at > 1.0:
            self._last_snapshot = state.snapshot(self.env, self.repo.root)
            self._last_snapshot_at = now
        return self._last_snapshot

    @property
    def task(self) -> Task | None:
        return self._task

    @property
    def busy(self) -> bool:
        task = self._task
        return task is not None and task.running

    # --- ejecución ---------------------------------------------------------

    def run(
        self,
        command: Command,
        title: str | None = None,
        follow_up: Command | None = None,
    ) -> Task:
        """Lanza un comando. Solo uno a la vez: el build compite por CPU y disco.

        `follow_up` se ejecuta sobre la misma tarea si el primero termina bien.
        Así un pull y el build comparten log y el cliente no pierde el cursor.
        """
        with self._lock:
            if self.busy:
                raise RuntimeError("ya hay un comando en marcha")
            task = Task(
                id=secrets.token_hex(4),
                command=command,
                title=title or command.title,
                started_at=time.time(),
                follow_up=follow_up,
            )
            self._task = task
            self._start_runner(task, command)
            return task

    def _start_runner(self, task: Task, command: Command) -> None:
        self._runner.start(
            command.argv,
            command.cwd,
            on_line=lambda line: self._on_line(task, line),
            on_done=lambda result: self._on_done(task, result),
            env=command.env or None,
        )

    def exclusive(self, fn):
        """Ejecuta `fn` solo si no hay un comando en marcha, bajo el mismo candado.

        Borrar el árbol de datos fuera de este candado se cruza con un `up -d`
        que acaba de montar esa carpeta.
        """
        with self._lock:
            if self.busy:
                raise RuntimeError("ya hay un comando en marcha")
            return fn()

    def _on_line(self, task: Task, line) -> None:
        task.append(line.stream, line.text)
        task.trim(MAX_LINES)

    def _on_done(self, task: Task, result) -> None:
        follow: Command | None = None
        with self._lock:
            if self._task is not task:
                return
            task.returncode = result.returncode
            task.cancelled = result.cancelled
            follow = task.follow_up
            task.follow_up = None
            if result.returncode != 0 or result.cancelled or follow is None:
                task.finished_at = time.time()
                follow = None
        if follow is None:
            return
        task.append("stdout", "Cambios traídos. Empieza la construcción de forge-neo:latest.")
        try:
            self._start_runner(task, follow)
        except RuntimeError as exc:
            task.append("stderr", str(exc))
            task.finished_at = time.time()
            task.returncode = 1

    def cancel(self) -> bool:
        with self._lock:
            if not self.busy:
                return False
        return self._runner.cancel()
