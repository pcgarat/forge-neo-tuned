"""Seguimiento del log del contenedor, en vivo.

`make up` termina en cuanto el contenedor levanta (la GUI arranca con
BENCH_DETACH=1), así que el runner de tareas se queda sin líneas justo cuando
Forge empieza a escupir las suyas. Esto abre `docker logs --follow` aparte y
alimenta otro buffer que la consola puede enseñar.

Un solo proceso: el nombre del contenedor es fijo y tener varios seguimientos
abiertos solo gasta memoria en balde. Al arrancar uno nuevo se cierra el
anterior y se empieza con su log completo.
"""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path

from .line_buffer import LineBuffer


class LogFollower:
    def __init__(self, container: str = "forge-neo", limit: int = 6000):
        self.container = container
        self.buffer = LineBuffer(limit)
        self._proc: subprocess.Popen[str] | None = None
        # Cada arranque sube la generación: el hilo viejo, si sigue vivo un
        # instante, ya no escribe en el buffer del nuevo.
        self._generation = 0

    @property
    def running(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def start(self, cwd: Path | None = None) -> bool:
        """Abre el seguimiento. Devuelve False si docker no está disponible."""
        self.stop()
        self.buffer.reset()
        self._generation += 1
        try:
            proc = subprocess.Popen(
                ["docker", "logs", "--follow", "--tail", "200", self.container],
                cwd=str(cwd) if cwd else None,
                stdout=subprocess.PIPE,
                # Docker escribe el stderr del contenedor por su propia salida y
                # no lo separa: se pide junto para no perder trazas de Forge.
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
        except (FileNotFoundError, OSError):
            return False
        self._proc = proc
        threading.Thread(
            target=self._pump,
            args=(proc, self._generation),
            daemon=True,
            name="forge-neo-gui-logs",
        ).start()
        return True

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(os.getpgid(proc.pid), 15)
        except (ProcessLookupError, PermissionError):
            try:
                proc.terminate()
            except ProcessLookupError:
                pass

    def _pump(self, proc: subprocess.Popen[str], generation: int) -> None:
        stream = proc.stdout
        if stream is None:
            return
        # Al matar el proceso se cierra la tubería y el bucle sale solo: no hace
        # falta un evento de cancelación que interrumpa una lectura bloqueada.
        try:
            for raw in stream:
                if generation != self._generation:
                    break
                self.buffer.append("stdout", raw.rstrip("\n"))
                self.buffer.trim()
        finally:
            stream.close()
            # Recoger el hijo aquí, y no en `stop`, evita zombis sin bloquear el
            # sondeo del navegador con una espera.
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
