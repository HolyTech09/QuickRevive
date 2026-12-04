# Reassembling JPEG photos in pieces with no markers to tie them: clusters without a marker, photos without RST, and false splices

[Español](../articulos/08_reensamblado_sin_marcas.md) · **English**

**QuickRevive technical series, article 8 (continues §4.2 of [article 7](07_optimization_agenda.md); everything described is in the application)**

## Abstract

The greedy algorithm of article 7 reassembles JPEG photos split into pieces using restart
markers (RST) as anchors: each piece starts with an RST number, and the join is checked by
decoding the exact interval. Three gaps remained:

1. pieces that start in a cluster **without any marker** (small clusters or long intervals);
2. photos **without RST**, which is most cameras (for example, the 126 Nikon photos on the test
   card);
3. **false splices that decode exactly**: with two photos of the same size and tables, the tail
   of one followed by a piece of the other also decodes, because Huffman resynchronizes.

This article closes all three. Pieces without a marker enter the greedy algorithm with a
continuity check on 8×8 block means. Photos without RST are reassembled with a **sequential
method**: a stateful decoder tests each candidate from where the photo left off. Every
reassembled photo goes through a **splice check at 1/8 resolution**. And whatever cannot be
confirmed (what is reassembled without RST) comes out PARCIAL (partial), with a warning, never
OK.

On a battery of 144 photos from formatted cards with clusters from 512 B to 4 KB, the
application goes from 52 to **98 identical photos, with no mixed photo accepted as good**. (An
intermediate version reached 88 with 6 mixed: §6.1).

Without RST, the sequential method reassembles 80–100 % of synthetic photos, but only 0–10 % of
the real photos from a Nikon card: consecutive shots of the same scene get confused. That is why
whatever is reassembled without RST comes out PARCIAL, never OK.

**Keywords:** carving, fragment reassembly, JPEG, restart markers, Huffman resynchronization,
verification.

## 1. Introduction

A formatted card, or one with a broken FAT, leaves the photos on the disk, but without the list
of clusters of each one. If the camera did not write contiguously, each photo ends up in several
pieces. Reassembling them means choosing, at each cut, which cluster comes next. The greedy
algorithm of article 7 (§4.2) did this only when each piece starts with an RST whose number fits.

**Contributions:**

1. Pieces that start without a marker inside the greedy algorithm, with a check that the photo's
   grain does not mask (§3.1).
2. A sequential method for photos without RST, with a stateful DC decoder that evaluates each
   candidate without re-decoding the photo (§3.2).
3. A method-independent splice check that removes mixed photos that used to pass the validator
   (§3.3).
4. Measurements with synthetic photos and with real photos from a Nikon card. Only the numbers go
   into the repository (§5).

## 2. Related work

Pal and Memon frame reassembly as disjoint paths with a continuity cost between blocks;
Garfinkel, as *bifragment gap carving*. Article 7 measured the exact model (Gurobi) against the
greedy *Parallel Unique Path*. What we do here departs in one point: **no join is accepted on
its cost alone**. As in the rest of QuickRevive, the decoder has the last word.

## 3. Method

### 3.1 Pieces that start without a marker (greedy with RST)

**Before.** A cluster with no RST and no FFD9 could only be attached to the one before it on the
disk. If a cut fell just before it, the next piece had no number to look it up by, and the photo
was left half-done. With 512 B clusters and one RST per row (about 2 KB), this happens almost
always.

**Now.** The index also stores clusters without a marker (key `SIN_MARCAS`). A node that starts
in one of them extends to the first cluster with a marker (included, at most 64 in a row). Its
RST number is that marker's, and the same counting rules apply to it.

**The blind cost.** With small clusters almost no node contains a whole interval, so there was
no edge to compare against and all joins cost the same (`SIN_BORDES` = 50). Now the incoming edge
is taken from the **last whole interval on the path**, which is carried along by the greedy
algorithm, and not only from the previous node.

**Grain masks the splice.** Even so, the mean difference of the pixel line was the same for good
and bad joins (~10 for both): in a grainy photo, two neighbouring rows already differ by that
much. That is why each edge also stores the **means of the 8×8 blocks** that touch it, and a
piece without a marker is required to have none differing by more than `BLOQUE_MAX = 32` from
the one above.

In the tests, among the marker-less joins that decode exactly, the good ones give ≤ 28 (99th
percentile; the worst, 59) and the false ones ≥ 37. The threshold rejects some good joins that
have a strong edge; that only leaves the photo half-done, as before.

### 3.2 Photos without RST: sequential method

Without RST there are no intervals to decode separately. The decoder state (bit position and DC
predictors) at a cut depends on **everything** before it. That is why photos are reassembled one
at a time, in card order:

1. **Extend** the contiguous run while the image stays healthy: 1 by 1, then 2, 4… clusters and,
   at the first failure, bisection. At the end, clusters that do not add rows in proportion to
   their bytes are removed, because libjpeg stops on foreign data without leaving any jump.
2. At the cut, **test candidates** by closeness on the disk (what lies behind counts ×1.5; up to
   `MAX_SECUENCIALES` = 600) and keep the one that best continues the block row above.
3. Test in depth (go back to 1) **up to `INTENTOS` = 3** of the best ones: the first one may be,
   for example, the last cluster of another photo (it starts well and then is padding).

**"Healthy"** is measured at 1/8: libjpeg in draft mode decodes only the DC coefficients (about
60 ms for 12 MP), and the mean difference between block rows gives a profile `s`. A false splice
leaves an **isolated peak**: `s[r]` stands out from the jumps `m = vmax + 1` rows away. A natural
horizon, on the other hand, is spread over several rows. In the real photos: 2.6 · 45 · 43 · 4.2
at a splice, versus 23 · 28 · 28 · 31 · 23 at a horizon. The threshold is
`max(4·base, base + 12)`, with `base` = the median of the jumps in the good part.

**Stateful decoder (`_DecDC`).** Testing each candidate with libjpeg forces re-decoding the
entire prefix: about 60 s per cut for a 12 MP photo. Instead, the prefix is decoded **once** in
Python, keeping only the bit position, the predictors, the MCU number and the Y DC values. Each
candidate is evaluated in two phases from that state:

- a 16-MCU shortcut, comparing its DC values with the row above;
- if it passes, up to the end of the next row.

A real photo with 3 cuts went from minutes to **12 s** this way.

### 3.3 Splice check (for everything reassembled)

**The finding.** Two photos from the same camera and resolution share Huffman tables, size and
number of intervals. The tail of photo A followed by a piece of B often decodes **exactly**: the
Huffman code resynchronizes within a few bits, and the DC is still differential. The edges on both
sides of the interval fit, because each side belongs to a single photo. The jump stays **inside**
the join interval, where neither the cost nor the validator (Pillow, RST order, ffmpeg) look. In
the battery of §5.1 this produced "OK" photos that were the header of one and the rest of
another.

**The check (`empalmes_sanos`).** Before writing a reassembled photo:

1. It is decoded at 1/8 in full.
2. For each join, only what comes before it is decoded at 1/8: the row where it ends is the
   splice row.
3. If around that row there is an isolated peak greater than `max(3·base, base + 12)`, the photo
   is not accepted as good and is left as it was.

The threshold is stricter than in §3.2 (3 instead of 4 times the base) because only the window
of each join is looked at. It applies equally to what comes out of the greedy algorithm and of
the sequential method.

### 3.4 What cannot be confirmed does not come out OK

The check in §3.3 catches splices between **different** photos. But cameras shoot in bursts, and
two consecutive photos of the same scene have almost the same content in the same area of the
image. The piece from the other photo continues the row above just as well as the right one, at
1/8 and at full resolution. With the real photos from the card (§5.3), the sequential method
ended up closing "different" photos that no check could see.

With RST there is an anchor that does not depend on the content: the join interval decodes
**exactly**, with its RST number. Without RST there is nothing similar. Therefore:

- what the **greedy algorithm with RST** reassembles and passes the checks comes out **OK**;
- what the **sequential method** reassembles with at least one join comes out **PARCIAL**, whole,
  with the warning that some band may belong to another photo of the same scene (counter
  `reunidas_sin_confirmar`). It replaces the half-done photo, whose top part remains the same.

It is the rule of the whole application: never OK without verifying.

## 4. Implementation

| Piece | Where |
|---|---|
| Nodes that start without a marker; `SIN_MARCAS` candidates | `recuperador/core/reensamblar_jpeg.py`: `Reensamblador._nodo`, `_sucesores` |
| Edge carried along the path; 8×8 means; `BLOQUE_MAX` | `_bordes`, `_dif`, `Reensamblador._costo`, `reensamblar` |
| Sequential method | `Secuencial` (`_extender`, `_candidatos`, `_probar`, `reunir`) |
| Stateful decoder | `_DecDC` (`avanzar`, `probar`) |
| Splice check | `empalmes_sanos`; called in `recuperacion._reunir.aplicar` |
| OK or PARCIAL depending on the method | `aplicar(..., seguro)`; `informe["reunidas_sin_confirmar"]` |
| Order in the application | `recuperacion._reunir`: first the greedy algorithm with the photos that have RST; then the sequential method, photo by photo, for the rest |

## 5. Evaluation

### 5.1 Robustness battery (synthetic formatted cards)

**Setup.** 12 seeds × 3 configurations × 4 photos of 320×240, all with the same tables and size.
The configurations (RST every N rows, sectors per cluster) are (1, 8), (2, 4) and (1, 1). Each
photo is in 4 shuffled pieces, with a random cluster between pieces, and the header stays whole.
The whole card is run through `recuperar`, and we count the identical photos and the "OK" ones
that are not any photo (a diagnostic script; the essentials are pinned down in
`tests/test_reensamblar_jpeg.py`).

| Version | Identical photos (of 144) | Mixed OK |
|---|---|---|
| Previously published (greedy, article 7) | 52 | 0 |
| + sequential method | 62 | 0 |
| + pieces without a marker (no block check) | 88 | **6** |
| + 8×8 means (`BLOQUE_MAX`) | 95 | **6** |
| + splice check for the greedy algorithm | 97 | **1** |
| + check for everything reassembled | **98** | **0** |
| + sequential-method output comes out PARCIAL (final, §3.4) | 98 (90 OK + 8 PARCIAL) | **0** |

With 4 KB clusters (configuration 1, 8) all 48 photos come out from the first version on. The
losses are at 2 KB and 512 B: there a piece can be smaller than an interval, and no whole edge is
left to measure against.

The tests `test_trozos_que_empiezan_sin_marcador` and
`test_fotos_con_las_mismas_tablas_no_dan_ok_falsas` pin down both results.

### 5.2 E1 with the modified greedy algorithm

The same cards as article 7, §5.4 (50 photos with RST, 10 decoys), in the hardest case, 8 KB
clusters:

| p | Seed 1 | Seed 2 | Seed 3 |
|---|---|---|---|
| 0.2 | 100 % | 98 % | 100 % |
| 0.4 | 96 % | 98 % | 100 % |

These are the same percentages as before the changes: pieces without a marker take nothing away
from the greedy algorithm.

### 5.3 E2: photos without RST

**Setup** ([`experimentos/reensamblado`](../../experimentos/reensamblado/README.en.md)):

- Photos without RST split into clusters. After the header, each cluster opens a new piece with
  probability `p`.
- The pieces are shuffled across the **entire** disk, with 10 % garbage clusters.
- Each photo is reassembled with `Secuencial.reunir` and compared with the original byte by byte.

The real photos come from the image of a Nikon card (4000×3000, 4:2:2, no RST). They are only read
in memory: only the numbers go into the repository.

| Photos | Cluster | p | Identical (seeds 1 / 2) | Different | Not closed | Time |
|---|---|---|---|---|---|---|
| 20 synthetic | 32 KB | 0.05 | 100 % / 100 % | 0 / 0 | 0 / 0 | 5–8 s |
| 20 synthetic | 32 KB | 0.2 | 90 % / 95 % | 1 / 0 | 1 / 1 | 16–27 s |
| 20 synthetic | 16 KB | 0.05 | 100 % / 95 % | 0 / 0 | 0 / 1 | 21–23 s |
| 20 synthetic | 16 KB | 0.2 | 80 % / 90 % | 2 / 0 | 2 / 2 | 71–74 s |
| 10 real (Nikon) | 32 KB | 0.05 | 0 % / 10 % | 1 / 0 | 9 / 9 | 222–261 s |
| 10 real (Nikon) | 32 KB | 0.2 | 0 % / 0 % | 0 / 1 | 10 / 9 | 554–1117 s |

**Reading.**

- With the synthetic ones, each photo has different content and the method reassembles between
  80 and 100 %.
- With the real photos almost nothing closes. They are consecutive shots of the same scene: at
  the first cut, the cluster from another photo, in the same area of the image, continues just as
  well as the right one, and the path wanders off into the other photo. The trace of the 10
  photos shows this cut by cut. Raising the candidate cap from 600 to 5000 only went from 0 % to
  10 %.
- There are "different" photos in both groups. That is why what is reassembled without RST comes
  out PARCIAL in the application (§3.4), and why the sequential method, as it stands, **does not
  solve the real case**: it only completes photos without accepting anything false as good.


## 6. Discussion

### 6.1 Failures and lessons (measured)

- **Measuring the cost is not enough; you have to measure what is accepted as good.** Adding
  marker-less candidates raised the hits from 62 to 88, but it also brought in 6 mixed photos
  that passed every validation. Without the count of "OK that are not any photo", it would have
  looked like a clean improvement.
- **Grain fools the pixel line.** The edge difference gave ~10 for both good and bad joins. With
  the 8×8 means (the same thing libjpeg's draft mode sees) they separate.
- **Diagnostics can lie too.** The headers of photos with the same size and quality are
  byte-for-byte identical up to the SOS. A diagnostic script that identified each header by those
  bytes attributed paths that were correct to the wrong photo.
- **An 83 that wasn't.** An intermediate version of the sequential method reached 83/144. The
  fair comparison, with the published version in the same script, gave 52; the "drop" to 62 was
  not a regression.

### 6.2 *Red flags*

- The splice check uses a threshold relative to the photo (3 times the median). An almost flat
  photo with a strong edge right at the join is rejected. The whole photo is lost, but a mixed
  one is never accepted as good.
- The sequential method cannot backtrack beyond the `INTENTOS` of each cut. If it goes wrong
  early, the photo does not close and is left half-done.

### 6.3 *Green flags*

- Zero mixed photos accepted as OK in all the final measurements.
- Everything new is additive: if something is not convincing, the photo stays exactly as the
  previous version left it.

## 7. Threats to validity

- The photos in the battery are synthetic, small and very similar to each other. That is the
  worst case for false splices, but the best case for continuity (smooth waves).
- E2 shuffles the pieces across the **entire** disk. On a real card the pieces of a photo are
  usually close together, and the closeness-based candidate cap performs better than in the
  experiment.
- The real photos come from a single camera (Nikon, 4000×3000, 4:2:2, no RST).

## 8. Future work

1. Give the sequential method a decoding state for photos **with** RST too: today, if they do not
   come out with the greedy algorithm, they are tried along the slow path (libjpeg).
2. Backtrack more than one cut (beam search) in the sequential method.
3. Measure with real cards that are actually fragmented, not with simulated fragmentation.
4. **Separate shots of the same scene**, the failure of E2 with real photos. Two ideas: the noise
   specific to each shot (grain does not repeat between photos, even if the scene does), or
   comparing with all the AC coefficients and not only the DC. Without that, what is reassembled
   without RST cannot go beyond PARCIAL.

## References

- A. Pal and N. Memon, "The evolution of file carving", *IEEE Signal Processing Magazine*, 2009.
- S. Garfinkel, "Carving contiguous and fragmented files with fast object validation",
  *Digital Investigation*, 2007.
- ITU-T T.81 (JPEG): Huffman coding, restart markers and DC prediction.
