"""Persistencia de argumentos de scripts independiente del layout de extensiones.

Los argumentos se guardan por script (título normalizado) y no como una lista plana
posicional: activar, desactivar, añadir o reordenar extensiones cambia los
`args_from`/`args_to` de todos los scripts y desalineaba los valores guardados.
"""

from __future__ import annotations

import base64
import copy
import json
import os
import pickle
import zlib
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

FORMAT_NAME = "agent_scheduler.script_args"
FORMAT_VERSION = 2


class ScriptArgsError(Exception):
    pass


class ScriptArgsLayoutMismatch(ScriptArgsError):
    """La lista posicional antigua no corresponde al layout actual de scripts."""


@dataclass(frozen=True)
class ScriptSlot:
    key: str
    args_from: int
    args_to: int
    defaults: Tuple[Any, ...] = ()

    @property
    def count(self) -> int:
        return max(0, self.args_to - self.args_from)


def normalize_script_title(title: Optional[str]) -> str:
    return (title or "").strip().lower()


def _encode_entry(args: Sequence[Any]) -> str:
    return base64.b64encode(zlib.compress(pickle.dumps(list(args)))).decode("ascii")


def _decode_entry(encoded: str) -> List[Any]:
    return pickle.loads(zlib.decompress(base64.b64decode(encoded)))


def _safe_copy(value: Any) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:
        return value


def dump_ui_script_args(
    script_args: Sequence[Any],
    slots: Sequence[ScriptSlot],
    selected_key: Optional[str] = None,
    prepare: Optional[Callable[[List[Any]], List[Any]]] = None,
) -> bytes:
    scripts: Dict[str, Dict[str, Any]] = {}
    for slot in slots:
        if slot.args_from < 0 or slot.args_to > len(script_args):
            continue
        args = list(script_args[slot.args_from : slot.args_to])
        if prepare is not None:
            args = prepare(args)
        scripts[slot.key] = {"count": slot.count, "args": _encode_entry(args)}

    payload = {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "selected": selected_key,
        "scripts": scripts,
    }
    return zlib.compress(json.dumps(payload).encode("utf-8"))


def _legacy_args_list(raw: Any) -> List[Any]:
    if isinstance(raw, list):
        return raw
    if not isinstance(raw, (bytes, bytearray)):
        raise ScriptArgsError(f"Unexpected script args type: {type(raw).__name__}")
    return pickle.loads(zlib.decompress(raw))


def _load_legacy(
    args: List[Any],
    total_inputs: int,
    selectable_count: int,
    postprocess: Optional[Callable[[List[Any]], List[Any]]],
) -> Tuple[List[Any], List[str]]:
    if not isinstance(args, list):
        raise ScriptArgsError(f"Unexpected legacy script args type: {type(args).__name__}")
    if len(args) != total_inputs:
        raise ScriptArgsLayoutMismatch(
            f"Task was enqueued with a different script layout: stored {len(args)} script args, "
            f"current extensions expect {total_inputs}. Re-enqueue the task."
        )
    selected = args[0] if args else 0
    if not isinstance(selected, int) or selected < 0 or selected > selectable_count:
        raise ScriptArgsLayoutMismatch(
            f"Stored selected script index {selected!r} is out of range for the current "
            f"{selectable_count} selectable scripts. Re-enqueue the task."
        )
    result = list(args)
    if postprocess is not None:
        result = postprocess(result)
    return result, []


def load_ui_script_args(
    raw: Any,
    slots: Sequence[ScriptSlot],
    selectable_keys: Sequence[str],
    total_inputs: Optional[int] = None,
    postprocess: Optional[Callable[[List[Any]], List[Any]]] = None,
) -> Tuple[List[Any], List[str]]:
    max_slot_end = max((slot.args_to for slot in slots), default=0)
    total = max(total_inputs or 1, max_slot_end, 1)
    warnings: List[str] = []

    if isinstance(raw, list):
        return _load_legacy(raw, total, len(selectable_keys), postprocess)

    if not isinstance(raw, (bytes, bytearray)):
        raise ScriptArgsError(f"Unexpected script args type: {type(raw).__name__}")

    try:
        data = zlib.decompress(raw)
    except Exception as e:
        raise ScriptArgsError(f"Could not decompress script args: {e}") from e

    if data.lstrip()[:1] != b"{":
        try:
            legacy_args = pickle.loads(data)
        except Exception as e:
            raise ScriptArgsError(f"Could not unpickle legacy script args: {e}") from e
        return _load_legacy(legacy_args, total, len(selectable_keys), postprocess)

    try:
        payload = json.loads(data.decode("utf-8"))
    except Exception as e:
        raise ScriptArgsError(f"Could not parse script args payload: {e}") from e

    if not isinstance(payload, dict) or payload.get("format") != FORMAT_NAME:
        raise ScriptArgsError("Unrecognized script args payload format")

    saved_scripts = payload.get("scripts")
    if not isinstance(saved_scripts, dict):
        saved_scripts = {}

    flat: List[Any] = [None] * total
    flat[0] = 0

    for slot in slots:
        defaults = list(slot.defaults[: slot.count])
        if len(defaults) < slot.count:
            defaults += [None] * (slot.count - len(defaults))
        flat[slot.args_from : slot.args_to] = [_safe_copy(v) for v in defaults]

    for slot in slots:
        if slot.count == 0:
            continue

        entry = saved_scripts.get(slot.key)
        if not isinstance(entry, dict):
            warnings.append(
                f"Script '{slot.key}' has no saved arguments (new or renamed script); "
                "using current defaults."
            )
            continue

        saved_count = entry.get("count")
        if saved_count != slot.count:
            warnings.append(
                f"Script '{slot.key}' changed its argument count since the task was enqueued "
                f"(saved {saved_count!r}, current {slot.count}); using current defaults."
            )
            continue

        try:
            args = _decode_entry(entry.get("args", ""))
        except Exception as e:
            warnings.append(
                f"Could not deserialize arguments for script '{slot.key}'; using current defaults ({e})."
            )
            continue

        if not isinstance(args, list) or len(args) != slot.count:
            warnings.append(
                f"Invalid arguments for script '{slot.key}' (expected {slot.count}); using current defaults."
            )
            continue

        if postprocess is not None:
            try:
                args = postprocess(args)
            except Exception as e:
                warnings.append(
                    f"Could not postprocess arguments for script '{slot.key}'; "
                    f"using current defaults ({e})."
                )
                continue

        flat[slot.args_from : slot.args_to] = args

    selected_key = payload.get("selected")
    selected_index = 0
    if selected_key:
        try:
            selected_index = list(selectable_keys).index(selected_key) + 1
        except ValueError:
            warnings.append(
                f"Selected script '{selected_key}' is no longer available; running without a selectable script."
            )
    flat[0] = selected_index

    return flat, warnings


def build_script_slots(
    ordered_scripts: Sequence[Any],
    selectable_scripts: Sequence[Any],
    script_key_fn: Callable[[Any], str],
    defaults_fn: Callable[[Any, int], Sequence[Any]],
) -> Tuple[List[ScriptSlot], List[str]]:
    """Construye slots únicos (título + sufijo si hay duplicados) y las claves seleccionables."""

    counts: Dict[str, int] = {}
    key_by_id: Dict[int, str] = {}
    slots: List[ScriptSlot] = []

    for script in ordered_scripts:
        base = normalize_script_title(script_key_fn(script))
        counts[base] = counts.get(base, 0) + 1
        key = base if counts[base] == 1 else f"{base}#{counts[base]}"
        key_by_id[id(script)] = key

        args_from = getattr(script, "args_from", None)
        args_to = getattr(script, "args_to", None)
        if args_from is None or args_to is None or args_to < args_from:
            continue
        count = args_to - args_from
        defaults = tuple(defaults_fn(script, count))
        if len(defaults) != count:
            defaults = (defaults + (None,) * count)[:count]
        slots.append(ScriptSlot(key=key, args_from=args_from, args_to=args_to, defaults=defaults))

    selectable_keys = [key_by_id[id(script)] for script in selectable_scripts if id(script) in key_by_id]
    return slots, selectable_keys


def script_key_from_script(script: Any) -> str:
    try:
        title = script.title()
    except Exception:
        title = getattr(script, "name", None)
    if not title:
        filename = getattr(script, "filename", "") or ""
        title = os.path.basename(filename) or id(script)
    return normalize_script_title(str(title))
