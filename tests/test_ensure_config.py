#!/usr/bin/env python3
"""Tests de ensure_config_then_launch (estado de config.json antes de Forge).

No necesita Forge ni Docker: se fabrican config.json y un launch_utils.py de
mentira en un directorio temporal.
"""

from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "ensure_config_then_launch.py"


def load_module():
    spec = importlib.util.spec_from_file_location("ensure_config_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TempDirTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.tmp_dir = self.dir / "tmp"
        self.module = load_module()

    def write(self, name: str, content: str) -> Path:
        path = self.dir / name
        path.write_text(content, encoding="utf-8")
        return path


class ArgValueTests(TempDirTestCase):
    def test_forma_con_espacio(self):
        argv = ["--data-dir", "/data", "--port", "7860"]
        self.assertEqual(self.module.arg_value(argv, "--data-dir"), "/data")

    def test_forma_con_igual(self):
        argv = ["--data-dir=/srv/forge", "--port=7860"]
        self.assertEqual(self.module.arg_value(argv, "--data-dir"), "/srv/forge")

    def test_ausente(self):
        self.assertIsNone(self.module.arg_value(["--port", "7860"], "--data-dir"))

    def test_ultimo_argumento_sin_valor(self):
        self.assertIsNone(self.module.arg_value(["--data-dir"], "--data-dir"))


class ExpectedVersionTests(TempDirTestCase):
    def test_lee_la_constante(self):
        launch_utils = self.write("launch_utils.py", 'VERSION_UID: Final[str] = "PY313"\n')
        self.assertEqual(self.module.expected_version_uid(launch_utils), "PY313")

    def test_ignora_otros_usos(self):
        launch_utils = self.write(
            "launch_utils.py",
            'def f():\n    return "PY313"\n\nVERSION_UID: Final[str] = "PY314"\n',
        )
        self.assertEqual(self.module.expected_version_uid(launch_utils), "PY314")

    def test_sin_fichero(self):
        self.assertIsNone(self.module.expected_version_uid(self.dir / "no-existe.py"))


class EnsureSettingsFileTests(TempDirTestCase):
    def test_sin_fichero_no_lo_crea(self):
        path = self.dir / "config.json"
        message = self.module.ensure_settings_file(path, "PY313", self.tmp_dir)
        self.assertIn("no existe", message)
        self.assertFalse(path.exists())

    def test_version_correcta_no_toca_nada(self):
        path = self.write("config.json", json.dumps({"VERSION_UID": "PY313", "x": 1}))
        before = path.read_bytes()
        self.assertIsNone(self.module.ensure_settings_file(path, "PY313", self.tmp_dir))
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(self.tmp_dir.exists())

    def test_vacio_se_aparta(self):
        path = self.write("config.json", "")
        message = self.module.ensure_settings_file(path, "PY313", self.tmp_dir)
        self.assertIn("ilegible", message)
        self.assertFalse(path.exists())
        self.assertTrue((self.tmp_dir / "config.json.bak").exists())

    def test_json_roto_se_aparta(self):
        path = self.write("config.json", '{"VERSION_UID": ')
        self.assertIn("ilegible", self.module.ensure_settings_file(path, "PY313", self.tmp_dir))
        self.assertFalse(path.exists())

    def test_objeto_vacio_es_otra_version(self):
        """`{}` no es ilegible: es configuración de fabrica de otra versión."""
        path = self.write("config.json", "{}")
        message = self.module.ensure_settings_file(path, "PY313", self.tmp_dir)
        self.assertIn("ausente -> PY313", message)
        self.assertEqual(json.loads(path.read_text())["VERSION_UID"], "PY313")

    def test_lista_se_aparta(self):
        """json.load devuelve lista y Forge revienta con AttributeError."""
        path = self.write("config.json", "[1, 2]")
        self.assertIn("ilegible", self.module.ensure_settings_file(path, "PY313", self.tmp_dir))
        self.assertFalse(path.exists())

    def test_version_antigua_conserva_la_configuracion(self):
        settings = {"VERSION_UID": "PY310", "forge_preset": "krea2", "anidado": {"a": [1, 2]}}
        path = self.write("config.json", json.dumps(settings))
        message = self.module.ensure_settings_file(path, "PY313", self.tmp_dir)
        self.assertIn("PY310 -> PY313", message)
        resultado = json.loads(path.read_text())
        self.assertEqual(resultado["VERSION_UID"], "PY313")
        self.assertEqual(resultado["forge_preset"], "krea2")
        self.assertEqual(resultado["anidado"], {"a": [1, 2]})

    def test_version_antigua_deja_copia(self):
        path = self.write("config.json", json.dumps({"VERSION_UID": "PY310", "keep": True}))
        self.module.ensure_settings_file(path, "PY313", self.tmp_dir)
        copia = json.loads((self.tmp_dir / "config.json.bak").read_text())
        self.assertEqual(copia["VERSION_UID"], "PY310")

    def test_escritura_atomica_no_deja_restos(self):
        path = self.write("config.json", json.dumps({"VERSION_UID": "PY310"}))
        self.module.ensure_settings_file(path, "PY313", self.tmp_dir)
        self.assertEqual(
            [p.name for p in self.dir.iterdir() if p.suffix == ".part"],
            [],
        )

    def test_sin_version_esperada_no_toca(self):
        path = self.write("config.json", json.dumps({"VERSION_UID": "PY310"}))
        message = self.module.ensure_settings_file(path, None, self.tmp_dir)
        self.assertIn("no hay VERSION_UID", message)
        self.assertEqual(json.loads(path.read_text())["VERSION_UID"], "PY310")


class EnsureUiConfigFileTests(TempDirTestCase):
    def test_sin_fichero_lo_deja_a_la_ui(self):
        self.assertIsNone(self.module.ensure_ui_config_file(self.dir / "ui-config.json", self.tmp_dir))

    def test_valido_no_toca_nada(self):
        path = self.write("ui-config.json", json.dumps({"txt2img/steps/value": 20}))
        antes = path.read_bytes()
        self.assertIsNone(self.module.ensure_ui_config_file(path, self.tmp_dir))
        self.assertEqual(path.read_bytes(), antes)

    def test_ilegible_se_aparta(self):
        path = self.write("ui-config.json", "")
        self.assertIn("ilegible", self.module.ensure_ui_config_file(path, self.tmp_dir))
        self.assertFalse(path.exists())
        self.assertTrue((self.tmp_dir / "ui-config.json.bak").exists())


if __name__ == "__main__":
    unittest.main()
