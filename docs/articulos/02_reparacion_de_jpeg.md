# Reparación de JPEG: fotos truncadas, sin cabecera o con datos rotos a mitad

**Español** · [English](../en/02_jpeg_repair.md)

*Serie técnica de QuickRevive, artículo 2.*

## Resumen

Una foto JPEG recuperada de una tarjeta SD llega a menudo cortada, con la cabecera destruida
(un sector ilegible justo al principio), con huecos de ceros dentro de los datos comprimidos o
con basura delante. QuickRevive trata la reparación como un problema de **selección entre
candidatos**: a partir de los bytes dañados genera un conjunto finito de JPEG completos
(cabecera propia rescatada, cabecera de una foto de referencia o donante, cabecera genérica con
dimensiones deducidas, escaneo resincronizado en los marcadores RST, vista previa incrustada),
evalúa cada uno con un oráculo de decodificación (Pillow/libjpeg más ffmpeg y comprobaciones
estructurales propias) y se queda con el de mayor clave lexicográfica (estado, fracción
legible). La pieza más original es la **deducción del tamaño y del submuestreo sin cabecera**:
se decodifica el escaneo a 1/8 de resolución como una tira de brillos por MCU y se busca el
periodo con el que la tira mejor casa consigo misma. En imágenes sintéticas de 640x480 a
2000x1500 la deducción acierta el ancho exacto y la altura redondeada al múltiplo del MCU
(p. ej., 800x600 sale 800x608) en 0,16-1,05 s por foto. El resultado nunca se declara OK si
no decodifica completo y sin daño oculto. Hay 58 + 23 pruebas automáticas que lo cubren.

**Palabras clave:** JPEG, reparación de cabecera, tablas Huffman, matrices de cuantización,
marcadores de reinicio, MCU, vista previa EXIF, recuperación forense.

## 1. Introducción

**El problema para el usuario.** «La foto no abre», «sale media gris», «sale con colores raros»
o «el programa dice que no es una imagen». En tarjetas SD las causas típicas son: archivo
truncado (la FAT apuntaba a menos clusters de los que tenía), primer sector ilegible (se pierde
la cabecera y con ella las tablas), sectores a cero en medio (copia de una tarjeta con zonas
ilegibles) y bytes ajenos delante (carving que empezó antes de tiempo).

**El problema formal.** Sea `x ∈ Σ*` (Σ = bytes) el archivo dañado y `I` la imagen original
desconocida. Buscamos un JPEG `y` que (i) un decodificador estándar acepte, (ii) maximice la
fracción de `I` que se reproduce fielmente y (iii) venga acompañado de un estado honesto:
`OK` solo si `y` decodifica completo sin daño detectable, `PARCIAL` con un porcentaje cuando
hay pérdida, `FALLO` si no hay nada rescatable. Como `I` no se conoce, la fidelidad se aproxima
con señales observables (decodifica en modo estricto, filas reales frente a relleno liso,
marcadores en orden, ausencia de relleno de ceros o 0xFF).

**Contribuciones.**

1. Una cascada de reparación con oráculo único y regla de decisión explícita
   (`reparar_imagen.py:_Cand.clave`, `_analizar_jpeg`).
2. Rescate de tablas y SOF propios entre la basura, validados (DQT sin ceros, DHT que cumple la
   desigualdad de Kraft, SOF coherente) y excluyendo la miniatura EXIF
   (`_rescatar_segmentos`, `_dqt_valido`, `_dht_valido`).
3. Deducción del ancho, el alto, el submuestreo y el intervalo de reinicio sin cabecera, usando
   solo Pillow como decodificador (`_secuencia_mcu`, `_mejor_ancho`, `_deducir`).
4. Resincronización en RST con renumeración y relleno de intervalos perdidos (`_resincronizar`).
5. Detección de daño que libjpeg no reporta (`_dano_oculto`) para no dar como `OK` una foto
   con un sector a ceros dentro.
6. Rescate de la vista previa incrustada más grande que esté sana, con la orientación EXIF de
   la foto (`_mejor_vista`, `_cand_vista`, `vista_previa_incrustada`).

## 2. Trabajo relacionado

El artículo 0 ([estado del arte](_investigacion_estado_del_arte.md)) revisa 27 proyectos; aquí
solo los que tocan JPEG.

| Proyecto | Qué hace | Relación con QuickRevive |
|---|---|---|
| KeeeX/jpegfix (MIT) | Busca los bloques esenciales, maneja inicio y final faltantes; excluye la miniatura al buscar el escaneo principal y la devuelve si el principal no sirve | Misma idea de exclusión de la miniatura (`_rescatar_segmentos` empieza tras el último EOI anterior al SOS; `_analizar_jpeg` descarta un JPEG pequeño contenido en otro mayor) y de vista previa como respaldo |
| albmac/JPEGVisualRepairTool (GPL-3.0) | Reparación **manual** por MCU: insertar/borrar MCU, corregir el DC | No implementado; es trabajo futuro (realineado y corrección de DC). No se copia código (GPL) |
| parsingdata/jpeg-fragments (Apache-2.0), van der Meer et al., DFRWS EU 2024 | Detección determinista del punto de fragmentación por errores de búsqueda Huffman y reglas de sintaxis | QuickRevive **no** tiene decodificador Huffman propio; usa Pillow + ffmpeg. Es el camino natural para un oráculo más fino |
| PhotoRec (GPL-2.0+) | Carving con validador por formato; en JPEG decodifica hasta el primer error | Mismo principio de «validar decodificando»; QuickRevive además repara la cabecera |
| Pal, Sencar y Memon (DFRWS 2008), Sencar y Memon (DFRWS 2009) | Prueba de hipótesis secuencial para el punto de fragmentación; asociar fragmentos sin cabecera a tablas candidatas | Nuestra elección entre cabeceras candidatas es un caso degenerado (un solo fragmento, pocas cabeceras) |
| Garfinkel (DFRWS 2007), *bifragment gap carving* | Probar huecos entre cabecera y pie hasta que el archivo valide | No implementado en la reparación; ver artículo 1 y trabajo futuro |
| JPEG-Repair / guías de disktuna | Cabecera donante, pseudo-decodificador, tipos de corrupción | Base de la técnica de referencia/donante (`docs/INVESTIGACION.md`, §4.4) |

Diferencia principal: las herramientas abiertas revisadas o son manuales (JVRT) o no reparan la
cabecera sin donante. QuickRevive intenta, por este orden, piezas propias, donante y, solo en la
reparación manual, tablas genéricas con dimensiones deducidas.

## 3. Método

### 3.1 Modelo del dato

Un JPEG secuencial (*baseline*) es

```
SOI  {segmento}*  SOS  E  EOI
segmento = FF m  L(2 bytes, incluye a sí mismo)  carga(L-2)
```

| Marcador | Código | Contenido relevante |
|---|---|---|
| SOI / EOI | FFD8 / FFD9 | inicio / fin |
| APP1 | FFE1 | `Exif\0\0` + TIFF: orientación (0x0112), miniatura en IFD1 |
| DQT | FFDB | `Pq|Tq` + 64 (u 128) coeficientes en zigzag; hasta 4 tablas |
| DHT | FFC4 | `Tc|Th` + 16 cuentas `L_1..L_16` + símbolos; hasta 4 DC + 4 AC |
| SOF0/1 | FFC0/C1 | precisión, alto `Y`, ancho `X`, `N_f` componentes `(id, H_i|V_i, Tq_i)` |
| DRI | FFDD | intervalo de reinicio `R` (en MCU) |
| SOS | FFDA | `N_s` componentes `(id, Td|Ta)`, `Ss=0, Se=63, Ah|Al=0` en baseline |
| RST0..7 | FFD0..D7 | cada `R` MCU, ciclo módulo 8; alinean a byte y reinician el predictor DC |

**Datos de entropía `E`.** Cada bloque 8x8 se codifica como un DC diferencial (categoría con
código Huffman + bits) y hasta 63 AC en pares `(run, size)`. Todo `FF` dentro de `E` lleva un
`00` de relleno (*byte stuffing*), de modo que en `E` solo pueden aparecer `FF00` y `FFD0..D7`.

**MCU.** Con `H_max = max H_i`, `V_max = max V_i`, el MCU mide `8·H_max × 8·V_max` píxeles
(8x8 si `N_f = 1`) y la foto tiene `M = ⌈X/(8H_max)⌉·⌈Y/(8V_max)⌉` MCU
(`_Jpeg.mcu`, `_Jpeg.total_mcus`). Con DRI hay `⌈M/R⌉` intervalos y `⌈M/R⌉ − 1` marcadores RST
(`_intervalos`, campo `esperados`).

**Qué se pierde con cada daño.** Sin DQT la imagen sale con contraste y color erróneos (los
coeficientes se escalan mal). Sin DHT el flujo no se puede interpretar. Sin SOF no se conoce el
tamaño ni el submuestreo. Sin SOS no se sabe dónde empieza `E`. El DC es diferencial: un error
en `E` sin RST arrastra el color y desplaza todo lo que sigue.

### 3.2 Formalización como selección entre candidatos

Sea `C(x) = {c_1, …, c_k}` el conjunto de JPEG completos que se pueden construir a partir de `x`
y, opcionalmente, de una referencia `r`. Cada candidato se evalúa con el oráculo
`ev(c) = (estado, f, vista)`, donde `f ∈ [0,1]` es la fracción estimada de la foto que se ve
bien. La clave de orden (`_Cand.clave`) es

```
clave(c) = (2, 1)                     si estado = OK
         = (0, 0.25)                  si c es una vista previa
         = (1, f)   si f ≥ 0.25,  (−1, f)  si f < 0.25      (PARCIAL)
```

y la salida es `y = argmax_{c ∈ C(x)} clave(c)` (`max(cands, key=_Cand.clave)` en
`_analizar_jpeg`). Consecuencia: una vista previa entera gana a un parcial de menos del 25 %,
pero pierde contra cualquier parcial mayor.

**Importante (lo que no es).** El enunciado ideal sería elegir las tablas DQT/DHT/SOF que
**minimizan el número de errores de decodificación**. La implementación no cuenta errores
Huffman (no hay decodificador propio); maximiza la fracción de filas reales y usa el éxito de la
decodificación estricta como restricción dura para `OK`. Es una aproximación más gruesa: dos
cabeceras que decodifican igual de lejos empatan aunque una produzca colores erróneos (ver §6.3).

**Generación de `C(x)`** (`_candidatos_cabecera`, `_probar_jpeg`, `_cand_vista`):

| Familia | Construcción | Penalización |
|---|---|---|
| tal cual / recorte | `x[inicio:]`, con `inicio` la primera firma plausible | ninguna |
| resincronizado | escaneo partido en intervalos RST, rotos sustituidos por vacíos | `f = min(1 − malos/total, filas reales)` |
| «propia» | SOI + APP propios + DQT/SOF/DHT/DRI rescatados + `x[SOS:]` | ninguna |
| «referencia» | piezas propias completadas con las de `r` | ninguna |
| «genérica» | DQT/DHT estándar (o propios) + SOF/DRI deducidos | `OK → PARCIAL` con `f = 0.9`; `f ← 0.9·f`; descarta `f < 0.3` |
| vista previa | JPEG incrustado más grande sano | clave fija `(0, 0.25)` |

Los candidatos de cabecera se prueban en el orden propia → referencia → genérica y la búsqueda
se corta en el primer `OK`. La genérica solo se genera si las piezas propias no están completas
(variable `completo`).

### 3.3 Oráculo de evaluación

`_evaluar_jpeg(d)`:

```
j ← parsear(d);  si no hay SOS o SOF → None
si decodifica en modo estricto:
    (malo, f) ← dano_oculto(d, j)
    si no malo → OK
    si f desconocida → PARCIAL, f = 0.5, medido = False
    si no → PARCIAL(f), forma = "danada"
si no, decodificar tolerante (LOAD_TRUNCATED_IMAGES):
    f ← filas_reales / alto          # franja lisa inferior descontada
    si f < 0.01 → None
    si progresivo y f > 0.99 → f = 0.5, medido = False
    → PARCIAL(min(f, 0.99)), forma = "cortada"
```

`_filas_reales` encuentra por **búsqueda binaria** la mayor franja inferior de color uniforme
(`O(log H)` recortes, cada uno `O(W·n)`), lo que libjpeg deja al rellenar lo que falta.

`_dano_oculto` combina cuatro señales, porque libjpeg decodifica sin protestar un sector a ceros
dentro de `E`:

1. Relleno: 64 bytes `FF` seguidos, o 512 bytes `00` seguidos, salvo que `_ceros_plausibles`
   determine que con las tablas Huffman **de ese archivo** «todo ceros» es un código válido
   (primer símbolo de cada tabla = 0, típico de tablas optimizadas en zonas planas).
2. Marcadores ajenos a RST dentro de `E` (`_intervalos`, `primera_mala`).
3. RST fuera de secuencia o número de intervalos distinto de `⌈M/R⌉`.
4. Segunda opinión de ffmpeg (`_ffmpeg_revisar`): expresiones como `error y=`, `bad vlc`,
   `overread` en su salida de error; `error y=k` da la fila de MCU del primer fallo.

La fracción se estima como el mínimo de las posiciones relativas del primer daño, por bytes o por
filas de MCU según la señal.

### 3.4 Rescate de piezas propias

`_buscar_sos` busca con una expresión regular `FF DA 00 L N_s` (L ∈ {8,10,12,14},
N_s ∈ 1..4), exige `L = 6 + 2N_s`, identificadores distintos, selectores de tabla ≤ 3 y la cola
`00 3F 00` (solo baseline). Entre los primeros 64 candidatos elige el que tiene **más datos de
entropía detrás** (hasta el primer marcador no RST), con un mínimo de 16 bytes; así no confunde
el SOS de la miniatura con el de la foto.

`_rescatar_segmentos` recorre `x[a:SOS]`, con `a` justo después del último EOI anterior al SOS
(lo que salta la miniatura EXIF), y acepta un segmento solo si pasa su validador:

* **DQT** (`_dqt_valido`): `Pq ≤ 1`, `Tq ≤ 3`, longitudes que cierran exactamente y, en tablas de
  8 bits, ningún coeficiente 0 (un cuantizador nulo no existe).
* **DHT** (`_dht_valido`): `Tc ≤ 1`, `Th ≤ 3`, `0 < ΣL_i ≤ 256` y la **desigualdad de Kraft**
  `Σ_{i=1}^{16} L_i·2^{−i} ≤ 1`, condición necesaria para que exista un código prefijo.
* **SOF0/1** (`_leer_sof`): `L = 8 + 3N_f`, `N_f ∈ {1,3,4}`, precisión 8 o 12, `X,Y > 0`,
  `1 ≤ H_i,V_i ≤ 4`, `Tq_i ≤ 3`.
* **DRI**: longitud 4. Se descarta si el escaneo no contiene RST.

`_rescatar_apps` recupera además el APP1 EXIF (validando la cabecera TIFF `II*\0`/`MM\0*`) y los
APP2 ICC, para conservar fecha, orientación y perfil de color.

### 3.5 Deducción sin cabecera: tamaño, submuestreo e intervalo

Si falta el SOF, el único dato es `E`. Idea: decodificar `E` con un SOF **falso** de ancho
conocido y leer el brillo medio de cada MCU **en el orden del archivo**; una foto real es
espacialmente coherente, así que la secuencia de brillos se parece a sí misma desplazada un
ancho de fila.

```
deducir(tablas, E, ids):
  para (h, v) en [(2,2), (2,1), (1,1), (1,2)]   # solo (1,1) si hay 1 componente
      si hay RST y no hay DRI:
          s1 ← secuencia(primer intervalo); s2 ← secuencia(segundo intervalo)
          si |s1| ≠ |s2|: descartar (h,v)
          R ← |s1|                               # MCU por intervalo
      s ← secuencia_mcu(tablas, R, E, h, v)      # brillo por MCU
      (w, nota) ← mejor_ancho(s)
      si nota < 0.6: candidato (nota, X = 8h·w, Y = 8v·⌈|s|/w⌉, R)
  devolver el candidato de menor nota
```

`_secuencia_mcu` construye `SOI + tablas + SOF(alto ≈ 65 500, ancho = 64·8h) + E` y lo
decodifica con `draft("L", …)`, que en libjpeg devuelve directamente la escala 1/8: un píxel por
bloque 8x8. Un `reduce((h, v))` deja un valor por MCU y, como el ancho falso es de 64 MCU, el
orden *raster* coincide con el orden del flujo. Se quita el relleno final (gris o negro).

`_mejor_ancho(s)` usa las primeras 80 000 muestras y, para cada desplazamiento
`τ ∈ [16, min(n/3, 1100)]`, calcula

```
D(τ) = (1/(n−τ)) Σ_i |s_i − s_{i+τ}|,     w = argmin_τ D(τ),     nota = D(w) / mediana_τ D(τ)
```

Se acepta si `nota < 0.6` (el mínimo destaca claramente). Entre hipótesis de submuestreo gana la
de menor nota: una hipótesis errónea desordena los bloques y destruye la periodicidad.

**Complejidad.** Por hipótesis: una decodificación a 1/8 (lineal en `|E|`) más
`O(T·n)` con `T ≤ 1085` desplazamientos y `n ≤ 80 000`, es decir, del orden de 10⁸ restas, pero
hechas en C por `ImageChops.difference`. Cuatro hipótesis como máximo.

**Supuestos del SOF sintético** (`_crear_sof`): el primer componente lleva `(h, v)` y la tabla de
cuantización 0; los demás `1x1` y tabla 1. Es la disposición de las cámaras y de libjpeg; un
JPEG con croma submuestreado de otra forma no se deduce.

**Tablas genéricas** (`_tablas_estandar`): se extraen las DQT y DHT de un JPEG de 16x16 guardado
por Pillow con calidad 90, es decir, las tablas del anexo K escaladas a q = 90 y los Huffman
estándar. Solo se usan para lo que no se rescató.

### 3.6 Resincronización en RST

`_intervalos` parte `E` en tramos separados por RST y marca dañado un tramo que contiene un
marcador ajeno o está vacío. `_resincronizar` reconstruye el escaneo:

```
para cada tramo t con su RST n siguiente:
    añadir t (si está dañado, cuenta como malo)
    falta ← (n − (índice − 1)) mod 8            # intervalos que desaparecieron
    añadir 'falta' tramos vacíos (malos)
si hay EOI y faltan intervalos para llegar a ⌈M/R⌉: insertar vacíos tras el último daño
reescribir RST0..7 consecutivos; f = 1 − malos/total
```

Un tramo vacío entre dos RST hace que libjpeg pinte el intervalo en gris y siga en su sitio, en
lugar de desplazar la imagen. La ambigüedad módulo 8 es inherente al formato: si se pierden más
de 8 intervalos seguidos, la posición solo se corrige si el EOI permite contar el déficit.

### 3.7 Vista previa incrustada

`_mejor_vista` busca hasta 200 apariciones de `FF D8 FF` que cumplan `_jpeg_plausible`, las
cierra con `_fin_jpeg` (recorre segmentos y salta `E` hasta el EOI), las decodifica en modo
estricto, exige al menos 32x32, ordena por área y devuelve la primera de las 6 mayores que pase
`_vista_sana` (sin daño oculto). `_cand_vista` copia la orientación EXIF de la foto principal en
un APP1 nuevo si la vista no la trae. `vista_previa_incrustada` expone esto mismo a la
recuperación de tarjeta, que lo guarda como `<nombre>_vista.jpg`.

### 3.8 Donante automático en la recuperación de tarjeta

`reparar_cabecera` es la variante sin intervención: **nunca usa tablas genéricas**
(`generica=False`). Los donantes son cabeceras de fotos sanas de la misma tarjeta
(`cabecera_donante`: DQT+DHT+SOF+DRI+SOS de una foto baseline de un solo escaneo), indexadas en
`recuperacion.py:_Donantes` (hasta 256 cabeceras distintas, ordenadas por cercanía en la tarjeta;
se prueban 6). Si la foto no conserva su propio SOF, un donante cuyo volumen de datos difiere más
de ×4 se descarta: daría una foto de otro tamaño. Resultados por debajo del 5 % se tratan como
ruido.

## 4. Implementación

Todo en `recuperador/core/reparar_imagen.py` salvo lo indicado.

| Pieza | Funciones |
|---|---|
| Detección por contenido, basura delante, JPEG sin firma | `_detectar`, `_jpeg_plausible`, `_parece_jpeg_danado` |
| Lectura de estructura | `_parsear_jpeg`, `_leer_sof`, `_fin_jpeg`, `_Jpeg` |
| Oráculo | `_abrir`, `_filas_reales`, `_evaluar_jpeg`, `_dano_oculto`, `_relleno_en_escaneo`, `_ceros_plausibles`, `_ffmpeg_revisar` |
| RST | `_intervalos`, `_resincronizar`, `_probar_jpeg` |
| Cabecera | `_buscar_sos`, `_rescatar_segmentos`, `_dqt_valido`, `_dht_valido`, `_rescatar_apps`, `_tablas_estandar`, `_crear_sof`, `_candidatos_cabecera` |
| Deducción | `_secuencia_mcu`, `_mejor_ancho`, `_deducir` |
| Vista previa | `_orientacion`, `_vista_sana`, `_mejor_vista`, `_cand_vista`, `vista_previa_incrustada` |
| Decisión y mensajes | `_Cand.clave`, `_analizar_jpeg`, `_analizar` |
| Escritura validada | `_escribir` (reabre lo escrito; si no decodifica o cambia el tamaño, lo borra y da `FALLO`) |
| API | `reparar_imagen`, `diagnosticar_imagen`, `convertir_imagen`, `medir_foto`, `reparar_cabecera`, `cabecera_donante` |
| Donantes en tarjeta | `recuperacion.py:_Donantes`, `recuperacion.py:_arreglar_inicio` |
| Conversión | `convertir.py:convertir` decide foto/video por contenido y llama a `convertir_imagen`, que es `reparar_imagen` con formato de salida |

Decisiones de diseño verificables en el código:

* **El origen solo se lee** (`_leer` abre en `rb`) y nada se sobrescribe (`tipos.ruta_unica`;
  en tarjeta, apertura con `"xb"`).
* **`LOAD_TRUNCATED_IMAGES` es global en Pillow**: todo cambio va bajo `_candado` y se restaura
  en `finally` (prueba `test_no_cambia_la_bandera_global_de_pillow`).
* **Una foto sana no se recomprime**: si el candidato es el original intacto, se copian los bytes
  (`test_sano_se_copia_sin_recomprimir`).
* **Mismo número en recuperación y reparación**: `medir_foto` reutiliza `_evaluar_jpeg`
  (`test_foto_cortada_dice_el_mismo_porcentaje_al_recuperar_y_al_reparar`).

## 5. Evaluación

### 5.1 Preguntas

* P1. ¿Cada técnica produce el estado correcto (`OK` / `PARCIAL` / `FALLO`) y una salida que
  decodifica en modo estricto con el tamaño esperado?
* P2. ¿Es fiel el porcentaje que se informa?
* P3. ¿Recupera la deducción sin cabecera el tamaño real y en cuánto tiempo?
* P4. ¿Cuánto se aleja el contenido cuando las tablas genéricas no son las originales?

### 5.2 Montaje

Todas las fotos son sintéticas: degradados lineales más ruido con semilla fija, guardadas por
Pillow (fábricas `foto`/`jpg` en `tests/test_reparar_imagen.py` y `hacer_jpeg`/`hacer_exif` en
`tests/test_recuperacion.py`). El daño se inyecta de forma controlada: cabecera a ceros hasta el
SOS, truncado, 9000 bytes a cero en mitad, marcador inválido, tramos RST borrados, 40 bytes con
XOR 0x5A. Entorno de medición: Python 3.14.7, Pillow 12.3.0, Windows 11; una sola ejecución,
sin repeticiones, así que los tiempos son indicativos.

### 5.3 Pruebas automáticas (P1)

```
python -m pytest -q tests/test_reparar_imagen.py     # 58 passed in 7.53s
python -m pytest -q tests/test_rescate_fotos.py      # (con la anterior: 81 passed en 12.10s)
```

`tests/test_reparar_imagen.py` (58 pruebas, incluidas las de PNG, otros formatos y conversión).
Las de JPEG, por técnica:

| Técnica | Pruebas (nombre abreviado) | Qué exigen |
|---|---|---|
| 1 Recorte / extensión | `sano_se_copia_sin_recomprimir`, `basura_al_inicio(_y_al_final)`, `extension_equivocada` | `OK` e idéntica al original |
| 2 Truncado | `jpeg_truncado[simple,rst,exif]`, `jpeg_progresivo_truncado` | `PARCIAL` con 30-70 % para un corte a la mitad; arriba fiel (error < 40); conserva orientación |
| 3 Cabecera | `solo_el_comienzo_roto_usa_piezas_propias`, `comienzo_roto_con_miniatura_dentro_no_se_confunde`, `cabecera_a_ceros_con_referencia`, `…_con_rst_y_referencia`, `…_sin_referencia_tablas_estandar`, `…_con_rst_sin_referencia`, `cabecera_y_comienzo_de_datos_perdidos_con_rst`, `cabecera_rota_sin_referencia_falla_y_la_pide`, `sin_cabecera_ni_inicio_ni_rst_es_fallo` | piezas propias y referencia: `OK` píxel a píxel; genérica: `PARCIAL` con aviso «genéricos»; sin SOS ni RST: `FALLO` sin archivo |
| 4 Daño a mitad | `ceros_a_mitad_con_rst_resincroniza` (70-99 %), `marcador_invalido_a_mitad_con_rst`, `rst_fuera_de_secuencia`, `bytes_volteados_a_mitad[simple,rst]` | `PARCIAL`, nunca `OK`; arriba y abajo en su sitio |
| 5 Vista previa | `solo_vista_previa_exif`, `raw_convertir_da_la_vista_previa`, `raw_danado_rescata_vista_previa` | 160x120 con orientación heredada |

`tests/test_rescate_fotos.py` (23 pruebas) cubre el uso desde la recuperación de tarjeta: vista
previa guardada aparte y sin pisar archivos, vista previa con un hueco de ceros rechazada
(`test_vista_previa_con_un_hueco_de_ceros_no_se_da_por_buena`), mismo porcentaje en ambos
flujos, cabecera rehecha con un donante de la misma tarjeta y **no** con uno de otro tamaño
(`test_sin_donante_del_mismo_tamano_no_se_inventa_una_foto`), y `reparar_cabecera` directamente.
Otras 7 pruebas de `test_recuperacion.py`, `test_revision.py` y `test_hallazgos_motor.py`
(miniatura que engaña al `rfind`, progresivo cortado, sectores a cero en medio que no deben dar
`OK`, cabecera rota que no se traga la foto siguiente) pasan: `7 passed in 2.60s`.

### 5.4 Fidelidad del porcentaje (P2)

Medición propia (guion en el área temporal, no incluido en el repositorio; reproduce las mismas
fábricas): JPEG 640x480 q = 90, truncado al p % de los bytes de entropía, `_evaluar_jpeg`.

| p (bytes de `E` conservados) | 10 % | 25 % | 50 % | 75 % | 90 % |
|---|---|---|---|---|---|
| fracción informada | 10,2 % | 26,9 % | 50,2 % | 76,9 % | 90,2 % |

El error es de 0,2 a 1,9 puntos: con ruido uniforme la densidad de bits por fila es casi
constante, así que filas y bytes van a la par. En fotos reales (cielo arriba, detalle abajo) la
relación no es lineal; no está medido. Resincronización con 9000 bytes a cero en mitad: el
candidato tal cual da 46,7 % (`danada`) y el resincronizado 90 % con RST cada fila de MCU
(86,7 % cada dos filas); gana el segundo. 0,08-0,09 s.

### 5.5 Deducción sin cabecera (P3, P4)

Cabecera a ceros hasta el SOS, sin referencia, `_analizar` completo:

| Original | Resultado | Tiempo | MAE por canal (R, G, B) |
|---|---|---|---|
| 640x480 q90 4:2:0 | PARCIAL 640x480 | 0,47 s | 0, 0, 0 |
| 1024x768 q90 | PARCIAL 1024x768 | 0,46 s | — |
| 800x600 q90 | PARCIAL **800x608** | 0,41 s | 0, 0, 0 (en el recorte 800x600) |
| 333x217 q90 | PARCIAL **336x224** | 0,16 s | — |
| 2000x1500 q90 | PARCIAL **2000x1504** | 1,05 s | — |
| 640x480 q90 4:4:4 / 4:2:2 / gris | PARCIAL 640x480 | 0,36 / 0,34 / 0,18 s | — |
| 640x480 q90 con RST | PARCIAL 640x480 | 0,20 s | — |
| 640x480 **q75** | PARCIAL 640x480 | 0,29 s | **34,2; 33,6; 20,3** |
| 640x480 **q95** | PARCIAL 640x480 | 0,34 s | **22,5; 22,9; 19,1** |
| 640x480 q90 Huffman optimizado | **FALLO** (pide referencia) | 0,38 s | — |

Lectura: el **ancho** sale exacto en todos los casos medidos; el **alto** sale redondeado al
múltiplo del MCU, porque el número de MCU no codifica las filas de relleno. El submuestreo y el
intervalo RST se recuperan. Con tablas Huffman optimizadas el flujo no se puede interpretar con
las estándar y el resultado es `FALLO` con petición de referencia. Cuando la calidad original no
es 90, la estructura sale perfecta pero el contenido se aleja mucho (MAE de 20 a 34 sobre 255),
y aun así la fracción informada es 0,9: ver §6.3.

## 6. Discusión

### 6.1 Fallos y lecciones

* **Pillow no avisa de un sector a ceros.** libjpeg decodifica 512 ceros como bloques válidos (o
  resincroniza en silencio) y la foto «abre». Sin `_dano_oculto` habríamos dado `OK` a fotos con
  una franja mala. Lección: el éxito del decodificador no es un oráculo de integridad; JPEG no
  tiene sumas de control (comentario en `test_bytes_volteados_a_mitad`).
* **La miniatura EXIF engaña.** Es un JPEG completo dentro del APP1: el primer SOS, el primer
  EOI o las primeras DQT pueden ser de ella. Se corrige eligiendo el SOS con más datos detrás y
  rescatando segmentos solo después del último EOI anterior al SOS
  (`test_comienzo_roto_con_miniatura_dentro_no_se_confunde`).
* **Los ceros no siempre son daño.** Con tablas optimizadas, una zona plana puede codificarse
  como ceros legítimos; `_ceros_plausibles` lo comprueba con las tablas del propio archivo.
* **Una vista previa también puede estar rota.** Se exige que pase la misma comprobación de daño
  oculto que la foto.

### 6.2 *Green flags*

* Toda salida se reabre y se valida antes de darla por buena (`_escribir`); si no, se borra.
* El estado nunca sube por una heurística: genérica `OK` baja a `PARCIAL`; progresivo «entero»
  pero truncado se marca 50 % sin medir (`medido = False`) en lugar de 100 %.
* Mensajes con porcentaje solo cuando se midió (`CalidadFoto.porcentaje = None` si no).
* Sin tablas genéricas en el flujo automático de tarjeta: allí un error de calidad pasaría
  inadvertido entre cientos de fotos.

### 6.3 *Red flags*

* **La fracción de la cabecera genérica no mide fidelidad.** `f = 0.9` es un castigo fijo, no
  una medida: con q75 el error medio es de 34 niveles y la foto se informa como «90 %». El
  mensaje sí avisa de que «el tamaño y los colores pueden no ser exactos».
* **El alto deducido puede ser hasta `8·V_max − 1` píxeles mayor** que el real (franja gris
  abajo). No hay paso que lo recorte.
* **El oráculo depende de ffmpeg** (`imageio_ffmpeg`); si no está, `_ffmpeg_revisar` devuelve
  `None` y se pierde la señal 4 sin aviso.
* **Umbrales sin calibrar en datos reales**: 0,6 en `_mejor_ancho`, 0,3 para descartar
  genéricos, 0,25 en la clave, 512 ceros y 64 `FF`. Se fijaron con las pruebas sintéticas.
* **Corrección al artículo 0**: allí se afirma que «el decodificador Huffman ya existe en la
  reparación de cabeceras». No es así: todo el análisis entrópico pasa por Pillow/libjpeg y
  ffmpeg.

### 6.4 Caminos descartados

* **Pseudo-decodificador Huffman en Python** (`docs/INVESTIGACION.md`, §4.1): estimado en
  5-15 s para 12 MP en Python puro; se prefirió la decodificación a 1/8 de libjpeg, que da
  posición por filas sin escribir un decodificador. Coste: no hay recuento de errores ni
  posición exacta en bits.
* **Probar desplazamientos alineados a 512 bytes para hallar el inicio de `E`** sin SOS
  (§4.4 de la investigación): no implementado; sin SOS solo se entra por un RST y con
  referencia.
* **Tablas genéricas en la recuperación de tarjeta**: descartado a propósito (`reparar_cabecera`
  usa `generica=False`).

### 6.5 Variantes

* El usuario puede aportar una **referencia** manual (`reparar_imagen(..., referencia=)`), que
  completa lo que falte de las piezas propias, incluido el DRI.
* `diagnosticar_imagen` ejecuta el mismo análisis sin escribir y explica qué haría.
* Conversión a PNG/TIFF/WEBP/BMP: mismo análisis y recodificación de lo rescatado.

## 7. Amenazas a la validez y limitaciones

* **Validez externa.** Todas las imágenes son sintéticas y generadas por Pillow/libjpeg, que es
  también el decodificador del oráculo y la fuente de las tablas genéricas. Por eso el caso
  «q90 sin cabecera» da MAE 0: las tablas genéricas son exactamente las del codificador. Con
  cámaras reales (tablas propias, a menudo Huffman estándar pero DQT de calidad propia) el
  resultado esperable se parece más a las filas q75/q95. No hay corpus de fotos reales dañadas.
* **Contenido sintético.** El ruido uniforme favorece la periodicidad de `_mejor_ancho` y la
  linealidad bytes-filas de §5.4. Fotos con grandes zonas lisas (cielo, pared) pueden dar una
  `nota` peor o un mínimo espurio; no está medido.
* **Formatos no cubiertos.** Progresivo y multi-escaneo no se reparan por cabecera
  (`_buscar_sos` exige `00 3F 00`); aritmético, 12 bits por deducción y submuestreos de croma
  distintos de 1x1 no se deducen.
* **Tiempos** de una sola ejecución en una máquina; sin varianza.
* **Daño que conserva la sintaxis** (bits cambiados que siguen formando un flujo válido) es
  indetectable con este oráculo, como reconoce el `README.md`.

## 8. Trabajo futuro

1. **Oráculo con recuento de errores.** Un validador Huffman estricto al estilo de
   jpeg-fragments permitiría la formulación ideal: elegir la combinación (DQT, DHT, SOF) que
   minimiza errores de decodificación, y localizar el punto de rotura al bit.
2. **Realineado de MCU y corrección del DC** tras un hueco sin RST (idea de JVRT), en el dominio
   de píxeles como propone `docs/INVESTIGACION.md`, §4.3: búsqueda 1D del desplazamiento `k` y
   constante por canal en YCbCr.
3. **Elegir la calidad de las tablas genéricas**: probar varias escalas del anexo K y quedarse con
   la que minimice la blocosidad o la diferencia con la miniatura EXIF; hoy solo q90.
4. **Alto exacto** a partir del EXIF superviviente (dimensiones en píxeles) cuando la cabecera
   APP1 sigue entera pero el SOF no.
5. **Saltar el hueco** (*bifragment gap carving* de Garfinkel) para fotos partidas por un cluster
   ajeno, con la miniatura como oráculo de continuidad.
6. **Optimización entera.** Asignar fragmentos sin cabecera a perfiles de tablas candidatos (de
   las fotos sanas de la tarjeta) es un problema de asignación generalizada, y reensamblar
   fragmentos es el de *k* caminos disjuntos de Pal y Memon; ambos se pueden plantear como
   programas enteros y resolverse con Gurobi. El modelo está en el artículo 7.

## 9. Referencias

1. ITU-T T.81 / ISO/IEC 10918-1, *Digital compression and coding of continuous-tone still
   images* (anexo K: tablas de ejemplo).
2. KeeeX/jpegfix. https://github.com/KeeeX/jpegfix
3. albmac/JPEGVisualRepairTool. https://github.com/albmac/JPEGVisualRepairTool
4. parsingdata/jpeg-fragments. https://github.com/parsingdata/jpeg-fragments
5. van der Meer, van den Bos, Jonker y Dassen, «Problem solved: A reliable, deterministic method
   for JPEG fragmentation point detection», FSI: Digital Investigation 48 (2024), DOI
   10.1016/j.fsidi.2023.301687.
   https://dfrws.org/presentation/problem-solved-a-reliable-deterministic-method-for-jpeg-fragmentation-point-detection/
6. TestDisk / PhotoRec. https://github.com/cgsecurity/testdisk ·
   https://www.cgsecurity.org/wiki/PhotoRec
7. Pal, Sencar y Memon, «Detecting file fragmentation point using sequential hypothesis
   testing», DFRWS 2008; Sencar y Memon, «Identification and recovery of JPEG files with missing
   fragments», DFRWS 2009. Resumen: https://forensics.wiki/file_carving_smartcarving/
8. Garfinkel, «Carving contiguous and fragmented files with fast object validation», DFRWS 2007
   (*bifragment gap carving*); citado a través del artículo 0.
9. Liberatore, notas de COMPSCI 590F, recuperación de JPEG.
   https://people.cs.umass.edu/~liberato/courses/2019-spring-compsci590f/lecture-notes/04-jpeg-recovery
10. DiskTuna, tipos de corrupción JPEG y reparación.
    https://www.disktuna.com/jpeg-repair-manual-types-of-jpeg-corruption/
11. QuickRevive, `docs/INVESTIGACION.md` (§3.2, §4.1-4.6) y
    [artículo 0](_investigacion_estado_del_arte.md).
