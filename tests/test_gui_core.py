"""Tests del núcleo de la GUI: sin GTK, sin Docker, sin GPU.

`python3 -m unittest tests.test_gui_core` debe pasar en cualquier máquina,
incluida una sin Docker instalado ni display.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gui.core import actions, catalog, state
from gui.core.commands import Command, Repo
from gui.core.env_file import EnvFile, copy_example
from gui.core.make_commands import build, image_tags, remove_image, start

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestEnvFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / ".env"
        self.path.write_text(
            "# comentario\n"
            "DATA_PATH=/tmp/datos\n"
            'EXTRA_ARGS="--lowvram --api"\n'
            "PUID=1000\n",
            encoding="utf-8",
        )
        self.env = EnvFile(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_lee_valores_y_quita_comillas(self):
        values = self.env.values()
        self.assertEqual(values["DATA_PATH"], "/tmp/datos")
        self.assertEqual(values["EXTRA_ARGS"], "--lowvram --api")
        self.assertEqual(values["PUID"], "1000")

    def test_ignora_comentarios(self):
        self.assertNotIn("comentario", self.env.values())

    def test_actualiza_sin_perder_comentarios(self):
        self.env.set_many({"PUID": "1001"})
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("# comentario", text)
        self.assertEqual(self.env.values()["PUID"], "1001")

    def test_anade_clave_nueva_al_final(self):
        self.env.set_many({"NUEVA": "valor"})
        self.assertEqual(self.env.values()["NUEVA"], "valor")

    def test_cita_valores_con_espacios(self):
        self.env.set_many({"EXTRA_ARGS": "--lowvram --api"})
        self.assertIn('EXTRA_ARGS="--lowvram --api"', self.path.read_text(encoding="utf-8"))

    def test_escapa_dolar_para_que_al_cargar_no_expanda(self):
        self.env.set_many({"RUTA": "$HOME/x"})
        self.assertIn('"\\$HOME/x"', self.path.read_text(encoding="utf-8"))
        self.assertEqual(self.env.values()["RUTA"], "$HOME/x")

    def test_un_punto_y_coma_no_se_ejecuta_al_cargar(self):
        import subprocess

        self.env.set_many({"EXTRA_ARGS": "ok;touch pwned"})
        subprocess.run(
            ["bash", "-c", "set -a && . ./.env && set +a"],
            cwd=self.tmp.name,
            check=True,
        )
        self.assertFalse((Path(self.tmp.name) / "pwned").exists())
        self.assertEqual(self.env.values()["EXTRA_ARGS"], "ok;touch pwned")

    def test_rechaza_saltos_de_linea(self):
        with self.assertRaises(ValueError):
            self.env.set_many({"PUID": "1\ntouch pwned"})

    def test_copy_example_no_sobrescribe(self):
        self.assertFalse(copy_example(self.path, self.path))
        self.assertEqual(self.env.values()["PUID"], "1000")


class TestCommands(unittest.TestCase):
    def test_rechaza_sudo(self):
        with self.assertRaises(ValueError):
            Command(argv=["sudo", "docker", "ps"], cwd=Path("."), title="x")

    def test_rechaza_argv_vacio(self):
        with self.assertRaises(ValueError):
            Command(argv=[], cwd=Path("."), title="x")

    def test_start_compone_make_con_ejes(self):
        repo = Repo(Path("/repo"))
        cmd = start(repo, "krea2", ["ATTN=ck", "TE=gpu"])
        self.assertEqual(
            cmd.argv,
            ["make", "--no-print-directory", "krea2", "BENCH_DETACH=1", "ATTN=ck", "TE=gpu"],
        )

    def test_start_sin_preset_usa_run(self):
        repo = Repo(Path("/repo"))
        self.assertEqual(
            start(repo, None).argv,
            ["make", "--no-print-directory", "run", "BENCH_DETACH=1"],
        )

    def test_start_desde_env_usa_up_sin_ejes(self):
        repo = Repo(Path("/repo"))
        self.assertEqual(
            start(repo, None, from_env=True).argv,
            ["make", "--no-print-directory", "up", "BENCH_DETACH=1"],
        )

    def test_build_usa_el_compose_del_repo(self):
        repo = Repo(Path("/repo"))
        cmd = build(repo)
        self.assertIn("/repo/docker-compose.yml", cmd.argv)
        self.assertTrue(cmd.long_running)

    def test_build_no_cache(self):
        cmd = build(Repo(Path("/repo")), no_cache=True)
        self.assertIn("--no-cache", cmd.argv)

    def test_variante_sage_usa_dockerfile_directo(self):
        cmd = build(Repo(Path("/repo")), variant="sage")
        self.assertEqual(cmd.argv[:3], ["docker", "build", "--build-arg"])
        self.assertIn("forge-neo:sage", cmd.argv)

    def test_remove_image_valida_el_nombre(self):
        with self.assertRaises(ValueError):
            remove_image("forge-neo:latest; rm -rf /")

    def test_remove_image_acepta_los_conocidos(self):
        for tag in image_tags(Repo(Path("/repo"))):
            self.assertTrue(remove_image(tag).argv)


class TestCatalog(unittest.TestCase):
    """El catálogo duplica parte del Makefile: estos tests vigilan la deriva."""

    def setUp(self):
        self.makefile = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")

    def test_perfiles_coinciden_con_targets_del_makefile(self):
        self.assertIn("klein krea2 wan run: _launch-model", self.makefile)
        for preset in catalog.PRESETS:
            self.assertIn(f"{preset.target}:", self.makefile, f"falta el target {preset.target}")

    def test_perfiles_dicen_la_verdad_sobre_defaults(self):
        """Cada default del catálogo tiene que estar escrito en el Makefile.

        Se compara con espacios normalizados: el Makefile alinea `wan:   ATTN = ck`
        con espacios de más para que la columna quede recta.
        """
        import re

        # `klein: ATTN = flash` -> ("klein", "ATTN", "flash")
        declared = {
            (target, key, value)
            for target, key, value in re.findall(
                r"^(\w+):\s*(\w+)\s*=\s*(\S+)\s*$", self.makefile, flags=re.MULTILINE
            )
        }
        for preset in catalog.PRESETS:
            for key, value in preset.defaults.items():
                self.assertIn(
                    (preset.target, key, value),
                    declared,
                    f"el Makefile no fija {preset.target}: {key} = {value}",
                )

    def test_base_defaults_coinciden(self):
        for key, value in catalog.BASE_DEFAULTS.items():
            self.assertIn(f"{key} ?= {value}", self.makefile)

    def test_effective_axes_aplica_preset_y_override(self):
        krea2 = next(p for p in catalog.PRESETS if p.target == "krea2")
        values = catalog.effective_axes(krea2, {"TE": "cpu"})
        self.assertEqual(values["ATTN"], "ck")
        self.assertEqual(values["TE"], "cpu")
        self.assertEqual(values["VRAM"], "auto")

    def test_make_vars_omite_los_defaults(self):
        choice = catalog.LaunchChoice(preset="klein", axes={"ATTN": "flash", "VRAM": "normal"})
        self.assertEqual(choice.make_vars(), ["VRAM=normal"])

    def test_parse_y_render_respeta_comillas(self):
        tokens = catalog.parse_args('--foo "con espacios" --bar')
        self.assertEqual(tokens, ["--foo", "con espacios", "--bar"])
        self.assertEqual(catalog.render_args(tokens), "--foo 'con espacios' --bar")


class TestActions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "extensions").mkdir(parents=True)
        (self.root / ".env.example").write_text("DATA_PATH=/tmp/x\n", encoding="utf-8")
        for name in ("uno", "dos"):
            (self.root / "extensions" / name).mkdir()
        (self.root / "extensions" / "tres").mkdir()
        (self.root / "extensions" / "tres" / ".no-seed").write_text("", encoding="utf-8")
        # .env mínimo para que EnvFile no reviente al buscarlo.
        (self.root / ".env").write_text("DATA_PATH=/tmp/datos\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_seeded_ignora_las_de_no_seed(self):
        self.assertEqual(actions.seeded_extension_names(self.root), ["dos", "uno"])

    def test_create_env_no_sobrescribe(self):
        target = self.root / ".env"
        target.write_text("PUID=42\n", encoding="utf-8")
        result = actions.create_env(self.root)
        self.assertEqual(target.read_text(encoding="utf-8"), "PUID=42\n")
        self.assertTrue(result.skipped)

    def test_create_env_copia_si_falta(self):
        (self.root / ".env").unlink()
        result = actions.create_env(self.root)
        self.assertTrue(result.ok, result.errors)
        self.assertTrue((self.root / ".env").is_file())
        values = EnvFile(self.root / ".env").values()
        self.assertEqual(values["DATA_PATH"], str(self.root.resolve() / "models"))
        self.assertEqual(values["EXTENSIONS_PATH"], str(self.root.resolve() / "extensions"))

    def test_project_paths_primera_instalacion_junto_al_repo(self):
        env = EnvFile(self.root / "no-existe.env")
        paths = state.project_paths(env, self.root)
        self.assertEqual(paths.data_path, self.root.resolve() / "models")
        self.assertEqual(paths.extensions_path, self.root.resolve() / "extensions")

    def test_project_paths_ancla_rutas_relativas_al_repo(self):
        env_path = self.root / ".env"
        env_path.write_text("DATA_PATH=./models\nEXTENSIONS_PATH=./extensions\n", encoding="utf-8")
        paths = state.project_paths(EnvFile(env_path), self.root)
        self.assertEqual(paths.data_path, self.root.resolve() / "models")
        self.assertEqual(paths.extensions_path, self.root.resolve() / "extensions")
        self.assertEqual(paths.checkpoints_dir, self.root.resolve() / "models" / "models" / "Stable-diffusion")

    def test_no_borra_la_semilla_si_es_el_volumen_de_extensiones(self):
        with self.assertRaises(actions.UnsafePathError):
            actions.remove_seeded_extensions(self.root, self.root / "extensions", ["uno"])
        self.assertTrue((self.root / "extensions" / "uno").is_dir())

    def test_borra_solo_las_sembradas(self):
        dest = self.root / "data" / "extensions"
        dest.mkdir(parents=True)
        for name in ("uno", "manual"):
            (dest / name).mkdir()
        result = actions.remove_seeded_extensions(self.root, dest, ["uno", "manual", "tres"])
        self.assertTrue(result.ok, result.errors)
        self.assertFalse((dest / "uno").exists())
        self.assertTrue((dest / "manual").exists())

    def test_rechaza_nombres_con_ruta(self):
        dest = self.root / "data" / "extensions"
        dest.mkdir(parents=True)
        (self.root / "secreto").mkdir()
        result = actions.remove_seeded_extensions(self.root, dest, ["../../secreto"])
        self.assertTrue((self.root / "secreto").exists())
        self.assertTrue(result.skipped)

    def test_remove_data_rechaza_rutas_peligrosas(self):
        for dangerous in ("/", str(Path.home()), str(self.root)):
            with self.assertRaises(actions.UnsafePathError):
                actions.remove_data(Path(dangerous), self.root)

    def test_remove_data_borra_un_arbol_de_datos(self):
        data = Path(self.tmp.name) / "datos" / "forge"
        (data / "output").mkdir(parents=True)
        (data / "output" / "a.png").write_bytes(b"x")
        result = actions.remove_data(data, self.root)
        self.assertTrue(result.ok, result.errors)
        self.assertFalse(data.exists())

    def test_remove_data_rechaza_una_carpeta_personal_con_ficheros(self):
        home = Path(self.tmp.name) / "casa" / "secreto"
        home.mkdir(parents=True)
        (home / "id_rsa").write_text("no", encoding="utf-8")
        with self.assertRaises(actions.UnsafePathError):
            actions.remove_data(home, self.root)
        self.assertTrue((home / "id_rsa").exists())

    def test_remove_data_inexistente_no_falla(self):
        result = actions.remove_data(Path(self.tmp.name) / "no-existe" / "x", self.root)
        self.assertTrue(result.ok)
        self.assertTrue(result.skipped)

    def test_human_size(self):
        self.assertEqual(actions.human_size(0), "0 B")
        self.assertEqual(actions.human_size(1536), "1.5 KB")
        self.assertEqual(actions.human_size(12 * 1024**3), "12.0 GB")


class TestRequirements(unittest.TestCase):
    """Los requisitos se evalúan sobre un Snapshot falso: sin tocar la máquina."""

    def _snapshot(self, **overrides):
        from gui.core import state

        defaults = dict(
            docker=state.DockerState(
                installed=True, daemon_ok=True, compose_ok=True, version="29.9.1"
            ),
            container=state.ContainerState(),
            gpu=state.GpuState(
                available=True, name="RTX 4060", vram_mb=8188, driver="595.99", persistenced=True
            ),
            paths=state.ProjectPaths(
                data_path=Path("/tmp/datos"),
                extensions_path=Path("/tmp/datos/extensions"),
                models_dir=Path("/tmp/datos/models"),
                checkpoints_dir=Path("/tmp/datos/models/Stable-diffusion"),
                text_encoders_dir=Path("/tmp/datos/models/text_encoder"),
                loras_dir=Path("/tmp/datos/models/Lora"),
                controlnet_dir=Path("/tmp/datos/models/ControlNet/Krea2"),
                vae_dir=Path("/tmp/datos/models/VAE"),
            ),
            env_exists=True,
            image_exists=True,
            image_size="11.8 GB",
            nvidia_runtime=True,
        )
        defaults.update(overrides)
        return state.Snapshot(**defaults)

    def test_todo_en_verde_no_bloquea(self):
        from gui.core import requirements

        reqs = requirements.evaluate(self._snapshot())
        self.assertEqual(requirements.blockers(reqs), [])

    def test_sin_docker_bloquea(self):
        from gui.core import requirements, state

        snap = self._snapshot(docker=state.DockerState(installed=False))
        reqs = requirements.evaluate(snap)
        self.assertIn("docker", [r.key for r in requirements.blockers(reqs)])

    def test_permission_denied_menciona_el_grupo(self):
        from gui.core import requirements, state

        snap = self._snapshot(
            docker=state.DockerState(installed=True, permission_denied=True)
        )
        reqs = {r.key: r for r in requirements.evaluate(snap)}
        self.assertIn("grupo 'docker'", reqs["docker"].why)

    def test_sin_persistenced_avisa_sin_bloquear(self):
        from gui.core import requirements, state

        snap = self._snapshot(
            gpu=state.GpuState(
                available=True, name="RTX 4060", vram_mb=8188, driver="1", persistenced=False
            )
        )
        reqs = {r.key: r for r in requirements.evaluate(snap)}
        self.assertFalse(reqs["persistenced"].ok)
        self.assertFalse(reqs["persistenced"].blocking)
        self.assertEqual(requirements.blockers(requirements.evaluate(snap)), [])

    def test_el_runtime_nvidia_no_depende_de_persistenced(self):
        from gui.core import requirements, state

        sin_runtime = self._snapshot(
            gpu=state.GpuState(available=True, name="RTX", vram_mb=8000, persistenced=True),
            nvidia_runtime=False,
        )
        reqs = {r.key: r for r in requirements.evaluate(sin_runtime)}
        self.assertFalse(reqs["toolkit"].ok)
        self.assertFalse(reqs["toolkit"].blocking)

        con_runtime = self._snapshot(
            gpu=state.GpuState(available=True, name="RTX", vram_mb=8000, persistenced=False),
            nvidia_runtime=True,
        )
        reqs = {r.key: r for r in requirements.evaluate(con_runtime)}
        self.assertTrue(reqs["toolkit"].ok)
        self.assertFalse(reqs["persistenced"].blocking)

    def test_sin_imagen_bloquea(self):
        from gui.core import requirements

        snap = self._snapshot(image_exists=False, image_size="")
        keys = [r.key for r in requirements.blockers(requirements.evaluate(snap))]
        self.assertIn("image", keys)


class TestEstado(unittest.TestCase):
    """El parser de docker y nvidia-smi, con la salida fingida."""

    def _patch(self, responses):
        from unittest.mock import patch

        from gui.core import state

        def fake(argv):
            for needle, result in responses:
                if needle in argv:
                    return result
            return 1, "", f"sin fingir: {argv}"

        return patch("gui.core.state._run", fake)

    def test_el_mismatch_del_driver_se_lee_aunque_venga_por_stdout(self):
        from gui.core import state

        with self._patch([
            ("nvidia-smi", (18, "Driver/library version mismatch\n", "")),
        ]):
            gpu = state.gpu_state()
        self.assertFalse(gpu.available)
        self.assertIn("no coincide", gpu.detail)

    def test_docker_sin_permiso_no_se_confunde_con_ausente(self):
        from gui.core import state

        with self._patch([
            ("{{.ServerVersion}}", (1, "", "permission denied while trying to connect")),
        ]):
            docker = state.docker_state()
        self.assertTrue(docker.installed)
        self.assertTrue(docker.permission_denied)
        self.assertFalse(docker.daemon_ok)

    def test_el_contenedor_en_marcha_se_lee_del_inspect(self):
        from gui.core import state

        with self._patch([
            ("{{json .State}}", (0, '{"Running": true, "Status": "running"}', "")),
            ("{{.Config.Image}}", (0, "forge-neo:latest\n", "")),
        ]):
            container = state.container_state()
        self.assertTrue(container.running)
        self.assertEqual(container.image, "forge-neo:latest")

    def test_runtime_nvidia_y_la_imagen_sage(self):
        from gui.core import state

        with self._patch([
            ("{{json .Runtimes}}", (0, '{"runc": {}, "nvidia": {"path": "nvidia-container-runtime"}}', "")),
        ]):
            self.assertTrue(state.nvidia_runtime_present())
        with self._patch([
            ("forge-neo:sage", (1, "", "missing")),
            ("forge-neo:latest", (0, "11811160064\n", "")),
        ]):
            self.assertEqual(state.image_info("forge-neo:sage"), (False, ""))
            exists, size = state.image_info()
        self.assertTrue(exists)
        self.assertIn("GB", size)

    def test_sin_imagen_el_subtitulo_pide_construir_forge_neo_latest(self):
        from gui.core import state

        rebuild, advice, when = state.describe_image(False, None, None)
        self.assertTrue(rebuild)
        self.assertIn("forge-neo:latest", advice)
        self.assertIn("Todavía no existe", advice)
        self.assertEqual(when, "")

    def test_un_fichero_de_la_imagen_mas_nuevo_pide_reconstruir(self):
        from datetime import datetime, timezone

        from gui.core import state

        created = datetime(2020, 1, 15, 10, 0, tzinfo=timezone.utc)
        rebuild, advice, when = state.describe_image(True, created, created.timestamp() + 100)
        self.assertTrue(rebuild)
        self.assertIn("Conviene reconstruirla", advice)
        self.assertIn("2020", when)

    def test_la_imagen_posterior_a_sus_ficheros_no_pide_reconstruir(self):
        from datetime import datetime, timezone

        from gui.core import state

        created = datetime(2030, 6, 1, 12, 0, tzinfo=timezone.utc)
        rebuild, advice, _when = state.describe_image(True, created, created.timestamp() - 3600)
        self.assertFalse(rebuild)
        self.assertIn("no hace falta reconstruirla", advice)

    def test_la_fecha_de_docker_trae_nanosegundos(self):
        from gui.core import state

        parsed = state._parse_docker_time("2026-12-04T20:15:30.123456789Z")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.year, 2026)
        self.assertEqual(parsed.second, 30)
        self.assertEqual(parsed.microsecond, 123456)

    def test_el_mtime_ignora_lo_que_no_entra_en_la_imagen(self):
        import os

        from gui.core import state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
            (root / "README.md").write_text("docs\n", encoding="utf-8")
            os.utime(root / "Dockerfile", (1_700_000_000, 1_700_000_000))
            os.utime(root / "README.md", (1_800_000_000, 1_800_000_000))
            self.assertEqual(state.newest_image_input(root), 1_700_000_000)


class TestServicio(unittest.TestCase):
    def test_el_servicio_arranca_con_su_estado_interno(self):
        """Regresión: un método o propiedad mal colocado partió el constructor."""
        from gui.server.service import Service

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        service = Service(Path(tmp.name))
        # La caché del estado es lo que faltaba cuando el constructor quedó
        # partido por una propiedad intercalada: `snapshot()` reventaba.
        self.assertIsNone(service._last_snapshot)
        self.assertIsNotNone(service.snapshot())
        self.assertIsNone(service.log_key)

    def test_el_cursor_de_logs_sobrevive_al_recorte(self):
        from gui.core.commands import Command
        from gui.server.service import MAX_LINES, Task

        task = Task(
            id="a",
            command=Command(argv=["true"], cwd=Path("."), title="t"),
            title="t",
            started_at=0,
        )
        total = MAX_LINES + 10
        for index in range(total):
            task.append("stdout", str(index))
            task.trim(MAX_LINES)
        lines, sent = task.view_since(MAX_LINES)
        self.assertEqual(sent, total)
        self.assertEqual([line["text"] for line in lines], [str(i) for i in range(MAX_LINES, total)])

    def test_no_hay_dos_comandos_y_cancelar_sin_proceso_no_miente(self):
        from gui.core.commands import Command
        from gui.core.runner import Result
        from gui.server.service import Service

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        service = Service(Path(tmp.name))

        class Hold:
            def start(self, argv, cwd, on_line=None, on_done=None, env=None):
                self.on_done = on_done

            def cancel(self):
                return True

        holder = Hold()
        service._runner = holder
        command = Command(argv=["true"], cwd=Path(tmp.name), title="t")
        service.run(command)
        self.assertTrue(service.busy)
        with self.assertRaises(RuntimeError):
            service.run(command)
        with self.assertRaises(RuntimeError):
            service.exclusive(lambda: None)
        self.assertTrue(service.cancel())
        holder.on_done(Result(returncode=0, duration_s=0.1))
        self.assertFalse(service.busy)
        self.assertFalse(service.cancel())

    def test_si_el_primero_falla_no_arranca_el_siguiente(self):
        from gui.core.commands import Command
        from gui.server.service import Service

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        marker = root / "siguiente"
        service = Service(root)
        service.run(
            Command(argv=["false"], cwd=root, title="uno"),
            follow_up=Command(argv=["touch", str(marker)], cwd=root, title="dos"),
        )
        self.assertTrue(service._runner.wait(3))
        self.assertFalse(marker.exists())
        self.assertFalse(service.busy)
        self.assertNotEqual(service.task.returncode, 0)

    def test_si_el_primero_va_bien_sigue_el_segundo(self):
        import time

        from gui.core.commands import Command
        from gui.server.service import Service

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        marker = root / "siguiente"
        service = Service(root)
        service.run(
            Command(argv=["true"], cwd=root, title="uno"),
            follow_up=Command(argv=["touch", str(marker)], cwd=root, title="dos"),
        )
        for _ in range(50):
            if marker.exists() and not service.busy:
                break
            time.sleep(0.05)
        self.assertTrue(marker.exists())
        self.assertFalse(service.busy)
        self.assertEqual(service.task.returncode, 0)
        self.assertTrue(any("Empieza la construcción" in line["text"] for line in service.task.lines))


class TestRemoto(unittest.TestCase):
    def _git_env(self) -> dict[str, str]:
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(
            GIT_AUTHOR_NAME="test",
            GIT_AUTHOR_EMAIL="test@example.com",
            GIT_COMMITTER_NAME="test",
            GIT_COMMITTER_EMAIL="test@example.com",
        )
        return env

    def _git(self, repo: Path, *args: str) -> None:
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            env=self._git_env(),
            capture_output=True,
            text=True,
        )

    def test_un_readme_no_pide_reconstruir_y_el_dockerfile_si(self):
        import os
        import subprocess

        from gui.core import state

        with tempfile.TemporaryDirectory() as tmp:
            origin = Path(tmp) / "origin"
            clone = Path(tmp) / "clone"
            origin.mkdir()
            self._git(origin, "init", "-b", "main")
            (origin / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
            (origin / "README.md").write_text("a\n", encoding="utf-8")
            self._git(origin, "add", "Dockerfile", "README.md")
            self._git(origin, "commit", "-m", "base")
            subprocess.run(
                ["git", "clone", str(origin), str(clone)],
                check=True,
                env=self._git_env(),
                capture_output=True,
                text=True,
            )

            (origin / "README.md").write_text("b\n", encoding="utf-8")
            self._git(origin, "add", "README.md")
            self._git(origin, "commit", "-m", "docs")
            self._git(clone, "fetch")
            docs = state.remote_update(clone)
            self.assertFalse(docs.can_update)
            self.assertFalse(docs.image_changes)
            self.assertIn("no cambian la imagen", docs.advice)

            (origin / "Dockerfile").write_text("FROM scratch\n# x\n", encoding="utf-8")
            self._git(origin, "add", "Dockerfile")
            self._git(origin, "commit", "-m", "imagen")
            self._git(clone, "fetch")
            image = state.remote_update(clone)
            self.assertTrue(image.can_update)
            self.assertTrue(any(path.startswith("Dockerfile") for path in image.image_changes))
            self.assertIn("entran en la imagen", image.advice)

            (clone / "notas.txt").write_text("sin seguimiento\n", encoding="utf-8")
            self.assertTrue(state.remote_update(clone).can_update)

            (clone / "Dockerfile").write_text("local\n", encoding="utf-8")
            dirty = state.remote_update(clone)
            self.assertTrue(dirty.dirty)
            self.assertFalse(dirty.can_update)
            self.assertIn("modificaciones locales", dirty.advice)

    def test_una_rama_divergida_no_se_trae(self):
        import subprocess

        from gui.core import state

        with tempfile.TemporaryDirectory() as tmp:
            origin = Path(tmp) / "origin"
            clone = Path(tmp) / "clone"
            origin.mkdir()
            self._git(origin, "init", "-b", "main")
            (origin / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
            self._git(origin, "add", "Dockerfile")
            self._git(origin, "commit", "-m", "base")
            subprocess.run(
                ["git", "clone", str(origin), str(clone)],
                check=True,
                env=self._git_env(),
                capture_output=True,
                text=True,
            )
            (origin / "Dockerfile").write_text("FROM scratch\n# remoto\n", encoding="utf-8")
            self._git(origin, "add", "Dockerfile")
            self._git(origin, "commit", "-m", "remoto")
            (clone / "README.md").write_text("local\n", encoding="utf-8")
            self._git(clone, "add", "README.md")
            self._git(clone, "commit", "-m", "local")
            self._git(clone, "fetch")
            status = state.remote_update(clone)
            self.assertFalse(status.can_update)
            self.assertIn("divergido", status.advice)


if __name__ == "__main__":
    unittest.main()
