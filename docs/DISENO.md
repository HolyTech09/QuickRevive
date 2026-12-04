# QuickRevive (antes «Recuperador») — diseño y contrato

**Español** · [English](en/DESIGN.md)

## Para qué
App de escritorio (Windows) para rescatar fotos y videos sin pagar servicios como Tembrica.
Tres trabajos:
1. **Recuperar de tarjeta/disco**: copiar el dispositivo a una imagen `.img` y extraer los
   archivos guiándose por su contenido, aunque el índice (FAT/directorio) esté corrupto.
2. **Reparar archivos sueltos** dañados (foto o video).
3. **Convertir** el resultado a otro formato.
4. **Mejorar** videos viejos: agrandar (1080p / 4K, clasico o con IA), limpiar imagen y sonido.

## Reglas que no se rompen (anti-objetivos)
- **Nunca** se abre para escritura un disco origen ni un archivo origen. Todo sale a otra carpeta.
- **Nunca** se sobrescribe un archivo existente (`tipos.ruta_unica`).
- Un resultado solo es `OK` si se **validó** (se decodificó). Si no, `PARCIAL` o `FALLO` con
  el motivo en español. No se reporta éxito sin comprobarlo.
- La interfaz no ofrece el disco del sistema para crear imagen.
- Un disco fijo interno (no extraíble) nunca queda elegido de entrada: se lista después de las
  tarjetas, rotulado «disco fijo interno» y con otro icono, y antes de copiarlo se pide
  confirmación diciendo el tamaño de la copia que se va a crear.
- Nada de red: la app no sube ni descarga nada.

## Stack (decisión de Claude)
Python 3.14, Pillow (fotos), ffmpeg vía `imageio-ffmpeg` (video), onnxruntime-directml (IA), pytest.
Rust no aporta: el cuello de botella es la lectura del dispositivo.

Ventana: **pywebview** (WebView2, el Edge que ya trae Windows) con una interfaz **React 18 + Vite +
TypeScript** en `interfaz/`. Se eligió sobre seguir con PySide6 porque la «mesa de edición»
(visor antes/después con cortina, línea de tiempo, inspector) se arma mucho mejor con HTML/CSS,
y sobre Electron/Tauri porque toda la lógica ya es Python: pywebview la llama directo, sin
servidor ni puertos, y el instalador pesa ~150 MB menos que con Qt. La ventana PySide6 anterior
se retiró: lo que no era de ventana vive en `recuperador/servicio/`.
Ejecutable: PyInstaller (carpeta, `empaquetado/Recuperador.spec`) + instalador de Inno Setup 6
(`empaquetado/instalador.iss`). El ejecutable pide administrador siempre (`uac_admin=True`, manifiesto
`requireAdministrator`): leer la tarjeta lo necesita. Consecuencia: Windows (UIPI) bloquea soltar
archivos desde un Explorador sin elevar; quedan los botones de agregar. El instalador sigue siendo
por usuario y sin permisos; abre el programa al terminar con `shellexec` para que salga la pregunta.
Antivirus: el arranque de PyInstaller se compila aquí desde su código (el genérico lo reusa mucho
malware y las heurísticas lo marcan): `set PYINSTALLER_COMPILE_BOOTLOADER=1` y
`pip install --no-binary pyinstaller --force-reinstall pyinstaller==6.22.3` (necesita las Build Tools
de Visual Studio con C++). Sin UPX, en carpeta (no un solo .exe), con los datos de editor llenos.
Antes de entregar: `MpCmdRun.exe -Scan -ScanType 3 -File` sobre el instalador y `build/dist`.
Falta firma (certificado de pago): hasta entonces SmartScreen dice «editor desconocido».

## Estructura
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

## API pública (contrato entre motores e interfaz)
Todos los `progreso` son `tipos.ProgresoCb`; todos los `cancel` son `tipos.Cancelador`
(llamar `cancel.comprobar()` con frecuencia; lanza `tipos.Cancelado`).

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

## Caso real que originó esto (prueba de regresión)
Tarjeta Nikon Coolpix FAT32 de 3.9 GB con el directorio lleno de bits volteados y 4 saltos
falsos en la FAT; datos intactos y contiguos. `recuperar.py` (script original) saca
**116 JPG (4000x3000, todos decodifican) y 7 AVI MJPEG** (dos con 2 trozos RIFF: AVI + AVIX,
1 422 305 648 y 1 592 262 236 bytes). El motor nuevo debe igualar o superar esto con
`imagen/sd_nikon.img`. Ojo: dentro de un AVI MJPEG aparecen cabeceras JPEG alineadas a
cluster por casualidad; por eso el AVI se salta entero usando su tamaño RIFF.

## Reparar un video: cuándo es OK
- Si lo único malo eran pocos cuadros sueltos (AVI MJPEG), cada uno se sustituye por el cuadro
  anterior y el resto se copia tal cual. El resultado se **mide de nuevo** (`medir_dano`): si da
  0 cuadros dañados y se reproduce entero, es `OK` y el detalle empieza por
  «Se sustituyeron N cuadros dañados por el cuadro anterior…».
- Sigue siendo `PARCIAL` si se perdió un tramo de verdad: un trozo que ni se pudo localizar (con
  su sonido), más de un segundo seguido de imagen, más del 2 % del video, un video cortado o sin
  sonido (`reparar_video._pierde_tramo`).
- Los procesos de ffmpeg se lanzan con tuberías que se cierran siempre al terminar o cancelar.

## MP4/MOV sin 'moov' y sin referencia (`core/adivinar_h264.py`)
Sin el 'moov' se pierden el SPS/PPS (ajustes de compresion). Orden de intentos en
`reparar_video._reconstruir_sin_moov`: referencia del usuario → SPS/PPS guardados en los datos
→ **deduccion** (solo H.264; H.265 pide referencia con un mensaje propio).
1. Se toma una muestra de NAL del 'mdat' (`_muestra_nals`) y se prueban todas las combinaciones de
   lo que cambia como se leen las cabeceras de corte (bits de frame_num y de POC, CABAC, filtro,
   pesos, referencias): vale la que deja todas las cabeceras razonables (con CABAC, ademas, con el
   relleno de unos obligatorio).
2. ffmpeg como juez (`-v level+info`): con una imagen muy ancha el primer error cae justo donde acaba
   la primera fila real (= ancho); con una muy alta ffmpeg «oculta» los macrobloques que sobran
   (= alto). Con CABAC la calidad inicial cambia la lectura y se busca igual.
3. Con el primer grupo de cuadros: referencias por defecto, imagenes de referencia guardadas y
   pesos de los B (menos errores). Lo que solo cambia la imagen (calidad inicial sin CABAC,
   desplazamiento del color) se elige por el salto mas pequeño al llegar al siguiente IDR; si
   x264 dejo sus opciones en un SEI, se leen de ahi.
4. Al reconstruir, cada corte candidato debe tener una cabecera valida con esos ajustes
   (`_Ref.validar`): asi un trozo de sonido no se traga cuadros de video.
5. El sonido (`_suponer_audio`): lo que queda entre los cuadros es sonido. Casi todo es AAC-LC,
   cuyos cuadros no llevan marca de inicio, pero el decodificador AAC de ffmpeg recorre solo
   varios cuadros seguidos de un mismo paquete: cada hueco entre cuadros de video va como un
   paquete de un MP4 mínimo. El primer byte de cada hueco dice los canales (`0x20/0x21` = par
   estéreo, `0x00/0x01` = mono); los huecos que no empiezan así se descartan (restos). La
   frecuencia no está en los datos: se prueban 48k, 44.1k, 32k... con 60 huecos; con la mala
   casi nada decodifica, y entre las que sí, gana la que dura lo mismo que el video (a igualdad,
   48 kHz). Sabiendo cómo empieza el sonido se recorre otra vez exigiendo que tras cada cuadro
   venga video, sonido o el final: si no, trozos de sonido pasan por cuadros y tapan cuadros
   buenos (con estéreo se perdía hasta la mitad del video).
El resultado nunca es `OK`: la velocidad se supone (30 c/s) y, por tanto, la frecuencia del
sonido también (se avisa: si se oye agudo o grave, con un video sano de referencia sale exacto).

## Mejorar videos (`core/mejorar.py`, `core/mejorar_ia.py`, `core/mejorar_vsr.py`)
- Clasico: `bwdif` (si es entrelazado) → `hqdn3d` → `scale` lanczos a pixeles cuadrados (BT.709 en
  HD) → `cas`. Sonido: `adeclick`, `highpass`, `afftdn`, `dynaudnorm`, 48 kHz, AAC.
- Agudos (`core/agudos.py`), si el sonido es de 8-16 kHz y se pide limpiarlo: tras la limpieza,
  réplica de banda (como el SBR del AAC+): por STFT (1024, salto 256) se copia la octava más alta
  grabada hacia arriba hasta 14 kHz, con ganancia por cuadro = caída propia del sonido
  (√ de la energía de la octava más alta entre la de debajo, ≤ 1) elevada a las octavas de distancia, y −12 dB por
  octava más (calibrado con la Nikon: 4-8 kHz ~11 dB bajo 1-4 kHz, 8-14 kHz ~20 dB, como la voz).
  Con voz sintética la energía inventada en 4-8 kHz sigue a la real (corr. 0.89); un excitador
  armónico (`aexciter`) iba al revés (−0.78). Por bloques de 10 s con 2048 muestras de contexto
  (igual que entero, sin costuras). Sale un WAV de 48 kHz que usan los tres modos (clásico, IA e
  IA de video) en vez del sonido del original.
- IA: ffmpeg decodifica y limpia → Real-ESRGAN x4 por teselas de 512 con solape (sin juntas) →
  + detalle fino del Lanczos x4 (original − desenfoque de 6 px, ×0.6: `devolver_textura`) →
  Todo eso va dentro de un solo grafo, `modelos/realesr-general-x4v3-textura.onnx` (lo arma
  `herramientas/armar_modelo_ia.py` con el paquete onnx): entra el cuadro uint8 y sale uint8 x4.
  El detalle se saca en el tamaño original y se agranda con una convolucion transpuesta Lanczos
  (el Resize bicubico de ONNX no lo hace DirectML y caeria al procesador, 15 veces mas lento).
  Sin el modelo completo se usa el basico + `devolver_textura` en el procesador.
  ffmpeg descomprime en la GPU (`-hwaccel auto`) los H.264/H.265/MPEG-2/VP9/AV1.
  ffmpeg lleva al tamaño final y comprime con el sonido del original. DirectML si esta
  `onnxruntime-directml`; si no, procesador. El modelo vive en `modelos/` (la app no descarga nada).
- IA de video (`metodo="ia_video"`): RealBasicVSR (mmediting, pesos `generator_ema`) pasado a ONNX
  sin PyTorch por `herramientas/convertir_realbasicvsr.py` (lee el .pth con un unpickler restringido,
  `herramientas/convertir_x4plus.leer_pth`). Cinco piezas: `limpiar` (se repite hasta 3 veces
  mientras quite ≥5/255), `spynet` (movimiento; lados múltiplos de 32), `paso_atras`, `paso_adelante`
  (arrastre de 64 canales deformado por el movimiento) y `reconstruir` (PixelShuffle ×4 + base
  bilineal + la misma textura que el modo IA, por teselas de 200 px). El bucle de cuadros va en
  Python. Como el arrastre necesita el tramo entero en memoria, el video va por tramos con
  `SOLAPE`=6 cuadros calculados y descartados por lado; el largo del tramo sale de la RAM libre
  (¼, entre 1.5 y 4 GB; tope 60 cuadros). Velocidad medida (GTX 1650, sola): 3.2 s por cuadro de 640×480, ×96 la duración solo la red;
  con decodificar, comprimir y sonido, unas 100 veces la duración (11 veces el modo IA).
- Tramo (`OpcionesMejora.inicio/fin`, `ajustar_tramo`, `args_tramo`): `-ss`/`-t` antes de cada `-i`
  (lectura exacta porque se recodifica), en el modo clásico, en la IA y en la IA de video, también para
  el sonido. La duración esperada pasa a ser la del tramo; el nombre lleva `_0m04-0m12`.
- Fotos (`core/mejorar_foto.py`): Pillow abre (ffmpeg si no puede, p. ej. HEIC), gira según EXIF y
  aplana la transparencia sobre blanco. Clásico: `hqdn3d` + Lanczos + `cas` en ffmpeg. IA: `hqdn3d`
  y Real-ESRGAN x4 con textura (`mejorar_ia.agrandar_cuadro`), luego Lanczos al tamaño final.
  `ia_video` usa la IA de imagen. OK solo si el resultado se vuelve a abrir con el tamaño pedido.
- Compresion por tarjeta grafica (nvenc / amf / qsv) si funciona; si falla, se repite con libx264.

## Interfaz
Ventana web (`recuperador/web/`, `interfaz/`), estilo «mesa de edición» de las herramientas de
video: riel de iconos a la izquierda (Recuperar, Reparar, Convertir, Mejorar), área de trabajo al
centro, **inspector** de ajustes a la derecha con el botón principal fijo abajo, y una franja
inferior con el avance. Tema oscuro propio, paleta «coral de cine» como el icono (grises cálidos, acento coral `#ff7a52`; «Parcial» en ámbar `#e3b341` para no confundirse con el acento; icono: `empaquetado/hacer_icono.py`, Segoe UI Variable; Cascadia
Mono solo para rutas y datos técnicos). Barra de título oscura (DWM).

- **Mejorar**: visor antes/después con cortina arrastrable (doble clic = 100 %), línea de tiempo
  con miniaturas para elegir el cuadro, y la vista previa al tamaño final con el método elegido
  (`Api.vista_previa`: clásico ~1 s, IA ~2-4 s, IA de video ~1 min). Debajo, la cola de videos.
- Puente (`web/puente.py`): los métodos de `Api` corren en hilos de pywebview y devuelven JSON.
  Los trabajos largos (`empezar(clase, datos)`) van en un hilo propio y avisan a la página con
  `evaluate_js("window.__recuperador(evento)")`: `progreso`, `resultado`, `elemento`, `fin`,
  `cancelado`, `fallo`, `soltar`. Un solo trabajo pesado a la vez (revisar archivos sí puede ir en
  paralelo). Al cerrar la ventana se cancela lo que esté en curso.
- Galería de Recuperar (`secciones/Galeria.tsx`): filtros, miniaturas de video bajo demanda
  (IntersectionObserver → `Api.miniatura`), vista grande con flechas; «Mejorar…» manda las rutas
  con el evento `recuperador:mejorar` (lo escucha Mejorar) y cambia a `#mejorar`.
- Trabajos largos: `energia.sin_suspender()` en el hilo del trabajo (no para «revisar»); al terminar
  (`fin` o `fallo`, >30 s, ventana sin foco) `aviso_windows.al_terminar` avisa.
- Archivos soltados desde el Explorador: `webview.dom` (`pywebviewFullPath`), porque el
  navegador no da rutas completas. Ajustes recordados en `%APPDATA%\Recuperador\ajustes.json`.
- `npm --prefix interfaz run dev` abre la interfaz en el navegador con una API simulada (sin
  Python); `RECUPERADOR_DEV=1 python app.py` la abre en la ventana con la API real.
