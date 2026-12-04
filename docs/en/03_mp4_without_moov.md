# Blind reconstruction of MP4/MOV without «moov»: deducing the H.264 parameters and the AAC audio format from the data itself

[Español](<../articulos/03_mp4_sin_moov_sin_referencia.md>) · **English**

**QuickRevive technical series, article 3**

## Abstract

When a camera or a phone shuts down while recording, the MP4/MOV is left with the video and
audio data intact inside the `mdat` atom, but without the `moov` atom, which is the index:
the list of samples and, above all, the decoder configuration (H.264 SPS/PPS in
`avcC`, AAC AudioSpecificConfig in `esds`). The known tools (untrunc, mp4fixer,
djifix) depend on a healthy video from the same camera to supply that configuration. Here we
reconstruct it **without a reference**, as two search problems:

1. For H.264, a combinatorial search over the SPS/PPS fields that change how the slice
   headers are read. The headers act as a constraint and ffmpeg as an oracle; the
   width and height are deduced from where the first error appears and from how many macroblocks
   ffmpeg «conceals».
2. For AAC-LC, a deduction of the number of channels from the first syntactic element of each
   piece and of the sample rate from decodability plus consistency with the duration
   of the video.

With H.264 without B-frames, the frames obtained are bit-for-bit identical to the original's. With stereo
audio, a second pass that requires chaining prevents pieces of audio from being read as
video slices: in a 720p test case it went from 101 to all 120 frames, with the audio
rescued. The frame rate is not in the data and is assumed (30 fps), so the result is
always marked as «Parcial» (Partial).

**Keywords:** video forensics, ISO BMFF, H.264/AVC, AAC, file
recovery, combinatorial search, decoding oracle.

## 1. Introduction

### 1.1 The problem for the user

«My phone shut down while recording and the video won't open.» The file weighs what it should and the bytes
are still there, but no player opens it: without `moov` it is not known where each frame starts
or how to decompress it.

### 1.2 The formal problem

Let `M` be the byte sequence of the `mdat`. In camera MP4s, `M` is an interleaving of
*chunks* from two tracks:

- **Video:** H.264 NAL units in AVCC format, each with a 4-byte big-endian length
  prefix.
- **Audio:** «raw» AAC frames (`raw_data_block`), without an ADTS header or sync
  marker.

We have to find:

- θ_v: a set of SPS/PPS parameters such that all video NALs decode without
  error.
- θ_a = (channels, sample rate): the AAC AudioSpecificConfig.
- A partition of `M` into video, audio and garbage pieces.

This is a problem of **parameter identification with an oracle**: there is no closed
formula, but there is a cheap verifier (the slice headers can be parsed) and an expensive one
(decoding with ffmpeg and counting errors).

### 1.3 Contributions

1. A reduced search space for the SPS/PPS: only the fields that alter the parsing of
   the slice header, ordered by likelihood
   (`adivinar_h264.py:_candidatos`).
2. Deduction of the image size from the geometry of the decoder's errors
   (`adivinar_h264.py:_buscar_tamano`).
3. Tuning of the parameters that do not alter parsing but do alter the image (initial QP without
   CABAC, `chroma_qp_index_offset`), minimizing the image jump at each IDR
   (`adivinar_h264.py:_afinar_qp`).
4. Blind deduction of the AAC format and a second segmentation pass with chaining
   (`reparar_video.py:_suponer_audio`, `_reconstruir_sin_moov`).

## 2. Related work

| Tool | Approach | Limitation we address |
|---|---|---|
| untrunc (ponchio, anthwlock) | Copies `stsd` from a healthy file and walks the `mdat` with a per-codec model | Requires a reference video |
| mp4fixer | Same, with statistics to separate tracks | Requires a reference video |
| djifix | Catalog of SPS/PPS per DJI drone model | Only works with the models in its catalog |
| recover_mp4 | Per-camera profiles from a healthy file | Requires a reference and is closed-source |

See the [state of the art](00_state_of_the_art.md) for URLs and licenses. The
GPL tools were read, but no code was copied.

## 3. Method

### 3.1 Segmentation of the `mdat` into NALs

`reparar_video.py:_Recorredor.nal(p)` accepts a position `p` as the start of a NAL if it meets
all of the following:

- A plausible length `L`, smaller than `max_nal`.
- A valid header: `forbidden_zero_bit = 0`, and a consistent type and `nal_ref_idc` (for
  example, an IDR with `nal_ref_idc = 0` is rejected).
- `first_mb_in_slice` and `slice_type` readable as Exp-Golomb.
- If parameters have already been deduced, θ_v's `validar` function accepts the header.

Whatever is not a NAL is accumulated as a «non-video» piece `(pos, largo)` until the next safe
start (`buscar`).

### 3.2 SPS/PPS search space

The H.264 slice header cannot be read without these fields, which change the number of
bits there:

| Field | Values tried |
|---|---|
| `log2_max_frame_num` | 4–16; keeps the 3 best by consistency (IDRs are 0 and the rest go up 1 by 1) |
| `pic_order_cnt_type` / `log2_max_poc_lsb` | (2, –) or (0, 4–16); type 2 is discarded if there are B-frames |
| `entropy_coding_mode` (CABAC/CAVLC) | both |
| `deblocking_filter_control_present` | both |
| `weighted_pred` / `weighted_bipred_idc` | depending on whether there are P/B slices |
| `num_ref_idx_l0/l1_default` | 1–16, only when it affects the reading |

Each candidate θ is scored with `_puntuar`, which gives two numbers:

- How many headers are read completely and with reasonable values.
- The consistency of `frame_num` between consecutive frames.

A candidate that reads fewer than 90 % of the headers is discarded. The rest are sorted
lexicographically, preferring CABAC, more consistency and default values. The size of the
space is bounded by 3 × 14 × 2 × 2 × 2 × 3 × 8 × 2 ≈ 3·10⁴ cheap evaluations (pure
bit parsing, no decoding).

### 3.3 ffmpeg as an oracle: width and height

With θ fixed except for the size, an SPS/PPS is synthesized (`Ajustes.sps()/pps()`) and only
the first frame (all intra) is decoded.

- **Width.** An absurdly wide image is declared (320 MB ≈ 5120 px) with a height of 2 MB. With
  the real width `W`, the decoder reads correctly up to macroblock `W−1` of the first row and
  the first error appears in the next one: the log line `error while decoding MB x y` gives `x`
  ≈ `W` (`_mb_bien`). Before that, up to 8 candidates × {8×8 yes/no} × 14 initial QP
  values are tried (with CABAC the QP changes the initial state of the contexts and therefore the reading).
  The one that gets furthest is kept.
- **Height.** The correct width and a very tall image (300 MB) are declared. The frame decodes without
  errors and ffmpeg *conceals* the extra macroblocks. Then
  `alto = (ancho·300 − ocultos)/ancho`, and it is confirmed with an exact decoding: 0 errors and
  0 concealed (`_buscar_tamano`).
- **Cropping.** The visible size comes from a table of common sizes (`_visible`); that is why
  1080p is cropped to 1080 lines and not 1088 (test `test_1080p_recorta_el_borde`).

Pseudocode of the width step:

```
para θ en mejores(candidatos, 8):
  para t8 en {no, sí}, qp en QP_PROBABLES(θ.cabac):
     j ← decodificar(primer_cuadro, θ ⊕ {t8, qp, ancho=320, alto=2})
     puntuación ← macrobloques_buenos_en_fila_0(j)
finalistas ← 4 mejores con lectura distinta
para θ* en finalistas:
     si θ*.cabac: refinar qp en ±4
     (W, H) ← buscar_tamaño(θ*)   // pruebas: W ± 3 y tamaños comunes
     si (W, H): terminar
```

### 3.4 What does not change parsing but does change the image

- **References and weights.** The default `num_ref_frames`, `max_num_ref_frames` (1–16) and
  `weighted_bipred_idc` are chosen by fewest errors when decoding the first GOP and then 150
  frames. With B-frames and `idc = 0` versus `idc = 2`, which cannot be told apart by errors, the one
  chosen is the one that leaves the B-frames most similar to their neighbors (`_diferencias`).
- **Initial QP without CABAC and chroma offset.** A wrong value produces no errors:
  each P-frame accumulates a small bias and, when the next IDR arrives (which resets prediction),
  the image *jumps*. The search is `argmin_v salto(v) / movimiento_normal` over all the IDRs of
  the sample. The minimum is narrow, which is why all values are tried (8–46 for QP,
  −12…12 for chroma). If none stands out, the typical values (26 and 0) are used and the user is warned
  «el color podría verse un poco distinto» (the color might look slightly different) (`_afinar_qp`).
- **x264 options.** If the encoder was x264 and it left its options SEI, they are read from there
  (`_opcion_sei`).
- **Luma range.** If more than 1 % of the pixels fall outside 16–235, it is marked as
  full range.

### 3.5 Deduction of the AAC format

In the `mdat`, what is not video between two video NALs is, apart from leftovers, a sequence of
undelimited AAC `raw_data_block`s. Two observations make it tractable:

- **O1 (channels).** The first syntactic element of an AAC-LC `raw_data_block` is a
  3-bit `id_syn_ele` plus a 4-bit `element_instance_tag`. For a stereo pair (CPE,
  id = 1) the first byte is `0x20` or `0x21`; for mono (SCE, id = 0), `0x00` or `0x01`. If
  more than 60 % of the pieces ≥ 64 bytes start with one of those pairs, the number
  of channels is decided. Pieces that do not start that way are discarded as leftovers (`_empieza_aac`).
- **O2 (decoder).** ffmpeg's AAC decoder walks through several consecutive `raw_data_block`s
  within the same packet. It was verified that, by grouping 10 raw frames per
  packet, the same 241 664 samples are obtained as with one packet per frame. That is why
  there is no need to find the boundaries between frames: each piece between video NALs is written as
  **one packet** of a minimal MP4 (`_escribir_mp4_audio`) with a synthesized `esds`
  (`_stsd_aac`).

The sample rate `f` is not in the data. For each `f` in {48 000, 44 100, 32 000, 24 000,
22 050, 16 000, 8 000}, 60 pieces are decoded and the samples `n_f` are counted.

- **With the wrong sample rate**, the frequency index changes the boundaries of the scale factor
  bands (`swb_offset`). The decoder almost always fails («Number of bands
  exceeds limit», «invalid band type») and `n_f ≈ 0`.
- **With the correct one**, `n_f ≥ 0.6 · 1024 · 60`.

Among the acceptable ones, the choice is:

```
f* = argmin_f ( |d_f − d_v|/d_v > 5 %,  f ≠ 48 000,  |d_f − d_v| )
```

where `d_f = n_f · (bytes_totales/bytes_muestra) / f` is the estimated duration of the audio and
`d_v = cuadros/fps` that of the video. Neighboring sample rates (44.1 and 48 kHz share a band
table) can only be told apart by the duration.

### 3.6 Second pass with chaining

In the first pass it is not known how the audio starts, so the walk accepts as a NAL
any position that *looks like* one: it does not require that something valid comes next. A piece of
audio whose first 4 bytes form a plausible length, with a following byte that looks like a
slice header, is taken as a video NAL. That «fake NAL» swallows the beginning of a
real frame, which then gets counted as «non-video».

With θ_a known, `inicios_audio = {0x20, 0x21}` (or `{0x00, 0x01}`) and the data is walked again with
`encadenar = True`: after each NAL there must come another valid NAL, an audio start or the end
of the `mdat` (`_Recorredor.sigue_bien`). The sample rate is chosen again with the corrected video
duration.

## 4. Implementation

| Piece | Where |
|---|---|
| Bit reading, Exp-Golomb, SPS/PPS writing | `recuperador/core/adivinar_h264.py: _Bits, _Escritor, Ajustes.sps/pps` |
| Candidates and scoring | `adivinar_h264.py: _candidatos, _puntuar, _leer_corte` |
| ffmpeg oracle, size and tuning | `adivinar_h264.py: _decodificar, _buscar_tamano, _afinar_qp, adivinar` |
| Walking the `mdat` | `recuperador/core/reparar_video.py: _Recorredor` |
| Audio | `reparar_video.py: _suponer_audio, _empieza_aac, _stsd_aac, _escribir_mp4_audio, _rescatar_audio` |
| Orchestration and warnings | `reparar_video.py: _reconstruir_sin_moov, _texto_sonido_supuesto` |

The search parallelizes the decodings with a `ThreadPoolExecutor` (6 threads, each
with its own ffmpeg process). Everything is cancellable (`cancel.comprobar()` inside the loops).

## 5. Evaluation

### 5.1 Setup

The tests (`tests/test_sin_referencia.py`, 19 cases counting the parametrized ones) generate
videos with ffmpeg/libx264 that imitate various encoders: with and without B-frames, CAVLC Baseline,
several slices per frame, 1080p, MOV. The x264 options SEI is removed from all of them, as on
a phone. Then they are cut exactly where the `moov` starts and repaired without a reference.
They are compared frame by frame (`framemd5`) with the original. The whole suite takes about 140 s.

```
python -m pytest -q tests/test_sin_referencia.py
```

### 5.2 Results

| Case | Measured result |
|---|---|
| H.264 High 720p, no B, GOP 30 | **Identical** frames (all `framemd5` equal), without recompressing |
| With B-frames | Reconstructed; re-encoded to put the frames in order |
| CAVLC Baseline, several slices per frame, 1080p (cropped to 1080) | Reconstructed without decoding errors |
| H.265 without reference | Not attempted: the user receives a message asking for a reference video |
| AAC 48 kHz mono/stereo, 44.1 kHz stereo, 32 kHz mono (6 s, 1 kHz tone) | Correct sample rate and channels; audio duration ±0.3 s; the 1 kHz tone is ≥ 20 dB above 3 kHz (the signal is heard, not noise); ≥ 175 of 180 frames |

Effect of the second pass (§3.6), measured during development:

| Video | Before (one pass) | After (two passes) |
|---|---|---|
| 1280×720, 4 s, AAC stereo 48 kHz | 101/120 frames, «tramos dañados» (damaged stretches), no audio | **120/120** frames, no damage, with audio |
| 320×240, 6 s, B, AAC stereo 48 kHz | 126/180 frames; sample rate chosen 44.1 kHz (wrong: the video seemed to last 4.2 s) | 177–179/180 frames; 48 kHz |

## 6. Discussion

### 6.1 Failures we had and what they taught us

1. **The error threshold was too strict.** The first version accepted a
   sample rate only if there were ≤ 5 % error lines. In stereo, a few fake or
   cut pieces generated several lines each and *all* sample rates were rejected.
   *Lesson:* measure what you want (decoded samples) and not an indirect
   indicator (error lines).
2. **Choosing the sample rate with a wrong video duration.** The first attempt picked
   44.1 kHz because the video, mutilated by the fake NALs, seemed shorter. *Lesson:* when
   one estimate depends on another, it has to be recomputed when the first one is corrected. It is a
   two-iteration fixed point.
3. **«Leftovers» that look like audio.** The first piece of the `mdat` (padding before the first
   IDR) and the pieces that contain a swallowed frame start with bytes such as `0xdc` or `0x94`.
   Filtering by the expected first byte removes them both from the deduction and from the final audio.
4. **The hashes do not always match.** At 320×240 with an encoder that does not leave its options
   in the SEI, the chroma QP could not be fixed and the image comes out with a slight tint (the user is warned). It is
   not a parsing error: all frames decode.

### 6.2 *Red flags*

- Declaring as «Completo» (Complete) a video whose frame rate was assumed. We never do it: always «Parcial» (Partial)
  and with the reason.
- Inventing the audio. If `_suponer_audio` does not find AAC, the video comes out **without audio** and
  this is stated. It is never filled with silence presented as if it were the original.
- Trusting a candidate «that gets far» on very flat images: a wrong setting can
  decode several rows by chance. That is why up to 4 finalists are tried and a
  size with 0 errors and 0 concealed is required.

### 6.3 *Green flags*

- **A cheap oracle before the expensive one.** Parsing headers (microseconds) cuts ~3·10⁴
  combinations down to fewer than 10 that go to ffmpeg (tens of ms each).
- **Measuring the image instead of assuming.** The jump at each IDR is a physical signal of the QP
  error, independent of the content.
- **Bit-for-bit comparison** against the synthetic original in the tests: either it is identical or
  the reason why not is explained.

### 6.4 Discarded paths and variants

- **Trying SPS/PPS from a per-resolution table** (djifix style): discarded as the only
  method because it does not cover unknown cameras. It is still a useful variant as a «first
  attempt» if it were fed automatically from the healthy videos the program already sees
  (see INVESTIGACION §6.11).
- **Looking for ADTS sync:** in MP4 the AAC does not carry ADTS, so it does not apply.
- **Delimiting AAC frames with a parser of our own:** unnecessary thanks to O2. It would be mandatory
  for decoders that do not accept several blocks per packet.

## 7. Threats to validity and limitations

- **Synthetic videos.** The test data comes from x264 and ffmpeg's AAC encoder;
  phones' hardware encoders may use other combinations, such as
  `poc_type 1` (we do not cover it) or scaling matrices.
- **A case that is not deduced.** A 1280×720 with mono AAC and a 1 kHz tone could not be
  deduced: the size search fails. The limitation already existed before this work and is
  documented as pending.
- **H.265/HEVC** (iPhone, many recent Android phones) is not covered without a reference.
- **The frame rate** (fps) is not in the frames. If the camera recorded at 25 or 60 fps, the video
  comes out slower or faster, and with it the estimated duration of the audio. If the audio sample
  rate were chosen by duration alone, it would inherit that error; that is why 48 kHz is preferred when
  there is a tie and the user is warned.
- **Other audio formats:** only AAC-LC. PCM, AMR or Opus are not deduced.

## 8. Future work

1. **HEVC without a reference.** Same scheme, with more fields in the SPS (POC bits,
   `num_short_term_ref_pic_sets`, `log2_max_transform_block_size`…), which gives a
   much larger space.
2. **fps from the audio.** With the audio rescued and its sample rate fixed at the most common value
   (48 kHz), the fps come out of `cuadros / duración_audio`. This requires breaking the circularity of
   §6.1(2) with a joint criterion.
3. **Global segmentation as integer programming.** Labeling each NAL candidate as
   video, audio or garbage, with chaining constraints and a decoding error
   cost (see [article 7](07_optimization_agenda.md)).
4. **Local SPS/PPS catalog** learned from the healthy videos the program sees, as a
   shortcut before the search.

## References

- ITU-T H.264 (ISO/IEC 14496-10), *Advanced video coding for generic audiovisual services*:
  §7.3.3 (slice header syntax), §7.4.2 (SPS/PPS semantics).
- ISO/IEC 14496-3, *Audio*: §4.4.2 (`raw_data_block`, `id_syn_ele`) and §1.6.2
  (AudioSpecificConfig).
- ISO/IEC 14496-12 (ISO BMFF): atoms `moov`, `mdat`, `stsd`; ISO/IEC 14496-15 (`avcC`).
- untrunc: <https://github.com/anthwlock/untrunc>, <https://github.com/ponchio/untrunc>.
- djifix: <http://www.live555.com/djifix/>.
- Full state of the art: [article 0](00_state_of_the_art.md).
