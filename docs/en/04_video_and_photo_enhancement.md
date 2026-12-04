# Video and photo enhancement: classic, Real-ESRGAN and RealBasicVSR

[Español](<../articulos/04_mejora_de_video_y_foto.md>) · **English**

*QuickRevive technical series, article 4.*

## Abstract

QuickRevive upscales old videos and photos (still cameras, digitized DV/VHS camcorder footage,
old phones) to 1080p or 4K, entirely on the user's machine, without network access. It offers three
paths with very different costs: a **classic** chain of ffmpeg filters (`bwdif` deinterlacing,
`hqdn3d` noise removal, Lanczos to square pixels with a BT.709 matrix, and `cas` adaptive
sharpening), an **image AI** (Real-ESRGAN `realesr-general-x4v3` in ONNX, tiled with overlap,
with "texture give-back" from the Lanczos upscale) and a **video AI** (RealBasicVSR, converted
to five ONNX graphs without PyTorch, with bidirectional recurrent propagation across frames). The
speed stated in the interface is ×0.9, ×9 and ×100 the video's duration (640×480 → 4K, GTX 1650).
We formalize why a linear filter cannot invent detail, and describe how the work is split
between ffmpeg and onnxruntime (DirectML), the before/after preview, trimming to segments
and the validation rule: a result is OK only if it decodes completely, with the requested duration
and size. The 38 tests in `tests/test_mejorar.py` and `tests/test_mejorar_foto.py` pass.
No quality metrics (PSNR, SSIM, LPIPS) have been measured: we state this explicitly as future work.

**Keywords:** super-resolution, Real-ESRGAN, RealBasicVSR, ONNX, DirectML, Lanczos, CAS,
deinterlacing, ffmpeg, output validation.

## 1. Introduction

### 1.1 The problem for the user

A 640×480 video recorded twenty years ago looks blurry and noisy on a 4K screen. The
user wants to "see it better" without knowing what interlacing, SAR or BT.709 are, and without
waiting all night only to find out they don't like the result. They also want guarantees: that the
original is not touched, that the new file plays all the way through and that, if they chose a
segment, exactly that segment comes out.

### 1.2 Formulation

Let `x` be the ideal high-resolution (HR) image and `y` the observed one (LR). The classic
degradation model is

```
y = D_s(H x) + n          (1)
```

with `H` a blur (optics, motion, the sensor's anti-aliasing filter), `D_s` a downsampling by
factor `s` and `n` noise (thermal, tape grain) plus the quantization error of compression
(JPEG/MPEG blocks). Real video also has interlacing: each frame is two fields captured at
different instants, and `D_s` acts vertically with alternating phase.

Upscaling means estimating `x` from `y`. The operator `A = D_s H` maps N_HR rows to N_LR columns
with `N_LR = N_HR / s²`; its kernel has dimension at least `N_HR (1 − 1/s²)` (for `s = 4`, 94 %
of the space). Every `x' = x + z` with `z ∈ ker(A)` explains the observation equally well. Some
**prior** information is therefore needed to pick a solution.

**Why a filter does not invent detail.** A linear shift-invariant interpolator (bilinear, bicubic,
Lanczos-3) produces `x̂ = U_s y = Σ_k y[k] · L(t − k)`. Its spectrum is that of `y` (periodic, limited to
the Nyquist band of the LR grid, |ω| < π/s on the HR grid) multiplied by the response of
`L`, which is roughly a low-pass of that same band. Frequencies above π/s in HR,
which is where "4K detail" lives, come out almost zero: the filter always picks the solution with the
least high-frequency energy. The subsequent sharpening (`cas`) multiplies frequencies that **already exist**
(it enhances edges adaptively to local contrast) but it does not create information outside the
band either. That is why the application itself tells the user so when upscaling more than ×2 with the
classic method (`mejorar.py:_resumen`: «agrandar no inventa detalle» (upscaling does not invent detail)).

For photos, the AI acts only when upscaling is needed (`mejorar_foto.py`: `if ia and agrandar`). A
camera photo that already reaches the requested size (for example 4000×3000 at 4K) keeps its size and
is only denoised, so AI and classic come out almost the same. The preview returns the original size
(`ancho_original`, `alto_original`) and the interface warns about this case instead of leaving the user
to look for a difference that is not there.

**What a network does.** A super-resolution network learns `f_θ(y) ≈ argmax_x p(x | y)` (or something between
the mean and the mode, depending on the loss) from synthetic pairs `(x, y)` generated with
degradations like (1). The *prior* is the training data: the network **does** fill the
high band, with plausible textures, not necessarily true ones. In video, several frames
`y_{i−k..i+k}` of the same object at different subpixel positions provide independent
observations of `x_i`: temporal propagation shrinks the part of the kernel that has to be guessed.

### 1.3 Contributions

1. A complete, tested classic chain (detected deinterlacing, cleanup, square pixels,
   BT.709, sharpening) that is the ×0.9 cost baseline.
2. Real-ESRGAN x4 in a single ONNX graph that includes the conversions and "texture give-back", so that
   the GPU (DirectML) does all the per-frame work; with an equivalence test against the
   CPU version.
3. RealBasicVSR converted to ONNX **without PyTorch**, split into five pieces with the temporal loop in
   Python, processed in overlapping segments with a segment length based on free RAM.
4. One-frame preview with the chosen method, exact segments and a common validation rule.

## 2. Related work

Summary of `docs/en/00_state_of_the_art.md`, section 4 (GitHub data as of
2026-12-03).

| Project | URL | License | Relation to QuickRevive |
|---|---|---|---|
| Real-ESRGAN | https://github.com/xinntao/Real-ESRGAN | BSD-3-Clause | Origin of the `realesr-general-x4v3` model; its `--tile`, `--tile_pad`, `--outscale` options inspire the overlapping tiles and the final fit to size. |
| RealBasicVSR | https://github.com/ckkelvinchan/RealBasicVSR | Apache-2.0 | Origin of the video AI; its `--max-seq-len` is equivalent to our segments. Unmaintained since 2023-06. |
| MMagic (formerly mmediting) | https://github.com/open-mmlab/mmagic | Apache-2.0 | The network definition (`flow_warp`, `ResidualBlocksWithInputConv`) comes from here; we reimplement it as an ONNX graph. Depends on mmcv, heavy on Windows. |
| Video2X | https://github.com/k4yt3x/video2x | **AGPL-3.0** | Streaming pipeline with no frames on disk, and RIFE for interpolation. Only the idea (`rawvideo` pipes) was taken, not the code. Requires Vulkan. |
| Upscayl | https://github.com/upscayl/upscayl | **AGPL-3.0** | One-button UX and slider preview. Community models (UltraSharp, Remacri), several of them **CC BY-NC-SA** (non-commercial). |
| chaiNNer / spandrel | https://github.com/chaiNNer-org/chaiNNer · https://github.com/chaiNNer-org/spandrel | GPL-3.0 / MIT | Node chains; spandrel separates permissive architectures from non-commercial ones (`spandrel_extra_arches`). |
| Real-CUGAN | https://github.com/bilibili/ailab | no clear license | Discrete denoise levels; aimed at anime. |
| API-ReescaladoMejora | https://github.com/davichos2/API-ReescaladoMejora | **no license** | FastAPI + PyTorch prototype with Real-ESRGAN; contributes the idea of a comparative benchmark (PSNR/SSIM, CRF sweep). Nothing can be copied. |
| RIFE | (via Video2X) | — | Frame interpolation; not implemented in QuickRevive. |

Main differences: QuickRevive does not depend on PyTorch, Vulkan or ncnn (it uses onnxruntime with
DirectML, available on any GPU with Direct3D 12), does not write frames to disk, and validates every
output by decoding it completely. In exchange, it offers a single image model and a single video model, with no
catalog.

## 3. Method

### 3.1 Analysis of the input video

`mejorar.py:_examinar` gets width, height, fps, duration and codecs (`reparar_video._info`), reads the
SAR (*sample aspect ratio*) from ffmpeg's `Video:` line and the field order (`progressive`,
`top first`…). If the container does not declare it, `mejorar.py:_entrelazado` runs the `idet` detector
on the first 300 frames and declares the video interlaced if `TFF + BFF > max(10, progressive)`. ffmpeg
may print the summary more than once (the first one sometimes all zeros): the one with the largest sum is used.

### 3.2 Target size

`mejorar.py:tamano_destino(ancho, alto, sar, resolucion)`:

```
ancho_real = ancho · sar_num / sar_den          # square pixels (DV 720×480 with SAR 8:9 → 640)
lado = {igual: 0, 1080p: 1080, 4K: 2160}
if lado = 0 or min(ancho_real, alto) ≥ lado:  (w, h) = (ancho_real, alto)       # never shrinks
if landscape:  (w, h) = (ancho_real · lado / alto, lado)
if portrait:   (w, h) = (lado, alto · lado / ancho_real)
round each side to the nearest even number (≥ 2)
```

The short side governs, so a 720×1280 portrait phone video goes to 2160×3840 and not to 1215×2160. The cases
are pinned in `test_tamano_destino` (8 cases, including 854×480 → 1922×1080 due to rounding to even).

### 3.3 Classic path

`mejorar.py:filtros_video` builds, in this order:

1. `bwdif=mode=send_frame:parity=auto:deint=all`, only if interlaced. "Bob Weaver"
   deinterlacing: one output frame per input frame, interpolating the missing field with
   spatial and temporal information.
2. `hqdn3d=3:2.5:4:3` if cleanup is requested: spatial smoothing (luma 3, chroma 2.5) and temporal
   (luma 4, chroma 3). The temporal part is what removes the most grain; the values are moderate "so as not to leave
   trails" (comment in the code). There is no measured parameter sweep.
3. `scale=w:h:flags=lanczos+accurate_rnd+full_chroma_int:out_range=tv`, plus
   `out_color_matrix=bt709` if the target is HD (height ≥ 720 or width ≥ 1280). SD uses BT.601; if
   the matrix is not converted when going to HD, colors (especially skin tones and greens) shift
   in any player that assumes BT.709 for HD. The output is tagged accordingly
   (`_args_salida`: `-colorspace/-color_primaries/-color_trc bt709`, `-color_range tv`).
4. `cas=strength=0.45` if the size changed (*Contrast Adaptive Sharpening*).
5. `setsar=1,format=yuv420p`.

Sound: `mejorar.py:filtros_audio` (`adeclick`, `highpass=70`, `afftdn`, `dynaudnorm`, 48 kHz) and,
if the original is 8-16 kHz, the band replication from `core/agudos.py`. Both are covered in
article 05; here all that matters is that the prepared sound enters as the encoder's second input
in all three paths.

### 3.4 Image AI: tiled Real-ESRGAN x4

Chain (`mejorar_ia.py:mejorar`), with no intermediate files:

```
ffmpeg (decodes, -hwaccel auto, segment, bwdif/hqdn3d, square pixels, rgb24) ─pipe→
  Python: for each frame different from the previous one → agrandar_cuadro (x4) [+ texture]
─pipe→ ffmpeg (rawvideo x4 → Lanczos to target, BT.709, encoder) + sound
```

The preceding filters are those of the classic path without scaling (`filtros_video(..., escalar=False)`),
with the final `setsar=1,format=yuv420p` replaced by `scale=w0:alto,setsar=1,format=rgb24`, where
`w0` is the width in square pixels. ffmpeg repeats frames to keep a constant frame rate;
`por_cuadro` compares the bytes and does not recompute the repeated ones.

**Tiles** (`mejorar_ia.py:agrandar_cuadro`): the frame is traversed in blocks of `_TESELA = 512`
input pixels with `_SOLAPE = 12` pixels of context on each side; from each block's output only
the central part (×4) is copied. This bounds GPU memory regardless of the frame
size. Accuracy depends on the overlap covering the network's receptive field; we did not measure it,
but `test_ia_teselas_no_dejan_juntas` checks, with 96-pixel tiles on a 200×260 frame, that
the mean difference against the whole frame is < 2 levels out of 255.

**Texture give-back.** The network smooths out fine, low-contrast textures (cloth, skin, hair). Let `y↑ =
Lanczos_×4(y)` and `G_σ` a Gaussian blur with σ = `_RADIO_TEXTURA` = 6 px at the ×4 scale. The
output is

```
x̂ = clip( f_θ(y) + α · (y↑ − G_σ * y↑) , 0, 255 )      α = textura = 0.6 by default   (2)
```

that is, the network's edges plus the high band of the classic upscale (`mejorar_ia.py:devolver_textura`).
With α = 1 the grain also comes back; with α = 0, the network alone. `test_ia_devuelve_la_textura_fina`
measures it on a synthetic "cloth": the fine-detail energy (mean of |a − G_6 a|) of the network alone is
< 1.0 and with α = 0.6 it is more than 3 times higher.

**Everything on the GPU.** `herramientas/armar_modelo_ia.py:armar` wraps the model in a graph with
input `uint8 (1, h, w, 3)` and output `uint8 (1, 4h, 4w, 3)`: conversion to floating point, Real-ESRGAN,
the texture (2) and the clipping. Two details:

- Blur and upscaling are linear, so the detail is computed at the original size with
  σ/4 (a kernel 4 times shorter, 16 times fewer pixels) and then upscaled.
- The ×4 upscale is a **separable transposed convolution** with a 24-tap Lanczos-3
  kernel (`_lanczos_x4`, stride 4, padding 10, each phase normalized to sum 1), because ONNX's bicubic
  `Resize` is not executed by DirectML and would fall back to the CPU ("15 times slower", according to the
  builder's comment; no test measures it).

`test_modelo_completo_da_lo_mismo_que_por_procesador` checks that the mean difference between the
full graph and basic `agrandar_cuadro` + `devolver_textura` on the CPU is < 1 level, and that
with α = 0 it differs by at most 1 level from the network alone. `test_modelo_completo_se_puede_rearmar` rebuilds
the graph and requires bit-for-bit equality with the one in `modelos/`.

Session (`mejorar_ia.py:_sesion`): DirectML or CUDA providers if available, with
`enable_mem_pattern = False` and sequential execution (a DirectML requirement), and the CPU as
fallback; if creating the session fails, it retries with CPU only.

### 3.5 Video AI: RealBasicVSR

RealBasicVSR = pre-cleaning + BasicVSR (bidirectional propagation with optical-flow
alignment) + ×4 reconstruction. For frame `i`, with `c_i` the cleaned frame and `W(h, f)` the
warping of a 64-channel map according to flow `f`:

```
c_i   = C^k(y_i),  repeat C up to 3 times while 255 · mean|C(c) − c| ≥ 5         (limpiar)
f_i→j = SPyNet(c_i, c_j)                                                       (spynet)
h_i^b = R_b( [c_i, W(h_{i+1}^b, f_i→i+1)] ),  h_n^b = 0                         (paso_atras)
h_i^f = R_f( [c_i, W(h_{i−1}^f, f_i→i−1)] ),  h_{−1}^f = 0                      (paso_adelante)
x̂_i   = PixelShuffle²(conv(h_i^b ⊕ h_i^f)) + Bilineal_×4(c_i) + α · textura(y_i) (reconstruir)
```

**Conversion without PyTorch** (`herramientas/convertir_realbasicvsr.py:convertir`): reads the `.pth` with
the restricted reader `convertir_x4plus.leer_pth` (it only accepts tensors; it never executes code
from the file), takes the `generator_ema` weights (the averaged ones, official for inference) and builds
five ONNX graphs (opset 16) node by node: `limpiar`, `spynet`, `paso_atras`, `paso_adelante`,
`reconstruir`. The temporal loop does not fit well in a static graph, so it stays in Python
(`mejorar_vsr.py:Red.tramo`). mmediting's `flow_warp` is reproduced with bilinear `GridSample`,
`align_corners=1` (`Grafo.deformar`); SPyNet halves the resolution 5 times, so each side is
padded to a multiple of 32 and ≥ 64 (`_a_multiplo`), with reflection if the padding is smaller than the side and
edge repetition otherwise. `reconstruir` includes the same texture (2) as the image mode and outputs
`uint8` directly. `test_ia_video_mide_el_movimiento` checks that the converted SPyNet measures a
known displacement of (3, 2) px with a median error < 0.2 px.

**Overlapping segments** (`mejorar_vsr.py:agrandar_video`). Backward propagation requires keeping
the whole segment in memory. The video is processed in segments of `L` frames with `SOLAPE = 6` frames of
context on each side that are computed and discarded. The backward state is stored in `float16`:
`64 · H · W · 2` bytes per frame. With `M` = ¼ of free RAM, clamped to [1.5, 4] GB
(`_memoria_disponible`):

```
L = clamp( floor(M / (128 · H · W)) − 2·SOLAPE , 8, 60 )                 (largo_tramo)
```

For 640×480, `128·H·W` ≈ 39.3 MB; with 1.5 GB that gives 26 frames per segment and with 4 GB it reaches the
cap of 60. The extra work due to overlap is `2·SOLAPE / L` (20 % with L = 60, as the code says;
46 % with L = 26). `test_ia_video_tramos_completos_y_en_orden` (6 cases with a fake network) checks
that all frames come out, in order, and that no window exceeds `L + 2·SOLAPE`;
`test_ia_video_tramos_casi_igual_que_de_una_vez` requires that splitting into segments of 4 differ from
processing the 14 frames together by < 2 levels on average.

Reconstruction is done in 200 px tiles with an overlap of 8 (`Red._reconstruir`).

**Cost per frame.** Up to 3 passes of `limpiar`, 2 of SPyNet, 2 recurrent steps and
`⌈H/200⌉·⌈W/200⌉` reconstruction tiles, versus `⌈H/512⌉·⌈W/512⌉` passes of a compact network
in image mode. This explains the ~11 factor measured between the two (§6).

### 3.6 Photos

`mejorar_foto.py:mejorar_foto` applies the same steps to an image:

- Opens it with Pillow; if it cannot (e.g. HEIC), extracts the first frame with ffmpeg (`_abrir`).
- Rotates according to the EXIF orientation (`ImageOps.exif_transpose`), sets tag 0x0112 = 1 so that
  it is not rotated again, and flattens transparency onto white.
- Classic: `hqdn3d=3:2.5:0:0` (no temporal component), Lanczos and `cas=0.5`, in ffmpeg (`_filtrar`).
- AI (also if video AI was requested, which does not apply to a single image): `hqdn3d`, Real-ESRGAN ×4
  with texture and Lanczos (Pillow) to the final size.
- Saves JPEG at quality 95 without chroma subsampling (`subsampling=0`) **with the original EXIF**, or PNG
  if the original was PNG/TIFF/BMP. If the photo is already larger than the target, its size is not touched.

### 3.7 Segments

`mejorar.py:ajustar_tramo` clamps `inicio/fin` to the duration, cancels the segment if it amounts to the whole
video (start < 0.05 s and end ≥ duration − 0.05 s) and rejects segments shorter than 0.5 s.
`mejorar.py:args_tramo` produces `-ss inicio -t (fin − inicio)` and is placed **before every `-i`**:
the video's, the sound's in the AI path's encoder, and the one that prepares the treble. Placed
before `-i`, `-ss` seeks in the input; since everything is re-encoded, ffmpeg decodes from the
previous keyframe and discards up to the requested instant, so the cut is exact and
sync is not lost. The expected duration for validation becomes that of the segment and the name gets the
suffix (`video_mejorado_0m01-0m03.mp4`).

### 3.8 GPU encoding and decoding

- Decoding: `-hwaccel auto` only for H.264, HEVC, MPEG-2, VP9 and AV1
  (`mejorar.py:decodificar_en_gpu`); if the GPU cannot, ffmpeg falls back to the CPU on its own.
- Encoding (`mejorar.py:_codificador_gpu`): `h264_nvenc` (`-preset p6 -rc vbr
  -cq 19`), `h264_amf` (`-rc cqp -qp_i 18 -qp_p 20`) and `h264_qsv` (`-global_quality 20`) are tried in order by encoding
  0.2 s of 1280×720 gray to null; the first one that exits with code 0 is cached for the
  process. If none works: `libx264 -preset medium -crf 18`. In the classic path, if the GPU
  output comes out empty (e.g. an unsupported size), the whole pass is repeated on the CPU.

### 3.9 Validation rule

Common to all three paths (`mejorar.py:mejorar_video`, after `reparar_video._validar`, which decodes the
whole file to null and counts frames and errors):

```
FALLO    if no frame could be decoded (and nothing is delivered)
OK       if duration ≥ expected − max(0.5 s, 3 %)        (reparar_video._tolerancia)
            and (width, height) = target
            and there is a sound track when the original had one
            and decoding produced no errors
PARCIAL  in any other case, with the reason in the detail
```

For photos: OK if the saved file can be reopened and its size is the requested one. The original is only
read; the result is assembled in a temporary folder and moved with `os.rename` to a free name
(`reparar_video._entregar`), which on Windows fails if the target exists: it never overwrites.

## 4. Implementation

| Piece | File:function |
|---|---|
| Options, segment, size, filters, GPU, validation | `recuperador/core/mejorar.py`: `OpcionesMejora`, `ajustar_tramo`, `args_tramo`, `_examinar`, `_entrelazado`, `tamano_destino`, `filtros_video`, `filtros_audio`, `decodificar_en_gpu`, `_codificador_gpu`, `_args_salida`, `mejorar_video` |
| Real-ESRGAN, tiles, texture, pipeline | `recuperador/core/mejorar_ia.py`: `_sesion`, `es_completo`, `agrandar_cuadro`, `devolver_textura`, `mejorar` |
| RealBasicVSR | `recuperador/core/mejorar_vsr.py`: `Red._limpiar`, `Red._reconstruir`, `Red.tramo`, `largo_tramo`, `agrandar_video` |
| Photos | `recuperador/core/mejorar_foto.py`: `_abrir`, `_filtrar`, `mejorar_foto` |
| Preview | `recuperador/core/vista_previa.py`: `vista_previa`, `vista_previa_foto`, `fotograma`, `informacion` |
| Graph with texture | `herramientas/armar_modelo_ia.py`: `armar`, `_lanczos_x4`, `_gauss` |
| RealBasicVSR conversion | `herramientas/convertir_realbasicvsr.py`: `Grafo`, `limpiar`, `spynet`, `paso`, `reconstruir`, `convertir` |
| Interface (time estimate) | `interfaz/src/secciones/Mejorar.tsx`: `RITMO`, `POR_FOTO` |

Models in `modelos/`: `realesr-general-x4v3.onnx` and `realesr-general-x4v3-textura.onnx` (about
4.9 MB each) and `modelos/realbasicvsr/*.onnx` (five pieces, about 25 MB). The application does not
download anything: if they are missing, `motivo_no_disponible()` returns a message for the user and the job
ends in FALLO without leaving files (`test_ia_sin_modelo_lo_explica`,
`test_ia_video_sin_modelos_lo_explica`).

**Preview** (`vista_previa.py:vista_previa`). It takes a frame (by default at 40 % of the
duration), runs it through the chosen method and returns two JPEGs at the final size to compare with a
draggable curtain and view at 100 % (screenshot: `docs/captura_mejorar_web.png`, from a synthetic
video). The "before" is the uncleaned original, in square pixels, upscaled with bicubic. The
"after" uses exactly the same functions as the real job: `filtros_video` for the
classic path; `agrandar_cuadro` (+ texture) for the AI; and for the video AI, `Red.tramo` over 7
frames (`_VECINOS = 3` on each side). The ONNX session and the video network are cached between
previews. For photos, `vista_previa_foto` enhances the whole photo in a temporary folder.

## 5. Evaluation

### 5.1 Questions

- Q1. Does each path produce a file that decodes completely, with the correct size, duration and sound,
  without touching the original?
- Q2. Do the engineering approximations (tiles, segments, full graph on the GPU) change the
  result compared to the "ideal" version?
- Q3. Does the texture give-back do what it claims?
- Q4. How long does each path take?

### 5.2 Setup

The tests generate the videos with ffmpeg (`testsrc2` with `noise=alls=12:allf=t`, MJPEG, a
440 Hz tone plus white noise at 8 kHz and 8 bits, imitating an old still camera), and the photos with
Pillow (stripes and a circle). No personal material. Reproduce with:

```
python -m pytest -q tests/test_mejorar.py tests/test_mejorar_foto.py
python -m pytest -q tests/test_web.py -k "vista_previa or tramo or fotos"
```

Result on the development machine: **38 passed** (34 in `test_mejorar.py`, counting the
parametrizations, and 4 in `test_mejorar_foto.py`) in 34 s, with the models present (if they are missing,
the AI tests are skipped with `skipif`), and **3 passed** for the interface (video preview at
final size, segment from the interface, photo and its preview).

### 5.3 Results

| Question | Test | What is checked |
|---|---|---|
| Q1 | `test_clasico_a_1080p_con_sonido_restaurado` | 320×240 → 1440×1080, H.264, BT.709, AAC 48 kHz, duration ±0.2 s, no decoding errors, original's MD5 intact, no leftovers in the folder |
| Q1 | `test_entrelazado_se_detecta_y_se_quita` | 720×576 TFF interlaced detected by `idet`; progressive not; the detail mentions it |
| Q1 | `test_sin_sonido_y_mkv`, `test_nunca_sobrescribe`, `test_no_video_o_ilegible`, `test_cancelar_no_deja_nada` | MKV without audio; `_1` if the name exists; FALLO with explanation; cancelling leaves no files |
| Q1 | `test_ia_agranda_y_reconstruye`, `test_ia_video_agranda_con_sonido` | 160×120 → 1440×1080 with AAC, OK, no errors |
| Q1 | `test_mejorar_solo_un_tramo[clasico/ia]`, `test_tramo_se_ajusta_al_video` | segment 1.0-2.6 s → duration 1.6 ± 0.15 s, name `_0m01-0m03`, `ajustar_tramo` rules |
| Q1 | 4 photo tests | EXIF preserved and rotated (1080×1440, orientation 1), PNG stays PNG, large photo is not upscaled, AI 1440×1080 without overwriting |
| Q2 | `test_ia_teselas_no_dejan_juntas` | 96 tiles vs whole: mean difference < 2/255 |
| Q2 | `test_modelo_completo_da_lo_mismo_que_por_procesador` | GPU vs CPU: mean difference < 1/255 |
| Q2 | `test_ia_video_tramos_casi_igual_que_de_una_vez` | segments of 4 vs 14 together: < 2/255; size not a multiple of 32 comes out exact (280×360) |
| Q2 | `test_ia_video_mide_el_movimiento` | ONNX SPyNet flow: median error < 0.2 px |
| Q3 | `test_ia_devuelve_la_textura_fina` | fine detail: network alone < 1.0; with α = 0.6, > 3 times more; α = 0 changes nothing |

In addition, `test_limpiar_sonido_baja_el_siseo` measures that energy above 2 kHz drops by more than
6 dB with sound cleanup (details in article 05).

**Q4, speed.** Figures from the repository, all with a GTX 1650 and 640×480 video to 4K:

| Path | Times the duration | Source |
|---|---|---|
| Classic | ×0.9 | `interfaz/src/secciones/Mejorar.tsx`, constant `RITMO` («medido con video de 640×480 a 4K» (measured with 640×480 video to 4K)) |
| Image AI (full graph on GPU) | ×9 | `README.md` («un minuto de video ≈ 9 min» (one minute of video ≈ 9 min)), `RITMO` |
| Video AI | ×96 network only (3.2 s per frame); ~×100 with decoding, compression and sound | `docs/DISENO.md` (section «Mejorar videos»), docstring of `mejorar_vsr.py` |

Consistency: 3.2 s/frame × 30 frames/s = 96 s per second of video; ×100 / ×9 ≈ 11, the factor
cited by `mejorar.py` and `mejorar_vsr.py`. For photos of about 640×480, the interface estimates 1 s
(classic) and 4 s (AI) (`POR_FOTO`). **These measurements have no reproducible script in the
repository**: they are timings noted during development, on a single machine. Time without a GPU was not
measured either (the README says «varias veces más» (several times more), without a figure).

**Quality.** No PSNR, SSIM, LPIPS or no-reference metrics (NIQE, BRISQUE) have been measured. The
only quality measure is the texture one from Q3, on a synthetic image.

## 6. Discussion

### 6.1 Failures and lessons

- **AI alone leaves a "waxy face".** Real-ESRGAN erases fine, low-contrast textures; the Q3 test
  quantifies it (fine detail < 1.0). Lesson: measure the high band, don't just look at edges. The
  fix (2) is cheap and controllable with a single number.
- **DirectML does not execute all of ONNX.** Bicubic `Resize` falls back to the CPU and drags the graph with it. It
  was replaced by a transposed convolution with a Lanczos kernel. Lesson: check which provider
  each node runs on before accepting a graph as "on the GPU".
- **ffmpeg prints the `idet` summary several times**, the first one sometimes all zeros: taking the first one
  made it look as if nothing was interlaced. The one with the largest sum is used.
- **The AI's size does not match the target.** ×4 of 640×480 gives 2560×1920; 4K in square
  pixels is 2880×2160, so the last 12.5 % is done by Lanczos (in ffmpeg for video, in
  Pillow for photos). At 1080p the opposite happens: it is reduced from 2560 to 1440 width.
- **Outdated documentation.** `docs/DISENO.md` (signature of `OpcionesMejora`) still says
  `metodo="clasico"|"ia"`, without `ia_video`. The code and the tests prevail.

### 6.2 Red flags

- **Licenses.** Video2X and Upscayl are AGPL-3.0: no code was copied, only ideas (streaming
  pipelines, slider preview). chaiNNer is GPL-3.0. Several community models
  (UltraSharp, Remacri…) are CC BY-NC-SA, non-commercial; spandrel separates them into
  `spandrel_extra_arches`. API-ReescaladoMejora has no license. GFPGAN (`--face_enhance`) has
  mixed weight licenses. The models QuickRevive uses come from BSD-3 (Real-ESRGAN)
  and Apache-2.0 (RealBasicVSR) projects; the license of the training data was not reviewed here.
- **The AI path does not retry with the CPU if the GPU encoder fails.** `mejorar_video`
  passes `_args_salida(..., True)` to `mejorar_ia.mejorar` and there is no second pass as in the classic
  path; the failure would be detected at validation (FALLO or PARCIAL), but the network's work is lost.
- **Reading `.pth` means executing pickle.** This was avoided with a restricted *unpickler* that only builds
  tensors (`convertir_x4plus.leer_pth`); even so, conversion is a developer tool,
  not something the application does with user files.
- **Invented texture.** What the network adds is plausible, not true; for material with documentary
  value the classic path is the honest one. The application says so in the result's detail.

### 6.3 Green flags

- The original is only read (MD5 checked), never overwritten; cancelling leaves no leftovers.
- Equivalence tests for each approximation (tiles, segments, full graph, graph rebuilt
  bit for bit).
- No network and no PyTorch: onnxruntime + numpy at runtime; `onnx` only to build models.
- In-memory pipeline (`rawvideo` over pipes): no frames are written to disk.
- Preview with the same functions as the real job, at the final size.

### 6.4 Discarded paths and variants

- **PyTorch / mmcv at runtime**: discarded because of size and difficulty on Windows; it is converted
  to ONNX once (state-of-the-art article, §4.2).
- **Writing frames to PNG** (as Video2X did before its v6, and many scripts): discarded because of
  disk usage and time.
- **RealBasicVSR in a single graph**: the temporal loop and the variable-size state make it
  awkward in static ONNX; it was split into five pieces with the loop in Python.
- **`RealESRGAN_x4plus`** (RRDBNet, 23 blocks): the converter exists
  (`herramientas/convertir_x4plus.py`), but the application uses `realesr-general-x4v3`, which is smaller.
  There is no quality or time comparison between the two in the repository.
- **Variant: basic model + texture on CPU.** Kept as a fallback when the full graph is not
  available (`es_completo` checks whether the input is `uint8`).

## 7. Threats to validity and limitations

- **No quality metrics.** The tests verify integrity, size, duration, equivalence
  between implementations and one texture measure; not that the result "looks better". The claim
  that the video AI recovers features (signs, faces) comes from the RealBasicVSR literature and
  from visual inspection, not from our own measurement.
- **Synthetic data.** `testsrc2` with noise and Pillow with stripes do not reproduce tape noise, VHS
  *dropout* or real MPEG-2 blocking. The thresholds (`hqdn3d=3:2.5:4:3`, `cas` 0.45 /
  0.5, α = 0.6, σ = 6) do not come from a measured sweep.
- **Speed from a single machine** (GTX 1650), without a measurement script, without variance and with a single
  input resolution. The interface's estimate is linear in duration.
- **Approximate preview for video AI**: with 7 frames, propagation sees much less context
  than in a segment of 26-60 (+12) frames; the preview frame may look somewhat worse than in
  the final result. Also, the "before" uses bicubic and not Lanczos, so the comparison with the
  classic path is not exactly "uncleaned Lanczos versus cleaned Lanczos".
- **Receptive field not measured**: the 12 px overlap (image) and 8 px overlap (video reconstruction) were
  validated only empirically (< 2/255 on average), not against the networks' theoretical radius.
- **Validation does not measure perceptual quality** or fine audio-video sync; only duration
  (tolerance max(0.5 s, 3 %)), size, presence of sound and decoding errors.

## 8. Future work

1. **Reproducible quality benchmark** (idea from API-ReescaladoMejora): degrade public-domain or
   synthetic videos and photos with (1), measure PSNR/SSIM/LPIPS against the original and no-reference
   NIQE/BRISQUE, together with time and size, for the three paths and for several α.
2. **Speed script** that reproduces ×0.9 / ×9 / ×100 with variance, several resolutions and without a GPU.
3. **Retry with libx264 in the AI path** when the GPU encoder fails.
4. **Denoise control for `realesr-general-x4v3`** (weight blending `w = dn·w1 + (1−dn)·w2`, like
   Real-ESRGAN's `-dn`) next to the texture slider.
5. **Output scale based on target**: use ×2 when the target is 1080p from 640×480, instead of
   ×4 and then downscaling.
6. **RIFE in ONNX** to go from 15 to 30 fps and fill in frames lost during repair
   (idea from Video2X; reimplement, AGPL).
7. **DeJPEG step** (FBCNN or SCUNet, checking licenses) before upscaling repaired photos.
8. **VSR segment length based on VRAM** (DXGI) in addition to RAM, and video AI preview with more neighbors.
9. **GPU selector** on machines with both integrated and dedicated graphics.

## 9. References

- Wang, X. et al. *Real-ESRGAN: Training Real-World Blind Super-Resolution with Pure Synthetic
  Data*, ICCVW 2021. Code: https://github.com/xinntao/Real-ESRGAN (BSD-3-Clause).
- Chan, K. C. K. et al. *BasicVSR: The Search for Essential Components in Video Super-Resolution and
  Beyond*, CVPR 2021; *Investigating Tradeoffs in Real-World Video Super-Resolution*
  (RealBasicVSR), CVPR 2022. Code: https://github.com/ckkelvinchan/RealBasicVSR (Apache-2.0),
  https://github.com/open-mmlab/mmagic (Apache-2.0).
- Ranjan, A., Black, M. J. *Optical Flow Estimation using a Spatial Pyramid Network* (SPyNet),
  CVPR 2017.
- Video2X: https://github.com/k4yt3x/video2x (AGPL-3.0).
- Upscayl: https://github.com/upscayl/upscayl (AGPL-3.0).
- chaiNNer / spandrel: https://github.com/chaiNNer-org/chaiNNer (GPL-3.0),
  https://github.com/chaiNNer-org/spandrel (MIT).
- API-ReescaladoMejora: https://github.com/davichos2/API-ReescaladoMejora (no license).
- ffmpeg filter documentation: `bwdif`, `hqdn3d`, `scale`, `cas`, `idet`
  (https://ffmpeg.org/ffmpeg-filters.html).
- ONNX Runtime, DirectML provider: https://onnxruntime.ai/docs/execution-providers/DirectML-ExecutionProvider.html
- QuickRevive: `docs/DISENO.md` (section «Mejorar videos»), `README.md` (section «Mejorar»),
  `docs/en/00_state_of_the_art.md` (§4), article 05 (sound).
