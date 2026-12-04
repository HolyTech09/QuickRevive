# JPEG repair: truncated photos, photos without a header or with broken data in the middle

[Español](<../articulos/02_reparacion_de_jpeg.md>) · **English**

*QuickRevive technical series, article 2.*

## Abstract

A JPEG photo recovered from an SD card often arrives cut off, with its header destroyed
(an unreadable sector right at the beginning), with gaps of zeros inside the compressed data or
with garbage in front. QuickRevive treats repair as a problem of **selection among
candidates**: from the damaged bytes it generates a finite set of complete JPEGs
(its own rescued header, the header of a reference or donor photo, a generic header with
deduced dimensions, a scan resynchronized at the RST markers, an embedded preview),
evaluates each one with a decoding oracle (Pillow/libjpeg plus ffmpeg and its own structural
checks) and keeps the one with the largest lexicographic key (status, readable
fraction). The most original piece is the **deduction of the size and the subsampling without a header**:
the scan is decoded at 1/8 resolution as a strip of per-MCU brightness values and the search looks for the
period at which the strip best matches itself. On synthetic images from 640x480 to
2000x1500 the deduction gets the exact width and the height rounded to the multiple of the MCU
(e.g., 800x600 comes out as 800x608) in 0.16-1.05 s per photo. The result is never declared OK if
it does not decode completely and without hidden damage. 58 + 23 automated tests cover it.

**Keywords:** JPEG, header repair, Huffman tables, quantization matrices,
restart markers, MCU, EXIF preview, forensic recovery.

## 1. Introduction

**The problem for the user.** «The photo won't open», «half of it is gray», «it has weird colors»
or «the program says it is not an image». On SD cards the typical causes are: a truncated
file (the FAT pointed to fewer clusters than it had), an unreadable first sector (the header
is lost and the tables with it), zeroed sectors in the middle (a copy of a card with unreadable
zones) and foreign bytes in front (carving that started too early).

**The formal problem.** Let `x ∈ Σ*` (Σ = bytes) be the damaged file and `I` the unknown original
image. We look for a JPEG `y` that (i) a standard decoder accepts, (ii) maximizes the
fraction of `I` that is faithfully reproduced and (iii) comes with an honest status:
`OK` only if `y` decodes completely with no detectable damage, `PARCIAL` with a percentage when
there is loss, `FALLO` if there is nothing salvageable. Since `I` is unknown, fidelity is approximated
with observable signals (it decodes in strict mode, real rows versus flat padding,
markers in order, absence of zero or 0xFF padding).

**Contributions.**

1. A repair cascade with a single oracle and an explicit decision rule
   (`reparar_imagen.py:_Cand.clave`, `_analizar_jpeg`).
2. Rescue of the file's own tables and SOF from among the garbage, validated (DQT without zeros, DHT that satisfies the
   Kraft inequality, consistent SOF) and excluding the EXIF thumbnail
   (`_rescatar_segmentos`, `_dqt_valido`, `_dht_valido`).
3. Deduction of the width, height, subsampling and restart interval without a header, using
   only Pillow as the decoder (`_secuencia_mcu`, `_mejor_ancho`, `_deducir`).
4. Resynchronization at RST with renumbering and filling of lost intervals (`_resincronizar`).
5. Detection of damage that libjpeg does not report (`_dano_oculto`) so as not to mark as `OK` a photo
   with a zeroed sector inside.
6. Rescue of the largest healthy embedded preview, with the photo's EXIF orientation
   (`_mejor_vista`, `_cand_vista`, `vista_previa_incrustada`).

## 2. Related work

Article 0 ([state of the art](00_state_of_the_art.md)) reviews 27 projects; here
only those that deal with JPEG.

| Project | What it does | Relation to QuickRevive |
|---|---|---|
| KeeeX/jpegfix (MIT) | Looks for the essential blocks, handles missing start and end; excludes the thumbnail when looking for the main scan and returns it if the main one is unusable | Same idea of excluding the thumbnail (`_rescatar_segmentos` starts after the last EOI before the SOS; `_analizar_jpeg` discards a small JPEG contained in a larger one) and of the preview as a fallback |
| albmac/JPEGVisualRepairTool (GPL-3.0) | **Manual** per-MCU repair: insert/delete MCUs, correct the DC | Not implemented; it is future work (realignment and DC correction). No code is copied (GPL) |
| parsingdata/jpeg-fragments (Apache-2.0), van der Meer et al., DFRWS EU 2024 | Deterministic detection of the fragmentation point via Huffman lookup errors and syntax rules | QuickRevive does **not** have its own Huffman decoder; it uses Pillow + ffmpeg. It is the natural path to a finer oracle |
| PhotoRec (GPL-2.0+) | Carving with a per-format validator; for JPEG it decodes up to the first error | Same principle of «validate by decoding»; QuickRevive also repairs the header |
| Pal, Sencar and Memon (DFRWS 2008), Sencar and Memon (DFRWS 2009) | Sequential hypothesis testing for the fragmentation point; associating headerless fragments with candidate tables | Our choice among candidate headers is a degenerate case (a single fragment, few headers) |
| Garfinkel (DFRWS 2007), *bifragment gap carving* | Try gaps between header and footer until the file validates | Not implemented in repair; see article 1 and future work |
| JPEG-Repair / disktuna guides | Donor header, pseudo-decoder, types of corruption | Basis of the reference/donor technique (`docs/INVESTIGACION.md`, §4.4) |

Main difference: the open tools reviewed are either manual (JVRT) or do not repair the
header without a donor. QuickRevive tries, in this order, its own pieces, a donor and, only in
manual repair, generic tables with deduced dimensions.

## 3. Method

### 3.1 Data model

A sequential (*baseline*) JPEG is

```
SOI  {segmento}*  SOS  E  EOI
segmento = FF m  L(2 bytes, incluye a sí mismo)  carga(L-2)
```

| Marker | Code | Relevant content |
|---|---|---|
| SOI / EOI | FFD8 / FFD9 | start / end |
| APP1 | FFE1 | `Exif\0\0` + TIFF: orientation (0x0112), thumbnail in IFD1 |
| DQT | FFDB | `Pq|Tq` + 64 (or 128) coefficients in zigzag order; up to 4 tables |
| DHT | FFC4 | `Tc|Th` + 16 counts `L_1..L_16` + symbols; up to 4 DC + 4 AC |
| SOF0/1 | FFC0/C1 | precision, height `Y`, width `X`, `N_f` components `(id, H_i|V_i, Tq_i)` |
| DRI | FFDD | restart interval `R` (in MCUs) |
| SOS | FFDA | `N_s` components `(id, Td|Ta)`, `Ss=0, Se=63, Ah|Al=0` in baseline |
| RST0..7 | FFD0..D7 | every `R` MCUs, cycling modulo 8; they align to a byte and reset the DC predictor |

**Entropy-coded data `E`.** Each 8x8 block is coded as a differential DC (category with a
Huffman code + bits) and up to 63 AC values in `(run, size)` pairs. Every `FF` inside `E` carries a
padding `00` (*byte stuffing*), so that only `FF00` and `FFD0..D7` can appear in `E`.

**MCU.** With `H_max = max H_i`, `V_max = max V_i`, the MCU measures `8·H_max × 8·V_max` pixels
(8x8 if `N_f = 1`) and the photo has `M = ⌈X/(8H_max)⌉·⌈Y/(8V_max)⌉` MCUs
(`_Jpeg.mcu`, `_Jpeg.total_mcus`). With DRI there are `⌈M/R⌉` intervals and `⌈M/R⌉ − 1` RST markers
(`_intervalos`, field `esperados`).

**What is lost with each kind of damage.** Without DQT the image comes out with wrong contrast and color (the
coefficients are scaled incorrectly). Without DHT the stream cannot be interpreted. Without SOF the
size and subsampling are unknown. Without SOS it is not known where `E` starts. The DC is differential: an error
in `E` without RST carries the color along and shifts everything that follows.

### 3.2 Formalization as selection among candidates

Let `C(x) = {c_1, …, c_k}` be the set of complete JPEGs that can be built from `x`
and, optionally, from a reference `r`. Each candidate is evaluated with the oracle
`ev(c) = (estado, f, vista)`, where `f ∈ [0,1]` is the estimated fraction of the photo that looks
right. The ordering key (`_Cand.clave`) is

```
clave(c) = (2, 1)                     si estado = OK
         = (0, 0.25)                  si c es una vista previa
         = (1, f)   si f ≥ 0.25,  (−1, f)  si f < 0.25      (PARCIAL)
```

and the output is `y = argmax_{c ∈ C(x)} clave(c)` (`max(cands, key=_Cand.clave)` in
`_analizar_jpeg`). Consequence: a whole preview beats a partial of less than 25 %,
but loses against any larger partial.

**Important (what it is not).** The ideal formulation would be to choose the DQT/DHT/SOF tables that
**minimize the number of decoding errors**. The implementation does not count Huffman
errors (there is no decoder of its own); it maximizes the fraction of real rows and uses the success of
strict decoding as a hard constraint for `OK`. It is a coarser approximation: two
headers that decode equally far tie even if one produces wrong colors (see §6.3).

**Generation of `C(x)`** (`_candidatos_cabecera`, `_probar_jpeg`, `_cand_vista`):

| Family | Construction | Penalty |
|---|---|---|
| as is / trimmed | `x[inicio:]`, with `inicio` the first plausible signature | none |
| resynchronized | scan split into RST intervals, broken ones replaced by empty ones | `f = min(1 − malos/total, filas reales)` |
| «own» | SOI + own APPs + rescued DQT/SOF/DHT/DRI + `x[SOS:]` | none |
| «reference» | own pieces completed with those of `r` | none |
| «generic» | standard (or own) DQT/DHT + deduced SOF/DRI | `OK → PARCIAL` with `f = 0.9`; `f ← 0.9·f`; discards `f < 0.3` |
| preview | largest healthy embedded JPEG | fixed key `(0, 0.25)` |

The header candidates are tried in the order own → reference → generic and the search
stops at the first `OK`. The generic one is only generated if the own pieces are not complete
(variable `completo`).

### 3.3 Evaluation oracle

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

`_filas_reales` finds by **binary search** the largest bottom strip of uniform color
(`O(log H)` crops, each `O(W·n)`), which is what libjpeg leaves when filling in what is missing.

`_dano_oculto` combines four signals, because libjpeg decodes a zeroed sector inside `E`
without complaining:

1. Padding: 64 `FF` bytes in a row, or 512 `00` bytes in a row, unless `_ceros_plausibles`
   determines that with the Huffman tables **of that file** «all zeros» is a valid code
   (first symbol of each table = 0, typical of optimized tables in flat areas).
2. Markers other than RST inside `E` (`_intervalos`, `primera_mala`).
3. RST out of sequence or a number of intervals different from `⌈M/R⌉`.
4. A second opinion from ffmpeg (`_ffmpeg_revisar`): expressions such as `error y=`, `bad vlc`,
   `overread` in its error output; `error y=k` gives the MCU row of the first failure.

The fraction is estimated as the minimum of the relative positions of the first damage, by bytes or by
MCU rows depending on the signal.

### 3.4 Rescue of the file's own pieces

`_buscar_sos` searches with a regular expression `FF DA 00 L N_s` (L ∈ {8,10,12,14},
N_s ∈ 1..4), requires `L = 6 + 2N_s`, distinct identifiers, table selectors ≤ 3 and the tail
`00 3F 00` (baseline only). Among the first 64 candidates it picks the one with the **most entropy-coded
data behind it** (up to the first non-RST marker), with a minimum of 16 bytes; that way it does not confuse
the thumbnail's SOS with the photo's.

`_rescatar_segmentos` walks `x[a:SOS]`, with `a` right after the last EOI before the SOS
(which skips the EXIF thumbnail), and accepts a segment only if it passes its validator:

* **DQT** (`_dqt_valido`): `Pq ≤ 1`, `Tq ≤ 3`, lengths that close exactly and, in 8-bit
  tables, no coefficient equal to 0 (a null quantizer does not exist).
* **DHT** (`_dht_valido`): `Tc ≤ 1`, `Th ≤ 3`, `0 < ΣL_i ≤ 256` and the **Kraft inequality**
  `Σ_{i=1}^{16} L_i·2^{−i} ≤ 1`, a necessary condition for a prefix code to exist.
* **SOF0/1** (`_leer_sof`): `L = 8 + 3N_f`, `N_f ∈ {1,3,4}`, precision 8 or 12, `X,Y > 0`,
  `1 ≤ H_i,V_i ≤ 4`, `Tq_i ≤ 3`.
* **DRI**: length 4. It is discarded if the scan contains no RST.

`_rescatar_apps` also recovers the EXIF APP1 (validating the TIFF header `II*\0`/`MM\0*`) and the
ICC APP2 segments, to preserve the date, orientation and color profile.

### 3.5 Deduction without a header: size, subsampling and interval

If the SOF is missing, the only data is `E`. Idea: decode `E` with a **fake** SOF of known
width and read the mean brightness of each MCU **in file order**; a real photo is
spatially coherent, so the brightness sequence resembles itself shifted by one
row width.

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

`_secuencia_mcu` builds `SOI + tablas + SOF(alto ≈ 65 500, ancho = 64·8h) + E` and
decodes it with `draft("L", …)`, which in libjpeg directly returns the 1/8 scale: one pixel per
8x8 block. A `reduce((h, v))` leaves one value per MCU and, since the fake width is 64 MCUs, the
*raster* order matches the stream order. The final padding (gray or black) is removed.

`_mejor_ancho(s)` uses the first 80 000 samples and, for each shift
`τ ∈ [16, min(n/3, 1100)]`, computes

```
D(τ) = (1/(n−τ)) Σ_i |s_i − s_{i+τ}|,     w = argmin_τ D(τ),     nota = D(w) / mediana_τ D(τ)
```

It is accepted if `nota < 0.6` (the minimum clearly stands out). Among subsampling hypotheses the one
with the lowest score wins: a wrong hypothesis scrambles the blocks and destroys the periodicity.

**Complexity.** Per hypothesis: one decoding at 1/8 (linear in `|E|`) plus
`O(T·n)` with `T ≤ 1085` shifts and `n ≤ 80 000`, that is, on the order of 10⁸ subtractions, but
done in C by `ImageChops.difference`. Four hypotheses at most.

**Assumptions of the synthetic SOF** (`_crear_sof`): the first component carries `(h, v)` and
quantization table 0; the others `1x1` and table 1. This is the layout used by cameras and by libjpeg; a
JPEG with chroma subsampled in another way is not deduced.

**Generic tables** (`_tablas_estandar`): the DQT and DHT are extracted from a 16x16 JPEG saved
by Pillow with quality 90, that is, the Annex K tables scaled to q = 90 and the standard Huffman
tables. They are only used for what was not rescued.

### 3.6 Resynchronization at RST

`_intervalos` splits `E` into segments separated by RST and marks as damaged a segment that contains a
foreign marker or is empty. `_resincronizar` rebuilds the scan:

```
para cada tramo t con su RST n siguiente:
    añadir t (si está dañado, cuenta como malo)
    falta ← (n − (índice − 1)) mod 8            # intervalos que desaparecieron
    añadir 'falta' tramos vacíos (malos)
si hay EOI y faltan intervalos para llegar a ⌈M/R⌉: insertar vacíos tras el último daño
reescribir RST0..7 consecutivos; f = 1 − malos/total
```

An empty segment between two RSTs makes libjpeg paint the interval gray and stay in place, instead
of shifting the image. The modulo-8 ambiguity is inherent to the format: if more than
8 consecutive intervals are lost, the position is only corrected if the EOI makes it possible to count the deficit.

### 3.7 Embedded preview

`_mejor_vista` looks for up to 200 occurrences of `FF D8 FF` that satisfy `_jpeg_plausible`,
closes them with `_fin_jpeg` (walks the segments and skips `E` up to the EOI), decodes them in strict
mode, requires at least 32x32, sorts by area and returns the first of the 6 largest that passes
`_vista_sana` (no hidden damage). `_cand_vista` copies the main photo's EXIF orientation into
a new APP1 if the preview does not carry it. `vista_previa_incrustada` exposes this same thing to
card recovery, which saves it as `<nombre>_vista.jpg`.

### 3.8 Automatic donor in card recovery

`reparar_cabecera` is the variant without user intervention: it **never uses generic tables**
(`generica=False`). The donors are headers of healthy photos from the same card
(`cabecera_donante`: DQT+DHT+SOF+DRI+SOS of a single-scan baseline photo), indexed in
`recuperacion.py:_Donantes` (up to 256 distinct headers, sorted by proximity on the card;
6 are tried). If the photo does not keep its own SOF, a donor whose data volume differs by more
than ×4 is discarded: it would give a photo of a different size. Results below 5 % are treated as
noise.

## 4. Implementation

Everything in `recuperador/core/reparar_imagen.py` except where indicated.

| Piece | Functions |
|---|---|
| Detection by content, garbage in front, JPEG without signature | `_detectar`, `_jpeg_plausible`, `_parece_jpeg_danado` |
| Structure reading | `_parsear_jpeg`, `_leer_sof`, `_fin_jpeg`, `_Jpeg` |
| Oracle | `_abrir`, `_filas_reales`, `_evaluar_jpeg`, `_dano_oculto`, `_relleno_en_escaneo`, `_ceros_plausibles`, `_ffmpeg_revisar` |
| RST | `_intervalos`, `_resincronizar`, `_probar_jpeg` |
| Header | `_buscar_sos`, `_rescatar_segmentos`, `_dqt_valido`, `_dht_valido`, `_rescatar_apps`, `_tablas_estandar`, `_crear_sof`, `_candidatos_cabecera` |
| Deduction | `_secuencia_mcu`, `_mejor_ancho`, `_deducir` |
| Preview | `_orientacion`, `_vista_sana`, `_mejor_vista`, `_cand_vista`, `vista_previa_incrustada` |
| Decision and messages | `_Cand.clave`, `_analizar_jpeg`, `_analizar` |
| Validated writing | `_escribir` (reopens what was written; if it does not decode or the size changes, it deletes it and gives `FALLO`) |
| API | `reparar_imagen`, `diagnosticar_imagen`, `convertir_imagen`, `medir_foto`, `reparar_cabecera`, `cabecera_donante` |
| Donors on the card | `recuperacion.py:_Donantes`, `recuperacion.py:_arreglar_inicio` |
| Conversion | `convertir.py:convertir` decides photo/video by content and calls `convertir_imagen`, which is `reparar_imagen` with an output format |

Design decisions verifiable in the code:

* **The source is only read** (`_leer` opens in `rb`) and nothing is overwritten (`tipos.ruta_unica`;
  on the card, opening with `"xb"`).
* **`LOAD_TRUNCATED_IMAGES` is global in Pillow**: every change goes under `_candado` and is restored
  in `finally` (test `test_no_cambia_la_bandera_global_de_pillow`).
* **A healthy photo is not recompressed**: if the candidate is the intact original, the bytes are copied
  (`test_sano_se_copia_sin_recomprimir`).
* **Same number in recovery and repair**: `medir_foto` reuses `_evaluar_jpeg`
  (`test_foto_cortada_dice_el_mismo_porcentaje_al_recuperar_y_al_reparar`).

## 5. Evaluation

### 5.1 Questions

* Q1. Does each technique produce the correct status (`OK` / `PARCIAL` / `FALLO`) and an output that
  decodes in strict mode with the expected size?
* Q2. Is the reported percentage accurate?
* Q3. Does deduction without a header recover the real size, and how long does it take?
* Q4. How far does the content drift when the generic tables are not the original ones?

### 5.2 Setup

All photos are synthetic: linear gradients plus noise with a fixed seed, saved by
Pillow (factories `foto`/`jpg` in `tests/test_reparar_imagen.py` and `hacer_jpeg`/`hacer_exif` in
`tests/test_recuperacion.py`). Damage is injected in a controlled way: header zeroed up to the
SOS, truncation, 9000 zeroed bytes in the middle, invalid marker, deleted RST segments, 40 bytes
XORed with 0x5A. Measurement environment: Python 3.14.7, Pillow 12.3.0, Windows 11; a single run,
without repetitions, so the times are indicative.

### 5.3 Automated tests (Q1)

```
python -m pytest -q tests/test_reparar_imagen.py     # 58 passed in 7.53s
python -m pytest -q tests/test_rescate_fotos.py      # (con la anterior: 81 passed en 12.10s)
```

`tests/test_reparar_imagen.py` (58 tests, including those for PNG, other formats and conversion).
The JPEG ones, by technique:

| Technique | Tests (abbreviated name) | What they require |
|---|---|---|
| 1 Trimming / extension | `sano_se_copia_sin_recomprimir`, `basura_al_inicio(_y_al_final)`, `extension_equivocada` | `OK` and identical to the original |
| 2 Truncation | `jpeg_truncado[simple,rst,exif]`, `jpeg_progresivo_truncado` | `PARCIAL` with 30-70 % for a cut in the middle; top part faithful (error < 40); keeps orientation |
| 3 Header | `solo_el_comienzo_roto_usa_piezas_propias`, `comienzo_roto_con_miniatura_dentro_no_se_confunde`, `cabecera_a_ceros_con_referencia`, `…_con_rst_y_referencia`, `…_sin_referencia_tablas_estandar`, `…_con_rst_sin_referencia`, `cabecera_y_comienzo_de_datos_perdidos_con_rst`, `cabecera_rota_sin_referencia_falla_y_la_pide`, `sin_cabecera_ni_inicio_ni_rst_es_fallo` | own pieces and reference: `OK` pixel by pixel; generic: `PARCIAL` with a «genéricos» (generic) warning; without SOS or RST: `FALLO` with no file |
| 4 Damage in the middle | `ceros_a_mitad_con_rst_resincroniza` (70-99 %), `marcador_invalido_a_mitad_con_rst`, `rst_fuera_de_secuencia`, `bytes_volteados_a_mitad[simple,rst]` | `PARCIAL`, never `OK`; top and bottom in place |
| 5 Preview | `solo_vista_previa_exif`, `raw_convertir_da_la_vista_previa`, `raw_danado_rescata_vista_previa` | 160x120 with inherited orientation |

`tests/test_rescate_fotos.py` (23 tests) covers use from card recovery: preview
saved separately and without overwriting files, a preview with a gap of zeros rejected
(`test_vista_previa_con_un_hueco_de_ceros_no_se_da_por_buena`), the same percentage in both
flows, a header rebuilt with a donor from the same card and **not** with one of a different size
(`test_sin_donante_del_mismo_tamano_no_se_inventa_una_foto`), and `reparar_cabecera` directly.
Another 7 tests from `test_recuperacion.py`, `test_revision.py` and `test_hallazgos_motor.py`
(a thumbnail that fools `rfind`, a cut-off progressive JPEG, zeroed sectors in the middle that must not give
`OK`, a broken header that does not swallow the next photo) pass: `7 passed in 2.60s`.

### 5.4 Accuracy of the percentage (Q2)

Own measurement (script in the temporary area, not included in the repository; it reproduces the same
factories): 640x480 JPEG at q = 90, truncated at p % of the entropy-coded bytes, `_evaluar_jpeg`.

| p (bytes of `E` kept) | 10 % | 25 % | 50 % | 75 % | 90 % |
|---|---|---|---|---|---|
| reported fraction | 10.2 % | 26.9 % | 50.2 % | 76.9 % | 90.2 % |

The error is 0.2 to 1.9 points: with uniform noise the bit density per row is almost
constant, so rows and bytes go hand in hand. In real photos (sky at the top, detail at the bottom) the
relation is not linear; this is not measured. Resynchronization with 9000 zeroed bytes in the middle: the
as-is candidate gives 46.7 % (`danada`) and the resynchronized one 90 % with RST every MCU row
(86.7 % every two rows); the second one wins. 0.08-0.09 s.

### 5.5 Deduction without a header (Q3, Q4)

Header zeroed up to the SOS, no reference, full `_analizar`:

| Original | Result | Time | MAE per channel (R, G, B) |
|---|---|---|---|
| 640x480 q90 4:2:0 | PARCIAL 640x480 | 0.47 s | 0, 0, 0 |
| 1024x768 q90 | PARCIAL 1024x768 | 0.46 s | — |
| 800x600 q90 | PARCIAL **800x608** | 0.41 s | 0, 0, 0 (in the 800x600 crop) |
| 333x217 q90 | PARCIAL **336x224** | 0.16 s | — |
| 2000x1500 q90 | PARCIAL **2000x1504** | 1.05 s | — |
| 640x480 q90 4:4:4 / 4:2:2 / gray | PARCIAL 640x480 | 0.36 / 0.34 / 0.18 s | — |
| 640x480 q90 with RST | PARCIAL 640x480 | 0.20 s | — |
| 640x480 **q75** | PARCIAL 640x480 | 0.29 s | **34.2; 33.6; 20.3** |
| 640x480 **q95** | PARCIAL 640x480 | 0.34 s | **22.5; 22.9; 19.1** |
| 640x480 q90 optimized Huffman | **FALLO** (asks for a reference) | 0.38 s | — |

Reading: the **width** comes out exact in all measured cases; the **height** comes out rounded to the
multiple of the MCU, because the number of MCUs does not encode the padding rows. The subsampling and the
RST interval are recovered. With optimized Huffman tables the stream cannot be interpreted with
the standard ones and the result is `FALLO` with a request for a reference. When the original quality is not
90, the structure comes out perfect but the content drifts a lot (MAE of 20 to 34 out of 255),
and even so the reported fraction is 0.9: see §6.3.

## 6. Discussion

### 6.1 Failures and lessons

* **Pillow does not warn about a zeroed sector.** libjpeg decodes 512 zeros as valid blocks (or
  resynchronizes silently) and the photo «opens». Without `_dano_oculto` we would have given `OK` to photos with
  a bad strip. Lesson: decoder success is not an integrity oracle; JPEG has
  no checksums (comment in `test_bytes_volteados_a_mitad`).
* **The EXIF thumbnail is deceptive.** It is a complete JPEG inside the APP1: the first SOS, the first
  EOI or the first DQTs may belong to it. This is fixed by choosing the SOS with the most data behind it and
  rescuing segments only after the last EOI before the SOS
  (`test_comienzo_roto_con_miniatura_dentro_no_se_confunde`).
* **Zeros are not always damage.** With optimized tables, a flat area can be coded
  as legitimate zeros; `_ceros_plausibles` checks this with the file's own tables.
* **A preview can also be broken.** It is required to pass the same hidden-damage check
  as the photo.

### 6.2 *Green flags*

* Every output is reopened and validated before being accepted (`_escribir`); otherwise, it is deleted.
* The status is never raised by a heuristic: a generic `OK` drops to `PARCIAL`; a progressive one that is «whole»
  but truncated is marked 50 % without measuring (`medido = False`) instead of 100 %.
* Messages with a percentage only when it was measured (`CalidadFoto.porcentaje = None` otherwise).
* No generic tables in the automatic card flow: there a quality error would go
  unnoticed among hundreds of photos.

### 6.3 *Red flags*

* **The fraction of the generic header does not measure fidelity.** `f = 0.9` is a fixed penalty, not
  a measurement: with q75 the mean error is 34 levels and the photo is reported as «90 %». The
  message does warn that «el tamaño y los colores pueden no ser exactos» (the size and colors may not be exact).
* **The deduced height can be up to `8·V_max − 1` pixels larger** than the real one (gray strip
  at the bottom). There is no step that crops it.
* **The oracle depends on ffmpeg** (`imageio_ffmpeg`); if it is not present, `_ffmpeg_revisar` returns
  `None` and signal 4 is lost without warning.
* **Thresholds not calibrated on real data**: 0.6 in `_mejor_ancho`, 0.3 for discarding
  generics, 0.25 in the key, 512 zeros and 64 `FF`. They were set with the synthetic tests.
* **Correction to article 0**: there it is stated that «el decodificador Huffman ya existe en la
  reparación de cabeceras» (the Huffman decoder already exists in header repair). That is not so: all the entropy analysis goes through Pillow/libjpeg and
  ffmpeg.

### 6.4 Discarded paths

* **Huffman pseudo-decoder in Python** (`docs/INVESTIGACION.md`, §4.1): estimated at
  5-15 s for 12 MP in pure Python; decoding at 1/8 with libjpeg was preferred, since it gives
  the position by rows without writing a decoder. Cost: there is no error count and no
  exact bit position.
* **Trying 512-byte-aligned offsets to find the start of `E`** without SOS
  (§4.4 of the research): not implemented; without SOS the only way in is through an RST and with a
  reference.
* **Generic tables in card recovery**: deliberately discarded (`reparar_cabecera`
  uses `generica=False`).

### 6.5 Variants

* The user can supply a manual **reference** (`reparar_imagen(..., referencia=)`), which
  completes whatever is missing from the own pieces, including the DRI.
* `diagnosticar_imagen` runs the same analysis without writing and explains what it would do.
* Conversion to PNG/TIFF/WEBP/BMP: same analysis and re-encoding of what was rescued.

## 7. Threats to validity and limitations

* **External validity.** All images are synthetic and generated by Pillow/libjpeg, which is
  also the oracle's decoder and the source of the generic tables. That is why the case
  «q90 without a header» gives MAE 0: the generic tables are exactly those of the encoder. With
  real cameras (their own tables, often standard Huffman but DQT of their own quality) the
  expected result looks more like the q75/q95 rows. There is no corpus of real damaged photos.
* **Synthetic content.** Uniform noise favors the periodicity of `_mejor_ancho` and the
  bytes-rows linearity of §5.4. Photos with large flat areas (sky, wall) may give a
  worse `nota` or a spurious minimum; this is not measured.
* **Formats not covered.** Progressive and multi-scan are not repaired by header
  (`_buscar_sos` requires `00 3F 00`); arithmetic coding, 12 bits by deduction and chroma subsamplings
  other than 1x1 are not deduced.
* **Times** from a single run on one machine; no variance.
* **Damage that preserves the syntax** (changed bits that still form a valid stream) is
  undetectable with this oracle, as the `README.md` acknowledges.

## 8. Future work

1. **Oracle with an error count.** A strict Huffman validator in the style of
   jpeg-fragments would allow the ideal formulation: choose the (DQT, DHT, SOF) combination that
   minimizes decoding errors, and locate the break point to the bit.
2. **MCU realignment and DC correction** after a gap without RST (JVRT's idea), in the pixel
   domain as proposed in `docs/INVESTIGACION.md`, §4.3: 1D search for the shift `k` and
   a per-channel constant in YCbCr.
3. **Choosing the quality of the generic tables**: try several Annex K scalings and keep
   the one that minimizes blockiness or the difference with the EXIF thumbnail; today only q90.
4. **Exact height** from the surviving EXIF (dimensions in pixels) when the APP1
   header is still whole but the SOF is not.
5. **Skipping the gap** (Garfinkel's *bifragment gap carving*) for photos split by a foreign cluster,
   with the thumbnail as the continuity oracle.
6. **Integer optimization.** Assigning headerless fragments to candidate table profiles (from
   the card's healthy photos) is a generalized assignment problem, and reassembling
   fragments is Pal and Memon's *k* disjoint paths problem; both can be formulated as
   integer programs and solved with Gurobi. The model is in article 7.

## 9. References

1. ITU-T T.81 / ISO/IEC 10918-1, *Digital compression and coding of continuous-tone still
   images* (Annex K: example tables).
2. KeeeX/jpegfix. https://github.com/KeeeX/jpegfix
3. albmac/JPEGVisualRepairTool. https://github.com/albmac/JPEGVisualRepairTool
4. parsingdata/jpeg-fragments. https://github.com/parsingdata/jpeg-fragments
5. van der Meer, van den Bos, Jonker and Dassen, «Problem solved: A reliable, deterministic method
   for JPEG fragmentation point detection», FSI: Digital Investigation 48 (2024), DOI
   10.1016/j.fsidi.2023.301687.
   https://dfrws.org/presentation/problem-solved-a-reliable-deterministic-method-for-jpeg-fragmentation-point-detection/
6. TestDisk / PhotoRec. https://github.com/cgsecurity/testdisk ·
   https://www.cgsecurity.org/wiki/PhotoRec
7. Pal, Sencar and Memon, «Detecting file fragmentation point using sequential hypothesis
   testing», DFRWS 2008; Sencar and Memon, «Identification and recovery of JPEG files with missing
   fragments», DFRWS 2009. Summary: https://forensics.wiki/file_carving_smartcarving/
8. Garfinkel, «Carving contiguous and fragmented files with fast object validation», DFRWS 2007
   (*bifragment gap carving*); cited via article 0.
9. Liberatore, COMPSCI 590F notes, JPEG recovery.
   https://people.cs.umass.edu/~liberato/courses/2019-spring-compsci590f/lecture-notes/04-jpeg-recovery
10. DiskTuna, JPEG corruption types and repair.
    https://www.disktuna.com/jpeg-repair-manual-types-of-jpeg-corruption/
11. QuickRevive, `docs/INVESTIGACION.md` (§3.2, §4.1-4.6) and
    [article 0](00_state_of_the_art.md).
