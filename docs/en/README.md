# QuickRevive: documentation

[Español](<../articulos/README.md>) · **English**

How each part works, how it was tested and what did not work.

| # | Article | Topic |
|---|---|---|
| 0 | [State of the art](00_state_of_the_art.md) | 27 similar projects: what they do, what to take, licenses and risks |
| 1 | [Card recovery](01_card_recovery.md) | Sector-by-sector copy, damaged FAT and signature search |
| 2 | [JPEG repair](02_jpeg_repair.md) | Truncated or headerless photos: deducing tables and rescuing what is readable |
| 3 | [MP4/MOV without «moov» and without a reference](03_mp4_without_moov.md) | Deducing the H.264 settings and the audio format from the data itself |
| 4 | [Video and photo enhancement](04_video_and_photo_enhancement.md) | Classic, Real-ESRGAN and RealBasicVSR: quality, time and texture |
| 5 | [Treble for 8 kHz audio](05_audio_bandwidth_extension.md) | Per-frame band replication versus a harmonic exciter |
| 6 | [Application engineering](06_application_engineering.md) | Local web interface, jobs, packaging, antivirus and lessons |
| 7 | [Research agenda with optimization](07_optimization_agenda.md) | Problems as integer programming (Gurobi); E1 (JPEG reassembly) and E3 (segmentation of the `mdat`) done |
| 8 | [Reassembly without markers that tie the pieces together](08_reassembly_without_markers.md) | Pieces that start without a marker, photos without RST (sequential method) and splice verification |

## Format of each article

1. **Abstract** (≤ 200 words) and keywords.
2. **Introduction**: the problem in user terms and in formal terms; contributions.
3. **Related work**: which tools it is compared with (see article 0).
4. **Method**: data model (format, structures), formalization, algorithm (pseudocode
   when it helps), complexity and design decisions.
5. **Implementation**: files and functions in the repository where each piece lives.
6. **Evaluation**: questions, setup, results with measured numbers and how to reproduce them
   (`python -m pytest tests/...` or the indicated script).
7. **Discussion**: failures, lessons, *red flags*, *green flags*, discarded paths and variants.
8. **Threats to validity and limitations**.
9. **Future work**.
10. **References**.

Rules: only what can be checked in the code, in a test or in a described measurement is
claimed; what was not measured is stated as such. No personal data or images: all examples are
synthetic (generated with ffmpeg or in the tests).
