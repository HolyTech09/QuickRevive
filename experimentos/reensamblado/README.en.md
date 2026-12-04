# E2: reassembling JPEG photos in pieces without restart markers

[Español](README.md) · **English**

Experiment E2 of [article 8](../../docs/en/08_reassembly_without_markers.md): measures the
application's sequential method (`reensamblar_jpeg.Secuencial`) with photos without RST.

| File | What it does |
|---|---|
| `e2_sin_rst.py` | Builds a "disk" with the photos in clusters, cut with probability `p` per cluster, shuffled across the whole disk and with 10 % garbage. Counts the photos that come out identical, those that come out **different** and those that do not close. |
| `resultados/e2_sinteticas.csv` | 20 synthetic photos (640×480 and 1600×1200), 32 and 16 KB clusters. |
| `resultados/e2_real.csv` | 10 photos from the image of a Nikon card (4000×3000, 4:2:2, no RST), 32 KB clusters. |

```powershell
python e2_sin_rst.py --sinteticas 20 --cluster 32768 16384 --p 0.05 0.2 --semillas 1 2 --salida resultados/e2_sinteticas.csv
```

```powershell
python e2_sin_rst.py --imagen ..\..\imagen\sd_nikon.img --fotos 10 --p 0.05 0.2 --semillas 1 2 --salida resultados/e2_real.csv
```

**Privacy.** The real photos are only read in memory from a local image that is not in the
repository. Only numbers go into the CSV.

**"Different"** counts the photos that the method closes but that do not match the original. In
the application those photos do not come out as OK: what is reassembled without RST comes out
PARCIAL (partial), with a warning (article 8, §3.4).

## Results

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

