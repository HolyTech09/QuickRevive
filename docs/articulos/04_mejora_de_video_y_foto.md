# Mejora de video y foto: clásico, Real-ESRGAN y RealBasicVSR

**Español** · [English](../en/04_video_and_photo_enhancement.md)

*Serie técnica de QuickRevive, artículo 4.*

## Resumen

QuickRevive agranda videos y fotos viejos (cámaras de fotos, videocámaras DV/VHS digitalizadas,
celulares antiguos) hasta 1080p o 4K, todo en el equipo del usuario, sin red. Ofrece tres vías con
costes muy distintos: una cadena **clásica** de filtros de ffmpeg (desentrelazado `bwdif`,
eliminación de ruido `hqdn3d`, Lanczos a píxeles cuadrados con matriz BT.709 y nitidez adaptativa
`cas`), una **IA de imagen** (Real-ESRGAN `realesr-general-x4v3` en ONNX, por teselas con solape,
con «devolución de textura» del agrandado Lanczos) y una **IA de video** (RealBasicVSR, convertido
a cinco grafos ONNX sin PyTorch, con propagación recurrente bidireccional entre cuadros). La
velocidad declarada en la interfaz es ×0.9, ×9 y ×100 la duración del video (640×480 → 4K, GTX 1650).
Formalizamos por qué un filtro lineal no puede inventar detalle, describimos cómo se reparte el
trabajo entre ffmpeg y onnxruntime (DirectML), la vista previa antes/después, el recorte por tramos
y la regla de validación: un resultado es OK solo si se decodifica entero, con la duración y el
tamaño pedidos. Las 38 pruebas de `tests/test_mejorar.py` y `tests/test_mejorar_foto.py` pasan.
No hay métricas de calidad (PSNR, SSIM, LPIPS) medidas: lo dejamos explícito como trabajo futuro.

**Palabras clave:** superresolución, Real-ESRGAN, RealBasicVSR, ONNX, DirectML, Lanczos, CAS,
desentrelazado, ffmpeg, validación de salida.

## 1. Introducción

### 1.1 El problema para el usuario

Un video de 640×480 grabado hace veinte años se ve borroso y con ruido en una pantalla 4K. El
usuario quiere «verlo mejor» sin saber qué es entrelazado, SAR o BT.709, y sin esperar una noche
para descubrir que el resultado no le gusta. Quiere además garantías: que el original no se toque,
que el archivo nuevo se reproduzca entero y que, si eligió un tramo, salga exactamente ese tramo.

### 1.2 Formulación

Sea `x` la imagen ideal de alta resolución (HR) y `y` la observada (LR). El modelo clásico de
degradación es

```
y = D_s(H x) + n          (1)
```

con `H` un desenfoque (óptica, movimiento, filtro antialias del sensor), `D_s` un submuestreo de
factor `s` y `n` ruido (térmico, grano de cinta) más el error de cuantización de la compresión
(bloques JPEG/MPEG). En video real hay además entrelazado: cada cuadro son dos campos tomados en
instantes distintos, y `D_s` actúa en vertical con fase alterna.

Agrandar es estimar `x` a partir de `y`. El operador `A = D_s H` es de N_HR filas a N_LR columnas
con `N_LR = N_HR / s²`; su núcleo tiene dimensión al menos `N_HR (1 − 1/s²)` (para `s = 4`, el 94 %
del espacio). Toda `x' = x + z` con `z ∈ ker(A)` explica igual de bien la observación. Hace falta,
por tanto, una información **a priori** para elegir una solución.

**Por qué un filtro no inventa detalle.** Un interpolador lineal invariante (bilineal, bicúbico,
Lanczos-3) produce `x̂ = U_s y = Σ_k y[k] · L(t − k)`. Su espectro es el de `y` (periódico, limitado a
la banda de Nyquist de la rejilla LR, |ω| < π/s en la rejilla HR) multiplicado por la respuesta de
`L`, que es aproximadamente un paso bajo de esa misma banda. Las frecuencias por encima de π/s en HR,
que es donde vive el «detalle 4K», salen casi nulas: el filtro elige siempre la solución de menor
energía de alta frecuencia. La nitidez posterior (`cas`) multiplica frecuencias que **ya existen**
(realza bordes de forma adaptativa al contraste local) pero tampoco crea información fuera de la
banda. Por eso la propia aplicación lo dice al usuario cuando agranda más de ×2 con el método
clásico (`mejorar.py:_resumen`: «agrandar no inventa detalle»).

En fotos la IA solo actúa si hay que agrandar (`mejorar_foto.py`: `if ia and agrandar`). Una foto de
cámara que ya llega al tamaño pedido (por ejemplo 4000×3000 a 4K) conserva su tamaño y solo se le
quita ruido, así que IA y clásico salen casi iguales. La vista previa devuelve el tamaño original
(`ancho_original`, `alto_original`) y la interfaz avisa de este caso en lugar de dejar que el usuario
busque una diferencia que no existe.

**Qué hace una red.** Una red de superresolución aprende `f_θ(y) ≈ argmax_x p(x | y)` (o algo entre
la media y la moda, según la pérdida) a partir de pares sintéticos `(x, y)` generados con
degradaciones como (1). El *a priori* son los datos de entrenamiento: la red **sí** rellena la
banda alta, con texturas verosímiles, no necesariamente verdaderas. En video, varios cuadros
`y_{i−k..i+k}` del mismo objeto en posiciones subpíxel distintas aportan observaciones
independientes de `x_i`: la propagación temporal reduce la parte del núcleo que hay que adivinar.

### 1.3 Contribuciones

1. Una cadena clásica completa y probada (desentrelazado detectado, limpieza, píxeles cuadrados,
   BT.709, nitidez) que es la línea base de coste ×0.9.
2. Real-ESRGAN x4 en un solo grafo ONNX que incluye conversiones y «devolución de textura», para que
   la GPU (DirectML) haga todo el trabajo del cuadro; con prueba de equivalencia contra la versión
   por procesador.
3. RealBasicVSR convertido a ONNX **sin PyTorch**, partido en cinco piezas con el bucle temporal en
   Python, procesado por tramos con solape y tamaño de tramo según la RAM libre.
4. Vista previa de un cuadro con el método elegido, tramos exactos y una regla de validación común.

## 2. Trabajo relacionado

Resumen de `docs/articulos/_investigacion_estado_del_arte.md`, sección 4 (datos de GitHub a
2026-12-03).

| Proyecto | URL | Licencia | Relación con QuickRevive |
|---|---|---|---|
| Real-ESRGAN | https://github.com/xinntao/Real-ESRGAN | BSD-3-Clause | Origen del modelo `realesr-general-x4v3`; sus opciones `--tile`, `--tile_pad`, `--outscale` inspiran las teselas con solape y el ajuste final al tamaño. |
| RealBasicVSR | https://github.com/ckkelvinchan/RealBasicVSR | Apache-2.0 | Origen de la IA de video; su `--max-seq-len` equivale a nuestros tramos. Sin mantenimiento desde 2023-06. |
| MMagic (antes mmediting) | https://github.com/open-mmlab/mmagic | Apache-2.0 | De ahí viene la definición de la red (`flow_warp`, `ResidualBlocksWithInputConv`), que reimplementamos como grafo ONNX. Depende de mmcv, pesado en Windows. |
| Video2X | https://github.com/k4yt3x/video2x | **AGPL-3.0** | Tubería en streaming sin cuadros en disco y RIFE para interpolar. Solo se tomó la idea (tuberías `rawvideo`), no el código. Requiere Vulkan. |
| Upscayl | https://github.com/upscayl/upscayl | **AGPL-3.0** | UX de un botón y vista previa con deslizador. Modelos comunitarios (UltraSharp, Remacri), varios **CC BY-NC-SA** (no comerciales). |
| chaiNNer / spandrel | https://github.com/chaiNNer-org/chaiNNer · https://github.com/chaiNNer-org/spandrel | GPL-3.0 / MIT | Cadenas de nodos; spandrel separa arquitecturas permisivas de las no comerciales (`spandrel_extra_arches`). |
| Real-CUGAN | https://github.com/bilibili/ailab | sin licencia clara | Niveles de denoise discretos; orientado a anime. |
| API-ReescaladoMejora | https://github.com/davichos2/API-ReescaladoMejora | **sin licencia** | Prototipo FastAPI + PyTorch con Real-ESRGAN; aporta la idea de un banco comparativo (PSNR/SSIM, barrido de CRF). No se puede copiar nada. |
| RIFE | (vía Video2X) | — | Interpolación de cuadros; no está implementado en QuickRevive. |

Diferencias principales: QuickRevive no depende de PyTorch, Vulkan ni ncnn (usa onnxruntime con
DirectML, presente en cualquier GPU con Direct3D 12), no escribe cuadros a disco, y valida cada
salida decodificándola entera. A cambio, ofrece un solo modelo de imagen y uno de video, sin
catálogo.

## 3. Método

### 3.1 Análisis del video de entrada

`mejorar.py:_examinar` obtiene ancho, alto, fps, duración y códecs (`reparar_video._info`), lee el
SAR (*sample aspect ratio*) de la línea `Video:` de ffmpeg y el orden de campos (`progressive`,
`top first`…). Si el contenedor no lo declara, `mejorar.py:_entrelazado` corre el detector `idet`
sobre los primeros 300 cuadros y declara entrelazado si `TFF + BFF > max(10, progresivos)`. ffmpeg
puede imprimir el resumen más de una vez (el primero a veces en ceros): se toma el de mayor suma.

### 3.2 Tamaño de destino

`mejorar.py:tamano_destino(ancho, alto, sar, resolucion)`:

```
ancho_real = ancho · sar_num / sar_den          # píxeles cuadrados (DV 720×480 con SAR 8:9 → 640)
lado = {igual: 0, 1080p: 1080, 4K: 2160}
si lado = 0 o min(ancho_real, alto) ≥ lado:  (w, h) = (ancho_real, alto)       # nunca se achica
si horizontal:  (w, h) = (ancho_real · lado / alto, lado)
si vertical:    (w, h) = (lado, alto · lado / ancho_real)
redondear cada lado al par más cercano (≥ 2)
```

Manda el lado corto, así un celular vertical 720×1280 va a 2160×3840 y no a 1215×2160. Los casos
están fijados en `test_tamano_destino` (8 casos, incluido 854×480 → 1922×1080 por el redondeo a par).

### 3.3 Vía clásica

`mejorar.py:filtros_video` arma, en este orden:

1. `bwdif=mode=send_frame:parity=auto:deint=all`, solo si es entrelazado. Desentrelazado de
   «Bob Weaver»: un cuadro de salida por cuadro de entrada, interpolando el campo que falta con
   información espacial y temporal.
2. `hqdn3d=3:2.5:4:3` si se pide limpiar: suavizado espacial (luma 3, croma 2.5) y temporal
   (luma 4, croma 3). El temporal es el que más quita grano; los valores son moderados «para no dejar
   estelas» (comentario en el código). No hay barrido de parámetros medido.
3. `scale=w:h:flags=lanczos+accurate_rnd+full_chroma_int:out_range=tv`, más
   `out_color_matrix=bt709` si el destino es HD (alto ≥ 720 o ancho ≥ 1280). El SD usa BT.601; si
   no se convierte la matriz al pasar a HD, los colores (sobre todo pieles y verdes) se desplazan
   en cualquier reproductor que asuma BT.709 para HD. La salida se etiqueta igual
   (`_args_salida`: `-colorspace/-color_primaries/-color_trc bt709`, `-color_range tv`).
4. `cas=strength=0.45` si el tamaño cambió (*Contrast Adaptive Sharpening*).
5. `setsar=1,format=yuv420p`.

Sonido: `mejorar.py:filtros_audio` (`adeclick`, `highpass=70`, `afftdn`, `dynaudnorm`, 48 kHz) y,
si el original es de 8-16 kHz, la réplica de banda de `core/agudos.py`. Ambos se tratan en el
artículo 05; aquí solo importa que el sonido preparado entra como segunda entrada del codificador
en las tres vías.

### 3.4 IA de imagen: Real-ESRGAN x4 por teselas

Cadena (`mejorar_ia.py:mejorar`), sin archivos intermedios:

```
ffmpeg (decodifica, -hwaccel auto, tramo, bwdif/hqdn3d, píxeles cuadrados, rgb24) ─pipe→
  Python: por cada cuadro distinto del anterior → agrandar_cuadro (x4) [+ textura]
─pipe→ ffmpeg (rawvideo x4 → Lanczos al destino, BT.709, codificador) + sonido
```

Los filtros previos son los de la vía clásica sin escalar (`filtros_video(..., escalar=False)`),
con el final `setsar=1,format=yuv420p` sustituido por `scale=w0:alto,setsar=1,format=rgb24`, donde
`w0` es el ancho a píxeles cuadrados. ffmpeg repite cuadros para mantener la velocidad constante;
`por_cuadro` compara los bytes y no recalcula los repetidos.

**Teselas** (`mejorar_ia.py:agrandar_cuadro`): el cuadro se recorre en bloques de `_TESELA = 512`
píxeles de entrada con `_SOLAPE = 12` píxeles de contexto por lado; de la salida de cada bloque solo
se copia la parte central (×4). Esto acota la memoria de la GPU independientemente del tamaño del
cuadro. La exactitud depende de que el solape cubra el campo receptivo de la red; no lo medimos,
pero `test_ia_teselas_no_dejan_juntas` comprueba con teselas de 96 sobre un cuadro de 200×260 que
la diferencia media contra el cuadro entero es < 2 niveles de 255.

**Devolver textura.** La red alisa texturas finas y de poco contraste (tela, piel, pelo). Sea `y↑ =
Lanczos_×4(y)` y `G_σ` un desenfoque gaussiano con σ = `_RADIO_TEXTURA` = 6 px en la escala ×4. La
salida es

```
x̂ = clip( f_θ(y) + α · (y↑ − G_σ * y↑) , 0, 255 )      α = textura = 0.6 por defecto   (2)
```

es decir, bordes de la red más la banda alta del agrandado clásico (`mejorar_ia.py:devolver_textura`).
Con α = 1 vuelve también el grano; con α = 0, la red sola. `test_ia_devuelve_la_textura_fina` lo
mide sobre una «tela» sintética: la energía de detalle fino (media de |a − G_6 a|) de la red sola es
< 1.0 y con α = 0.6 es más de 3 veces mayor.

**Todo en la GPU.** `herramientas/armar_modelo_ia.py:armar` envuelve el modelo en un grafo con
entrada `uint8 (1, h, w, 3)` y salida `uint8 (1, 4h, 4w, 3)`: conversión a decimales, Real-ESRGAN,
la textura (2) y el recorte. Dos detalles:

- Desenfoque y agrandado son lineales, así que el detalle se calcula en el tamaño original con
  σ/4 (núcleo 4 veces más corto, 16 veces menos píxeles) y después se agranda.
- El agrandado ×4 es una **convolución transpuesta separable** con un núcleo Lanczos-3 de 24
  tomas (`_lanczos_x4`, paso 4, relleno 10, cada fase normalizada a suma 1), porque el `Resize`
  bicúbico de ONNX no lo ejecuta DirectML y caería al procesador («15 veces más lento», según el
  comentario del armador; no hay prueba que lo mida).

`test_modelo_completo_da_lo_mismo_que_por_procesador` comprueba que la diferencia media entre el
grafo completo y `agrandar_cuadro` básico + `devolver_textura` en el procesador es < 1 nivel, y que
con α = 0 difiere a lo sumo 1 nivel de la red sola. `test_modelo_completo_se_puede_rearmar` regenera
el grafo y exige igualdad bit a bit con el de `modelos/`.

Sesión (`mejorar_ia.py:_sesion`): proveedores DirectML o CUDA si están, con
`enable_mem_pattern = False` y ejecución secuencial (requisito de DirectML), y el procesador como
respaldo; si crear la sesión falla, se reintenta solo con CPU.

### 3.5 IA de video: RealBasicVSR

RealBasicVSR = limpieza previa + BasicVSR (propagación bidireccional con alineación por flujo
óptico) + reconstrucción ×4. Para el cuadro `i`, con `c_i` el cuadro limpio y `W(h, f)` la
deformación de un mapa de 64 canales según el flujo `f`:

```
c_i   = C^k(y_i),  repetir C hasta 3 veces mientras 255 · mean|C(c) − c| ≥ 5     (limpiar)
f_i→j = SPyNet(c_i, c_j)                                                       (spynet)
h_i^b = R_b( [c_i, W(h_{i+1}^b, f_i→i+1)] ),  h_n^b = 0                         (paso_atras)
h_i^f = R_f( [c_i, W(h_{i−1}^f, f_i→i−1)] ),  h_{−1}^f = 0                      (paso_adelante)
x̂_i   = PixelShuffle²(conv(h_i^b ⊕ h_i^f)) + Bilineal_×4(c_i) + α · textura(y_i) (reconstruir)
```

**Conversión sin PyTorch** (`herramientas/convertir_realbasicvsr.py:convertir`): lee el `.pth` con
el lector restringido de `convertir_x4plus.leer_pth` (solo acepta tensores; nunca ejecuta código
del archivo), toma los pesos `generator_ema` (los promediados, oficiales para inferencia) y arma
nodo a nodo cinco grafos ONNX (opset 16): `limpiar`, `spynet`, `paso_atras`, `paso_adelante`,
`reconstruir`. El bucle temporal no cabe bien en un grafo estático, así que queda en Python
(`mejorar_vsr.py:Red.tramo`). `flow_warp` de mmediting se reproduce con `GridSample` bilineal,
`align_corners=1` (`Grafo.deformar`); SPyNet hace 5 reducciones a la mitad, por eso cada lado se
rellena a múltiplo de 32 y ≥ 64 (`_a_multiplo`), con reflejo si el relleno es menor que el lado y
repetición del borde si no. `reconstruir` incluye la misma textura (2) que el modo de imagen y sale
ya en `uint8`. `test_ia_video_mide_el_movimiento` comprueba que SPyNet convertido mide un
desplazamiento conocido de (3, 2) px con error de mediana < 0.2 px.

**Tramos con solape** (`mejorar_vsr.py:agrandar_video`). La propagación hacia atrás exige tener
todo el tramo en memoria. El video se procesa en tramos de `L` cuadros con `SOLAPE = 6` cuadros de
contexto a cada lado que se calculan y se descartan. El estado hacia atrás se guarda en `float16`:
`64 · H · W · 2` bytes por cuadro. Con `M` = ¼ de la RAM libre, acotada a [1.5, 4] GB
(`_memoria_disponible`):

```
L = clamp( floor(M / (128 · H · W)) − 2·SOLAPE , 8, 60 )                 (largo_tramo)
```

Para 640×480, `128·H·W` ≈ 39.3 MB; con 1.5 GB salen 26 cuadros por tramo y con 4 GB se llega al
tope de 60. El trabajo extra por solape es `2·SOLAPE / L` (20 % con L = 60, como dice el código;
46 % con L = 26). `test_ia_video_tramos_completos_y_en_orden` (6 casos con una red falsa) comprueba
que salen todos los cuadros, en orden, y que ninguna ventana supera `L + 2·SOLAPE`;
`test_ia_video_tramos_casi_igual_que_de_una_vez` exige que partir en tramos de 4 difiera de
procesar los 14 cuadros juntos en < 2 niveles de media.

La reconstrucción va por teselas de 200 px con 8 de solape (`Red._reconstruir`).

**Coste por cuadro.** Hasta 3 pasadas de `limpiar`, 2 de SPyNet, 2 pasos recurrentes y
`⌈H/200⌉·⌈W/200⌉` teselas de reconstrucción, frente a `⌈H/512⌉·⌈W/512⌉` pasadas de una red compacta
en el modo de imagen. Esto explica el factor ~11 medido entre ambos (§6).

### 3.6 Fotos

`mejorar_foto.py:mejorar_foto` aplica los mismos pasos a una imagen:

- Abre con Pillow; si no puede (p. ej. HEIC), extrae el primer cuadro con ffmpeg (`_abrir`).
- Gira según la orientación EXIF (`ImageOps.exif_transpose`), pone la etiqueta 0x0112 = 1 para que
  no se vuelva a girar, y aplana la transparencia sobre blanco.
- Clásico: `hqdn3d=3:2.5:0:0` (sin componente temporal), Lanczos y `cas=0.5`, en ffmpeg (`_filtrar`).
- IA (también si se pidió IA de video, que no aplica a una imagen suelta): `hqdn3d`, Real-ESRGAN ×4
  con textura y Lanczos (Pillow) al tamaño final.
- Guarda JPEG calidad 95 sin submuestreo de croma (`subsampling=0`) **con el EXIF original**, o PNG
  si el original era PNG/TIFF/BMP. Si la foto ya es mayor que el destino, no se toca su tamaño.

### 3.7 Tramos

`mejorar.py:ajustar_tramo` recorta `inicio/fin` a la duración, anula el tramo si equivale al video
entero (inicio < 0.05 s y fin ≥ duración − 0.05 s) y rechaza tramos de menos de 0.5 s.
`mejorar.py:args_tramo` produce `-ss inicio -t (fin − inicio)` y se coloca **antes de cada `-i`**:
la del video, la del sonido en el codificador de la vía IA y la que prepara los agudos. Puesto
antes de `-i`, `-ss` busca en la entrada; como todo se recodifica, ffmpeg decodifica desde el
fotograma clave anterior y descarta hasta el instante pedido, así que el corte es exacto y no se
pierde la sincronía. La duración esperada para validar pasa a ser la del tramo y el nombre lleva el
sufijo (`video_mejorado_0m01-0m03.mp4`).

### 3.8 Codificación y decodificación por GPU

- Decodificación: `-hwaccel auto` solo para H.264, HEVC, MPEG-2, VP9 y AV1
  (`mejorar.py:decodificar_en_gpu`); si la GPU no puede, ffmpeg vuelve solo al procesador.
- Codificación (`mejorar.py:_codificador_gpu`): se prueban en orden `h264_nvenc` (`-preset p6 -rc vbr
  -cq 19`), `h264_amf` (`-rc cqp -qp_i 18 -qp_p 20`) y `h264_qsv` (`-global_quality 20`) codificando
  0.2 s de gris 1280×720 a la nada; el primero que termina con código 0 queda en caché para el
  proceso. Si ninguno funciona: `libx264 -preset medium -crf 18`. En la vía clásica, si la salida
  con GPU queda vacía (p. ej. un tamaño no admitido), se repite toda la pasada con el procesador.

### 3.9 Regla de validación

Común a las tres vías (`mejorar.py:mejorar_video`, tras `reparar_video._validar`, que decodifica el
archivo entero a la nada y cuenta cuadros y errores):

```
FALLO    si no se pudo decodificar ningún cuadro (y no se entrega nada)
OK       si duración ≥ esperada − max(0.5 s, 3 %)        (reparar_video._tolerancia)
            y (ancho, alto) = destino
            y hay pista de sonido cuando el original la tenía
            y la decodificación no dio errores
PARCIAL  en cualquier otro caso, con el motivo en el detalle
```

Para fotos: OK si el archivo guardado se vuelve a abrir y su tamaño es el pedido. El original solo
se lee; el resultado se arma en una carpeta temporal y se mueve con `os.rename` a un nombre libre
(`reparar_video._entregar`), que en Windows falla si el destino existe: nunca sobrescribe.

## 4. Implementación

| Pieza | Archivo:función |
|---|---|
| Opciones, tramo, tamaño, filtros, GPU, validación | `recuperador/core/mejorar.py`: `OpcionesMejora`, `ajustar_tramo`, `args_tramo`, `_examinar`, `_entrelazado`, `tamano_destino`, `filtros_video`, `filtros_audio`, `decodificar_en_gpu`, `_codificador_gpu`, `_args_salida`, `mejorar_video` |
| Real-ESRGAN, teselas, textura, tubería | `recuperador/core/mejorar_ia.py`: `_sesion`, `es_completo`, `agrandar_cuadro`, `devolver_textura`, `mejorar` |
| RealBasicVSR | `recuperador/core/mejorar_vsr.py`: `Red._limpiar`, `Red._reconstruir`, `Red.tramo`, `largo_tramo`, `agrandar_video` |
| Fotos | `recuperador/core/mejorar_foto.py`: `_abrir`, `_filtrar`, `mejorar_foto` |
| Vista previa | `recuperador/core/vista_previa.py`: `vista_previa`, `vista_previa_foto`, `fotograma`, `informacion` |
| Grafo con textura | `herramientas/armar_modelo_ia.py`: `armar`, `_lanczos_x4`, `_gauss` |
| Conversión RealBasicVSR | `herramientas/convertir_realbasicvsr.py`: `Grafo`, `limpiar`, `spynet`, `paso`, `reconstruir`, `convertir` |
| Interfaz (estimación de tiempo) | `interfaz/src/secciones/Mejorar.tsx`: `RITMO`, `POR_FOTO` |

Modelos en `modelos/`: `realesr-general-x4v3.onnx` y `realesr-general-x4v3-textura.onnx` (unos
4.9 MB cada uno) y `modelos/realbasicvsr/*.onnx` (cinco piezas, unos 25 MB). La aplicación no
descarga nada: si faltan, `motivo_no_disponible()` devuelve un texto para el usuario y el trabajo
termina en FALLO sin dejar archivos (`test_ia_sin_modelo_lo_explica`,
`test_ia_video_sin_modelos_lo_explica`).

**Vista previa** (`vista_previa.py:vista_previa`). Toma un cuadro (por defecto al 40 % de la
duración), lo pasa por el método elegido y devuelve dos JPEG al tamaño final para comparar con una
cortina arrastrable y verlos al 100 % (captura: `docs/captura_mejorar_web.png`, de un video
sintético). El «antes» es el original sin limpiar, a píxeles cuadrados, agrandado con bicúbico. El
«después» usa exactamente las mismas funciones que el trabajo real: `filtros_video` para el
clásico; `agrandar_cuadro` (+ textura) para la IA; y para la IA de video, `Red.tramo` sobre 7
cuadros (`_VECINOS = 3` a cada lado). La sesión de ONNX y la red de video se guardan en caché entre
vistas previas. Para fotos, `vista_previa_foto` mejora la foto entera en una carpeta temporal.

## 5. Evaluación

### 5.1 Preguntas

- P1. ¿Cada vía produce un archivo que se decodifica entero, con el tamaño, la duración y el sonido
  correctos, sin tocar el original?
- P2. ¿Las aproximaciones de ingeniería (teselas, tramos, grafo completo en GPU) cambian el
  resultado respecto a la versión «ideal»?
- P3. ¿La devolución de textura hace lo que dice?
- P4. ¿Cuánto tarda cada vía?

### 5.2 Montaje

Las pruebas generan los videos con ffmpeg (`testsrc2` con `noise=alls=12:allf=t`, MJPEG, sonido de
440 Hz más ruido blanco a 8 kHz y 8 bits, imitando una cámara de fotos vieja), y las fotos con
Pillow (rayas y un círculo). Nada de material personal. Reproducir con:

```
python -m pytest -q tests/test_mejorar.py tests/test_mejorar_foto.py
python -m pytest -q tests/test_web.py -k "vista_previa or tramo or fotos"
```

Resultado en el equipo de desarrollo: **38 pasadas** (34 en `test_mejorar.py`, contando las
parametrizaciones, y 4 en `test_mejorar_foto.py`) en 34 s, con los modelos presentes (si faltan,
las pruebas de IA se saltan con `skipif`), y **3 pasadas** de la interfaz (vista previa de video al
tamaño final, tramo desde la interfaz, foto y su vista previa).

### 5.3 Resultados

| Pregunta | Prueba | Qué se comprueba |
|---|---|---|
| P1 | `test_clasico_a_1080p_con_sonido_restaurado` | 320×240 → 1440×1080, H.264, BT.709, AAC 48 kHz, duración ±0.2 s, sin errores al decodificar, MD5 del original intacto, sin restos en la carpeta |
| P1 | `test_entrelazado_se_detecta_y_se_quita` | 720×576 entrelazado TFF detectado por `idet`; progresivo no; el detalle lo menciona |
| P1 | `test_sin_sonido_y_mkv`, `test_nunca_sobrescribe`, `test_no_video_o_ilegible`, `test_cancelar_no_deja_nada` | MKV sin audio; `_1` si el nombre existe; FALLO con explicación; cancelar no deja archivos |
| P1 | `test_ia_agranda_y_reconstruye`, `test_ia_video_agranda_con_sonido` | 160×120 → 1440×1080 con AAC, OK, sin errores |
| P1 | `test_mejorar_solo_un_tramo[clasico/ia]`, `test_tramo_se_ajusta_al_video` | tramo 1.0-2.6 s → duración 1.6 ± 0.15 s, nombre `_0m01-0m03`, reglas de `ajustar_tramo` |
| P1 | 4 pruebas de fotos | EXIF conservado y girado (1080×1440, orientación 1), PNG sigue PNG, foto grande no se agranda, IA 1440×1080 sin pisar |
| P2 | `test_ia_teselas_no_dejan_juntas` | teselas de 96 vs entero: diferencia media < 2/255 |
| P2 | `test_modelo_completo_da_lo_mismo_que_por_procesador` | GPU vs CPU: diferencia media < 1/255 |
| P2 | `test_ia_video_tramos_casi_igual_que_de_una_vez` | tramos de 4 vs 14 juntos: < 2/255; tamaño no múltiplo de 32 sale exacto (280×360) |
| P2 | `test_ia_video_mide_el_movimiento` | flujo de SPyNet ONNX: error de mediana < 0.2 px |
| P3 | `test_ia_devuelve_la_textura_fina` | detalle fino: red sola < 1.0; con α = 0.6, > 3 veces más; α = 0 no cambia nada |

Además, `test_limpiar_sonido_baja_el_siseo` mide que la energía por encima de 2 kHz baja más de
6 dB con la limpieza de sonido (detalle en el artículo 05).

**P4, velocidad.** Cifras del repositorio, todas con una GTX 1650 y video de 640×480 a 4K:

| Vía | Veces la duración | Fuente |
|---|---|---|
| Clásico | ×0.9 | `interfaz/src/secciones/Mejorar.tsx`, constante `RITMO` («medido con video de 640×480 a 4K») |
| IA de imagen (grafo completo en GPU) | ×9 | `README.md` («un minuto de video ≈ 9 min»), `RITMO` |
| IA de video | ×96 solo la red (3.2 s por cuadro); ~×100 con decodificar, comprimir y sonido | `docs/DISENO.md` (sección «Mejorar videos»), docstring de `mejorar_vsr.py` |

Coherencia: 3.2 s/cuadro × 30 cuadros/s = 96 s por segundo de video; ×100 / ×9 ≈ 11, el factor
que citan `mejorar.py` y `mejorar_vsr.py`. Para fotos de unos 640×480, la interfaz estima 1 s
(clásico) y 4 s (IA) (`POR_FOTO`). **Estas mediciones no tienen un guion reproducible en el
repositorio**: son tiempos anotados durante el desarrollo, de una sola máquina. Tampoco se midió
el tiempo sin GPU (el README dice «varias veces más», sin cifra).

**Calidad.** No hay PSNR, SSIM, LPIPS ni métricas sin referencia (NIQE, BRISQUE) medidas. La
única medida de calidad es la de textura de P3, sobre una imagen sintética.

## 6. Discusión

### 6.1 Fallos y lecciones

- **La IA sola deja «cara de cera».** Real-ESRGAN borra texturas finas de poco contraste; la prueba
  de P3 lo cuantifica (detalle fino < 1.0). Lección: medir la banda alta, no solo mirar bordes. La
  solución (2) es barata y controlable con un solo número.
- **DirectML no ejecuta todo ONNX.** El `Resize` bicúbico cae al procesador y arrastra el grafo. Se
  sustituyó por una convolución transpuesta con núcleo Lanczos. Lección: comprobar en qué proveedor
  corre cada nodo antes de dar por bueno un grafo «en GPU».
- **ffmpeg imprime el resumen de `idet` varias veces**, el primero a veces en ceros: tomar el primero
  hacía creer que nada era entrelazado. Se toma el de mayor suma.
- **El tamaño de la IA no coincide con el destino.** ×4 de 640×480 da 2560×1920; el 4K a píxeles
  cuadrados es 2880×2160, así que el último 12.5 % lo pone Lanczos (en ffmpeg para video, en
  Pillow para fotos). En 1080p ocurre lo contrario: se reduce de 2560 a 1440 de ancho.
- **Documentación desfasada.** `docs/DISENO.md` (firma de `OpcionesMejora`) todavía dice
  `metodo="clasico"|"ia"`, sin `ia_video`. El código y las pruebas mandan.

### 6.2 Red flags

- **Licencias.** Video2X y Upscayl son AGPL-3.0: no se copió código, solo ideas (tuberías en
  streaming, vista previa con deslizador). chaiNNer es GPL-3.0. Varios modelos comunitarios
  (UltraSharp, Remacri…) son CC BY-NC-SA, no comerciales; spandrel los separa en
  `spandrel_extra_arches`. API-ReescaladoMejora no tiene licencia. GFPGAN (`--face_enhance`) tiene
  licencias de pesos mixtas. Los modelos que usa QuickRevive vienen de proyectos BSD-3 (Real-ESRGAN)
  y Apache-2.0 (RealBasicVSR); la licencia de los datos de entrenamiento no se revisó aquí.
- **La vía IA no reintenta con el procesador si el codificador por GPU falla.** `mejorar_video`
  pasa `_args_salida(..., True)` a `mejorar_ia.mejorar` y no hay segunda pasada como en la vía
  clásica; el fallo se detectaría al validar (FALLO o PARCIAL), pero se pierde el trabajo de la red.
- **Leer `.pth` es ejecutar pickle.** Se evitó con un *unpickler* restringido que solo construye
  tensores (`convertir_x4plus.leer_pth`); aun así, la conversión es una herramienta de desarrollador,
  no algo que la aplicación haga con archivos del usuario.
- **Textura inventada.** Lo que añade la red es verosímil, no verdadero; para material con valor
  documental la vía clásica es la honesta. La aplicación lo dice en el detalle del resultado.

### 6.3 Green flags

- El original solo se lee (MD5 comprobado), nunca se sobrescribe, cancelar no deja restos.
- Pruebas de equivalencia para cada aproximación (teselas, tramos, grafo completo, grafo rearmado
  bit a bit).
- Sin red y sin PyTorch: onnxruntime + numpy en ejecución; `onnx` solo para armar modelos.
- Tubería en memoria (`rawvideo` por pipes): no se escriben cuadros a disco.
- Vista previa con las mismas funciones que el trabajo real, al tamaño final.

### 6.4 Caminos descartados y variantes

- **PyTorch / mmcv en ejecución**: descartado por tamaño y por dificultad en Windows; se convierte
  a ONNX una vez (artículo de estado del arte, §4.2).
- **Escribir cuadros a PNG** (como hacía Video2X antes de su v6 y muchos guiones): descartado por
  disco y tiempo.
- **RealBasicVSR en un único grafo**: el bucle temporal y el estado de tamaño variable lo hacen
  incómodo en ONNX estático; se partió en cinco piezas con el bucle en Python.
- **`RealESRGAN_x4plus`** (RRDBNet, 23 bloques): existe el conversor
  (`herramientas/convertir_x4plus.py`), pero la aplicación usa `realesr-general-x4v3`, más pequeño.
  No hay comparación de calidad ni de tiempo entre ambos en el repositorio.
- **Variante: modelo básico + textura en CPU.** Se mantiene como respaldo cuando no está el grafo
  completo (`es_completo` mira si la entrada es `uint8`).

## 7. Amenazas a la validez y limitaciones

- **Sin métricas de calidad.** Las pruebas verifican integridad, tamaño, duración, equivalencia
  entre implementaciones y una medida de textura; no que el resultado «se vea mejor». La afirmación
  de que la IA de video recupera rasgos (letreros, caras) viene de la literatura de RealBasicVSR y
  de inspección visual, no de una medición propia.
- **Datos sintéticos.** `testsrc2` con ruido y Pillow con rayas no reproducen el ruido de cinta, el
  *dropout* de VHS ni los bloques de MPEG-2 reales. Los umbrales (`hqdn3d=3:2.5:4:3`, `cas` 0.45 /
  0.5, α = 0.6, σ = 6) no salen de un barrido medido.
- **Velocidad de una sola máquina** (GTX 1650), sin guion de medición, sin varianza y con una sola
  resolución de entrada. La estimación de la interfaz es lineal en la duración.
- **Vista previa aproximada para IA de video**: con 7 cuadros la propagación ve mucho menos contexto
  que en un tramo de 26-60 (+12) cuadros; el cuadro de la vista previa puede verse algo peor que en
  el resultado final. Además, el «antes» usa bicúbico y no Lanczos, así que la comparación con el
  clásico no es exactamente «Lanczos sin limpiar frente a Lanczos limpio».
- **Campo receptivo no medido**: el solape de 12 px (imagen) y 8 px (reconstrucción de video) se
  validó solo empíricamente (< 2/255 de media), no frente al radio teórico de las redes.
- **La validación no mide calidad perceptiva** ni sincronía fina audio-video; solo duración
  (tolerancia max(0.5 s, 3 %)), tamaño, presencia de sonido y errores de decodificación.

## 8. Trabajo futuro

1. **Banco de calidad reproducible** (idea de API-ReescaladoMejora): degradar con (1) videos y fotos
   de dominio público o sintéticos, medir PSNR/SSIM/LPIPS contra el original y NIQE/BRISQUE sin
   referencia, junto con tiempo y tamaño, para las tres vías y para varios α.
2. **Guion de velocidad** que reproduzca ×0.9 / ×9 / ×100 con varianza, varias resoluciones y sin GPU.
3. **Reintento con libx264 en la vía IA** cuando el codificador por GPU falle.
4. **Control de denoise de `realesr-general-x4v3`** (mezcla de pesos `w = dn·w1 + (1−dn)·w2`, como
   el `-dn` de Real-ESRGAN) junto al deslizador de textura.
5. **Escala de salida según destino**: usar ×2 cuando el destino sea 1080p desde 640×480, en vez de
   ×4 y reducir.
6. **RIFE en ONNX** para subir de 15 a 30 fps y rellenar cuadros perdidos por la reparación
   (idea de Video2X; reimplementar, AGPL).
7. **Paso DeJPEG** (FBCNN o SCUNet, comprobando licencias) antes de agrandar fotos reparadas.
8. **Tramo de VSR según VRAM** (DXGI) además de RAM, y vista previa de IA de video con más vecinos.
9. **Selector de GPU** en equipos con gráfica integrada y dedicada.

## 9. Referencias

- Wang, X. et al. *Real-ESRGAN: Training Real-World Blind Super-Resolution with Pure Synthetic
  Data*, ICCVW 2021. Código: https://github.com/xinntao/Real-ESRGAN (BSD-3-Clause).
- Chan, K. C. K. et al. *BasicVSR: The Search for Essential Components in Video Super-Resolution and
  Beyond*, CVPR 2021; *Investigating Tradeoffs in Real-World Video Super-Resolution*
  (RealBasicVSR), CVPR 2022. Código: https://github.com/ckkelvinchan/RealBasicVSR (Apache-2.0),
  https://github.com/open-mmlab/mmagic (Apache-2.0).
- Ranjan, A., Black, M. J. *Optical Flow Estimation using a Spatial Pyramid Network* (SPyNet),
  CVPR 2017.
- Video2X: https://github.com/k4yt3x/video2x (AGPL-3.0).
- Upscayl: https://github.com/upscayl/upscayl (AGPL-3.0).
- chaiNNer / spandrel: https://github.com/chaiNNer-org/chaiNNer (GPL-3.0),
  https://github.com/chaiNNer-org/spandrel (MIT).
- API-ReescaladoMejora: https://github.com/davichos2/API-ReescaladoMejora (sin licencia).
- Documentación de filtros de ffmpeg: `bwdif`, `hqdn3d`, `scale`, `cas`, `idet`
  (https://ffmpeg.org/ffmpeg-filters.html).
- ONNX Runtime, proveedor DirectML: https://onnxruntime.ai/docs/execution-providers/DirectML-ExecutionProvider.html
- QuickRevive: `docs/DISENO.md` (sección «Mejorar videos»), `README.md` (sección «Mejorar»),
  `docs/articulos/_investigacion_estado_del_arte.md` (§4), artículo 05 (sonido).
