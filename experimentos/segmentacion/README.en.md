# E3: separating the video from everything else in an `mdat` without `moov`

[Español](README.md) · **English**

Experiment E3 of the agenda in [article 7](../../docs/en/07_optimization_agenda.md)
(model M3). Compares the application's greedy walk
(`recuperador/core/reparar_video.py`, `_Recorredor.recorrer`) with the optimal path by
dynamic programming over the **same** candidates (`_Recorredor.nal` and `sigue_bien`).

| File | What it does |
|---|---|
| `e3_mdat.py` | Generates H.264 + AAC videos with the ffmpeg from `imageio-ffmpeg` (4 profiles: with and without B-frames, CABAC and CAVLC), inserts garbage between samples and measures the NAL units and frames that each method separates. |
| `resultados/e3.csv` | 4 profiles × 2 kinds of garbage × 0, 5, 20 and 40 blocks × 3 seeds. |

```powershell
python e3_mdat.py --basura 0 5 20 40 --semillas 1 2 3
```

The ground truth comes from the video's own sample table. The garbage consists of blocks of 4 to
64 KB between samples: **random**, or **another video** with the same settings cut at an
arbitrary point (leftovers of another recording on the card).

## Results (mean of 12 runs; worst case in parentheses)

| Garbage | Blocks | Own frames, greedy | Own frames, DP | Foreign NAL units taken (greedy / DP) |
|---|---|---|---|---|
| random | 0–40 | 100 % | 100 % | 0 / 0 |
| another video | 5 | 99.93 % (99.17) | 100 % (100) | 13.8 / 13.7 |
| another video | 20 | 99.72 % (98.33) | 100 % (100) | 55.2 / 54.8 |
| another video | 40 | 99.65 % (97.92) | 100 % (100) | 123.2 / 122.7 |

Both take milliseconds per 8 s video.

**Reading.**

- Random garbage does not form plausible NAL units: both methods give the same result.
- With leftovers from another video, the greedy walk sometimes takes a foreign NAL unit that runs
  past the block and swallows the start of one of the video's own frames. DP never loses one.
- Neither of them distinguishes the other video's frames. They are valid NAL units with the same
  settings; separating them requires looking at the content (decoding and measuring continuity),
  not choosing the path better.
- As a shortest path in a DAG, dynamic programming is enough: **Gurobi is not needed**.
