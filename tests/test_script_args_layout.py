"""Tests del almacenamiento de argumentos de scripts del Agent Scheduler.

Se ejecutan sin Forge, sin Gradio y sin GPU: solo ejercitan la lógica pura de
reconstrucción por script (`agent_scheduler/script_args_layout.py`).
"""

from __future__ import annotations

import pickle
import sys
import unittest
import zlib
from pathlib import Path

EXT_DIR = Path(__file__).resolve().parents[1] / "builtin-extensions" / "sd-webui-agent-scheduler-neo"
sys.path.insert(0, str(EXT_DIR))

from agent_scheduler.script_args_layout import (  # noqa: E402
    ScriptArgsLayoutMismatch,
    ScriptSlot,
    build_script_slots,
    dump_ui_script_args,
    load_ui_script_args,
    script_key_from_script,
)


class FakeControl:
    def __init__(self, value):
        self.value = value


class FakeScript:
    def __init__(self, title, args_from, args_to, defaults=()):
        self._title = title
        self.name = title.lower()
        self.args_from = args_from
        self.args_to = args_to
        self.controls = [FakeControl(v) for v in defaults]

    def title(self):
        return self._title


def defaults_from_controls(script, count):
    values = [c.value for c in script.controls]
    if len(values) != count:
        return [None] * count
    return values


def legacy_blob(args):
    return zlib.compress(pickle.dumps(args))


class TestScriptArgsLayout(unittest.TestCase):
    def _old_layout(self):
        krea = FakeScript("Krea", 1, 3, defaults=(False, 0.0))
        controlnet = FakeScript("ControlNet", 3, 6, defaults=("u", "u", "u"))
        loopback = FakeScript("Loopback", 6, 9, defaults=("", "", ""))
        slots, selectable = build_script_slots(
            [krea, controlnet, loopback],
            [loopback],
            script_key_from_script,
            defaults_from_controls,
        )
        return slots, selectable, krea, controlnet, loopback

    def test_conserva_valores_tras_reordenar_y_deshabilitar_extensiones(self):
        _, _, krea, _, loopback = self._old_layout()
        old_flat = [1, True, 0.5, "u1", "u2", "u3", "loop_a", "loop_b", "loop_c"]
        payload = dump_ui_script_args(old_flat, [*self._old_layout()[0]], selected_key="loopback")

        # Layout nuevo: extensión nueva insertada al principio, ControlNet deshabilitado.
        new_script = FakeScript("New Script", 1, 2, defaults=("new_default",))
        krea_new = FakeScript("Krea", 2, 4, defaults=(False, 0.0))
        loopback_new = FakeScript("Loopback", 4, 7, defaults=("", "", ""))
        slots, selectable = build_script_slots(
            [new_script, krea_new, loopback_new],
            [loopback_new],
            script_key_from_script,
            defaults_from_controls,
        )

        flat, warnings = load_ui_script_args(
            payload, slots, selectable, total_inputs=7
        )

        self.assertEqual(flat, [1, "new_default", True, 0.5, "loop_a", "loop_b", "loop_c"])
        self.assertEqual(len(warnings), 1)
        self.assertIn("new script", warnings[0])

        # Los valores de Krea y Loopback vienen de sus slots originales, no de posiciones fijas.
        self.assertEqual(flat[2], True)
        self.assertEqual(flat[3], 0.5)
        self.assertEqual(flat[4:7], ["loop_a", "loop_b", "loop_c"])
        self.assertIsNotNone(krea)
        self.assertIsNotNone(loopback)

    def test_cambio_de_numero_de_argumentos_usa_defaults_y_avisa(self):
        krea = FakeScript("Krea", 1, 3, defaults=(False, 0.0))
        slots, selectable = build_script_slots(
            [krea], [], script_key_from_script, defaults_from_controls
        )
        payload = dump_ui_script_args([0, True, 0.5], slots, selected_key=None)

        krea_v2 = FakeScript("Krea", 1, 4, defaults=(False, 0.0, 1))
        new_slots, _ = build_script_slots(
            [krea_v2], [], script_key_from_script, defaults_from_controls
        )
        flat, warnings = load_ui_script_args(
            payload, new_slots, [], total_inputs=4
        )

        self.assertEqual(flat, [0, False, 0.0, 1])
        self.assertTrue(any("argument count" in w for w in warnings))

    def test_script_ausente_con_blob_corrupto_no_rompe_el_resto(self):
        slots, selectable, *_ = self._old_layout()
        old_flat = [0, True, 0.5, "u1", "u2", "u3", "loop_a", "loop_b", "loop_c"]
        payload = dump_ui_script_args(old_flat, slots, selected_key="loopback")

        import json

        data = json.loads(zlib.decompress(payload))
        data["scripts"]["controlnet"]["args"] = "esto-no-es-base64-valido"
        corrupted = zlib.compress(json.dumps(data).encode())

        # ControlNet deshabilitado: ni siquiera se intenta deserializar su blob.
        krea = FakeScript("Krea", 1, 3, defaults=(False, 0.0))
        loopback = FakeScript("Loopback", 3, 6, defaults=("", "", ""))
        new_slots, new_selectable = build_script_slots(
            [krea, loopback], [loopback], script_key_from_script, defaults_from_controls
        )
        flat, warnings = load_ui_script_args(
            corrupted, new_slots, new_selectable, total_inputs=6
        )
        self.assertEqual(flat, [1, True, 0.5, "loop_a", "loop_b", "loop_c"])
        self.assertEqual(warnings, [])

        # Si sigue habilitado, falla solo ese script y cae a sus defaults.
        flat2, warnings2 = load_ui_script_args(
            corrupted, slots, selectable, total_inputs=9
        )
        self.assertEqual(flat2[3:6], ["u", "u", "u"])
        self.assertTrue(any("controlnet" in w for w in warnings2))

    def test_script_seleccionable_desaparecido_cae_a_ninguno(self):
        slots, selectable, *_ = self._old_layout()
        old_flat = [1, True, 0.5, "u1", "u2", "u3", "loop_a", "loop_b", "loop_c"]
        payload = dump_ui_script_args(old_flat, slots, selected_key="loopback")

        krea = FakeScript("Krea", 1, 3, defaults=(False, 0.0))
        other = FakeScript("Other", 3, 4, defaults=("",))
        new_slots, new_selectable = build_script_slots(
            [krea, other], [other], script_key_from_script, defaults_from_controls
        )

        flat, warnings = load_ui_script_args(
            payload, new_slots, new_selectable, total_inputs=4
        )
        self.assertEqual(flat[0], 0)
        self.assertTrue(any("no longer available" in w for w in warnings))

    def test_formato_legacy_mismo_layout_sigue_funcionando(self):
        slots, selectable, *_ = self._old_layout()
        old_flat = [1, True, 0.5, "u1", "u2", "u3", "loop_a", "loop_b", "loop_c"]
        flat, warnings = load_ui_script_args(
            legacy_blob(old_flat),
            slots,
            selectable,
            total_inputs=9,
            postprocess=lambda args: list(args),
        )
        self.assertEqual(flat, old_flat)
        self.assertEqual(warnings, [])

    def test_formato_legacy_longitud_distinta_falla_con_mensaje_claro(self):
        slots, selectable, *_ = self._old_layout()
        legacy = [0] * 269
        with self.assertRaises(ScriptArgsLayoutMismatch) as ctx:
            load_ui_script_args(legacy_blob(legacy), slots, selectable, total_inputs=9)
        self.assertIn("Re-enqueue", str(ctx.exception))

    def test_titulos_duplicados_generan_claves_unicas(self):
        first = FakeScript("Same", 1, 2, defaults=(1,))
        second = FakeScript("Same", 2, 3, defaults=(2,))
        slots, selected = build_script_slots(
            [first, second], [second], script_key_from_script, defaults_from_controls
        )
        self.assertEqual([s.key for s in slots], ["same", "same#2"])
        self.assertEqual(selected, ["same#2"])

    def test_defaults_se_copian_al_reconstruir(self):
        shared_default = [1, 2]
        slot = ScriptSlot(key="s", args_from=1, args_to=3, defaults=(shared_default, 0))
        payload = dump_ui_script_args([0, 9, 9], [slot])
        flat, _ = load_ui_script_args(payload, [slot], [], total_inputs=3, postprocess=None)

        # dump guarda el valor actual; forzamos un layout nuevo sin entrada para probar defaults.
        payload_empty = dump_ui_script_args([0, 9, 9], [], selected_key=None)
        flat2, warnings = load_ui_script_args(payload_empty, [slot], [], total_inputs=3)
        self.assertEqual(flat, [0, 9, 9])
        self.assertEqual(flat2[1], shared_default)
        flat2[1].append(3)
        self.assertEqual(shared_default, [1, 2])
        self.assertTrue(warnings)


if __name__ == "__main__":
    unittest.main()
