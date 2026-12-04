# Agenda de investigación: problemas de recuperación forense planteados como programación entera

**Español** · [English](../en/07_optimization_agenda.md)

**Serie técnica QuickRevive, artículo 7 (agenda; hechos E1, §5, y E3, §5.5; la voraz de E1 está en la aplicación, §4.2; Gurobi, no)**

## Resumen

Varias decisiones de QuickRevive se toman hoy con heurísticas voraces. Por ejemplo: qué trozo
sigue a cuál, qué bytes son video y cuáles audio, o de qué lectura tomar un sector. Este artículo
plantea cinco de ellas como modelos de programación lineal entera mixta (MILP) que se pueden
resolver de forma exacta con Gurobi en instancias realistas. Para cada uno damos variables,
restricciones, función objetivo, el experimento que lo validaría y el criterio para llevarlo a la
aplicación.

La candidata principal es el **reensamblado de JPEG fragmentados** como k caminos disjuntos en
vértices (Pal y Memon), con eliminación de subtours mediante restricciones *lazy*. Proponemos
medirlo contra la heurística voraz con 50 JPEG partidos en clusters de 32 KB y barajados.

El experimento E1 ya se corrió (§5), con 50 fotos sintéticas más 10 señuelos, 4 niveles de
fragmentación, 3 semillas y clusters de 32, 16 y 8 KB. Resultados:

- Con clusters de 32 y 16 KB, el modelo exacto devuelve **exactamente la solución verdadera**
  en las 24 corridas, en ≤ 0,01 s. El carving contiguo baja hasta el 11 %.
- La heurística voraz también llega al 100 % en esos casos. Con 8 KB llega al 95–99 %; el
  modelo exacto, al 94–95 %.
- La lección principal: **un solver exacto amplifica los errores del modelo de costos.** El
  primer modelo («ingenuo») daba un óptimo *mejor* que la verdad y fotos peores que la
  heurística.

La voraz, con este costo, **ya está integrada en QuickRevive** (§4.2): saca el 98–100 % de
las fotos en las mismas tarjetas, sin Gurobi.

E3 (M3, segmentación del `mdat` sin «moov») también se corrió (§5.5). El camino óptimo por
programación dinámica no pierde ningún cuadro propio; la voraz actual pierde hasta un 2 % con
restos de otro video. Es un camino en un DAG: tampoco hace falta Gurobi. M2, M4 y M5 siguen
sin resultados.

**Palabras clave:** carving, reensamblado de fragmentos, MILP, caminos disjuntos, Gurobi,
restricciones perezosas.

## 1. Introducción

### 1.1 Por qué optimización exacta

Las herramientas de carving (PhotoRec, Scalpel) suponen que un archivo ocupa clusters
contiguos. En una tarjeta FAT32 muy usada eso falla: una foto puede quedar repartida en varios
fragmentos y el carving contiguo produce fotos «medio grises».

La literatura (Pal y Memon, 2005–2008) formula el reensamblado como un problema de caminos en
un grafo y lo resuelve con heurísticas voraces (*Greedy Unique Path*, *Parallel Unique Path*),
que no dan garantía de optimalidad. Con un solver comercial y licencia disponible, podemos
contestar dos preguntas:

- **¿Cuánto pierde la heurística frente al óptimo?** Es una pregunta científica.
- **¿El óptimo cabe en el tiempo de un usuario en un PC normal?** Es una pregunta de ingeniería.

### 1.2 Principio de diseño: el solver propone, el decodificador verifica

Ningún modelo sustituye la verificación de QuickRevive. Toda solución del MILP se valida
decodificando el resultado: la foto se reconstruye y se comprueba con el validador. Solo se marca
«OK» lo que pasa esa comprobación. El modelo sirve para elegir qué probar, nunca para decidir qué
mostrar.

## 2. Trabajo relacionado

- A. Pal, N. Memon, «Automated reassembly of file fragmented images using greedy algorithms»,
  *IEEE Trans. Image Processing*, 2006.
- A. Pal, H. T. Sencar, N. Memon, «Detecting file fragmentation point using sequential
  hypothesis testing», *Digital Investigation*, 2008.
- Formulaciones de TSP/VRP con eliminación de subtours por callbacks (Dantzig–Fulkerson–Johnson,
  restricciones *lazy* de Gurobi).
- Herramientas que inspiran los modelos 4 y 5: ddrescue (mapfiles) y dvrescue (fusión de
  lecturas). Ver el [artículo 0](_investigacion_estado_del_arte.md), §8.

## 3. Modelos

### 3.1 M1: reensamblado de JPEG fragmentados (prioridad 1)

**Datos:**

- `H`: cabeceras (clusters que empiezan con `FFD8`).
- `F`: fragmentos huérfanos, es decir, rachas de clusters contiguos que no pertenecen a ningún
  archivo válido.
- `t`: nodo terminal.
- `c_ij`: costo de poner `j` justo después de `i`.
  - Es **∞** (el arco no existe) si el decodificador Huffman, que arrastra el estado del final de
    `i`, falla dentro de los primeros bytes de `j`.
  - Si no, `c_ij` = discontinuidad de píxeles entre la última fila de MCU de `i` y la primera de
    `j` + `λ · distancia_en_disco(i, j)`, penalizando más si `j` está antes que `i`.
- `c_it`: costo de terminar en `i`. Es bajo si `i` contiene `FFD9` (fin de imagen) y alto si no.

**Variables:**

- `x_ij ∈ {0,1}`: arco usado.
- `u_j ∈ {0,1}`: el fragmento `j` no se asigna a ningún archivo.

**Modelo:**

```
min  Σ c_ij x_ij  +  μ Σ_j u_j
s.a. Σ_i x_ij + u_j = 1                ∀ j ∈ F        (cada fragmento tiene un predecesor o queda libre)
     Σ_k x_jk     = Σ_i x_ij           ∀ j ∈ F        (si entra, sale)
     Σ_k x_hk    ≤ 1                   ∀ h ∈ H        (cada cabecera inicia como mucho un camino)
     Σ_{i,j∈S} x_ij ≤ |S| − 1          ∀ S ⊆ F, S ≠ ∅ (sin ciclos: lazy, por callback)
     x, u binarias
```

La eliminación de subtours se agrega con `model.cbLazy` en `GRB.Callback.MIPSOL`:

1. Se toma la solución entera.
2. Se buscan ciclos que no tocan ninguna cabecera.
3. Se agrega la restricción del conjunto `S` de cada ciclo.

**Restricción opcional de tamaño:** si la cabecera declara `W × H` y se conoce la tasa de bits
típica de la cámara, el tamaño total del camino debe caer en un rango plausible. Se linealiza con
variables de flujo de bytes.

**Tamaño esperado:** cientos de fragmentos y miles de arcos factibles una vez que el filtro
Huffman elimina la mayoría. Con ese tamaño, este tipo de modelo se suele resolver en segundos.
E1 lo confirmó (§5.2): de 156 a 1331 arcos y entre 0,01 y 25 s.

**Experimento E1:**

1. Generar 50 JPEG sintéticos (fractales, ruido coloreado, degradados y texto; nada personal).
2. Partirlos en clusters de 32 KB.
3. Barajar los clusters dentro de una imagen de disco FAT32 sintética. La fragmentación se
   controla con un parámetro `p`, la probabilidad de que un cluster no vaya contiguo al anterior.
4. Comparar tres métodos:
   1. Carving contiguo (lo que hace hoy QuickRevive).
   2. *Greedy Unique Path*.
   3. M1 con Gurobi.
5. Medir:
   - Porcentaje de fotos **idénticas bit a bit**.
   - Porcentaje de fotos decodificables.
   - Tiempo de solución.
   - Brecha (*gap*) al cortar a los 60 s.
6. Barrer `p ∈ {0,05; 0,1; 0,2; 0,4}`.

**Criterio de adopción:** si M1 supera a la heurística en ≥ 10 puntos de fotos idénticas con
`p ≥ 0,1` y resuelve en < 60 s con 500 fragmentos, se integra como paso opcional «Reconstruir
fotos fragmentadas». Para usuarios sin licencia se usa la heurística o un solver libre (HiGHS,
CBC) con un tiempo límite.

### 3.2 M2: asignación de fragmentos sin cabecera a tablas candidatas

Un fragmento de JPEG sin su cabecera necesita tablas de Huffman y de cuantización. QuickRevive ya
deduce tablas (ver el [artículo 2](02_reparacion_de_jpeg.md)), pero lo hace foto por foto.

**Datos y variables:**

- `y_fh ∈ {0,1}`: el fragmento `f` usa el perfil `h`. Los perfiles salen de las cabeceras
  halladas en la misma tarjeta, que suelen venir de la misma cámara.
- `e_fh`: tasa de errores de decodificación de `f` con `h`.
- `s_f`: tamaño del fragmento.
- `cap_h`: tamaño esperado de la foto de `h`.

**Modelo:**

```
min  Σ e_fh y_fh  +  μ Σ_f (1 − Σ_h y_fh)
s.a. Σ_h y_fh ≤ 1                       ∀ f
     Σ_f s_f y_fh ≤ cap_h               ∀ h
```

Es un **problema de asignación generalizada**. Se integra naturalmente con M1: es la misma
decisión vista desde las tablas en vez de los arcos.

### 3.3 M3: segmentación del `mdat` sin «moov»

Hoy la segmentación es un recorrido voraz con dos pasadas (ver el
[artículo 3](03_mp4_sin_moov_sin_referencia.md), §3.6).

**Formulación:**

- Grafo acíclico sobre posiciones candidatas `p` (inicios de NAL plausibles, inicios de audio y
  cada byte como respaldo).
- **Arcos:**
  - «NAL de video de `p` a `p + 4 + L`», con costo `−log P(cabecera válida)`.
  - «Trozo AAC de `p` a `q`», con costo según si decodifica.
  - «Basura de `p` a `p + 1`», con una penalización `β` alta.
- **Objetivo:** el camino de costo mínimo de 0 a `|mdat|`.

Sin restricciones adicionales es un camino más corto en un DAG. Eso es programación dinámica en
`O(|arcos|)` y **no necesita Gurobi**.

**Variante que sí lo necesita:** se añade la regularidad del intercalado como restricción
global. El número de cuadros AAC entre dos cuadros de video debe ser
`≈ f_audio / 1024 / fps`, con tolerancia. Con eso deja de ser un camino más corto simple y pasa a
ser un **camino más corto con recursos**, que como MILP es directo.

**Experimento E3:** los mismos videos sintéticos de `tests/test_sin_referencia.py`, más casos con
basura insertada. Se mide la diferencia en cuadros recuperados frente al recorrido de dos pasadas.

### 3.4 M4: fusión de varias lecturas de una tarjeta que falla

Cuando una tarjeta se lee varias veces (copia sector a sector con reintentos), cada sector puede
tener varias versiones.

- **Variables:** `z_sr ∈ {0,1}`, el sector `s` se toma de la lectura `r`.
- **Costo:** si la lectura fue mala, si viene de una zona de relleno y su consistencia con los
  vecinos, porque un JPEG o una NAL cruza los límites de sector.
- **Estructura:** un etiquetado tipo campo aleatorio de Markov (MRF) en cadena, con términos de
  pares linealizados. En cadena se resuelve con Viterbi. Con varias dependencias (el mismo
  archivo en sectores lejanos) pasa a MILP.

### 3.5 M5: línea de tiempo con cuadros perdidos

- **Datos:** cuadros recuperados `i` con marca de tiempo incierta, y ranuras `k` de la línea de
  tiempo.
- **Variables:** `w_ik ∈ {0,1}`.
- **Restricciones:** se respeta el orden (si `i < i'`, entonces `k < k'`) y cada ranura tiene
  como mucho un cuadro.
- **Objetivo:** minimizar la desincronía con el audio más el número de ranuras vacías, que se
  rellenarían interpolando.
- **Clase:** es una alineación de secuencias. Se resuelve como flujo de costo mínimo o con
  programación dinámica. El MILP solo hace falta si se añaden restricciones de GOP.

### 3.6 Lo que **no** merece Gurobi

- **Tamaño de tesela de la IA según la VRAM:** basta una búsqueda en rejilla (ver el
  [artículo 4](04_mejora_de_video_y_foto.md)).
- **Búsqueda del SPS/PPS de H.264:** el espacio es pequeño y el costo real está en el oráculo
  (ffmpeg), no en la combinatoria.

## 4. Implementación (E1)

Está en [`experimentos/gurobi/`](../../experimentos/gurobi/README.md):

| Archivo | Qué hace |
|---|---|
| `tarjeta.py` | Genera la tarjeta sintética, el carving contiguo de referencia y la puntuación |
| `jpeg_rst.py` | Decodificador mínimo de JPEG baseline: un intervalo de reinicio suelto, que debe encajar exacto |
| `reensamblar.py` | Costos `c_ij`, heurística voraz *Parallel Unique Path* y el modelo M1 en `gurobipy` |
| `e1.py` | Barrido de parámetros → `resultados/e1.csv` |

- **Dependencias:** `gurobipy`, `numpy` y `pillow`, solo en `experimentos/`. La aplicación no
  depende de Gurobi.
- **Integración futura:** la aplicación solo podría usar un solver libre (HiGHS) o la
  heurística, porque el instalador no puede llevar una licencia comercial.

### 4.1 Cómo quedó M1 tras el experimento

Respecto a §3.1 hubo cuatro cambios. Los cuatro vienen de fallos medidos (§6.1).

1. **El costo usa las marcas de reinicio (RST).** Las fotos son de «la misma cámara»: 640×480,
   calidad 90 y un RST por fila de MCU, como hacen muchas cámaras. En cada RST se reinicia el
   valor DC, así que la unión «cola de `i` + cabeza de `j`» se puede decodificar **sola**, sin el
   resto del archivo. Para que el arco `(i, j)` exista deben cumplirse tres condiciones:
   - el primer RST de `j` es el siguiente, módulo 8, al último de `i`;
   - la unión decodifica exactamente una fila (40 MCU) y termina en el último byte, con relleno
     de unos;
   - su longitud está entre ¼ y 4 veces la de una fila típica.

   `c_ij` es la diferencia media de luminancia en los dos bordes de esa fila. Se rebaja en 2 si
   `j` está justo después de `i` en el disco.
2. **No hay multa por cluster suelto** (`μ = 0`; antes era 100).
3. **Corte *lazy* por número de filas.** Si un camino llega al fin de imagen con un número de RST
   distinto de `filas − 1` (lo que dice la cabecera), se agrega
   `Σ_{arcos del camino} x ≤ |camino| − 2`, que descarta ese camino concreto.
4. **Poda por alcanzabilidad:** solo entran al modelo los clusters a los que se puede llegar
   desde alguna cabecera.

### 4.2 La voraz dentro de QuickRevive

E1 mostró que la heurística voraz con este costo empata o supera al modelo exacto, que es
gratis y que no necesita licencia. Por eso es lo que se integró en la aplicación, en
[`recuperador/core/reensamblar_jpeg.py`](../../recuperador/core/reensamblar_jpeg.py). Gurobi
queda solo en `experimentos/`.

**Cuándo entra.** Al terminar la pasada normal (lectura contigua y, si hay, cadena FAT), cada
foto JPEG que no salió OK se apunta para reunirla si cumple tres condiciones: está en un
volumen con clusters, es JPEG secuencial con Huffman y su cabecera trae marcas de reinicio
(DRI > 0). Después se hace una sola pasada por los clusters que no son de ningún archivo ya
OK ni el inicio de otro hallazgo, y se reúnen todas las fotos apuntadas a la vez.

**Diferencias con el experimento**, para que funcione en tarjetas reales:

| Cambio | Por qué |
|---|---|
| Costos **bajo demanda**: solo para la cola de cada camino abierto, y se guardan | Precalcular todos los pares es O(N²); una tarjeta formateada tiene millones de clusters |
| **Atajo del contiguo**: si el cluster siguiente en el disco encaja con un costo ≤ 12, no se compara con más | Las cámaras escriben casi siempre seguido; ahorra la mayoría de las decodificaciones |
| **Conteo de RST dentro de la voraz**: no se acepta una unión que pase de `intervalos − 1` RST, ni un FFD9 antes de tiempo | Es el corte *lazy* por filas de §4.1, aplicado de forma local |
| **Tablas por foto** (clave de caché = DQT + DHT + SOF + DRI + SOS) | En una tarjeta puede haber fotos de varias cámaras |
| **Bordes verticales u horizontales** | Si cada intervalo son filas enteras se comparan los bordes de arriba y abajo; si no, el borde derecho de un intervalo con el izquierdo del siguiente |
| **Clusters sin ningún marcador** se pegan al anterior en el disco (hasta 64) | Sin marcador no hay forma de saber de quién son con este costo. *Ampliado después:* un trozo también puede **empezar** sin marcador ([artículo 8](08_reensamblado_sin_marcas.md), §3.1) |
| **Topes**: 2000 candidatos por cola (los más cercanos, ¾ hacia delante), 3000 nodos en caché, 600 s en total, un byte de índice por cluster | Memoria y tiempo acotados en una tarjeta de 128 GB |
| Filtro rápido con los primeros 512 bytes | Cualquier `FF xx` que no sea `FF00`, RST o EOI descarta el cluster; con datos al azar pasa en promedio a los ~260 bytes |

Las fotos **sin** RST, los trozos que empiezan sin marcador y la verificación de empalmes que
se añadió después están en el [artículo 8](08_reensamblado_sin_marcas.md).

**Nada se marca OK por reunirse.** La foto reunida se escribe y pasa por el mismo validador
que cualquier otra (Pillow, orden de los RST y segunda opinión de ffmpeg). Solo si sale OK
sustituye al resultado anterior: se borran la foto a medias y su vista previa, y se conserva
el nombre. Si no, todo queda como estaba.

**Un fallo previo que salió al integrar.** Al medir una foto en trozos, `tam_jpeg` seguía
leyendo «segmentos» en la basura de detrás hasta dar con el FFD9 de *otra* foto. La daba por
entera (`fiable`) y la búsqueda se saltaba todo ese tramo, con las cabeceras de por medio. En
una prueba se perdían 3 de 4 fotos antes de llegar a reunir nada. Ahora, si dentro de los
datos comprimidos aparece un `FF D8 FF` al principio de un sector con un segmento válido
detrás, la medida se corta ahí y deja de ser fiable
(`test_medir_no_se_salta_la_cabecera_de_otra_foto`).

## 5. Evaluación (E1)

### 5.1 Montaje

```
cd experimentos/gurobi
python e1.py --fotos 50 --cluster 32768 16384 8192 --p 0 0.1 0.2 0.4 --senuelos 10 --semillas 1 2 3
```

- **Fotos:** 50 sintéticas (fractal de Mandelbrot con zoom al azar, color, degradado y grano),
  de unos 100–140 KB cada una.
- **Señuelos:** 10 fotos de la misma cámara con el primer cluster sobrescrito. Sus demás
  clusters son datos JPEG válidos que no corresponden a ninguna cabecera.
- **Basura:** un 10 % de clusters de relleno, y el resto del último cluster de cada foto lleno
  de bytes al azar.
- **Fragmentación:** entre dos clusters seguidos de una foto, con probabilidad `p` la foto salta a
  otro sitio. Todas las piezas se barajan en el disco.
- **Métrica:** porcentaje de fotos **idénticas bit a bit** al original.
- **Equipo:** 16 hilos. Gurobi 14.0.0 con la licencia limitada de pip (2000 variables y 2000
  restricciones).

### 5.2 Resultados

Porcentaje de fotos idénticas. Es la media de 3 semillas, salvo en 8 KB: ahí la voraz y el
exacto usan solo las 2 semillas que caben en la licencia limitada, para que la comparación sea
justa.

| Cluster | `p` | Contiguo | Voraz (PUP) | Exacto ingenuo | **Exacto (M1 final)** |
|---|---|---|---|---|---|
| 32 KB | 0 | 100 | 100 | 95,3 | **100** |
| 32 KB | 0,1 | 80,0 | 100 | 95,3 | **100** |
| 32 KB | 0,2 | 62,7 | 100 | 95,3 | **100** |
| 32 KB | 0,4 | 34,0 | 100 | 95,3 | **100** |
| 16 KB | 0 | 100 | 100 | 84,0 | **100** |
| 16 KB | 0,1 | 66,7 | 100 | 84,0 | **100** |
| 16 KB | 0,2 | 41,3 | 100 | 84,0 | **100** |
| 16 KB | 0,4 | 11,3 | 100 | 84,0 | **100** |
| 8 KB | 0 | 100 | 99 | — | 95 |
| 8 KB | 0,1 | 25,3 | 98 | — | 95 |
| 8 KB | 0,2 | 12,0 | 97 | — | 95 |
| 8 KB | 0,4 | 0,0 | 95 | — | 94 |

Tamaño y tiempos (media por instancia):

| Cluster | Clusters | Arcos válidos | Arcos falsos | Costos (16 hilos) | Gurobi | Cortes *lazy* |
|---|---|---|---|---|---|---|
| 32 KB | 209 | 156 | 48 | 5 s | ≤ 0,01 s | 1–2 |
| 16 KB | 384 | 439 | 200 | 12 s | ≤ 0,01 s | 4–25 |
| 8 KB | 737 | 1331 | 828 | 35 s | 7–25 s | 430–540 |

Tras corregir el filtro de longitud (§6.1, fallo 3), ninguna unión verdadera quedó fuera de los
arcos. Con clusters de 32 y 16 KB, la solución del modelo final es **idéntica a la verdad** en
las 24 instancias (columna `exacto_es_la_verdad` del CSV).

### 5.3 Lectura

- **Carving contiguo.** Es lo que hace QuickRevive hoy cuando no hay índice. Cae casi
  linealmente con `p`, y con `p = 0,4` y clusters de 8 KB no saca ninguna foto.
- **Heurística voraz.** Con este costo ya es casi perfecta. Combinar «RST + unión que encaja
  exacto + continuidad de píxeles» deja muy pocos arcos falsos que compitan de verdad.
- **Modelo exacto.** Solo empata con clusters grandes, y con los pequeños pierde:
  - A 8 KB su óptimo cuesta entre 5 y 60 unidades **menos** que la solución verdadera (columna
    `exacto_obj_menos_verdad`). El costo todavía no separa bien.
  - El motivo: muchos clusters de 8 KB no tienen ninguna fila entera, y entonces solo se mide un
    borde, o ninguno.
  - El solver encuentra justo esos huecos del modelo. La voraz, que decide localmente, cae menos
    en ellos.

### 5.4 La voraz de la aplicación con las mismas tarjetas

`python e1_app.py --cluster 32768 16384 8192 --p 0 0.1 0.2 0.4 --semillas 1 2 3` →
`resultados/e1_app.csv`. Son las mismas 36 tarjetas, ahora con `reensamblar_jpeg`, en un solo
hilo y sin precalcular costos. Los tiempos incluyen indexar el disco.

| Cluster | `p` | Voraz E1 | **Voraz de la app** | Segundos (app) | Uniones decodificadas (app) |
|---|---|---|---|---|---|
| 32 KB | 0 – 0,4 | 100 | **100** | 3,7 – 6,2 | 120 – 412 |
| 16 KB | 0 – 0,4 | 100 | **100** | 8,7 – 19,1 | 300 – 1959 |
| 8 KB | 0 | 99 | **100** | 16,5 | 877 |
| 8 KB | 0,1 | 98 | **100** | 28,2 | 3120 |
| 8 KB | 0,2 | 97 | **99,3** | 40,8 | 5037 |
| 8 KB | 0,4 | 95 | **98,0** | 64,1 | 9326 |

(Las columnas «Voraz E1» de 8 KB son la media de 2 semillas, como en §5.2; las de la app, de 3.)

- **Sale igual o mejor que la voraz del experimento** en todas las casillas. A 8 KB la mejora
  viene del conteo de RST dentro de la voraz, que descarta caminos con un número de filas
  imposible.
- **Coste:** una unión decodificada cuesta unos 7 ms en Python puro. El atajo del contiguo
  hace que con poca fragmentación casi no se comparen candidatos.
- La corrida se hizo antes de añadir los topes de candidatos y de caché (§4.2). Con estas
  tarjetas no se alcanzan (≤ 740 clusters), así que el resultado es el mismo.

Además, con las tarjetas FAT32 «formateadas» de las pruebas (4 fotos de 320×240, 3 cortes por
foto, basura al azar entre trozos, 12 semillas): con clusters de 4 KB salen **las 48 fotos**
idénticas. Con clusters de 2 KB y RST cada 2 filas, o con clusters de 512 B, casi ninguna:
ahí cada intervalo de reinicio ocupa varios clusters y los saltos caen en clusters sin
marcador. En **ningún caso** salió como OK una foto distinta del original. *Después:* con
los trozos que empiezan sin marcador y la verificación de empalmes, el total de esta batería
pasó de 52 a 98 de 144, sin ninguna OK falsa ([artículo 8](08_reensamblado_sin_marcas.md),
§5.1).

### 5.5 E3: segmentación del `mdat` (M3)

**Pregunta.** ¿El camino óptimo (programación dinámica) separa mejor el video del resto que
el recorrido voraz de `reparar_video._Recorredor`, con los mismos candidatos?

**Montaje** ([`experimentos/segmentacion`](../../experimentos/segmentacion/README.md)):

- 4 videos H.264 + AAC de 8 s generados con ffmpeg: con y sin cuadros B, CABAC y CAVLC.
- La verdad sale de su tabla de muestras.
- Entre muestras se meten 0, 5, 20 o 40 bloques de 4–64 KB de dos tipos: **aleatorios**, o
  cortados en un punto cualquiera de **otro video** con los mismos ajustes.
- 3 semillas por caso.

La programación dinámica maximiza las NAL «encadenadas» (tras cada una empieza otra candidata,
o lo que `sigue_bien` acepta: sonido o el final). Es un camino más largo en un DAG, `O(n)`.

| Basura | Bloques | Cuadros propios, voraz (peor) | Cuadros propios, PD (peor) | NAL ajenas tomadas, voraz / PD |
|---|---|---|---|---|
| aleatoria | 0–40 | 100 % (100) | 100 % (100) | 0 / 0 |
| otro video | 5 | 99,93 % (99,17) | 100 % (100) | 13,8 / 13,7 |
| otro video | 20 | 99,72 % (98,33) | 100 % (100) | 55,2 / 54,8 |
| otro video | 40 | 99,65 % (97,92) | 100 % (100) | 123,2 / 122,7 |

**Lectura.**

- La basura aleatoria no forma NAL plausibles.
- Con restos de otro video, la voraz a veces toma una NAL ajena que se sale del bloque y se
  traga el comienzo de un cuadro propio. La PD no pierde ninguno, y las dos tardan
  milésimas.
- Ni una ni otra separan los cuadros del otro video. Son NAL válidas con los mismos ajustes, y
  el problema ahí es de **contenido** (decodificar y medir la continuidad), no de camino.
- La variante con recursos (regularidad del intercalado) que justificaba Gurobi no hace falta
  para lo propio. Podría ayudar con lo ajeno, pero no se midió.

## 6. Discusión

### 6.1 Fallos y lecciones (medidos)

1. **La autosincronización de Huffman engaña.** Al pegar media fila con media fila de otra, el
   decodificador se resincroniza solo. En la prueba de `jpeg_rst.py`, el 33 % de los empalmes
   falsos entre filas vecinas «decodificaban sin errores». *Lección:* que decodifique sin error
   no prueba que la unión sea correcta. Hace falta exigir que encaje exacto (número de MCU, último
   byte y relleno) y medir la continuidad de los píxeles.
2. **El modelo ingenuo daba un óptimo mejor que la verdad.** Con una multa `μ = 100` por cluster
   suelto, al modelo le convenía «tragarse» los clusters de los señuelos: una foto real se
   desviaba hacia la cola de un señuelo para dejar menos clusters sueltos. Resultado: 84–95 %
   contra el 100 % de la voraz, con un objetivo **más bajo** que el de la solución verdadera en
   todas las instancias. *Lección:* antes de culpar al solver, hay que comparar el objetivo de su
   solución con el de la verdad. Si es menor, el modelo está mal especificado.
3. **Un filtro que perdía uniones verdaderas.** Con 8 KB hay clusters sin ninguna fila entera.
   Su «tamaño típico de fila» valía 0 y el filtro de longitud rechazaba sus uniones verdaderas:
   se perdían 1 o 2 por instancia. Al no filtrar en esos casos se pierden 0. *Lección:* hay que
   medir siempre `arcos_verdaderos_perdidos`. Un filtro que poda la verdad pone un techo que
   ningún solver puede superar.
4. **La restricción de tamaño de la cabecera sí ayuda.** El corte *lazy* por número de filas
   (§4.1) arregló el último caso que fallaba a 32 KB, y solo necesitó 1–25 cortes a 32 y 16 KB.

### 6.2 *Red flags*

- **Un solver exacto amplifica los errores del modelo de costos.** El óptimo de un costo malo
  puede ser peor que una heurística, porque busca justo los huecos del modelo.
- **Datos sintéticos de una sola «cámara».** Todas las fotos tienen las mismas tablas, el mismo
  tamaño y RST en cada fila. Muchos celulares no usan RST, y sin RST este costo no existe: habría
  que decodificar el camino entero, con un costo que depende del camino (§6.4).
- **La licencia limitada** no alcanzó para una de las tres instancias de 8 KB (unas 2000
  variables).

### 6.3 *Green flags*

- Todo se reproduce con un solo comando y queda en `resultados/e1.csv`.
- La verdad es conocida y la métrica es estricta: foto idéntica bit a bit.
- El diagnóstico `obj(solver) − obj(verdad)` distingue «el modelo está mal» de «el solver no
  llega».
- La decodificación sigue siendo quien verifica: si esto se integra, nada llega al usuario como
  «OK» sin pasar por el validador.

### 6.4 Variantes y caminos

- **Costo dependiente del camino**, decodificando el prefijo real. Es lo que hacen Pal y Memon
  con la voraz secuencial. En un MILP exige otra formulación, por ejemplo generación de columnas
  con caminos completos como columnas.
- **Programación por restricciones** (CP-SAT con `AddCircuit`) en lugar de *callbacks*.
- **Aprender `c_ij`** a partir de pares de fragmentos sintéticos.

## 7. Amenazas a la validez

- **Datos:** son sintéticos, de una sola configuración de cámara y con RST en cada fila. No se
  probó ninguna tarjeta real.
- **Repeticiones:** solo hay 3 semillas por casilla; a 8 KB, el modelo exacto solo corrió con 2.
- **Comparaciones:** no se comparó con HiGHS ni con la versión secuencial de Pal y Memon.
- **Alcance:** los demás modelos (M2–M5) siguen sin experimento.

## 8. Trabajo futuro

1. **Mejorar el costo antes que el solver.** Medir los dos bordes también en clusters sin
   ninguna fila entera, decodificando desde el RST más cercano. Después, repetir E1 a 8 y 4 KB
   con la licencia completa.
2. **E1 sin RST**, con una formulación de costo dependiente del camino (generación de columnas).
3. ~~Integrar en QuickRevive la heurística voraz con este costo.~~ Hecho (§4.2 y §5.4).
   ~~Los clusters sin ningún marcador y las fotos sin RST.~~ Hecho en el
   [artículo 8](08_reensamblado_sin_marcas.md).
4. **El resto de la agenda:** M1 y M2 juntos, y M4 cuando exista la copia con varias lecturas.
   E3 (M3) ya está hecho (§5.5): queda llevar la programación dinámica a `reparar_video` y
   separar los cuadros de otra grabación por su contenido.

## Referencias

- Pal, A., Memon, N. (2006). *Automated reassembly of file fragmented images using greedy
  algorithms.* IEEE TIP 15(2).
- Pal, A., Sencar, H. T., Memon, N. (2008). *Detecting file fragmentation point using sequential
  hypothesis testing.* Digital Investigation 5.
- Dantzig, G., Fulkerson, R., Johnson, S. (1954). *Solution of a large-scale traveling-salesman
  problem.* Operations Research 2(4).
- Gurobi Optimization, *Callbacks and lazy constraints*, documentación de `gurobipy`.
- Huangfu, Q., Hall, J. (2018). *Parallelizing the dual revised simplex method* (HiGHS).
