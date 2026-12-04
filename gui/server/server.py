"""Servidor HTTP de la GUI, solo con la biblioteca estándar.

Escucha en 127.0.0.1 y sirve una sola página. La seguridad es lo delicado aquí:
una web cualquiera abierta en el navegador del usuario podría intentar un POST a
esta dirección. Por eso:

  1. Se escucha solo en 127.0.0.1 (no `0.0.0.0`).
  2. Se valida la cabecera `Host`: si no es localhost, se rechaza (DNS rebinding).
  3. Toda escritura exige la cabecera `X-Token` con un testigo aleatorio que
     solo inyecta la página servida por nosotros.

Con eso, una web ajena no puede ni saber el testigo ni falsear el Host.
"""

from __future__ import annotations

import json
import re
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..core import actions, catalog, downloads, make_commands, requirements, state
from .service import Service

STATIC_DIR = Path(__file__).resolve().parent

# Claves del .env que la UI puede cambiar. Se valida contra esta lista: el
# navegador es entrada no fiable y `.env` acaba citado en el shell del Makefile.
ENV_KEYS = {
    "DATA_PATH",
    "EXTENSIONS_PATH",
    "PUID",
    "PGID",
    "MODELS_SUBDIR",
    "CHECKPOINT_SUBDIR",
    "TEXT_ENCODER_SUBDIR",
    "EXTRA_ARGS",
    "VIDEO_GID",
    "RENDER_GID",
    "REMBG_PROVIDER",
}

HOST_RE = re.compile(r"^(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$")


def _human(bytes_: int) -> str:
    return actions.human_size(bytes_)


class Handler(BaseHTTPRequestHandler):
    service: Service
    protocol_version = "HTTP/1.1"

    # --- utilidades de respuesta -------------------------------------------

    def log_message(self, fmt: str, *args) -> None:  # silencia el log de acceso
        pass

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # La página no carga nada externo. `'self'` es imprescindible: con
        # `default-src 'none'` el navegador bloquea también /static/app.js.
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
            "script-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        )
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    # --- comprobaciones de seguridad ---------------------------------------

    def _host_ok(self) -> bool:
        return bool(HOST_RE.match(self.headers.get("Host", "")))

    def _token_ok(self) -> bool:
        return self.headers.get("X-Token", "") == self.service.token

    def do_GET(self) -> None:  # noqa: N802 - nombre exigido por BaseHTTPRequestHandler
        if not self._host_ok():
            self._error(403, "Host no permitido")
            return

        url = urlparse(self.path)
        if url.path == "/":
            self._serve_static("index.html", "text/html; charset=utf-8")
        elif url.path == "/static/app.js":
            self._serve_static("app.js", "text/javascript; charset=utf-8")
        elif url.path == "/static/app.css":
            self._serve_static("app.css", "text/css; charset=utf-8")
        elif url.path == "/api/state":
            self._json(self._state_payload())
        elif url.path == "/api/logs":
            self._json(self._logs_payload(parse_qs(url.query)))
        elif url.path == "/api/container-logs":
            self._json(self._container_logs_payload(parse_qs(url.query)))
        else:
            self._error(404, "no existe")

    def do_POST(self) -> None:  # noqa: N802
        if not self._host_ok():
            self._error(403, "Host no permitido")
            return
        if not self._token_ok():
            self._error(403, "Testigo de sesión no válido")
            return

        length = int(self.headers.get("Content-Length") or 0)
        if length > 64 * 1024:
            self._error(413, "cuerpo demasiado grande")
            return
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._error(400, "JSON no válido")
            return

        route = urlparse(self.path).path
        handler = {
            "/api/start": self._start,
            "/api/stop": self._stop,
            "/api/restart": self._restart,
            "/api/cancel": self._cancel,
            "/api/build": self._build,
            "/api/fetch": self._fetch,
            "/api/update-image": self._update_image,
            "/api/env": self._write_env,
            "/api/create-env": self._create_env,
            "/api/remove": self._remove,
            "/api/open": self._open_folder,
            "/api/download": self._download,
            "/api/download-cancel": self._download_cancel,
            "/api/quit": self._quit,
        }.get(route)
        if handler is None:
            self._error(404, "no existe")
            return
        try:
            handler(payload)
        except ValueError as exc:
            self._error(400, str(exc))
        except RuntimeError as exc:
            self._error(409, str(exc))
        except actions.UnsafePathError as exc:
            self._error(400, str(exc))
        except Exception as exc:  # noqa: BLE001 - el navegador necesita un mensaje, no un traceback
            self._error(500, f"{type(exc).__name__}: {exc}")

    # --- estáticos ---------------------------------------------------------

    def _serve_static(self, name: str, ctype: str) -> None:
        path = STATIC_DIR / name
        if not path.is_file():
            self._error(500, f"falta el recurso {name}")
            return
        body = path.read_bytes()
        if name == "index.html":
            # El testigo se inyecta en la página: es la única forma de que el
            # JavaScript lo conozca sin exponerlo en una URL ni en una cookie.
            body = body.replace(b"__TOKEN__", self.service.token.encode())
        self._send(200, body, ctype)

    # --- lecturas ----------------------------------------------------------

    def _state_payload(self) -> dict:
        svc = self.service
        snap = svc.snapshot()
        svc.sync_logs(snap.container)
        reqs = requirements.evaluate(snap)
        task = svc.task

        seeded = actions.seeded_extension_names(svc.repo.root)
        data_size = (
            actions.directory_size(snap.paths.data_path) if snap.paths.data_path.exists() else None
        )
        return {
            "repo": str(svc.repo.root),
            "repo_name": svc.repo.root.name,
            "docker": {
                "installed": snap.docker.installed,
                "daemon": snap.docker.daemon_ok,
                "permission_denied": snap.docker.permission_denied,
                "compose": snap.docker.compose_ok,
                "version": snap.docker.version,
                "detail": snap.docker.detail,
            },
            "gpu": {
                "available": snap.gpu.available,
                "name": snap.gpu.name,
                "vram_mb": snap.gpu.vram_mb,
                "driver": snap.gpu.driver,
                "profile_hint": snap.gpu.profile_hint,
                "persistenced": snap.gpu.persistenced,
                "nvidia_runtime": snap.nvidia_runtime,
                "detail": snap.gpu.detail,
            },
            "container": {
                "exists": snap.container.exists,
                "running": snap.container.running,
                "status": snap.container.status,
                "image": snap.container.image,
            },
            "image": {
                "exists": snap.image_exists,
                "size": snap.image_size,
                "sage": snap.sage_image_exists,
                "created": snap.image_created,
                "rebuild": snap.image_rebuild,
                "advice": snap.image_advice,
            },
            "remote": {
                "known": snap.remote.known,
                "upstream": snap.remote.upstream,
                "behind": snap.remote.behind,
                "ahead": snap.remote.ahead,
                "dirty": snap.remote.dirty,
                "image_changes": list(snap.remote.image_changes),
                "can_update": snap.remote.can_update,
                "advice": snap.remote.advice,
            },
            "env": {"exists": snap.env_exists, "values": public_env(svc.env.values())},
            "paths": {
                "data": str(snap.paths.data_path),
                "extensions": str(snap.paths.extensions_path),
                "checkpoints": str(snap.paths.checkpoints_dir),
                "text_encoders": str(snap.paths.text_encoders_dir),
                "loras": str(snap.paths.loras_dir),
                "controlnet": str(snap.paths.controlnet_dir),
                "vae": str(snap.paths.vae_dir),
            },
            "models": [
                {
                    "key": asset.key,
                    "title": asset.title,
                    "path": str(asset.path),
                    "what": asset.what,
                    "how": asset.how,
                    "count": asset.file_count(),
                    "downloads": [
                        {
                            "id": item.id,
                            "label": item.label,
                            "filename": item.filename,
                            "size": item.size,
                            "present": present,
                        }
                        for item, present in asset.offered()
                    ],
                }
                for asset in snap.assets
            ],
            "downloads": svc.downloads.snapshot(),
            "requirements": [
                {
                    "key": req.key,
                    "title": req.title,
                    "ok": req.ok,
                    "level": req.level,
                    "why": req.why,
                    "fix": req.fix,
                    "docs": req.fix_docs,
                }
                for req in reqs
            ],
            "blockers": [req.key for req in requirements.blockers(reqs)],
            "catalog": {
                "presets": [
                    {
                        "target": p.target,
                        "title": p.title,
                        "subtitle": p.subtitle,
                        "defaults": p.defaults,
                        "when": p.when,
                        "warning": p.warning,
                    }
                    for p in catalog.PRESETS
                ],
                "axes": [
                    {
                        "key": a.key,
                        "title": a.title,
                        "help": a.help,
                        "default": a.default,
                        "options": [{"value": v, "label": label} for v, label in a.options],
                    }
                    for a in catalog.AXES
                ],
                "flags": [
                    {
                        "flag": f.flag,
                        "title": f.title,
                        "help": f.help,
                        "kind": f.kind,
                        "choices": list(f.choices),
                        "value_help": f.value_help,
                        "default_on": f.default_on,
                        "group": f.group,
                    }
                    for f in catalog.FLAGS
                ],
                "exclusive": {
                    "vram": list(catalog.VRAM_FLAGS),
                    "unet": list(catalog.UNET_FLAGS),
                },
            },
            "task": _task_dict(task) if task else None,
            "busy": svc.busy,
            "ready": not requirements.blockers(reqs),
            "seeded_extensions": seeded,
            "data_size": _human(data_size) if data_size is not None else None,
            "webui": "http://localhost:7860",
        }

    def _logs_payload(self, query: dict) -> dict:
        try:
            since = max(0, int((query.get("since") or ["0"])[0]))
        except ValueError:
            since = 0
        task = self.service.task
        if task is None:
            return {"lines": [], "done": True}
        lines, sent = task.view_since(since)
        return {
            "lines": lines,
            "sent": sent,
            "done": not task.running,
            "returncode": task.returncode,
            "cancelled": task.cancelled,
        }

    def _container_logs_payload(self, query: dict) -> dict:
        """Log de Forge en vivo, con su propio cursor.

        Independiente de `/api/logs`: aquel sigue la tarea que lanzó la GUI y
        muere cuando `make up` termina; este sigue el contenedor ya en marcha.

        Se devuelve la `key` del contenedor seguido (su `StartedAt`): el cliente
        la guarda y, mientras no cambie, sigue con su cursor. Si cambió, su
        cursor no vale para el buffer nuevo y se le devuelve desde el principio,
        que es justo el arranque que interesa ver tras un reinicio.
        """
        follower = self.service.logs
        key = self.service.log_key or ""
        try:
            since = max(0, int((query.get("since") or ["0"])[0]))
        except ValueError:
            since = 0
        if (query.get("key") or [key])[0] != key:
            since = 0
        lines, sent = follower.buffer.view_since(since)
        return {"lines": lines, "sent": sent, "following": follower.running, "key": key}

    # --- escrituras --------------------------------------------------------

    def _start(self, payload: dict) -> None:
        preset = payload.get("preset") or None
        if preset is not None and preset not in {p.target for p in catalog.PRESETS}:
            self._error(400, f"preset desconocido: {preset}")
            return
        from_env = bool(payload.get("from_env"))
        make_vars = validate_make_vars(payload.get("vars") or {})
        if from_env and (preset or make_vars):
            raise ValueError("el arranque desde .env no admite preset ni ejes")
        if any(item.startswith("ATTN=sage") for item in make_vars):
            exists, _ = state.image_info("forge-neo:sage")
            if not exists:
                raise RuntimeError(
                    "ATTN=sage necesita la imagen forge-neo:sage. "
                    "Constrúyela antes (variante sage)."
                )
        command = make_commands.start(
            self.service.repo, preset, make_vars, from_env=from_env
        )
        task = self.service.run(command)
        self._json({"ok": True, "task": _task_dict(task)})

    def _stop(self, _payload: dict) -> None:
        task = self.service.run(make_commands.down(self.service.repo))
        self._json({"ok": True, "task": _task_dict(task)})

    def _restart(self, _payload: dict) -> None:
        task = self.service.run(make_commands.restart(self.service.repo))
        self._json({"ok": True, "task": _task_dict(task)})

    def _cancel(self, _payload: dict) -> None:
        self._json({"ok": self.service.cancel()})

    def _fetch(self, _payload: dict) -> None:
        task = self.service.run(make_commands.fetch(self.service.repo))
        self._json({"ok": True, "task": _task_dict(task)})

    def _update_image(self, _payload: dict) -> None:
        status = state.remote_update(self.service.repo.root)
        if not status.can_update:
            raise RuntimeError(status.advice or "No se puede traer la versión nueva.")
        repo = self.service.repo
        task = self.service.run(
            make_commands.pull_ff(repo),
            follow_up=make_commands.build(repo),
        )
        self._json({"ok": True, "task": _task_dict(task)})

    def _build(self, payload: dict) -> None:
        variant = payload.get("variant", "latest")
        if variant not in {"latest", "cuda12", "slim", "sage"}:
            self._error(400, "variante desconocida")
            return
        command = make_commands.build(
            self.service.repo, no_cache=bool(payload.get("no_cache")), variant=variant
        )
        task = self.service.run(command)
        self._json({"ok": True, "task": _task_dict(task)})

    def _write_env(self, payload: dict) -> None:
        changes = payload.get("changes") or {}
        if not isinstance(changes, dict):
            self._error(400, "changes debe ser un objeto")
            return
        unknown = set(changes) - ENV_KEYS
        if unknown:
            self._error(400, f"claves no permitidas: {', '.join(sorted(unknown))}")
            return
        if not self.service.env.exists():
            actions.create_env(self.service.repo.root)
        cleaned = {key: str(value) for key, value in changes.items()}
        for key, value in cleaned.items():
            if key in {"PUID", "PGID", "VIDEO_GID", "RENDER_GID"} and value and not value.isdigit():
                raise ValueError(f"{key} tiene que ser un número")
        self.service.env.set_many(cleaned)
        self._json({"ok": True, "env": public_env(self.service.env.values())})

    def _create_env(self, _payload: dict) -> None:
        result = actions.create_env(self.service.repo.root)
        self._json({"ok": result.ok, "summary": result.summary(), "errors": result.errors})

    def _remove(self, payload: dict) -> None:
        target = payload.get("target")
        svc = self.service

        if target == "container":
            task = svc.run(make_commands.remove_container(svc.repo))
            self._json({"ok": True, "task": _task_dict(task)})
            return

        if target == "image":
            task = svc.run(make_commands.remove_image("forge-neo:latest"))
            self._json({"ok": True, "task": _task_dict(task)})
            return

        if target == "extensions":
            def drop_extensions():
                fresh = svc.snapshot(force=True)
                if fresh.container.running:
                    raise RuntimeError("el contenedor está en marcha; páralo antes de borrar")
                return actions.remove_seeded_extensions(
                    svc.repo.root,
                    fresh.paths.extensions_path,
                    actions.seeded_extension_names(svc.repo.root),
                )

            result = svc.exclusive(drop_extensions)
            self._json({"ok": result.ok, "summary": result.summary(), "errors": result.errors})
            return

        if target == "data":
            # Doble comprobación: la UI ya exige escribir la ruta, pero el
            # servidor no se fía del cliente y la vuelve a comparar.
            def drop_data():
                fresh = svc.snapshot(force=True)
                if fresh.container.running:
                    raise RuntimeError("el contenedor está en marcha; páralo antes de borrar")
                if payload.get("confirm") != str(fresh.paths.data_path):
                    raise ValueError("la confirmación no coincide con la ruta de datos")
                return actions.remove_data(fresh.paths.data_path, svc.repo.root)

            result = svc.exclusive(drop_data)
            self._json({"ok": result.ok, "summary": result.summary(), "errors": result.errors})
            return

        self._error(400, f"objetivo desconocido: {target}")

    def _open_folder(self, payload: dict) -> None:
        """Abre una carpeta del proyecto en el gestor de archivos del escritorio.

        Solo se permite abrir rutas que ya conoce el propio estado: nada de
        abrir lo que pida el navegador.
        """
        snap = self.service.snapshot(force=True)
        allowed = {
            str(snap.paths.data_path),
            str(snap.paths.extensions_path),
            str(snap.paths.checkpoints_dir),
            str(snap.paths.text_encoders_dir),
            str(snap.paths.loras_dir),
            str(snap.paths.controlnet_dir),
            str(snap.paths.vae_dir),
            *(str(asset.path) for asset in snap.assets),
        }
        path = payload.get("path")
        if path not in allowed:
            self._error(400, "ruta no permitida")
            return
        folder = Path(path)
        folder.mkdir(parents=True, exist_ok=True)
        try:
            import subprocess

            subprocess.Popen(["xdg-open", str(folder)], start_new_session=True)
        except (OSError, FileNotFoundError):
            self._error(500, "no se pudo abrir el gestor de archivos")
            return
        self._json({"ok": True})

    def _download(self, payload: dict) -> None:
        """Descarga un peso del catálogo en la carpeta que le toca.

        El cliente solo elige el id. La carpeta sale del estado, no del cuerpo.
        """
        download_id = payload.get("id")
        item = downloads.CATALOG.get(download_id) if isinstance(download_id, str) else None
        if item is None:
            raise ValueError("descarga desconocida")
        snap = self.service.snapshot(force=True)
        asset = next((a for a in snap.assets if item in a.downloads), None)
        if asset is None:
            raise ValueError("descarga desconocida")
        self.service.downloads.start(item, asset.path)
        self._json({"ok": True, "downloads": self.service.downloads.snapshot()})

    def _download_cancel(self, payload: dict) -> None:
        download_id = payload.get("id")
        if not isinstance(download_id, str):
            raise ValueError("falta el id")
        self._json({"ok": self.service.downloads.cancel(download_id)})

    def _quit(self, _payload: dict) -> None:
        self._json({"ok": True})
        threading.Thread(target=self.server.shutdown, daemon=True).start()


def _task_dict(task) -> dict:
    return {
        "id": task.id,
        "title": task.title,
        "running": task.running,
    }


def public_env(values: dict[str, str]) -> dict[str, str]:
    return {key: values.get(key, "") for key in sorted(ENV_KEYS)}


AXIS_VALUES = {axis.key: {value for value, _ in axis.options} for axis in catalog.AXES}


def validate_make_vars(raw: dict) -> list[str]:
    """Convierte el objeto de ejes en `VAR=valor` validados contra el catálogo.

    El navegador es entrada no fiable y estos valores acaban como argumentos de
    `make`, que evalúa sus recetas en un shell. Se rechaza cualquier cosa que no
    sea un valor exacto del catálogo.
    """
    out: list[str] = []
    for key, value in raw.items():
        key = key.upper()
        if key == "WARMUP":
            if str(value) != "1":
                raise ValueError("WARMUP solo admite 1")
            out.append("WARMUP=1")
            continue
        if key not in AXIS_VALUES:
            raise ValueError(f"eje desconocido: {key}")
        if str(value) not in AXIS_VALUES[key]:
            raise ValueError(f"valor no válido para {key}: {value}")
        out.append(f"{key}={value}")
    return out


def serve(service: Service, port: int = 0, open_browser: bool = True) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"service": service})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    actual = server.server_address[1]
    url = f"http://127.0.0.1:{actual}/"
    print(f"GUI lista en {url}", file=sys.stderr, flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    return server
