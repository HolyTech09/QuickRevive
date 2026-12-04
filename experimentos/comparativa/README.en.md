# E4: QuickRevive versus PhotoRec

[Español](README.md) · **English**

Runs both tools over the same card images and counts what comes out. PhotoRec 7.2 (TestDisk,
[cgsecurity.org](https://www.cgsecurity.org/wiki/PhotoRec)) is run from the command line, JPEG
only, over the whole image (`partition_none`); it is not shipped with the repository.

| File | What it does |
|---|---|
| `e4_photorec.py` | Builds freshly formatted FAT32 cards (empty boot sector and FAT) holding synthetic photos cut into clusters, shuffled, with 10 % junk, and runs both tools on them. With `--imagen` it also measures a real image (numbers only). |
| `resultados/e4.csv` | Synthetic cards: 40 photos with RST (640×480) or 20 without RST (640×480 and 1600×1200); 16 and 32 KB clusters; p = 0, 0.1 and 0.3; seeds 1 and 2. |
| `resultados/e4_real.csv` | The image of a Nikon card (healthy FAT32). |

```powershell
python e4_photorec.py --photorec C:\path\photorec_win.exe --fotos 40 --cluster 32768 16384 --p 0 0.1 0.3 --semillas 1 2 --sin-rst --imagen ..\..\imagen\sd_nikon.img --salida resultados/e4.csv
```

**How it counts.** An output is *identical* if its content starts with a complete original
photo. *Different* outputs match no original; in brackets, how many of them QuickRevive marked
as good (OK). `p` is the probability that a photo jumps elsewhere on the disk between two
consecutive clusters.

## Results (synthetic cards, both seeds added)

| Photos | Cluster | p | QuickRevive: identical | QuickRevive: different (OK) | QuickRevive: time | PhotoRec: identical | PhotoRec: different | PhotoRec: time |
|---|---|---|---|---|---|---|---|---|
| With RST | 16 KB | 0 | 100 % | 0 (0) | 2 s | 100 % | 0 | 2 s |
| With RST | 16 KB | 0.1 | 100 % | 0 (0) | 5–7 s | 52 % | 0 | 2 s |
| With RST | 16 KB | 0.3 | 98 % | 2 (1) | 9–10 s | 22 % | 0 | 2 s |
| With RST | 32 KB | 0 | 100 % | 0 (0) | 2–3 s | 100 % | 0 | 2 s |
| With RST | 32 KB | 0.1 | 100 % | 0 (0) | 3–4 s | 78 % | 0 | 2 s |
| With RST | 32 KB | 0.3 | 100 % | 0 (0) | 5 s | 45 % | 0 | 2 s |
| No RST | 16 KB | 0 | 100 % | 0 (0) | 2 s | 100 % | 0 | 2 s |
| No RST | 16 KB | 0.1 | 98 % | 1 (0) | 38–41 s | 40 % | 0 | 2 s |
| No RST | 16 KB | 0.3 | 82 % | 7 (0) | 121–138 s | 22 % | 0 | 2 s |
| No RST | 32 KB | 0 | 100 % | 0 (0) | 2 s | 100 % | 0 | 2 s |
| No RST | 32 KB | 0.1 | 88 % | 5 (3) | 9–19 s | 45 % | 0 | 2 s |
| No RST | 32 KB | 0.3 | 85 % | 6 (1) | 24–36 s | 22 % | 0 | 2 s |

**Real card** (Nikon, healthy FAT32, `e4_real.csv`): QuickRevive outputs 116 JPEGs, all OK, in
44 s; PhotoRec outputs 621 JPEGs in 15 s. All 116 QuickRevive photos are among PhotoRec's,
byte for byte. The other 505 were not inspected; most likely they are the previews embedded in
every Nikon photo, which PhotoRec saves as separate files.

## Reading

- **Without fragmentation** (p = 0) both get 100 %. PhotoRec is faster.
- **With fragmentation**, PhotoRec only gets the photos that stayed whole and contiguous
  (22–78 %), and what it outputs is always the right photo. QuickRevive reassembles the pieces
  by content: 98–100 % with RST and 82–98 % without.
- **Mixed photos marked OK: 5 of 720 photos.** All come from contiguous carving, not from
  reassembly. Right after one photo's header came a cluster of another photo from the same
  camera (same tables and size), and Huffman resynchronises: the file decodes completely. Four
  detectors were tried and none separates these cases from real photos:
  1. Looking for a jump in the image at every cluster boundary: real Nikon photos give peaks
     up to 10 times the baseline at their natural edges.
  2. The order of the RST markers: with two similar photos the markers still line up.
  3. How much the largest peak stands out: real photos reach 3.7 and mixes go down to 1.1.
  4. Whether data is left over before the end of the image: Pillow cannot tell.

  It stays as a known limit (article 1, §6). PhotoRec gave no mixes on these cards, but it does
  not reassemble anything that was in pieces either.
