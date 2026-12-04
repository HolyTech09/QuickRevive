# Reunir fotos JPEG en trozos sin marcas que las aten: clusters sin marcador, fotos sin RST y empalmes falsos

**Español** · [English](../en/08_reassembly_without_markers.md)

**Serie técnica QuickRevive, artículo 8 (continúa el §4.2 del [artículo 7](07_agenda_optimizacion_gurobi.md); todo lo descrito está en la aplicación)**

## Resumen

La voraz del artículo 7 reúne fotos JPEG partidas en trozos usando las marcas de reinicio
(RST) como anclas: cada trozo empieza con un número de RST y la unión se comprueba
decodificando el intervalo exacto. Quedaban tres huecos:

1. trozos que empiezan en un cluster **sin ningún marcador** (clusters pequeños o intervalos
   largos);
2. fotos **sin RST**, que son la mayoría de las cámaras (por ejemplo, las 126 fotos Nikon de
   la tarjeta de pruebas);
3. **empalmes falsos que decodifican exacto**: con dos fotos del mismo tamaño y tablas, la
   cola de una seguida del trozo de otra también decodifica, porque el Huffman se
   resincroniza.

Este artículo cierra los tres. Los trozos sin marcador entran en la voraz con un control de
continuidad en medias de bloques 8×8. Las fotos sin RST se reúnen con un **método
secuencial**: un decodificador con estado prueba cada candidato desde donde iba la foto. Toda
foto reunida pasa una **verificación de empalmes a 1/8 de resolución**. Y lo que no se puede
confirmar (lo reunido sin RST) sale PARCIAL, con un aviso, nunca OK.

En una batería de 144 fotos de tarjetas formateadas con clusters de 512 B a 4 KB, la
aplicación pasa de 52 a **98 fotos idénticas, sin ninguna foto mezclada dada por buena**.
(Una versión intermedia llegó a 88 con 6 mezcladas: §6.1).

Sin RST, el método secuencial reúne el 80–100 % de fotos sintéticas, pero solo el 0–10 % de
las fotos reales de una tarjeta Nikon: disparos seguidos de la misma escena se confunden.
Por eso lo reunido sin RST sale PARCIAL, nunca OK.

**Palabras clave:** carving, reensamblado de fragmentos, JPEG, marcas de reinicio,
resincronización Huffman, verificación.

## 1. Introducción

Una tarjeta formateada o con la FAT rota deja las fotos en el disco, pero sin la lista de
clusters de cada una. Si la cámara no escribió seguido, cada foto queda en varios trozos.
Reunirlos es elegir, en cada corte, qué cluster sigue. La voraz del artículo 7 (§4.2) lo hacía
solo cuando cada trozo empieza con un RST cuyo número encaja.

**Contribuciones:**

1. Trozos que empiezan sin marcador dentro de la voraz, con un control que el grano de la
   foto no tapa (§3.1).
2. Un método secuencial para fotos sin RST, con un decodificador DC con estado que evalúa
   cada candidato sin redecodificar la foto (§3.2).
3. Una verificación de empalmes independiente del método, que elimina las fotos mezcladas
   que pasaban el validador (§3.3).
4. Mediciones con fotos sintéticas y con fotos reales de una tarjeta Nikon. Al repositorio
   solo van los números (§5).

## 2. Trabajo relacionado

Pal y Memon plantean el reensamblado como caminos disjuntos con un costo de continuidad entre
bloques; Garfinkel, el *bifragment gap carving*. El artículo 7 midió el modelo exacto (Gurobi)
contra la voraz *Parallel Unique Path*. Lo de aquí se aparta en un punto: **ninguna unión se da
por buena solo por su costo**. Como en el resto de QuickRevive, el decodificador tiene la
última palabra.

## 3. Método

### 3.1 Trozos que empiezan sin marcador (voraz con RST)

**Antes.** Un cluster sin ningún RST ni FFD9 solo se pegaba al anterior en el disco. Si un
corte caía justo antes de él, el trozo siguiente no tenía número con el que buscarlo y la foto
se quedaba a medias. Con clusters de 512 B y un RST por fila (unos 2 KB), eso pasa casi
siempre.

**Ahora.** El índice guarda también los clusters sin marcador (clave `SIN_MARCAS`). Un nodo
que empieza en uno de ellos llega hasta el primer cluster con marcador (incluido, como mucho 64
seguidos). Su número de RST es el de ese marcador, y se le aplican las mismas reglas de conteo.

**El costo ciego.** Con clusters pequeños casi ningún nodo contiene un intervalo entero, así
que no había borde con el que comparar y todas las uniones costaban lo mismo (`SIN_BORDES` =
50). Ahora el borde de entrada se toma del **último intervalo entero del camino**, que se
arrastra por la voraz, y no solo del nodo anterior.

**El grano tapa el empalme.** Aun así, la diferencia media de la línea de píxeles daba lo
mismo para uniones buenas y malas (~10 en las dos): en una foto con grano, dos filas
vecinas ya difieren eso. Por eso cada borde guarda también las **medias de los bloques 8×8**
que lo tocan, y a un trozo sin marcador se le exige que ninguna difiera más de
`BLOQUE_MAX = 32` de la de arriba.

En las pruebas, entre las uniones sin marcador que decodifican exacto, las buenas dan ≤ 28
(percentil 99; la peor, 59) y las falsas ≥ 37. El umbral rechaza alguna buena con un borde
fuerte; eso solo deja la foto a medias, como antes.

### 3.2 Fotos sin RST: método secuencial

Sin RST no hay intervalos que decodificar por separado. El estado del decodificador (posición
de bit y predictores DC) en un corte depende de **todo** lo anterior. Por eso se reúne una
foto cada vez, en el orden de la tarjeta:

1. **Extender** el tramo contiguo mientras la imagen siga sana: de 1 en 1, 2, 4… clusters y,
   al primer fallo, bisección. Al final se quitan los clusters que no añaden filas en
   proporción a sus bytes, porque libjpeg se para con datos ajenos sin dejar ningún salto.
2. En el corte, **probar candidatos** por cercanía en el disco (lo de atrás cuenta ×1,5;
   hasta `MAX_SECUENCIALES` = 600) y quedarse con el que mejor sigue a la fila de bloques de
   arriba.
3. Probar a fondo (volver a 1) **hasta `INTENTOS` = 3** de los mejores: el primero puede ser,
   por ejemplo, el último cluster de otra foto (empieza bien y luego es relleno).

**«Sana»** se mide a 1/8: libjpeg en modo borrador decodifica solo los DC (unos 60 ms para
12 MP), y la diferencia media entre filas de bloques da un perfil `s`. Un empalme falso deja
un **pico aislado**: `s[r]` sobresale de los saltos a `m = vmax + 1` filas de distancia. Un
horizonte natural, en cambio, se reparte en varias filas. En las fotos reales: 2,6 · 45 · 43 ·
4,2 en un empalme, frente a 23 · 28 · 28 · 31 · 23 en un horizonte. El umbral es
`max(4·base, base + 12)`, con `base` = la mediana de los saltos de la parte buena.

**Decodificador con estado (`_DecDC`).** Probar cada candidato con libjpeg obliga a
redecodificar todo el prefijo: unos 60 s por corte en una foto de 12 MP. En su lugar, el
prefijo se decodifica **una vez** en Python, guardando solo la posición de bit, los
predictores, el número de MCU y los DC de Y. Cada candidato se evalúa en dos fases desde ese
estado:

- un atajo de 16 MCU, comparando sus DC con la fila de arriba;
- si pasa, hasta completar la fila siguiente.

Una foto real con 3 cortes pasó así de minutos a **12 s**.

### 3.3 Verificación de empalmes (para todo lo reunido)

**El hallazgo.** Dos fotos de la misma cámara y resolución comparten tablas de Huffman,
tamaño y número de intervalos. La cola de la foto A seguida del trozo de B decodifica a
menudo **exacto**: el código Huffman se resincroniza en pocos bits, y el DC sigue siendo
diferencial. Los bordes a los dos lados del intervalo encajan, porque cada lado es de una sola
foto. El salto queda **dentro** del intervalo de la unión, donde ni el costo ni el validador
(Pillow, orden de RST, ffmpeg) miran. En la batería de §5.1 esto dio fotos «OK» que eran la
cabecera de una y el resto de otra.

**La comprobación (`empalmes_sanos`).** Antes de escribir una foto reunida:

1. Se decodifica a 1/8 entera.
2. Para cada unión se decodifica a 1/8 solo lo que hay antes de ella: la fila donde se acaba
   es la fila del empalme.
3. Si alrededor de esa fila hay un pico aislado mayor que `max(3·base, base + 12)`, la foto no
   se da por buena y queda como estaba.

El umbral es más estricto que en §3.2 (3 en vez de 4 veces la base) porque solo se mira la
ventana de cada unión. Se aplica igual a lo que sale de la voraz y del método secuencial.

### 3.4 Lo que no se puede confirmar no sale OK

La verificación de §3.3 caza empalmes entre fotos **distintas**. Pero las cámaras disparan en
ráfaga, y dos fotos seguidas de la misma escena tienen, en la misma zona de la imagen, casi
el mismo contenido. El trozo de la otra foto sigue a la fila de arriba igual de bien que el
bueno, a 1/8 y a resolución completa. Con las fotos reales de la tarjeta (§5.3), el método
secuencial llegó a cerrar fotos «distintas» que ningún control veía.

Con RST queda un ancla que no depende del contenido: el intervalo de la unión decodifica
**exacto**, con su número de RST. Sin RST no hay nada parecido. Por eso:

- lo que reúne la **voraz con RST** y pasa las verificaciones sale **OK**;
- lo que reúne el **método secuencial** con alguna unión sale **PARCIAL**, entero, con el
  aviso de que alguna franja puede ser de otra foto de la misma escena (contador
  `reunidas_sin_confirmar`). Sustituye a la foto a medias, cuya parte de arriba sigue siendo
  la misma.

Es la regla de toda la aplicación: nunca OK sin verificar.

## 4. Implementación

| Pieza | Dónde |
|---|---|
| Nodos que empiezan sin marcador; candidatos `SIN_MARCAS` | `recuperador/core/reensamblar_jpeg.py`: `Reensamblador._nodo`, `_sucesores` |
| Borde arrastrado por el camino; medias 8×8; `BLOQUE_MAX` | `_bordes`, `_dif`, `Reensamblador._costo`, `reensamblar` |
| Método secuencial | `Secuencial` (`_extender`, `_candidatos`, `_probar`, `reunir`) |
| Decodificador con estado | `_DecDC` (`avanzar`, `probar`) |
| Verificación de empalmes | `empalmes_sanos`; se llama en `recuperacion._reunir.aplicar` |
| OK o PARCIAL según el método | `aplicar(..., seguro)`; `informe["reunidas_sin_confirmar"]` |
| Orden en la aplicación | `recuperacion._reunir`: primero la voraz con las fotos con RST; después el secuencial, foto a foto, para las demás |

## 5. Evaluación

### 5.1 Batería de robustez (tarjetas formateadas sintéticas)

**Montaje.** 12 semillas × 3 configuraciones × 4 fotos de 320×240, todas con las mismas tablas
y tamaño. Las configuraciones (RST por cada N filas, sectores por cluster) son (1, 8), (2, 4) y
(1, 1). Cada foto está en 4 trozos barajados, con un cluster aleatorio entre trozos, y la
cabecera queda entera. Se pasa la tarjeta entera por `recuperar` y se cuentan las fotos
idénticas y las «OK» que no son ninguna foto (guion de diagnóstico; lo esencial queda fijado
en `tests/test_reensamblar_jpeg.py`).

| Versión | Fotos idénticas (de 144) | OK mezcladas |
|---|---|---|
| Publicada antes (voraz, artículo 7) | 52 | 0 |
| + método secuencial | 62 | 0 |
| + trozos sin marcador (sin control de bloques) | 88 | **6** |
| + medias 8×8 (`BLOQUE_MAX`) | 95 | **6** |
| + verificación de empalmes de la voraz | 97 | **1** |
| + verificación para todo lo reunido | **98** | **0** |
| + lo del método secuencial sale PARCIAL (final, §3.4) | 98 (90 OK + 8 PARCIAL) | **0** |

Con clusters de 4 KB (configuración 1, 8) salen las 48 fotos desde la primera versión. Las
pérdidas están en 2 KB y 512 B: ahí un trozo puede ser menor que un intervalo y no queda borde
entero con el que medir.

Las pruebas `test_trozos_que_empiezan_sin_marcador` y
`test_fotos_con_las_mismas_tablas_no_dan_ok_falsas` fijan los dos resultados.

### 5.2 E1 con la voraz modificada

Las mismas tarjetas que el artículo 7, §5.4 (50 fotos con RST, 10 señuelos), en el caso más
difícil, clusters de 8 KB:

| p | Semilla 1 | Semilla 2 | Semilla 3 |
|---|---|---|---|
| 0,2 | 100 % | 98 % | 100 % |
| 0,4 | 96 % | 98 % | 100 % |

Son los mismos porcentajes que antes de los cambios: los trozos sin marcador no le quitan
nada a la voraz.

### 5.3 E2: fotos sin RST

**Montaje** ([`experimentos/reensamblado`](../../experimentos/reensamblado/README.md)):

- Fotos sin RST partidas en clusters. Tras la cabecera, cada cluster abre un trozo nuevo con
  probabilidad `p`.
- Los trozos se barajan por **todo** el disco, con un 10 % de clusters de basura.
- Se reúne cada foto con `Secuencial.reunir` y se compara con el original byte a byte.

Las fotos reales salen de la imagen de una tarjeta Nikon (4000×3000, 4:2:2, sin RST). Solo se
leen en memoria: al repositorio solo van los números.

| Fotos | Cluster | p | Idénticas (semillas 1 / 2) | Distintas | Sin cerrar | Tiempo |
|---|---|---|---|---|---|---|
| 20 sintéticas | 32 KB | 0,05 | 100 % / 100 % | 0 / 0 | 0 / 0 | 5–8 s |
| 20 sintéticas | 32 KB | 0,2 | 90 % / 95 % | 1 / 0 | 1 / 1 | 16–27 s |
| 20 sintéticas | 16 KB | 0,05 | 100 % / 95 % | 0 / 0 | 0 / 1 | 21–23 s |
| 20 sintéticas | 16 KB | 0,2 | 80 % / 90 % | 2 / 0 | 2 / 2 | 71–74 s |
| 10 reales (Nikon) | 32 KB | 0,05 | 0 % / 10 % | 1 / 0 | 9 / 9 | 222–261 s |
| 10 reales (Nikon) | 32 KB | 0,2 | 0 % / 0 % | 0 / 1 | 10 / 9 | 554–1117 s |

**Lectura.**

- Con las sintéticas, cada foto tiene un contenido distinto y el método reúne entre el 80 y
  el 100 %.
- Con las fotos reales casi nada se cierra. Son disparos seguidos de la misma escena: en el
  primer corte, el cluster de otra foto, en la misma zona de la imagen, sigue igual de bien que
  el bueno, y el camino se va por la otra foto. El rastreo de las 10 fotos lo muestra corte a
  corte. Subir el tope de candidatos de 600 a 5000 solo pasó de 0 % a 10 %.
- Hay fotos «distintas» en los dos grupos. Por eso lo reunido sin RST sale PARCIAL en la
  aplicación (§3.4), y por eso el método secuencial, tal como está, **no resuelve el caso
  real**: solo completa fotos sin dar nada falso por bueno.


## 6. Discusión

### 6.1 Fallos y lecciones (medidos)

- **Medir el costo no basta; hay que medir qué se da por bueno.** Añadir candidatos sin
  marcador subió los aciertos de 62 a 88, pero también metió 6 fotos mezcladas que pasaban
  todas las validaciones. Sin el recuento de «OK que no son ninguna foto», habría parecido
  una mejora limpia.
- **El grano engaña a la línea de píxeles.** La diferencia de bordes daba ~10 tanto en las
  uniones buenas como en las malas. Con las medias 8×8 (lo mismo que ve el modo borrador de
  libjpeg) se separan.
- **El diagnóstico también puede mentir.** Las cabeceras de fotos del mismo tamaño y calidad
  son idénticas byte a byte hasta el SOS. Un guion de diagnóstico que identificaba cada
  cabecera por esos bytes atribuía a la foto equivocada caminos que eran correctos.
- **Un 83 que no era.** Una versión intermedia del método secuencial llegó a 83/144. La
  comparación justa, con la versión publicada en el mismo guion, dio 52; la «bajada» a 62 no
  era una regresión.

### 6.2 *Red flags*

- La verificación de empalmes usa un umbral relativo a la foto (3 veces la mediana). Una foto
  casi plana con un borde fuerte justo en la unión se rechaza. Se pierde la foto entera, pero
  nunca se da una mezclada por buena.
- El método secuencial no puede volver atrás más que los `INTENTOS` de cada corte. Si se
  equivoca pronto, la foto no se cierra y queda a medias.

### 6.3 *Green flags*

- Cero fotos mezcladas dadas como OK en todas las mediciones finales.
- Todo lo nuevo es aditivo: si algo no convence, la foto queda exactamente como la dejaba la
  versión anterior.

## 7. Amenazas a la validez

- Las fotos de la batería son sintéticas, pequeñas y muy parecidas entre sí. Es el peor caso
  para los empalmes falsos, pero el mejor para la continuidad (ondas suaves).
- E2 baraja los trozos por **todo** el disco. En una tarjeta real los trozos de una foto
  suelen estar cerca, y el tope de candidatos por cercanía rinde más que en el experimento.
- Las fotos reales salen de una sola cámara (Nikon, 4000×3000, 4:2:2, sin RST).

## 8. Trabajo futuro

1. Llevar al método secuencial un estado de decodificación también para fotos **con** RST:
   hoy, si no salen con la voraz, se prueban con el camino lento (libjpeg).
2. Volver atrás más de un corte (búsqueda en haz) en el método secuencial.
3. Medir con tarjetas reales fragmentadas de verdad, no con fragmentación simulada.
4. **Separar disparos de la misma escena**, el fallo de E2 con fotos reales. Dos ideas: el
   ruido propio de cada disparo (el grano no se repite entre fotos, aunque la escena sí), o
   comparar con todos los AC y no solo con los DC. Sin eso, lo reunido sin RST no puede pasar
   de PARCIAL.

## Referencias

- A. Pal y N. Memon, «The evolution of file carving», *IEEE Signal Processing Magazine*, 2009.
- S. Garfinkel, «Carving contiguous and fragmented files with fast object validation»,
  *Digital Investigation*, 2007.
- ITU-T T.81 (JPEG): codificación Huffman, marcas de reinicio y predicción DC.
