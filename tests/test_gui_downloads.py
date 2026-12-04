"""Tests de las descargas de modelos y del recuento de la vista de modelos.

Sin red: el `opener` de urllib se sustituye por uno que sirve bytes de memoria.
"""

from __future__ import annotations

import io
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from gui.core import downloads, state


class _Response(io.BytesIO):
    def __init__(self, body: bytes, length: int | None = None):
        super().__init__(body)
        self.headers = {"Content-Length": str(len(body) if length is None else length)}


def _opener(body: bytes, length: int | None = None):
    def open_(request, timeout=None):
        return _Response(body, length)
    return open_


def _wait(downloader: downloads.Downloader, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while downloader.active and time.monotonic() < deadline:
        time.sleep(0.01)


ITEM = downloads.VAE[0]


class TestDescargas(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name) / "models" / "VAE"

    def tearDown(self):
        self.tmp.cleanup()

    def test_descarga_completa_y_renombra(self):
        dl = downloads.Downloader(opener=_opener(b"x" * 3000))
        dl.start(ITEM, self.dest)
        _wait(dl)
        job = dl.snapshot()[ITEM.id]
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["received"], 3000)
        self.assertEqual((self.dest / ITEM.filename).read_bytes(), b"x" * 3000)
        self.assertFalse((self.dest / (ITEM.filename + ".part")).exists())

    def test_descarga_cortada_no_deja_fichero(self):
        dl = downloads.Downloader(opener=_opener(b"x" * 10, length=100))
        dl.start(ITEM, self.dest)
        _wait(dl)
        self.assertEqual(dl.snapshot()[ITEM.id]["status"], "error")
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_error_http_se_explica(self):
        def fail(request, timeout=None):
            raise urllib.error.HTTPError(ITEM.url, 401, "Unauthorized", {}, None)
        dl = downloads.Downloader(opener=fail)
        dl.start(ITEM, self.dest)
        _wait(dl)
        job = dl.snapshot()[ITEM.id]
        self.assertEqual(job["status"], "error")
        self.assertIn("licencia", job["error"])

    def test_no_pisa_un_fichero_que_ya_esta(self):
        self.dest.mkdir(parents=True)
        (self.dest / ITEM.filename).write_bytes(b"mio")
        dl = downloads.Downloader(opener=_opener(b"nuevo"))
        with self.assertRaises(RuntimeError):
            dl.start(ITEM, self.dest)
        self.assertEqual((self.dest / ITEM.filename).read_bytes(), b"mio")

    def test_cancelar_borra_el_parcial(self):
        class Slow(_Response):
            def read(self, size=-1):
                time.sleep(0.02)
                return super().read(1)
        dl = downloads.Downloader(opener=lambda request, timeout=None: Slow(b"x" * 1000))
        dl.start(ITEM, self.dest)
        time.sleep(0.05)
        self.assertTrue(dl.cancel(ITEM.id))
        _wait(dl)
        self.assertEqual(dl.snapshot()[ITEM.id]["status"], "cancelled")
        self.assertFalse((self.dest / (ITEM.filename + ".part")).exists())
        self.assertFalse((self.dest / ITEM.filename).exists())

    def test_catalogo_tiene_las_urls_pedidas(self):
        urls = {item.url for item in downloads.CATALOG.values()}
        self.assertEqual(len(downloads.LORA), 6)
        self.assertIn(
            "https://huggingface.co/conradlocke/krea2-identity-edit/resolve/main/"
            "krea2_general_edit_v2_r128.safetensors?download=true",
            urls,
        )
        self.assertIn(
            "https://huggingface.co/Comfy-Org/Krea-2/resolve/main/vae/qwen_image_vae.safetensors?download=true",
            urls,
        )
        for item in downloads.CATALOG.values():
            self.assertTrue(item.url.split("?")[0].endswith("/" + item.filename))


class TestRecuento(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _asset(self, **kw):
        return state.Asset(key="k", title="t", path=self.root, what="", how="", **kw)

    def test_cuenta_safetensors_y_gguf_en_subcarpetas(self):
        (self.root / "sub" / "deep").mkdir(parents=True)
        (self.root / "a.safetensors").write_bytes(b"")
        (self.root / "sub" / "b.GGUF").write_bytes(b"")
        (self.root / "sub" / "deep" / "c.safetensors").write_bytes(b"")
        (self.root / "d.ckpt").write_bytes(b"")
        (self.root / "e.safetensors.part").write_bytes(b"")
        self.assertEqual(self._asset().file_count(), 3)

    def test_enlace_en_bucle_no_cuelga(self):
        (self.root / "a.safetensors").write_bytes(b"")
        (self.root / "loop").symlink_to(self.root)
        self.assertEqual(self._asset().file_count(), 1)

    def test_ofrece_solo_si_esta_vacia(self):
        asset = self._asset(downloads=downloads.CHECKPOINT)
        self.assertEqual(len(asset.offered()), 1)
        (self.root / "otro.gguf").write_bytes(b"")
        self.assertEqual(asset.offered(), [])

    def test_lora_ofrece_cada_fichero_y_marca_los_presentes(self):
        asset = self._asset(downloads=downloads.LORA, offer_only_if_empty=False)
        (self.root / downloads.LORA[0].filename).write_bytes(b"")
        offered = asset.offered()
        self.assertEqual(len(offered), 6)
        self.assertEqual([present for _, present in offered].count(True), 1)


if __name__ == "__main__":
    unittest.main()
