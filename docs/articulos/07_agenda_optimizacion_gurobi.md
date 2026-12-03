# Agenda de investigación: problemas de recuperación forense planteados como programación entera

**Serie técnica QuickRevive, artículo 7 (propuesta; nada de esto está implementado todavía)**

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

Este artículo es una **agenda**: no contiene resultados. Todo número que aparezca es un diseño
experimental, no una medición.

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
Es una conjetura que el experimento debe comprobar.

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

## 4. Implementación propuesta

```
experimentos/
  gurobi/
    generar_tarjeta.py      # E1: JPEG sintéticos → clusters → imagen FAT32 barajada
    costos.py               # filtro Huffman y discontinuidad de borde (reusa core/reparar_jpeg)
    voraz.py                # Greedy Unique Path (línea base)
    m1_reensamblado.py      # gurobipy + callback lazy
    medir.py                # % idénticas, % decodificables, tiempo, gap → CSV
```

- **Dependencias:** `gurobipy` solo en `experimentos/`. La aplicación no dependerá de Gurobi.
- **Integración futura:** la aplicación solo aceptaría un solver libre (HiGHS vía `scipy.optimize.milp`)
  o la heurística, porque el instalador no puede llevar una licencia comercial.
- **Licencia de Gurobi:** la del autor es personal y solo se usa para los experimentos.

## 5. Evaluación

Pendiente. Este artículo se actualizará con:

- Tablas de E1 para cada `p`.
- Curvas de tiempo frente a número de fragmentos.
- La brecha entre la heurística, HiGHS y Gurobi.

## 6. Discusión anticipada

### 6.1 *Red flags* previstas

- **La calidad depende de `c_ij`.** Un óptimo exacto de un costo malo sigue siendo malo. Hay que
  medir cuánto aporta el solver frente a cuánto aporta un mejor costo; por ejemplo, la heurística
  con el costo nuevo.
- **Datos sintéticos.** Las cámaras reales fragmentan según su sistema de archivos y su forma de
  escribir. Hay que validar con al menos una tarjeta real de prueba (sin fotos personales: llenarla
  con fotos sintéticas, borrar y reescribir).
- **Dependencia de una licencia comercial.** La aplicación debe funcionar sin Gurobi.

### 6.2 *Green flags*

- La verificación por decodificación hace que una mala solución del modelo nunca llegue al
  usuario como «OK».
- Los modelos M1 y M2 comparten datos y se pueden resolver juntos.
- Cada modelo tiene una línea base existente con la que compararse.

### 6.3 Variantes

- **Para M1:** programación por restricciones (CP-SAT de OR-Tools), con `AddCircuit` en lugar de
  callbacks.
- **Para M3:** un modelo oculto de Markov con Viterbi, que sería la versión probabilística.
- **Aprender `c_ij`:** un clasificador entrenado con pares de fragmentos sintéticos.

## 7. Amenazas a la validez

Hasta que E1 se ejecute, **ninguna** afirmación de mejora está demostrada. La estimación de
tiempos (§3.1) es una conjetura basada en la experiencia con modelos parecidos, no una medición.

## 8. Trabajo futuro

Orden propuesto:

1. E1 con M1.
2. M1 + M2 juntos.
3. E3 con M3 y recursos.
4. M4, cuando exista la copia con varias lecturas.

## Referencias

- Pal, A., Memon, N. (2006). *Automated reassembly of file fragmented images using greedy
  algorithms.* IEEE TIP 15(2).
- Pal, A., Sencar, H. T., Memon, N. (2008). *Detecting file fragmentation point using sequential
  hypothesis testing.* Digital Investigation 5.
- Dantzig, G., Fulkerson, R., Johnson, S. (1954). *Solution of a large-scale traveling-salesman
  problem.* Operations Research 2(4).
- Gurobi Optimization, *Callbacks and lazy constraints*, documentación de `gurobipy`.
- Huangfu, Q., Hall, J. (2018). *Parallelizing the dual revised simplex method* (HiGHS).
