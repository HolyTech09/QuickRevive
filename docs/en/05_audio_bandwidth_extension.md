# Treble for 8 kHz sound: calibrated spectral band replication versus a harmonic exciter

[Español](<../articulos/05_extension_de_banda_de_audio.md>) · **English**

**QuickRevive technical series, article 5**

## Abstract

Many old cameras and phones record sound at an 8–16 kHz sampling rate. That leaves them with nothing
above 4–8 kHz: voices sound "like a telephone" and consonants (s, f, t) get lost.
We restore that band with a **spectral replication** in the style of SBR (*Spectral Band Replication*):

1. The highest octave that does exist is copied upward, octave by octave, up to 14 kHz.
2. Each copy is attenuated with the slope the original spectrum had, without letting it rise.
3. On top of that, a fixed roll-off of −12 dB per octave is applied.

We compare against ffmpeg's harmonic exciter (`aexciter`). We measure the frame-by-frame
correlation between the reconstructed 4–8 kHz energy and that of the full-band original:

| Method | Correlation |
|---|---|
| Replication | 0.89 |
| `aexciter` | −0.78 |

The correlation of `aexciter` is negative: its treble moves opposite to the voice.

The method processes in 10 s blocks and does not consume memory even if the video lasts hours. The treble
is always presented as **approximate**: it is not the original.

**Keywords:** bandwidth extension, SBR, STFT, audio restoration, objective evaluation.

## 1. Introduction

### 1.1 The problem

A channel sampled at `f_s` only keeps frequencies below `f_s/2` (Nyquist). At 8 kHz
what remains is the telephone band, 0–4 kHz. The vowel formants live there, but not the friction
of the consonants. If one only resamples to 48 kHz, the high band stays empty.

### 1.2 Formalization

Given `y_b(t)`, the band-limited version (≤ `B` Hz) of an unknown signal `y(t)`, we look for
`ŷ(t)` with two conditions:

1. **Consistency:** `ŷ` filtered to `B` must equal `y_b`. The band that does exist is not touched.
2. **Plausibility:** the energy of `ŷ` in `(B, 14 kHz]` must follow that of the original over time,
   rising on consonants and falling in silences, without adding constant hiss.

The problem is ill-posed: many `y` share the same `y_b`. Any solution is an
**estimate**, and the application presents it as such.

### 1.3 Contributions

1. A simple band replication without learning, calibrated with two numbers (slope cap
   and roll-off per octave) that were chosen by measuring with synthetic speech and with a real video from an
   old camera.
2. A metric that does distinguish methods (the correlation of the energy envelope in 4–8 kHz) and
   the evidence of why the usual one (LSD) does not work in this case.
3. Integration into the video enhancement flow: classic and AI modes, by segments, cancellable and with
   bounded memory.

## 2. Related work

- **HE-AAC SBR** (ISO/IEC 14496-3). The encoder sends envelope data so that the
  decoder can reconstruct the high band. Here there is no such data: the envelope has to be estimated.
- **Harmonic exciters** (ffmpeg's `aexciter`). A nonlinearity creates harmonics of the mid
  band. They are cheap, but the harmonics follow the vowels, not the consonants.
- **Neural BWE networks.** AudioSR (diffusion, heavy) and **AP-BWE** (GAN with amplitude
  and phase prediction, MIT license, real-time on CPU) reconstruct much better, but they require
  downloading weights and shipping one more model in the installer. See the
  [state of the art](00_state_of_the_art.md).

## 3. Method

### 3.1 When it is applied

`agudos.hace_falta(f)` is true if the sound's sampling rate is ≤ 16 kHz, that
is, if everything above 8 kHz or less is missing. It is only applied if the user left
«Limpiar el sonido» (Clean up the sound) enabled. The interface mentions the treble on that same switch.

### 3.2 Algorithm

Work is done at 48 kHz, in `float32` and per channel:

```
Y ← STFT(y, n=1024, hop=256, Hann window)
k_o ← bin(nyq_o)            // real boundary of the original (e.g. 4000 Hz)
k_1 ← bin(nyq_o / 2)        // one octave below
E_alta ← mean energy of |Y| in [k_1, k_o)
E_baja ← mean energy of |Y| in [k_1/2, k_1)
pend ← min(1, sqrt(E_alta / E_baja))
for octave j = 1, 2, … while nyq_o·2^(j−1) < 14000:
     destino ← [k_o·2^(j−1), k_o·2^j) ∩ [0, bin(14000))
     origen  ← [k_1, k_o) stretched to the width of destino
     g_j     ← pend^j · 10^(−12·j/20)
     Y[destino] ← g_j · Y[origen]     // magnitude and phase copied
ŷ ← ISTFT(Y);   ŷ[≤ nyq_o] ← y[≤ nyq_o]   // the original band is not touched
```

Notes:

- **Phase.** The source's phase is copied, as in SBR. With a hop of 256 the discontinuities
  between frames stay below the audible threshold for speech. This was not measured with listeners.
- **Cap `pend ≤ 1`.** If the high octave has more energy than the one below (noise or hiss), the
  copy cannot amplify.
- **In blocks.** The signal is cut into 10 s blocks with a 2048-sample margin on each side.
  Each block is processed and the margin is trimmed. The maximum difference versus processing everything
  at once was 3·10⁻⁵ (test `test_por_bloques_igual_que_entero`). Memory is bounded to
  ~10 s of audio, regardless of the video's duration.

### 3.3 Complexity

`O(N log n)` due to the STFT. The real 25-minute video used for calibration, with
8 kHz sound, took **77 s** in total. That time includes decoding with ffmpeg, processing and writing the
WAV.

## 4. Implementation

| Piece | Where |
|---|---|
| Algorithm | `recuperador/core/agudos.py: extender` |
| Condition | `agudos.py: hace_falta` |
| ffmpeg → f32le at 48 kHz → blocks → 16-bit WAV; cancellable | `agudos.py: preparar` |
| Classic mode: `-i sonido.wav -map 0:v:0 -map 1:a:0` | `recuperador/core/mejorar.py` |
| AI mode: `mejorar(..., sonido=)` with `-map 1:a:0 -shortest` | `recuperador/core/mejorar_ia.py` |
| Notice in the interface | `interfaz/src/Mejorar.tsx` (Sound switch) |

If only a segment of the video is enhanced, the sound is prepared with the same `-ss/-t`
(`args_tramo(op)`), so picture and sound stay aligned.

## 5. Evaluation

### 5.1 Questions

- Q1. Does the added treble follow the voice (consonants) or is it noise?
- Q2. How much hiss is added in silence and in the 8–14 kHz band?
- Q3. Does anything that already existed break (original band, duration, segments, AI)?

### 5.2 Metric

The **LSD** (*log-spectral distance*) between original and reconstruction was tried first. It gave
almost identical values for the replication, `aexciter` and even "doing nothing". The high band weighs
little compared to the low one, and LSD penalizes a misplaced treble component as much as a missing one. That is why it
was **discarded as a criterion**.

The chosen metric is the Pearson correlation, over 20 ms frames, between the energy in
4–8 kHz of the full-band original and that of the reconstruction:

- If it is high, the added band rises and falls with the real consonants.
- If it is negative, it moves with the vowels, which is exactly backwards.

### 5.3 Data

- **Synthetic** (`tests/test_agudos.py:_voz`): a speech-like signal with vowels (harmonics of
  120 Hz) and friction bursts in 4–10 kHz that act as "consonants". It is converted to 8 kHz and
  reconstructed.
- **Real:** a 25-minute video recorded by an old compact camera, with sound at 8 kHz. It is not
  published (personal content); it was used only for listening and measuring per-band levels.

### 5.4 Results

| Variant | 4–8 kHz correlation (synthetic) | Observation on the real video |
|---|---|---|
| No treble | — (empty band) | "Telephone" sound |
| `aexciter` | **−0.78** | Treble that follows the vowels |
| Replication without roll-off, uncapped `pend` | 0.96 | 8–14 kHz at −12 dB relative to 1–4 kHz: audible **hiss** |
| Replication with cap `pend ≤ 0.7` | 0.34 | Dull treble |
| **Final replication** (cap 1.0; −12 dB/oct) | **0.89** | 4–8 kHz at −11 dB and 8–14 kHz at −20 dB relative to 1–4 kHz; no hiss |

In AI mode, with 8 kHz sound, the reconstructed band ended up at −25.8 dB. There is treble, but more
subtle, because the AI flow recompresses the sound.

Automated tests (`tests/test_agudos.py`, 6 cases):

```
python -m pytest -q tests/test_agudos.py
```

1. The consonants appear in 4–8 kHz and silence stays silent: leakage stays below
   1·10⁻² and −50 dB.
2. Processing in blocks gives the same as processing the whole signal.
3. A video without sound does not fail.
4. `hace_falta` is true up to 16 kHz and false above.
5. The full enhancement flow with an 8 kHz video produces treble.
6. When enhancing a segment, the sound lasts as long as the segment.

## 6. Discussion

### 6.1 Failures and lessons

1. **Measuring with the wrong metric.** LSD made everything look equally good. *Lesson:*
   the metric has to answer the perceptual question ("does the treble follow the
   consonants?"), not a generic distance.
2. **Optimizing only with synthetic data.** The first version (0.96 correlation) had audible
   hiss on the real video: the synthetic signal had no background noise and the real one did. *Lesson:*
   at least one real case is always needed; in this one, the synthetic metric dropped from 0.96 to 0.89 in
   exchange for removing the hiss.
3. **The slope cap set too low** (0.7) dulled the consonants: correlation of 0.34.
   All that is needed is that the copy does not amplify (cap 1.0).
4. **Integration details.** The bundled ffmpeg does not include `soxr`, so the
   default resampler is used with `filter_size=64`. The cancellation token is not callable;
   `cancel.comprobar()` is used.

### 6.2 *Red flags*

- Saying "restored" instead of "approximate". The application always says the treble is
  approximate.
- Adding treble to sound that already has it: it is applied only up to 16 kHz.
- Memory growing with duration: that is why processing is done in blocks.

### 6.3 *Green flags*

- The original band is not touched (consistency, §1.2).
- No network, no weights to download and no GPU.
- Two parameters, each one justified by a measurement.

### 6.4 Discarded paths and variants

- **`aexciter`:** discarded because of the negative correlation.
- **Envelope-shaped noise** (like codecs' "noise filling"): cheaper, but
  in the informal test it sounded more like hiss than the replication. It was not formally measured.
- **AP-BWE (MIT):** the natural variant for an "AI mode" for sound. Left as future work.

## 7. Threats to validity

- **A single real case** and no listening test (MUSHRA or similar). The perceptual
  claims ("no hiss") come from a single listener.
- **A single synthetic signal** for the correlation. Music, wind noise or multiple voices were not
  measured.
- The correlation measures the shape of the envelope, not the timbre.

## 8. Future work

1. Integrate AP-BWE as an AI-mode option, with the MIT license and the weights in the installer,
   and compare it with the replication using the metric from §5.2 plus PESQ/ViSQOL.
2. A listening test with several listeners.
3. Adjust the per-octave roll-off adaptively, based on the signal-to-noise ratio of the original
   band.

## References

- ISO/IEC 14496-3, *Audio*: SBR (HE-AAC).
- Dietz, Liljeryd, Kjörling, Kunz, «Spectral Band Replication, a novel approach in audio coding»,
  AES 112th Convention, 2002.
- Lu, Y.-X. et al., «Towards high-quality and efficient speech bandwidth extension with parallel
  amplitude and phase prediction» (AP-BWE), 2024. <https://github.com/yxlu-0102/AP-BWE>.
- Liu, H. et al., «AudioSR: Versatile audio super-resolution at scale», 2023.
- ffmpeg, `aexciter` filter: <https://ffmpeg.org/ffmpeg-filters.html#aexciter>.
