# QuickRevive (formerly «Recuperador») — design and contract

[Español](<../DISENO.md>) · **English**

## What it is for
Desktop app (Windows) to rescue photos and videos without paying for services such as Tembrica.
Three jobs:
1. **Recover from card/disk**: copy the device to an `.img` image and extract the
   files guided by their content, even if the index (FAT/directory) is corrupt.
2. **Repair individual damaged files** (photo or video).
3. **Convert** the result to another format.
4. **Enhance** old videos: upscale (1080p / 4K, classic or with AI), clean up image and sound.

## Rules that are never broken (anti-goals)
- A source disk or source file is **never** opened for writing. Everything goes to another folder.
- An existing file is **never** overwritten (`tipos.ruta_unica`).
- A result is only `OK` if it was **validated** (decoded). Otherwise, `PARCIAL` or `FALLO` with
  the reason in Spanish. Success is not reported without checking it.
- The interface does not offer the system disk for creating an image.
- An internal fixed (non-removable) disk is never selected by default: it is listed after the
  cards, labeled «disco fijo interno» (internal fixed disk) and with a different icon, and before
  copying it the app asks for confirmation, stating the size of the copy that will be created.
- No network: the app neither uploads nor downloads anything.

## Stack (Claude's decision)
Python 3.14, Pillow (photos), ffmpeg via `imageio-ffmpeg` (video), onnxruntime-directml (AI), pytest.
Rust adds nothing: the bottleneck is reading the device.

Window: **pywebview** (WebView2, the Edge that already ships with Windows) with a **React 18 + Vite +
TypeScript** interface in `interfaz/`. It was chosen over staying with PySide6 because the «editing desk»
(before/after viewer with a wipe curtain, timeline, inspector) is much easier to build with HTML/CSS,
and over Electron/Tauri because all the logic is already Python: pywebview calls it directly, with no
server or ports, and the installer weighs ~150 MB less than with Qt. The previous PySide6 window
was retired: what was not window code lives in `recuperador/servicio/`.
Executable: PyInstaller (folder, `empaquetado/Recuperador.spec`) + Inno Setup 6 installer
(`empaquetado/instalador.iss`). The executable always requests administrator rights (`uac_admin=True`, manifest
`requireAdministrator`): reading the card needs it. Consequence: Windows (UIPI) blocks dropping
files from a non-elevated Explorer; the add buttons remain. The installer is still
per-user and without privileges; it opens the program when it finishes with `shellexec` so that the prompt appears.
Antivirus: the PyInstaller bootloader is compiled here from its source (the generic one is reused by a lot of
malware and heuristics flag it): `set PYINSTALLER_COMPILE_BOOTLOADER=1` and
`pip install --no-binary pyinstaller --force-reinstall pyinstaller==6.22.3` (needs the Visual Studio
Build Tools with C++). No UPX, as a folder (not a single .exe), with the publisher data filled in.
Before delivering: `MpCmdRun.exe -Scan -ScanType 3 -File` on the installer and `build/dist`.
Signing is missing (paid certificate): until then SmartScreen says «unknown publisher».

## Structure
```
RecuperadorSD/
  app.py                         # entrada: python app.py (abre la ventana web)
  interfaz/                      # React + Vite + TS. npm --prefix interfaz run build -> recuperador/web/estatico
    src/api.ts                   # tipos del puente + API simulada (npm run dev, sin Python)
    src/componentes.tsx, estilos.css, App.tsx, secciones/*.tsx
  empaquetado/                   # entrada.py, Recuperador.spec, instalador.iss, icono
  recuperador/
    core/tipos.py                # YA EXISTE. Tipos compartidos. No cambiar firmas.
    core/discos.py               # listar discos, crear imagen
    core/sistema_archivos.py     # lectura tolerante de FAT12/16/32 y exFAT (solo como pista)
    core/firmas.py               # detección de formato por contenido + cálculo de tamaño real
    core/recuperacion.py         # recuperar(imagen) -> archivos
    core/reparar_imagen.py
    core/reparar_video.py
    core/adivinar_h264.py        # deducir SPS/PPS de un H.264 sin moov ni referencia
    core/mejorar.py              # mejorar videos (filtros de ffmpeg) y API comun
    core/mejorar_ia.py           # agrandar con Real-ESRGAN x4 (onnxruntime; DirectML si hay)
    core/mejorar_vsr.py          # IA de video: RealBasicVSR por tramos (mira los cuadros vecinos)
    core/vista_previa.py         # un cuadro antes/después al tamaño final, para el visor
    core/mejorar_foto.py         # mejorar fotos (clásico con ffmpeg o IA de imagen), EXIF conservado
    servicio/energia.py          # SetThreadExecutionState: no suspender durante un trabajo
    web/aviso_windows.py         # aviso (Shell_NotifyIcon) + FlashWindowEx al terminar un trabajo largo
    servicio/trabajos.py         # trabajo_*: los usa el puente de la ventana web
    servicio/utiles.py
    web/puente.py                # Api expuesta a JavaScript (window.pywebview.api) + eventos
    web/app.py                   # la ventana pywebview
  modelos/realesr-general-x4v3.onnx   # modelo de IA (4.9 MB, SHA-256 924ebad6...49df8d5)
  modelos/realbasicvsr/*.onnx    # IA de video, 5 piezas (25 MB), las arma herramientas/convertir_realbasicvsr.py
    core/convertir.py
    core/diagnostico.py
    core/seguridad.py            # la salida no puede estar en la tarjeta ni pisar los originales
  tests/
  recuperar.py, crear_imagen.py, analizar_fat.py   # scripts originales que ya funcionaron (referencia)
  imagen/sd_nikon.img            # imagen real de 3.9 GB para prueba de regresión
```

## Public API (contract between engines and interface)
Every `progreso` is a `tipos.ProgresoCb`; every `cancel` is a `tipos.Cancelador`
(call `cancel.comprobar()` frequently; it raises `tipos.Cancelado`).

```python
# core/discos.py
def listar_discos() -> list[Disco]
def crear_imagen(disco: Disco, salida: Path, progreso=sin_progreso, cancel=None) -> dict
    # {"bytes": int, "sectores_malos": list[int], "segundos": float}; sectores ilegibles -> ceros + log

# core/recuperacion.py
TIPOS_RECUPERABLES: list[str]      # p. ej. ["JPG","PNG","GIF","BMP","TIFF","NEF","CR2","ARW","DNG","AVI","MP4","MOV","3GP","WAV"...]
def recuperar(imagen: Path, carpeta_salida: Path, progreso=sin_progreso, cancel=None,
              tipos: list[str] | None = None) -> list[ResultadoArchivo]
    # `imagen` puede ser un .img de disco completo (con MBR/GPT), de una partición, o sin sistema
    # de archivos reconocible (entonces carving puro por sectores).

# core/diagnostico.py
def diagnosticar(ruta: Path, progreso=sin_progreso, cancel=None) -> Diagnostico
    # revisar un video lo decodifica entero: por eso admite progreso y cancelación

# core/reparar_imagen.py
FORMATOS_SALIDA_IMAGEN: list[str]  # ["JPG","PNG","TIFF","WEBP","BMP"]
def reparar_imagen(ruta: Path, carpeta_salida: Path, formato_salida: str | None = None,
                   referencia: Path | None = None) -> ResultadoArchivo
    # formato_salida None = mismo formato. referencia = foto sana de la misma cámara (para cabecera rota)

# core/reparar_video.py
FORMATOS_SALIDA_VIDEO: list[str]   # ["MP4","MKV","AVI","MOV"]
def reparar_video(ruta: Path, carpeta_salida: Path, formato_salida: str | None = None,
                  referencia: Path | None = None, progreso=sin_progreso, cancel=None) -> ResultadoArchivo
def diagnosticar_video(ruta: Path, progreso=sin_progreso, cancel=None) -> Diagnostico
def convertir_video(ruta: Path, carpeta_salida: Path, formato: str, progreso=sin_progreso,
                    cancel=None) -> ResultadoArchivo

# Medición del daño de un video (la usan el diagnóstico, la reparación y la recuperación de tarjeta)
@dataclass
class DanoVideo: legible, exacto, cuadros_totales, cuadros_danados, instantes, fps, ancho, alto,
                 duracion, esperada, reproducible, sonido_danado, otros_errores, cortado
def medir_dano(ruta: Path, progreso=sin_progreso, cancel=None,
               mensaje: str = "Comprobando el video") -> DanoVideo
    # AVI con MJPEG (cámaras de fotos): cada cuadro se juzga por separado (Pillow + ffmpeg estricto),
    # conteo exacto. Lo demás: se decodifica con ffmpeg y se cuentan los cuadros que rechaza
    # (aproximado, por lo bajo). `reproducible` = hasta dónde llega un reproductor tal como está.
def describir_dano(d: DanoVideo) -> tuple[str, str]
    # (estado, detalle en español llano). Nunca OK con un cuadro dañado. Ejemplos:
    #   OK       "25.0 min · 640×480 · se reproduce completo"
    #   PARCIAL  "25.0 min · 13 de 45,001 cuadros dañados (0.03%): verás saltos breves hacia 03:12…"
    #   PARCIAL  "25.0 min · índice dañado: ahora solo se ven 5.5 min; al repararlo se verá entero.
    #             22 de 45,001 cuadros dañados (0.05%)."   (cabe en 3 renglones de la tabla)
    #   PARCIAL  "15.0 min recuperados de 25.0 min esperados · 640×480: al video le falta el final."

# core/convertir.py
def convertir(ruta: Path, carpeta_salida: Path, formato: str, progreso=sin_progreso,
              cancel=None) -> ResultadoArchivo      # despacha a imagen o video según el tipo real
def es_video(ruta: Path) -> bool

# core/mejorar.py
RESOLUCIONES = {"igual": 0, "1080p": 1080, "4K": 2160}
@dataclass OpcionesMejora: resolucion="4K", metodo="clasico"|"ia", limpiar_imagen=True,
                           limpiar_sonido=True, formato="MP4"|"MKV"
def tamano_destino(ancho, alto, sar, resolucion) -> (w, h)   # pixeles cuadrados; nunca achica
def mejorar_video(ruta, carpeta_salida, opciones=None, progreso=..., cancel=None) -> ResultadoArchivo
    # OK solo si el resultado decodifica entero, con la duracion y el tamaño pedidos y con sonido
    # si el original lo tenia. Salida: <nombre>_mejorado.mp4. Entrelazado: lo que diga el archivo
    # o, si no dice nada, el detector idet de ffmpeg.
```

## Real case that started this (regression test)
Nikon Coolpix FAT32 card of 3.9 GB with the directory full of flipped bits and 4 false jumps
in the FAT; data intact and contiguous. `recuperar.py` (original script) extracts
**116 JPG (4000x3000, all decode) and 7 MJPEG AVI** (two with 2 RIFF chunks: AVI + AVIX,
1 422 305 648 and 1 592 262 236 bytes). The new engine must match or beat this with
`imagen/sd_nikon.img`. Watch out: inside an MJPEG AVI, cluster-aligned JPEG headers appear
by chance; that is why the AVI is skipped entirely using its RIFF size.

## Repairing a video: when it is OK
- If the only problem was a few isolated frames (MJPEG AVI), each one is replaced by the previous
  frame and the rest is copied as is. The result is **measured again** (`medir_dano`): if it gives
  0 damaged frames and plays in full, it is `OK` and the detail starts with
  «Se sustituyeron N cuadros dañados por el cuadro anterior…» (N damaged frames were replaced by the previous frame…).
- It stays `PARCIAL` if a real stretch was lost: a piece that could not even be located (with
  its audio), more than one second of picture in a row, more than 2 % of the video, a cut video or one without
  sound (`reparar_video._pierde_tramo`).
- ffmpeg processes are launched with pipes that are always closed when they finish or are cancelled.

## MP4/MOV without 'moov' and without a reference (`core/adivinar_h264.py`)
Without the 'moov' the SPS/PPS (compression settings) are lost. Order of attempts in
`reparar_video._reconstruir_sin_moov`: user's reference → SPS/PPS stored in the data
→ **deduction** (H.264 only; H.265 asks for a reference with its own message).
1. A sample of NALs is taken from the 'mdat' (`_muestra_nals`) and every combination of
   what changes how the slice headers are read is tried (frame_num and POC bits, CABAC, filter,
   weights, references): the winner is the one that leaves all headers reasonable (with CABAC, in
   addition, with the mandatory padding of ones).
2. ffmpeg as judge (`-v level+info`): with a very wide image the first error falls exactly where
   the first real row ends (= width); with a very tall one ffmpeg «conceals» the extra macroblocks
   (= height). With CABAC the initial quality changes the reading and is searched as well.
3. With the first group of frames: default references, stored reference pictures and
   B weights (fewer errors). What only changes the image (initial quality without CABAC,
   color offset) is chosen by the smallest jump on reaching the next IDR; if
   x264 left its options in an SEI, they are read from there.
4. When reconstructing, each candidate slice must have a valid header with those settings
   (`_Ref.validar`): this way a piece of audio does not swallow video frames.
5. The audio (`_suponer_audio`): whatever is left between the frames is audio. Almost all of it is AAC-LC,
   whose frames carry no start marker, but ffmpeg's AAC decoder walks through
   several consecutive frames of a single packet on its own: each gap between video frames goes as a
   packet of a minimal MP4. The first byte of each gap gives the channels (`0x20/0x21` = stereo
   pair, `0x00/0x01` = mono); gaps that do not start that way are discarded (leftovers). The
   sample rate is not in the data: 48k, 44.1k, 32k... are tried with 60 gaps; with the wrong one
   almost nothing decodes, and among those that do, the winner is the one whose duration matches the video (on a tie,
   48 kHz). Knowing how the audio starts, the data is walked again requiring that after each frame
   comes video, audio or the end: otherwise, pieces of audio pass for frames and cover good
   frames (with stereo up to half of the video was lost).
The result is never `OK`: the frame rate is assumed (30 fps) and, therefore, so is the audio
sample rate (the user is warned: if it sounds high- or low-pitched, a healthy reference video gives the exact result).

## Enhancing videos (`core/mejorar.py`, `core/mejorar_ia.py`, `core/mejorar_vsr.py`)
- Classic: `bwdif` (if interlaced) → `hqdn3d` → lanczos `scale` to square pixels (BT.709 in
  HD) → `cas`. Audio: `adeclick`, `highpass`, `afftdn`, `dynaudnorm`, 48 kHz, AAC.
- Treble (`core/agudos.py`), if the audio is 8-16 kHz and cleanup is requested: after the cleanup,
  band replication (like AAC+'s SBR): via STFT (1024, hop 256) the highest recorded octave
  is copied upwards up to 14 kHz, with per-frame gain = the audio's own roll-off
  (√ of the energy of the highest octave over that of the one below, ≤ 1) raised to the number of octaves of distance, and −12 dB per
  additional octave (calibrated with the Nikon: 4-8 kHz ~11 dB below 1-4 kHz, 8-14 kHz ~20 dB, like the voice).
  With synthetic voice the invented energy in 4-8 kHz follows the real one (corr. 0.89); a harmonic
  exciter (`aexciter`) went the other way (−0.78). In 10 s blocks with 2048 samples of context
  (same as whole, without seams). It outputs a 48 kHz WAV used by all three modes (classic, AI and
  video AI) instead of the original's audio.
- AI: ffmpeg decodes and cleans → Real-ESRGAN x4 in 512 tiles with overlap (no seams) →
  + fine detail from Lanczos x4 (original − 6 px blur, ×0.6: `devolver_textura`) →
  All of that goes inside a single graph, `modelos/realesr-general-x4v3-textura.onnx` (built by
  `herramientas/armar_modelo_ia.py` with the onnx package): a uint8 frame goes in and a uint8 x4 comes out.
  The detail is extracted at the original size and enlarged with a Lanczos transposed convolution
  (ONNX's bicubic Resize is not done by DirectML and would fall back to the CPU, 15 times slower).
  Without the full model the basic one + `devolver_textura` on the CPU is used.
  ffmpeg decodes on the GPU (`-hwaccel auto`) H.264/H.265/MPEG-2/VP9/AV1.
  ffmpeg brings it to the final size and compresses it with the original's audio. DirectML if
  `onnxruntime-directml` is present; otherwise, CPU. The model lives in `modelos/` (the app downloads nothing).
- Video AI (`metodo="ia_video"`): RealBasicVSR (mmediting, `generator_ema` weights) converted to ONNX
  without PyTorch by `herramientas/convertir_realbasicvsr.py` (reads the .pth with a restricted unpickler,
  `herramientas/convertir_x4plus.leer_pth`). Five pieces: `limpiar` (repeated up to 3 times
  while it removes ≥5/255), `spynet` (motion; sides multiple of 32), `paso_atras`, `paso_adelante`
  (64-channel propagation warped by the motion) and `reconstruir` (PixelShuffle ×4 + bilinear
  base + the same texture as AI mode, in 200 px tiles). The frame loop runs in
  Python. Since propagation needs the whole segment in memory, the video is processed in segments with
  `SOLAPE`=6 frames computed and discarded per side; the segment length comes from free RAM
  (¼, between 1.5 and 4 GB; cap of 60 frames). Measured speed (GTX 1650, alone): 3.2 s per 640×480 frame, ×96 the duration for the network alone;
  with decoding, compression and audio, about 100 times the duration (11 times AI mode).
- Segment (`OpcionesMejora.inicio/fin`, `ajustar_tramo`, `args_tramo`): `-ss`/`-t` before each `-i`
  (exact seeking because it is re-encoded), in classic mode, AI and video AI, also for
  the audio. The expected duration becomes that of the segment; the name carries `_0m04-0m12`.
- Photos (`core/mejorar_foto.py`): Pillow opens (ffmpeg if it cannot, e.g. HEIC), rotates according to EXIF and
  flattens transparency onto white. Classic: `hqdn3d` + Lanczos + `cas` in ffmpeg. AI: `hqdn3d`
  and Real-ESRGAN x4 with texture (`mejorar_ia.agrandar_cuadro`), then Lanczos to the final size.
  `ia_video` uses the image AI. OK only if the result opens again with the requested size.
- Compression by graphics card (nvenc / amf / qsv) if it works; if it fails, it is repeated with libx264.

## Interface
Web window (`recuperador/web/`, `interfaz/`), «editing desk» style like video
tools: icon rail on the left (Recuperar, Reparar, Convertir, Mejorar — Recover, Repair, Convert, Enhance), work area in the
center, settings **inspector** on the right with the main button fixed at the bottom, and a bottom
strip with progress. Own dark theme, «cinema coral» palette like the icon (warm grays, coral accent `#ff7a52`; «Parcial» (Partial) in amber `#e3b341` so it is not confused with the accent; icon: `empaquetado/hacer_icono.py`, Segoe UI Variable; Cascadia
Mono only for paths and technical data). Dark title bar (DWM).

- **Mejorar** (Enhance): before/after viewer with a draggable wipe curtain (double click = 100 %), timeline
  with thumbnails to choose the frame, and the preview at the final size with the chosen method
  (`Api.vista_previa`: classic ~1 s, AI ~2-4 s, video AI ~1 min). Below it, the video queue.
- Bridge (`web/puente.py`): the `Api` methods run in pywebview threads and return JSON.
  Long jobs (`empezar(clase, datos)`) run in their own thread and notify the page with
  `evaluate_js("window.__recuperador(evento)")`: `progreso`, `resultado`, `elemento`, `fin`,
  `cancelado`, `fallo`, `soltar`. Only one heavy job at a time (checking files can run in
  parallel). When the window is closed, whatever is in progress is cancelled.
- Recuperar (Recover) gallery (`secciones/Galeria.tsx`): filters, video thumbnails on demand
  (IntersectionObserver → `Api.miniatura`), large view with arrows; «Mejorar…» (Enhance…) sends the paths
  with the `recuperador:mejorar` event (Mejorar listens to it) and switches to `#mejorar`.
- Long jobs: `energia.sin_suspender()` in the job's thread (not for «revisar» (check)); when finished
  (`fin` or `fallo`, >30 s, window without focus) `aviso_windows.al_terminar` notifies.
- Files dropped from Explorer: `webview.dom` (`pywebviewFullPath`), because the
  browser does not give full paths. Settings remembered in `%APPDATA%\Recuperador\ajustes.json`.
- `npm --prefix interfaz run dev` opens the interface in the browser with a simulated API (without
  Python); `RECUPERADOR_DEV=1 python app.py` opens it in the window with the real API.
