"""Tests del log del contenedor en vivo (seguidor + endpoint de la GUI).

Sin Docker: se lanza un proceso real que escupe líneas con calma, que es lo
único que el seguidor necesita para demostrar que no se pierde ninguna.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from gui.core import line_buffer
from gui.core.log_follower import LogFollower
from gui.server import server as srv
from gui.server.service import Service


class TestLineBuffer(unittest.TestCase):
    def test_el_cursor_absoluto_sobrevive_al_recorte(self):
        buffer = line_buffer.LineBuffer(limit=5)
        for index in range(20):
            buffer.append("stdout", str(index))
            buffer.trim()
        lines, sent = buffer.view_since(15)
        self.assertEqual(sent, 20)
        self.assertEqual([line["text"] for line in lines], ["15", "16", "17", "18", "19"])

    def test_un_cursor_viejo_devuelve_lo_que_queda(self):
        buffer = line_buffer.LineBuffer(limit=3)
        for index in range(10):
            buffer.append("stdout", str(index))
            buffer.trim()
        lines, _ = buffer.view_since(0)
        self.assertEqual([line["text"] for line in lines], ["7", "8", "9"])

    def test_reset_vuelve_a_cero(self):
        buffer = line_buffer.LineBuffer(limit=3)
        for index in range(10):
            buffer.append("stdout", str(index))
            buffer.trim()
        buffer.reset()
        self.assertEqual(buffer.view_since(9), ([], 0))

    def test_sin_lecturas_nuevas_devuelve_vacio(self):
        buffer = line_buffer.LineBuffer()
        buffer.append("stdout", "una")
        self.assertEqual(buffer.view_since(1), ([], 1))


class TestLogFollower(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.follower = LogFollower(container=self.root.name)
        self.addCleanup(self.follower.stop)
        # PATH propio por test: el 'docker' de mentira vive en su carpeta y se
        # retira al terminar, para no contaminar a los demás.
        self._old_path = os.environ.get("PATH", "")
        self.addCleanup(self._restore_path)

    def _restore_path(self) -> None:
        os.environ["PATH"] = self._old_path

    def _fake_docker(self, script: str) -> None:
        """Un 'docker' de mentira: se antepone al PATH y emite lo que pida el test."""
        bin_dir = self.root / "bin"
        bin_dir.mkdir(exist_ok=True)
        fake = bin_dir / "docker"
        fake.write_text("#!/bin/sh\n" + script, encoding="utf-8")
        fake.chmod(0o755)
        os.environ["PATH"] = f"{bin_dir}:{self._old_path}"

    def test_lee_lo_que_escupe_el_proceso(self):
        self._fake_docker("echo 'forge-neo | linea uno'\necho 'forge-neo | linea dos'\n")
        self.assertTrue(self.follower.start(self.root))
        for _ in range(100):
            if len(self.follower.buffer.lines) >= 2:
                break
            time.sleep(0.02)
        texts = [line["text"] for line in self.follower.buffer.lines]
        self.assertEqual(texts, ["forge-neo | linea uno", "forge-neo | linea dos"])

    def test_incluye_stderr_y_stdout_juntos(self):
        self._fake_docker("echo de stdout\necho de stderr >&2\n")
        self.follower.start(self.root)
        for _ in range(100):
            if len(self.follower.buffer.lines) >= 2:
                break
            time.sleep(0.02)
        self.assertEqual(len(self.follower.buffer.lines), 2)

    def test_reiniciar_limpia_el_buffer(self):
        self._fake_docker("echo vieja\n")
        self.follower.start(self.root)
        for _ in range(100):
            if self.follower.buffer.lines:
                break
            time.sleep(0.02)
        self._fake_docker("echo nueva\n")
        self.follower.start(self.root)
        for _ in range(100):
            if any(line["text"] == "nueva" for line in self.follower.buffer.lines):
                break
            time.sleep(0.02)
        self.assertEqual([line["text"] for line in self.follower.buffer.lines], ["nueva"])

    def test_sin_docker_no_revienta(self):
        os.environ["PATH"] = "/nonexistent"
        self.assertFalse(LogFollower(container="x").start(self.root))

    def test_stop_corta_el_proceso(self):
        self._fake_docker("while true; do echo tick; sleep 0.1; done\n")
        self.follower.start(self.root)
        for _ in range(100):
            if self.follower.buffer.lines:
                break
            time.sleep(0.02)
        self.assertTrue(self.follower.running)
        self.follower.stop()
        for _ in range(50):
            if not self.follower.running:
                break
            time.sleep(0.02)
        self.assertFalse(self.follower.running)


class _FakeContainer:
    def __init__(self, running: bool, started_at: str = ""):
        self.running = running
        self.started_at = started_at


class TestSincronizacion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.service = Service(Path(self.tmp.name))
        self.calls: list[Path | None] = []
        self.stops = 0
        self.ok = True
        self.running = False

        follower = self.service.logs

        def start(cwd=None):
            self.calls.append(cwd)
            if self.ok:
                self.running = True
            return self.ok

        def stop():
            self.stops += 1
            self.running = False

        follower.start = start
        follower.stop = stop
        # `running` sale del proceso real; aquí lo manda el doble.
        patch = mock.patch.object(
            type(follower), "running", new_callable=mock.PropertyMock,
            side_effect=lambda: self.running,
        )
        patch.start()
        self.addCleanup(patch.stop)

    def test_sin_contenedor_no_engancha(self):
        self.service.sync_logs(_FakeContainer(running=False))
        self.assertEqual(self.calls, [])

    def test_con_contenedor_engancha_una_vez(self):
        busy = _FakeContainer(running=True, started_at="2026-12-05T00:00:00Z")
        self.service.sync_logs(busy)
        self.service.sync_logs(busy)
        self.assertEqual(len(self.calls), 1)

    def test_contenedor_recreado_empieza_de_cero(self):
        first = _FakeContainer(running=True, started_at="2026-12-05T00:00:00Z")
        second = _FakeContainer(running=True, started_at="2026-12-05T00:10:00Z")
        self.service.sync_logs(first)
        self.service.sync_logs(second)
        self.assertEqual(len(self.calls), 2)

    def test_contenedor_parado_suelta_el_seguimiento(self):
        busy = _FakeContainer(running=True, started_at="2026-12-05T00:00:00Z")
        self.service.sync_logs(busy)
        self.service.sync_logs(_FakeContainer(running=False))
        self.assertEqual(self.stops, 1)

    def test_si_docker_falla_se_reintenta(self):
        busy = _FakeContainer(running=True, started_at="2026-12-05T00:00:00Z")
        self.ok = False
        self.service.sync_logs(busy)
        self.service.sync_logs(busy)
        self.assertEqual(len(self.calls), 2)

    def test_un_seguidor_muerto_no_se_relanza_en_cada_sondeo(self):
        busy = _FakeContainer(running=True, started_at="2026-12-05T00:00:00Z")
        self.service.sync_logs(busy)
        self.running = False  # murió sin que el contenedor se pare
        self.service.sync_logs(busy)
        self.service.sync_logs(busy)
        self.assertEqual(len(self.calls), 1)


class _StubTask:
    def __init__(self, lines: list[dict]):
        self.id = "task"
        self.title = "t"
        self.running = False
        self.returncode = 0
        self.cancelled = False
        self._lines = lines

    @property
    def lines(self):
        return self._lines

    def view_since(self, since: int):
        return self._lines[since:], len(self._lines)


class TestEndpoint(unittest.TestCase):
    """El endpoint nuevo no toca la tarea: sirve el buffer del seguidor."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        repo = Path(cls.tmp.name) / "repo"
        repo.mkdir()
        cls.service = Service(repo)
        cls.service.sync_logs = lambda container: None
        for index in range(3):
            cls.service.logs.buffer.append("stdout", f"forge-neo | {index}")
        cls.server = srv.serve(cls.service, port=0, open_browser=False)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def _get(self, path: str) -> dict:
        with urllib.request.urlopen(self.base + path) as response:
            return json.loads(response.read())

    def test_sirve_las_lineas_del_contenedor(self):
        data = self._get("/api/container-logs?since=0")
        self.assertEqual([line["text"] for line in data["lines"]], [
            "forge-neo | 0", "forge-neo | 1", "forge-neo | 2",
        ])
        self.assertEqual(data["sent"], 3)

    def test_respeta_el_cursor(self):
        data = self._get("/api/container-logs?since=2")
        self.assertEqual([line["text"] for line in data["lines"]], ["forge-neo | 2"])

    def test_cursor_no_numerico_no_revienta(self):
        data = self._get("/api/container-logs?since=abc")
        self.assertEqual(len(data["lines"]), 3)

    def test_devuelve_la_clave_del_contenedor_seguido(self):
        data = self._get("/api/container-logs")
        self.assertIn("key", data)

    def test_cursor_de_otro_contenedor_empieza_desde_cero(self):
        """Tras recrear el contenedor, su log es nuevo y hay que verlo entero."""
        data = self._get("/api/container-logs?since=3&key=otro-contenedor")
        self.assertEqual(len(data["lines"]), 3)

    def test_misma_clave_respeta_el_cursor(self):
        data = self._get("/api/container-logs?since=2&key=")
        self.assertEqual([line["text"] for line in data["lines"]], ["forge-neo | 2"])

    def test_dice_si_sigue_el_contenedor(self):
        data = self._get("/api/container-logs")
        self.assertIn("following", data)
        self.assertFalse(data["following"])


if __name__ == "__main__":
    unittest.main()
