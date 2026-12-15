# Parches Forge Neo (Krea2)

| Patch | Qué hace |
|-------|----------|
| `krea2-features-backend.patch` | Moodboard + Identity Edit + Re-render (hooks K2 / Qwen3-VL). Portado a Neo `5998fb3` (2.33); ver "Tercera regeneración" abajo. |
| `krea2-features-backend-2.29.1.patch` | Versión anterior, válida solo para Neo `41359cd…` (2.29.1). Se conserva como referencia. |
| `krea2-features-backend.original.patch` | Original del toolkit (solo referencia; no aplicar en neo actual). |
| `qwen35-vision-attention-fix.patch` | Fix (2 partes): (1) `attention_function(...)` mal llamado en visión Qwen3-VL → `TypeError: attention_flash() missing k,v,heads` (upstream lo arregló por su cuenta en `41359cd`); (2) fallback a `attention_pytorch` cuando el encoder visual corre en CPU (lowvram offload) → `NotImplementedError: flash_attn::_flash_attn_forward ... 'CPU' backend`. |
| `qwen35-vision-attention-fix-2.29.1.patch` | Versión anterior del anterior, para Neo `41359cd…`. |
| `cmd-flags-numeric-types.patch` | Fix `/sdapi/v1/cmd-flags` (HTTP 500 `ResponseValidationError`): `FlagsModel` tipa cada flag como `type(default)` y los numéricos con `default=None` (`--port`, `--reserve-vram`, `--cuda-stream`) quedan como `str | None`; se relajan a `Any` esos campos. Ver `docs/attention-backends_09-10-2026.md`. |
| `wan-i2v-no-resize.patch` | Quita el `resize_reference(frame)` que 2.33 introdujo en `Wan.image_to_video` (`caaa2cca`). Esa función acota el lado máximo a `opts.reference_max_side` (1024) para referencias de img2img/ImageStitch; aplicada al conditioning de un I2V **amplía** el frame (`mode="area"` == nearest al ampliar) y luego `adaptive_resize` lo baja al latente. Medido: +46 % de detalle fino en el vídeo resultante. Ver "Wan I2V: resize de condición" abajo. |
| `wan-i2v-frames-validation.patch` | Sustituye los `assert` de `Wan.encode_first_stage` por `ValueError` con un mensaje accionable. Con un modelo Wan I2V en img2img y `Frames=1` (`batch_size=1`) el código toma la rama img2img y el `assert in_dim == 16` fallaba en silencio (`AssertionError` sin texto). Ahora indica que hay que usar `Frames` 17, 33, 49... (y lo inverso si se usan varios frames con un T2V). |
| `torch-compile-gguf-skip.patch` | Evita que `TorchCompileForForge` envuelva el modelo cuando sus pesos son `ParameterGGUF`: `torch.compile` falla con `InternalTorchDynamoError: 'ParameterGGUF' object has no attribute 'real_shape'` y deja el wrapper roto pegado al `KModel`, rompiendo también las tareas siguientes con preset `Automatic`. Ahora omite la compilación en GGUF (y retira cualquier wrapper previo). |
| `upscaler-swin2sr-bf16.patch` | Añade `Swin2SR` a la lista de arquitecturas de `modules/upscaler_utils.py::_model()` que se ejecutan con `torch.set_default_dtype(x.dtype)`. Sin eso, con "Prefer to load Upscaler in half precision" activo el modelo se carga en BF16 y todo upscale con Swin2SR falla con `RuntimeError: expected scalar type Float but found BFloat16`. Ver "Upscalers Swin2SR en bf16" abajo. |
| `taesd-flux2-pack-after-encode.patch` | El encoder TAESD de Flux.2 empaquetaba la imagen RGB a 32 canales antes de la red. La red espera RGB y su salida es el latente de 32 canales; el empaquetado 2x2 a 128 canales va después. Con "VAE for Encoding" en TAESD, Flux.2 Klein y Flux.3 Klein revientan al codificar (`shape '[1, 32, H/2, 2, W/2, 2]' is invalid`). |
| `krea2-img2img-reference-native-grid.patch` | Con "[Krea2] Enable Reference" en img2img, la imagen de entrada se codifica como referencia **al tamaño de salida** y se marca con `krea2_ref_fit` para que el DiT no la remuestree. Antes `resize_reference` la llevaba a un área de `reference_max_side`² (ampliando o reduciendo) y el DiT la volvía a redimensionar en latente: con los LoRA de edición solo salía nítido lo que cambia y el resto, borroso. Incluye el `import math` que faltaba en `krea.py`. Ver "Krea2 Enable Reference en img2img" abajo. |

---

# Krea2 Enable Reference en img2img

## Síntoma

img2img con `[Krea2] Enable Reference` y un LoRA de edición (`krea2_identity_edit_v2`,
`krea2_general_edit_v2`): la zona editada sale nítida y **todo lo demás**, borroso o pixelado.
Solo se libra la salida a 1024×1024 exacto.

## Causa

La imagen de img2img llega a `Krea2.encode_vision` ya al tamaño de salida, y allí pasaba por
`resize_reference(samples)`. Esa función no es un tope: escala **siempre** a un área de
`reference_max_side`² (1024² por defecto) y, al ampliar, `mode="area"` equivale a vecino más cercano.
Después `backend/nn/krea.py` ve que el latente de la referencia no mide lo mismo que el de salida y
lo vuelve a redimensionar **en latente** (`adaptive_resize(ref, W, H, "area", "center")`).

| Salida | Referencia (píxeles) | Latente ref → salida |
|---|---|---|
| 832×832 | 1024×1024 (ampliada) | 128 → 104 |
| 832×1216 | 848×1232 | 106×154 → 104×152 |
| 1280×1280 | 1024×1024 (reducida) | 128 → 160 (vecino más cercano) |
| 1024×1024 | 1024×1024 | sin remuestreo |

Los LoRA de edición copian de la referencia lo que no cambia, así que copian la versión degradada.
Lo editado se genera de cero y sale bien.

## Arreglo

La referencia que viene de img2img (`ini_latent`) se codifica sin `resize_reference` y se publica en
`dynamic_args.krea2_ref_fit`, el mismo flag que usa la extensión Identity Edit con "fit source to
output". El DiT mantiene así su propia rejilla, que es la de salida. Las referencias de ImageStitch
siguen igual (limitadas por `reference_max_side`). La imagen para Qwen3-VL (tope 768) no cambia.

Coste: la referencia ocupa tantos tokens como la salida. A más de 1 MP eso supone más VRAM que antes,
igual que con la extensión. Con hires fix por imagen en txt2img la referencia pasa a ir a resolución
hires.

Apaño sin rebuild: `Maximum Side Length for Reference Images` = 0. Así la escala queda en 1.0, pero
también quita el límite a ImageStitch, Klein y Qwen.

---

# Upscalers Swin2SR en bf16

## Síntoma

Con `prefer_fp16_upscalers` activo (ajuste "Prefer to load Upscaler in half precision"), cualquier
upscale con un Swin2SR revienta en el **primer tile**:

```
File "spandrel/architectures/Swin2SR/__arch/Swin2SR.py", line 239, in forward
    x = (attn @ v).transpose(1, 2).reshape(B_, N, C)
RuntimeError: expected scalar type Float but found BFloat16
```

El log lo muestra hasta 3 veces por trabajo (una por el postprocesado del txt2img, otra por el de
img2img y otra por un "Upscale" manual) porque el fallo es del modelo, no del pipeline: `do_upscale`
captura la excepción y devuelve la imagen sin escalar.

## Causa

`_model()` en `modules/upscaler_utils.py` ya envuelve con `torch.set_default_dtype(x.dtype)` las
arquitecturas que crean tensores sin dtype explícito dentro de spandrel: `ATD`, `DAT` y `DRCT`.
`Swin2SR` tiene el mismo problema pero estaba fuera de la lista:

```python
# Swin2SR.py:341 (spandrel)
def calculate_mask(self, x_size):
    img_mask = torch.zeros((1, H, W, 1))   # sin dtype → dtype por defecto (FP32)
```

Ese mask se recalcula en runtime siempre que `x_size != input_resolution` (o sea, siempre que se
upscalea: el checkpoint declara 64 px y los tiles van a 256). Con el modelo en BF16:

```
attn(BF16) + mask(FP32)  → promoción a FP32
attn(FP32) @ v(BF16)     → RuntimeError: expected scalar type Float but found BFloat16
```

La traza del `.to(x.device)` de la línea 402 (que **no** castea dtype, sólo mueve de dispositivo) es la
pista de que el mask es el único tensor fuera de dtype.

## Por qué sólo Swin2SR

`spandrel` elige precisión con `prefer_half`: primero `supports_half` (fp16), luego `supports_bfloat16`.
En la colección de upscalers habitual:

| upscaler | arquitectura | dtype con `prefer_fp16` | estado |
|---|---|---|---|
| `4x_foolhardy_Remacri` | ESRGAN | fp16 | OK |
| `4x-UltraSharpV2` | DAT | bf16 | OK (ya estaba en la lista) |
| `4x-UltraSharpV2_Lite` | PLKSR | fp16 | OK |
| `swin2srUpscalerX2And_customX2` | Swin2SR | bf16 | **fallaba** |

Swin2SR declara `supports_half = False` (por el `-100.0` del `masked_fill` y el `logit_scale`, que en
fp16 se saturan) y `supports_bfloat16 = True`, así que es el único que acaba en bf16 sin el workaround.

## Alternativas descartadas

- **Desactivar "Prefer to load Upscaler in half precision"** (`opts.prefer_fp16_upscalers = False`):
  funciona (todo en FP32) y es el apaño sin rebuild, pero cuesta el doble de VRAM en *todos* los
  upscalers y tira por tierra la ganancia de velocidad, para evitar un bug de un solo modelo.
- **Parchear `SwinTransformerBlock.calculate_mask`** para castear el mask a `self.attn.qkv.weight.dtype`:
  también funciona (probado), pero crea un segundo mecanismo para el mismo tipo de bug y sólo cubre ese
  tensor. El `set_default_dtype` cubre cualquier tensor que Swin2SR cree sin dtype en cualquier ruta,
  que es exactamente el caso que ya asumía upstream para las otras tres arquitecturas.
- **Forzar FP32 sólo en Swin2SR** desde `load_spandrel_model`: toca la política de precisión en el
  cargador (compartido con GFPGAN/CodeFormer vía `modelloader`) para un problema que es del forward.

## Verificación

Hecha con GPU real (RTX 4060, Neo 2.33, `prefer_fp16_upscalers = True`) sobre el contenedor en marcha:

- Antes del parche: los 5 ficheros de `/data/Models/ESRGAN` cargados con `prefer_half=True`; sólo el
  Swin2SR falla (`expected scalar type Float but found BFloat16`), el resto OK.
- Después: `POST /sdapi/v1/extra-single-image` con `upscaler_1` = cada uno de los cuatro upscalers,
  imagen de ruido 192×192 y `upscaling_resize = 2` → 384×384 en los cuatro, sin `Traceback` en el log.
  Es el camino de producción completo (`upscaler.do_upscale` → `upscale_with_model` → tiling en GPU con
  `composite_tiles_on_gpu`), no sólo el forward del modelo.
- `make forge-check`: los 5 parches aplican limpio contra `5998fb3` y `py_compile` pasa sobre
  `modules/upscaler_utils.py`.

**Alternativa sin rebuild:** desactivar "Prefer to load Upscaler in half precision" y reiniciar (la
opción es `needs_restart`). El parche es el que permite mantener el ajuste activo.

---



# Wan I2V: resize de condición

## Contexto

Al pasar a 2.33 se reportaron vídeos I2V notablemente más borrosos. `caaa2cca` ("references", 12 nov)
reescribió `Wan.image_to_video` y añadió `frame = resize_reference(frame)` antes de codificar la condición.
`resize_reference` nació para el flujo de *referencias*: reduce la imagen de referencia a
`opts.reference_max_side` (1024 por defecto). En un I2V la condición suele ser **menor** que 1024, así que
la función la **amplía**:

```
cond 480x640  → resize_reference (default 1024) → 880x1184   (x1.83)
                     ↓ VAE encode
latente 110x148 → adaptive_resize("bilinear") → 60x80         (salida 480x640)
```

`mode="area"` al **ampliar** equivale a `nearest` (verificado: `interpolate(x, size=2x, mode="area")` es
idéntico a `mode="nearest"`), así que el frame ampliado no aporta información — solo cuesta VRAM. Además
2.33 añadió el reescalado condicional `if image.shape[-2:] != tuple(latent_shape[-2:]): adaptive_resize(...,
"bilinear", "disabled")`, que se ejecuta siempre que la condición no coincide con la resolución de salida.

## Impacto medido (A/B con vídeo real)

Misma imagen, prompt, semilla y ajustes; única variable: el parche. Nitidez = mediana de
`|laplaciano| / |brillo|` sobre los frames (normalizada por contraste, para que no dependa de la escena).

| config | nitidez |
|--------|---------|
| 2.33 sin parche | 1.51 |
| 2.33 con parche | **2.21** (+46 %) |

Descartados por A/B, sin efecto medible: orientación 640x480 vs 480x640, refiner HN→LN, atención
Comfy-Kitchen INT8 vs fp16, y el propio latente de condición (el VAE real no pierde detalle en ese camino:
HF 0.187 → 0.196).

## Pero no era la causa principal

El factor dominante del "se ve borroso" resultó ser **la nitidez de la imagen de entrada**, no Forge. Con
la misma receta, cambiando solo la condición:

| imagen de condición | nitidez de entrada | nitidez del vídeo |
|---------------------|--------------------|-------------------|
| imagen blanda del usuario | 4.32 | **2.21** |
| primer frame de un vídeo nítido | 8.85 | **5.25** |

Wan 2.2 I2V a 4 pasos, CFG 1 y denoise 1.0 no inventa detalle: el latente inicial se descarta y el frame
entra solo como `concat_latent`, así que la salida hereda la nitidez de la condición. Con denoise < 1 sí
se conserva detalle, pero el vídeo deja de ser coherente (no hay movimiento real). Para vídeo de calidad
conviene generar la condición a 1280+ con un modelo de imagen y bajarla después a la resolución de vídeo.

## Arreglo

`wan-i2v-no-resize.patch` elimina la llamada y el import (que queda sin uso). El tamaño del vídeo no lo fija
`resize_reference` sino `p.width/p.height` y el latente, así que el resto del pipeline no cambia.

**Alternativa sin rebuild:** poner `Settings → Maximum Side Length for Reference Images` a `0`
(`opts.reference_max_side = 0` hace que `resize_reference` devuelva el tensor intacto). Evita el resize pero
es un ajuste global que también desactiva el tope en las referencias de img2img/ImageStitch; el parche solo
afecta a Wan I2V y además elimina el import muerto.

**Verificación:** `make forge-check` aplica los 4 parches y compila los 7 ficheros resultantes.
El smoke test real necesita GPU: `make build && make wan`, generar un I2V y comparar nitidez.

---

# Tercera regeneración (`41359cd` → `5998fb3`, 124 commits, 2.29.1 → 2.33)

## Por qué

El pin `41359cd` (2.29.1) es la última versión donde los parches propios aplicaban limpio. A partir de
`2.29.2` la deriva es estructural y no de contexto:

- `21886f41` **"Rewrite TextProcessingEngine"** borró `backend/text_processing/qwen3vl_engine.py` y lo
  sustituyó por `krea2_engine.py` + `_comfy.py` (SDClipModel/ClipTokenWeightEncoder de ComfyUI). El parche
  propio apuntaba a un fichero que ya no existe.
- `precompute_freqs_cis`, DeepStack (`deepstack_embeds`/`visual_pos_masks`) y `build_image_inputs`
  **pasaron a ser upstream**: Neo 2.29 ya trae la visión nativa de Qwen3-VL. La mayor parte del parche de
  julio es hoy código de serie, así que el parche que queda es mucho más pequeño (sin `_unpack_context`,
  sin el forward completo duplicado de `llama.py`).

## Cómo

El toolkit upstream ([RedNodeAI/forge-neo-krea2-toolkit](https://github.com/RedNodeAI/forge-neo-krea2-toolkit))
ya publicó en octubre (v3.0/v3.1) sus parches **reescritos sobre la visión nativa de Neo**, lo que evita
rehacer el port desde cero. El procedimiento:

1. `git apply` del `krea2-features-backend.patch` del toolkit v3.1 sobre el tag `2.29.2` (última base donde
   aplica limpio) y commit.
2. `git cherry-pick` de ese commit sobre `5998fb3` (2.33) → merge de 3 vías real.
3. Resolución manual de los conflictos de `backend/nn/llm/llama.py`:
   - `interleaved_mrope` y DeepStack: idénticos a upstream → se queda la versión de Neo (solo se conserva
     el comentario explicativo).
   - `Llama2_.forward`: se unifican firmas (`past_key_values` + `deepstack_embeds` + `**kwargs`).
   - `preprocess_embed`: la versión de Neo mueve el encoder visual a `text_encoder_device()`; se conserva
     eso y se añade encima el soporte de **lista de imágenes empaquetadas en un solo span** del patch
     (`packed`), que es lo que usa el Moodboard para que N referencias no se lean como una rejilla.
   - `Qwen3VL.forward`: Neo ya lo tiene; solo se añade el gate `native_vision_inputs` y `last_embeds_info`.
4. Regeneración de los parches propios con `git diff 5998fb3 HEAD -- <ficheros>`.

## Diferencias respecto al parche de 2.29.1

- Desaparece `qwen35-vision-attention-fix` de `llama.py`/`qwen3vl_engine.py`: esa lógica ya es upstream.
- `qwen35-vision-attention-fix` queda solo con el **fallback CPU** de `qwen35.py` más el enrutado a SDPA
  en `attention_flash` cuando hay máscara (evita el `ERROR` por bloque y por paso en Krea2 `ref_boost`).
- **Corrección propia (bug del toolkit v3.1 en Neo ≥ 2.29):** `_encode_with_moodboard` restauraba
  `native_vision_inputs = False` en el `finally`. Con Neo 2.29+ el valor por defecto es `True`, así que
  tras el primer Moodboard todas las codificaciones posteriores perdían DeepStack y MRoPE. Ahora se
  guarda el valor previo y se restaura ese.
- **Segunda corrección propia:** `Dockerfile` ya no pasa `--onnxruntime-gpu`; ese flag se eliminó en
  2.33 (`backend/args.py`). ORT-GPU se instala explícitamente más abajo (para ReActor).

## SHA pinned

- Forge Neo (`neo`) SHA verificado: `5998fb39ea347dfe3a72a8ec88a971e909ed8738` (tag `2.33`).
- Verificado en un clone limpio: los 3 parches aplican con `git apply --check` y `py_compile` pasa sobre
  los 6 ficheros resultantes. La verificación es **estática** (no hay GPU/torch aquí): el smoke test real
  es `make build && make krea2` con Moodboard e Identity Edit.
- Si `neo` avanza, **re-verificar** con `git apply --check --verbose` antes de dar por bueno el build; no
  asumir compatibilidad indefinida.

---

# Parche `krea2-features-backend`

## Origen

- Toolkit fuente: [RedNodeAI/forge-neo-krea2-toolkit](https://github.com/RedNodeAI/forge-neo-krea2-toolkit) @ `8aac7a745202` (commit del que se extrajo el patch original).
- Ficheros que toca: `backend/diffusion_engine/krea.py`, `backend/nn/krea.py`, `backend/nn/llm/llama.py`, `backend/text_processing/qwen3vl_engine.py`.
- El patch original vendorizado se conserva como `krea2-features-backend.original.patch` (solo referencia histórica, **no aplicar** contra el `neo` actual).

## Por qué se regeneró

El patch original dejó de aplicar limpio (`git apply --check`) contra Forge Neo (`Haoming02/sd-webui-forge-classic`, rama `neo`) por deriva de contexto:

- El import `from backend.modules.k_prediction import PredictionDiscreteFlow` en `krea.py` fue eliminado en el commit `644450e` ("k_predictor"), que introdujo `ForgeDiffusionEngine._get_predictor()` en `backend/diffusion_engine/base.py` como punto único de selección de predictor para todos los motores (`flux.py`, `qwen.py`, `wan.py`, etc.), no solo Krea2.
- Ese import solo aparecía como contexto en el hunk original (no como línea añadida/eliminada por el propio patch), por lo que el conflicto era puramente de "contexto que ya no existe", no un choque real de lógica.
- Fuera de ese refactor, no se detectaron más cambios estructurales relevantes en los ~50 commits entre la base original del toolkit y el HEAD actual de `neo` para estos 4 ficheros.

## Cómo se regeneró

1. Se clonó `neo` con profundidad suficiente (150 commits) y se identificó el commit `44ae1a4fd0d76d829df9689224b6e59f0711e9cb` ("empty") como la última base donde el patch original aplicaba limpio.
2. Se aplicó el patch original sobre ese commit (`git apply --verbose`, éxito en los 4 ficheros) y se creó un commit temporal con el resultado.
3. Se hizo `git cherry-pick` de ese commit sobre el HEAD actual de `neo`. Esto permite que Git resuelva un merge de 3 vías real (base = `44ae1a4`, ours = HEAD, theirs = patch aplicado) en vez de un simple parcheo por coincidencia de texto/contexto. Los 4 ficheros se fusionaron **sin conflictos**.
4. Se revisó manualmente diff a diff el resultado frente al HEAD original para detectar incompatibilidades silenciosas con el resto del código (ver bug corregido más abajo).
5. Se generó el diff final: `git diff <SHA-original> <SHA-con-features> -- <4 ficheros> > krea2-features-backend.patch`.
6. Se verificó en un `git worktree` limpio e independiente del mismo SHA: `git apply --check --verbose` (éxito) + `git apply --verbose` (aplicado limpio) + `python3 -m py_compile` sobre los 4 ficheros resultantes.

## Bug corregido durante la fusión

El patch original usaba `dynamic_args.pop("ref_boosts", None)` y `dynamic_args.pop("ref_fit", None)` en `backend/diffusion_engine/krea.py`, asumiendo que `dynamic_args` era un `dict` plano. En el `neo` actual (`backend/args.py`), `dynamic_args` es una **clase con metaclase** (`_DynamicArgsMeta`) que emula `__getitem__` / `__setitem__` / `__contains__` / `.get()`, pero **no implementa `.pop()`**.

Esto habría lanzado `AttributeError: type object 'dynamic_args' has no attribute 'pop'` en **cualquier generación normal con Krea2** (esa rama de código se ejecuta siempre que no hay moodboard ni edit armados, es decir, en el caso por defecto — no solo en un edge case). Se reprodujo el fallo de forma aislada con la metaclase real antes de corregir.

Corrección aplicada (comportamiento equivalente, compatible con la metaclase):

```python
dynamic_args["ref_boosts"] = []
dynamic_args["ref_fit"] = []
```

## SHA pinned

- Forge Neo (`neo`) SHA verificado: `41359cd4b8b89212b3dbad8c9af719160a12ed63` (ver "Segunda regeneración" abajo; SHA anterior `97ff3a4024be2f0d5316f16e868e5ef822768872`).
- El patch aplica limpio contra ese SHA exacto. Si `neo` avanza, **re-verificar** con `git apply --check --verbose` antes de dar por bueno el build; no asumir compatibilidad indefinida.

## Segunda regeneración (`97ff3a4` → `41359cd`, 81 commits, 2026-07-23 a 2026-09-18)

### Por qué se regeneró

Al intentar actualizar `FORGE_NEO_REF` al HEAD de `neo`, ninguno de los dos patches aplicaba limpio. A diferencia de la primera regeneración (deriva de contexto), esta vez hubo **choques de lógica reales**: upstream añadió su propia versión, más simple, de features que este patch ya cubría de forma más completa:

- **`7c866142` ("Krea 2 Edit")**: upstream agregó soporte nativo de conditioning por imagen de referencia para img2img normal (`opts.krea2_do_reference`, `self.ref_latents`/`self.ini_latent` inicializados en `ForgeDiffusionEngine.__init__` de `backend/diffusion_engine/base.py`, método `get_learned_conditioning_with_image(prompt, images)` + `encode_vision`). Es un mecanismo **automático y de una sola referencia**, distinto y no gated por el mismo flujo que Moodboard (`arm_moodboard`, activado explícitamente por la extensión) o Identity Edit (`arm_edit`).
- La misma idea, más simple, en `backend/nn/krea.py`: upstream metió su propio in-context edit path (`dynamic_args.ref_latents`, sin `ref_boosts`/`ref_fit`, usando `_imgids`/`adaptive_resize`) en el `forward()` del DiT, en el mismo punto donde este patch ya tenía su versión superset (boosts por-referencia, geometría "fit", `_imgids_offset`, `_ref_attn_bias`).
- **`backend/nn/llm/qwen35.py`**: upstream arregló por su cuenta la Parte 1 del bug de `qwen35-vision-attention-fix` (el `TypeError` de `attention_function(...)` mal llamado), pero moviendo la llamada a `attention_function(q, k, v, heads, skip_reshape=True)` **dentro** de `Qwen35VisionAttention.forward`, ya no en el `forward()` externo de la vision transformer. La Parte 2 (fallback a `attention_pytorch` en CPU/lowvram) seguía sin existir upstream.
- **`backend/text_processing/qwen3vl_engine.py`**: `tokenize()` cambió de firma — de `tokenize(self, texts, images=[])` (lista de tensores, con `self.image_template`) a `tokenize(self, texts: list[str], images: int = 0)` (imágenes como **conteo**, sin `image_template`, prependiendo `vision_block * images` directo al texto).

### Cómo se regeneró

Mismo método que la primera vez (cherry-pick para forzar un merge de 3 vías real en vez de parcheo por texto):

1. Se aplicó el patch existente sobre el SHA viejo (`97ff3a4`) — aplicó limpio, confirmando que no había drift adicional respecto a esa base.
2. Se hizo `git cherry-pick` de ese commit sobre el HEAD nuevo de `neo` (`41359cd`). Resultado: `backend/nn/llm/llama.py` y `backend/attention.py` se fusionaron **sin conflicto** (cambios upstream en áreas distintas: MRoPE intercalado de Qwen3-VL, DeepStack, offset de `attention_flash` con máscara). Hubo conflicto real en los otros 4 ficheros.
3. Cada conflicto se resolvió a mano, no por "tomar un lado":
   - `backend/diffusion_engine/krea.py`: se **conservaron ambos** mecanismos de referencia. El método nativo de upstream se renombró a `get_learned_conditioning_with_start_image` (mismo cuerpo) para no chocar de nombre con el `get_learned_conditioning_with_image` del patch (que es la ruta Moodboard, firma distinta). `get_learned_conditioning` ahora prueba, en orden: Identity Edit armado → Moodboard armado → referencia nativa de img2img (`opts.krea2_do_reference`) → texto plano. La rama de referencia nativa también limpia `dynamic_args["ref_boosts"]`/`["ref_fit"]` al activarse, para que boosts de un Identity Edit previo no se filtren a una referencia automática de img2img (esas dos claves no las limpia `dynamic_args.reset()`, ver `backend/args.py`).
   - `backend/nn/krea.py`: se tomó entera la versión del patch (superset funcional: boosts por-referencia + geometría "fit"; no-op cuando no hay refs armadas, igual que la versión nativa de upstream en ese caso). Se eliminó el helper `_imgids` y el import de `adaptive_resize` de upstream, que quedaban sin uso.
   - `backend/nn/llm/qwen35.py`: la Parte 2 (fallback CPU-safe) se reubicó dentro de `Qwen35VisionAttention.forward`, en el nuevo punto donde upstream ya llama a `attention_function` directo — la Parte 1 ya no hace falta, upstream la resolvió.
   - `backend/text_processing/qwen3vl_engine.py`: `tokenize()` se reescribió sobre la firma nueva (`images: int`), conservando el comportamiento del patch de no duplicar el vision block cuando el texto (Moodboard/Edit) ya lo trae incluido — el check pasó de comparar contra `self.image_template` (eliminado upstream) a comparar contra el propio `self.vision_block` en el texto ya construido. El hunk de `process_tokens` (expansión de multipliers de emphasis cuando hay imágenes) no dependía de nada de esto y se tomó tal cual del patch.
4. Se generó el diff final igual que antes: `git diff 41359cd 9fce477e -- <ficheros>`.
5. Se verificó en un clone limpio e independiente del SHA nuevo: `git apply --check --verbose` + `git apply --verbose` (ambos patches, ambos limpios) + `python3 -m py_compile` sobre los 6 ficheros resultantes.

### Riesgo específico de esta regeneración

Esta vez el conflicto era de **diseño**, no de contexto: hubo que decidir cómo conviven dos implementaciones independientes de "conditioning por imagen de referencia" (la nativa de upstream, simple y automática, vs. la de este patch, explícita y con más control) sin que una pise el estado de la otra. La lógica se revisó con cuidado (ver arriba).

### Bug real encontrado al probar con GPU (no detectable por `py_compile`)

A diferencia de la primera regeneración, esta vez sí se hizo una build completa y un `txt2img` real contra un checkpoint Krea2 (GPU RTX 4060, ver "Riesgos funcionales" — sigue siendo la única cobertura de runtime que existe). Primer intento: `AttributeError: 'SingleStreamDiT' object has no attribute '_unpack_context'`.

Causa: al resolver el primer conflicto de `backend/nn/krea.py` (bloque `get_learned_conditioning`/`encode_vision` de `diffusion_engine/krea.py`, no este), se copió literal la línea `context = self._unpack_context(context.squeeze(1))` del lado "theirs" (patch viejo) sin verificar que `_unpack_context` siguiera existiendo. **No existía**: upstream la eliminó porque movió el trabajo de "desempaquetar" el contexto (de `(b, seq, 12*2560)` plano a `(b, seq, 12, 2560)`) a `Qwen3VLTextProcessingEngine.__call__`, en `qwen3vl_engine.py` — el hunk nuevo `b, seq, fuse = z.shape; ...; z = z.reshape(b * seq, 12, 2560)` (no tocado por este patch, ver tabla de ficheros) ya entrega el contexto pre-desempaquetado por línea; `SingleStreamDiT.forward` upstream ahora usa `context` tal cual, sin reshape. Fix: se borró la línea (no hace falta reemplazarla por nada, `TextFusionTransformer.forward` sigue esperando el mismo shape 4D, solo que ya llega así).

Esto confirma lo que ya advertía este documento: la verificación estática (`git apply --check` + `py_compile`) prueba que el código **parsea**, no que sus asunciones de shape/contrato con el resto del archivo sigan siendo válidas tras un merge de 3 vías. Cualquier línea copiada de un lado del conflicto sin revisar si lo que llama sigue existiendo en el otro lado es sospechosa por defecto.

## Ficheros que toca el patch regenerado

- `backend/diffusion_engine/krea.py`
- `backend/nn/krea.py`
- `backend/nn/llm/llama.py`
- `backend/text_processing/qwen3vl_engine.py`

## Parche `qwen35-vision-attention-fix`

En `backend/nn/llm/qwen35.py`, el port de ComfyUI hacía originalmente:

```python
optimized_attention = attention_function(x.device, mask=False, small_input=True)
```

En Forge Neo, `attention_function` ya es la implementación concreta (`attention_flash` / sage / …) con firma `(q, k, v, heads, …)`, no un factory. Esa llamada disparaba el `TypeError` al usar Moodboard/Identity Edit (ruta visión).

### Parte 1: asignación, no llamada — **ya no aplica, resuelto upstream**

Desde `41359cd` (ver "Segunda regeneración" arriba), upstream movió la llamada dentro de `Qwen35VisionAttention.forward` como `attention_function(q, k, v, self.num_heads, skip_reshape=True)` — llamada correcta, sin el factory roto. Esta parte del fix ya no forma parte del patch; solo queda la Parte 2, reubicada en ese mismo punto.

### Parte 2: fallback CPU-safe (lowvram)

Con solo la Parte 1, el crash de `TypeError` desaparece, pero `attention_function` sigue siendo una **variable global fijada una vez al importar el módulo** según hardware (`attention_flash` si hay CUDA + flash-attn instalado). Si el encoder visual de Qwen3-VL se ejecuta en CPU (offload por `--lowvram` o por presión de VRAM durante Moodboard/Identity Edit), `attention_flash` llama a un kernel `flash_attn::_flash_attn_forward` que **solo tiene implementación registrada para CUDA** (y `Meta`, para tracing). El resultado es:

```
NotImplementedError: Could not run 'flash_attn::_flash_attn_forward' with arguments from the 'CPU' backend.
```

`attention_flash` en `backend/attention.py` ya captura esta excepción y reintenta con `operations.scaled_dot_product_attention` (fallback interno), pero eso implica: (a) un log de `ERROR` en cada forward de cada bloque visual (ruido, aparenta fallo real), y (b) el coste de lanzar y capturar la excepción de flash-attn en cada capa, en vez de decidir el kernel una sola vez por forward. Se corrige eligiendo el kernel según el device del tensor de entrada, replicando el patrón que ComfyUI usa para encoders visuales que pueden correr offloaded:

```python
from backend.attention import attention_function, attention_pytorch
...
optimized_attention = attention_function if q.device.type == "cuda" else attention_pytorch
```

(Desde `41359cd` esto vive dentro del loop `for q, k, v in zip(q_splits, k_splits, v_splits)` de `Qwen35VisionAttention.forward` — antes de la segunda regeneración se calculaba una sola vez en el `forward()` externo sobre `x.device`; ver "Segunda regeneración" arriba.)

`attention_pytorch` es CPU/CUDA-safe (usa `torch.nn.functional.scaled_dot_product_attention` sin forzar backend) y tiene la misma firma `(q, k, v, heads, skip_reshape=...)` que consume `Qwen35VisionAttention.forward`, por lo que es un *drop-in* sin tocar el resto de la ruta de visión.

Se descartaron las otras dos opciones evaluadas:

- **Forzar el encoder visual a CUDA en `llama.py` (`preprocess_embed`) y mover el resultado de vuelta**: rompe el propósito del offload por lowvram (el encoder visual es la parte más pesada en VRAM de la ruta Krea2/Moodboard) y es un cambio de gestión de memoria, no de selección de kernel de atención.
- **Parchear `attention_flash` para hacer fallback interno por device**: ya lo hace vía `try/except` genérico, pero de forma reactiva (excepción + log de error en cada capa) en vez de proactiva (decidir una vez por forward), y mezclaría lógica de selección de dispositivo dentro de una función pensada como kernel puro de atención.

Aplica sobre el mismo `FORGE_NEO_REF` que el patch Krea2.

---

## Riesgos funcionales no cubiertos por esta regeneración

La verificación ha sido **estática** (no hay `torch` en el entorno de trabajo para levantar el WebUI real), tanto en la primera regeneración (`97ff3a4`) como en la segunda (`41359cd`):

- No se ha probado generación real (moodboard, identity edit, ni fallback normal ni referencia nativa de img2img) en runtime.
- El bug de `dynamic_args.pop()` es la única incompatibilidad estructural detectada por inspección manual en la primera regeneración, pero no descarta regresiones sutiles derivadas de los commits de diferencia entre la base del toolkit y el HEAD actual (LoRA, cuantización, refactor de attention/convrot, `img2img refactor`) que no tocan directamente estos ficheros pero podrían interactuar en runtime (p.ej. `attention_function`, `UnetPatcher`, paths de cuantización).
- De la segunda regeneración, el punto que más se beneficiaría de una prueba real: la convivencia entre Identity Edit / Moodboard y la referencia nativa de img2img (`opts.krea2_do_reference`) en `get_learned_conditioning` de `backend/diffusion_engine/krea.py` — la lógica de reseteo de `dynamic_args["ref_boosts"]`/`["ref_fit"]` al pasar de una a otra se razonó por inspección de código, no se ejecutó.
- Recomendado: probar en un entorno con GPU/`torch` (moodboard, identity edit, e img2img con `krea2_do_reference` activado, incluyendo alternar entre los tres en la misma sesión) antes de considerar esto listo para producción.
