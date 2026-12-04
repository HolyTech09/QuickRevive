# 6. Application engineering: layers, jobs, local web window and Windows distribution

[Español](<../articulos/06_ingenieria_de_la_aplicacion.md>) · **English**

*QuickRevive technical series · article 6 · software engineering*

## Abstract

QuickRevive is a desktop application for Windows, written in Python and 100 % local, that
recovers, repairs, converts and enhances photos and videos. This article describes how it is built,
not the algorithms of its engines (articles 1 to 5). There are four layers: engines (`core`),
windowless service (`servicio`), web bridge (`web`) and React interface. A small contract
(`ResultadoArchivo`, `ProgresoCb`, `Cancelador`) connects them. Long jobs run in a
thread and report through typed events, and a set of invariants ("the original is only read", "OK only if it was
checked", "nothing is ever overwritten") is enforced in the code and in the tests. The article also
explains the pywebview + WebView2 window (and why it replaced PySide6, ahead of Electron
and Tauri), the Windows integration (administrator, UIPI, sleep, notifications), packaging
with PyInstaller and Inno Setup, and hardening against antivirus software. The 58 interface,
service, polish and end-to-end tests pass (57 pass and 1 is skipped by design). The
installer is 92.1 MB and is not signed. Finally, the article lists the failures, the thread
races that have not been tested and the discarded decisions.

**Keywords:** layered architecture, engine contract, event-based concurrency,
pywebview, WebView2, PyInstaller, Inno Setup, UIPI, antivirus, testing.

## 1. Introduction

### 1.1 The problem for the user

A QuickRevive user has a damaged card or files that will not open. They need a window
that does not freeze during hours of work (a video AI can take about 100 times the
length of the clip, according to `README.md`), that does not ruin what little is left of their data, that does not
say "Complete" without having checked it, and that works without internet. It must also install without
being blocked by the antivirus.

### 1.2 The formal problem

The engineering requirements (not algorithmic ones) are these:

- **R1. Separation.** The engines do not depend on any window. The interface can be changed
  without touching them.
- **R2. Concurrency.** Every long job supports progress and cooperative cancellation. The
  interface does not block, and at most one heavy job runs at a time.
- **R3. Data invariants.** I1: the source is only opened for reading. I2: a file is never
  overwritten. I3: a result is `OK` only if it was validated. I4: the output cannot be on the
  medium being rescued.
- **R4. Platform.** Reading `\\.\PhysicalDriveN` requires administrator privileges. The computer must not
  go to sleep in the middle of a job, and the user must find out when a job finishes.
- **R5. Distribution.** An installer that does not need Python, that updates without duplicating itself, and that
  antivirus software would not flag as suspicious.
- **R6. Privacy.** No network at all. Settings are stored locally, and the repository does not
  contain images of people.

### 1.3 Contributions

1. A four-layer architecture with a minimal, stable contract (`core/tipos.py`, which carries
   the mark "NO cambiar firmas" (do not change signatures)).
2. A job model with its own thread, typed events in Python and TypeScript, cooperative
   cancellation, proportional splitting of progress and operating-system notifications.
3. A record of the window and distribution decisions, with their consequences. Some are
   not obvious, such as the effect of UIPI on drag and drop.
4. A windowless testing strategy that follows the same path as the real interface.

## 2. Related work

Article 0 (`_investigacion_estado_del_arte.md`) collects how other projects in the same field
are built and distributed. Only what that article documents is compared. How
each project signs or packages its installer **was not verified** here, because this work was done
without network access.

| Project | Stack according to article 0 | License | Contrast with QuickRevive |
|---|---|---|---|
| Upscayl (https://github.com/upscayl/upscayl) | TypeScript/Electron, with the separate binary `upscayl-ncnn` (https://github.com/upscayl/upscayl-ncnn), Vulkan | AGPL-3.0 | Web interface with a separate native engine. QuickRevive copies the web-interface idea, but the engine is Python and lives in the same process, with no second executable and no Electron. |
| chaiNNer (https://github.com/chaiNNer-org/chaiNNer) | Python, node-based graphical interface (PyTorch, NCNN, ONNX and TensorRT) | GPL-3.0 | The engine is also Python. Its packaging was not studied. |
| Video2X (https://github.com/k4yt3x/video2x) | C/C++, Qt6 interface, ncnn and Vulkan, requires AVX2 | AGPL-3.0 | Native Qt interface, like the one QuickRevive retired (§6.1). |
| API-ReescaladoMejora (https://github.com/davichos2/API-ReescaladoMejora) | FastAPI API with PyTorch | No license | Separates engine and interface over HTTP. QuickRevive separates by layers inside the process, **with no server and no ports**. |
| PhotoRec, ddrescue (https://www.cgsecurity.org/wiki/PhotoRec, https://www.gnu.org/software/ddrescue/) | C, command line | GPL | No graphical interface. QuickRevive uses them as an algorithmic reference (article 1), not a distribution one. |

Two observations from article 0 influence the engineering. The first is the recommendation to
"separate the engine from the interface" (idea 3 from API-ReescaladoMejora), which is met here with
`recuperador/servicio/`. The second is licensing: Upscayl, Video2X and chaiNNer are
AGPL or GPL, so no code was copied from them, only user-experience ideas, such as the
before/after viewer with a curtain.

## 3. Method

### 3.1 Layered architecture

```
  interfaz/ (React 18 + Vite + TS)       ← solo presentación; api.ts tipa el puente
        │  window.pywebview.api.<método>()          ▲ window.__recuperador(evento)
        ▼                                            │
  recuperador/web/  puente.py (Api, ContextoWeb), app.py (ventana), aviso_windows.py
        │  llama a trabajo_*(ctx, ...)
        ▼
  recuperador/servicio/  trabajos.py, utiles.py, energia.py   ← sin ventana
        │  importlib.import_module("recuperador.core.<motor>")  (carga perezosa)
        ▼
  recuperador/core/  discos, recuperacion, reparar_*, convertir, mejorar*, seguridad, tipos
```

(In the diagram: *solo presentación* = presentation only; *tipa el puente* = types the bridge;
*ventana* = window; *llama a* = calls; *sin ventana* = windowless; *carga perezosa* = lazy loading.)

Dependency rule: each layer only imports the layers below it. `core` imports neither `servicio` nor
`web`, and `servicio` does not import `web`. Engines are loaded lazily with
`servicio/trabajos.py:_motor`, so that opening the window does not load
onnxruntime or ffmpeg. Two tests check that the web chain does not pull in Qt:
`tests/test_web.py:test_el_puente_no_carga_qt` and `test_app_py_no_carga_qt`. Both import the
modules in a separate process and check that `PySide6` is not in `sys.modules`.

### 3.2 Contract between engines and interface

The whole contract is in `recuperador/core/tipos.py`, 81 lines long:

- `ProgresoCb = Callable[[float, str], None]`: a fraction between 0 and 1 and a short message in
  Spanish.
- `Cancelador`: a wrapped `threading.Event`. `comprobar()` raises `Cancelado`. Cancellation is
  **cooperative**: the engine checks it frequently. No threads or processes are killed.
- `ResultadoArchivo(origen, salida, tipo, estado, detalle, tam)`, where `estado` is
  `OK | PARCIAL | FALLO` and `detalle` explains the result in plain Spanish.
- `ruta_unica(carpeta, nombre)` appends `_1`, `_2`… until it finds a free name (invariant
  I2).

The service supports optional extras without breaking the contract. `servicio/trabajos.py:_acepta`
inspects the engine's signature (`inspect.signature`) and only passes `al_resultado`, `sectores_malos`
or `informe` if the engine declares them. That way an engine can grow without the others having to
change.

### 3.3 Job model with threads and events

Each `trabajo_*(ctx, ...)` function in `servicio/trabajos.py` receives a `ctx` with `progreso`,
`tramo`, `emitir`, `resultado`, `nota` and `cancel`. The bridge provides its implementation
(`web/puente.py:ContextoWeb`) and the tests provide theirs (`tests/test_servicio.py:CtxSimple`).

`web/puente.py:Api.empezar(clase, datos)` works like this (in pseudocode):

```
principal ← clase ≠ "revisar"
si principal y ocupado(): devolver {ok: falso, mensaje: "Ya hay un trabajo en curso…"}
función, raíz ← _preparar(clase, datos)        # traduce el JSON de la página a tipos de Python
ident ← f"{clase}-{n}"   (n con cerrojo)
lanzar hilo daemon:
    intentar:
        si principal: con energia.sin_suspender(): valor ← función(ctx)
        si no:        valor ← función(ctx)
    Cancelado      → evento "cancelado" {notas, resumen}
    BaseException  → evento "fallo" {mensaje llano, traceback, notas, resumen}
    sin excepción  → evento "fin" {valor, notas, resumen, segundos}
    finalmente: vivo ← falso; si principal: aviso_windows.al_terminar(...)
devolver {ok: verdadero, trabajo: ident}
```

(Pseudocode keywords: *si / si no* = if / else; *devolver* = return; *lanzar hilo* = start thread;
*intentar* = try; *finalmente* = finally; *con* = with; *cerrojo* = lock; *traduce el JSON de la
página a tipos de Python* = translates the page's JSON into Python types; *sin excepción* = no
exception; *mensaje llano* = plain message.)

Events reach the page through `evaluate_js("window.__recuperador(<json>)")`
(`Api._avisar`). There are seven: `progreso`, `resultado`, `elemento`, `fin`, `cancelado`, `fallo` and
`soltar`. TypeScript types them as a discriminated union (`interfaz/src/api.ts:Evento`), and the
hook `componentes.tsx:useTrabajo` filters by `trabajo` so that each section only sees its own.

There are three quantitative decisions in this model:

- **Notification rate.** `ContextoWeb.INTERVALO = 0.08` s, that is, at most about 12.5 progress
  events per second per job. `f ≥ 1` is always let through. This bounds the cost of
  `evaluate_js` when the engine reports for every sector.
- **Sub-ranges.** `ContextoWeb.tramo(a, b)` converts a file's local progress `f` into the
  global `a + (b − a) · f · 0,999`. The 0.999 factor makes a sub-range never reach 1, so it does not
  trigger the `f ≥ 1` shortcut. This is inferred from the code; no comment explains it.
- **Split between copy and search** (`trabajos.py:trabajo_recuperar`). The search is estimated at
  `s = 2 + tam / (40 MiB/s)` seconds. Once the copy is at least 2 % done and one second in,
  `d = t / f` is computed and the copy takes up the fraction `d / (d + s)` of the bar. The bar never
  goes backwards (`reparto["max"]`). The 40 MiB/s rate is a constant with no published measurement.

Remaining time is only shown when there is enough basis for it: `componentes.tsx:restante` requires
`segundos ≥ 8` and `fracción ≥ 0,03`. In the service, `utiles.Estimador` has its own tests
(`test_pulido.py:test_estimador_no_miente_al_principio`, `test_estimador_sigue_el_ritmo_reciente`,
`test_servicio.py:test_estimador_calla_cuando_el_ritmo_cambia_de_golpe`).

### 3.4 Invariants and where they are enforced

| Invariant | Mechanism in the code | Test |
|---|---|---|
| I1: the source is only read | `core/discos.py:_abrir_origen` opens the device with `"rb"`. Engines always write to `carpeta_salida`. | `test_hallazgos_motor.py:test_los_motores_no_escriben_en_la_tarjeta_de_origen` (the source folder is left unchanged) |
| I2: never overwrite | `tipos.ruta_unica`. In the card copy, `open(salida, "xb")` and `FileExistsError` if it already exists (`discos.crear_imagen`). | Engine tests (article 1) |
| I3: OK only if checked | Engines validate by decoding. The service never sets `OK` on its own: if an engine raises an exception, it creates `FALLO`. | `test_pulido.py:test_resultado_que_no_mide_limpio_no_es_ok` (a single damaged frame on re-measurement is enough to yield `PARCIAL`) |
| I4: do not write to the rescued medium | `core/seguridad.py:motivo_salida_insegura`, called by `reparar_imagen`, `reparar_video`, `mejorar` and `mejorar_foto`. In the card copy, the drive-letter check is in `discos.crear_imagen`. | `test_hallazgos_motor.py` (six calls with the folder on the "card" → `FALLO` with «misma tarjeta» (same card)) |
| Do not offer the Windows disk | `trabajos.trabajo_listar_discos` filters out `d.sistema`. `trabajo_recuperar` raises an error if given that disk. | Disk tests (article 1) |

In the interface, a shield icon on the rail states it in text: «Tus originales solo se leen:
nunca se modifican ni se borran» (Your originals are only read: they are never modified or deleted) (`App.tsx`).

### 3.5 Output path safety

`core/seguridad.py` only queries; it does not open or modify anything:

1. `unidad_de(ruta)` resolves links with `os.path.realpath` and returns the drive letter in
   uppercase.
2. `es_extraible(unidad)` calls `GetDriveTypeW(...) == DRIVE_REMOVABLE`. If this cannot be determined,
   it **does not block** (returns `False`).
3. `motivo_salida_insegura(origenes, salida, misma_carpeta)` returns a message for the user
   in two cases: (a) the output is on the same drive as some source and that drive is
   removable, or (b) if `misma_carpeta`, the output is the original's folder.

Engines call it with `misma_carpeta=False`: writing next to the original on a fixed disk is
allowed, because I2 prevents overwriting it. The hard rule is the one about removable media. This is a
deliberate decision: it fails "open" when the Windows API does not respond, so as not to block the work.

### 3.6 The window: pywebview + WebView2 + React/Vite

`web/app.py:crear` opens `recuperador/web/estatico/index.html` (the output of `vite build`) in
`webview.create_window(..., js_api=api)` and starts with `gui="edgechromium"` and
`private_mode=True`. With `RECUPERADOR_DEV=1` it instead loads `http://localhost:5173`, the
Vite server. That is the only network URL in the Python package, and it is local.

The justification is in `docs/DISENO.md` ("Stack"):

| Option | For | Against | Decision |
|---|---|---|---|
| PySide6 (Qt) | Native and mature. It was the first window. | The "editing desk" viewer (before/after curtain, timeline, inspector) is harder to build. It adds about 150 MB to the installer (figure from `DISENO.md`, not measured here). | Retired in `5710467` |
| Electron | Complete web ecosystem | Would need a second runtime (Node) and an inter-process bridge to Python | Discarded |
| Tauri | Lightweight (uses WebView2) | The core is Rust and all the logic is already Python. It would need a separate Python process or a server. | Discarded |
| pywebview + WebView2 | Uses the WebView2 that Windows already ships. Python calls `Api` directly in the same process, with no server and no ports. | Depends on WebView2 and on pythonnet (`hiddenimports=["clr", ...]`). | **Chosen** |

Verifiable integration details:

- **Paths on drop.** The browser does not give the full path of a dropped file, but pywebview
  does: `web/app.py:_registrar_soltar` listens for `drop` with `webview.dom` and reads
  `pywebviewFullPath`, which is forwarded as a `soltar` event.
- **Mock API.** `interfaz/src/api.ts:api()` waits for `pywebviewready`. If it has not
  arrived after 600 ms, it uses `simulada()`, which replays progress, result and end events. With
  `npm --prefix interfaz run dev`, the interface can be designed without Python. The samples in
  `public/muestra` are deleted at build time (`sin-muestras` plugin in `vite.config.ts`).
- **Dark title bar.** `web/app.py:_barra_oscura` calls `DwmSetWindowAttribute` with
  attributes 20 and 19 (dark mode) and 35 (bar color).
- **Settings.** With `private_mode=True`, WebView2 does not keep web storage across
  sessions, so settings are saved by Python in `%APPDATA%\Recuperador\ajustes.json`
  (`Api.guardar_ajuste`). The write is atomic: first `.tmp` and then `replace`, all under a
  lock. The folder keeps the application's previous name so that settings are not lost when
  the name changes.

### 3.7 Windows integration

**Always administrator.** `Recuperador.spec` uses `uac_admin=True`, which puts
`requireAdministrator` in the manifest, because reading `\\.\PhysicalDriveN` requires it. The consequence is UIPI
(*User Interface Privilege Isolation*): Windows does not let a lower-integrity process, the
non-elevated Explorer, send drag-and-drop messages to an elevated one. The bridge detects this
with `IsUserAnAdmin` (`puente.py:es_administrador`) and reports it in `arranque()["administrador"]`.
With that, the sections disable `useSoltar` and change the text: «Agrega tus videos…» (Add your videos…) instead of
«Arrastra aquí…» (Drag here…) (`Mejorar.tsx`, `Reparar.tsx`, `Convertir.tsx`). The installer, on the other hand, is
per-user (`PrivilegesRequired=lowest`) and opens the program at the end with `shellexec`, so that
Windows can show the elevation prompt.

**No sleep.** `servicio/energia.py:sin_suspender` calls
`SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` on entry and
`ES_CONTINUOUS` on exit. This state is **per thread**, so it is activated inside the job's
thread and not in the interface's. The screen can still turn off. «Revisar» (Check) does not activate it because
it is short.

**Notification on finish.** `web/aviso_windows.py:al_terminar` only notifies if the job is a main one,
lasted at least `MINIMO_SEGUNDOS = 30`, ended in `fin` or `fallo` (a cancellation does not notify,
because the user already knows) and the window is not in the foreground (`GetForegroundWindow`). In that case
the taskbar button flashes (`FlashWindowEx` with `FLASHW_ALL | FLASHW_TIMERNOFG`) and
a `Shell_NotifyIconW(NIM_ADD)` balloon appears. The balloon is removed after 12 s with a
`threading.Timer`. Everything uses only `ctypes`, with no extra packages and no app registration (AUMID).

### 3.8 Packaging and distribution

1. `npm --prefix interfaz run build` runs `tsc --noEmit` (strict typing as a gate) and
   `vite build`, with output to `recuperador/web/estatico`.
2. PyInstaller, with `empaquetado/Recuperador.spec`, produces a **directory** (not a single
   `.exe`). The `assert` in the `.spec` requires the interface to be already built. `PySide6`,
   `tkinter`, `torch`, `scipy`, `pandas`, `pytest`, etc. are excluded. It has `upx=False` in both `EXE` and
   `COLLECT`, `console=False`, an icon and `version.txt` with publisher data.
3. Inno Setup 6 (`empaquetado/instalador.iss`) installs per user
   (`PrivilegesRequired=lowest`, with the "for all users" option via a dialog), x64 only, on Windows
   10 1809 or later (`MinVersion=10.0.17763`), with `lzma2/ultra64` compression.

**Rename while keeping the AppId** (`1ea1957`). The application went from «Recuperador» to
QuickRevive. The installer keeps `AppId={6F0C2A71-…}`, so Windows treats it as an
update and not as a second program. It also sets `UsePreviousAppDir=no` (the new folder
carries the new name) and uses `[InstallDelete]` to remove the folder and shortcuts with the
old name. The Python package is still called `recuperador`, and settings are still in
`%APPDATA%\Recuperador`.

**Hardening against antivirus software** (`d698400`). There are four measures, all in `DISENO.md`:

- **Bootloader compiled here.** PyInstaller's precompiled bootloader is reused by a lot of
  malware and heuristics flag it, so it is compiled from source with MSVC:
  `PYINSTALLER_COMPILE_BOOTLOADER=1` and
  `pip install --no-binary pyinstaller --force-reinstall pyinstaller==6.22.3`.
- **No UPX, and as a folder.** Compressed, self-extracting packaging is another pattern that
  heuristics are suspicious of.
- **Publisher data** in the `.exe` (`version.txt`: `CompanyName`, `FileDescription`,
  `LegalCopyright`, etc.) and in the installer (`AppPublisher`, `VersionInfoCompany`).
- **Scan before delivery:** `MpCmdRun.exe -Scan -ScanType 3 -File` on the installer and
  `build/dist`.

**Code signing is missing**, because the certificate costs money. SmartScreen will show "unknown
publisher".

**Executable self-test.** `empaquetado/entrada.py:_autoprueba`, with
`QuickRevive.exe --autoprueba informe.json [video]`, checks without opening a window that the package
includes ffmpeg (`imageio_ffmpeg.get_ffmpeg_exe`), the AI models
(`motivo_no_disponible`), the onnxruntime providers, the built interface and the keys of
`Api().arranque()`, and that `PySide6` has **not** been loaded. If given a video, it also produces an
AI preview. The exit code is 0 or 1, depending on whether there is an `error`. This answers a
classic PyInstaller failure: a missing module or data file is only discovered on the
user's computer.

**Robust startup.** `app.py:main` and `entrada.py:main` never close silently: without a
console (`pythonw`, `console=False`) they show a `MessageBoxW`. If WebView2 is missing, `entrada.py`
explains it with a specific message.

### 3.9 Privacy

- **No network.** A search for `urllib|requests|socket|http` in `recuperador/` only finds the
  development URL `localhost:5173` in `web/app.py`. There are no external URLs in `interfaz/src`, and
  `index.html` loads no remote fonts or scripts.
- **Local settings** in `%APPDATA%\Recuperador\ajustes.json`. There is no telemetry.
- **Data kept out of the repository.** `.gitignore` excludes `imagen/`, `recuperado/`, `reparado/`,
  `*.img` and `*.h264`.
- **Synthetic images only** (`054fd9a`). Five screenshots and two previews showing
  people were deleted. The mock API samples were regenerated from synthetic videos.

## 4. Implementation

| Piece | File:function | Lines |
|---|---|---|
| Launcher with failure messages | `app.py:main`, `_avisar_fallo`, `_caja_mensaje` | 64 |
| Contract | `recuperador/core/tipos.py` (`ResultadoArchivo`, `Cancelador`, `ruta_unica`) | 81 |
| Path safety | `recuperador/core/seguridad.py:motivo_salida_insegura` | 66 |
| Windowless jobs | `recuperador/servicio/trabajos.py:trabajo_recuperar`, `trabajo_reparar`, `trabajo_convertir`, `trabajo_mejorar`, `trabajo_diagnosticar`, `_acepta`, `_motor` | 363 |
| Utilities (summary, estimator, plain messages) | `recuperador/servicio/utiles.py:resumen`, `Estimador`, `mensaje_llano` | 309 |
| Sleep prevention | `recuperador/servicio/energia.py:sin_suspender` | 34 |
| Bridge | `recuperador/web/puente.py:Api`, `ContextoWeb`, `resultado_a_json`, `es_administrador` | 346 |
| Window | `recuperador/web/app.py:crear`, `_registrar_soltar`, `_barra_oscura` | 89 |
| Notifications | `recuperador/web/aviso_windows.py:al_terminar`, `notificar`, `parpadear` | 119 |
| Bridge types and mock API | `interfaz/src/api.ts:Evento`, `Api`, `api`, `simulada` | 170 |
| Job and drop hooks | `interfaz/src/componentes.tsx:useTrabajo`, `useSoltar`, `TiraAvance` | 240 |
| Executable | `empaquetado/entrada.py:main`, `_autoprueba`; `Recuperador.spec`; `version.txt` | 63 |
| Installer | `empaquetado/instalador.iss` | 57 |
| Icon | `empaquetado/hacer_icono.py:dibujar` (simplified versions for 16-24 px) | 53 |

For scale, the engines in `recuperador/core/` add up to about 10 400 non-empty lines
and the application layer (service and web) about 1 260. Window logic is a small fraction
of the system.

## 5. Evaluation

### 5.1 Questions

- **Q1.** Does the bridge honor the event contract, job exclusion and cancellation?
- **Q2.** Does the full path interface → service → real engines produce correct results
  without a window?
- **Q3.** Do invariants I1 to I4 hold?
- **Q4.** Does the Windows integration (sleep, notifications, administrator) behave as
  designed?
- **Q5.** How large is the deliverable, and is it signed?
- **Q6.** Does startup fail with an understandable message?

### 5.2 Setup

Windows 11 Pro, Python 3.14.7 and PyInstaller 6.22.3, on 2026-12-03. The full suite has
**430 tests** (`pytest --collect-only -q tests`). For this article only the application
tests were run:

```
python -m pytest -q tests/test_web.py tests/test_servicio.py tests/test_pulido.py
python -m pytest -q tests/test_e2e.py
```

The interface tests do not open a window. `tests/test_web.py:_Api` inherits from `puente.Api`,
replaces `_avisar` with a list of events and sets a fake object as the window. This exercises
the same `empezar` → thread → events path that the page uses. Slow jobs are simulated with
`monkeypatch` on `puente.trabajos.trabajo_convertir`. The test videos are synthetic
(`ffmpeg -f lavfi testsrc` + `sine`).

### 5.3 Results

| Suite | Tests | Result | Time |
|---|---|---|---|
| `test_web.py` + `test_servicio.py` + `test_pulido.py` | 20 + 12 + 22 = 54 | **53 pass, 1 skipped** | 21.24 s |
| `test_e2e.py` (real engines through the bridge) | 4 | **4 pass** | 2.70 s |

The skipped one is `test_ventana_real_carga_la_interfaz`, which opens a real window and only runs
with `RECUPERADOR_PRUEBA_VENTANA=1`. It was not run for this article.

Tests by question:

- **Q1.**
  - `test_convertir_avisa_cada_resultado_y_el_final`: at least one `progreso` arrives, plus a
    `resultado` with `OK` and the thumbnail as `data:image/jpeg;base64`, and a `fin`, with the summary
    «1 foto» (1 photo).
  - `test_no_deja_dos_trabajos_a_la_vez_y_se_puede_cancelar`: a second main job is
    rejected with «en curso» (in progress), «revisar» (check) can run in parallel, and after cancelling
    `cancelado` arrives and a new job is accepted.
  - `test_revisar_manda_el_diagnostico` and `test_vista_previa_al_tamano_final`: a 640×480 →
    1080p gives 1440×1080 in both images.
- **Q2.** `test_e2e.py` covers four cases with the real engines: a FAT card with a
  wrecked index, a truncated photo and AVI, the conversion of a photo and a video, and dispatch
  by content.
- **Q3.** See the table in §3.4, plus `test_servicio.py`: resuming an interrupted copy, not
  mixing in the half-done copy of another card, notes by zones instead of by sectors.
- **Q4.**
  - `test_mientras_trabaja_el_equipo_no_se_suspende`: the sequence of states is exactly
    `[ES_CONTINUOUS|ES_SYSTEM_REQUIRED]` during the job, ends in `ES_CONTINUOUS` and is
    empty when checking.
  - `test_avisa_a_windows_al_terminar_un_trabajo_largo`: covers the full decision table
    (short, long, failure, cancelled, window in foreground), although with `ventana`, `parpadear`,
    `notificar` and `al_frente` mocked.
  - `test_arranque_dice_que_hay_disponible`: `administrador` matches `es_administrador()`.
- **Q5.** Measured on the local `build/`: the installer is **92.1 MB**, and `build/dist/QuickRevive`
  takes **273.6 MB** in 128 files. `Get-AuthenticodeSignature` on `QuickRevive.exe`
  returns **`NotSigned`**.
- **Q6.** `test_fallo_al_arrancar_con_consola_se_escribe_ahi`,
  `test_fallo_inesperado_al_arrancar_se_muestra` and `test_falta_pywebview_lo_explica`.

### 5.4 What was not measured

- **Defender scan.** Commit `d698400` states that "Windows Defender finds nothing",
  but the scan was not repeated for this article. Other antivirus products and reputation
  services were not tested either.
- **Qt savings.** The reduction of about 150 MB from removing Qt is in `DISENO.md` and in the
  docstring of `test_el_puente_no_carga_qt`, but there is no before/after measurement in the
  repository.
- **Executable self-test.** `--autoprueba` was not run here, because the executable requests
  elevation. Nor was it checked that `build/dist` corresponds exactly to the latest commit.
- **UIPI.** The drag-and-drop blocking with the elevated process is only documented; there is
  no automated test.
- **Performance.** Window startup time, `evaluate_js` latency and the cost of
  events were not measured.
- **Real notifications.** The real notification (`Shell_NotifyIconW`) and the flashing are not checked
  automatically.

## 6. Discussion

### 6.1 Failures and how they were fixed

1. **Two interfaces at once.** For a while the PySide6 window (`recuperador/gui/`)
   and the web one coexisted. Retiring the former (`5710467`) deleted about 5 200 lines, among them
   `componentes.py` and `pestanas.py`, of 1 268 and 1 269 lines, and three widget test
   files. What was not window code was moved to `recuperador/servicio/`. The lesson: if the
   job logic had been born windowless, the migration would have been a change to a single
   layer.
2. **Drag and drop broken by elevation.** Always requesting administrator fixed card
   reading, but made dragging from Explorer useless. It does not surface as an error
   (simply nothing happens), which is why it is reported in `arranque()` and the interface changes.
3. **Renaming without duplicating.** Changing the name required keeping the `AppId` and cleaning up the
   old paths with `[InstallDelete]`. Without that, Windows would have listed two programs.
4. **Messages that were just silently lost.** With `pythonw`, `sys.stderr` is `None` and a `print`
   is lost. `app.py:_avisar_fallo` solves this with `MessageBoxW`, and there is a test.

### 6.2 Red flags (observed in the code, with no test that exercises them)

The first four were found while writing this article and **are already fixed**, each
with a test that failed before the fix. They are kept here as a lesson.

- **Race on start (fixed).** In `Api.empezar`, the `ocupado()` check and the registration in
  `self._trabajos` were not under `_cerrojo`. pywebview runs each call in its own thread,
  so two nearly simultaneous calls could start two heavy jobs. Now the check and the
  registration happen inside the lock (`test_dos_clics_a_la_vez_no_lanzan_dos_trabajos`).
- **Unprotected iteration (fixed).** `Api.cancelar` iterated over `self._trabajos.items()`
  while another thread could insert into the dictionary, and `_trabajos` was never cleaned up. Now it is
  copied under the lock and each job is removed when it finishes
  (`test_los_trabajos_terminados_no_se_acumulan`).
- **Two drive criteria (fixed).** `discos.crear_imagen` compared the output drive
  using `os.path.abspath`, while `seguridad.unidad_de` uses `realpath`. A `subst` letter
  pointing to the card escaped the check. It now uses `realpath`
  (`test_crear_imagen_no_escribe_en_la_tarjeta_por_otra_letra`).
- **Tautological assertion (fixed).** In `test_convertir_avisa_cada_resultado_y_el_final`, the
  line `assert origen.read_bytes() == origen.read_bytes()` compared the file with itself.
  It now compares with the bytes saved before the job.
- **Elevated children.** `Api.abrir` calls `os.startfile` from an elevated process, so the
  viewer that opens probably inherits the elevation. This is an inference; it was not measured.
- **Pulled-in packages.** `build/dist` includes `cryptography`, `yaml` and `psutil`, which the
  application does not import directly. They are probably pulled in by pywebview and its dependencies.
  They add size and attack surface, and they were not studied.

### 6.3 Green flags

- Small contract, marked as immutable, and optional extras detected by signature
  (`_acepta`).
- Cooperative cancellation with a single exception type (`Cancelado`), which each layer re-raises
  without swallowing it.
- Events are typed on both sides (Python and the TypeScript `Evento` union), and the
  mock API implements the same `Api` interface.
- The tests go through the real bridge (`empezar`, thread, events) and not an imitation of the
  window.
- The Windows integrations fail silently and without consequences: `energia`,
  `aviso_windows` and `_barra_oscura` catch exceptions because they are accessory.
- Settings writes are atomic (`.tmp` and `replace`).
- `--autoprueba` makes the packaged executable verifiable.

### 6.4 Discarded paths

- **PySide6**: retired (§3.6, §6.1).
- **Electron and Tauri**: would require a second runtime or a separate Python process (§3.6).
- **Local HTTP server** (like the FastAPI API in article 0): adds ports, a firewall prompt that
  may pop up, and network surface. pywebview calls Python in the same process.
- **PyInstaller `--onefile`**: according to the comment in the `.spec`, the folder version «abre al
  instante y el antivirus no lo frena» (opens instantly and the antivirus does not slow it down). A single file is unpacked into `%TEMP%` every time
  it is opened.
- **UPX**: discarded because of the antivirus risk.
- **Per-machine installer with privileges**: installing per user without privileges and
  elevating only the program was preferred.

### 6.5 Possible variants

- **Split process.** A non-elevated interface, to recover drag and drop, and a small
  elevated helper only for reading the physical disk. It is more complex: it needs inter-process
  communication and a second binary.
- **Code signing** with an OV/EV certificate, or distribution as a signed MSIX.
- **`asInvoker` and elevating only when a card is chosen**, relaunching the process with
  `runas`.

## 7. Threats to validity and limitations

- **Real window.** The interface tests do not open the window. Failures of WebView2,
  `evaluate_js` or real UIPI are left out.
- **Concurrency.** Except for the two-simultaneous-clicks test (§6.2), the concurrency tests
  are deterministic and single-user.
- **A single environment.** The size figures come from a local build on a machine with
  Windows 11 and Python 3.14.7, and may change with other versions of onnxruntime or pywebview.
- **Commit claims.** Everything about antivirus software rests on a commit message and
  on the recipe in `DISENO.md`, not on a repeatable measurement stored in the repository.
- **Partial coverage.** Only 58 of the 430 tests were run. The rest (engines) are covered
  in articles 1 to 5.

## 8. Future work

1. ~~Protect `Api.empezar` and `Api.cancelar` with `_cerrojo`, fix the tautological assertion and
   unify the drive criterion~~: done (§6.2).
2. Integrate into a release script the build, `--autoprueba`, the Defender scan and the
   signature check, and store the report as an artifact.
3. Sign the executable and the installer.
6. Measure cold start and the cost of progress events. Review the transitive dependencies
   of `build/dist`.
7. Study the elevated helper (§6.5) to recover drag and drop.

## 9. References

- `docs/DISENO.md` (sections Stack, Estructura, API pública and Interfaz) and `README.md` of this
  repository.
- Git history: `5710467` (retire PySide6), `d698400` (antivirus), `1ea1957` (QuickRevive and
  AppId), `2486e6d` (icon and palette), `054fd9a` (synthetic images only).
- Article 0 of this series: `docs/articulos/_investigacion_estado_del_arte.md`.
- Upscayl: https://github.com/upscayl/upscayl · upscayl-ncnn: https://github.com/upscayl/upscayl-ncnn
- chaiNNer: https://github.com/chaiNNer-org/chaiNNer
- Video2X: https://github.com/k4yt3x/video2x
- API-ReescaladoMejora: https://github.com/davichos2/API-ReescaladoMejora
- PhotoRec: https://www.cgsecurity.org/wiki/PhotoRec · GNU ddrescue: https://www.gnu.org/software/ddrescue/
- Microsoft documentation (cited by API name, not consulted online for this
  article): `SetThreadExecutionState`, `Shell_NotifyIconW`, `FlashWindowEx`,
  `DwmSetWindowAttribute`, `GetDriveTypeW`, `IsUserAnAdmin`, User Interface Privilege Isolation.
- Tools: pywebview (`edgechromium` backend), Microsoft Edge WebView2, React 18.3.1, Vite
  6.3.5, TypeScript 5.8.3, PyInstaller 6.22.3, Inno Setup 6.
