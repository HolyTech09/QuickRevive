# QuickRevive

**Español** · [English](README.en.md)

(Antes se llamaba «Recuperador».)

Programa de escritorio para Windows que rescata fotos y videos de una tarjeta dañada,
repara archivos que no abren, los cambia de formato y mejora videos viejos (hasta 4K). Todo se hace en tu computadora:
no sube ni descarga nada.

![QuickRevive: sección Mejorar con el visor antes/después](docs/captura_mejorar_web.png)

## Documentación

Cómo funciona cada parte y cómo se probó: **[docs/articulos](docs/articulos/README.md)**.

| # | Artículo |
|---|---|
| 0 | [Estado del arte: 27 proyectos parecidos](docs/articulos/_investigacion_estado_del_arte.md) |
| 1 | [Recuperación de tarjetas](docs/articulos/01_recuperacion_de_tarjetas.md) |
| 2 | [Reparación de JPEG](docs/articulos/02_reparacion_de_jpeg.md) |
| 3 | [MP4/MOV sin «moov» y sin referencia](docs/articulos/03_mp4_sin_moov_sin_referencia.md) |
| 4 | [Mejora de video y foto](docs/articulos/04_mejora_de_video_y_foto.md) |
| 5 | [Agudos para sonido de 8 kHz](docs/articulos/05_extension_de_banda_de_audio.md) |
| 6 | [Ingeniería de la aplicación](docs/articulos/06_ingenieria_de_la_aplicacion.md) |
| 7 | [Reunir fotos en trozos](docs/articulos/07_agenda_optimizacion_gurobi.md) |
| 8 | [Fotos en trozos sin marcas](docs/articulos/08_reensamblado_sin_marcas.md) |

El diseño general está en [docs/DISENO.md](docs/DISENO.md).

## Cómo abrirlo

**Con el instalador:** `build\QuickRevive-1.0.0-instalador.exe` lo instala con su acceso
directo; no hace falta Python. Usa Microsoft Edge WebView2, que ya viene con Windows 10 y 11.

**Desde esta carpeta:**
1. Instala lo necesario una sola vez: `python -m pip install -r requirements.txt`
   (los modelos de inteligencia artificial ya vienen en `modelos/`).
2. Doble clic en `Recuperador.bat` (o `python app.py`).

El programa instalado se abre **siempre como administrador** (Windows lo pregunta al abrirlo),
porque leer una tarjeta conectada lo necesita. Por eso Windows no deja arrastrar archivos desde
el Explorador a su ventana: usa el botón «Agregar archivos…».
Desde esta carpeta (`Recuperador.bat`), para leer una tarjeta hay que abrirlo como administrador
a mano (clic derecho → «Ejecutar como administrador»); para una copia `.img`, reparar o
convertir no hace falta.

## Qué hace cada sección

Las cuatro secciones se eligen en la barra de la izquierda. En cada una: lo que trabajas
al centro, los ajustes a la derecha (con el botón principal abajo) y el avance en la franja
inferior. Se pueden arrastrar archivos y carpetas desde el Explorador.

**Recuperar tarjeta.** Eliges la tarjeta (o una copia `.img`) y una carpeta de tu
computadora. Primero copia la tarjeta entera a un archivo `imagen_disco.img` y después
busca las fotos y videos dentro de esa copia guiándose por su contenido, aunque el
índice de la tarjeta esté destrozado. Necesitas libre al menos el tamaño de la tarjeta
(mejor el doble). El disco donde está Windows nunca se ofrece. Si no hay ninguna tarjeta
conectada no se elige nada por ti: los discos fijos internos aparecen al final de la
lista, rotulados como tales, y antes de copiar uno el programa te pregunta y te dice
cuánto ocupará la copia.
Lo que va apareciendo se ve en una galería con miniaturas (también de los videos), que se
filtra por fotos, videos o incompletos. Doble clic abre la vista grande (flechas para pasar),
con «Abrir», «Mostrar en la carpeta» y «Mejorar…», que lo manda a la sección Mejorar.

**Reparar archivos.** Arrastras fotos o videos dañados (o carpetas). Cada uno se revisa
y se dice qué le pasa; al pulsar Reparar se guarda una copia arreglada en otra carpeta.
Los que ya están sanos no se tocan. El «archivo sano de la misma cámara» es opcional y
sirve cuando al archivo dañado le falta la parte que dice cómo leerlo. A un video MP4/MOV
que la cámara o el celular no terminó de guardar se le puede dar uno sano de la misma
cámara (sale exacto y con sonido); sin él, el programa deduce cómo está grabado a partir de
los propios cuadros. En los videos de cámara de
fotos (AVI) se cuentan los cuadros dañados uno por uno; al reparar, cada cuadro dañado
se cambia por el anterior y el resultado se vuelve a medir.

**Convertir.** Pasa fotos a JPG, PNG, TIFF, WEBP o BMP, y videos a MP4, MKV, AVI o MOV.
Decide si es foto o video mirando el contenido, no el nombre.

**Mejorar.** Para videos y fotos viejos (cámaras de fotos, videocámaras, celulares antiguos,
fotos escaneadas). Eliges
el tamaño final (igual, 1080p o 4K, sin deformar la imagen ni achicar nunca), cómo agrandar y
qué limpiar. El visor del centro muestra un cuadro antes y después, ya al tamaño final y con el
método elegido: arrastra la cortina para comparar, haz doble clic para verlo al 100 % y elige
el momento del video en la línea de tiempo. Con «Inicio» y «Fin» (o las teclas I y O) se
marca un tramo: solo ese pedazo se mejora, y el archivo se llama, por ejemplo,
`video_mejorado_0m04-0m12.mp4`. Con la IA de video eso ahorra horas.
- *Clásico (rápido)*: quita el entrelazado (las rayas de las videocámaras), el ruido y el
  grano, agranda con un filtro de calidad y devuelve la nitidez. No inventa detalle.
- *Con IA*: una red neuronal (Real-ESRGAN) reconstruye los bordes; como sola alisa la
  textura fina (tela, piel, pelo), se le devuelve el detalle fino del agrandado clásico.
  Todo (red, textura y conversiones) corre en la tarjeta gráfica: un video de 640×480 a 4K
  tarda unas 9 veces su duración con una GTX 1650 (un minuto de video ≈ 9 min); solo con el
  procesador, varias veces más.
- *IA de video (lenta)*: otra red (RealBasicVSR) que, en vez de mirar cada cuadro solo, junta
  lo que se ve en los cuadros vecinos: recupera rasgos que en un cuadro suelto están borrosos
  (letreros, caras que se mueven poco). Tarda unas 100 veces la duración del video con una GTX 1650 (un minuto ≈ hora y media larga); conviene para clips cortos e importantes.
- *Limpiar sonido*: quita siseo, chasquidos y zumbido, e iguala el volumen. Si la cámara grabó
  el sonido con poca calidad (8 a 16 kHz, apagado como de teléfono), además le devuelve agudos
  aproximados: se calculan copiando hacia arriba lo más agudo que sí se grabó, con la forma de
  cada instante (las «s» y el ambiente suenan, las vocales no se vuelven chillonas). No son los
  agudos originales, que no se grabaron, y así se dice. En `reparado/ejemplo_mejorar/` está
  `comparacion_agudos_nikon.wav`: 15 s de una cámara Nikon sin y luego con agudos.

El resultado sale en MP4 (H.264, colores de alta definición) con el sonido en AAC a 48 kHz.
Si hay tarjeta gráfica NVIDIA, AMD o Intel se usa para comprimir, que en 4K es mucho más rápido.
Las fotos salen en JPG de alta calidad con los datos de la cámara (o PNG si el original era
PNG, TIFF o BMP), giradas como se ven; con «IA de video» una foto usa la IA de imagen.

Mientras hay un trabajo en curso Windows no suspende el equipo (la pantalla sí se puede apagar).
Si un trabajo de más de 30 segundos termina con la ventana en segundo plano, Windows muestra un
aviso y el botón de la barra de tareas parpadea.

En las tres, cada resultado dice **Completo** (entero y comprobado abriéndolo),
**Parcial** (se salvó una parte) o **No se pudo** (no se salvó nada, con el motivo). La
columna «Tipo» dice si es foto o video (el formato aparece al dejar el ratón encima).
Mientras trabaja se ve el avance y, cuando ya se puede calcular, cuánto falta más o menos.

## Reglas que cumple siempre

- La tarjeta y los archivos originales solo se leen; nunca se modifican.
- Nunca sobrescribe: si el nombre ya existe, guarda con `_1`, `_2`…
- No dice «Completo» sin haber abierto y comprobado el resultado. Un video reparado al que
  solo hubo que cambiarle unos pocos cuadros sale completo, y se dice cuántos fueron.

## Qué puede recuperar

- Fotos JPG, PNG, GIF, BMP, TIFF, WEBP, HEIC y RAW de cámara (NEF, CR2, CR3, ARW, DNG).
- Videos AVI, MP4, MOV, 3GP, MKV, WEBM, MTS/TS y sonido WAV y M4A.
- Tarjetas con formato FAT12/16/32 o exFAT, o sin formato reconocible.
- Tarjetas con el índice corrupto cuando los datos siguen ahí (caso real con que se
  probó: tarjeta Nikon de 3.9 GB, 116 fotos y 7 videos recuperados).
- Fotos cortadas (salva la parte que queda), con basura delante o con el inicio roto.
- Videos AVI cortados o sin índice.
- MP4/MOV que la cámara o el celular no terminó de guardar (le falta el final, también si
  además se cortó a medias). Con otro video sano de la misma cámara sale exacto y con
  sonido. Sin él, si el video es H.264 (lo normal en celulares y cámaras), el programa
  deduce cómo está grabado (tamaño de imagen y ajustes de compresión) probando contra los
  propios cuadros: el brillo de la imagen sale idéntico al original, a una velocidad
  supuesta de 30 cuadros por segundo y, con algunos codificadores, con un ligero tinte en el
  color (se avisa). El sonido también se rescata si es AAC (lo normal): se deduce si es mono o
  estéreo y su frecuencia; si se oyera más agudo o más grave, con un video sano de referencia
  sale exacto. Por eso siempre sale como «Parcial».

## Qué NO puede recuperar

- Datos que ya se sobrescribieron (por ejemplo, si se siguió grabando en la tarjeta
  después de borrar) ni tarjetas que Windows ya no detecta o con daño físico.
- Archivos partidos en trozos separados cuando además el índice está roto: salen
  parciales o no salen. La excepción son las fotos JPG, que se intentan reunir por su
  contenido. Si la cámara pone marcas de reinicio, la foto reunida y comprobada sale como
  completa. Sin ellas se reúne trozo a trozo, pero sale como «Parcial» con un aviso: dos
  fotos seguidas de la misma escena se pueden confundir y no hay forma de confirmarlo. Con
  muchos trozos, o con trozos muy lejos unos de otros en la tarjeta, puede quedar a medias.
- Daños dentro de una foto JPG que sigue teniendo forma de JPG válido: puede salir completa
  con una franja mala. Lo mismo pasa, rara vez, en una tarjeta formateada si tras el inicio de
  una foto venía un trozo de otra de la misma cámara: puede salir completa y mezclada (5 de 720
  en las pruebas). En videos largos solo se comprueban el principio y el final al
  recuperar de tarjeta.
- Los RAW no se revelan: se copian tal cual o se rescata su vista previa. HEIC, AVIF y
  CR3 se recuperan de la tarjeta, pero no se pueden reparar ni convertir.
- MP4/MOV sin su parte final y sin un video de referencia cuando están grabados en H.265
  (HEVC, el de los iPhone y muchos celulares recientes en «alta eficiencia») o cuando la
  cámara usa matrices de cuantización propias. Sin referencia tampoco se sabe la velocidad
  exacta, y el sonido solo se rescata si es AAC (el de casi todas las cámaras y celulares).
- Particiones NTFS o de Linux: se buscan archivos por contenido, sin nombres.
- Documentos, música MP3 u otros tipos que no sean foto o video.

## Hacer el instalador

1. `npm --prefix interfaz install` (una vez) y `npm --prefix interfaz run build`: compila la
   interfaz en `recuperador/web/estatico`.
2. `python -m PyInstaller --noconfirm --distpath build/dist --workpath build/obra empaquetado/Recuperador.spec`:
   deja el programa en `build/dist/QuickRevive/` (`QuickRevive.exe` y lo que necesita).
3. Con Inno Setup 6 (instalado en `%LOCALAPPDATA%\Programs\Inno Setup 6`):
   `& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" empaquetado\instalador.iss`
   deja `build\QuickRevive-1.0.0-instalador.exe` (~92 MB; instala solo para tu usuario, sin pedir
   permisos, con acceso en el menú Inicio y, si quieres, en el escritorio; se desinstala desde Windows).

Para comprobar un ejecutable sin abrir la ventana: `QuickRevive.exe --autoprueba informe.json [video]`
escribe si encontró ffmpeg, los modelos, la tarjeta gráfica y la interfaz (y, con un video, hace una
vista previa con IA).

Para trabajar en la interfaz: `npm --prefix interfaz run dev` la abre en el navegador con datos
de ejemplo (sin Python), y `RECUPERADOR_DEV=1` + `python app.py` la abre en la ventana real.

## Pruebas

`python -m pytest tests -q` (la prueba contra `imagen\sd_nikon.img` se salta si ese
archivo no existe). El diseño está en `docs/DISENO.md`.

Captura de la ventana: `docs/captura_mejorar_web.png` (Mejorar, con el visor antes/después). Todas las imágenes del repositorio salen de videos sintéticos (un fractal con ruido), nunca de fotos de personas.

## Créditos de terceros

- **Real-ESRGAN** (`modelos/realesr-general-x4v3*.onnx`): Xintao Wang et al., licencia BSD-3-Clause,
  <https://github.com/xinntao/Real-ESRGAN>. Convertido a ONNX con `herramientas/`.
- **RealBasicVSR** (`modelos/realbasicvsr/*.onnx`): Kelvin C.K. Chan et al., licencia Apache-2.0,
  <https://github.com/ckkelvinchan/RealBasicVSR>. Partido en 5 grafos ONNX con `herramientas/convertir_realbasicvsr.py`.
- **FFmpeg** (vía `imageio-ffmpeg`): no se incluye en este repositorio; el instalador lleva el binario de
  ese paquete, con su licencia (LGPL/GPL según la compilación).
- **pywebview**, **ONNX Runtime (DirectML)**, **React** y **Vite**: ver sus licencias en `requirements.txt` y
  `interfaz/package.json`.

## Licencia

El código de QuickRevive se publica con licencia [MIT](LICENSE). Los modelos incluidos conservan sus licencias originales (ver «Créditos de terceros»).
