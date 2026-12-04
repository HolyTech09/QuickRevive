# 1. Recovering photos and videos from damaged SD cards: phased copying, tolerant FAT and signature search with validation

[Español](../articulos/01_recuperacion_de_tarjetas.md) · **English**

*QuickRevive technical series, article 1. Every claim made here refers to a function in the
repository, a test or a measurement described in section 6.*

## Abstract

We describe the recovery engine of QuickRevive, a 100 % local Windows desktop application that
rescues photos and videos from SD cards with a damaged index or with unreadable sectors. The
process has three stages: (1) a copy of the device to an `.img` image, in phases and in the style
of GNU ddrescue, with a per-interval state map, resumption after a disconnection, and reads with
a time limit; (2) a tolerant reading of MBR/GPT, FAT12/16/32 and exFAT that is used only as a
*hint* (geometry, chains, names), with FAT1 and FAT2 merged by scoring; and (3) a
cluster-aligned signature search that measures the real size of each file by walking its
internal structure (JPEG segments, RIFF/AVIX chunks, ISO-BMFF atoms, EBML, TS packets). Every
extracted file is **validated by decoding it** and classified as OK, PARCIAL (partial) or FALLO
(failure). It is never OK if it touches an area that could not be read. On the real card that
started the project (FAT32, 3.9 GB), 116 JPEGs are recovered, all OK, plus 7 AVIs with their
exact size, in 86.8 s. The test suite for this article totals 185 passing cases.

**Keywords:** data recovery, ddrescue, mapfile, FAT32, exFAT, *file carving*, JPEG,
AVI/OpenDML, MP4, validation.

## 2. Introduction

**User problem.** A camera card no longer opens in Windows, or it shows folders with absurd
names. The photos and videos are usually still there, but the index that says where they are
(FAT and directories) is broken, and the card may fail or disconnect while it is being read.

**Formal problem.** Let the card be an array of sectors $D = (s_0, \dots, s_{N-1})$, with
$|s_i| = 512$ B and $T = 512N$ bytes in total. A read $r(a, n)$ returns the $n$ bytes starting at
$a$, or fails in one of three modes: *unreadable sector* (I/O error), *slow* (more than
$\tau = 5$ s, `discos._LIMITE_LECTURA_S`) or *absent* (the device disappeared). We want:

1. An image $I$ with $I[a..b) = D[a..b)$ everywhere readable, zeros where unreadable, and the set
   of unreadable sectors $B$ known exactly, without confusing *absent* with *unreadable*.
2. From $I$ and $B$, a set of files $\{(o_k, \ell_k, t_k)\}$ (offset, length, type), each with a
   state $e_k \in \{\text{FALLO} < \text{PARCIAL} < \text{OK}\}$ that is OK only if the file
   decoded completely and does not cross $B$.

**Contributions.**
- Our own reimplementation of the ddrescue phase algorithm, with a map compatible with its
  format, *undo* of failures caused by disconnection, and resumption verified byte by byte
  (`recuperador/core/discos.py`).
- A FAT reader that merges FAT1 and FAT2 by scoring, and an exFAT reader with checksums,
  allocation bitmap and `NoFatChain` (`recuperador/core/sistema_archivos.py`).
- A structural *carving* in which the size comes from the file itself and whole files are
  skipped, which avoids false JPEGs inside an MJPEG AVI (`recuperador/core/firmas.py`,
  `recuperador/core/recuperacion.py:_buscar`).
- A validation policy that never declares success without decoding
  (`recuperacion.py:_validar*`).

## 3. Related work

Article 0 ([state of the art](00_state_of_the_art.md)) reviews 27 projects. The relevant ones
here are these:

| Tool | What it does | What we take / where we differ |
|---|---|---|
| GNU ddrescue ([gnu.org/software/ddrescue](https://www.gnu.org/software/ddrescue/)) | Rescue copy with *mapfile*; *copying*, *trimming*, *scraping*, *retrying* phases; exponential skip up to 1 % of the disk | Same states (`? * / - +`) and same map format; exponential skip capped at 1 %. There is no *fill mode*, *domain mapfile* or `--min-read-rate`: slow reads are cut off with a fixed time limit. Our own code (ddrescue is GPL-3.0). |
| PhotoRec ([cgsecurity.org/wiki/PhotoRec](https://www.cgsecurity.org/wiki/PhotoRec), [github.com/cgsecurity/testdisk](https://github.com/cgsecurity/testdisk)) | *Carving* of more than 480 extensions at block boundaries; block size by GCD if the boot sector is damaged; truncates to the declared size (RIFF, atoms) | Search at cluster boundaries and size from structure. We do not infer the cluster by GCD: we check the boot sector against its backup copy and score the geometry (§4.2). |
| foremost ([github.com/korczis/foremost](https://github.com/korczis/foremost)) | Header/footer and per-format extractors | We use per-format extractors, not fixed footers. |
| Scalpel ([github.com/sleuthkit/scalpel](https://github.com/sleuthkit/scalpel)) | Fast header/footer, multithreaded | There is no parallelism: the search runs in a single thread over `mmap`. |
| jpeg-fragments ([github.com/parsingdata/jpeg-fragments](https://github.com/parsingdata/jpeg-fragments)); van der Meer et al., DFRWS EU 2024 | Exact JPEG fragmentation point from Huffman errors | Not implemented; it is future work (§9). |
| Pal and Memon / Garfinkel | Reassembly as $k$ disjoint paths; *bifragment gap carving* | The greedy *Parallel Unique Path* is implemented for JPEG with RST (`reensamblar_jpeg`, article 7, §4.2); the exact model stays in `experimentos/`. |
| dvrescue ([github.com/mipops/dvrescue](https://github.com/mipops/dvrescue)) | Merges several reads frame by frame | There is no merging of reads either: it is future work. |

## 4. Method

### 4.1 Phased copy (ddrescue style)

**State model.** The map $\sigma$ is a partition of $[0, T)$ into contiguous half-open
intervals, each with a state from $\Sigma = \{\texttt{?}, \texttt{*}, \texttt{/},
\texttt{-}, \texttt{+}\}$: non-tried, non-trimmed, non-scraped, bad and finished
(`discos.SIN_INTENTAR … HECHO`). It is represented by two parallel lists `ini[]` and `est[]`
(`discos._Mapa`) and satisfies three invariants:

- **I1:** `ini[0] = 0` and the intervals cover $[0,T)$ without overlapping.
- **I2:** two neighbouring intervals never have the same state (they are merged in `_Mapa.marcar`).
- **I3:** `cuenta[e]` is the exact sum of the lengths in state $e$, and it is updated
  incrementally.

`estado(pos)` costs $O(\log k)$ (bisection), with $k$ the number of intervals.
`marcar(a, b, e)` costs $O(\log k + k)$ in the worst case, because it rewrites a portion of the
lists. The image $I$ is defined as:
$I[x] = D[x]$ if $\sigma(x) = \texttt{+}$, and $0$ otherwise.

**Allowed transitions** (per phase, in `_Copia.ejecutar`):

```
fase 1 (copia):     ?  -> +  |  *        bloques de 64 KiB (BLOQUE_COPIA)
fase 2 (recorte):   *  -> +  |  -  |  /  desde los dos bordes, sector a sector
fase 3 (raspado):   /  -> +  |  -        sector a sector; muestreo en zonas muertas
fase 4 (reintento): -  -> +              R pasadas alternando sentido (R = 1 por defecto)
```

(Phase 1: copy, 64 KiB blocks; phase 2: trim, sector by sector from both edges; phase 3: scrape,
sector by sector, with sampling in dead zones; phase 4: retry, R passes alternating direction,
R = 1 by default.)

**Phase 1, with skips.** Three passes: forward with skipping, backward with skipping, and a sweep
without skipping over whatever was left as `?` (`_pasada_con_saltos`, `_barrido`). After each
failure, the skip $J$ doubles:

$$J_0 = \max(64\,\text{KiB},\ \lfloor T/32768 \rfloor_{64\text{K}}),\quad
J_{m+1} = \min(2J_m,\ J_{\max}),\quad J_{\max} = \max(J_0,\ \lfloor T/100\rfloor_{64\text{K}})$$

After a good read, $J$ goes back to $J_0$. This way, a dead zone of length $L$ is crossed with
$O(\log(L/J_0))$ failed reads instead of $L/64\,\text{KiB}$. In the sweep, the block grows up to
1 MiB if failures pile up.

**Phase 3 with sampling.** After 64 consecutive bad sectors (`_SECTORES_MUERTOS`), scraping stops
going sector by sector. It switches to trying three samples (start, middle and end) of chunks
that double up to 1 MiB. If none of them can be read, the chunk is left as `/` (*non-scraped*),
not as `-`: the map does not pretend it was tried (`_raspado`, docstring).

**Disconnection versus bad sector.** An I/O error does not distinguish "this sector is bad" from
"the card is gone". The rule is this (`_Copia.intenta`, `_sigue_ahi`, `_desconectada`):

```
al fallar una lectura:
    fallos += 1
    si winerror ∈ {21, 55, 433, 1167}  o  fallos == 8  o  (fallos-8) % 64 == 0:
        si no _sigue_ahi():           # relee el último punto bueno; si falla, reabre y repite
            para (a,b,e_prev) en reversed(dudosas): marcar(a,b,e_prev)   # deshacer
            lanzar TarjetaDesconectada
al leer bien:  dudosas := ∅ ; fallos := 0
```

(On a failed read: increment `fallos`; if the Windows error is one of 21, 55, 433, 1167, or
`fallos` is 8, or `(fallos-8) % 64 == 0`, and `_sigue_ahi()` fails — it rereads the last good
point and, if that fails, reopens and retries — then restore every entry of `dudosas` in reverse
order (undo) and raise `TarjetaDesconectada`. On a good read, clear `dudosas` and reset `fallos`.)

`dudosas` keeps the previous state of everything marked as failed since the last good read.
That is why a disconnection does not leave healthy sectors recorded as unreadable. At the end of
the copy one more check is made, in case the card left right during the last run.

**Reads that hang.** A blocked read cannot be interrupted from Python. `_LectorDisco` runs it in
a `_Trabajador` thread. If $\tau$ seconds pass, it asks Windows for `CancelIoEx`; if it does not
return within 2 more seconds, it abandons that handle, opens another one (read-only) and counts
the read as failed (`LecturaLenta`).

**Persistence and resumption.** Every 30 s (`_GUARDAR_MAPA_CADA_S`) the image is `fsync`ed and
then the map is written to `<img>.map.tmp`, with `fsync` and `os.replace`: the map never promises
data that is not on disk. `copia_pendiente` accepts continuing if the map is consistent, not
finished, and the size matches. `misma_tarjeta` additionally compares up to 32 already-copied
sectors with the disk and requires at least one to be non-zero, because two cards of the same
model have the same size. The image is marked as sparse (`FSCTL_SET_SPARSE`), so the backward
pass does not force everything before it to be filled with zeros.

**Progress by time.** `_Copia.fraccion` estimates the remaining time as
$\hat t = |\sigma^{-1}(\texttt{?})| / v_1 + n_{\text{sect}} \cdot \hat t_{\text{sect}}$, where
$v_1$ is the rate measured in phase 1 and $\hat t_{\text{sect}}$ is measured after 8 single-sector
reads. Until there is a measurement, 4 times the mean cost of a phase-1 read is assumed
(`_LENTITUD_ZONA_DANADA`, an assumption that is not calibrated). The fraction never goes
backwards.

### 4.2 File system as a graph (hint only)

**Geometry.** `abrir_volumen` reads the main boot sector and its backup copies (sector 6 in
FAT32, sector 12 in exFAT). In exFAT it discards the regions whose 32-bit checksum does not add
up (`_suma_arranque_exfat`, which excludes bytes 106, 107 and 112). If different geometries
remain, `_puntuar_geometria` counts how many cluster starts (at most $2\cdot10^6$ samples) begin
with a photo or video signature, or with `".       "` (a folder entry). The one with the most
hits wins; on a tie, the main one.

**FAT as a functional graph.** Let $V = \{2, \dots, C+1\}$ and $F: V \to V \cup \{\bot\}$ be the
table. The graph $G = (V, \{(c, F(c))\})$ has out-degree $\le 1$, so each component is a path or
a cycle with tails. A file's chain is the path from its first cluster: `Volumen.cadena` walks it
with a visited set (it is $O(L)$ and does not hang on cycles,
`test_cadena_con_ciclo_no_se_cuelga`). In exFAT, `siguiente(c)` returns $c+1$ if $c$ is inside a
`NoFatChain` run with a valid checksum, and in that case it does **not** read the FAT.

**Merging FAT1 and FAT2** (`_fusionar_fats`). Let $\Delta = \{c : F_1(c) \ne F_2(c)\}$ (in FAT32
the top 4 bits are ignored). For each $c \in \Delta$ and each copy $k$, the value $v = F_k(c)$
gets a score:

| Condition on $v$ | Points |
|---|---|
| impossible ($v=1$, out of range without being a marker) or $v = c$ | −6 |
| free or "bad" | 0 |
| end of chain | +3 |
| valid next | +3, plus: +2 if $v=c+1$; +2 if nothing outside $\Delta$ points to $v$ (−3 if something does); −3 if both copies give $v$ as free; −5 if cluster $v$ starts with a strong signature of **another** file |
| that copy's 512 B sector has more impossible values than the other's | −2 (−6 if there are ≥ 4 more) |

The highest score wins. On a tie, the copy with the correct media descriptor wins and, failing
that, FAT1. $\Delta$ is returned as `fat_dudosos`, because the decision is a hypothesis that the
content later confirms. Cost: $O(|V|)$ to compare in blocks of 4096 entries, plus
$O(|\Delta|)$ with a per-sector count that is cached.

**Directories without following the tree.** `Volumen.entradas` walks **all** clusters not
occupied by a finding and accepts those that look like a directory (`_parece_dir_fat`,
`_parece_dir_exfat`). It is $O(C)$ and does not depend on the root being healthy. Names go through
two filters: `_nombre_valido`, which rejects characters impossible in 8.3, extensions that do not
match the detected type, and reserved names; and `_prefijos_sospechosos`, which flags as a
flipped bit a prefix that appears ≤ 2 times and differs by one letter from another one that
appears ≥ 5 times and ≥ 5 times more often.

### 4.3 Signature search (structural carving)

**Zones.** `_zonas` covers the **entire** image. The data area of each volume is walked with a
step equal to the cluster. Unrecognized partitions and the gaps before, between and after the
volumes are walked with a 512 B step. If a recognized volume produces no aligned finding, its
zone is repeated in 512-byte steps (a safety net against a shifted geometry).

**Detection and measurement.** For each position $o$ in the zone:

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

(For each position $o$ in the zone with step $p$: take the first 12 bytes; if they pass the
prefilter — `FFD8`, a first byte in {89,47,42,49,4D,52,1A}, `h[4]=0x47`, or an
`ftyp/moov/mdat/wide` atom — detect the type from the first 16 KiB and measure it; record the
finding; skip `m.tam` bytes if the measurement is reliable, otherwise `m.recorrido`, rounded up to
the step — i.e. skip the whole file; otherwise advance by $p$.)

`medir` returns `Medida(tam, fiable, detalle, recorrido)`. The "end" of each format is not a fixed
footer: it is obtained by walking the structure (`firmas._MEDIDORES`):

| Type | Start | End / size | `fiable` (reliable) if… |
|---|---|---|---|
| JPEG (`tam_jpeg`) | `FF D8 FF` + a marker from `_INICIO_JPEG` | segments are skipped by their length (the EXIF thumbnail inside APP1 does not fool it); after each SOS, the next marker that is neither padding nor RST (regular expression); ends at EOI; MPO extension via the MPF table | an EOI was reached after an SOS |
| JPEG with a broken header (`_jpeg_cabecera_rota`) | `FF D8 FF` with broken segments before the SOS | looks for valid *baseline* SOS markers within 256 KiB and picks the one with the most data (≥ 2 KiB); stops if another 512-aligned JPEG starts behind it | never (`CABECERA_DANADA`) |
| AVI (`tam_riff`) | `RIFF....AVI ` | $8 + t$, plus the chained `RIFF AVIX` chunks (OpenDML) | the top-level sub-chunks add up to exactly $t$ |
| Unclosed AVI (`_recorrer_avi`) | RIFF with $t<12$ or truncated | walks `LIST movi` and the `##dc/##wb/ix##/JUNK…` chunks up to the first invalid one | never; `recorrido` = bytes of complete chunks |
| MP4/MOV/3GP/HEIC (`tam_mp4`) | `ftyp`, `moov`, `mdat`, `wide` | sum of the top-level atoms (32 or 64 bits); cut if another `ftyp` appears, or a second `moov` after `moov`+`mdat` | there is `moov` and `mdat`, or `moof` |
| MKV/WEBM, TS/MTS, PNG, GIF, BMP, TIFF/RAW | their own signatures | EBML `Segment`, 188/192 B packets with `0x47`, chunks up to `IEND`, etc. | closed structure |

Skipping a reliable file is what prevents cluster-aligned MJPEG frames inside an AVI from being
taken as photos (`test_jpeg_falso_dentro_de_un_avi`).

**Complexity.** The prefilter is $O(1)$ per position, and there are $O(T/p)$ positions. Since
measured files are skipped, each byte of a found file is walked $O(1)$ times when measuring it:
the search is $O(T/p + \sum_k \ell_k)$, i.e. linear in the size of the image.

### 4.4 Extent, second opinion and name

**Contiguous length** (`_tam_contiguo`). If the measurement is reliable, $\ell = m.tam$. If not,
it is bounded by, in this order: the next finding in the same zone; the length of the FAT chain
($n\cdot$cluster if $n>1$); the directory size, if the entry matches by cluster and its name is
valid; a per-type cap (64 MiB for photos, 512 MiB for TIFF/RAW); and the tail of zeros or `0xFF`
(`_sin_cola`). This way, a truncated photo does not take "the rest of the card" with it.

**Two hypotheses** (`_procesar`). $H_1$: the file is contiguous from $o$. If $H_1$ does not give
OK and the FAT chain has ≥ 2 fragments, $H_2$: the chain's bytes presented as contiguous by
`VistaCadena`, without copying, with run lookup by bisection. The candidate with the highest rank
in the order FALLO < PARCIAL < OK is kept. The FAT is consulted **after** the content: with
contiguous data, the FAT's "false jumps" have no effect.

**Name** (`_elegir_nombre`): first, the directory entry for the same cluster with a valid name.
If there is none, the only entry with the same size (only if the measurement is reliable). If
there is none either, the EXIF date `AAAA-MM-DD_HHMMSS` or `REC_<cluster>`. Names are never
repeated (`ruta_unica`, opening with `'xb'`).

### 4.5 Validation and classification

Let $\text{dec}(f)$ be "decodes completely without errors", $\text{fiab}(f)$ "the structure was
seen closed and all bytes were written", and $B(f)$ "some byte of $f$ falls in an unreadable
sector" (`_Malos.toca`, $O(\log |B|)$, with the runs read from `<img>.log`). Then:

$$e(f) = \begin{cases}
\text{OK} & \text{dec}(f) \wedge \text{fiab}(f) \wedge \neg B(f) \wedge \neg\text{daño\_oculto}(f)\\
\text{FALLO} & \neg\text{dec}_{\text{tolerante}}(f) \text{ (foto; no se deja archivo)}\\
\text{PARCIAL} & \text{en otro caso}
\end{cases}$$

(daño_oculto = hidden damage; the FALLO case is "photo; no file is kept"; PARCIAL is "otherwise".)

- **Photos** (`_validar_foto`): Pillow decodes strictly and, if that fails, tolerantly. For JPEG,
  `_dano_jpeg` looks for damage that libjpeg does not report (RST order and a second opinion from
  ffmpeg), and `_porcentaje_bueno` gives the % of healthy rows. RAW: the largest JPEG preview is
  validated (`_validar_raw`). CR3 has no validator and always stays PARCIAL.
- **Video** (`_validar_medio`, `_validar_video`): ffmpeg decodes it **completely** and
  `reparar_video.medir_dano` counts the damaged frames (in MJPEG AVI, one by one). To be OK it
  must have 0 damaged frames and the played duration must reach the declared one (tolerance
  $\max(0{,}5\,\text{s},\ 3\,\%)$). A complete video that does not play stays PARCIAL, never
  FALLO.
- **Additional rescues:** if a photo does not come out OK, its embedded preview is saved
  separately (`_rescatar_vista`). JPEGs with a damaged start are left for the end and rebuilt
  with their own header or with that of a nearby healthy photo from the same card (`_Donantes`,
  `_arreglar_inicio`; details are in article 2). Files that the index names but whose first
  sector is unreadable come out as FALLO with no file (`_perdidos`).

## 5. Implementation

| Piece | File:function |
|---|---|
| Disk listing (PowerShell `Get-Disk`, WMI fallback) | `core/discos.py:listar_discos` |
| Reader with time limit and `CancelIoEx` | `core/discos.py:_LectorDisco`, `_Trabajador`, `_cancelar_lectura` |
| Map (ddrescue format) | `core/discos.py:_Mapa`, `leer_mapa`, `copia_pendiente`, `misma_tarjeta` |
| Phases 1–4 | `core/discos.py:_Copia._pasada_con_saltos`, `_barrido`, `_recorte`, `_raspado`, `_reintentar`, `ejecutar` |
| Copy API | `core/discos.py:crear_imagen` → `{bytes, sectores_malos, bytes_ilegibles, bytes_rescatados, mapa, reanudada}` |
| Partitions and geometry | `core/sistema_archivos.py:localizar_particiones`, `abrir_volumen`, `_elegir_parametros` |
| FAT / exFAT | `core/sistema_archivos.py:Volumen`, `_fusionar_fats`, `_cargar_tramos`, `mapa_bits`, `VistaCadena` |
| Detection and measurement | `core/firmas.py:detectar_tipo`, `medir`, `tam_*` |
| Orchestration | `core/recuperacion.py:recuperar`, `_zonas`, `_buscar`, `_tam_contiguo`, `_procesar`, `_validar` |
| Complete job (copy → recovery, resumption, notes to the user) | `servicio/trabajos.py:trabajo_recuperar`, `_copia_a_medias` |

Safety invariants of the code: the source is always opened in `'rb'` (`_abrir_origen`) and the
image with `mmap.ACCESS_READ`. Outputs are created with `'xb'`. The system disk is rejected
(`crear_imagen` raises `ValueError`) and the image cannot be saved on the same drive as the
card. `test_los_motores_no_escriben_en_la_tarjeta_de_origen` checks these guarantees.

## 6. Evaluation

**Questions.** Q1: is the phased copy exact and resumable? Q2: does the FAT/exFAT reader
tolerate typical damage? Q3: does the *carving* measure sizes correctly and not invent files?
Q4: is the OK/PARCIAL/FALLO classification honest? Q5: is the real case matched?

**Setup.** Python 3.14.7 on Windows 11. The images are synthetic and built inside the tests
(`tests/test_recuperacion.py:ImagenFat`, `tests/test_exfat.py:ImagenExfat`, written byte by byte
according to Microsoft's specification). The copy is tested with an injected simulated disk
(`tests/test_imagen_fases.py:DiscoSimulado`) that has bad sectors, "weak" sectors (they give way
on the $n$-th attempt), slow zones, and disconnection after $n$ reads.

**Test results** (run for this article, one by one):

| File | Cases | Time | Covers |
|---|---|---|---|
| `tests/test_imagen_fases.py` | 32 ✔ | 14.2 s | Q1: identical copy, 4 phases in order, exponential skip, slow zone, retries, map format, atomic save, ddrescue map, disconnection and resumption, real `CancelIoEx` |
| `tests/test_recuperacion.py` | 44 ✔ | 102 s | Q2–Q5: signatures, sizes, FAT12/16/32, cycles, fragmented, false JPEG in AVI, no file system, no overwriting, cancellation, regression with the real card |
| `tests/test_reensamblar_jpeg.py` | 10 ✔ | 15 s | Q3: photos in pieces on a formatted card (no FAT or directory) reassembled by their content, with EXIF, with intervals shorter than one row, without RST (sequential method) and with pieces that start without a marker; a different photo is not accepted as good and photos with the same tables are not mixed; the measurement does not skip over another photo's header |
| `tests/test_exfat.py` | 45 ✔ | 0.8 s | Q2: exFAT geometry and checksum, allocation bitmap, `NoFatChain`, long names, deleted entries, FAT1/FAT2 merge, `enlace_sospechoso`, geometry of the real card |
| `tests/test_rescate_fotos.py` | 23 ✔ | 4.3 s | Q4: % and height of the damage, previews, rebuilt header |
| `tests/test_hallazgos_motor.py` | 24 ✔ | 7.8 s | Q3–Q4: findings from an adversarial review (video with a destroyed middle, concatenated MP4s, PNG with a flipped height, flipped bits in the boot sector…) |
| `tests/test_revision.py` | 17 ✔ | 7.6 s | Q1–Q4: remaining time, old logs, reformatted exFAT, rows for lost files |
| **Total** | **185 ✔** | | |

To reproduce: `python -m pytest -q tests/test_imagen_fases.py` (and the same with the other
files).

Highlighted results, with the figures asserted by the tests themselves:

- **Exponential skip** (`test_ante_errores_salta_cada_vez_mas_lejos…`): on a 64 MiB disk with
  32 MiB dead in a row, the gaps between failed blocks are 128, 192, 320 and 576 KiB
  ($64\text{K} + J_m$). The 32 good MiB are read **before** the first single-sector read, and in
  total there are < 1 500 failed reads for 65 536 dead sectors. Whatever was not tried one by one
  stays as `/`.
- **Exact resumption** (`test_reanudada_es_identica_byte_a_byte…`, 9 cut points): with repeated
  disconnections ($\ge 2$), the final image is byte-for-byte identical to that of an
  uninterrupted copy, with the same bad sectors and the same `+` zones.
- **Disconnection ≠ bad sector** (`test_los_fallos_por_desconexion_no_se_apuntan…`): after a cut
  at block $k$, the map is exactly `[(0, k·64K, '+'), (k·64K, resto, '?')]` and there is no
  `.log`.
- **Bounded retries** (`test_reintentos_limitados…`): a sector that never gives way receives
  $1 + R$ single-sector reads.

**Real case (Q5).** It is the card from a Nikon compact camera: FAT32 of 3 909 091 328 bytes,
32 KiB clusters, 119 040 clusters, data area at byte 8 388 608
(`test_regresion_geometria_sd_nikon`). According to `docs/DISENO.md`, its directory was full of
flipped bits and there were 4 false jumps in the FAT, with the data intact and contiguous. The
copy of that card recorded 0 unreadable sectors (header of its `.log`). The two FAT copies are
equal (`fat_dudosos = ∅`), so the merge does not come into play. Running
`python -m pytest -q -s tests/test_recuperacion.py -k nikon` (`_efimero` mode: each file is
written, validated and deleted):

| Measure | Value |
|---|---|
| JPEGs recovered | 116 (4000×3000), **116 OK** |
| MJPEG AVIs recovered | 7, with exact sizes from 80 907 548 to 1 592 262 236 B (two with `AVIX` chunks) |
| State of the AVIs | 4 OK; 3 PARCIAL with 22/40 156, 26/45 001 and 2/2 860 damaged frames (0.05–0.07 %); one of them with a damaged internal index (without repair only 5.5 of 22.3 min can be watched) |
| Total results | 123, no false positives |
| Time | 86.8 s for the whole card (54.1 s if only AVIs are searched), on the development machine |

The original script the engine grew out of also produced 116 JPEGs and 7 AVIs
(`docs/DISENO.md`). The new engine matches them and adds per-frame classification. The three
PARCIAL are not a search defect: the size matches to the byte, and the damage is inside the
stream.

**What was not measured.** There is no measurement of: copy performance on a physical card that
is failing (only with the simulator; the only contact with real Windows is
`test_windows_suelta_de_verdad_una_lectura_bloqueada`); precision and recall on a fragmented
corpus from real cards; nor the exact hardware behind the times above.

**Against PhotoRec (E4, [experimentos/comparativa](../../experimentos/comparativa/README.en.md)).**
On the Nikon card both tools output the same 116 photos, byte for byte (PhotoRec also saves
505 more JPEGs, which were not inspected; most likely they are the embedded previews). On
formatted synthetic cards with photos in pieces, PhotoRec only gets the ones that stayed
contiguous (22–78 %) and QuickRevive reassembles them (82–100 %). **Known limit:** in 5 of 720
synthetic photos, contiguous carving marked as good (OK) a mix of two photos from the same
camera: right after the header came a cluster of the other photo and Huffman resynchronises.
The four detectors tried confuse these mixes with real photos (details in E4).

## 7. Discussion

### 7.1 Bugs found and their fixes (each one has a test)

| Bug | Cause | Fix |
|---|---|---|
| False photos inside AVIs | In an MJPEG AVI there are `FFD8` frames aligned to a cluster by chance | Skip the whole file by its RIFF/AVIX size; `_firma_fuerte` requires `Exif`/`JFIF` when scoring the FAT |
| A card that disconnects leaves false "bad sectors" | Errors after the disconnection were recorded as `-` | The `dudosas` list and undo in `_desconectada` |
| The bar reached 95 % in step 1 and then stalled | Progress was counted in bytes | Progress is counted in estimated time (`fraccion`) |
| A truncated photo followed by zeros "took" the whole card | An unreliable measurement with no cap | `_TOPE_POR_TIPO` and `_sin_cola` |
| A video with a destroyed middle came out OK | Only the start and the end were tested | Decode it completely and compare with the declared duration |
| Two concatenated MP4s were merged | The atom sum continued into the next file | Cut at a new `ftyp` or at a repeated `moov` |
| An exFAT directory from before a quick format took precedence | Its entry sets have the correct checksum | Require that the cluster of that directory be allocated according to the bitmap |
| A flipped bit in the boot sector shifted the whole data area | The main boot sector was trusted | Backup copies and `_puntuar_geometria`, and repeat the search in 512-byte steps if nothing turns up |
| A PNG with a flipped height exhausted memory | The declared size was believed | Regression test `test_png_con_un_bit_volteado…` |
| A copy from another card of the same size was continued | The map only stores $T$ | `misma_tarjeta` (compares sectors with content) |

### 7.2 Lessons

1. **The index is a hint, not the truth.** On the real card, the contiguous content was enough;
   following the FAT would have followed the 4 false jumps.
2. **The size must come from the file.** What makes *carving* reliable is skipping complete,
   measured files, not the signature.
3. **"I don't know" is not "there is none".** `listar_discos` raises an exception if the query
   fails, instead of returning an empty list; `/` does not become `-`; anything unreadable never
   gives OK.
4. **Undoing is cheaper than guessing.** Marking optimistically and undoing on a disconnection
   avoids having to classify every error on the spot.

### 7.3 Red flags and green flags (signals on a specific card)

| 🚩 Red flag | ✅ Green flag |
|---|---|
| A recognized volume with no aligned finding (shifted geometry) | The main boot sector and its copy match; the exFAT checksum adds up |
| Large `fat_dudosos`, or FAT sectors with ≥ 4 impossible values | FAT1 = FAT2 |
| Lots of `/` in the map (zones that were not scraped) | The map ends with `+` and `sectores_malos = 0` |
| Files measured as `cortado` (truncated) or `estructura dudosa` (doubtful structure) | `Medida.fiable` and the structure closes (EOI, consistent RIFF, `moov`+`mdat`) |
| "Almost identical" name prefixes (flipped bits) | A single entry per cluster and a name that matches the type |

### 7.4 Discarded paths and variants

- **Trusting the FAT and the directory** (as a normal file-system read does): discarded because
  of the real case. The FAT is only the second opinion.
- **Fixed skip in phase 1:** replaced by ddrescue's exponential skip.
- **Rust or another compiled language:** discarded in `docs/DISENO.md`, because the bottleneck is
  reading the device. That bottleneck has not been measured with a slow card.
- **Inferring the cluster by GCD (PhotoRec):** not implemented. We preferred checking the boot
  sector against its copy and scoring the geometry. Without a readable boot sector, the search
  falls back to 512 B steps, which is correct but slower.
- **ddrescue's fill mode:** not adopted. Unreadable areas are filled with zeros and recorded
  separately in `<img>.log`, which `recuperar` reads to downgrade to PARCIAL. A recognizable
  pattern in the image itself would be redundant with the log, but more robust if the log is
  lost.
- **`Volumen.enlace_sospechoso`** (a FAT jump that differs by one bit from $c+1$ and points to an
  orphan chain) was implemented and tested (`test_enlace_sospechoso_bit_volteado…`), but
  `recuperacion.py` did not use it; this was discovered while writing this article. It is now the
  third hypothesis of `_procesar`: if neither the contiguous read nor the chain as-is yields the
  file, `Volumen.cadena_corregida` is tried, which follows the consecutive cluster at those links
  (`test_archivo_fragmentado_con_un_bit_volteado_en_la_fat`, which used to fail).
- **Available variants:** `recuperar(tipos=…)` (filter, which reports what was skipped);
  `_efimero` (validate without using disk space); `crear_imagen(reintentos=R, limite_lectura_s=τ,
  conservar_al_cancelar=…)`.

## 8. Threats to validity and limitations

- **External validity:** there is only **one** real card, and it had neither unreadable sectors
  nor fragmentation (contiguous data, FAT1 = FAT2). The code paths for copying with failures,
  FAT merging and fragmented chains have only been exercised with synthetic data.
- **Simulator versus hardware:** `DiscoSimulado` models clean failures. A real USB reader may
  retry on its own, reset the bus, or return garbage without an error. The latter is not
  detected: there is no per-sector integrity check.
- **Uncalibrated constants:** $\tau = 5$ s, the thresholds of 8 and 64 failures, the factor of 4
  in `_LENTITUD_ZONA_DANADA` and the per-type caps were chosen by hand.
- **Fragmentation:** with the correct FAT (or with links that have a single flipped bit) any file
  is reassembled. With the FAT lost, only JPEG photos are reassembled, by their content
  (`reensamblar_jpeg`, article 7, §4.2, and article 8). With restart markers (RST) a greedy
  algorithm handling all of them at once is used, and whatever passes the checks comes out OK.
  Without them, a sequential method, photo by photo, whose result comes out PARCIAL with a
  warning (nothing confirms each join). Whatever does not come out stays PARCIAL (the top part).
- **Validators:** OK depends on Pillow and ffmpeg. For video that is not MJPEG, the count of
  damaged frames is approximate and on the low side (`docs/DISENO.md`). CR3 has no validator.
- **Performance:** the search runs in a single thread. Times were measured on a single machine
  and without repetition.

## 9. Future work

1. **Copy:** `--min-read-rate` (treat slowness as an error based on the rate, not only with a
   time cap), *domain mapfile* (read the FAT, the directories and the clusters of the chosen
   files first) and merging maps from several reads or readers, in the style of `ddrescuelog`
   and dvrescue's `dvmerge`
   ([gnu.org/software/ddrescue/manual](https://www.gnu.org/software/ddrescue/manual/ddrescue_manual.html),
   [github.com/mipops/dvrescue](https://github.com/mipops/dvrescue)).
2. **Strict JPEG validator** that points to the exact byte where a fragment breaks, based on
   Huffman errors and out-of-order RST
   ([jpeg-fragments](https://github.com/parsingdata/jpeg-fragments); van der Meer et al., DFRWS
   EU 2024, DOI 10.1016/j.fsidi.2023.301687), and **bifragment gap carving** (Garfinkel, DFRWS
   2007): try cluster-aligned gaps $(i, \ell)$ between header and footer until it validates.
3. **Global reassembly as integer programming** (Gurobi). Nodes: headers, orphan fragments (runs
   of clusters that do not belong to any OK file) and an end node. Binary variables $x_{ij}$
   ("fragment $j$ follows $i$") with cost $c_{ij}$, infinite if the join does not decode; in- and
   out-degree $\le 1$; paths that start at headers, with *lazy* subtour elimination. Minimize
   $\sum c_{ij}x_{ij} + \lambda\cdot\#\text{sin asignar}$ (unassigned). It is Pal and Memon's
   vertex-disjoint $k$-paths problem, solved exactly instead of greedily. The full model is in
   article 7.
4. Infer the cluster size by GCD when there is no readable boot sector. (Wiring up
   `enlace_sospechoso` is already done, §7.)
5. ~~Comparative benchmark against PhotoRec~~: done with synthetic fragmentation (E4, above).
   Still to do with bad sectors.

## 10. References

1. GNU ddrescue, manual. https://www.gnu.org/software/ddrescue/manual/ddrescue_manual.html
2. C. Grenier, TestDisk/PhotoRec. https://www.cgsecurity.org/wiki/PhotoRec · https://github.com/cgsecurity/testdisk
3. foremost (mirror). https://github.com/korczis/foremost
4. Scalpel. https://github.com/sleuthkit/scalpel
5. J. van der Meer, J. van den Bos, H. Jonker, J. Dassen, "Problem solved: A reliable, deterministic method for JPEG fragmentation point detection", *FSI: Digital Investigation* 48 (2024), DFRWS EU. DOI 10.1016/j.fsidi.2023.301687. Code: https://github.com/parsingdata/jpeg-fragments
6. A. Pal, H. T. Sencar, N. Memon, "Detecting file fragmentation point using sequential hypothesis testing", DFRWS 2008; H. T. Sencar, N. Memon, "Identification and recovery of JPEG files with missing fragments", DFRWS 2009.
7. S. Garfinkel, "Carving contiguous and fragmented files with fast object validation", DFRWS 2007 (*bifragment gap carving*).
8. dvrescue. https://github.com/mipops/dvrescue
9. Microsoft, *exFAT file system specification*. https://learn.microsoft.com/en-us/windows/win32/fileio/exfat-specification
10. QuickRevive, article 0: [state of the art](00_state_of_the_art.md); `docs/DISENO.md` (contract and real case).
