"""Catálogo de arranque: presets, ejes y flags de la línea de comandos.

Los presets y los flags son un espejo del Makefile (líneas 8-30 y 47-66). Se
duplican aquí porque la GUI necesita mostrarlos y explicarlos, y parsear el
Makefile para extraer comentarios en español sería más frágil que esta tabla.
Los **valores** no se duplican: la resolución de VRAM y la composición de
`EXTRA_ARGS` las hace `make`, no Python.

Si se cambia un preset en el Makefile hay que actualizar `PRESETS`; el test
`tests/test_gui_commands.py` avisa si divergen los nombres de los targets.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Preset:
    """Un target del Makefile con sus valores por defecto y su explicación."""

    target: str
    title: str
    subtitle: str
    # Los que el Makefile fija para ese target (`krea2: ATTN = ck`).
    defaults: dict[str, str]
    # A quién le sirve: se muestra siempre, no en tooltip.
    when: str
    # Aviso rojo/amarillo si se cumple algo.
    warning: str = ""


PRESETS: tuple[Preset, ...] = (
    Preset(
        target="klein",
        title="Flux.2 Klein 9B turbo",
        subtitle="Imagen · rápido · CFG 1, 4-8 pasos",
        # Solo lo que el Makefile fija para este target; lo demás cae a BASE_DEFAULTS.
        defaults={"ATTN": "flash"},
        when="Quieres imágenes sueltas y no usas referencias visuales.",
        warning="",
    ),
    Preset(
        target="krea2",
        title="Krea 2 turbo",
        subtitle="Imagen + referencias (Moodboard / Identity Edit)",
        defaults={"ATTN": "ck", "TE": "gpu"},
        when="Necesitas mantener un personaje o estilo entre imágenes.",
        warning="",
    ),
    Preset(
        target="wan",
        title="Wan 2.2 turbo",
        subtitle="Vídeo e imagen a vídeo · ~32k tokens",
        defaults={"ATTN": "ck"},
        when="Quieres generar vídeo o animar una imagen.",
        warning=(
            "No lo combines con Sparse Attention en la UI: instala un override "
            "que sustituye el backend de atención."
        ),
    ),
)


@dataclass(frozen=True)
class Axis:
    """Un eje del Makefile: `ATTN=`, `VRAM=`, `TE=`, `STREAM=`."""

    key: str  # nombre de la variable de make
    title: str
    help: str
    options: tuple[tuple[str, str], ...]  # (valor, explicación)
    default: str = "auto"

    def label(self, value: str) -> str:
        for candidate, explanation in self.options:
            if candidate == value:
                return f"{candidate} — {explanation}"
        return value


AXES: tuple[Axis, ...] = (
    Axis(
        key="ATTN",
        title="Atención",
        help=(
            "Cómo se calcula la atención. Es lo que más cambia el tiempo y, "
            "en algunos casos, el resultado."
        ),
        options=(
            ("flash", "el de la imagen; estable y bit-exacto"),
            ("ck", "INT8; rinde en secuencias largas, no es bit-exacto"),
            ("sage", "experimental; exige la imagen forge-neo:sage"),
            ("sage-triton", "experimental por Triton; exige la imagen forge-neo:sage"),
        ),
    ),
    Axis(
        key="VRAM",
        title="Memoria (VRAM)",
        help=(
            "auto mide la GPU y elige el perfil. Fíjalo solo si la detección "
            "se equivoca o quieres comparar."
        ),
        options=(
            ("auto", "detecta con nvidia-smi: ≥20 GB high, ≥12 GB normal"),
            ("8gb", "fuerza el perfil de 8 GB con offload a RAM"),
            ("normal", "fuerza normalvram (bf16, sin offload del UNet)"),
            ("high", "fuerza highvram: todo el modelo en VRAM"),
        ),
    ),
    Axis(
        key="TE",
        title="Text encoder",
        help=(
            "Dónde corre el codificador de texto. Solo importa con Krea 2: "
            "es el que lee las imágenes de referencia."
        ),
        options=(
            ("auto", "Forge decide (con --lowvram lo pone en CPU)"),
            ("gpu", "en GPU; imprescindible si mandas imágenes de referencia"),
            ("cpu", "en CPU; ahorra VRAM, pero el prefill de referencias es lentísimo"),
        ),
    ),
    Axis(
        key="STREAM",
        title="Solape de offload",
        help=(
            "Sube los pesos a la GPU mientras calcula, en vez de esperar. "
            "Desactivarlo solo sirve para medir la diferencia."
        ),
        options=(
            ("on", "activo (recomendado)"),
            ("off", "desactivado; solo para benchmarks"),
        ),
        default="on",
    ),
)

# Valores por defecto del propio Makefile (ATTN ?= flash, VRAM ?= auto, …).
BASE_DEFAULTS: dict[str, str] = {"ATTN": "flash", "VRAM": "auto", "TE": "auto", "STREAM": "on"}


@dataclass(frozen=True)
class Flag:
    """Un flag de COMMANDLINE_ARGS que el usuario puede tocar en modo avanzado."""

    flag: str
    title: str
    help: str
    # `choice`: lista cerrada; `text`: valor libre (p. ej. --reserve-vram 2).
    kind: str = "switch"  # switch | choice | text
    choices: tuple[str, ...] = ()
    value_help: str = ""
    default_on: bool = False
    group: str = "Memoria"


FLAGS: tuple[Flag, ...] = (
    Flag(
        flag="--cuda-malloc",
        title="Asignador de CUDA",
        help="Usa el asignador de PyTorch con pools por stream. Reduce la fragmentación.",
        default_on=True,
        group="Memoria",
    ),
    Flag(
        flag="--pin-shared-memory",
        title="Fijar memoria compartida",
        help=(
            "Evita que el sistema mueva a disco la memoria que se copia a la GPU. "
            "El compose ya sube el límite que necesita."
        ),
        default_on=True,
        group="Memoria",
    ),
    Flag(
        flag="--mmap-torch-files",
        title="Cargar pesos con mmap",
        help="No lee los pesos enteros a RAM al arrancar; los trae bajo demanda.",
        default_on=True,
        group="Memoria",
    ),
    Flag(
        flag="--lowvram",
        title="Perfil lowvram",
        help="Deja el modelo troceado y lo va subiendo por partes. Para 8 GB.",
        group="Memoria",
    ),
    Flag(
        flag="--normalvram",
        title="Perfil normalvram",
        help="El modelo entero en bf16, sin offload del UNet. Para 12-20 GB.",
        group="Memoria",
    ),
    Flag(
        flag="--highvram",
        title="Perfil highvram",
        help="Todo en VRAM, sin trocear. Para 20 GB o más.",
        group="Memoria",
    ),
    Flag(
        flag="--cuda-stream",
        title="Offload asíncrono",
        help="Solapa la subida de pesos con el cálculo. Solo tiene efecto con lowvram.",
        default_on=True,
        group="Memoria",
    ),
    Flag(
        flag="--reserve-vram",
        title="VRAM reservada (GB)",
        help="Deja libre esa cantidad para el sistema y el escritorio.",
        kind="text",
        value_help="por ejemplo 2",
        group="Memoria",
    ),
    Flag(
        flag="--fp8_e4m3fn-unet",
        title="UNet en fp8",
        help="Guarda el UNet en 8 bits. Ahorra VRAM con muy poca pérdida.",
        group="Precisión",
    ),
    Flag(
        flag="--bf16-unet",
        title="UNet en bf16",
        help="Precisión completa. Necesita VRAM de sobra.",
        group="Precisión",
    ),
    Flag(
        flag="--text-enc-device",
        title="Dispositivo del text encoder",
        help="Equivale al eje TE del modo guiado; aquí se fija explícitamente.",
        kind="choice",
        choices=("cuda", "cpu"),
        group="Precisión",
    ),
    Flag(
        flag="--listen",
        title="Escuchar en toda la red",
        help="Publica la WebUI fuera de localhost. El compose ya lo activa.",
        default_on=True,
        group="Servicio",
    ),
    Flag(
        flag="--api",
        title="API HTTP",
        help="Expone la API en /docs, además de la WebUI. El compose ya lo activa.",
        default_on=True,
        group="Servicio",
    ),
)

# Flags que el Makefile pone en cada perfil. Sirven para avisar en la UI cuando
# el usuario activa dos perfiles incompatibles a la vez.
VRAM_FLAGS = ("--lowvram", "--normalvram", "--highvram")
UNET_FLAGS = ("--fp8_e4m3fn-unet", "--bf16-unet")


def parse_args(raw: str) -> list[str]:
    """Trocea EXTRA_ARGS respetando comillas, igual que lo hace el shell."""
    import shlex

    try:
        return shlex.split(raw)
    except ValueError:
        # Comillas sin cerrar mientras el usuario escribe: se parte por espacios.
        return raw.split()


def render_args(tokens: list[str]) -> str:
    """Compone EXTRA_ARGS citando solo lo que lo necesita."""
    import shlex

    return " ".join(shlex.quote(token) if any(c in token for c in " \t'\"") else token for token in tokens)


@dataclass
class LaunchChoice:
    """Lo que la UI decide que se ejecute."""

    preset: str | None = None  # target de PRESETS
    axes: dict[str, str] = field(default_factory=dict)  # ATTN/VRAM/TE/STREAM

    def make_vars(self) -> list[str]:
        argv: list[str] = []
        for axis in AXES:
            value = self.axes.get(axis.key)
            if value and value != BASE_DEFAULTS.get(axis.key):
                argv.append(f"{axis.key}={value}")
        return argv

    def describe(self) -> str:
        parts = [f"make {self.preset or 'run'}"]
        parts += self.make_vars()
        return " ".join(parts)


def effective_axes(preset: Preset | None, overrides: dict[str, str]) -> dict[str, str]:
    """Aplica los overrides de la UI sobre los valores por defecto del preset."""
    values = dict(BASE_DEFAULTS)
    if preset:
        values.update(preset.defaults)
    values.update({k: v for k, v in overrides.items() if v})
    return values
