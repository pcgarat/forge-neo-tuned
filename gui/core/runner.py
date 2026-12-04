"""Runner de comandos con salida en streaming.

Un `docker compose build` tarda 20-30 minutos y escupe cientos de líneas. Si se
ejecuta en el hilo de GTK, la ventana se queda congelada; si se lanza sin más,
la salida se pierde.

Diseño: un hilo por comando, que lee stdout y stderr por separado y entrega cada
línea a un callback. El callback **no** puede tocar widgets de GTK desde ese
hilo; la UI pasa `GLib.idle_add`. Aquí no se importa GLib a propósito, para
poder testear el runner sin display.
"""

from __future__ import annotations

import os
import queue
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, TextIO

# Cuántas líneas se guardan para poder enseñar el final si algo falla. Un build
# largo produce decenas de miles; el resto se descarta en memoria, no en pantalla.
MAX_BUFFERED_LINES = 4000


@dataclass
class Result:
    returncode: int
    duration_s: float
    cancelled: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.cancelled


@dataclass
class Line:
    text: str
    stream: str  # "stdout" | "stderr"


LineCallback = Callable[[Line], None]
DoneCallback = Callable[[Result], None]


class Runner:
    """Lanza un comando y deja que la UI se suscriba a su salida.

    Uso típico:
        runner = Runner()
        runner.start(cmd.argv, cmd.cwd, on_line=..., on_done=...)
        ...
        runner.cancel()   # envía SIGINT, como Ctrl+C
    """

    def __init__(self) -> None:
        self._proc: subprocess.Popen[str] | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self.lines: list[Line] = []

    # --- estado ------------------------------------------------------------

    @property
    def running(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def cancel(self) -> bool:
        """Como Ctrl+C: SIGINT al grupo de procesos.

        `docker compose build` lanza hijos; con SIGINT al grupo (start_new_session)
        se para todo, no solo el padre. Devuelve False si ya no hay proceso.
        """
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                return False
            self._cancel.set()
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGINT)
            except (ProcessLookupError, PermissionError):
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
            return True

    def wait(self, timeout: float | None = None) -> bool:
        """Bloquea hasta que termine. Para tests y para el cierre de la app."""
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    # --- ejecución ---------------------------------------------------------

    def start(
        self,
        argv: list[str],
        cwd: Path,
        on_line: LineCallback | None = None,
        on_done: DoneCallback | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        if self.running:
            raise RuntimeError("ya hay un comando en marcha")
        self._cancel.clear()
        self.lines = []

        # Se hereda el entorno (PATH, HOME) y se añade lo que pida el comando.
        child_env = dict(os.environ)
        child_env.setdefault("GIT_PYTHON_REFRESH", "quiet")
        if env:
            child_env.update(env)

        self._thread = threading.Thread(
            target=self._run,
            args=(argv, Path(cwd), on_line, on_done, child_env),
            daemon=True,
            name="forge-neo-gui-runner",
        )
        self._thread.start()

    def _run(
        self,
        argv: list[str],
        cwd: Path,
        on_line: LineCallback | None,
        on_done: DoneCallback | None,
        env: dict[str, str],
    ) -> None:
        started = time.monotonic()
        rc = -1
        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                text=True,
                bufsize=1,
                env=env,
                # Grupo propio: cancelar mata también a los hijos de docker.
                start_new_session=True,
            )
        except FileNotFoundError:
            self._emit(Line(f"No se encontró el ejecutable: {argv[0]}", "stderr"), on_line)
            if on_done:
                on_done(Result(returncode=127, duration_s=0.0))
            return
        except OSError as exc:
            self._emit(Line(f"No se pudo ejecutar {argv[0]}: {exc}", "stderr"), on_line)
            if on_done:
                on_done(Result(returncode=126, duration_s=0.0))
            return

        with self._lock:
            self._proc = proc

        # Lectura concurrente: con un solo hilo, stderr lleno bloquearía a stdio.
        stream_queue: queue.Queue[Line | None] = queue.Queue()

        def pump(stream: TextIO, name: str) -> None:
            try:
                for raw in stream:
                    stream_queue.put(Line(raw.rstrip("\n"), name))
            finally:
                stream.close()
                stream_queue.put(None)

        pumps = [
            threading.Thread(target=pump, args=(proc.stdout, "stdout"), daemon=True),
            threading.Thread(target=pump, args=(proc.stderr, "stderr"), daemon=True),
        ]
        for thread in pumps:
            thread.start()

        finished = 0
        while finished < len(pumps):
            try:
                item = stream_queue.get(timeout=0.2)
            except queue.Empty:
                # Mientras espera, comprueba si el proceso murió (p. ej. cancelado)
                if proc.poll() is not None and not any(t.is_alive() for t in pumps):
                    break
                continue
            if item is None:
                finished += 1
                continue
            self._emit(item, on_line)

        rc = proc.wait()
        for thread in pumps:
            thread.join(timeout=2)

        # Si el grupo murió por SIGINT, el código es negativo; se normaliza a 130
        # como hace un shell, para que la UI distinga "cancelado" de "falló".
        cancelled = self._cancel.is_set()
        if cancelled and rc < 0:
            rc = 130

        result = Result(
            returncode=rc,
            duration_s=time.monotonic() - started,
            cancelled=cancelled,
        )
        with self._lock:
            self._proc = None
        if on_done:
            on_done(result)

    def _emit(self, line: Line, on_line: LineCallback | None) -> None:
        if len(self.lines) < MAX_BUFFERED_LINES:
            self.lines.append(line)
        if on_line:
            try:
                on_line(line)
            except Exception:  # noqa: BLE001 - un callback roto no debe matar el runner
                pass


def run_blocking(argv: list[str], cwd: Path, timeout: float = 30) -> tuple[int, str]:
    """Ejecuta y espera. Solo para comprobaciones cortas (versiones, estado)."""
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return 127, f"no existe {argv[0]}"
    except subprocess.TimeoutExpired:
        return 124, "tiempo agotado"
    return proc.returncode, (proc.stdout + proc.stderr).strip()
