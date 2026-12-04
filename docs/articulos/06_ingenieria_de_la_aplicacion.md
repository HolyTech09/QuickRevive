# 6. Ingeniería de la aplicación: capas, trabajos, ventana web local y distribución en Windows

**Español** · [English](../en/06_application_engineering.md)

*Serie técnica de QuickRevive · artículo 6 · ingeniería de software*

## Resumen

QuickRevive es una aplicación de escritorio para Windows, escrita en Python y 100 % local, que
recupera, repara, convierte y mejora fotos y videos. Este artículo describe cómo está construida
y no los algoritmos de sus motores (artículos 1 a 5). Hay cuatro capas: motores (`core`),
servicio sin ventana (`servicio`), puente web (`web`) e interfaz React. Un contrato pequeño
(`ResultadoArchivo`, `ProgresoCb`, `Cancelador`) las comunica. Los trabajos largos corren en un
hilo y avisan con eventos tipados, y unas invariantes («el original solo se lee», «OK solo si se
comprobó», «nunca se sobrescribe») se comprueban en el código y en las pruebas. También se
explican la ventana pywebview + WebView2 (y por qué sustituyó a PySide6, por delante de Electron
y Tauri), la integración con Windows (administrador, UIPI, suspensión, avisos), el empaquetado
con PyInstaller e Inno Setup y el endurecimiento frente a antivirus. Las 58 pruebas de
interfaz, servicio, pulido y extremo a extremo pasan (57 pasan y 1 se salta por diseño). El
instalador mide 92,1 MB y no está firmado. Por último se recogen los fallos, las carreras de
hilos que no se han probado y las decisiones descartadas.

**Palabras clave:** arquitectura por capas, contrato de motores, concurrencia con eventos,
pywebview, WebView2, PyInstaller, Inno Setup, UIPI, antivirus, pruebas.

## 1. Introducción

### 1.1 El problema para el usuario

Quien usa QuickRevive tiene una tarjeta dañada o archivos que no abren. Necesita una ventana
que no se congele durante horas de trabajo (una IA de video puede tardar unas 100 veces la
duración del clip, según el `README.md`), que no estropee lo poco que queda de sus datos, que no
diga «Completo» sin haberlo comprobado y que funcione sin internet. Además, debe instalarse sin
que el antivirus lo bloquee.

### 1.2 El problema formal

Los requisitos de ingeniería (no de algoritmo) son estos:

- **R1. Separación.** Los motores no dependen de ninguna ventana. La interfaz se puede cambiar
  sin tocarlos.
- **R2. Concurrencia.** Cualquier trabajo largo admite progreso y cancelación cooperativa. La
  interfaz no se bloquea, y como máximo hay un trabajo pesado a la vez.
- **R3. Invariantes de datos.** I1: el origen solo se abre para lectura. I2: nunca se sobrescribe
  un archivo. I3: un resultado es `OK` solo si se validó. I4: la salida no puede estar en el
  medio que se rescata.
- **R4. Plataforma.** Leer `\\.\PhysicalDriveN` exige privilegios de administrador. El equipo no
  debe suspenderse a mitad de un trabajo, y el usuario debe enterarse cuando un trabajo termina.
- **R5. Distribución.** Un instalador que no necesite Python, que actualice sin duplicarse y que
  los antivirus no marcaran como sospechoso.
- **R6. Privacidad.** Nada de red. Los ajustes se guardan localmente, y el repositorio no
  contiene imágenes de personas.

### 1.3 Contribuciones

1. Una arquitectura de cuatro capas con un contrato mínimo y estable (`core/tipos.py`, que lleva
   la marca «NO cambiar firmas»).
2. Un modelo de trabajos con hilo propio, eventos tipados en Python y TypeScript, cancelación
   cooperativa, reparto proporcional del progreso y avisos del sistema operativo.
3. Un registro de las decisiones de ventana y distribución, con sus consecuencias. Algunas no
   son obvias, como la de UIPI sobre arrastrar y soltar.
4. Una estrategia de pruebas sin ventana que recorre el mismo camino que la interfaz real.

## 2. Trabajo relacionado

El artículo 0 (`_investigacion_estado_del_arte.md`) recoge cómo están hechos y distribuidos
otros proyectos del mismo terreno. Solo se compara lo que ese artículo documenta. La forma en que
cada proyecto firma o empaqueta su instalador **no se verificó** aquí, porque este trabajo se hizo
sin red.

| Proyecto | Pila según el artículo 0 | Licencia | Contraste con QuickRevive |
|---|---|---|---|
| Upscayl (https://github.com/upscayl/upscayl) | TypeScript/Electron, con el binario aparte `upscayl-ncnn` (https://github.com/upscayl/upscayl-ncnn), Vulkan | AGPL-3.0 | Interfaz web con motor nativo separado. QuickRevive copia la idea de la interfaz web, pero el motor es Python y vive en el mismo proceso, sin un segundo ejecutable ni Electron. |
| chaiNNer (https://github.com/chaiNNer-org/chaiNNer) | Python, interfaz gráfica de nodos (PyTorch, NCNN, ONNX y TensorRT) | GPL-3.0 | El motor también es Python. Su forma de empaquetar no se estudió. |
| Video2X (https://github.com/k4yt3x/video2x) | C/C++, interfaz Qt6, ncnn y Vulkan, necesita AVX2 | AGPL-3.0 | Interfaz Qt nativa, como la que QuickRevive retiró (§6.1). |
| API-ReescaladoMejora (https://github.com/davichos2/API-ReescaladoMejora) | API FastAPI con PyTorch | Sin licencia | Separa motor e interfaz por HTTP. QuickRevive separa por capas dentro del proceso, **sin servidor ni puertos**. |
| PhotoRec, ddrescue (https://www.cgsecurity.org/wiki/PhotoRec, https://www.gnu.org/software/ddrescue/) | C, línea de órdenes | GPL | Sin interfaz gráfica. QuickRevive los toma como referencia de algoritmo (artículo 1), no de distribución. |

Dos observaciones del artículo 0 influyen en la ingeniería. La primera es la recomendación de
«separar el motor de la interfaz» (idea 3 de API-ReescaladoMejora), que aquí se cumple con
`recuperador/servicio/`. La segunda son las licencias: Upscayl, Video2X y chaiNNer son
AGPL o GPL, así que de ellos no se copió código, solo ideas de experiencia de uso, como el visor
antes/después con cortina.

## 3. Método

### 3.1 Arquitectura por capas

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

Regla de dependencias: cada capa solo importa las de abajo. `core` no importa ni `servicio` ni
`web`, y `servicio` no importa `web`. Los motores se cargan con
`servicio/trabajos.py:_motor`, de forma perezosa, para que abrir la ventana no cargue
onnxruntime ni ffmpeg. Hay dos pruebas que comprueban que la cadena web no arrastra Qt:
`tests/test_web.py:test_el_puente_no_carga_qt` y `test_app_py_no_carga_qt`. Las dos importan los
módulos en un proceso aparte y comprueban que `PySide6` no está en `sys.modules`.

### 3.2 Contrato entre motores e interfaz

Todo el contrato está en `recuperador/core/tipos.py`, con 81 líneas:

- `ProgresoCb = Callable[[float, str], None]`: una fracción entre 0 y 1 y un mensaje corto en
  español.
- `Cancelador`: un `threading.Event` envuelto. `comprobar()` lanza `Cancelado`. La cancelación es
  **cooperativa**: el motor la comprueba con frecuencia. No hay muerte de hilos ni de procesos.
- `ResultadoArchivo(origen, salida, tipo, estado, detalle, tam)`, donde `estado` vale
  `OK | PARCIAL | FALLO` y `detalle` explica el resultado en español llano.
- `ruta_unica(carpeta, nombre)` añade `_1`, `_2`… hasta encontrar un nombre libre (invariante
  I2).

El servicio admite extras opcionales sin romper el contrato. `servicio/trabajos.py:_acepta`
inspecciona la firma del motor (`inspect.signature`) y solo pasa `al_resultado`, `sectores_malos`
o `informe` si el motor los declara. Así un motor puede crecer sin que los demás tengan que
cambiar.

### 3.3 Modelo de trabajos con hilos y eventos

Cada función `trabajo_*(ctx, ...)` de `servicio/trabajos.py` recibe un `ctx` con `progreso`,
`tramo`, `emitir`, `resultado`, `nota` y `cancel`. El puente da su implementación
(`web/puente.py:ContextoWeb`) y las pruebas dan la suya (`tests/test_servicio.py:CtxSimple`).

`web/puente.py:Api.empezar(clase, datos)` funciona así (en pseudocódigo):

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

Los eventos llegan a la página con `evaluate_js("window.__recuperador(<json>)")`
(`Api._avisar`). Son siete: `progreso`, `resultado`, `elemento`, `fin`, `cancelado`, `fallo` y
`soltar`. TypeScript los tipa como una unión discriminada (`interfaz/src/api.ts:Evento`), y el
gancho `componentes.tsx:useTrabajo` filtra por `trabajo` para que cada sección solo vea los suyos.

Hay tres decisiones cuantitativas en este modelo:

- **Ritmo de avisos.** `ContextoWeb.INTERVALO = 0.08` s, es decir, como mucho unos 12,5 eventos
  de progreso por segundo y trabajo. Siempre se deja pasar `f ≥ 1`. Esto acota el coste de
  `evaluate_js` cuando el motor informa por cada sector.
- **Subtramos.** `ContextoWeb.tramo(a, b)` convierte el progreso local `f` de un archivo en el
  global `a + (b − a) · f · 0,999`. El factor 0,999 hace que un subtramo nunca llegue a 1 y no
  dispare el atajo de `f ≥ 1`. Esto se deduce del código; ningún comentario lo explica.
- **Reparto entre copia y búsqueda** (`trabajos.py:trabajo_recuperar`). Se estima la búsqueda en
  `s = 2 + tam / (40 MiB/s)` segundos. Cuando la copia lleva al menos un 2 % y un segundo, se
  calcula `d = t / f` y la copia ocupa la fracción `d / (d + s)` de la barra. La barra nunca
  retrocede (`reparto["max"]`). El ritmo de 40 MiB/s es una constante sin medición publicada.

El tiempo restante solo se muestra cuando hay base suficiente: `componentes.tsx:restante` exige
`segundos ≥ 8` y `fracción ≥ 0,03`. En el servicio, `utiles.Estimador` tiene pruebas propias
(`test_pulido.py:test_estimador_no_miente_al_principio`, `test_estimador_sigue_el_ritmo_reciente`,
`test_servicio.py:test_estimador_calla_cuando_el_ritmo_cambia_de_golpe`).

### 3.4 Invariantes y dónde se hacen cumplir

| Invariante | Mecanismo en el código | Prueba |
|---|---|---|
| I1: el origen solo se lee | `core/discos.py:_abrir_origen` abre el dispositivo con `"rb"`. Los motores escriben siempre en `carpeta_salida`. | `test_hallazgos_motor.py:test_los_motores_no_escriben_en_la_tarjeta_de_origen` (la carpeta de origen queda igual) |
| I2: nunca sobrescribir | `tipos.ruta_unica`. En la copia de tarjeta, `open(salida, "xb")` y `FileExistsError` si ya existe (`discos.crear_imagen`). | Pruebas de los motores (artículo 1) |
| I3: OK solo si se comprobó | Los motores validan decodificando. El servicio nunca pone `OK` por su cuenta: si un motor lanza una excepción, crea `FALLO`. | `test_pulido.py:test_resultado_que_no_mide_limpio_no_es_ok` (basta un cuadro dañado al volver a medir para que salga `PARCIAL`) |
| I4: no escribir en el medio rescatado | `core/seguridad.py:motivo_salida_insegura`, que llaman `reparar_imagen`, `reparar_video`, `mejorar` y `mejorar_foto`. En la copia de tarjeta, la comprobación de letra está en `discos.crear_imagen`. | `test_hallazgos_motor.py` (seis llamadas con la carpeta en la «tarjeta» → `FALLO` con «misma tarjeta») |
| No ofrecer el disco de Windows | `trabajos.trabajo_listar_discos` filtra `d.sistema`. `trabajo_recuperar` lanza un error si se le pasa ese disco. | Pruebas de discos (artículo 1) |

En la interfaz, un icono de escudo en el riel lo dice con texto: «Tus originales solo se leen:
nunca se modifican ni se borran» (`App.tsx`).

### 3.5 Seguridad de rutas de salida

`core/seguridad.py` solo consulta, no abre ni modifica nada:

1. `unidad_de(ruta)` resuelve enlaces con `os.path.realpath` y devuelve la letra de unidad en
   mayúsculas.
2. `es_extraible(unidad)` llama a `GetDriveTypeW(...) == DRIVE_REMOVABLE`. Si no se puede saber,
   **no bloquea** (devuelve `False`).
3. `motivo_salida_insegura(origenes, salida, misma_carpeta)` devuelve un texto para el usuario
   en dos casos: (a) la salida está en la misma unidad que algún origen y esa unidad es
   extraíble, o (b) si `misma_carpeta`, la salida es la carpeta del original.

Los motores la llaman con `misma_carpeta=False`: escribir junto al original en un disco fijo es
legal, porque I2 impide pisarlo. La regla dura es la del medio extraíble. Es una decisión
consciente: falla «abierto» cuando la API de Windows no responde, para no impedir el trabajo.

### 3.6 La ventana: pywebview + WebView2 + React/Vite

`web/app.py:crear` abre `recuperador/web/estatico/index.html` (la salida de `vite build`) en
`webview.create_window(..., js_api=api)` y arranca con `gui="edgechromium"` y
`private_mode=True`. Con `RECUPERADOR_DEV=1` carga en su lugar `http://localhost:5173`, el
servidor de Vite. Es la única URL de red del paquete Python y es local.

La justificación está en `docs/DISENO.md` («Stack»):

| Opción | A favor | En contra | Decisión |
|---|---|---|---|
| PySide6 (Qt) | Nativa y madura. Fue la primera ventana. | El visor «mesa de edición» (cortina antes/después, línea de tiempo, inspector) es más difícil de construir. Pesa unos 150 MB más en el instalador (cifra de `DISENO.md`, no medida aquí). | Retirada en `5710467` |
| Electron | Ecosistema web completo | Haría falta un segundo runtime (Node) y un puente entre procesos hacia Python | Descartada |
| Tauri | Ligera (usa WebView2) | El núcleo es Rust y toda la lógica ya es Python. Haría falta un proceso Python aparte o un servidor. | Descartada |
| pywebview + WebView2 | Usa el WebView2 que ya trae Windows. Python llama directo a `Api` en el mismo proceso, sin servidor ni puertos. | Depende de WebView2 y de pythonnet (`hiddenimports=["clr", ...]`). | **Elegida** |

Detalles de integración comprobables:

- **Rutas al soltar.** El navegador no da la ruta completa de un archivo soltado, pero pywebview
  sí: `web/app.py:_registrar_soltar` escucha `drop` con `webview.dom` y lee
  `pywebviewFullPath`, que se reenvía como evento `soltar`.
- **API simulada.** `interfaz/src/api.ts:api()` espera `pywebviewready`. Si a los 600 ms no ha
  llegado, usa `simulada()`, que reproduce eventos de progreso, resultado y fin. Con
  `npm --prefix interfaz run dev`, la interfaz se diseña sin Python. Las muestras de
  `public/muestra` se borran al compilar (complemento `sin-muestras` en `vite.config.ts`).
- **Barra de título oscura.** `web/app.py:_barra_oscura` llama a `DwmSetWindowAttribute` con los
  atributos 20 y 19 (modo oscuro) y 35 (color de la barra).
- **Ajustes.** Con `private_mode=True`, WebView2 no conserva el almacenamiento web entre
  sesiones, así que los ajustes los guarda Python en `%APPDATA%\Recuperador\ajustes.json`
  (`Api.guardar_ajuste`). La escritura es atómica: primero `.tmp` y luego `replace`, todo bajo
  cerrojo. La carpeta conserva el nombre anterior de la aplicación para no perder ajustes al
  cambiarlo.

### 3.7 Integración con Windows

**Administrador siempre.** `Recuperador.spec` usa `uac_admin=True`, que mete en el manifiesto
`requireAdministrator`, porque leer `\\.\PhysicalDriveN` lo exige. La consecuencia es la UIPI
(*User Interface Privilege Isolation*): Windows no deja que un proceso con menos integridad, el
Explorador sin elevar, envíe mensajes de arrastrar y soltar a uno elevado. El puente lo detecta
con `IsUserAnAdmin` (`puente.py:es_administrador`) y lo comunica en `arranque()["administrador"]`.
Con eso las secciones desactivan `useSoltar` y cambian el texto: «Agrega tus videos…» en lugar de
«Arrastra aquí…» (`Mejorar.tsx`, `Reparar.tsx`, `Convertir.tsx`). El instalador, en cambio, es
por usuario (`PrivilegesRequired=lowest`) y abre el programa al final con `shellexec`, para que
Windows pueda mostrar la petición de elevación.

**No suspender.** `servicio/energia.py:sin_suspender` llama a
`SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` al entrar y a
`ES_CONTINUOUS` al salir. Este estado es **por hilo**, así que se activa dentro del hilo del
trabajo y no en el de la interfaz. La pantalla sí puede apagarse. «Revisar» no lo activa porque
es corto.

**Aviso al terminar.** `web/aviso_windows.py:al_terminar` solo avisa si el trabajo es principal,
duró al menos `MINIMO_SEGUNDOS = 30`, terminó en `fin` o `fallo` (una cancelación no avisa,
porque el usuario ya lo sabe) y la ventana no está al frente (`GetForegroundWindow`). En ese caso
el botón de la barra de tareas parpadea (`FlashWindowEx` con `FLASHW_ALL | FLASHW_TIMERNOFG`) y
aparece una burbuja de `Shell_NotifyIconW(NIM_ADD)`. La burbuja se quita a los 12 s con un
`threading.Timer`. Todo usa solo `ctypes`, sin paquetes extra ni registrar la aplicación (AUMID).

### 3.8 Empaquetado y distribución

1. `npm --prefix interfaz run build` ejecuta `tsc --noEmit` (tipado estricto como puerta) y
   `vite build`, con salida a `recuperador/web/estatico`.
2. PyInstaller, con `empaquetado/Recuperador.spec`, genera un **directorio** (no un único
   `.exe`). El `assert` del `.spec` exige la interfaz ya compilada. Se excluyen `PySide6`,
   `tkinter`, `torch`, `scipy`, `pandas`, `pytest`, etc. Lleva `upx=False` tanto en `EXE` como en
   `COLLECT`, `console=False`, icono y `version.txt` con datos de editor.
3. Inno Setup 6 (`empaquetado/instalador.iss`) instala por usuario
   (`PrivilegesRequired=lowest`, con la opción «para todos» por diálogo), solo x64, en Windows
   10 1809 o posterior (`MinVersion=10.0.17763`), con compresión `lzma2/ultra64`.

**Cambio de nombre conservando AppId** (`1ea1957`). La aplicación pasó de «Recuperador» a
QuickRevive. El instalador conserva `AppId={6F0C2A71-…}`, de modo que Windows lo trata como
actualización y no como un segundo programa. Además pone `UsePreviousAppDir=no` (la carpeta nueva
lleva el nombre nuevo) y usa `[InstallDelete]` para borrar la carpeta y los accesos del nombre
anterior. El paquete Python sigue llamándose `recuperador`, y los ajustes siguen en
`%APPDATA%\Recuperador`.

**Endurecimiento frente a antivirus** (`d698400`). Hay cuatro medidas, todas en `DISENO.md`:

- **Arranque compilado aquí.** El arranque precompilado de PyInstaller lo reutiliza mucho
  malware y las heurísticas lo marcan, así que se compila desde su código fuente con MSVC:
  `PYINSTALLER_COMPILE_BOOTLOADER=1` y
  `pip install --no-binary pyinstaller --force-reinstall pyinstaller==6.22.3`.
- **Sin UPX y en carpeta.** El empaquetado comprimido y autoextraíble es otro patrón que las
  heurísticas sospechan.
- **Datos de editor** en el `.exe` (`version.txt`: `CompanyName`, `FileDescription`,
  `LegalCopyright`, etc.) y en el instalador (`AppPublisher`, `VersionInfoCompany`).
- **Escaneo antes de entregar:** `MpCmdRun.exe -Scan -ScanType 3 -File` sobre el instalador y
  `build/dist`.

**Falta la firma de código**, porque el certificado es de pago. SmartScreen mostrará «editor
desconocido».

**Autoprueba del ejecutable.** `empaquetado/entrada.py:_autoprueba`, con
`QuickRevive.exe --autoprueba informe.json [video]`, comprueba sin abrir ventana que el paquete
incluye ffmpeg (`imageio_ffmpeg.get_ffmpeg_exe`), los modelos de IA
(`motivo_no_disponible`), los proveedores de onnxruntime, la interfaz compilada y las claves de
`Api().arranque()`, y que `PySide6` **no** se ha cargado. Si se le pasa un video, hace además una
vista previa con IA. El código de salida es 0 o 1, según haya o no `error`. Es la respuesta a un
fallo clásico de PyInstaller: un módulo o un archivo de datos que falta solo se descubre en el
equipo del usuario.

**Arranque robusto.** `app.py:main` y `entrada.py:main` no se cierran nunca en silencio: sin
consola (`pythonw`, `console=False`) muestran `MessageBoxW`. Si falta WebView2, `entrada.py` lo
explica con un texto específico.

### 3.9 Privacidad

- **Sin red.** Una búsqueda de `urllib|requests|socket|http` en `recuperador/` solo encuentra la
  URL de desarrollo `localhost:5173` de `web/app.py`. En `interfaz/src` no hay URLs externas, y
  `index.html` no carga fuentes ni scripts remotos.
- **Ajustes locales** en `%APPDATA%\Recuperador\ajustes.json`. No hay telemetría.
- **Datos fuera del repositorio.** `.gitignore` excluye `imagen/`, `recuperado/`, `reparado/`,
  `*.img` y `*.h264`.
- **Solo imágenes sintéticas** (`054fd9a`). Se borraron cinco capturas y dos vistas previas con
  personas. Las muestras de la API simulada se regeneraron a partir de videos sintéticos.

## 4. Implementación

| Pieza | Archivo:función | Líneas |
|---|---|---|
| Lanzador con avisos de fallo | `app.py:main`, `_avisar_fallo`, `_caja_mensaje` | 64 |
| Contrato | `recuperador/core/tipos.py` (`ResultadoArchivo`, `Cancelador`, `ruta_unica`) | 81 |
| Seguridad de rutas | `recuperador/core/seguridad.py:motivo_salida_insegura` | 66 |
| Trabajos sin ventana | `recuperador/servicio/trabajos.py:trabajo_recuperar`, `trabajo_reparar`, `trabajo_convertir`, `trabajo_mejorar`, `trabajo_diagnosticar`, `_acepta`, `_motor` | 363 |
| Utilidades (resumen, estimador, mensajes llanos) | `recuperador/servicio/utiles.py:resumen`, `Estimador`, `mensaje_llano` | 309 |
| Suspensión | `recuperador/servicio/energia.py:sin_suspender` | 34 |
| Puente | `recuperador/web/puente.py:Api`, `ContextoWeb`, `resultado_a_json`, `es_administrador` | 346 |
| Ventana | `recuperador/web/app.py:crear`, `_registrar_soltar`, `_barra_oscura` | 89 |
| Avisos | `recuperador/web/aviso_windows.py:al_terminar`, `notificar`, `parpadear` | 119 |
| Tipos del puente y API simulada | `interfaz/src/api.ts:Evento`, `Api`, `api`, `simulada` | 170 |
| Ganchos de trabajo y de soltar | `interfaz/src/componentes.tsx:useTrabajo`, `useSoltar`, `TiraAvance` | 240 |
| Ejecutable | `empaquetado/entrada.py:main`, `_autoprueba`; `Recuperador.spec`; `version.txt` | 63 |
| Instalador | `empaquetado/instalador.iss` | 57 |
| Icono | `empaquetado/hacer_icono.py:dibujar` (versiones simplificadas para 16-24 px) | 53 |

Como referencia de tamaño, los motores de `recuperador/core/` suman unas 10 400 líneas no vacías
y la capa de aplicación (servicio y web) unas 1 260. La lógica de ventana es una fracción pequeña
del sistema.

## 5. Evaluación

### 5.1 Preguntas

- **P1.** ¿El puente cumple el contrato de eventos, la exclusión de trabajos y la cancelación?
- **P2.** ¿El camino completo interfaz → servicio → motores reales produce resultados correctos
  sin ventana?
- **P3.** ¿Se mantienen las invariantes I1 a I4?
- **P4.** ¿La integración con Windows (suspensión, avisos, administrador) se comporta como se
  diseñó?
- **P5.** ¿Cuánto pesa el entregable, y está firmado?
- **P6.** ¿El arranque falla con un mensaje entendible?

### 5.2 Montaje

Windows 11 Pro, Python 3.14.7 y PyInstaller 6.22.3, el día 2026-12-03. La batería completa tiene
**430 pruebas** (`pytest --collect-only -q tests`). Para este artículo solo se ejecutaron las
de la aplicación:

```
python -m pytest -q tests/test_web.py tests/test_servicio.py tests/test_pulido.py
python -m pytest -q tests/test_e2e.py
```

Las pruebas de interfaz no abren ventana. `tests/test_web.py:_Api` hereda de `puente.Api`,
sustituye `_avisar` por una lista de eventos y pone un objeto falso como ventana. Así se ejercita
el mismo `empezar` → hilo → eventos que usa la página. Los trabajos lentos se simulan con
`monkeypatch` sobre `puente.trabajos.trabajo_convertir`. Los videos de prueba son sintéticos
(`ffmpeg -f lavfi testsrc` + `sine`).

### 5.3 Resultados

| Conjunto | Pruebas | Resultado | Tiempo |
|---|---|---|---|
| `test_web.py` + `test_servicio.py` + `test_pulido.py` | 20 + 12 + 22 = 54 | **53 pasan, 1 se salta** | 21,24 s |
| `test_e2e.py` (motores reales por el puente) | 4 | **4 pasan** | 2,70 s |

La que se salta es `test_ventana_real_carga_la_interfaz`, que abre una ventana real y solo corre
con `RECUPERADOR_PRUEBA_VENTANA=1`. No se ejecutó para este artículo.

Pruebas por pregunta:

- **P1.**
  - `test_convertir_avisa_cada_resultado_y_el_final`: llega al menos un `progreso`, un
    `resultado` con `OK` y la miniatura en `data:image/jpeg;base64` y un `fin`, con el resumen
    «1 foto».
  - `test_no_deja_dos_trabajos_a_la_vez_y_se_puede_cancelar`: un segundo trabajo principal se
    rechaza con «en curso», «revisar» sí puede correr en paralelo, y después de cancelar llega
    `cancelado` y se acepta un trabajo nuevo.
  - `test_revisar_manda_el_diagnostico` y `test_vista_previa_al_tamano_final`: un 640×480 →
    1080p da 1440×1080 en ambas imágenes.
- **P2.** `test_e2e.py` cubre cuatro casos con los motores reales: una tarjeta FAT con el índice
  destrozado, una foto y un AVI truncados, la conversión de una foto y un video, y el despacho
  por contenido.
- **P3.** Ver la tabla de §3.4, más `test_servicio.py`: continuar una copia interrumpida, no
  mezclar la copia a medias de otra tarjeta, notas por zonas en lugar de por sectores.
- **P4.**
  - `test_mientras_trabaja_el_equipo_no_se_suspende`: la secuencia de estados es exactamente
    `[ES_CONTINUOUS|ES_SYSTEM_REQUIRED]` durante el trabajo, termina en `ES_CONTINUOUS` y queda
    vacía al revisar.
  - `test_avisa_a_windows_al_terminar_un_trabajo_largo`: cubre la tabla de decisión completa
    (corto, largo, fallo, cancelado, ventana al frente), aunque con `ventana`, `parpadear`,
    `notificar` y `al_frente` simulados.
  - `test_arranque_dice_que_hay_disponible`: `administrador` coincide con `es_administrador()`.
- **P5.** Medido sobre `build/` local: el instalador mide **92,1 MB**, y `build/dist/QuickRevive`
  ocupa **273,6 MB** en 128 archivos. `Get-AuthenticodeSignature` sobre `QuickRevive.exe`
  devuelve **`NotSigned`**.
- **P6.** `test_fallo_al_arrancar_con_consola_se_escribe_ahi`,
  `test_fallo_inesperado_al_arrancar_se_muestra` y `test_falta_pywebview_lo_explica`.

### 5.4 Lo que no se midió

- **Escaneo de Defender.** El commit `d698400` afirma que «Windows Defender no encuentra nada»,
  pero el escaneo no se repitió para este artículo. Tampoco se probaron otros antivirus ni
  servicios de reputación.
- **Ahorro de Qt.** La reducción de unos 150 MB al quitar Qt está en `DISENO.md` y en el
  docstring de `test_el_puente_no_carga_qt`, pero no hay medición antes/después en el
  repositorio.
- **Autoprueba del ejecutable.** `--autoprueba` no se ejecutó aquí, porque el ejecutable pide
  elevación. Tampoco se comprobó que `build/dist` corresponda exactamente al último commit.
- **UIPI.** El bloqueo de arrastrar y soltar con el proceso elevado solo está documentado; no
  hay prueba automática.
- **Rendimiento.** No se midieron el tiempo de arranque de la ventana, la latencia de
  `evaluate_js` ni el coste de los eventos.
- **Avisos reales.** La notificación real (`Shell_NotifyIconW`) y el parpadeo no se comprueban de
  forma automática.

## 6. Discusión

### 6.1 Fallos y cómo se corrigieron

1. **Dos interfaces a la vez.** Durante un tiempo convivieron la ventana PySide6 (`recuperador/gui/`)
   y la web. Retirar la primera (`5710467`) borró unas 5 200 líneas, entre ellas
   `componentes.py` y `pestanas.py`, de 1 268 y 1 269 líneas, y tres archivos de pruebas de
   widgets. Lo que no era de ventana se movió a `recuperador/servicio/`. La lección: si la
   lógica de trabajos hubiera nacido sin ventana, la migración habría sido un cambio de una sola
   capa.
2. **Arrastrar y soltar roto por la elevación.** Pedir administrador siempre arregló la lectura
   de tarjetas, pero dejó inservible arrastrar desde el Explorador. No se detecta como error
   (simplemente no ocurre nada), y por eso se informa en `arranque()` y se cambia la interfaz.
3. **Renombrar sin duplicar.** Cambiar el nombre obligó a conservar el `AppId` y a limpiar las
   rutas anteriores con `[InstallDelete]`. Sin eso, Windows habría listado dos programas.
4. **Avisos que solo se perdían en silencio.** Con `pythonw`, `sys.stderr` es `None` y un `print`
   se pierde. `app.py:_avisar_fallo` lo resuelve con `MessageBoxW`, y hay prueba.

### 6.2 Red flags (observadas en el código, sin prueba que las ejercite)

Las cuatro primeras se encontraron al escribir este artículo y **ya están corregidas**, cada una
con una prueba que fallaba antes del arreglo. Se dejan aquí como lección.

- **Carrera al empezar (corregida).** En `Api.empezar`, la comprobación `ocupado()` y el alta en
  `self._trabajos` no estaban bajo `_cerrojo`. pywebview ejecuta cada llamada en su propio hilo,
  así que dos llamadas casi simultáneas podían arrancar dos trabajos pesados. Ahora se comprueba
  y se apunta dentro del cerrojo (`test_dos_clics_a_la_vez_no_lanzan_dos_trabajos`).
- **Recorrido sin protección (corregido).** `Api.cancelar` recorría `self._trabajos.items()`
  mientras otro hilo podía insertar en el diccionario, y `_trabajos` nunca se limpiaba. Ahora se
  copia bajo el cerrojo y cada trabajo se retira al terminar
  (`test_los_trabajos_terminados_no_se_acumulan`).
- **Dos criterios de unidad (corregido).** `discos.crear_imagen` comparaba la unidad de salida
  con `os.path.abspath`, mientras que `seguridad.unidad_de` usa `realpath`. Una letra de `subst`
  que llevaba a la tarjeta escapaba a la comprobación. Ahora usa `realpath`
  (`test_crear_imagen_no_escribe_en_la_tarjeta_por_otra_letra`).
- **Aserción tautológica (corregida).** En `test_convertir_avisa_cada_resultado_y_el_final`, la
  línea `assert origen.read_bytes() == origen.read_bytes()` comparaba el archivo consigo mismo.
  Ahora compara con los bytes guardados antes del trabajo.
- **Hijos elevados.** `Api.abrir` llama a `os.startfile` desde un proceso elevado, así que el
  visor que se abra probablemente hereda la elevación. Es una inferencia, no se midió.
- **Paquetes arrastrados.** `build/dist` incluye `cryptography`, `yaml` y `psutil`, que la
  aplicación no importa directamente. Probablemente los arrastran pywebview y sus dependencias.
  Suman tamaño y superficie de ataque, y no se estudiaron.

### 6.3 Green flags

- Contrato pequeño, marcado como inmutable, y extras opcionales detectados por firma
  (`_acepta`).
- Cancelación cooperativa con un solo tipo de excepción (`Cancelado`), que cada capa vuelve a
  lanzar sin tragársela.
- Los eventos están tipados en los dos lados (Python y la unión `Evento` de TypeScript), y la
  API simulada implementa la misma interfaz `Api`.
- Las pruebas recorren el puente real (`empezar`, hilo, eventos) y no una imitación de la
  ventana.
- Las integraciones de Windows fallan en silencio y sin consecuencias: `energia`,
  `aviso_windows` y `_barra_oscura` capturan las excepciones porque son accesorias.
- La escritura de ajustes es atómica (`.tmp` y `replace`).
- `--autoprueba` deja verificable el ejecutable empaquetado.

### 6.4 Caminos descartados

- **PySide6**: retirado (§3.6, §6.1).
- **Electron y Tauri**: obligarían a un segundo runtime o a un proceso Python aparte (§3.6).
- **Servidor HTTP local** (como la API FastAPI del artículo 0): añade puertos, un cortafuegos que
  puede saltar y superficie de red. pywebview llama a Python en el mismo proceso.
- **PyInstaller `--onefile`**: según el comentario del `.spec`, la versión en carpeta «abre al
  instante y el antivirus no lo frena». Un único archivo se descomprime en `%TEMP%` cada vez que
  se abre.
- **UPX**: descartado por el riesgo con los antivirus.
- **Instalador por máquina con permisos**: se prefirió instalar por usuario sin permisos y
  elevar solo el programa.

### 6.5 Variantes posibles

- **Proceso dividido.** Interfaz sin elevar, para recuperar arrastrar y soltar, y un pequeño
  ayudante elevado solo para leer el disco físico. Es más complejo: necesita comunicación entre
  procesos y un segundo binario.
- **Firma de código** con certificado OV/EV, o distribución como MSIX firmado.
- **`asInvoker` y elevar solo cuando se elige una tarjeta**, volviendo a lanzar el proceso con
  `runas`.

## 7. Amenazas a la validez y limitaciones

- **Ventana real.** Las pruebas de interfaz no abren la ventana. Fallos de WebView2, de
  `evaluate_js` o de la UIPI real quedan fuera.
- **Concurrencia.** Salvo la prueba de dos clics simultáneos (§6.2), las pruebas de concurrencia
  son deterministas y de un solo usuario.
- **Un solo entorno.** Las cifras de tamaño son de una compilación local en un equipo con
  Windows 11 y Python 3.14.7, y pueden cambiar con otras versiones de onnxruntime o pywebview.
- **Afirmaciones de commit.** Lo relativo a los antivirus se apoya en el mensaje de un commit y
  en la receta de `DISENO.md`, no en una medición repetible guardada en el repositorio.
- **Cobertura parcial.** Solo se ejecutaron 58 de las 430 pruebas. El resto (motores) se trata
  en los artículos 1 a 5.

## 8. Trabajo futuro

1. ~~Proteger `Api.empezar` y `Api.cancelar` con `_cerrojo`, arreglar la aserción tautológica y
   unificar el criterio de unidad~~: hecho (§6.2).
2. Integrar en un guion de entrega la compilación, `--autoprueba`, el escaneo de Defender y la
   comprobación de la firma, y guardar el informe como artefacto.
3. Firmar el ejecutable y el instalador.
6. Medir el arranque en frío y el coste de los eventos de progreso. Revisar las dependencias
   transitivas de `build/dist`.
7. Estudiar el ayudante elevado (§6.5) para recuperar arrastrar y soltar.

## 9. Referencias

- `docs/DISENO.md` (secciones Stack, Estructura, API pública e Interfaz) y `README.md` de este
  repositorio.
- Historial de git: `5710467` (retirar PySide6), `d698400` (antivirus), `1ea1957` (QuickRevive y
  AppId), `2486e6d` (icono y paleta), `054fd9a` (imágenes solo sintéticas).
- Artículo 0 de esta serie: `docs/articulos/_investigacion_estado_del_arte.md`.
- Upscayl: https://github.com/upscayl/upscayl · upscayl-ncnn: https://github.com/upscayl/upscayl-ncnn
- chaiNNer: https://github.com/chaiNNer-org/chaiNNer
- Video2X: https://github.com/k4yt3x/video2x
- API-ReescaladoMejora: https://github.com/davichos2/API-ReescaladoMejora
- PhotoRec: https://www.cgsecurity.org/wiki/PhotoRec · GNU ddrescue: https://www.gnu.org/software/ddrescue/
- Documentación de Microsoft (citada por nombre de API, no consultada en línea para este
  artículo): `SetThreadExecutionState`, `Shell_NotifyIconW`, `FlashWindowEx`,
  `DwmSetWindowAttribute`, `GetDriveTypeW`, `IsUserAnAdmin`, User Interface Privilege Isolation.
- Herramientas: pywebview (backend `edgechromium`), Microsoft Edge WebView2, React 18.3.1, Vite
  6.3.5, TypeScript 5.8.3, PyInstaller 6.22.3, Inno Setup 6.
