# Investigación: proyectos open source parecidos a QuickRevive

**Español** · [English](../en/00_state_of_the_art.md)

Fecha: 2026-12-03. Datos de estrellas, lenguaje, licencia y última actividad (`pushed_at`) sacados de la API pública de GitHub (`api.github.com/repos/...`, sin autenticar) cuando fue posible. Los demás datos vienen de los README o páginas oficiales. No se descargó ni ejecutó código de ningún repositorio y no se envió ningún dato del usuario.

Cómo leer las licencias si quisiéramos **copiar código** dentro de QuickRevive:
- **MIT, BSD o Apache-2.0**: se puede copiar conservando el aviso de copyright.
- **GPL-2.0 o GPL-3.0**: si se copia código, QuickRevive entero tendría que publicarse como GPL. Llamar a un ejecutable aparte suele ser aceptable, pero hay que distribuirlo con su licencia.
- **AGPL-3.0**: igual que GPL, y además obliga si se ofrece por red. Mejor no copiar código.
- **Leer el código para entender la técnica y reimplementarla desde cero** no copia código, así que no hay problema con ninguna de estas licencias.

---

## 0. Punto de partida: davichos2/API-ReescaladoMejora

- **URL:** https://github.com/davichos2/API-ReescaladoMejora
- **Datos:** 0 estrellas, Python, sin licencia declarada, último push 2025-11-24.
- **Qué hace:** prototipo de tesina. Es una API FastAPI que recibe un video y devuelve uno mejorado: reescalado con Real-ESRGAN (por ejemplo, de 720p a 1080p), reducción de ruido y ajuste automático de contraste. Usa PyTorch, OpenCV y FFmpeg.
- **Lo que se ve en el repositorio:** `main.py`, `models.py`, `utils.py`, una carpeta `RealESRGAN/`, scripts de prueba (`Comparativa-Pruebas.py`, `ParametrosCompresion-Pruebas.py`, `test_compression.py`), un cuaderno `op.ipynb` y frames extraídos de muestra.
- **Ideas a robar:**
  1. **Banco de pruebas comparativo** (`Comparativa-Pruebas.py`, `ParametrosCompresion-Pruebas.py`): un script que corra QuickRevive sobre un conjunto fijo de videos y fotos dañados y calcule métricas (PSNR/SSIM contra el original, o NIQE/BRISQUE sin referencia), además de tamaño y tiempo. Sirve para que cada cambio se mida y no se juzgue "a ojo".
  2. **Barrido de parámetros de compresión de salida** (CRF y preset contra calidad y tamaño) para elegir automáticamente el CRF del video final mejorado. Hoy el reescalado x4 puede inflar mucho el archivo.
  3. **Separar el motor (API) de la interfaz.** Exponer el motor de QuickRevive como módulo o CLI facilita las pruebas automáticas y el procesamiento por lotes. Sin red: solo CLI o proceso local.
- **Red flags:** sin licencia, así que legalmente no se puede copiar nada. Es un prototipo con PyTorch, que es pesado comparado con nuestro ONNX/DirectML. Sin actividad desde 2025-11.

---

## 1. Recuperación y copia de discos

### 1.1 GNU ddrescue
- **URL:** https://www.gnu.org/software/ddrescue/ (no está en GitHub)
- **Datos:** C++, GPL-3.0+, versión 1.30 del 1 de enero de 2026 (según el manual). Activo.
- **Qué hace:** copia de rescate de discos con mapfile reanudable. Fases: **copying** (hasta 4 pasadas en bloques grandes; las 2 primeras alternan de sentido y saltan zonas con error o lentas), **trimming** (relee sector a sector los bordes de los bloques fallidos), **sweeping**, **scraping** (sector a sector lo que falta) y **retrying** (`-r N`). Estados del mapfile: `?` no intentado, `*` no recortado, `/` no raspado, `-` malo, `+` terminado.
- **Ideas a robar:**
  1. **Salto exponencial** (`-K`): tras un error o una lectura lenta se salta una distancia que se duplica en cada fallo, hasta el 1 % del disco, y vuelve al valor inicial al encontrar datos buenos. Si QuickRevive salta una cantidad fija, esta es una mejora directa en SD con zonas grandes dañadas.
  2. **Umbral de lectura lenta** (`--min-read-rate`): una SD que se está muriendo suele ponerse lenta antes de fallar. Tratar "lento" igual que "error" en la primera pasada evita estresar la zona mala y saca primero lo fácil.
  3. **Dominio por mapfile** (`--domain-mapfile`) y **fill mode**: rescatar primero solo las zonas útiles (FAT, directorios y clusters de los archivos que el usuario marcó) y después el resto. El fill mode rellena los sectores malos de la imagen con un patrón reconocible (por ejemplo, "BAD SECTOR") para que el carving y la reparación sepan qué bytes son falsos. Es muy útil para reparar JPEG y AVI, porque permite reconstruir alrededor del hueco en lugar de decodificar basura.
  4. **ddrescuelog**: combinar mapfiles con AND/OR de varios intentos o lectores distintos (dos lectores de SD). Sirve como modo "fusionar intentos".
- **Red flags:** GPL-3.0. Reimplementar el algoritmo es trivial y está bien documentado, así que no hace falta copiar código.

### 1.2 TestDisk / PhotoRec (cgsecurity)
- **URL:** https://github.com/cgsecurity/testdisk · https://www.cgsecurity.org/wiki/PhotoRec
- **Datos:** 2.712 estrellas, C, GPL-2.0 (o posterior), último push 2026-11-15. Muy activo.
- **Qué hace:** TestDisk repara tablas de particiones y sectores de arranque. PhotoRec hace carving de más de 480 extensiones (unas 300 familias) ignorando el sistema de archivos.
- **Técnicas clave:**
  - Saca el **tamaño de bloque o cluster** del sector de arranque FAT/NTFS o del superbloque ext. Si están dañados, lo **deduce de las posiciones de los primeros ~10 archivos encontrados** (el máximo común divisor de sus offsets) y desde ahí busca firmas solo en inicios de cluster. Es más rápido y da menos falsos positivos.
  - Si aparece una firma nueva mientras guarda un archivo, cierra el actual (verificando su consistencia) y empieza el nuevo.
  - **Segunda pasada:** al terminar un archivo, revisa bloques anteriores en busca de firmas que se saltaron por ser demasiado pequeñas.
  - Si la cabecera declara el tamaño (por ejemplo, el campo RIFF de AVI o la suma de los átomos MP4), trunca a ese tamaño. Si el archivo recuperado es más pequeño que lo declarado, lo descarta (salvo con "keep corrupted files").
- **Ideas a robar:**
  1. **Inferencia del tamaño de cluster por máximo común divisor** cuando el sector de arranque FAT/exFAT está dañado, para buscar firmas solo en límites de cluster.
  2. **Validadores por formato (`file_check`)**: cada formato tiene una función que decide dónde termina realmente el archivo. En JPEG, decodificar hasta el primer error y cortar ahí. En MP4, recorrer los átomos. Además, "conservar archivos corruptos" como opción visible.
  3. **Bloques ya usados**: marcar qué clusters ya pertenecen a un archivo válido (por FAT o por carving) para no volver a usarlos. Es la base de la reasignación de fragmentos (ver Gurobi más abajo).
  4. **UX**: elegir familias de archivos a recuperar (solo foto/video) para reducir falsos positivos y tiempo, y separar "espacio libre" de "todo el disco".
- **Red flags:** GPL-2.0, no copiar código. Leer la técnica sí está bien.

### 1.3 foremost
- **URL:** https://github.com/korczis/foremost (espejo; el original es de la Fuerza Aérea de EE. UU.)
- **Datos:** 383 estrellas, C, sin licencia declarada en GitHub (el original se considera de dominio público por ser obra del gobierno de EE. UU.; verificar). Último push 2023-05-26. Prácticamente abandonado.
- **Qué hace:** carving por cabecera y pie, más extractores "integrados" que leen las estructuras internas del formato.
- **Ideas a robar:**
  1. **Archivo de configuración de firmas editable por el usuario** con extensión, sensibilidad a mayúsculas, tamaño máximo, cabecera, pie opcional, comodín `?` y modos `FORWARD`/`REVERSE`/`NEXT` (por ejemplo, `NEXT` para formatos sin pie: corta en la siguiente cabecera). En QuickRevive serviría para que un usuario avanzado añada el formato de su cámara sin recompilar.
  2. **audit.txt**: un registro por archivo recuperado con offset, tamaño y método. Es útil para el soporte y para la "explicabilidad" en la interfaz.
- **Red flags:** abandonado.

### 1.4 Scalpel
- **URL:** https://github.com/sleuthkit/scalpel
- **Datos:** 694 estrellas, Shell/C, Apache-2.0 desde 2013 (el repositorio no la declara en la API, pero incluye `LICENSE-2.0.txt`). Último push 2024-03-27. El propio README dice que "no se mantiene activamente".
- **Qué hace:** carving rápido por cabecera y pie (cadenas fijas o expresiones regulares), con tamaños mínimos, multihilo, E/S asíncrona y una versión GPU.
- **Ideas a robar:**
  1. **Solapar E/S y búsqueda**: un hilo lee bloques grandes del disco o la imagen mientras otro busca firmas, con un buffer doble. En Python se puede hacer con un hilo lector más `mmap` y búsqueda de firmas vectorizada (con `bytes.find` o numpy sobre un patrón de varias firmas).
  2. **Preview carving**: primero solo indexar ("aquí hay un JPEG de ~3 MB en el offset X") y mostrar miniaturas al usuario, y extraer después solo lo que elija. Ahorra disco y tiempo.
  3. **Tamaño mínimo por formato** para descartar falsos positivos (por ejemplo, JPEG de menos de 2 KB que no sean miniaturas).
- **Red flags:** sin mantenimiento. La licencia Apache-2.0 permite copiar.

### 1.5 parsingdata/jpeg-fragments (detección determinista de puntos de fragmentación JPEG)
- **URL:** https://github.com/parsingdata/jpeg-fragments
- **Datos:** 5 estrellas, Java, Apache-2.0, último push 2024-03-25.
- **Paper:** van der Meer, van den Bos, Jonker y Dassen, "Problem solved: A reliable, deterministic method for JPEG fragmentation point detection", FSI: Digital Investigation 48 (2024), DFRWS EU 2024, Best Paper Award. DOI 10.1016/j.fsidi.2023.301687.
- **Qué hace:** valida datos JPEG por **errores en la búsqueda de la tabla Huffman** y por reglas de sintaxis (coeficientes fuera de rango, marcadores RST fuera de secuencia, etc.) para detectar con exactitud el **byte en el que termina el fragmento correcto**. Viene con más de 4.000 archivos de prueba que cubren baseline, progresivo, escala de grises, submuestreo y RST.
- **Ideas a robar:**
  1. **Validador JPEG estricto byte a byte** para decidir dónde se rompe el archivo, en lugar de decodificar con Pillow y mirar si "se ve bien". Es la pieza que necesita la reasignación de fragmentos.
  2. **Su conjunto de pruebas** como inspiración para el nuestro: variantes de JPEG (progresivo, RST, 4:2:0 contra 4:4:4) que la reparación de cabeceras debe soportar.
  3. **Marcadores RST como puntos de resincronización**: si un JPEG de cámara usa intervalos de reinicio, después de un hueco se puede reanudar en el siguiente `FFD0–FFD7` y solo se pierde la franja afectada.
- **Red flags:** Java (solo como referencia). Apache-2.0, así que portar es legal. Pocas estrellas, pero el respaldo académico es fuerte.

### 1.6 Línea de investigación Pal y Memon (reensamblado de fragmentos como grafo)
- **No es un repositorio**, son papers y patentes (Memon y Pal, IEEE TIP 2006; Pal, Sencar y Memon, DFRWS 2008, "Detecting file fragmentation point using sequential hypothesis testing"; Sencar y Memon, DFRWS 2009, "Identification and recovery of JPEG files with missing fragments"). A esto se suma el **bifragment gap carving** de Garfinkel (DFRWS 2007).
- **Ideas:**
  - Reensamblar es encontrar **k caminos disjuntos en vértices** (uno por cabecera) en un grafo completo con pesos que miden "qué tan bien encaja el fragmento j después del i". Las variantes "greedy unique path" y "parallel unique path" son heurísticas.
  - **Bifragment gap carving**: si un archivo tiene cabecera y pie pero no valida, probar todos los huecos `(inicio, longitud)` entre ellos hasta que valide. En las SD es el caso típico: un archivo partido en dos por un cluster ocupado.
  - Sencar y Memon: un fragmento **sin cabecera** se puede asociar a una cabecera candidata probando qué tablas Huffman lo decodifican sin errores. QuickRevive ya deduce DQT/DHT, así que esto lo extiende a "¿de cuál de las N fotos de esta tarjeta es este trozo?".
- **Red flags:** algunas patentes (US7941464, US7895237, US7756899) cubren variantes del reensamblado. Probablemente ya expiraron o están por expirar (se presentaron hacia 2006–2008), pero conviene verificarlo antes de comercializar.

### 1.7 dvrescue (mipops)
- **URL:** https://github.com/mipops/dvrescue
- **Datos:** 142 estrellas, C++, BSD-3-Clause, último push 2026-11-30. Muy activo.
- **Qué hace:** migración de cintas DV para archivistas.
- **Ideas a robar:**
  1. **dvmerge**: con **varias capturas o lecturas** del mismo material dañado, elige para cada cuadro la versión con menos errores. Llevado a QuickRevive: si el usuario lee la SD dos veces (o con dos lectores), o si hay dos copias del mismo video (carving más FAT), fusionar cuadro a cuadro o sector a sector quedándose con el mejor.
  2. **Informe de errores por cuadro con visualización**: un mapa de color de qué cuadros o regiones están dañados. En la interfaz de QuickRevive sería una "línea de tiempo de daño" del video reparado, que hoy no tenemos.
  3. **Esquema XML (XSD) del informe**: un informe de reparación estructurado y verificable.
- **Red flags:** ninguna (BSD).

---

## 2. Reparación de video (MP4/MOV sin moov, H.264)

### 2.1 untrunc (anthwlock), versión mejorada
- **URL:** https://github.com/anthwlock/untrunc
- **Datos:** 3.572 estrellas, C++, GPL-2.0, último push 2026-12-02. Muy activo.
- **Qué hace:** restaura MP4/MOV truncados usando un **video de referencia sano** de la misma cámara. Usa los decodificadores de libav/FFmpeg para comprobar si un paquete que empieza en un offset dado es válido y así predecir los límites de las muestras dentro del `mdat`.
- **Mejoras frente a ponchio** (según el README): más de 10 veces más rápido, poco uso de memoria, archivos de más de 2 GB, maneja longitudes de átomo inválidas, **puede saltar bytes desconocidos**, puede **estirar o encoger el video para igualar la duración del audio**, soporta pistas de ancho fijo (twos/sowt PCM), GoPro y Sony XAVC, y **recupera HEVC de Canon usando los índices `repi` incrustados**. Tiene una GUI opcional con libui en las compilaciones de Windows.
- **Ideas a robar:**
  1. **Saltar bytes desconocidos**: cuando ningún códec reconoce el siguiente bloque, avanzar por pasos y seguir en vez de abortar. Es clave para tarjetas con clusters ajenos en medio del `mdat` (fragmentación).
  2. **Estirar el video para igualar el audio**: si se pierden cuadros, recalcular `stts` para que la duración del video coincida con la del audio y no haya desincronía.
  3. **Índices de muestras incrustados por el fabricante** (Canon `repi`, y también hay estructuras similares en GoPro y DJI): si existen, usarlos antes que la heurística. Conviene una tabla de "firmas de fabricante", con detección por `ftyp` y `udta`.
  4. **Modo análisis** (en las ayudas de untrunc hay opciones para analizar o volcar la estructura del archivo de referencia): mostrar al usuario qué aprendió de la referencia (códecs, tamaños típicos de muestra, patrón de intercalado audio/video).
- **Red flags:** GPL-2.0, no copiar código. El README advierte de comportamiento indefinido con FFmpeg posterior a 9.1, por cambios en la estructura interna `FFCodec`. Dependen de estructuras internas de FFmpeg, algo que nosotros no queremos.

### 2.2 untrunc (ponchio), original
- **URL:** https://github.com/ponchio/untrunc
- **Datos:** 1.960 estrellas, C++, GPL-2.0, último push 2024-05-23. Poco activo.
- **Qué hace:** igual que el anterior: necesita "otro video que no esté roto" y soporta mp4, m4v, mov y 3gp.
- **Ideas a robar:** ya están cubiertas por el fork de anthwlock. Sirve como referencia más simple del algoritmo.
- **Red flags:** GPL-2.0, mantenimiento bajo.

### 2.3 mp4fixer (bookkojot)
- **URL:** https://github.com/bookkojot/mp4fixer (y el fork luxora/mp4fixer, 0 estrellas, último push 2019)
- **Datos:** 426 estrellas, Perl más C, GPL-3.0, último push 2022-11-16.
- **Qué hace:** recupera mp4, mov y 3gp con H.264 a partir de un clip de referencia de 10 a 20 segundos del mismo dispositivo. Vuelca los NAL de la referencia a `*-nals.txt` y **aprende estadísticas** (`*-nals-stat.txt`: tipos y tamaños de NAL). Separa el video en `.h264` y el resto en `*-out-audio.raw`. Para AAC usa `aacfixer` (con faad2) y **fuerza bruta** sobre los bloques de audio. Si el audio era PCM o MP3, basta con renombrar o convertir.
- **Ideas a robar:**
  1. **Modelo estadístico de NAL**: distribución de tamaños y de la secuencia de tipos (por ejemplo, IDR cada N, P en medio) aprendida del propio archivo o de la referencia, para puntuar segmentaciones candidatas. Así se decide qué es video y qué es audio en zonas ambiguas.
  2. **"Lo que no es video es audio"**: tras segmentar los NAL, todo lo que queda entre ellos se trata como bloques de audio, y después se busca dónde empieza cada frame AAC. QuickRevive ya deduce canales y frecuencia; esta idea le da un candidato natural para los límites.
  3. **Salidas intermedias crudas** (`.h264`, `.aac`, `.wav`) además del MP4 final: cuando el remux falla, el usuario aún puede llevarse algo.
- **Red flags:** GPL-3.0, Perl, sin actividad desde 2022.

### 2.4 djifix (Live Networks / live555)
- **URL:** https://djifix.live555.com/ (código: `djifix.c`; no está en GitHub)
- **Datos:** C, **GPL-3.0 o posterior**, versión 2026-11-10. Activo.
- **Qué hace:** repara videos corruptos de drones DJI **sin referencia**. Contiene **tablas de SPS/PPS (y VPS para H.265) incrustadas por modelo, resolución y fps** (por ejemplo, `SPS_1080p30_default`). Pregunta al usuario el formato en un menú, antepone el SPS/PPS adecuado, recorre el `mdat` leyendo longitudes NAL de 4 bytes, las convierte a start codes Annex B (`00 00 00 01`) y, si una longitud es absurda, **resincroniza buscando byte a byte un patrón plausible**. Escribe un `.h264` crudo que luego se remuxea con ffmpeg.
- **Ideas a robar:**
  1. **Biblioteca de "parámetros conocidos por cámara"**: además de deducir el SPS/PPS de los cuadros (lo que QuickRevive ya hace), tener un catálogo de SPS/PPS reales de cámaras comunes (GoPro, DJI, móviles Android y iPhone, dashcams) para probar primero contra el catálogo y deducir solo si nada encaja. Cada video reparado con éxito (o cada referencia sana) puede **añadir su SPS/PPS al catálogo local**, sin red.
  2. **Preguntar al usuario solo cuando hay ambigüedad**: un menú del tipo "¿con qué resolución y fps grabaste?" cuando la deducción deja 2 o 3 candidatos. Es una UX simple y efectiva.
  3. **Resincronización tras una longitud NAL inválida**: buscar el siguiente prefijo de longitud plausible (los bytes altos en 0 y el tipo de NAL válido en el byte 5).
- **Red flags:** GPL-3.0. Los SPS/PPS en sí son datos de cámara, no código; extraerlos de nuestros propios videos de prueba no tiene problema de licencia.

### 2.5 haiyanglx/mp4-recovery-untrack-with-no-moov
- **URL:** https://github.com/haiyanglx/mp4-recovery-untrack-with-no-moov
- **Datos:** 13 estrellas, C++, sin licencia, último push 2018-05-29. Abandonado.
- **Qué hace:** port de untrunc para Android que quita la dependencia de libav. Copia la configuración básica de un MP4 de referencia y saca el resto del propio flujo.
- **Idea a robar:** demuestra que **se puede prescindir de libav para segmentar H.264** (parseo propio de NAL), que es lo que conviene en Python puro con ffmpeg como ejecutable externo.
- **Red flags:** sin licencia y abandonado.

### 2.6 recover_mp4 (Dmitry Vasilyev), referencia no open source
- **URL:** https://www.videohelp.com/software/recover-mp4-to-h264
- **Datos:** freeware de código cerrado (no está en GitHub; no se pudo verificar la versión porque la página tiene un control anti-bots).
- **Qué hace:** analiza un archivo de referencia y extrae `.h264`/`.hevc` y el audio por separado para remuxear con `ffmpeg -bsf:a aac_adtstoasc -c copy`. Según guías de terceros, tiene una opción (`--nohdr`) que intenta **extraer SPS/PPS del propio flujo** sin referencia.
- **Idea a robar:** el **flujo en dos pasos** (extraer flujos elementales y remuxear con ffmpeg) como ruta de respaldo robusta. La UX de "analiza primero la referencia y guarda el perfil, luego aplícalo a N archivos" sirve para reparar por lotes todos los videos de la misma tarjeta.
- **Red flags:** cerrado; solo referencia conceptual.

---

## 3. Reparación de JPEG

### 3.1 KeeeX/jpegfix
- **URL:** https://github.com/KeeeX/jpegfix
- **Datos:** 16 estrellas, TypeScript, MIT, último push 2023-11-15.
- **Qué hace:** busca los bloques esenciales del JPEG y arma una salida viable. Maneja el inicio faltante y el final faltante, descarta EXIF/JFIF y otros campos. **Primero localiza la miniatura embebida para excluir esa zona al buscar el scan principal** y, si el principal no se puede recuperar, **devuelve la miniatura**.
- **Ideas a robar:**
  1. **Excluir la miniatura EXIF al buscar el scan principal.** Es un error típico: el `FFD8…FFD9` de la miniatura engaña al carving y a la reparación.
  2. **Miniatura como respaldo**: si la foto principal es irrecuperable, ofrecer la miniatura (normalmente 160×120) y, opcionalmente, **reescalarla con Real-ESRGAN x4**. Pasa de "nada" a "algo" con lo que QuickRevive ya tiene.
- **Red flags:** MIT, se puede copiar. Pocas estrellas, sin actividad desde 2023.

### 3.2 albmac/JPEGVisualRepairTool (JVRT)
- **URL:** https://github.com/albmac/JPEGVisualRepairTool
- **Datos:** 36 estrellas, HTML/JS (un único documento HTML sin dependencias), GPL-3.0, último push 2025-09-10.
- **Qué hace:** reparación **manual a nivel de MCU**: borrar, insertar, copiar y pegar MCUs, cambiar el nivel DC de cada MCU, corrección automática de colores ("Fix colors") y desplazamiento de bloques con s+flechas para ver cuántos MCU sobran o faltan.
- **Ideas a robar:**
  1. **Corrección automática del desfase DC** tras un error de bits. Después de un hueco, los DC (que se codifican como diferencias) quedan desplazados y el resto de la imagen sale con otro color o brillo. Se puede estimar el offset DC por componente que minimiza la discontinuidad con la franja de arriba y aplicarlo.
  2. **Realineado horizontal**: si se perdieron o sobran k MCUs, el resto de la imagen queda "corrido". Hay que buscar el k que minimiza la diferencia vertical entre filas de MCU (problema 1D y barato).
  3. **Modo manual avanzado** en QuickRevive: tras la reparación automática, dejar que el usuario marque "aquí empieza la basura" y decida si recortar o desplazar.
- **Red flags:** GPL-3.0, no copiar; reimplementar la idea.

### 3.3 geomaster/jaypack
- **URL:** https://github.com/geomaster/jaypack
- **Datos:** 11 estrellas, C, MIT, último push 2014-10-27. Abandonado.
- **Qué hace:** rescata JPEG de sistemas de archivos muy corruptos.
- **Idea a robar:** poca cosa más allá de lo anterior; se menciona por completitud.

---

## 4. Mejora de imagen y video con IA

### 4.1 Real-ESRGAN (xinntao)
- **URL:** https://github.com/xinntao/Real-ESRGAN · versión portable: https://github.com/xinntao/Real-ESRGAN-ncnn-vulkan
- **Datos:** 37.877 estrellas, Python, **BSD-3-Clause**, último push 2024-08-06 (estable, poco activo). La versión ncnn-vulkan tiene 2.323 estrellas, C, licencia sin identificar en la API (es MIT en el repositorio; verificar) y último push 2024-05.
- **Qué hace:** superresolución práctica para imágenes reales. Modelos: `RealESRGAN_x4plus` (general), `RealESRGAN_x4plus_anime_6B`, `RealESRGAN_x2plus`, `realesr-animevideov3` (video de animación, ligero) y **`realesr-general-x4v3`** (pequeño y general, con **`-dn` = intensidad de reducción de ruido**). Opciones: `--tile`, `--tile_pad`, `--pre_pad`, `--outscale` (escala arbitraria con redimensionado posterior), `--fp32` (por defecto fp16) y `--face_enhance` (GFPGAN). Soporta alfa, escala de grises y 16 bits.
- **Ideas a robar:**
  1. **`realesr-general-x4v3` con control de denoise (`-dn`)**: este modelo interpola los pesos de dos variantes (con y sin denoise) para que el usuario controle con un deslizador cuánto suaviza. Con ONNX se pueden exportar ambas variantes, mezclarlas en tiempo de carga (`w = dn·w1 + (1−dn)·w2`) y ejecutarlas en DirectML. Es mucho más ligero que x4plus y responde a la queja típica de "la IA deja cara de cera".
  2. **`--outscale` arbitrario**: muchos videos de SD son 640×480; x4 da 2560×1920, que es excesivo. Inferir a x4 y bajar con Lanczos a 1080p, o usar el modelo x2 directamente.
  3. **Canal alfa y 16 bits**: procesar el alfa por separado (reescalado clásico) para no romper los PNG con transparencia en la parte de "convertir y mejorar".
  4. **Teselas con `pre_pad` y relleno por reflejo** para evitar bordes en las uniones (si QuickRevive ya usa tiles, revisar que haya solape y fundido).
- **Red flags:** BSD, sin problema. `face_enhance` (GFPGAN) añade otra red y tiene licencias de pesos mixtas.

### 4.2 RealBasicVSR (ckkelvinchan) y MMagic (open-mmlab)
- **URL:** https://github.com/ckkelvinchan/RealBasicVSR · https://github.com/open-mmlab/mmagic
- **Datos:** RealBasicVSR tiene 1.130 estrellas, Python, Apache-2.0, último push 2023-06-05 (sin mantenimiento). MMagic tiene 7.486 estrellas, Apache-2.0, último push 2024-08-06 (poco activo).
- **Qué hace:** superresolución de video del mundo real. Entrenamiento en dos fases (primero sin pérdidas perceptual ni adversarial, luego con ellas). Inferencia con `--max-seq-len` para limitar la memoria por bloque de cuadros.
- **Ideas a robar:**
  1. **Módulo de pre-limpieza (según el paper "Investigating Tradeoffs in Real-World VSR")**: antes de propagar información entre cuadros, limpia cada cuadro de forma **iterativa hasta que el cambio baja de un umbral**, para que los artefactos no se amplifiquen en la propagación. Para QuickRevive: con videos reparados (cuadros con bloques dañados), aplicar primero nuestra limpieza clásica (hqdn3d o deblock) y después RealBasicVSR reduce la propagación de artefactos.
  2. **`max_seq_len` como control de VRAM**: procesar en ventanas de N cuadros con solape y descartar los bordes de cada ventana. Si QuickRevive procesa por lotes fijos, el solape evita "saltos" de calidad entre ventanas.
  3. **Elegir la ventana según la VRAM disponible** (con DirectML se puede consultar la memoria del adaptador por DXGI).
- **Red flags:** depende de mmcv/mmedit, que son pesados y difíciles en Windows. Nosotros ya usamos ONNX, bien. Ambos proyectos están prácticamente abandonados.

### 4.3 Video2X (k4yt3x)
- **URL:** https://github.com/k4yt3x/video2x
- **Datos:** 22.983 estrellas, C++, **AGPL-3.0**, último push 2026-03-07.
- **Qué hace:** framework de superresolución e **interpolación de cuadros** para video. La v6 es una reescritura en C/C++ con un pipeline que, según el README, **no necesita espacio extra en disco** (los cuadros no se escriben como archivos intermedios). Procesadores: Real-ESRGAN, Real-CUGAN y RIFE (vía ncnn y Vulkan), y Anime4K v4 o shaders GLSL de MPV. GUI Qt6 multilenguaje. Requiere AVX2 y Vulkan.
- **Ideas a robar:**
  1. **Procesamiento en streaming sin cuadros en disco**: tubería `ffmpeg -f rawvideo` hacia stdout, inferencia ONNX y `ffmpeg -f rawvideo` desde stdin para codificar. Si QuickRevive extrae PNG a disco, esto ahorra gigas y tiempo.
  2. **Interpolación de cuadros (RIFE)**: los videos de cámaras viejas y móviles en SD suelen ser de 15 fps. RIFE tiene exportaciones a ONNX ligeras (por ejemplo, desde la versión 4.x) y además **puede rellenar cuadros perdidos en la reparación**: si untrunc o nuestra reparación AVI deja huecos de 1 o 2 cuadros, se interpolan en lugar de duplicarlos.
  3. **Shaders de "IA ligera" (Anime4K/GLSL)** como término medio entre lo clásico y Real-ESRGAN para equipos sin GPU decente.
- **Red flags:** **AGPL-3.0**, no copiar nada. Requiere Vulkan (nosotros usamos DirectML).

### 4.4 chaiNNer y spandrel (chaiNNer-org)
- **URL:** https://github.com/chaiNNer-org/chaiNNer · https://github.com/chaiNNer-org/spandrel
- **Datos:** chaiNNer tiene 6.214 estrellas, Python, **GPL-3.0**, último push 2026-11-13. spandrel tiene 319 estrellas, **MIT**, último push 2026-04-12.
- **Qué hace:** chaiNNer es una GUI de nodos para encadenar procesamiento de imagen (PyTorch, NCNN, ONNX y TensorRT; carga de imágenes por lotes y de video). spandrel **detecta automáticamente la arquitectura y los hiperparámetros** a partir de un `.pth` o `.safetensors` (unas 52 arquitecturas: superresolución, restauración de rostros, inpainting, denoise, **DeJPEG**, colorización, low-light). Separa las arquitecturas con licencias permisivas (`spandrel`) de las no comerciales (`spandrel_extra_arches`).
- **Ideas a robar:**
  1. **Modelos DeJPEG o de quitar artefactos de compresión** (por ejemplo, FBCNN o SCUNet en la lista de spandrel) como paso previo al reescalado: las fotos reparadas de SD suelen ser JPEG de baja calidad o con bloques. Se exportan a ONNX y se ejecutan en DirectML.
  2. **"Trae tu propio modelo" (ONNX) con detección de escala**: con una pasada de prueba sobre un tensor de 64×64 se deduce la escala de salida y los canales de cualquier ONNX que meta el usuario, igual que spandrel con el state_dict.
  3. **Separar los modelos por licencia** en la interfaz y en el instalador (como spandrel y `spandrel_extra_arches`), para no distribuir sin darnos cuenta pesos no comerciales.
  4. **Cadenas o recetas guardables**: una versión simple de los nodos, con recetas como "Foto de SD dañada: DeJPEG → Real-ESRGAN x2 → CAS".
- **Red flags:** chaiNNer es GPL-3.0 (no copiar). spandrel es MIT, pero cada arquitectura conserva su licencia original.

### 4.5 Upscayl
- **URL:** https://github.com/upscayl/upscayl · backend: https://github.com/upscayl/upscayl-ncnn
- **Datos:** 53.626 estrellas, TypeScript/Electron, **AGPL-3.0**, último push 2026-12-02. upscayl-ncnn tiene 482 estrellas, C, AGPL-3.0.
- **Qué hace:** reescalador de imágenes con IA para escritorio (Real-ESRGAN vía ncnn y Vulkan), con modelos de la comunidad (HFA2k "High Fidelity", Remacri, UltraSharp) y modelos personalizados. Hace lotes: si un modelo no admite una acción, primero escala todo y luego post-procesa (compresión y escala).
- **Ideas a robar:**
  1. **UX de "un solo botón"**: elegir carpeta, elegir modelo con una miniatura de ejemplo por modelo y procesar. Es el estándar que los usuarios esperan; QuickRevive debería mostrar una **vista previa antes/después con deslizador** sobre un recorte de 256×256 antes de lanzar el lote.
  2. **Selector de GPU** visible (muy relevante con DirectML en portátiles con iGPU y dGPU).
  3. **Catálogo de modelos alternativos** (UltraSharp, Remacri): suelen dar resultados más naturales en fotos que `x4plus`. Hay que revisar las licencias de cada modelo; varios son CC BY-NC-SA.
- **Red flags:** **AGPL-3.0** (no copiar). Varios modelos comunitarios son no comerciales.

### 4.6 Real-CUGAN (bilibili/ailab y nihui/realcugan-ncnn-vulkan)
- **Datos:** bilibili/ailab tiene 5.881 estrellas, Python, sin licencia declarada en la API, último push 2023-08. nihui/realcugan-ncnn-vulkan tiene 929 estrellas, C, MIT, último push 2023-03.
- **Idea a robar:** **niveles de denoise discretos** (no-denoise, conservative, denoise1x a 3x) como opción simple para el usuario. Está pensado sobre todo para anime y su valor para fotos de SD es limitado.
- **Red flags:** el repositorio principal no tiene licencia clara.

---

## 5. Extensión de banda de audio

### 5.1 AP-BWE (yxlu-0102)
- **URL:** https://github.com/yxlu-0102/AP-BWE
- **Datos:** 210 estrellas, Python, **MIT** (los pesos también son MIT, según `weights_LICENSE.txt`), último push 2025-04-15.
- **Qué hace:** extensión de banda **de voz** con GAN totalmente convolucional que **predice en paralelo el espectro de amplitud y el de fase**, con dos flujos que interactúan. Cubre 2k/4k/8k → 16 kHz y 8k/12k/16k/24k → 48 kHz. Según el paper, a 48 kHz es **292 veces más rápido que tiempo real en una RTX 4090 y 18 veces en CPU**.
- **Ideas a robar:**
  1. **Es el candidato ideal para reemplazar o complementar nuestra réplica tipo SBR** en videos con audio de 8 kHz (cámaras viejas, dashcams y móviles con AMR o AAC a bajo bitrate): es ligero, rápido incluso en CPU, MIT y fácil de exportar a ONNX (solo convoluciones y STFT; la STFT y la iSTFT se pueden hacer fuera del modelo con numpy).
  2. **Predecir la fase explícitamente** en lugar de copiarla, que es justo la debilidad de la réplica de banda: suena metálica porque la fase replicada no es coherente.
  3. **Mantener la banda baja original** y usar la red solo para la banda alta (fundido en la frecuencia de corte). Garantiza que no se degrade lo que ya estaba bien.
- **Red flags:** solo voz; con música puede sonar raro. Los pesos están en Google Drive: hay que descargarlos una vez al empaquetar, nunca en tiempo de ejecución.

### 5.2 AudioSR (haoheliu)
- **URL:** https://github.com/haoheliu/versatile_audio_super_resolution
- **Datos:** 2.010 estrellas, Python, MIT, último push 2025-08-27.
- **Qué hace:** superresolución de audio "cualquier tasa a 48 kHz" para **música, voz y sonido ambiente**, con modelos `basic` y `speech`. Es difusión (muestreo DDIM, 50 pasos por defecto, `guidance_scale`).
- **Limitaciones (del README):** falla con patrones de corte distintos al entrenamiento (por ejemplo, los huecos espectrales de MP3) y con ruido o reverberación fuertes. Recomienda aplicar un **filtro paso bajo antes** de procesar.
- **Ideas a robar:**
  1. **Paso bajo previo a la frecuencia de corte real** (detectada en el espectrograma) antes de cualquier extensión de banda, incluida nuestra SBR. Un corte "limpio" generaliza mejor que uno con artefactos del códec.
  2. **Detección automática de la frecuencia de corte real** (dónde cae la energía en el espectrograma promedio) en vez de suponer la mitad de la frecuencia de muestreo. Un AAC a 44,1 kHz con bitrate bajo puede cortar en 11 kHz.
- **Red flags:** modelo de difusión **pesado y lento** (necesita GPU con bastante VRAM y tarda mucho por minuto de audio), así que no es práctico para nuestro objetivo de "rápido y local". Mejor como inspiración que como dependencia.

### 5.3 NU-Wave y NU-Wave 2 (maum-ai, antes mindslab-ai)
- **URL:** https://github.com/maum-ai/nuwave · https://github.com/maum-ai/nuwave2
- **Datos:** NU-Wave tiene 283 estrellas, Python, BSD-3-Clause, último push 2022-07-22. NU-Wave 2 tiene 316 estrellas, BSD-3-Clause, último push 2023-09-16. Ambos abandonados.
- **Qué hace:** upsampling de audio por difusión (basado en DiffWave y WaveGrad), entrenado con VCTK (solo voz). NU-Wave 2 es un modelo "general" para varias tasas de entrada (de 3,2 a 16 kHz → 16 kHz).
- **Idea a robar:** el **condicionamiento por la banda de entrada** (NU-Wave 2): un solo modelo sirve para cualquier frecuencia de corte de entrada, en vez de un modelo por cada combinación. Si algún día entrenamos nuestro propio modelo, es el diseño correcto.
- **Red flags:** difusión (lento), solo voz, abandonado.

---

## 6. Tabla resumen

| Proyecto | Estrellas | Lenguaje | Licencia | Última actividad | Área | ¿Copiar código? |
|---|---|---|---|---|---|---|
| davichos2/API-ReescaladoMejora | 0 | Python | ninguna | 2025-11 | Mejora video | No (sin licencia) |
| GNU ddrescue | — | C++ | GPL-3.0+ | v1.30, 2026-01 | Copia de rescate | No (reimplementar) |
| cgsecurity/testdisk (PhotoRec) | 2.712 | C | GPL-2.0+ | 2026-11 | Carving | No |
| korczis/foremost | 383 | C | dominio público (verificar) | 2023-05 | Carving | Sí (verificar) |
| sleuthkit/scalpel | 694 | C/Shell | Apache-2.0 | 2024-03 (sin mantener) | Carving | Sí |
| parsingdata/jpeg-fragments | 5 | Java | Apache-2.0 | 2024-03 | Fragmentación JPEG | Sí |
| mipops/dvrescue | 142 | C++ | BSD-3 | 2026-11 | Fusión de lecturas | Sí |
| anthwlock/untrunc | 3.572 | C++ | GPL-2.0 | 2026-12 | MP4 sin moov | No |
| ponchio/untrunc | 1.960 | C++ | GPL-2.0 | 2024-05 | MP4 sin moov | No |
| bookkojot/mp4fixer | 426 | Perl/C | GPL-3.0 | 2022-11 | MP4 H.264 y AAC | No |
| djifix (live555) | — | C | GPL-3.0+ | 2026-11 | H.264/H.265 DJI sin referencia | No (los datos SPS sí) |
| haiyanglx/mp4-recovery… | 13 | C++ | ninguna | 2018-05 | MP4 sin moov | No |
| recover_mp4 | — | (cerrado) | freeware | ? | MP4 sin moov | No |
| KeeeX/jpegfix | 16 | TypeScript | MIT | 2023-11 | JPEG | Sí |
| albmac/JPEGVisualRepairTool | 36 | HTML/JS | GPL-3.0 | 2025-09 | JPEG MCU manual | No |
| geomaster/jaypack | 11 | C | MIT | 2014-10 | JPEG | Sí |
| xinntao/Real-ESRGAN | 37.877 | Python | BSD-3 | 2024-08 | Superresolución de imagen | Sí |
| ckkelvinchan/RealBasicVSR | 1.130 | Python | Apache-2.0 | 2023-06 | Superresolución de video | Sí |
| open-mmlab/mmagic | 7.486 | Python | Apache-2.0 | 2024-08 | Toolbox | Sí |
| k4yt3x/video2x | 22.983 | C++ | **AGPL-3.0** | 2026-03 | Superresolución e interpolación de video | **No** |
| chaiNNer-org/chaiNNer | 6.214 | Python | GPL-3.0 | 2026-11 | GUI de nodos | No |
| chaiNNer-org/spandrel | 319 | Python | MIT (cada arquitectura con la suya) | 2026-04 | Carga de modelos | Sí (con cuidado) |
| upscayl/upscayl | 53.626 | TypeScript | **AGPL-3.0** | 2026-12 | Superresolución de imagen | **No** |
| nihui/realcugan-ncnn-vulkan | 929 | C | MIT | 2023-03 | Superresolución de anime | Sí |
| yxlu-0102/AP-BWE | 210 | Python | MIT (pesos MIT) | 2025-04 | Extensión de banda de voz | **Sí, recomendado** |
| haoheliu/AudioSR | 2.010 | Python | MIT | 2025-08 | Superresolución de audio (difusión) | Sí, pero pesado |
| maum-ai/nuwave y nuwave2 | 283 / 316 | Python | BSD-3 | 2022 / 2023 | Extensión de banda (difusión) | Sí, pero abandonado |

---

## 7. Las 10 mejores ideas para QuickRevive (en orden de prioridad)

| # | Idea | Por qué | Dificultad | Fuente |
|---|---|---|---|---|
| 1 | **Validador JPEG estricto con detección exacta del punto de fragmentación** (errores de búsqueda Huffman, coeficientes inválidos, RST fuera de orden) más **bifragment gap carving** (probar huecos entre cabecera y pie hasta que valide). | En las SD, los JPEG partidos por un cluster ajeno son el fallo más común después del borrado. Hoy recortamos o reparamos, pero no "saltamos" el hueco. Es la base de las ideas 2 y 8. | Media. El decodificador Huffman ya existe en la reparación de cabeceras; falta el modo "validar sin pintar" y el bucle de huecos alineado a cluster. | jpeg-fragments, Garfinkel, PhotoRec |
| 2 | **Reasignación global de fragmentos** (qué clusters huérfanos van a qué cabecera y en qué orden), resuelta con Gurobi (ver sección 8). | Pasa de recuperar fotos "medio grises" a fotos completas en tarjetas fragmentadas (FAT32 muy usada, o borrado y reescritura). Es el diferencial frente a PhotoRec. | Alta. Requiere la métrica de encaje entre fragmentos (idea 1 más la continuidad de píxeles en el borde) y el modelo de optimización. | Pal y Memon, Sencar y Memon |
| 3 | **Fill mode, salto exponencial y umbral de lentitud en la copia sector a sector**, más fusión de mapfiles de varias lecturas. | Sale barato y mejora la tasa de rescate en tarjetas moribundas. El patrón de relleno permite que la reparación sepa exactamente qué bytes son falsos. | Baja. Solo hay que ajustar la lógica del lector actual. | ddrescue, dvrescue |
| 4 | **Miniatura EXIF: excluirla al buscar el scan principal y usarla como respaldo** (más un reescalado x4 opcional con Real-ESRGAN). | Convierte las fotos irrecuperables en "algo visible". El usuario medio lo valora mucho. | Baja. | jpegfix |
| 5 | **Corrección automática de desfase DC y realineado de MCU** tras un hueco en el JPEG. | Hoy, después de un daño, el resto de la foto suele salir con otro color o "corrida". Arreglarlo mejora la percepción de calidad de forma muy notable. | Media. Hay que manipular coeficientes en el dominio DCT (re-entropía); el realineado es una búsqueda 1D. | JVRT |
| 6 | **Catálogo local de SPS/PPS (y VPS) por cámara**, alimentado automáticamente con cada referencia o video sano, más un menú de desambiguación cuando la deducción deja 2 o 3 candidatos. | Hace la reparación sin referencia más rápida y fiable. Además, cada tarjeta del usuario trae videos sanos de la misma cámara que el propio carving puede usar como referencia automática, sin pedírsela. | Baja a media. | djifix, untrunc |
| 7 | **Saltar bytes desconocidos y estirar el video para igualar el audio** en la reparación MP4, más **modelo estadístico de NAL** (tamaños y secuencia de tipos) para puntuar segmentaciones. | Mejora mucho el resultado en `mdat` con clusters ajenos y evita la desincronía audio/video. | Media. | untrunc (anthwlock), mp4fixer |
| 8 | **AP-BWE en ONNX/DirectML** como "extensión de banda IA" de voz, con detección automática de la frecuencia de corte real, paso bajo previo y conservación de la banda baja original. | Mejora claramente la réplica SBR en voz. MIT, ligero y rápido en CPU. | Media. Exportar el generador a ONNX y hacer la STFT fuera; validar con pruebas de escucha. | AP-BWE, AudioSR |
| 9 | **Pipeline de video en streaming** (ffmpeg con pipes rawvideo, sin PNG en disco) más **RIFE en ONNX** para rellenar cuadros perdidos y subir de 15 a 30 fps. | Ahorra disco y tiempo. RIFE rellena los cuadros que la reparación AVI/MP4 deja como duplicados. | Media. | Video2X (solo la idea, no el código) |
| 10 | **Vista previa antes/después con deslizador sobre un recorte**, `realesr-general-x4v3` con deslizador de denoise (mezcla de pesos), `outscale` arbitrario y paso DeJPEG (FBCNN o SCUNet) antes del reescalado. | Es la UX estándar del sector, da menos "cara de cera" y evita salidas x4 absurdas en 640×480. | Baja a media. | Upscayl, Real-ESRGAN, spandrel |

Extras de menor prioridad: archivo de firmas editable (foremost); `audit.txt` por archivo recuperado; preview carving (indexar primero y extraer después); informe visual del daño por cuadro (dvrescue); banco de pruebas con métricas (API-ReescaladoMejora); selector de GPU (Upscayl); separar los modelos por licencia (spandrel).

---

## 8. Ideas para plantear como problemas de optimización (Gurobi)

1. **Reensamblado de fragmentos en el carving (la mejor candidata).**
   - **Nodos:** cabeceras JPEG (`FFD8`), fragmentos huérfanos (rachas de clusters contiguos que no pertenecen a ningún archivo válido) y un nodo de fin.
   - **Peso `c_ij`:** costo de poner el fragmento `j` justo después de `i`. Es infinito si el decodificador Huffman falla al cruzar la unión (idea 1); si no, es la discontinuidad de píxeles entre la última fila de MCU de `i` y la primera de `j` más una penalización por distancia en el disco, porque los fragmentos de un mismo archivo suelen estar cerca y hacia adelante.
   - **Modelo:** variables binarias `x_ij`, cada fragmento con como máximo un sucesor y un predecesor, caminos que empiezan en cabeceras, eliminación de subtours (restricciones *lazy* con callback, como en el TSP) y minimizar `Σ c_ij x_ij` más una penalización por fragmentos sin asignar.
   - Es exactamente el problema de **k caminos disjuntos en vértices** de Pal y Memon. Sus papers usan heurísticas voraces; Gurobi permite resolverlo **de forma exacta** para tarjetas con cientos de fragmentos candidatos y comparar contra la heurística voraz.
   - Restricción útil: la suma de los tamaños de los fragmentos de un archivo debe ser compatible con las dimensiones o el tamaño declarado en la cabecera (en MP4, la suma de los tamaños de átomo).
2. **Asignación de fragmentos sin cabecera a tablas Huffman y cuantización candidatas.**
   - Variables `y_fh` (el fragmento `f` usa las tablas de la cabecera o del perfil de cámara `h`), con costo igual a la tasa de errores de decodificación de `f` con `h`.
   - Restricciones: cada fragmento a lo sumo un perfil, y capacidad máxima por cabecera según el tamaño esperado de la foto.
   - Es un problema de asignación generalizada.
3. **Segmentación del `mdat` sin moov (video, audio o basura).**
   - Programación dinámica o MIP sobre offsets candidatos (inicio de NAL o de frame AAC): elegir una secuencia de bloques que cubra el `mdat` maximizando la verosimilitud según el modelo estadístico de NAL (idea 7) y la regularidad del intercalado audio/video, con restricciones de coherencia temporal (número de frames AAC por cuadro de video ≈ frecuencia / 1024 / fps).
   - Para casos con varias ambigüedades, un MIP con variables de "este bloque es basura" (penalizadas) es lo que hace robusto el "saltar bytes desconocidos".
4. **Fusión de varias lecturas o copias** (dvrescue y ddrescuelog).
   - Para cada sector, cuadro o MCU, elegir de qué lectura tomarlo para maximizar la calidad, con restricciones de consistencia (los bloques vecinos deben venir de lecturas compatibles, porque el CRC o la decodificación cruzan límites).
   - Con un solo criterio es trivial; con consistencia entre vecinos se vuelve un problema de etiquetado tipo MRF que se resuelve bien como MIP.
5. **Reconstrucción de la línea de tiempo con cuadros perdidos (AVI/MP4).**
   - Asignar cuadros recuperados a ranuras de tiempo (asignación con orden) para minimizar la desincronía con el audio y el número de cuadros que hay que interpolar con RIFE (idea 9).
   - Equivale a una alineación de secuencias con costos, resoluble como problema de asignación o de flujo de costo mínimo.
6. **Planificación de la lectura sector a sector.**
   - Elegir el orden de lectura de las zonas (FAT y directorios, clusters de archivos marcados por el usuario, el resto) bajo un presupuesto de "vida útil" estimado de la SD, maximizando el valor esperado recuperado.
   - Es una mochila o *orienteering* con prioridades.
   - Más especulativo; útil sobre todo si se modela la degradación de la tarjeta.
7. **Selección de tamaño de tesela y lote en IA según la VRAM** (DirectML).
   - Pequeño MIP o enumeración: elegir el tamaño de tesela y el solape que minimizan el tiempo total sujeto a la memoria disponible.
   - Probablemente no merece Gurobi (basta una búsqueda en rejilla), pero se puede plantear.

Recomendación: empezar por el **punto 1**, que es el de mayor impacto y el más publicable. Basta con un prototipo en Python más `gurobipy` sobre imágenes sintéticas: tomar 50 JPEG, partirlos en clusters de 32 KB, barajarlos dentro de una imagen de disco y medir el porcentaje de fotos perfectas frente a la heurística voraz.

---

## 9. Fuentes consultadas
- API de GitHub: `api.github.com/repos/{owner}/{repo}` para todos los repositorios de la tabla.
- README de GitHub: davichos2/API-ReescaladoMejora, anthwlock/untrunc, bookkojot/mp4fixer, luxora/mp4fixer, haiyanglx/mp4-recovery-untrack-with-no-moov, KeeeX/jpegfix, albmac/JPEGVisualRepairTool, parsingdata/jpeg-fragments, sleuthkit/scalpel, korczis/foremost, mipops/dvrescue, k4yt3x/video2x, xinntao/Real-ESRGAN, ckkelvinchan/RealBasicVSR, chaiNNer-org/chaiNNer, chaiNNer-org/spandrel, upscayl/upscayl, yxlu-0102/AP-BWE, haoheliu/versatile_audio_super_resolution, maum-ai/nuwave, maum-ai/nuwave2.
- https://www.cgsecurity.org/wiki/PhotoRec
- https://www.gnu.org/software/ddrescue/manual/ddrescue_manual.html
- https://djifix.live555.com/djifix.c (cabecera y estructura del código, solo lectura)
- Papers: van der Meer et al., DFRWS EU 2024 (https://dfrws.org/presentation/problem-solved-a-reliable-deterministic-method-for-jpeg-fragmentation-point-detection/); Sencar y Memon, DFRWS 2009; Pal, Sencar y Memon, DFRWS 2008; patentes US7941464, US7895237 y US7756899.
- Pendiente de verificar: opciones exactas de la línea de comandos de anthwlock/untrunc (el README no las lista; están en `--help`); la licencia de foremost; los detalles de recover_mp4 (la página de VideoHelp tiene un control anti-bots); el módulo de pre-limpieza de RealBasicVSR y el reemplazo de banda baja de AudioSR (descritos en sus papers, no en los README).
