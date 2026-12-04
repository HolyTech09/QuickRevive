# 1. Recuperación de fotos y videos de tarjetas SD dañadas: copia por fases, FAT tolerante y búsqueda por firmas con validación

**Español** · [English](../en/01_card_recovery.md)

*Serie técnica de QuickRevive, artículo 1. Todo lo que se afirma aquí remite a una función del
repositorio, a una prueba o a una medición descrita en la sección 6.*

## Resumen

Se describe el motor de recuperación de QuickRevive, una aplicación de escritorio para Windows,
100 % local, que rescata fotos y videos de tarjetas SD con el índice dañado o con sectores
ilegibles. El proceso tiene tres etapas: (1) una copia del dispositivo a una imagen `.img`, por
fases y al estilo de GNU ddrescue, con un mapa de estados por intervalo, reanudación tras una
desconexión y lecturas con tiempo límite; (2) una lectura tolerante de MBR/GPT, FAT12/16/32 y
exFAT que se usa solo como *pista* (geometría, cadenas, nombres), con fusión de FAT1 y FAT2
por puntuación; y (3) una búsqueda por firmas alineada a cluster que mide el tamaño real de cada
archivo recorriendo su estructura interna (segmentos JPEG, trozos RIFF/AVIX, átomos ISO-BMFF,
EBML, paquetes TS). Cada archivo extraído se **valida decodificándolo** y se clasifica como OK,
PARCIAL o FALLO. Nunca es OK si toca una zona que no se pudo leer. En la tarjeta real que
originó el proyecto (FAT32, 3,9 GB) se recuperan 116 JPEG, todos OK, y 7 AVI con su tamaño
exacto en 86,8 s. La batería de pruebas de este artículo suma 185 casos que pasan.

**Palabras clave:** recuperación de datos, ddrescue, mapfile, FAT32, exFAT, *file carving*,
JPEG, AVI/OpenDML, MP4, validación.

## 2. Introducción

**Problema de usuario.** Una tarjeta de cámara deja de abrirse en Windows o muestra carpetas con
nombres absurdos. Las fotos y los videos suelen seguir ahí, pero el índice que dice dónde están
(FAT y directorios) está roto, y la tarjeta puede fallar o desconectarse mientras se lee.

**Problema formal.** Sea la tarjeta un arreglo de sectores $D = (s_0, \dots, s_{N-1})$, con
$|s_i| = 512$ B y $T = 512N$ bytes en total. Una lectura $r(a, n)$ devuelve los $n$ bytes desde
$a$ o falla con uno de tres modos: *sector ilegible* (error de E/S), *lenta* (más de
$\tau = 5$ s, `discos._LIMITE_LECTURA_S`) o *ausente* (el dispositivo desapareció). Se quiere:

1. Una imagen $I$ con $I[a..b) = D[a..b)$ en todo lo legible, ceros en lo ilegible y el conjunto
   de sectores ilegibles $B$ conocido con exactitud, sin confundir *ausente* con *ilegible*.
2. A partir de $I$ y $B$, un conjunto de archivos $\{(o_k, \ell_k, t_k)\}$ (desplazamiento,
   longitud, tipo), cada uno con un estado $e_k \in \{\text{FALLO} < \text{PARCIAL} < \text{OK}\}$
   que solo vale OK si el archivo se decodificó entero y no cruza $B$.

**Contribuciones.**
- Una reimplementación propia del algoritmo de fases de ddrescue con mapa compatible con su
  formato, *deshacer* de los fallos debidos a desconexión y reanudación verificada byte a byte
  (`recuperador/core/discos.py`).
- Una lectura de FAT que fusiona FAT1 y FAT2 por puntuación y una lectura de exFAT con sumas de
  comprobación, mapa de bits y `NoFatChain` (`recuperador/core/sistema_archivos.py`).
- Un *carving* estructural en el que el tamaño sale del propio archivo y salta archivos enteros,
  lo que evita los JPEG falsos dentro de un AVI MJPEG (`recuperador/core/firmas.py`,
  `recuperador/core/recuperacion.py:_buscar`).
- Una política de validación que no declara éxito sin decodificar
  (`recuperacion.py:_validar*`).

## 3. Trabajo relacionado

El artículo 0 ([estado del arte](_investigacion_estado_del_arte.md)) revisa 27 proyectos. Los
pertinentes aquí son estos:

| Herramienta | Qué hace | Qué tomamos / en qué diferimos |
|---|---|---|
| GNU ddrescue ([gnu.org/software/ddrescue](https://www.gnu.org/software/ddrescue/)) | Copia de rescate con *mapfile*; fases *copying*, *trimming*, *scraping*, *retrying*; salto exponencial hasta el 1 % del disco | Mismos estados (`? * / - +`) y mismo formato de mapa; salto exponencial con tope del 1 %. No hay *fill mode*, *domain mapfile* ni `--min-read-rate`: lo lento se corta con un tiempo límite fijo. Código propio (ddrescue es GPL-3.0). |
| PhotoRec ([cgsecurity.org/wiki/PhotoRec](https://www.cgsecurity.org/wiki/PhotoRec), [github.com/cgsecurity/testdisk](https://github.com/cgsecurity/testdisk)) | *Carving* de más de 480 extensiones en límites de bloque; tamaño de bloque por MCD si el arranque está dañado; trunca al tamaño declarado (RIFF, átomos) | Búsqueda en límites de cluster y tamaño por estructura. No inferimos el cluster por MCD: contrastamos el arranque con su copia de reserva y puntuamos la geometría (§4.2). |
| foremost ([github.com/korczis/foremost](https://github.com/korczis/foremost)) | Cabecera/pie y extractores por formato | Usamos extractores por formato, no pies fijos. |
| Scalpel ([github.com/sleuthkit/scalpel](https://github.com/sleuthkit/scalpel)) | Cabecera/pie rápido, multihilo | No hay paralelismo: la búsqueda va en un solo hilo sobre `mmap`. |
| jpeg-fragments ([github.com/parsingdata/jpeg-fragments](https://github.com/parsingdata/jpeg-fragments)); van der Meer et al., DFRWS EU 2024 | Punto de fragmentación JPEG exacto por errores Huffman | No está implementado; es trabajo futuro (§9). |
| Pal y Memon / Garfinkel | Reensamblado como $k$ caminos disjuntos; *bifragment gap carving* | Implementada la voraz *Parallel Unique Path* para JPEG con RST (`reensamblar_jpeg`, artículo 7, §4.2); el modelo exacto queda en `experimentos/`. |
| dvrescue ([github.com/mipops/dvrescue](https://github.com/mipops/dvrescue)) | Fusiona varias lecturas cuadro a cuadro | Tampoco hay fusión de lecturas: es trabajo futuro. |

## 4. Método

### 4.1 Copia por fases (estilo ddrescue)

**Modelo de estados.** El mapa $\sigma$ es una partición de $[0, T)$ en intervalos semiabiertos
contiguos, cada uno con un estado de $\Sigma = \{\texttt{?}, \texttt{*}, \texttt{/},
\texttt{-}, \texttt{+}\}$: sin intentar, sin recortar, sin raspar, malo y hecho
(`discos.SIN_INTENTAR … HECHO`). Se representa con dos listas paralelas `ini[]` y `est[]`
(`discos._Mapa`) y cumple tres invariantes:

- **I1:** `ini[0] = 0` y los intervalos cubren $[0,T)$ sin solaparse.
- **I2:** dos intervalos vecinos nunca tienen el mismo estado (se funden en `_Mapa.marcar`).
- **I3:** `cuenta[e]` es la suma exacta de las longitudes en estado $e$, y se actualiza de forma
  incremental.

`estado(pos)` cuesta $O(\log k)$ (bisección), con $k$ el número de intervalos.
`marcar(a, b, e)` cuesta $O(\log k + k)$ en el peor caso, porque reescribe una porción de las
listas. La imagen $I$ se define así:
$I[x] = D[x]$ si $\sigma(x) = \texttt{+}$, y $0$ si no.

**Transiciones permitidas** (por fase, en `_Copia.ejecutar`):

```
fase 1 (copia):     ?  -> +  |  *        bloques de 64 KiB (BLOQUE_COPIA)
fase 2 (recorte):   *  -> +  |  -  |  /  desde los dos bordes, sector a sector
fase 3 (raspado):   /  -> +  |  -        sector a sector; muestreo en zonas muertas
fase 4 (reintento): -  -> +              R pasadas alternando sentido (R = 1 por defecto)
```

**Fase 1, con saltos.** Tres pasadas: hacia delante con salto, hacia atrás con salto, y un
barrido sin salto de lo que quedó en `?` (`_pasada_con_saltos`, `_barrido`). Tras cada fallo, el
salto $J$ se duplica:

$$J_0 = \max(64\,\text{KiB},\ \lfloor T/32768 \rfloor_{64\text{K}}),\quad
J_{m+1} = \min(2J_m,\ J_{\max}),\quad J_{\max} = \max(J_0,\ \lfloor T/100\rfloor_{64\text{K}})$$

Con una lectura buena, $J$ vuelve a $J_0$. Así, una zona muerta de longitud $L$ se cruza con
$O(\log(L/J_0))$ lecturas fallidas en lugar de $L/64\,\text{KiB}$. En el barrido, el bloque
crece hasta 1 MiB si los fallos se encadenan.

**Fase 3 con muestreo.** Tras 64 sectores malos seguidos (`_SECTORES_MUERTOS`), el raspado deja
de ir sector a sector. Pasa a probar tres muestras (principio, medio y final) de trozos que se
duplican hasta 1 MiB. Si ninguna se lee, el trozo queda como `/` (*sin raspar*), no como `-`:
el mapa no finge que se probó (`_raspado`, docstring).

**Desconexión frente a sector malo.** Un error de E/S no distingue «este sector está mal» de «la
tarjeta se fue». La regla es esta (`_Copia.intenta`, `_sigue_ahi`, `_desconectada`):

```
al fallar una lectura:
    fallos += 1
    si winerror ∈ {21, 55, 433, 1167}  o  fallos == 8  o  (fallos-8) % 64 == 0:
        si no _sigue_ahi():           # relee el último punto bueno; si falla, reabre y repite
            para (a,b,e_prev) en reversed(dudosas): marcar(a,b,e_prev)   # deshacer
            lanzar TarjetaDesconectada
al leer bien:  dudosas := ∅ ; fallos := 0
```

`dudosas` guarda el estado previo de todo lo marcado como fallo desde la última lectura buena.
Por eso una desconexión no deja sectores sanos anotados como ilegibles. Al final de la copia se
hace una comprobación más, por si la tarjeta se fue justo en la última racha.

**Lecturas que se cuelgan.** Una lectura bloqueada no se interrumpe desde Python. `_LectorDisco`
la ejecuta en un hilo `_Trabajador`. Si pasan $\tau$ segundos, pide a Windows `CancelIoEx`;
si en 2 s más no vuelve, abandona ese manejador, abre otro (solo lectura) y cuenta la lectura
como fallida (`LecturaLenta`).

**Persistencia y reanudación.** Cada 30 s (`_GUARDAR_MAPA_CADA_S`) se hace `fsync` de la imagen
y luego se escribe el mapa en `<img>.map.tmp`, con `fsync` y `os.replace`: el mapa nunca promete
datos que no estén en disco. `copia_pendiente` acepta continuar si el mapa es coherente, no está
terminado y el tamaño coincide. `misma_tarjeta` compara además hasta 32 sectores ya copiados con
el disco y exige al menos uno no nulo, porque dos tarjetas del mismo modelo miden lo mismo. La
imagen se marca como dispersa (`FSCTL_SET_SPARSE`), así la pasada hacia atrás no obliga a
rellenar con ceros todo lo anterior.

**Progreso por tiempo.** `_Copia.fraccion` estima el tiempo restante como
$\hat t = |\sigma^{-1}(\texttt{?})| / v_1 + n_{\text{sect}} \cdot \hat t_{\text{sect}}$, donde
$v_1$ es el ritmo medido en la fase 1 y $\hat t_{\text{sect}}$ se mide después de 8 lecturas
de un sector. Mientras no hay medida, se supone 4 veces el coste medio de una lectura de la
fase 1 (`_LENTITUD_ZONA_DANADA`, una suposición que no está calibrada). La fracción nunca
retrocede.

### 4.2 Sistema de archivos como grafo (solo pista)

**Geometría.** `abrir_volumen` lee el arranque principal y sus copias de reserva (sector 6 en
FAT32, sector 12 en exFAT). En exFAT descarta las regiones cuya suma de 32 bits no cuadra
(`_suma_arranque_exfat`, que excluye los bytes 106, 107 y 112). Si quedan geometrías distintas,
`_puntuar_geometria` cuenta cuántos inicios de cluster (como mucho $2\cdot10^6$ muestras)
empiezan con una firma de foto, de video o con `".       "` (entrada de carpeta). Gana la que más
acierta; si empatan, la principal.

**FAT como grafo funcional.** Sea $V = \{2, \dots, C+1\}$ y $F: V \to V \cup \{\bot\}$ la tabla.
El grafo $G = (V, \{(c, F(c))\})$ tiene grado de salida $\le 1$, así que cada componente es un
camino o un ciclo con colas. La cadena de un archivo es el camino desde su primer cluster:
`Volumen.cadena` lo recorre con un conjunto de visitados (es $O(L)$ y no se cuelga ante ciclos,
`test_cadena_con_ciclo_no_se_cuelga`). En exFAT, `siguiente(c)` devuelve $c+1$ si $c$ está
dentro de un tramo `NoFatChain` con suma válida, y entonces **no** lee la FAT.

**Fusión de FAT1 y FAT2** (`_fusionar_fats`). Sea $\Delta = \{c : F_1(c) \ne F_2(c)\}$ (en
FAT32 se ignoran los 4 bits altos). Para cada $c \in \Delta$ y cada copia $k$, el valor
$v = F_k(c)$ recibe una puntuación:

| Condición sobre $v$ | Puntos |
|---|---|
| imposible ($v=1$, fuera de rango sin ser marca) o $v = c$ | −6 |
| libre o «malo» | 0 |
| fin de cadena | +3 |
| siguiente válido | +3, más: +2 si $v=c+1$; +2 si nadie fuera de $\Delta$ apunta a $v$ (−3 si alguien sí); −3 si ambas copias dan $v$ por libre; −5 si el cluster $v$ empieza con una firma fuerte de **otro** archivo |
| el sector de 512 B de esa copia tiene más valores imposibles que el de la otra | −2 (−6 si son ≥ 4 más) |

Gana la puntuación mayor. En empate gana la copia con el descriptor de medio correcto y, si no,
FAT1. $\Delta$ se devuelve como `fat_dudosos`, porque la decisión es una hipótesis que luego
confirma el contenido. Coste: $O(|V|)$ para comparar por bloques de 4096 entradas, más
$O(|\Delta|)$ con un recuento por sector que se guarda en caché.

**Directorios sin seguir el árbol.** `Volumen.entradas` recorre **todos** los clusters no
ocupados por un hallazgo y acepta los que parecen directorio (`_parece_dir_fat`,
`_parece_dir_exfat`). Es $O(C)$ y no depende de que la raíz esté sana. Los nombres pasan por dos
filtros: `_nombre_valido`, que rechaza caracteres imposibles en 8.3, extensiones que no casan
con el tipo detectado y nombres reservados; y `_prefijos_sospechosos`, que marca como bit
volteado un prefijo que aparece ≤ 2 veces y difiere en una letra de otro que aparece ≥ 5 veces y
≥ 5 veces más.

### 4.3 Búsqueda por firmas (carving estructural)

**Zonas.** `_zonas` cubre la imagen **entera**. El área de datos de cada volumen se recorre con
paso igual al cluster. Las particiones no reconocidas y los huecos antes, entre y después de los
volúmenes se recorren con paso de 512 B. Si un volumen reconocido no produce ningún hallazgo
alineado, se repite su zona de 512 en 512 (red de seguridad ante una geometría desplazada).

**Detección y medida.** Para cada posición $o$ de la zona:

```
para o en zona, con paso p:
    h := I[o : o+12]
    si prefiltro(h):                    # FFD8, primer byte en {89,47,42,49,4D,52,1A}, h[4]=0x47,
        t := detectar_tipo(I[o : o+16 KiB])          # o átomo ftyp/moov/mdat/wide
        si t ≠ ⊥ y m := medir(t, I, o, fin_zona) ≠ ⊥:
            anotar (o, t, m)
            salto := m.tam si m.fiable si no m.recorrido
            si salto > 0:  o += ⌈salto/p⌉·p ; continuar      # saltar el archivo entero
    o += p
```

`medir` devuelve `Medida(tam, fiable, detalle, recorrido)`. El «fin» de cada formato no es un pie
fijo: se obtiene recorriendo la estructura (`firmas._MEDIDORES`):

| Tipo | Inicio | Fin / tamaño | `fiable` si… |
|---|---|---|---|
| JPEG (`tam_jpeg`) | `FF D8 FF` + marca de `_INICIO_JPEG` | se saltan los segmentos por su longitud (la miniatura EXIF dentro de APP1 no engaña); tras cada SOS, la siguiente marca que no sea relleno ni RST (expresión regular); termina en EOI; extensión MPO por la tabla MPF | se llegó a un EOI tras un SOS |
| JPEG con cabecera rota (`_jpeg_cabecera_rota`) | `FF D8 FF` con segmentos rotos antes del SOS | busca SOS *baseline* válidos en 256 KiB y elige el de más datos (≥ 2 KiB); se detiene si detrás empieza otro JPEG alineado a 512 | nunca (`CABECERA_DANADA`) |
| AVI (`tam_riff`) | `RIFF....AVI ` | $8 + t$, más los trozos `RIFF AVIX` encadenados (OpenDML) | los subbloques de primer nivel suman justo $t$ |
| AVI sin cerrar (`_recorrer_avi`) | RIFF con $t<12$ o cortado | recorre `LIST movi` y los trozos `##dc/##wb/ix##/JUNK…` hasta el primero inválido | nunca; `recorrido` = bytes de trozos completos |
| MP4/MOV/3GP/HEIC (`tam_mp4`) | `ftyp`, `moov`, `mdat`, `wide` | suma de los átomos de primer nivel (32 o 64 bits); se corta si aparece otro `ftyp`, o un segundo `moov` tras `moov`+`mdat` | hay `moov` y `mdat`, o `moof` |
| MKV/WEBM, TS/MTS, PNG, GIF, BMP, TIFF/RAW | firmas propias | EBML `Segment`, paquetes de 188/192 B con `0x47`, trozos hasta `IEND`, etc. | estructura cerrada |

El salto de un archivo fiable es lo que impide que los cuadros MJPEG alineados a cluster dentro
de un AVI se tomen por fotos (`test_jpeg_falso_dentro_de_un_avi`).

**Complejidad.** El prefiltro es $O(1)$ por posición, y hay $O(T/p)$ posiciones. Como los
archivos medidos se saltan, cada byte de un archivo hallado se recorre $O(1)$ veces al medirlo:
la búsqueda es $O(T/p + \sum_k \ell_k)$, es decir, lineal en el tamaño de la imagen.

### 4.4 Extensión, segunda opinión y nombre

**Longitud contigua** (`_tam_contiguo`). Si la medida es fiable, $\ell = m.tam$. Si no, se acota
con, por este orden: el siguiente hallazgo de la misma zona; la longitud de la cadena FAT
($n\cdot$cluster si $n>1$); el tamaño del directorio, si la entrada casa por cluster y su nombre
es válido; un tope por tipo (64 MiB para foto, 512 MiB para TIFF/RAW); y la cola de ceros o de
`0xFF` (`_sin_cola`). Así, una foto cortada no se lleva «el resto de la tarjeta».

**Dos hipótesis** (`_procesar`). $H_1$: el archivo es contiguo desde $o$. Si $H_1$ no da OK y la
cadena FAT tiene ≥ 2 fragmentos, $H_2$: los bytes de la cadena presentados como contiguos por
`VistaCadena`, sin copiar, con búsqueda de tramo por bisección. Se queda el candidato de mayor
rango en el orden FALLO < PARCIAL < OK. La FAT se consulta **después** del contenido: con datos
contiguos, los «saltos falsos» de la FAT no afectan.

**Nombre** (`_elegir_nombre`): primero, la entrada de directorio del mismo cluster con nombre
válido. Si no la hay, la única entrada con el mismo tamaño (solo si la medida es fiable). Si
tampoco, la fecha EXIF `AAAA-MM-DD_HHMMSS` o `REC_<cluster>`. Los nombres nunca se repiten
(`ruta_unica`, apertura con `'xb'`).

### 4.5 Validación y clasificación

Sea $\text{dec}(f)$ «se decodifica entero sin errores», $\text{fiab}(f)$ «la estructura se vio
cerrada y se escribieron todos los bytes» y $B(f)$ «algún byte de $f$ cae en un sector
ilegible» (`_Malos.toca`, $O(\log |B|)$, con los tramos leídos de `<img>.log`). Entonces:

$$e(f) = \begin{cases}
\text{OK} & \text{dec}(f) \wedge \text{fiab}(f) \wedge \neg B(f) \wedge \neg\text{daño\_oculto}(f)\\
\text{FALLO} & \neg\text{dec}_{\text{tolerante}}(f) \text{ (foto; no se deja archivo)}\\
\text{PARCIAL} & \text{en otro caso}
\end{cases}$$

- **Fotos** (`_validar_foto`): Pillow decodifica de forma estricta y, si falla, de forma
  tolerante. En JPEG, `_dano_jpeg` busca el daño que libjpeg no señala (orden de los RST y
  segunda opinión de ffmpeg), y `_porcentaje_bueno` da el % de filas sanas. RAW: se valida la
  vista previa JPEG más grande (`_validar_raw`). CR3 no tiene validador y queda siempre PARCIAL.
- **Video** (`_validar_medio`, `_validar_video`): ffmpeg decodifica **entero** y
  `reparar_video.medir_dano` cuenta los cuadros dañados (en AVI MJPEG, uno a uno). Para ser OK
  debe tener 0 cuadros dañados y la duración reproducida debe alcanzar la declarada (tolerancia
  $\max(0{,}5\,\text{s},\ 3\,\%)$). Un video entero que no se reproduce queda en PARCIAL, nunca
  en FALLO.
- **Rescates adicionales:** si una foto no sale OK, se guarda aparte su vista previa incrustada
  (`_rescatar_vista`). Los JPEG con el inicio dañado se dejan para el final y se rehacen con su
  propia cabecera o con la de una foto sana cercana de la misma tarjeta (`_Donantes`,
  `_arreglar_inicio`; el detalle está en el artículo 2). Los archivos que el índice nombra pero
  cuyo primer sector es ilegible salen como FALLO sin archivo (`_perdidos`).

## 5. Implementación

| Pieza | Archivo:función |
|---|---|
| Listado de discos (PowerShell `Get-Disk`, plan B WMI) | `core/discos.py:listar_discos` |
| Lector con tiempo límite y `CancelIoEx` | `core/discos.py:_LectorDisco`, `_Trabajador`, `_cancelar_lectura` |
| Mapa (formato ddrescue) | `core/discos.py:_Mapa`, `leer_mapa`, `copia_pendiente`, `misma_tarjeta` |
| Fases 1–4 | `core/discos.py:_Copia._pasada_con_saltos`, `_barrido`, `_recorte`, `_raspado`, `_reintentar`, `ejecutar` |
| API de copia | `core/discos.py:crear_imagen` → `{bytes, sectores_malos, bytes_ilegibles, bytes_rescatados, mapa, reanudada}` |
| Particiones y geometría | `core/sistema_archivos.py:localizar_particiones`, `abrir_volumen`, `_elegir_parametros` |
| FAT / exFAT | `core/sistema_archivos.py:Volumen`, `_fusionar_fats`, `_cargar_tramos`, `mapa_bits`, `VistaCadena` |
| Detección y medida | `core/firmas.py:detectar_tipo`, `medir`, `tam_*` |
| Orquestación | `core/recuperacion.py:recuperar`, `_zonas`, `_buscar`, `_tam_contiguo`, `_procesar`, `_validar` |
| Trabajo completo (copia → recuperación, reanudación, notas al usuario) | `servicio/trabajos.py:trabajo_recuperar`, `_copia_a_medias` |

Invariantes de seguridad del código: el origen se abre siempre en `'rb'` (`_abrir_origen`) y la
imagen con `mmap.ACCESS_READ`. Las salidas se crean con `'xb'`. El disco del sistema se rechaza
(`crear_imagen` lanza `ValueError`) y la imagen no puede guardarse en la misma unidad de la
tarjeta. `test_los_motores_no_escriben_en_la_tarjeta_de_origen` comprueba estas garantías.

## 6. Evaluación

**Preguntas.** P1: ¿la copia por fases es exacta y reanudable? P2: ¿la lectura de FAT/exFAT
tolera los daños típicos? P3: ¿el *carving* mide bien los tamaños y no inventa archivos? P4:
¿la clasificación OK/PARCIAL/FALLO es honesta? P5: ¿se iguala el caso real?

**Montaje.** Python 3.14.7 en Windows 11. Las imágenes son sintéticas y se construyen en las
pruebas (`tests/test_recuperacion.py:ImagenFat`, `tests/test_exfat.py:ImagenExfat`, escrita
byte a byte según la especificación de Microsoft). La copia se prueba con un disco simulado
inyectado (`tests/test_imagen_fases.py:DiscoSimulado`) que tiene sectores malos, sectores
«flojos» (ceden al $n$-ésimo intento), zonas lentas y desconexión tras $n$ lecturas.

**Resultados de las pruebas** (ejecutadas para este artículo, una a una):

| Archivo | Casos | Tiempo | Cubre |
|---|---|---|---|
| `tests/test_imagen_fases.py` | 32 ✔ | 14,2 s | P1: copia idéntica, 4 fases en orden, salto exponencial, zona lenta, reintentos, formato de mapa, guardado atómico, mapa de ddrescue, desconexión y reanudación, `CancelIoEx` real |
| `tests/test_recuperacion.py` | 44 ✔ | 102 s | P2–P5: firmas, tamaños, FAT12/16/32, ciclos, fragmentado, JPEG falso en AVI, sin sistema de archivos, no sobrescribir, cancelación, regresión con la tarjeta real |
| `tests/test_reensamblar_jpeg.py` | 10 ✔ | 15 s | P3: fotos en trozos en una tarjeta formateada (sin FAT ni directorio) reunidas por su contenido, con EXIF, con intervalos menores que una fila, sin RST (método secuencial) y con trozos que empiezan sin marcador; una foto distinta no se da por buena ni se mezclan fotos con las mismas tablas; la medida no se salta la cabecera de otra foto |
| `tests/test_exfat.py` | 45 ✔ | 0,8 s | P2: geometría y suma de exFAT, mapa de bits, `NoFatChain`, nombres largos, borrados, fusión FAT1/FAT2, `enlace_sospechoso`, geometría de la tarjeta real |
| `tests/test_rescate_fotos.py` | 23 ✔ | 4,3 s | P4: % y altura del daño, vistas previas, cabecera rehecha |
| `tests/test_hallazgos_motor.py` | 24 ✔ | 7,8 s | P3–P4: hallazgos de una revisión adversarial (centro de video destruido, MP4 pegados, PNG con alto volteado, bits volteados en el arranque…) |
| `tests/test_revision.py` | 17 ✔ | 7,6 s | P1–P4: tiempo restante, registros viejos, exFAT reformateado, filas de archivos perdidos |
| **Total** | **185 ✔** | | |

Reproducir: `python -m pytest -q tests/test_imagen_fases.py` (y lo mismo con los demás archivos).

Resultados destacados, con las cifras que afirman las propias pruebas:

- **Salto exponencial** (`test_ante_errores_salta_cada_vez_mas_lejos…`): en un disco de 64 MiB
  con 32 MiB muertos seguidos, las separaciones entre bloques fallidos son 128, 192, 320 y 576
  KiB ($64\text{K} + J_m$). Los 32 MiB buenos se leen **antes** de la primera lectura de un solo
  sector, y en total hay < 1 500 lecturas fallidas para 65 536 sectores muertos. Lo que no se
  probó uno a uno queda como `/`.
- **Reanudación exacta** (`test_reanudada_es_identica_byte_a_byte…`, 9 puntos de corte): con
  desconexiones repetidas ($\ge 2$), la imagen final es idéntica byte a byte a la de una copia
  sin interrupciones, con los mismos sectores malos y las mismas zonas `+`.
- **Desconexión ≠ sector malo** (`test_los_fallos_por_desconexion_no_se_apuntan…`): tras un corte
  en el bloque $k$, el mapa es exactamente `[(0, k·64K, '+'), (k·64K, resto, '?')]` y no hay
  `.log`.
- **Reintentos acotados** (`test_reintentos_limitados…`): un sector que nunca cede recibe
  $1 + R$ lecturas de un sector.

**Caso real (P5).** Es la tarjeta de una cámara compacta Nikon: FAT32 de 3 909 091 328 bytes,
cluster de 32 KiB, 119 040 clusters, área de datos en el byte 8 388 608
(`test_regresion_geometria_sd_nikon`). Según `docs/DISENO.md`, tenía el directorio lleno de bits
volteados y 4 saltos falsos en la FAT, con los datos intactos y contiguos. La copia de esa
tarjeta registró 0 sectores ilegibles (cabecera de su `.log`). Las dos copias de la FAT son
iguales (`fat_dudosos = ∅`), así que la fusión no interviene. Ejecutando
`python -m pytest -q -s tests/test_recuperacion.py -k nikon` (modo `_efimero`: cada archivo se
escribe, se valida y se borra):

| Medida | Valor |
|---|---|
| JPEG recuperados | 116 (4000×3000), **116 OK** |
| AVI MJPEG recuperados | 7, con tamaños exactos de 80 907 548 a 1 592 262 236 B (dos con trozos `AVIX`) |
| Estado de los AVI | 4 OK; 3 PARCIAL con 22/40 156, 26/45 001 y 2/2 860 cuadros dañados (0,05–0,07 %); uno de ellos con el índice interno dañado (sin reparar solo se ven 5,5 de 22,3 min) |
| Resultados totales | 123, ningún falso positivo |
| Tiempo | 86,8 s para toda la tarjeta (54,1 s si solo se buscan AVI), en la máquina de desarrollo |

El guion original del que nació el motor también sacaba 116 JPEG y 7 AVI (`docs/DISENO.md`).
El motor nuevo los iguala y añade la clasificación por cuadros. Los tres PARCIAL no son un
defecto de la búsqueda: el tamaño coincide al byte, y el daño está dentro del flujo.

**Lo que no se midió.** No hay medida de: el rendimiento de la copia sobre una tarjeta física
que esté fallando (solo con el simulador; el único contacto con Windows real es
`test_windows_suelta_de_verdad_una_lectura_bloqueada`); la precisión y la exhaustividad sobre
un corpus fragmentado real; ni el hardware exacto de los tiempos anteriores.

**Frente a PhotoRec (E4, [experimentos/comparativa](../../experimentos/comparativa/README.md)).**
En la tarjeta Nikon las dos herramientas sacan las mismas 116 fotos, byte a byte (PhotoRec
guarda además 505 JPEG más, que no se revisaron; lo más probable es que sean las vistas
previas internas). En tarjetas sintéticas formateadas con fotos en trozos, PhotoRec saca solo
las que quedaron seguidas (22–78 %) y QuickRevive las reúne (82–100 %). **Límite conocido:** en
5 de 720 fotos sintéticas el tallado contiguo dio por buena (OK) una mezcla de dos fotos de la
misma cámara: tras la cabecera seguía un cluster de la otra y el Huffman se resincroniza. Los
cuatro detectores probados confunden estas mezclas con fotos reales (detalle en E4).

## 7. Discusión

### 7.1 Fallos encontrados y su arreglo (cada uno tiene una prueba)

| Fallo | Causa | Arreglo |
|---|---|---|
| Fotos falsas dentro de los AVI | En un AVI MJPEG hay cuadros `FFD8` alineados a cluster por casualidad | Saltar el archivo entero por su tamaño RIFF/AVIX; `_firma_fuerte` exige `Exif`/`JFIF` al puntuar la FAT |
| Una tarjeta que se desconecta deja «sectores malos» falsos | Los errores tras la desconexión se anotaban como `-` | La lista `dudosas` y deshacer en `_desconectada` |
| La barra llegaba al 95 % en el paso 1 y se quedaba parada | El avance se contaba en bytes | El avance se cuenta en tiempo estimado (`fraccion`) |
| Una foto cortada seguida de ceros «se llevaba» la tarjeta | Una medida no fiable sin tope | `_TOPE_POR_TIPO` y `_sin_cola` |
| Un video con el centro destruido salía OK | Solo se probaban el principio y el final | Decodificar entero y comparar con la duración declarada |
| Dos MP4 pegados se fundían | La suma de átomos seguía hasta el siguiente archivo | Cortar en un nuevo `ftyp` o en un `moov` repetido |
| Un directorio exFAT de antes de un formateo rápido mandaba | Sus conjuntos tienen la suma correcta | Exigir que el cluster de ese directorio esté ocupado según el mapa de bits |
| Un bit volteado en el arranque desplazaba toda la zona de datos | Se confiaba en el arranque principal | Copias de reserva y `_puntuar_geometria`, y repetir la búsqueda de 512 en 512 si no aparece nada |
| Un PNG con el alto volteado agotaba la memoria | El tamaño declarado se creía | Prueba de regresión `test_png_con_un_bit_volteado…` |
| Se continuaba la copia de otra tarjeta del mismo tamaño | El mapa solo guarda $T$ | `misma_tarjeta` (compara sectores con contenido) |

### 7.2 Lecciones

1. **El índice es una pista, no la verdad.** En la tarjeta real, el contenido contiguo bastó;
   seguir la FAT habría seguido los 4 saltos falsos.
2. **El tamaño debe salir del archivo.** Lo que hace fiable el *carving* es saltar archivos
   completos y medidos, no la firma.
3. **«No sé» no es «no hay».** `listar_discos` lanza una excepción si la consulta falla, en vez
   de devolver una lista vacía; `/` no se convierte en `-`; lo ilegible nunca da OK.
4. **Deshacer es más barato que adivinar.** Marcar con optimismo y deshacer ante una
   desconexión evita tener que clasificar cada error en el momento.

### 7.3 Red flags y green flags (señales en una tarjeta concreta)

| 🚩 Red flag | ✅ Green flag |
|---|---|
| Un volumen reconocido sin ningún hallazgo alineado (geometría desplazada) | El arranque principal y la copia coinciden; la suma de exFAT cuadra |
| `fat_dudosos` grande, o sectores de la FAT con ≥ 4 valores imposibles | FAT1 = FAT2 |
| Mucho `/` en el mapa (zonas que no se rasparon) | El mapa termina con `+` y `sectores_malos = 0` |
| Archivos medidos como `cortado` o `estructura dudosa` | `Medida.fiable` y la estructura se cierra (EOI, RIFF coherente, `moov`+`mdat`) |
| Prefijos de nombre «casi iguales» (bits volteados) | Una sola entrada por cluster y nombre que casa con el tipo |

### 7.4 Caminos descartados y variantes

- **Confiar en la FAT y en el directorio** (como hace una lectura normal del sistema de
  archivos): descartado por el caso real. La FAT solo es la segunda opinión.
- **Salto fijo en la fase 1:** se cambió por el salto exponencial de ddrescue.
- **Rust u otro lenguaje compilado:** descartado en `docs/DISENO.md`, porque el cuello de botella
  es la lectura del dispositivo. Ese cuello de botella no se ha medido con una tarjeta lenta.
- **Inferir el cluster por MCD (PhotoRec):** no se implementó. Se prefirió contrastar el
  arranque con su copia y puntuar la geometría. Sin arranque legible, la búsqueda cae a pasos de
  512 B, que es correcto pero más lento.
- **Fill mode de ddrescue:** no se adoptó. Lo ilegible se rellena con ceros y se anota aparte en
  `<img>.log`, que `recuperar` lee para degradar a PARCIAL. Un patrón reconocible en la propia
  imagen sería redundante con el registro, pero más robusto si este se pierde.
- **`Volumen.enlace_sospechoso`** (salto de la FAT que difiere en un bit de $c+1$ y apunta a una
  cadena huérfana) estaba implementado y probado (`test_enlace_sospechoso_bit_volteado…`), pero
  `recuperacion.py` no lo usaba; se descubrió al escribir este artículo. Ahora es la tercera
  hipótesis de `_procesar`: si ni la lectura seguida ni la cadena tal cual sacan el archivo, se
  prueba `Volumen.cadena_corregida`, que sigue por el cluster consecutivo en esos enlaces
  (`test_archivo_fragmentado_con_un_bit_volteado_en_la_fat`, que fallaba antes).
- **Variantes disponibles:** `recuperar(tipos=…)` (filtro, que informa de lo omitido);
  `_efimero` (validar sin ocupar disco); `crear_imagen(reintentos=R, limite_lectura_s=τ,
  conservar_al_cancelar=…)`.

## 8. Amenazas a la validez y limitaciones

- **Validez externa:** solo hay **una** tarjeta real, y no tenía sectores ilegibles ni
  fragmentación (datos contiguos, FAT1 = FAT2). Las rutas de copia con fallos, de fusión de FAT
  y de cadena fragmentada solo se han ejercitado con datos sintéticos.
- **Simulador frente a hardware:** `DiscoSimulado` modela fallos limpios. Un lector USB real
  puede reintentar por su cuenta, reiniciar el bus o devolver basura sin error. Esto último no
  se detecta: no hay verificación de integridad por sector.
- **Constantes sin calibrar:** $\tau = 5$ s, el umbral de 8 y 64 fallos, el factor 4 de
  `_LENTITUD_ZONA_DANADA` y los topes por tipo se eligieron a mano.
- **Fragmentación:** con la FAT correcta (o con enlaces de un solo bit volteado) se reúne
  cualquier archivo. Con la FAT perdida solo se reúnen las fotos JPEG, por su contenido
  (`reensamblar_jpeg`, artículo 7, §4.2, y artículo 8). Con marcas de reinicio (RST) se usa
  una voraz con todas a la vez y lo que pasa las comprobaciones sale OK. Sin ellas, un método
  secuencial, foto a foto, cuyo resultado sale PARCIAL con un aviso (nada confirma cada
  unión). Lo que no sale queda PARCIAL (la parte de arriba).
- **Validadores:** OK depende de Pillow y ffmpeg. En video que no es MJPEG, el recuento de
  cuadros dañados es aproximado y por lo bajo (`docs/DISENO.md`). CR3 no tiene validador.
- **Rendimiento:** la búsqueda corre en un solo hilo. Los tiempos se midieron en una sola
  máquina y sin repetir.

## 9. Trabajo futuro

1. **Copia:** `--min-read-rate` (tratar lo lento como error según el ritmo, no solo con un tope
   de tiempo), *domain mapfile* (leer primero la FAT, los directorios y los clusters de los
   archivos elegidos) y fusionar mapas de varias lecturas o lectores, al estilo de `ddrescuelog`
   y del `dvmerge` de dvrescue
   ([gnu.org/software/ddrescue/manual](https://www.gnu.org/software/ddrescue/manual/ddrescue_manual.html),
   [github.com/mipops/dvrescue](https://github.com/mipops/dvrescue)).
2. **Validador JPEG estricto** que señale el byte exacto donde se rompe un fragmento, a partir
   de errores Huffman y RST fuera de orden
   ([jpeg-fragments](https://github.com/parsingdata/jpeg-fragments); van der Meer et al., DFRWS
   EU 2024, DOI 10.1016/j.fsidi.2023.301687), y **bifragment gap carving** (Garfinkel, DFRWS
   2007): probar huecos $(i, \ell)$ alineados a cluster entre cabecera y pie hasta que valide.
3. **Reensamblado global como programación entera** (Gurobi). Nodos: cabeceras, fragmentos
   huérfanos (rachas de clusters que no pertenecen a ningún archivo OK) y un nodo de fin.
   Variables binarias $x_{ij}$ («el fragmento $j$ sigue a $i$») con coste $c_{ij}$, infinito si
   la unión no decodifica; grado de entrada y de salida $\le 1$; caminos que empiezan en
   cabeceras, con eliminación *lazy* de subciclos. Se minimiza
   $\sum c_{ij}x_{ij} + \lambda\cdot\#\text{sin asignar}$. Es el problema de $k$ caminos
   disjuntos en vértices de Pal y Memon, resuelto de forma exacta en lugar de voraz. El modelo
   completo está en el artículo 7.
4. Inferir el tamaño del cluster por MCD cuando no haya un arranque legible. (Conectar
   `enlace_sospechoso` ya está hecho, §7.)
5. ~~Banco de pruebas comparativo con PhotoRec~~: hecho con fragmentación sintética (E4,
   arriba). Falta con sectores malos.

## 10. Referencias

1. GNU ddrescue, manual. https://www.gnu.org/software/ddrescue/manual/ddrescue_manual.html
2. C. Grenier, TestDisk/PhotoRec. https://www.cgsecurity.org/wiki/PhotoRec · https://github.com/cgsecurity/testdisk
3. foremost (espejo). https://github.com/korczis/foremost
4. Scalpel. https://github.com/sleuthkit/scalpel
5. J. van der Meer, J. van den Bos, H. Jonker, J. Dassen, «Problem solved: A reliable, deterministic method for JPEG fragmentation point detection», *FSI: Digital Investigation* 48 (2024), DFRWS EU. DOI 10.1016/j.fsidi.2023.301687. Código: https://github.com/parsingdata/jpeg-fragments
6. A. Pal, H. T. Sencar, N. Memon, «Detecting file fragmentation point using sequential hypothesis testing», DFRWS 2008; H. T. Sencar, N. Memon, «Identification and recovery of JPEG files with missing fragments», DFRWS 2009.
7. S. Garfinkel, «Carving contiguous and fragmented files with fast object validation», DFRWS 2007 (*bifragment gap carving*).
8. dvrescue. https://github.com/mipops/dvrescue
9. Microsoft, *exFAT file system specification*. https://learn.microsoft.com/en-us/windows/win32/fileio/exfat-specification
10. QuickRevive, artículo 0: [estado del arte](_investigacion_estado_del_arte.md); `docs/DISENO.md` (contrato y caso real).
