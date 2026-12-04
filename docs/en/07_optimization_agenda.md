# Research agenda: forensic recovery problems posed as integer programming

[Español](<../articulos/07_agenda_optimizacion_gurobi.md>) · **English**

**QuickRevive technical series, article 7 (agenda; E1 done, §5, and E3, §5.5; E1's greedy method is in the application, §4.2; Gurobi is not)**

## Abstract

Several QuickRevive decisions are made today with greedy heuristics. For example: which piece
follows which, which bytes are video and which are audio, or which read to take a sector from. This article
poses five of them as mixed-integer linear programming (MILP) models that can be
solved exactly with Gurobi on realistic instances. For each one we give variables,
constraints, objective function, the experiment that would validate it and the criterion for bringing it into the
application.

The main candidate is **reassembly of fragmented JPEGs** as k vertex-disjoint paths
(Pal and Memon), with subtour elimination through *lazy* constraints. We propose
measuring it against the greedy heuristic with 50 JPEGs split into 32 KB clusters and shuffled.

Experiment E1 has already been run (§5), with 50 synthetic photos plus 10 decoys, 4 fragmentation
levels, 3 seeds and clusters of 32, 16 and 8 KB. Results:

- With 32 and 16 KB clusters, the exact model returns **exactly the true solution**
  in all 24 runs, in ≤ 0.01 s. Contiguous carving drops as low as 11 %.
- The greedy heuristic also reaches 100 % in those cases. At 8 KB it reaches 95–99 %; the
  exact model, 94–95 %.
- The main lesson: **an exact solver amplifies the errors of the cost model.** The
  first ("naive") model gave an optimum *better* than the ground truth and worse photos than the
  heuristic.

The greedy method, with this cost, **is already integrated in QuickRevive** (§4.2): it gets 98–100 % of
the photos on the same cards, without Gurobi.

E3 (M3, segmentation of the `mdat` without "moov") was also run (§5.5). The optimal path by
dynamic programming loses none of the video's own frames; the current greedy method loses up to 2 % with
leftovers from another video. It is a path in a DAG: Gurobi is not needed there either. M2, M4 and M5 still
have no results.

**Keywords:** carving, fragment reassembly, MILP, disjoint paths, Gurobi,
lazy constraints.

## 1. Introduction

### 1.1 Why exact optimization

Carving tools (PhotoRec, Scalpel) assume that a file occupies contiguous
clusters. On a heavily used FAT32 card that fails: a photo can end up spread across several
fragments, and contiguous carving produces "half-gray" photos.

The literature (Pal and Memon, 2005–2008) formulates reassembly as a path problem in
a graph and solves it with greedy heuristics (*Greedy Unique Path*, *Parallel Unique Path*),
which give no optimality guarantee. With a commercial solver and an available license, we can
answer two questions:

- **How much does the heuristic lose compared with the optimum?** This is a scientific question.
- **Does the optimum fit within a user's time on an ordinary PC?** This is an engineering question.

### 1.2 Design principle: the solver proposes, the decoder verifies

No model replaces QuickRevive's verification. Every MILP solution is validated
by decoding the result: the photo is rebuilt and checked with the validator. Only what passes that check
is marked "OK". The model is used to choose what to try, never to decide what to
show.

## 2. Related work

- A. Pal, N. Memon, "Automated reassembly of file fragmented images using greedy algorithms",
  *IEEE Trans. Image Processing*, 2006.
- A. Pal, H. T. Sencar, N. Memon, "Detecting file fragmentation point using sequential
  hypothesis testing", *Digital Investigation*, 2008.
- TSP/VRP formulations with subtour elimination through callbacks (Dantzig–Fulkerson–Johnson,
  Gurobi *lazy* constraints).
- Tools that inspire models 4 and 5: ddrescue (mapfiles) and dvrescue (merging of
  reads). See [article 0](00_state_of_the_art.md), §8.

## 3. Models

### 3.1 M1: reassembly of fragmented JPEGs (priority 1)

**Data:**

- `H`: headers (clusters that start with `FFD8`).
- `F`: orphan fragments, that is, runs of contiguous clusters that do not belong to any
  valid file.
- `t`: terminal node.
- `c_ij`: cost of placing `j` right after `i`.
  - It is **∞** (the arc does not exist) if the Huffman decoder, carrying the state from the end of
    `i`, fails within the first bytes of `j`.
  - Otherwise, `c_ij` = pixel discontinuity between the last MCU row of `i` and the first of
    `j` + `λ · distancia_en_disco(i, j)`, with a higher penalty if `j` comes before `i`.
- `c_it`: cost of ending at `i`. It is low if `i` contains `FFD9` (end of image) and high otherwise.

**Variables:**

- `x_ij ∈ {0,1}`: arc used.
- `u_j ∈ {0,1}`: fragment `j` is not assigned to any file.

**Model:**

```
min  Σ c_ij x_ij  +  μ Σ_j u_j
s.a. Σ_i x_ij + u_j = 1                ∀ j ∈ F        (cada fragmento tiene un predecesor o queda libre)
     Σ_k x_jk     = Σ_i x_ij           ∀ j ∈ F        (si entra, sale)
     Σ_k x_hk    ≤ 1                   ∀ h ∈ H        (cada cabecera inicia como mucho un camino)
     Σ_{i,j∈S} x_ij ≤ |S| − 1          ∀ S ⊆ F, S ≠ ∅ (sin ciclos: lazy, por callback)
     x, u binarias
```

(`s.a.` = subject to. Comments, in order: each fragment has one predecessor or stays free; if it
goes in, it goes out; each header starts at most one path; no cycles: lazy, via callback;
`binarias` = binary.)

Subtour elimination is added with `model.cbLazy` in `GRB.Callback.MIPSOL`:

1. Take the integer solution.
2. Look for cycles that do not touch any header.
3. Add the constraint for the set `S` of each cycle.

**Optional size constraint:** if the header declares `W × H` and the camera's typical bit rate
is known, the total size of the path must fall within a plausible range. It is linearized with
byte-flow variables.

**Expected size:** hundreds of fragments and thousands of feasible arcs once the
Huffman filter removes most of them. At that size, this kind of model is usually solved in seconds.
E1 confirmed it (§5.2): from 156 to 1331 arcs and between 0.01 and 25 s.

**Experiment E1:**

1. Generate 50 synthetic JPEGs (fractals, colored noise, gradients and text; nothing personal).
2. Split them into 32 KB clusters.
3. Shuffle the clusters inside a synthetic FAT32 disk image. Fragmentation is
   controlled by a parameter `p`, the probability that a cluster is not contiguous with the previous one.
4. Compare three methods:
   1. Contiguous carving (what QuickRevive does today).
   2. *Greedy Unique Path*.
   3. M1 with Gurobi.
5. Measure:
   - Percentage of **bit-for-bit identical** photos.
   - Percentage of decodable photos.
   - Solution time.
   - *Gap* when cut off at 60 s.
6. Sweep `p ∈ {0,05; 0,1; 0,2; 0,4}`.

**Adoption criterion:** if M1 beats the heuristic by ≥ 10 points of identical photos with
`p ≥ 0,1` and solves in < 60 s with 500 fragments, it is integrated as an optional step «Reconstruir
fotos fragmentadas» (Rebuild fragmented photos). For users without a license, the heuristic or a free solver (HiGHS,
CBC) with a time limit is used.

### 3.2 M2: assigning headerless fragments to candidate tables

A JPEG fragment without its header needs Huffman and quantization tables. QuickRevive already
infers tables (see [article 2](02_jpeg_repair.md)), but it does so photo by photo.

**Data and variables:**

- `y_fh ∈ {0,1}`: fragment `f` uses profile `h`. The profiles come from the headers
  found on the same card, which usually come from the same camera.
- `e_fh`: decoding error rate of `f` with `h`.
- `s_f`: fragment size.
- `cap_h`: expected size of the photo of `h`.

**Model:**

```
min  Σ e_fh y_fh  +  μ Σ_f (1 − Σ_h y_fh)
s.a. Σ_h y_fh ≤ 1                       ∀ f
     Σ_f s_f y_fh ≤ cap_h               ∀ h
```

It is a **generalized assignment problem**. It fits naturally with M1: it is the same
decision seen from the tables instead of the arcs.

### 3.3 M3: segmentation of the `mdat` without "moov"

Today segmentation is a greedy two-pass walk (see
[article 3](03_mp4_without_moov.md), §3.6).

**Formulation:**

- Acyclic graph over candidate positions `p` (plausible NAL starts, audio starts and
  every byte as a fallback).
- **Arcs:**
  - "Video NAL from `p` to `p + 4 + L`", with cost `−log P(cabecera válida)` (valid header).
  - "AAC chunk from `p` to `q`", with a cost depending on whether it decodes.
  - "Garbage from `p` to `p + 1`", with a high penalty `β`.
- **Objective:** the minimum-cost path from 0 to `|mdat|`.

Without additional constraints it is a shortest path in a DAG. That is dynamic programming in
`O(|arcos|)` and **does not need Gurobi**.

**Variant that does need it:** add interleaving regularity as a global
constraint. The number of AAC frames between two video frames must be
`≈ f_audio / 1024 / fps`, with a tolerance. With that it is no longer a simple shortest path and becomes
a **resource-constrained shortest path**, which is straightforward as a MILP.

**Experiment E3:** the same synthetic videos from `tests/test_sin_referencia.py`, plus cases with
inserted garbage. Measure the difference in recovered frames against the two-pass walk.

### 3.4 M4: merging several reads of a failing card

When a card is read several times (sector-by-sector copy with retries), each sector can
have several versions.

- **Variables:** `z_sr ∈ {0,1}`, sector `s` is taken from read `r`.
- **Cost:** whether the read was bad, whether it comes from a fill zone, and its consistency with its
  neighbors, because a JPEG or a NAL crosses sector boundaries.
- **Structure:** a chain-shaped Markov random field (MRF) labeling, with linearized pairwise
  terms. As a chain it is solved with Viterbi. With several dependencies (the same
  file in distant sectors) it becomes a MILP.

### 3.5 M5: timeline with lost frames

- **Data:** recovered frames `i` with uncertain timestamps, and timeline slots `k`.
- **Variables:** `w_ik ∈ {0,1}`.
- **Constraints:** order is respected (if `i < i'`, then `k < k'`) and each slot holds
  at most one frame.
- **Objective:** minimize desynchronization with the audio plus the number of empty slots, which would be
  filled by interpolation.
- **Class:** it is a sequence alignment. It is solved as minimum-cost flow or with
  dynamic programming. The MILP is only needed if GOP constraints are added.

### 3.6 What does **not** merit Gurobi

- **AI tile size according to VRAM:** a grid search is enough (see
  [article 4](04_video_and_photo_enhancement.md)).
- **Search for the H.264 SPS/PPS:** the space is small and the real cost is in the oracle
  (ffmpeg), not in the combinatorics.

## 4. Implementation (E1)

It is in [`experimentos/gurobi/`](../../experimentos/gurobi/README.en.md):

| File | What it does |
|---|---|
| `tarjeta.py` | Generates the synthetic card, the reference contiguous carving and the scoring |
| `jpeg_rst.py` | Minimal baseline JPEG decoder: a single restart interval, which must fit exactly |
| `reensamblar.py` | `c_ij` costs, *Parallel Unique Path* greedy heuristic and the M1 model in `gurobipy` |
| `e1.py` | Parameter sweep → `resultados/e1.csv` |

- **Dependencies:** `gurobipy`, `numpy` and `pillow`, only in `experimentos/`. The application does not
  depend on Gurobi.
- **Future integration:** the application could only use a free solver (HiGHS) or the
  heuristic, because the installer cannot ship a commercial license.

### 4.1 What M1 looked like after the experiment

There were four changes with respect to §3.1. All four come from measured failures (§6.1).

1. **The cost uses the restart (RST) markers.** The photos are from "the same camera": 640×480,
   quality 90 and one RST per MCU row, as many cameras do. At each RST the DC value is
   reset, so the join "tail of `i` + head of `j`" can be decoded **on its own**, without the
   rest of the file. For arc `(i, j)` to exist, three conditions must hold:
   - the first RST of `j` is the one following, modulo 8, the last one of `i`;
   - the join decodes exactly one row (40 MCUs) and ends at the last byte, with one-bit
     padding;
   - its length is between ¼ and 4 times that of a typical row.

   `c_ij` is the mean luminance difference across the two edges of that row. It is reduced by 2 if
   `j` comes right after `i` on the disk.
2. **No penalty for a loose cluster** (`μ = 0`; it used to be 100).
3. ***Lazy* cut by row count.** If a path reaches end of image with a number of RSTs
   different from `filas − 1` (what the header says), the constraint
   `Σ_{arcos del camino} x ≤ |camino| − 2` is added, which rules out that specific path.
4. **Reachability pruning:** only clusters that can be reached
   from some header enter the model.

### 4.2 The greedy method inside QuickRevive

E1 showed that the greedy heuristic with this cost ties or beats the exact model, that it is
free and that it needs no license. That is why it is what was integrated into the application, in
[`recuperador/core/reensamblar_jpeg.py`](../../recuperador/core/reensamblar_jpeg.py). Gurobi
stays only in `experimentos/`.

**When it kicks in.** When the normal pass finishes (contiguous read and, if present, FAT chain), each
JPEG photo that did not come out OK is queued for reassembly if it meets three conditions: it is on a
volume with clusters, it is a sequential JPEG with Huffman coding and its header carries restart markers
(DRI > 0). Then a single pass is made over the clusters that do not belong to any file already
OK nor are the start of another finding, and all queued photos are reassembled at once.

**Differences from the experiment**, so that it works on real cards:

| Change | Why |
|---|---|
| Costs **on demand**: only for the tail of each open path, and cached | Precomputing all pairs is O(N²); a formatted card has millions of clusters |
| **Contiguous shortcut**: if the next cluster on disk fits with a cost ≤ 12, it is not compared with others | Cameras almost always write sequentially; this saves most decodings |
| **RST count inside the greedy method**: a join that exceeds `intervalos − 1` RSTs is not accepted, nor an early FFD9 | It is the *lazy* row cut from §4.1, applied locally |
| **Per-photo tables** (cache key = DQT + DHT + SOF + DRI + SOS) | A card can hold photos from several cameras |
| **Vertical or horizontal edges** | If each interval is whole rows, the top and bottom edges are compared; if not, the right edge of one interval with the left edge of the next |
| **Clusters with no marker at all** are attached to the previous one on disk (up to 64) | Without a marker there is no way to tell whose they are with this cost. *Extended later:* a piece can also **start** without a marker ([article 8](08_reassembly_without_markers.md), §3.1) |
| **Caps**: 2000 candidates per tail (the nearest ones, ¾ forward), 3000 cached nodes, 600 s in total, one index byte per cluster | Bounded memory and time on a 128 GB card |
| Quick filter on the first 512 bytes | Any `FF xx` that is not `FF00`, RST or EOI discards the cluster; with random data this happens after ~260 bytes on average |

Photos **without** RST, pieces that start without a marker and the splice verification
added later are covered in [article 8](08_reassembly_without_markers.md).

**Nothing is marked OK for having been reassembled.** The reassembled photo is written and goes through the same validator
as any other (Pillow, RST order and a second opinion from ffmpeg). Only if it comes out OK does it
replace the previous result: the partial photo and its preview are deleted, and the name is
kept. Otherwise, everything stays as it was.

**A pre-existing bug that surfaced during integration.** When measuring a photo in pieces, `tam_jpeg` kept
reading "segments" in the garbage behind it until it hit the FFD9 of *another* photo. It took it as
complete (`fiable`) and the search skipped that whole stretch, including the headers in between. In
one test, 3 of 4 photos were lost before anything could be reassembled. Now, if an `FF D8 FF` appears
inside the compressed data at the start of a sector with a valid segment
behind it, the measurement is cut there and is no longer reliable
(`test_medir_no_se_salta_la_cabecera_de_otra_foto`).

## 5. Evaluation (E1)

### 5.1 Setup

```
cd experimentos/gurobi
python e1.py --fotos 50 --cluster 32768 16384 8192 --p 0 0.1 0.2 0.4 --senuelos 10 --semillas 1 2 3
```

- **Photos:** 50 synthetic ones (Mandelbrot fractal with random zoom, color, gradient and grain),
  about 100–140 KB each.
- **Decoys:** 10 photos from the same camera with the first cluster overwritten. Their other
  clusters are valid JPEG data that do not correspond to any header.
- **Garbage:** 10 % filler clusters, and the rest of each photo's last cluster filled
  with random bytes.
- **Fragmentation:** between two consecutive clusters of a photo, with probability `p` the photo jumps to
  another place. All pieces are shuffled on the disk.
- **Metric:** percentage of photos **bit-for-bit identical** to the original.
- **Machine:** 16 threads. Gurobi 14.0.0 with the size-limited pip license (2000 variables and 2000
  constraints).

### 5.2 Results

Percentage of identical photos. It is the mean of 3 seeds, except at 8 KB: there the greedy and
exact methods use only the 2 seeds that fit within the limited license, so that the comparison is
fair.

| Cluster | `p` | Contiguous | Greedy (PUP) | Naive exact | **Exact (final M1)** |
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

Size and times (mean per instance):

| Cluster | Clusters | Valid arcs | False arcs | Costs (16 threads) | Gurobi | *Lazy* cuts |
|---|---|---|---|---|---|---|
| 32 KB | 209 | 156 | 48 | 5 s | ≤ 0,01 s | 1–2 |
| 16 KB | 384 | 439 | 200 | 12 s | ≤ 0,01 s | 4–25 |
| 8 KB | 737 | 1331 | 828 | 35 s | 7–25 s | 430–540 |

After fixing the length filter (§6.1, failure 3), no true join was left out of the
arcs. With 32 and 16 KB clusters, the final model's solution is **identical to the ground truth** in
all 24 instances (column `exacto_es_la_verdad` in the CSV).

### 5.3 Interpretation

- **Contiguous carving.** This is what QuickRevive does today when there is no index. It drops almost
  linearly with `p`, and with `p = 0,4` and 8 KB clusters it gets no photo at all.
- **Greedy heuristic.** With this cost it is already almost perfect. Combining "RST + join that fits
  exactly + pixel continuity" leaves very few false arcs that really compete.
- **Exact model.** It only ties with large clusters, and with small ones it loses:
  - At 8 KB its optimum costs between 5 and 60 units **less** than the true solution (column
    `exacto_obj_menos_verdad`). The cost still does not separate well.
  - The reason: many 8 KB clusters have no whole row, so only one edge is measured, or
    none.
  - The solver finds exactly those holes in the model. The greedy method, which decides locally, falls into them
    less often.

### 5.4 The application's greedy method on the same cards

`python e1_app.py --cluster 32768 16384 8192 --p 0 0.1 0.2 0.4 --semillas 1 2 3` →
`resultados/e1_app.csv`. These are the same 36 cards, now with `reensamblar_jpeg`, in a single
thread and without precomputing costs. The times include indexing the disk.

| Cluster | `p` | E1 greedy | **App greedy** | Seconds (app) | Decoded joins (app) |
|---|---|---|---|---|---|
| 32 KB | 0 – 0,4 | 100 | **100** | 3,7 – 6,2 | 120 – 412 |
| 16 KB | 0 – 0,4 | 100 | **100** | 8,7 – 19,1 | 300 – 1959 |
| 8 KB | 0 | 99 | **100** | 16,5 | 877 |
| 8 KB | 0,1 | 98 | **100** | 28,2 | 3120 |
| 8 KB | 0,2 | 97 | **99,3** | 40,8 | 5037 |
| 8 KB | 0,4 | 95 | **98,0** | 64,1 | 9326 |

(The 8 KB "E1 greedy" columns are the mean of 2 seeds, as in §5.2; the app's, of 3.)

- **It does as well as or better than the experiment's greedy method** in every cell. At 8 KB the improvement
  comes from the RST count inside the greedy method, which discards paths with an impossible
  number of rows.
- **Cost:** one decoded join costs about 7 ms in pure Python. The contiguous shortcut
  means that with little fragmentation almost no candidates are compared.
- The run was made before adding the candidate and cache caps (§4.2). With these
  cards they are not reached (≤ 740 clusters), so the result is the same.

In addition, with the "formatted" FAT32 cards from the tests (4 photos of 320×240, 3 cuts per
photo, random garbage between pieces, 12 seeds): with 4 KB clusters **all 48 photos** come out
identical. With 2 KB clusters and RST every 2 rows, or with 512 B clusters, almost none:
there each restart interval spans several clusters and the jumps fall into clusters with no
marker. In **no case** did a photo different from the original come out as OK. *Later:* with
pieces that start without a marker and splice verification, the total for this suite
went from 52 to 98 out of 144, with no false OK ([article 8](08_reassembly_without_markers.md),
§5.1).

### 5.5 E3: segmentation of the `mdat` (M3)

**Question.** Does the optimal path (dynamic programming) separate the video from the rest better than
the greedy walk of `reparar_video._Recorredor`, with the same candidates?

**Setup** ([`experimentos/segmentacion`](../../experimentos/segmentacion/README.en.md)):

- 4 H.264 + AAC videos of 8 s generated with ffmpeg: with and without B-frames, CABAC and CAVLC.
- The ground truth comes from their sample table.
- Between samples, 0, 5, 20 or 40 blocks of 4–64 KB of two kinds are inserted: **random**, or
  cut at an arbitrary point from **another video** with the same settings.
- 3 seeds per case.

The dynamic programming maximizes "chained" NALs (after each one another candidate starts,
or something `sigue_bien` accepts: sound or the end). It is a longest path in a DAG, `O(n)`.

| Garbage | Blocks | Own frames, greedy (worst) | Own frames, DP (worst) | Foreign NALs taken, greedy / DP |
|---|---|---|---|---|
| random | 0–40 | 100 % (100) | 100 % (100) | 0 / 0 |
| other video | 5 | 99,93 % (99,17) | 100 % (100) | 13,8 / 13,7 |
| other video | 20 | 99,72 % (98,33) | 100 % (100) | 55,2 / 54,8 |
| other video | 40 | 99,65 % (97,92) | 100 % (100) | 123,2 / 122,7 |

**Interpretation.**

- Random garbage does not form plausible NALs.
- With leftovers from another video, the greedy method sometimes takes a foreign NAL that runs past the block and
  swallows the beginning of one of the video's own frames. DP loses none, and both take
  milliseconds.
- Neither one separates the other video's frames. They are valid NALs with the same settings, and
  the problem there is one of **content** (decoding and measuring continuity), not of the path.
- The resource-constrained variant (interleaving regularity) that justified Gurobi is not needed
  for the video's own frames. It might help with the foreign ones, but that was not measured.

## 6. Discussion

### 6.1 Failures and lessons (measured)

1. **Huffman self-synchronization is deceptive.** When half a row is spliced with half a row of another, the
   decoder resynchronizes by itself. In the `jpeg_rst.py` test, 33 % of the false splices
   between neighboring rows "decoded without errors". *Lesson:* decoding without errors
   does not prove the join is correct. You have to require an exact fit (number of MCUs, last
   byte and padding) and measure pixel continuity.
2. **The naive model gave an optimum better than the ground truth.** With a penalty `μ = 100` per loose
   cluster, the model found it worthwhile to "swallow" the decoys' clusters: a real photo would be
   diverted into a decoy's tail to leave fewer loose clusters. Result: 84–95 %
   against the greedy method's 100 %, with an objective **lower** than that of the true solution in
   every instance. *Lesson:* before blaming the solver, compare the objective of its
   solution with that of the ground truth. If it is lower, the model is misspecified.
3. **A filter that lost true joins.** At 8 KB there are clusters with no whole row.
   Their "typical row size" was 0 and the length filter rejected their true joins:
   1 or 2 were lost per instance. Not filtering in those cases loses 0. *Lesson:* always
   measure `arcos_verdaderos_perdidos`. A filter that prunes the ground truth sets a ceiling that
   no solver can exceed.
4. **The header size constraint does help.** The *lazy* cut by row count
   (§4.1) fixed the last failing case at 32 KB, and it only needed 1–25 cuts at 32 and 16 KB.

### 6.2 *Red flags*

- **An exact solver amplifies the errors of the cost model.** The optimum of a bad cost
  can be worse than a heuristic, because it seeks out exactly the holes in the model.
- **Synthetic data from a single "camera".** All photos have the same tables, the same
  size and RST on every row. Many phones do not use RST, and without RST this cost does not exist: one would
  have to decode the whole path, with a path-dependent cost (§6.4).
- **The limited license** was not enough for one of the three 8 KB instances (about 2000
  variables).

### 6.3 *Green flags*

- Everything is reproduced with a single command and stored in `resultados/e1.csv`.
- The ground truth is known and the metric is strict: bit-for-bit identical photo.
- The diagnostic `obj(solver) − obj(verdad)` distinguishes "the model is wrong" from "the solver does not
  get there".
- Decoding remains the verifier: if this is integrated, nothing reaches the user as
  "OK" without passing through the validator.

### 6.4 Variants and paths

- **Path-dependent cost**, decoding the actual prefix. This is what Pal and Memon do
  with the sequential greedy method. In a MILP it requires another formulation, for example column generation
  with complete paths as columns.
- **Constraint programming** (CP-SAT with `AddCircuit`) instead of *callbacks*.
- **Learning `c_ij`** from pairs of synthetic fragments.

## 7. Threats to validity

- **Data:** synthetic, from a single camera configuration and with RST on every row. No
  real card was tested.
- **Repetitions:** there are only 3 seeds per cell; at 8 KB, the exact model only ran with 2.
- **Comparisons:** there was no comparison with HiGHS or with Pal and Memon's sequential version.
- **Scope:** the other models (M2–M5) still have no experiment.

## 8. Future work

1. **Improve the cost before the solver.** Also measure both edges in clusters with no
   whole row, decoding from the nearest RST. Then repeat E1 at 8 and 4 KB
   with the full license.
2. **E1 without RST**, with a path-dependent cost formulation (column generation).
3. ~~Integrate the greedy heuristic with this cost into QuickRevive.~~ Done (§4.2 and §5.4).
   ~~Clusters with no marker at all and photos without RST.~~ Done in
   [article 8](08_reassembly_without_markers.md).
4. **The rest of the agenda:** M1 and M2 together, and M4 once the copy with multiple reads exists.
   E3 (M3) is already done (§5.5): what remains is bringing the dynamic programming into `reparar_video` and
   separating frames from another recording by their content.

## References

- Pal, A., Memon, N. (2006). *Automated reassembly of file fragmented images using greedy
  algorithms.* IEEE TIP 15(2).
- Pal, A., Sencar, H. T., Memon, N. (2008). *Detecting file fragmentation point using sequential
  hypothesis testing.* Digital Investigation 5.
- Dantzig, G., Fulkerson, R., Johnson, S. (1954). *Solution of a large-scale traveling-salesman
  problem.* Operations Research 2(4).
- Gurobi Optimization, *Callbacks and lazy constraints*, `gurobipy` documentation.
- Huangfu, Q., Hall, J. (2018). *Parallelizing the dual revised simplex method* (HiGHS).
