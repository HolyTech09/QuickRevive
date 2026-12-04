# Reconstrucción ciega de MP4/MOV sin «moov»: deducir los parámetros de H.264 y el formato del sonido AAC a partir de los propios datos

**Español** · [English](../en/03_mp4_without_moov.md)

**Serie técnica QuickRevive, artículo 3**

## Resumen

Cuando una cámara o un celular se apaga mientras graba, el MP4/MOV queda con los datos de
video y sonido intactos dentro del átomo `mdat`, pero sin el átomo `moov`, que es el índice:
la lista de muestras y, sobre todo, la configuración del decodificador (SPS/PPS de H.264 en
`avcC`, AudioSpecificConfig de AAC en `esds`). Las herramientas conocidas (untrunc, mp4fixer,
djifix) dependen de un video sano de la misma cámara que aporte esa configuración. Aquí la
reconstruimos **sin referencia**, en dos problemas de búsqueda:

1. Para H.264, una búsqueda combinatoria sobre los campos del SPS/PPS que cambian la forma de
   leer las cabeceras de corte. Las cabeceras hacen de restricción y ffmpeg de oráculo; el
   ancho y el alto se deducen de dónde aparece el primer error y de cuántos macrobloques
   «oculta» ffmpeg.
2. Para AAC-LC, una deducción del número de canales por el primer elemento sintáctico de cada
   trozo y de la frecuencia de muestreo por decodificabilidad más coherencia con la duración
   del video.

Con H.264 sin cuadros B se obtienen cuadros idénticos bit a bit a los del original. Con sonido
estéreo, una segunda pasada que exige encadenamiento evita que trozos de audio se lean como
cortes de video: en un caso de prueba 720p se pasó de 101 a los 120 cuadros, con el sonido
rescatado. La velocidad no está en los datos y se supone (30 c/s), así que el resultado se
marca siempre como «Parcial».

**Palabras clave:** análisis forense de video, ISO BMFF, H.264/AVC, AAC, recuperación de
archivos, búsqueda combinatoria, oráculo de decodificación.

## 1. Introducción

### 1.1 El problema para el usuario

«Mi celular se apagó grabando y el video no abre.» El archivo pesa lo que debería y los bytes
siguen ahí, pero ningún reproductor lo abre: sin `moov` no se sabe dónde empieza cada cuadro
ni cómo descomprimirlo.

### 1.2 El problema formal

Sea `M` la secuencia de bytes del `mdat`. En los MP4 de cámara, `M` es una intercalación de
*chunks* de dos pistas:

- **Video:** unidades NAL de H.264 en formato AVCC, cada una con un prefijo de longitud de 4
  bytes big-endian.
- **Audio:** cuadros AAC «crudos» (`raw_data_block`), sin cabecera ADTS ni marca de
  sincronía.

Hay que encontrar:

- θ_v: un conjunto de parámetros del SPS/PPS tal que todas las NAL de video decodifiquen sin
  error.
- θ_a = (canales, frecuencia): el AudioSpecificConfig de AAC.
- Una partición de `M` en trozos de video, de audio y de basura.

Esto es un problema de **identificación de parámetros con un oráculo**: no hay una fórmula
cerrada, pero sí un verificador barato (las cabeceras de corte se pueden parsear) y uno caro
(decodificar con ffmpeg y contar errores).

### 1.3 Contribuciones

1. Un espacio de búsqueda reducido para el SPS/PPS: solo los campos que alteran el parseo de
   la cabecera de corte, ordenados por verosimilitud
   (`adivinar_h264.py:_candidatos`).
2. Deducción del tamaño de la imagen por la geometría de los errores del decodificador
   (`adivinar_h264.py:_buscar_tamano`).
3. Afinado de los parámetros que no alteran el parseo pero sí la imagen (QP inicial sin
   CABAC, `chroma_qp_index_offset`), minimizando el salto de imagen en cada IDR
   (`adivinar_h264.py:_afinar_qp`).
4. Deducción ciega del formato AAC y una segunda pasada de segmentación con encadenamiento
   (`reparar_video.py:_suponer_audio`, `_reconstruir_sin_moov`).

## 2. Trabajo relacionado

| Herramienta | Enfoque | Limitación que atacamos |
|---|---|---|
| untrunc (ponchio, anthwlock) | Copia `stsd` de un archivo sano y recorre el `mdat` con un modelo por códec | Requiere un video de referencia |
| mp4fixer | Igual, con estadísticas para separar pistas | Requiere un video de referencia |
| djifix | Catálogo de SPS/PPS por modelo de dron DJI | Solo funciona con los modelos que trae su catálogo |
| recover_mp4 | Perfiles por cámara a partir de un archivo sano | Requiere referencia y es cerrado |

Ver el [estado del arte](_investigacion_estado_del_arte.md) para URLs y licencias. Las
herramientas GPL se leyeron, pero no se copió código.

## 3. Método

### 3.1 Segmentación del `mdat` en NAL

`reparar_video.py:_Recorredor.nal(p)` acepta una posición `p` como inicio de NAL si cumple
todo lo siguiente:

- Longitud `L` plausible, menor que `max_nal`.
- Cabecera válida: `forbidden_zero_bit = 0`, y un tipo y un `nal_ref_idc` coherentes (por
  ejemplo, un IDR con `nal_ref_idc = 0` se rechaza).
- `first_mb_in_slice` y `slice_type` legibles en Exp-Golomb.
- Si ya hay parámetros deducidos, la función `validar` de θ_v acepta la cabecera.

Lo que no es NAL se acumula como trozo «no-video» `(pos, largo)` hasta el siguiente inicio
seguro (`buscar`).

### 3.2 Espacio de búsqueda del SPS/PPS

La cabecera de corte de H.264 no se puede leer sin estos campos, que ahí cambian el número de
bits:

| Campo | Valores probados |
|---|---|
| `log2_max_frame_num` | 4–16; se queda con los 3 mejores por coherencia (los IDR valen 0 y el resto sube de 1 en 1) |
| `pic_order_cnt_type` / `log2_max_poc_lsb` | (2, –) o (0, 4–16); el tipo 2 se descarta si hay cuadros B |
| `entropy_coding_mode` (CABAC/CAVLC) | ambos |
| `deblocking_filter_control_present` | ambos |
| `weighted_pred` / `weighted_bipred_idc` | según haya cortes P/B |
| `num_ref_idx_l0/l1_default` | 1–16, solo cuando afecta la lectura |

Cada candidato θ se puntúa con `_puntuar`, que da dos números:

- Cuántas cabeceras se leen completas y con valores razonables.
- La coherencia de `frame_num` entre cuadros consecutivos.

Un candidato que lee menos del 90 % de las cabeceras se descarta. Los demás se ordenan
lexicográficamente prefiriendo CABAC, más coherencia y valores por defecto. El tamaño del
espacio está acotado por 3 × 14 × 2 × 2 × 2 × 3 × 8 × 2 ≈ 3·10⁴ evaluaciones baratas (puro
parseo de bits, sin decodificar).

### 3.3 ffmpeg como oráculo: ancho y alto

Con θ fijo menos el tamaño, se sintetiza un SPS/PPS (`Ajustes.sps()/pps()`) y se decodifica
solo el primer cuadro (todo intra).

- **Ancho.** Se declara una imagen absurdamente ancha (320 MB ≈ 5120 px) y 2 MB de alto. Con
  el ancho real `W`, el decodificador lee bien hasta el macrobloque `W−1` de la primera fila y
  en el siguiente aparece el primer error: el registro `error while decoding MB x y` da `x`
  ≈ `W` (`_mb_bien`). Antes se prueban hasta 8 candidatos × {8×8 sí/no} × 14 valores de QP
  inicial (con CABAC el QP cambia el estado inicial de los contextos y, por tanto, la lectura).
  Se queda el que llega más lejos.
- **Alto.** Se declara el ancho bueno y una imagen muy alta (300 MB). El cuadro decodifica sin
  errores y ffmpeg *oculta* los macrobloques que sobran. Entonces
  `alto = (ancho·300 − ocultos)/ancho`, y se confirma con una decodificación exacta: 0 errores y
  0 ocultos (`_buscar_tamano`).
- **Recorte.** El tamaño visible sale de una tabla de tamaños comunes (`_visible`); por eso
  1080p se recorta a 1080 líneas y no a 1088 (prueba `test_1080p_recorta_el_borde`).

Pseudocódigo del paso de ancho:

```
para θ en mejores(candidatos, 8):
  para t8 en {no, sí}, qp en QP_PROBABLES(θ.cabac):
     j ← decodificar(primer_cuadro, θ ⊕ {t8, qp, ancho=320, alto=2})
     puntuación ← macrobloques_buenos_en_fila_0(j)
finalistas ← 4 mejores con lectura distinta
para θ* en finalistas:
     si θ*.cabac: refinar qp en ±4
     (W, H) ← buscar_tamaño(θ*)   // pruebas: W ± 3 y tamaños comunes
     si (W, H): terminar
```

### 3.4 Lo que no cambia el parseo pero sí la imagen

- **Referencias y pesos.** `num_ref_frames` por defecto, `max_num_ref_frames` (1–16) y
  `weighted_bipred_idc` se eligen por menos errores al decodificar el primer GOP y luego 150
  cuadros. Con B y `idc = 0` contra `idc = 2`, que no se distinguen por errores, se elige el
  que deja los B más parecidos a sus vecinos (`_diferencias`).
- **QP inicial sin CABAC y desplazamiento de croma.** Un valor equivocado no produce errores:
  cada P acumula un sesgo pequeño y, al llegar el siguiente IDR (que reinicia la predicción),
  la imagen *salta*. Se busca `argmin_v salto(v) / movimiento_normal` sobre todos los IDR de
  la muestra. El mínimo es estrecho y por eso se recorren todos los valores (8–46 para QP,
  −12…12 para croma). Si ninguno destaca se usan los valores típicos (26 y 0) y se avisa
  «el color podría verse un poco distinto» (`_afinar_qp`).
- **Opciones de x264.** Si el codificador fue x264 y dejó su SEI de opciones, se leen de ahí
  (`_opcion_sei`).
- **Rango de luminancia.** Si más del 1 % de los píxeles cae fuera de 16–235, se marca como
  rango completo.

### 3.5 Deducción del formato AAC

En el `mdat`, lo que no es video entre dos NAL de video es, salvo restos, una sucesión de
`raw_data_block` AAC sin delimitar. Hay dos observaciones que lo hacen tratable:

- **O1 (canales).** El primer elemento sintáctico de un `raw_data_block` de AAC-LC es un
  `id_syn_ele` de 3 bits más un `element_instance_tag` de 4 bits. Para un par estéreo (CPE,
  id = 1) el primer byte vale `0x20` o `0x21`; para mono (SCE, id = 0), `0x00` o `0x01`. Si
  más del 60 % de los trozos ≥ 64 bytes empiezan por uno de esos pares, se decide el número
  de canales. Los trozos que no empiezan así se descartan como restos (`_empieza_aac`).
- **O2 (decodificador).** El decodificador AAC de ffmpeg recorre varios `raw_data_block`
  consecutivos dentro de un mismo paquete. Se comprobó que, al agrupar 10 cuadros crudos por
  paquete, se obtienen las mismas 241 664 muestras que con un paquete por cuadro. Por eso no
  hace falta encontrar los límites entre cuadros: cada trozo entre NAL de video se escribe como
  **un paquete** de un MP4 mínimo (`_escribir_mp4_audio`) con un `esds` sintetizado
  (`_stsd_aac`).

La frecuencia `f` no está en los datos. Para cada `f` en {48 000, 44 100, 32 000, 24 000,
22 050, 16 000, 8 000} se decodifican 60 trozos y se cuentan las muestras `n_f`.

- **Con la frecuencia equivocada** el índice de frecuencia cambia los límites de las bandas
  de factores de escala (`swb_offset`). El decodificador falla casi siempre («Number of bands
  exceeds limit», «invalid band type») y `n_f ≈ 0`.
- **Con la correcta**, `n_f ≥ 0.6 · 1024 · 60`.

Entre las aceptables se elige:

```
f* = argmin_f ( |d_f − d_v|/d_v > 5 %,  f ≠ 48 000,  |d_f − d_v| )
```

donde `d_f = n_f · (bytes_totales/bytes_muestra) / f` es la duración estimada del audio y
`d_v = cuadros/fps` la del video. Las frecuencias vecinas (44,1 y 48 kHz comparten tabla de
bandas) solo se distinguen por la duración.

### 3.6 Segunda pasada con encadenamiento

En la primera pasada no se sabe cómo empieza el audio, así que el recorrido acepta como NAL
cualquier posición que *parezca* una: no exige que después venga algo válido. Un trozo de
audio cuyos 4 primeros bytes formen una longitud plausible, con un byte siguiente que parezca
cabecera de corte, se toma como NAL de video. Esa «NAL falsa» se traga el principio de un
cuadro real, que pasa a contarse como «no-video».

Con θ_a conocido, `inicios_audio = {0x20, 0x21}` (o `{0x00, 0x01}`) y se recorre de nuevo con
`encadenar = True`: tras cada NAL debe venir otra NAL válida, un inicio de audio o el final
del `mdat` (`_Recorredor.sigue_bien`). La frecuencia se vuelve a elegir con la duración
corregida del video.

## 4. Implementación

| Pieza | Dónde |
|---|---|
| Lectura de bits, Exp-Golomb, escritura de SPS/PPS | `recuperador/core/adivinar_h264.py: _Bits, _Escritor, Ajustes.sps/pps` |
| Candidatos y puntuación | `adivinar_h264.py: _candidatos, _puntuar, _leer_corte` |
| Oráculo ffmpeg, tamaño y afinado | `adivinar_h264.py: _decodificar, _buscar_tamano, _afinar_qp, adivinar` |
| Recorrido del `mdat` | `recuperador/core/reparar_video.py: _Recorredor` |
| Sonido | `reparar_video.py: _suponer_audio, _empieza_aac, _stsd_aac, _escribir_mp4_audio, _rescatar_audio` |
| Orquestación y avisos | `reparar_video.py: _reconstruir_sin_moov, _texto_sonido_supuesto` |

La búsqueda paraleliza las decodificaciones con un `ThreadPoolExecutor` (6 hilos, cada uno
con su proceso ffmpeg). Todo es cancelable (`cancel.comprobar()` dentro de los bucles).

## 5. Evaluación

### 5.1 Montaje

Las pruebas (`tests/test_sin_referencia.py`, 19 casos contando los parametrizados) generan
videos con ffmpeg/libx264, que imitan varios codificadores: con y sin cuadros B, CAVLC Baseline,
varios cortes por cuadro, 1080p, MOV. A todos se les quita el SEI de opciones de x264, como en
un celular. Luego se cortan exactamente donde empieza el `moov` y se reparan sin referencia.
Se compara cuadro a cuadro (`framemd5`) con el original. La batería entera tarda unos 140 s.

```
python -m pytest -q tests/test_sin_referencia.py
```

### 5.2 Resultados

| Caso | Resultado medido |
|---|---|
| H.264 High 720p, sin B, GOP 30 | Cuadros **idénticos** (todos los `framemd5` iguales), sin recomprimir |
| Con cuadros B | Reconstruido; se recomprime para dejar los cuadros en orden |
| CAVLC Baseline, varios cortes por cuadro, 1080p (recorte a 1080) | Reconstruidos sin errores de decodificación |
| H.265 sin referencia | No se intenta: el usuario recibe un mensaje que le pide un video de referencia |
| AAC 48 kHz mono/estéreo, 44,1 kHz estéreo, 32 kHz mono (6 s, tono de 1 kHz) | Frecuencia y canales correctos; duración del audio ±0,3 s; el tono de 1 kHz está ≥ 20 dB por encima de 3 kHz (se oye la señal, no ruido); ≥ 175 de 180 cuadros |

Efecto de la segunda pasada (§3.6), medido durante el desarrollo:

| Video | Antes (una pasada) | Después (dos pasadas) |
|---|---|---|
| 1280×720, 4 s, AAC estéreo 48 kHz | 101/120 cuadros, «tramos dañados», sin sonido | **120/120** cuadros, sin daños, con sonido |
| 320×240, 6 s, B, AAC estéreo 48 kHz | 126/180 cuadros; frecuencia elegida 44,1 kHz (mal: el video parecía durar 4,2 s) | 177–179/180 cuadros; 48 kHz |

## 6. Discusión

### 6.1 Fallos que tuvimos y lo que enseñaron

1. **El umbral de errores era demasiado estricto.** La primera versión aceptaba una
   frecuencia solo si había ≤ 5 % de líneas de error. En estéreo, unos pocos trozos falsos o
   cortados generaban varias líneas cada uno y *todas* las frecuencias se rechazaban.
   *Lección:* hay que medir lo que se quiere (muestras decodificadas) y no un indicador
   indirecto (líneas de error).
2. **Elegir la frecuencia con una duración de video equivocada.** El primer intento escogió
   44,1 kHz porque el video, mutilado por las NAL falsas, parecía más corto. *Lección:* cuando
   una estimación depende de otra, hay que recalcularla al corregir la primera. Es un punto
   fijo de dos iteraciones.
3. **«Restos» con apariencia de audio.** El primer trozo del `mdat` (relleno previo al primer
   IDR) y los trozos que contienen un cuadro tragado empiezan por bytes como `0xdc` o `0x94`.
   Filtrar por el primer byte esperado los elimina a la vez de la deducción y del sonido final.
4. **Los hashes no siempre coinciden.** En 320×240 con un codificador que no deja sus opciones
   en el SEI, el QP de croma no se pudo fijar y la imagen sale con un leve tinte (se avisa). No
   es un error de parseo: todos los cuadros decodifican.

### 6.2 *Red flags*

- Declarar «Completo» un video cuya velocidad se supuso. Nunca lo hacemos: siempre «Parcial»
  y con la razón.
- Inventar el sonido. Si `_suponer_audio` no encuentra AAC, el video sale **sin sonido** y se
  dice. Jamás se rellena con silencio presentado como si fuera el original.
- Confiar en un candidato «que llega lejos» en imágenes muy lisas: un ajuste erróneo puede
  decodificar varias filas por casualidad. Por eso se prueban hasta 4 finalistas y se exige un
  tamaño con 0 errores y 0 ocultos.

### 6.3 *Green flags*

- **Un oráculo barato antes del caro.** Parsear cabeceras (microsegundos) recorta ~3·10⁴
  combinaciones a menos de 10 que van a ffmpeg (decenas de ms cada una).
- **Medir la imagen en vez de suponer.** El salto en cada IDR es una señal física del error de
  QP, independiente del contenido.
- **Comparación bit a bit** contra el original sintético en las pruebas: o es idéntico o se
  explica por qué no.

### 6.4 Caminos descartados y variantes

- **Probar SPS/PPS de una tabla por resolución** (estilo djifix): descartado como método
  único porque no cubre cámaras desconocidas. Sigue siendo una variante útil como «primer
  intento» si se alimentara automáticamente de los videos sanos que el programa ya ve
  (ver INVESTIGACION §6.11).
- **Buscar sincronía ADTS:** en MP4 el AAC no lleva ADTS, así que no aplica.
- **Delimitar cuadros AAC con un parser propio:** innecesario gracias a O2. Sería obligatorio
  para codificadores que no admitan varios bloques por paquete.

## 7. Amenazas a la validez y limitaciones

- **Videos sintéticos.** Los datos de prueba vienen de x264 y del codificador AAC de ffmpeg;
  los codificadores por hardware de los celulares pueden usar otras combinaciones, como
  `poc_type 1` (no lo cubrimos) o matrices de escala.
- **Un caso que no se deduce.** Un 1280×720 con AAC mono y un tono de 1 kHz no se pudo
  deducir: falla la búsqueda de tamaño. La limitación ya existía antes de este trabajo y está
  documentada como pendiente.
- **H.265/HEVC** (iPhone, muchos Android recientes) no está cubierto sin referencia.
- **La velocidad** (fps) no está en los cuadros. Si la cámara grabó a 25 o 60 c/s, el video
  sale más lento o más rápido, y con él la duración estimada del sonido. Si la frecuencia del
  audio se eligiera solo por duración, heredaría ese error; por eso se prefiere 48 kHz cuando
  hay empate y se avisa al usuario.
- **Otros formatos de audio:** solo AAC-LC. PCM, AMR o Opus no se deducen.

## 8. Trabajo futuro

1. **HEVC sin referencia.** Mismo esquema, con más campos en el SPS (bits de POC,
   `num_short_term_ref_pic_sets`, `log2_max_transform_block_size`…), lo que da un espacio
   mucho mayor.
2. **fps por el sonido.** Con el audio rescatado y su frecuencia fijada en el valor más común
   (48 kHz), los fps salen de `cuadros / duración_audio`. Esto exige romper la circularidad de
   §6.1(2) con un criterio conjunto.
3. **Segmentación global como programación entera.** Etiquetar cada candidato a NAL como
   video, audio o basura, con restricciones de encadenamiento y un costo de error de
   decodificación (ver [artículo 7](07_agenda_optimizacion_gurobi.md)).
4. **Catálogo local de SPS/PPS** que se aprenda de los videos sanos que el programa ve, como
   atajo antes de la búsqueda.

## Referencias

- ITU-T H.264 (ISO/IEC 14496-10), *Advanced video coding for generic audiovisual services*:
  §7.3.3 (sintaxis de la cabecera de corte), §7.4.2 (semántica de SPS/PPS).
- ISO/IEC 14496-3, *Audio*: §4.4.2 (`raw_data_block`, `id_syn_ele`) y §1.6.2
  (AudioSpecificConfig).
- ISO/IEC 14496-12 (ISO BMFF): átomos `moov`, `mdat`, `stsd`; ISO/IEC 14496-15 (`avcC`).
- untrunc: <https://github.com/anthwlock/untrunc>, <https://github.com/ponchio/untrunc>.
- djifix: <http://www.live555.com/djifix/>.
- Estado del arte completo: [artículo 0](_investigacion_estado_del_arte.md).
