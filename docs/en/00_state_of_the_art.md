# Research: open source projects similar to QuickRevive

[Español](<../articulos/_investigacion_estado_del_arte.md>) · **English**

Date: 2026-12-03. Star counts, language, license and last activity (`pushed_at`) taken from the public GitHub API (`api.github.com/repos/...`, unauthenticated) where possible. Other data comes from READMEs or official pages. No code from any repository was downloaded or executed, and no user data was sent.

How to read the licenses if we wanted to **copy code** into QuickRevive:
- **MIT, BSD or Apache-2.0**: code can be copied, keeping the copyright notice.
- **GPL-2.0 or GPL-3.0**: if code is copied, all of QuickRevive would have to be released as GPL. Calling a separate executable is usually acceptable, but it must be distributed with its license.
- **AGPL-3.0**: same as GPL, and it also applies if offered over a network. Better not to copy code.
- **Reading the code to understand the technique and reimplementing it from scratch** does not copy code, so there is no problem with any of these licenses.

---

## 0. Starting point: davichos2/API-ReescaladoMejora

- **URL:** https://github.com/davichos2/API-ReescaladoMejora
- **Data:** 0 stars, Python, no declared license, last push 2025-11-24.
- **What it does:** a thesis prototype. It is a FastAPI API that receives a video and returns an enhanced one: upscaling with Real-ESRGAN (for example, from 720p to 1080p), noise reduction and automatic contrast adjustment. It uses PyTorch, OpenCV and FFmpeg.
- **What can be seen in the repository:** `main.py`, `models.py`, `utils.py`, a `RealESRGAN/` folder, test scripts (`Comparativa-Pruebas.py`, `ParametrosCompresion-Pruebas.py`, `test_compression.py`), an `op.ipynb` notebook and sample extracted frames.
- **Ideas to steal:**
  1. **Comparative test bench** (`Comparativa-Pruebas.py`, `ParametrosCompresion-Pruebas.py`): a script that runs QuickRevive over a fixed set of damaged videos and photos and computes metrics (PSNR/SSIM against the original, or no-reference NIQE/BRISQUE), plus size and time. It ensures every change is measured rather than judged "by eye".
  2. **Sweep of output compression parameters** (CRF and preset against quality and size) to automatically choose the CRF of the final enhanced video. Today the x4 upscale can inflate the file a lot.
  3. **Separate the engine (API) from the interface.** Exposing QuickRevive's engine as a module or CLI makes automated testing and batch processing easier. No network: CLI or local process only.
- **Red flags:** no license, so legally nothing can be copied. It is a PyTorch prototype, which is heavy compared to our ONNX/DirectML. No activity since 2025-11.

---

## 1. Disk recovery and imaging

### 1.1 GNU ddrescue
- **URL:** https://www.gnu.org/software/ddrescue/ (not on GitHub)
- **Data:** C++, GPL-3.0+, version 1.30 from January 1, 2026 (according to the manual). Active.
- **What it does:** rescue copying of disks with a resumable mapfile. Phases: **copying** (up to 4 passes in large blocks; the first 2 alternate direction and skip areas with errors or slow reads), **trimming** (rereads sector by sector the edges of failed blocks), **sweeping**, **scraping** (sector by sector whatever is missing) and **retrying** (`-r N`). Mapfile states: `?` non-tried, `*` non-trimmed, `/` non-scraped, `-` bad, `+` finished.
- **Ideas to steal:**
  1. **Exponential skip** (`-K`): after an error or a slow read, it skips a distance that doubles on each failure, up to 1 % of the disk, and resets to the initial value when it finds good data. If QuickRevive skips a fixed amount, this is a direct improvement on SD cards with large damaged areas.
  2. **Slow-read threshold** (`--min-read-rate`): a dying SD card usually becomes slow before failing. Treating "slow" the same as "error" in the first pass avoids stressing the bad area and gets the easy parts out first.
  3. **Domain mapfile** (`--domain-mapfile`) and **fill mode**: rescue only the useful areas first (FAT, directories and clusters of the files the user selected) and the rest afterward. Fill mode fills bad sectors in the image with a recognizable pattern (for example, "BAD SECTOR") so that carving and repair know which bytes are fake. It is very useful for repairing JPEG and AVI, because it allows reconstructing around the gap instead of decoding garbage.
  4. **ddrescuelog**: combine mapfiles with AND/OR from several attempts or different readers (two SD readers). It works as a "merge attempts" mode.
- **Red flags:** GPL-3.0. Reimplementing the algorithm is trivial and well documented, so there is no need to copy code.

### 1.2 TestDisk / PhotoRec (cgsecurity)
- **URL:** https://github.com/cgsecurity/testdisk · https://www.cgsecurity.org/wiki/PhotoRec
- **Data:** 2,712 stars, C, GPL-2.0 (or later), last push 2026-11-15. Very active.
- **What it does:** TestDisk repairs partition tables and boot sectors. PhotoRec carves more than 480 extensions (about 300 families) ignoring the file system.
- **Key techniques:**
  - It gets the **block or cluster size** from the FAT/NTFS boot sector or the ext superblock. If those are damaged, it **deduces it from the positions of the first ~10 files found** (the greatest common divisor of their offsets) and from then on searches for signatures only at cluster starts. This is faster and gives fewer false positives.
  - If a new signature appears while it is saving a file, it closes the current one (checking its consistency) and starts the new one.
  - **Second pass:** when a file is finished, it checks earlier blocks for signatures that were skipped for being too small.
  - If the header declares the size (for example, the RIFF field of AVI or the sum of MP4 atoms), it truncates to that size. If the recovered file is smaller than declared, it discards it (unless "keep corrupted files" is set).
- **Ideas to steal:**
  1. **Cluster size inference by greatest common divisor** when the FAT/exFAT boot sector is damaged, to search for signatures only at cluster boundaries.
  2. **Per-format validators (`file_check`)**: each format has a function that decides where the file really ends. In JPEG, decode up to the first error and cut there. In MP4, walk the atoms. Also, "keep corrupted files" as a visible option.
  3. **Already-used blocks**: mark which clusters already belong to a valid file (via FAT or carving) so they are not reused. This is the basis for fragment reassignment (see Gurobi below).
  4. **UX**: choose file families to recover (photo/video only) to reduce false positives and time, and separate "free space" from "whole disk".
- **Red flags:** GPL-2.0, do not copy code. Reading the technique is fine.

### 1.3 foremost
- **URL:** https://github.com/korczis/foremost (mirror; the original is from the U.S. Air Force)
- **Data:** 383 stars, C, no license declared on GitHub (the original is considered public domain as a work of the U.S. government; verify). Last push 2023-05-26. Practically abandoned.
- **What it does:** header-and-footer carving, plus "built-in" extractors that read the format's internal structures.
- **Ideas to steal:**
  1. **User-editable signature configuration file** with extension, case sensitivity, maximum size, header, optional footer, `?` wildcard and `FORWARD`/`REVERSE`/`NEXT` modes (for example, `NEXT` for formats without a footer: it cuts at the next header). In QuickRevive it would let an advanced user add their camera's format without recompiling.
  2. **audit.txt**: a log per recovered file with offset, size and method. Useful for support and for "explainability" in the interface.
- **Red flags:** abandoned.

### 1.4 Scalpel
- **URL:** https://github.com/sleuthkit/scalpel
- **Data:** 694 stars, Shell/C, Apache-2.0 since 2013 (the repository does not declare it in the API, but it includes `LICENSE-2.0.txt`). Last push 2024-03-27. The README itself says it is "not actively maintained".
- **What it does:** fast header-and-footer carving (fixed strings or regular expressions), with minimum sizes, multithreading, asynchronous I/O and a GPU version.
- **Ideas to steal:**
  1. **Overlap I/O and search**: one thread reads large blocks from the disk or image while another searches for signatures, with a double buffer. In Python this can be done with a reader thread plus `mmap` and vectorized signature search (with `bytes.find` or numpy over a multi-signature pattern).
  2. **Preview carving**: first only index ("there is a ~3 MB JPEG at offset X") and show thumbnails to the user, and later extract only what they choose. Saves disk and time.
  3. **Minimum size per format** to discard false positives (for example, JPEGs under 2 KB that are not thumbnails).
- **Red flags:** unmaintained. The Apache-2.0 license allows copying.

### 1.5 parsingdata/jpeg-fragments (deterministic JPEG fragmentation point detection)
- **URL:** https://github.com/parsingdata/jpeg-fragments
- **Data:** 5 stars, Java, Apache-2.0, last push 2024-03-25.
- **Paper:** van der Meer, van den Bos, Jonker and Dassen, "Problem solved: A reliable, deterministic method for JPEG fragmentation point detection", FSI: Digital Investigation 48 (2024), DFRWS EU 2024, Best Paper Award. DOI 10.1016/j.fsidi.2023.301687.
- **What it does:** validates JPEG data by **Huffman table lookup errors** and by syntax rules (out-of-range coefficients, out-of-sequence RST markers, etc.) to detect exactly the **byte at which the correct fragment ends**. It comes with more than 4,000 test files covering baseline, progressive, grayscale, subsampling and RST.
- **Ideas to steal:**
  1. **Strict byte-by-byte JPEG validator** to decide where the file breaks, instead of decoding with Pillow and checking whether it "looks fine". It is the piece that fragment reassignment needs.
  2. **Its test set** as inspiration for ours: JPEG variants (progressive, RST, 4:2:0 versus 4:4:4) that header repair must support.
  3. **RST markers as resynchronization points**: if a camera JPEG uses restart intervals, after a gap decoding can resume at the next `FFD0–FFD7` and only the affected strip is lost.
- **Red flags:** Java (reference only). Apache-2.0, so porting is legal. Few stars, but strong academic backing.

### 1.6 Pal and Memon line of research (fragment reassembly as a graph)
- **Not a repository**; these are papers and patents (Memon and Pal, IEEE TIP 2006; Pal, Sencar and Memon, DFRWS 2008, "Detecting file fragmentation point using sequential hypothesis testing"; Sencar and Memon, DFRWS 2009, "Identification and recovery of JPEG files with missing fragments"). Added to this is Garfinkel's **bifragment gap carving** (DFRWS 2007).
- **Ideas:**
  - Reassembly is finding **k vertex-disjoint paths** (one per header) in a complete graph with weights measuring "how well fragment j fits after i". The "greedy unique path" and "parallel unique path" variants are heuristics.
  - **Bifragment gap carving**: if a file has a header and footer but does not validate, try all gaps `(start, length)` between them until it validates. On SD cards this is the typical case: a file split in two by an occupied cluster.
  - Sencar and Memon: a fragment **without a header** can be associated with a candidate header by testing which Huffman tables decode it without errors. QuickRevive already deduces DQT/DHT, so this extends it to "which of the N photos on this card does this piece belong to?".
- **Red flags:** some patents (US7941464, US7895237, US7756899) cover variants of reassembly. They have probably already expired or are about to (they were filed around 2006–2008), but this should be verified before commercializing.

### 1.7 dvrescue (mipops)
- **URL:** https://github.com/mipops/dvrescue
- **Data:** 142 stars, C++, BSD-3-Clause, last push 2026-11-30. Very active.
- **What it does:** DV tape migration for archivists.
- **Ideas to steal:**
  1. **dvmerge**: with **several captures or reads** of the same damaged material, it picks for each frame the version with the fewest errors. Applied to QuickRevive: if the user reads the SD card twice (or with two readers), or if there are two copies of the same video (carving plus FAT), merge frame by frame or sector by sector keeping the best.
  2. **Per-frame error report with visualization**: a color map of which frames or regions are damaged. In QuickRevive's interface this would be a "damage timeline" of the repaired video, which we do not have today.
  3. **XML schema (XSD) for the report**: a structured, verifiable repair report.
- **Red flags:** none (BSD).

---

## 2. Video repair (MP4/MOV without moov, H.264)

### 2.1 untrunc (anthwlock), improved version
- **URL:** https://github.com/anthwlock/untrunc
- **Data:** 3,572 stars, C++, GPL-2.0, last push 2026-12-02. Very active.
- **What it does:** restores truncated MP4/MOV files using a **healthy reference video** from the same camera. It uses libav/FFmpeg decoders to check whether a packet starting at a given offset is valid and thereby predict sample boundaries inside the `mdat`.
- **Improvements over ponchio** (according to the README): more than 10 times faster, low memory use, files larger than 2 GB, handles invalid atom lengths, **can skip unknown bytes**, can **stretch or shrink the video to match the audio duration**, supports fixed-width tracks (twos/sowt PCM), GoPro and Sony XAVC, and **recovers Canon HEVC using the embedded `repi` indices**. It has an optional GUI with libui in the Windows builds.
- **Ideas to steal:**
  1. **Skip unknown bytes**: when no codec recognizes the next block, advance in steps and continue instead of aborting. This is key for cards with foreign clusters in the middle of the `mdat` (fragmentation).
  2. **Stretch the video to match the audio**: if frames are lost, recompute `stts` so that the video duration matches the audio duration and there is no desync.
  3. **Manufacturer-embedded sample indices** (Canon `repi`, and there are similar structures in GoPro and DJI): if present, use them before the heuristic. A table of "manufacturer signatures" is worthwhile, with detection via `ftyp` and `udta`.
  4. **Analysis mode** (untrunc's help includes options to analyze or dump the structure of the reference file): show the user what was learned from the reference (codecs, typical sample sizes, audio/video interleaving pattern).
- **Red flags:** GPL-2.0, do not copy code. The README warns of undefined behavior with FFmpeg later than 9.1, due to changes in the internal `FFCodec` structure. They depend on FFmpeg internal structures, which we do not want.

### 2.2 untrunc (ponchio), original
- **URL:** https://github.com/ponchio/untrunc
- **Data:** 1,960 stars, C++, GPL-2.0, last push 2024-05-23. Not very active.
- **What it does:** same as the previous one: it needs "another video that is not broken" and supports mp4, m4v, mov and 3gp.
- **Ideas to steal:** already covered by anthwlock's fork. Useful as a simpler reference of the algorithm.
- **Red flags:** GPL-2.0, low maintenance.

### 2.3 mp4fixer (bookkojot)
- **URL:** https://github.com/bookkojot/mp4fixer (and the fork luxora/mp4fixer, 0 stars, last push 2019)
- **Data:** 426 stars, Perl plus C, GPL-3.0, last push 2022-11-16.
- **What it does:** recovers mp4, mov and 3gp with H.264 from a 10 to 20 second reference clip from the same device. It dumps the reference's NALs to `*-nals.txt` and **learns statistics** (`*-nals-stat.txt`: NAL types and sizes). It splits the video into `.h264` and the rest into `*-out-audio.raw`. For AAC it uses `aacfixer` (with faad2) and **brute force** on the audio blocks. If the audio was PCM or MP3, renaming or converting is enough.
- **Ideas to steal:**
  1. **Statistical NAL model**: distribution of sizes and of the sequence of types (for example, IDR every N, P in between) learned from the file itself or from the reference, to score candidate segmentations. This decides what is video and what is audio in ambiguous areas.
  2. **"Whatever is not video is audio"**: after segmenting the NALs, everything left between them is treated as audio blocks, and then the start of each AAC frame is searched for. QuickRevive already deduces channels and sample rate; this idea gives it a natural candidate for the boundaries.
  3. **Raw intermediate outputs** (`.h264`, `.aac`, `.wav`) in addition to the final MP4: when remuxing fails, the user can still take something away.
- **Red flags:** GPL-3.0, Perl, no activity since 2022.

### 2.4 djifix (Live Networks / live555)
- **URL:** https://djifix.live555.com/ (code: `djifix.c`; not on GitHub)
- **Data:** C, **GPL-3.0 or later**, version 2026-11-10. Active.
- **What it does:** repairs corrupt DJI drone videos **without a reference**. It contains **tables of SPS/PPS (and VPS for H.265) embedded per model, resolution and fps** (for example, `SPS_1080p30_default`). It asks the user for the format in a menu, prepends the appropriate SPS/PPS, walks the `mdat` reading 4-byte NAL lengths, converts them to Annex B start codes (`00 00 00 01`) and, if a length is absurd, **resynchronizes by searching byte by byte for a plausible pattern**. It writes a raw `.h264` that is then remuxed with ffmpeg.
- **Ideas to steal:**
  1. **Library of "known parameters per camera"**: in addition to deducing SPS/PPS from the frames (which QuickRevive already does), keep a catalog of real SPS/PPS from common cameras (GoPro, DJI, Android and iPhone phones, dashcams) to test against the catalog first and deduce only if nothing fits. Each successfully repaired video (or each healthy reference) can **add its SPS/PPS to the local catalog**, without network access.
  2. **Ask the user only when there is ambiguity**: a menu like "what resolution and fps did you record at?" when deduction leaves 2 or 3 candidates. It is a simple and effective UX.
  3. **Resynchronization after an invalid NAL length**: search for the next plausible length prefix (high bytes at 0 and a valid NAL type in byte 5).
- **Red flags:** GPL-3.0. The SPS/PPS themselves are camera data, not code; extracting them from our own test videos has no licensing problem.

### 2.5 haiyanglx/mp4-recovery-untrack-with-no-moov
- **URL:** https://github.com/haiyanglx/mp4-recovery-untrack-with-no-moov
- **Data:** 13 stars, C++, no license, last push 2018-05-29. Abandoned.
- **What it does:** an Android port of untrunc that removes the libav dependency. It copies the basic configuration from a reference MP4 and gets the rest from the stream itself.
- **Idea to steal:** it shows that **libav can be dispensed with to segment H.264** (custom NAL parsing), which is what suits pure Python with ffmpeg as an external executable.
- **Red flags:** no license and abandoned.

### 2.6 recover_mp4 (Dmitry Vasilyev), non-open-source reference
- **URL:** https://www.videohelp.com/software/recover-mp4-to-h264
- **Data:** closed-source freeware (not on GitHub; the version could not be verified because the page has an anti-bot check).
- **What it does:** analyzes a reference file and extracts `.h264`/`.hevc` and the audio separately for remuxing with `ffmpeg -bsf:a aac_adtstoasc -c copy`. According to third-party guides, it has an option (`--nohdr`) that tries to **extract SPS/PPS from the stream itself** without a reference.
- **Idea to steal:** the **two-step flow** (extract elementary streams and remux with ffmpeg) as a robust fallback route. The UX of "analyze the reference first and save the profile, then apply it to N files" works for batch-repairing all the videos from the same card.
- **Red flags:** closed; conceptual reference only.

---

## 3. JPEG repair

### 3.1 KeeeX/jpegfix
- **URL:** https://github.com/KeeeX/jpegfix
- **Data:** 16 stars, TypeScript, MIT, last push 2023-11-15.
- **What it does:** looks for the essential JPEG blocks and assembles a viable output. It handles a missing start and a missing end, and discards EXIF/JFIF and other fields. **It first locates the embedded thumbnail in order to exclude that area when searching for the main scan** and, if the main one cannot be recovered, **it returns the thumbnail**.
- **Ideas to steal:**
  1. **Exclude the EXIF thumbnail when searching for the main scan.** It is a typical mistake: the thumbnail's `FFD8…FFD9` fools carving and repair.
  2. **Thumbnail as fallback**: if the main photo is unrecoverable, offer the thumbnail (usually 160×120) and, optionally, **upscale it with Real-ESRGAN x4**. It goes from "nothing" to "something" with what QuickRevive already has.
- **Red flags:** MIT, can be copied. Few stars, no activity since 2023.

### 3.2 albmac/JPEGVisualRepairTool (JVRT)
- **URL:** https://github.com/albmac/JPEGVisualRepairTool
- **Data:** 36 stars, HTML/JS (a single HTML document with no dependencies), GPL-3.0, last push 2025-09-10.
- **What it does:** **manual MCU-level** repair: delete, insert, copy and paste MCUs, change the DC level of each MCU, automatic color correction ("Fix colors") and block shifting with s+arrows to see how many MCUs are extra or missing.
- **Ideas to steal:**
  1. **Automatic DC offset correction** after a bit error. After a gap, the DC values (which are coded as differences) are offset and the rest of the image comes out with a different color or brightness. The per-component DC offset that minimizes the discontinuity with the strip above can be estimated and applied.
  2. **Horizontal realignment**: if k MCUs were lost or are extra, the rest of the image is "shifted". Find the k that minimizes the vertical difference between MCU rows (a cheap 1D problem).
  3. **Advanced manual mode** in QuickRevive: after automatic repair, let the user mark "garbage starts here" and decide whether to crop or shift.
- **Red flags:** GPL-3.0, do not copy; reimplement the idea.

### 3.3 geomaster/jaypack
- **URL:** https://github.com/geomaster/jaypack
- **Data:** 11 stars, C, MIT, last push 2014-10-27. Abandoned.
- **What it does:** rescues JPEGs from heavily corrupted file systems.
- **Idea to steal:** little beyond the above; mentioned for completeness.

---

## 4. Image and video enhancement with AI

### 4.1 Real-ESRGAN (xinntao)
- **URL:** https://github.com/xinntao/Real-ESRGAN · portable version: https://github.com/xinntao/Real-ESRGAN-ncnn-vulkan
- **Data:** 37,877 stars, Python, **BSD-3-Clause**, last push 2024-08-06 (stable, not very active). The ncnn-vulkan version has 2,323 stars, C, license not identified in the API (it is MIT in the repository; verify) and last push 2024-05.
- **What it does:** practical super-resolution for real-world images. Models: `RealESRGAN_x4plus` (general), `RealESRGAN_x4plus_anime_6B`, `RealESRGAN_x2plus`, `realesr-animevideov3` (animation video, lightweight) and **`realesr-general-x4v3`** (small and general, with **`-dn` = denoise strength**). Options: `--tile`, `--tile_pad`, `--pre_pad`, `--outscale` (arbitrary scale with subsequent resizing), `--fp32` (fp16 by default) and `--face_enhance` (GFPGAN). Supports alpha, grayscale and 16 bits.
- **Ideas to steal:**
  1. **`realesr-general-x4v3` with denoise control (`-dn`)**: this model interpolates the weights of two variants (with and without denoise) so the user can control with a slider how much it smooths. With ONNX both variants can be exported, blended at load time (`w = dn·w1 + (1−dn)·w2`) and run on DirectML. It is much lighter than x4plus and addresses the typical complaint that "the AI leaves a waxy face".
  2. **Arbitrary `--outscale`**: many SD videos are 640×480; x4 gives 2560×1920, which is excessive. Infer at x4 and downscale with Lanczos to 1080p, or use the x2 model directly.
  3. **Alpha channel and 16 bits**: process alpha separately (classic upscaling) so as not to break PNGs with transparency in the "convert and enhance" part.
  4. **Tiles with `pre_pad` and reflection padding** to avoid seams at the joins (if QuickRevive already uses tiles, check that there is overlap and blending).
- **Red flags:** BSD, no problem. `face_enhance` (GFPGAN) adds another network and has mixed weight licenses.

### 4.2 RealBasicVSR (ckkelvinchan) and MMagic (open-mmlab)
- **URL:** https://github.com/ckkelvinchan/RealBasicVSR · https://github.com/open-mmlab/mmagic
- **Data:** RealBasicVSR has 1,130 stars, Python, Apache-2.0, last push 2023-06-05 (unmaintained). MMagic has 7,486 stars, Apache-2.0, last push 2024-08-06 (not very active).
- **What it does:** real-world video super-resolution. Two-stage training (first without perceptual and adversarial losses, then with them). Inference with `--max-seq-len` to limit memory per block of frames.
- **Ideas to steal:**
  1. **Pre-cleaning module (according to the paper "Investigating Tradeoffs in Real-World VSR")**: before propagating information between frames, it cleans each frame **iteratively until the change drops below a threshold**, so that artifacts are not amplified during propagation. For QuickRevive: with repaired videos (frames with damaged blocks), applying our classic cleanup first (hqdn3d or deblock) and then RealBasicVSR reduces artifact propagation.
  2. **`max_seq_len` as a VRAM control**: process in windows of N frames with overlap and discard the edges of each window. If QuickRevive processes in fixed batches, the overlap avoids quality "jumps" between windows.
  3. **Choose the window based on available VRAM** (with DirectML the adapter's memory can be queried via DXGI).
- **Red flags:** depends on mmcv/mmedit, which are heavy and difficult on Windows. We already use ONNX, good. Both projects are practically abandoned.

### 4.3 Video2X (k4yt3x)
- **URL:** https://github.com/k4yt3x/video2x
- **Data:** 22,983 stars, C++, **AGPL-3.0**, last push 2026-03-07.
- **What it does:** super-resolution and **frame interpolation** framework for video. v6 is a C/C++ rewrite with a pipeline that, according to the README, **needs no extra disk space** (frames are not written as intermediate files). Processors: Real-ESRGAN, Real-CUGAN and RIFE (via ncnn and Vulkan), and Anime4K v4 or MPV GLSL shaders. Multilingual Qt6 GUI. Requires AVX2 and Vulkan.
- **Ideas to steal:**
  1. **Streaming processing with no frames on disk**: an `ffmpeg -f rawvideo` pipeline to stdout, ONNX inference and `ffmpeg -f rawvideo` from stdin to encode. If QuickRevive extracts PNGs to disk, this saves gigabytes and time.
  2. **Frame interpolation (RIFE)**: videos from old cameras and phones on SD cards are often 15 fps. RIFE has lightweight ONNX exports (for example, from version 4.x on) and it **can also fill in frames lost during repair**: if untrunc or our AVI repair leaves gaps of 1 or 2 frames, they are interpolated instead of duplicated.
  3. **"Light AI" shaders (Anime4K/GLSL)** as a middle ground between classic and Real-ESRGAN for machines without a decent GPU.
- **Red flags:** **AGPL-3.0**, do not copy anything. Requires Vulkan (we use DirectML).

### 4.4 chaiNNer and spandrel (chaiNNer-org)
- **URL:** https://github.com/chaiNNer-org/chaiNNer · https://github.com/chaiNNer-org/spandrel
- **Data:** chaiNNer has 6,214 stars, Python, **GPL-3.0**, last push 2026-11-13. spandrel has 319 stars, **MIT**, last push 2026-04-12.
- **What it does:** chaiNNer is a node GUI for chaining image processing (PyTorch, NCNN, ONNX and TensorRT; batch image loading and video). spandrel **automatically detects the architecture and hyperparameters** from a `.pth` or `.safetensors` (about 52 architectures: super-resolution, face restoration, inpainting, denoise, **DeJPEG**, colorization, low-light). It separates the architectures with permissive licenses (`spandrel`) from the non-commercial ones (`spandrel_extra_arches`).
- **Ideas to steal:**
  1. **DeJPEG or compression-artifact-removal models** (for example, FBCNN or SCUNet in spandrel's list) as a step before upscaling: photos repaired from SD cards are often low-quality or blocky JPEGs. They are exported to ONNX and run on DirectML.
  2. **"Bring your own model" (ONNX) with scale detection**: with a test pass on a 64×64 tensor, the output scale and channels of any ONNX the user drops in can be deduced, just as spandrel does with the state_dict.
  3. **Separate the models by license** in the interface and in the installer (as spandrel and `spandrel_extra_arches` do), so as not to unknowingly distribute non-commercial weights.
  4. **Saveable chains or recipes**: a simple version of the nodes, with recipes such as "Damaged SD photo: DeJPEG → Real-ESRGAN x2 → CAS".
- **Red flags:** chaiNNer is GPL-3.0 (do not copy). spandrel is MIT, but each architecture keeps its original license.

### 4.5 Upscayl
- **URL:** https://github.com/upscayl/upscayl · backend: https://github.com/upscayl/upscayl-ncnn
- **Data:** 53,626 stars, TypeScript/Electron, **AGPL-3.0**, last push 2026-12-02. upscayl-ncnn has 482 stars, C, AGPL-3.0.
- **What it does:** desktop AI image upscaler (Real-ESRGAN via ncnn and Vulkan), with community models (HFA2k "High Fidelity", Remacri, UltraSharp) and custom models. It does batches: if a model does not support an action, it first upscales everything and then post-processes (compression and scale).
- **Ideas to steal:**
  1. **"One-button" UX**: choose a folder, choose a model with a sample thumbnail per model, and process. It is the standard users expect; QuickRevive should show a **before/after preview with a slider** on a 256×256 crop before launching the batch.
  2. **Visible GPU selector** (very relevant with DirectML on laptops with an iGPU and a dGPU).
  3. **Catalog of alternative models** (UltraSharp, Remacri): they usually give more natural results on photos than `x4plus`. The license of each model must be checked; several are CC BY-NC-SA.
- **Red flags:** **AGPL-3.0** (do not copy). Several community models are non-commercial.

### 4.6 Real-CUGAN (bilibili/ailab and nihui/realcugan-ncnn-vulkan)
- **Data:** bilibili/ailab has 5,881 stars, Python, no license declared in the API, last push 2023-08. nihui/realcugan-ncnn-vulkan has 929 stars, C, MIT, last push 2023-03.
- **Idea to steal:** **discrete denoise levels** (no-denoise, conservative, denoise1x to 3x) as a simple option for the user. It is designed mainly for anime and its value for SD photos is limited.
- **Red flags:** the main repository has no clear license.

---

## 5. Audio bandwidth extension

### 5.1 AP-BWE (yxlu-0102)
- **URL:** https://github.com/yxlu-0102/AP-BWE
- **Data:** 210 stars, Python, **MIT** (the weights are also MIT, according to `weights_LICENSE.txt`), last push 2025-04-15.
- **What it does:** **speech** bandwidth extension with a fully convolutional GAN that **predicts the amplitude and phase spectra in parallel**, with two interacting streams. It covers 2k/4k/8k → 16 kHz and 8k/12k/16k/24k → 48 kHz. According to the paper, at 48 kHz it is **292 times faster than real time on an RTX 4090 and 18 times on CPU**.
- **Ideas to steal:**
  1. **It is the ideal candidate to replace or complement our SBR-like replication** in videos with 8 kHz audio (old cameras, dashcams and phones with AMR or low-bitrate AAC): it is lightweight, fast even on CPU, MIT, and easy to export to ONNX (only convolutions and STFT; the STFT and iSTFT can be done outside the model with numpy).
  2. **Predict the phase explicitly** instead of copying it, which is exactly the weakness of band replication: it sounds metallic because the replicated phase is not coherent.
  3. **Keep the original low band** and use the network only for the high band (crossfade at the cutoff frequency). This guarantees that what was already fine is not degraded.
- **Red flags:** speech only; it may sound odd with music. The weights are on Google Drive: they must be downloaded once at packaging time, never at runtime.

### 5.2 AudioSR (haoheliu)
- **URL:** https://github.com/haoheliu/versatile_audio_super_resolution
- **Data:** 2,010 stars, Python, MIT, last push 2025-08-27.
- **What it does:** "any rate to 48 kHz" audio super-resolution for **music, speech and ambient sound**, with `basic` and `speech` models. It is diffusion (DDIM sampling, 50 steps by default, `guidance_scale`).
- **Limitations (from the README):** it fails with cutoff patterns different from those in training (for example, MP3's spectral gaps) and with strong noise or reverberation. It recommends applying a **low-pass filter beforehand**.
- **Ideas to steal:**
  1. **Low-pass beforehand at the real cutoff frequency** (detected in the spectrogram) before any bandwidth extension, including our SBR. A "clean" cutoff generalizes better than one with codec artifacts.
  2. **Automatic detection of the real cutoff frequency** (where the energy drops in the averaged spectrogram) instead of assuming half the sampling rate. A 44.1 kHz AAC at low bitrate may cut at 11 kHz.
- **Red flags:** a **heavy and slow** diffusion model (it needs a GPU with plenty of VRAM and takes a long time per minute of audio), so it is not practical for our "fast and local" goal. Better as inspiration than as a dependency.

### 5.3 NU-Wave and NU-Wave 2 (maum-ai, formerly mindslab-ai)
- **URL:** https://github.com/maum-ai/nuwave · https://github.com/maum-ai/nuwave2
- **Data:** NU-Wave has 283 stars, Python, BSD-3-Clause, last push 2022-07-22. NU-Wave 2 has 316 stars, BSD-3-Clause, last push 2023-09-16. Both abandoned.
- **What it does:** diffusion-based audio upsampling (based on DiffWave and WaveGrad), trained on VCTK (speech only). NU-Wave 2 is a "general" model for several input rates (from 3.2 to 16 kHz → 16 kHz).
- **Idea to steal:** **conditioning on the input band** (NU-Wave 2): a single model serves any input cutoff frequency, instead of one model per combination. If we ever train our own model, it is the right design.
- **Red flags:** diffusion (slow), speech only, abandoned.

---

## 6. Summary table

| Project | Stars | Language | License | Last activity | Area | Copy code? |
|---|---|---|---|---|---|---|
| davichos2/API-ReescaladoMejora | 0 | Python | none | 2025-11 | Video enhancement | No (no license) |
| GNU ddrescue | — | C++ | GPL-3.0+ | v1.30, 2026-01 | Rescue copying | No (reimplement) |
| cgsecurity/testdisk (PhotoRec) | 2,712 | C | GPL-2.0+ | 2026-11 | Carving | No |
| korczis/foremost | 383 | C | public domain (verify) | 2023-05 | Carving | Yes (verify) |
| sleuthkit/scalpel | 694 | C/Shell | Apache-2.0 | 2024-03 (unmaintained) | Carving | Yes |
| parsingdata/jpeg-fragments | 5 | Java | Apache-2.0 | 2024-03 | JPEG fragmentation | Yes |
| mipops/dvrescue | 142 | C++ | BSD-3 | 2026-11 | Merging reads | Yes |
| anthwlock/untrunc | 3,572 | C++ | GPL-2.0 | 2026-12 | MP4 without moov | No |
| ponchio/untrunc | 1,960 | C++ | GPL-2.0 | 2024-05 | MP4 without moov | No |
| bookkojot/mp4fixer | 426 | Perl/C | GPL-3.0 | 2022-11 | MP4 H.264 and AAC | No |
| djifix (live555) | — | C | GPL-3.0+ | 2026-11 | DJI H.264/H.265 without reference | No (the SPS data yes) |
| haiyanglx/mp4-recovery… | 13 | C++ | none | 2018-05 | MP4 without moov | No |
| recover_mp4 | — | (closed) | freeware | ? | MP4 without moov | No |
| KeeeX/jpegfix | 16 | TypeScript | MIT | 2023-11 | JPEG | Yes |
| albmac/JPEGVisualRepairTool | 36 | HTML/JS | GPL-3.0 | 2025-09 | Manual JPEG MCU | No |
| geomaster/jaypack | 11 | C | MIT | 2014-10 | JPEG | Yes |
| xinntao/Real-ESRGAN | 37,877 | Python | BSD-3 | 2024-08 | Image super-resolution | Yes |
| ckkelvinchan/RealBasicVSR | 1,130 | Python | Apache-2.0 | 2023-06 | Video super-resolution | Yes |
| open-mmlab/mmagic | 7,486 | Python | Apache-2.0 | 2024-08 | Toolbox | Yes |
| k4yt3x/video2x | 22,983 | C++ | **AGPL-3.0** | 2026-03 | Video super-resolution and interpolation | **No** |
| chaiNNer-org/chaiNNer | 6,214 | Python | GPL-3.0 | 2026-11 | Node GUI | No |
| chaiNNer-org/spandrel | 319 | Python | MIT (each architecture with its own) | 2026-04 | Model loading | Yes (carefully) |
| upscayl/upscayl | 53,626 | TypeScript | **AGPL-3.0** | 2026-12 | Image super-resolution | **No** |
| nihui/realcugan-ncnn-vulkan | 929 | C | MIT | 2023-03 | Anime super-resolution | Yes |
| yxlu-0102/AP-BWE | 210 | Python | MIT (MIT weights) | 2025-04 | Speech bandwidth extension | **Yes, recommended** |
| haoheliu/AudioSR | 2,010 | Python | MIT | 2025-08 | Audio super-resolution (diffusion) | Yes, but heavy |
| maum-ai/nuwave and nuwave2 | 283 / 316 | Python | BSD-3 | 2022 / 2023 | Bandwidth extension (diffusion) | Yes, but abandoned |

---

## 7. The 10 best ideas for QuickRevive (in priority order)

| # | Idea | Why | Difficulty | Source |
|---|---|---|---|---|
| 1 | **Strict JPEG validator with exact fragmentation point detection** (Huffman lookup errors, invalid coefficients, out-of-order RST) plus **bifragment gap carving** (try gaps between header and footer until it validates). | On SD cards, JPEGs split by a foreign cluster are the most common failure after deletion. Today we crop or repair, but we do not "jump" the gap. It is the basis of ideas 2 and 8. | Medium. The Huffman decoder already exists in header repair; what is missing is the "validate without rendering" mode and the cluster-aligned gap loop. | jpeg-fragments, Garfinkel, PhotoRec |
| 2 | **Global fragment reassignment** (which orphan clusters go to which header and in what order), solved with Gurobi (see section 8). | It moves from recovering "half-gray" photos to complete photos on fragmented cards (heavily used FAT32, or deletion and rewriting). It is the differentiator versus PhotoRec. | High. It requires the fit metric between fragments (idea 1 plus pixel continuity at the edge) and the optimization model. | Pal and Memon, Sencar and Memon |
| 3 | **Fill mode, exponential skip and slowness threshold in sector-by-sector copying**, plus merging mapfiles from several reads. | It is cheap and improves the rescue rate on dying cards. The fill pattern lets repair know exactly which bytes are fake. | Low. Only the current reader's logic needs adjusting. | ddrescue, dvrescue |
| 4 | **EXIF thumbnail: exclude it when searching for the main scan and use it as a fallback** (plus an optional x4 upscale with Real-ESRGAN). | It turns unrecoverable photos into "something visible". The average user values this a lot. | Low. | jpegfix |
| 5 | **Automatic DC offset correction and MCU realignment** after a gap in the JPEG. | Today, after damage, the rest of the photo often comes out with a different color or "shifted". Fixing it improves perceived quality very noticeably. | Medium. Coefficients must be manipulated in the DCT domain (re-entropy coding); realignment is a 1D search. | JVRT |
| 6 | **Local catalog of SPS/PPS (and VPS) per camera**, fed automatically with each reference or healthy video, plus a disambiguation menu when deduction leaves 2 or 3 candidates. | It makes reference-free repair faster and more reliable. Moreover, each of the user's cards contains healthy videos from the same camera that carving itself can use as an automatic reference, without asking for one. | Low to medium. | djifix, untrunc |
| 7 | **Skip unknown bytes and stretch the video to match the audio** in MP4 repair, plus a **statistical NAL model** (sizes and type sequence) to score segmentations. | It greatly improves the result in an `mdat` with foreign clusters and avoids audio/video desync. | Medium. | untrunc (anthwlock), mp4fixer |
| 8 | **AP-BWE in ONNX/DirectML** as a speech "AI bandwidth extension", with automatic detection of the real cutoff frequency, prior low-pass and preservation of the original low band. | It clearly improves on the SBR replication for speech. MIT, lightweight and fast on CPU. | Medium. Export the generator to ONNX and do the STFT outside; validate with listening tests. | AP-BWE, AudioSR |
| 9 | **Streaming video pipeline** (ffmpeg with rawvideo pipes, no PNGs on disk) plus **RIFE in ONNX** to fill in lost frames and go from 15 to 30 fps. | It saves disk and time. RIFE fills the frames that AVI/MP4 repair leaves as duplicates. | Medium. | Video2X (only the idea, not the code) |
| 10 | **Before/after preview with a slider on a crop**, `realesr-general-x4v3` with a denoise slider (weight blending), arbitrary `outscale` and a DeJPEG step (FBCNN or SCUNet) before upscaling. | It is the industry-standard UX, gives less "waxy face" and avoids absurd x4 outputs on 640×480. | Low to medium. | Upscayl, Real-ESRGAN, spandrel |

Lower-priority extras: editable signature file (foremost); `audit.txt` per recovered file; preview carving (index first and extract later); visual per-frame damage report (dvrescue); test bench with metrics (API-ReescaladoMejora); GPU selector (Upscayl); separating models by license (spandrel).

---

## 8. Ideas to pose as optimization problems (Gurobi)

1. **Fragment reassembly in carving (the best candidate).**
   - **Nodes:** JPEG headers (`FFD8`), orphan fragments (runs of contiguous clusters that do not belong to any valid file) and an end node.
   - **Weight `c_ij`:** cost of placing fragment `j` right after `i`. It is infinite if the Huffman decoder fails when crossing the join (idea 1); otherwise, it is the pixel discontinuity between the last MCU row of `i` and the first of `j` plus a penalty for distance on the disk, because fragments of the same file are usually close together and forward.
   - **Model:** binary variables `x_ij`, each fragment with at most one successor and one predecessor, paths that start at headers, subtour elimination (*lazy* constraints with a callback, as in the TSP) and minimize `Σ c_ij x_ij` plus a penalty for unassigned fragments.
   - It is exactly Pal and Memon's **k vertex-disjoint paths** problem. Their papers use greedy heuristics; Gurobi makes it possible to solve it **exactly** for cards with hundreds of candidate fragments and to compare against the greedy heuristic.
   - Useful constraint: the sum of the sizes of a file's fragments must be compatible with the dimensions or the size declared in the header (in MP4, the sum of the atom sizes).
2. **Assignment of headerless fragments to candidate Huffman and quantization tables.**
   - Variables `y_fh` (fragment `f` uses the tables of header or camera profile `h`), with a cost equal to the decoding error rate of `f` with `h`.
   - Constraints: each fragment at most one profile, and maximum capacity per header according to the expected photo size.
   - It is a generalized assignment problem.
3. **Segmentation of the `mdat` without moov (video, audio or garbage).**
   - Dynamic programming or MIP over candidate offsets (start of a NAL or of an AAC frame): choose a sequence of blocks that covers the `mdat`, maximizing the likelihood according to the statistical NAL model (idea 7) and the regularity of audio/video interleaving, with temporal coherence constraints (number of AAC frames per video frame ≈ sample rate / 1024 / fps).
   - For cases with several ambiguities, a MIP with "this block is garbage" variables (penalized) is what makes "skip unknown bytes" robust.
4. **Merging several reads or copies** (dvrescue and ddrescuelog).
   - For each sector, frame or MCU, choose which read to take it from to maximize quality, with consistency constraints (neighboring blocks must come from compatible reads, because the CRC or decoding crosses boundaries).
   - With a single criterion it is trivial; with consistency between neighbors it becomes an MRF-type labeling problem that is solved well as a MIP.
5. **Timeline reconstruction with lost frames (AVI/MP4).**
   - Assign recovered frames to time slots (ordered assignment) to minimize desync with the audio and the number of frames that have to be interpolated with RIFE (idea 9).
   - It is equivalent to a sequence alignment with costs, solvable as an assignment problem or a minimum-cost flow.
6. **Planning of sector-by-sector reading.**
   - Choose the reading order of the zones (FAT and directories, clusters of files marked by the user, the rest) under an estimated "lifetime" budget of the SD card, maximizing the expected value recovered.
   - It is a knapsack or *orienteering* problem with priorities.
   - More speculative; useful mainly if the card's degradation is modeled.
7. **Selection of tile size and batch in AI based on VRAM** (DirectML).
   - A small MIP or enumeration: choose the tile size and overlap that minimize total time subject to available memory.
   - Probably not worth Gurobi (a grid search is enough), but it can be posed.

Recommendation: start with **point 1**, which has the greatest impact and is the most publishable. A Python prototype plus `gurobipy` on synthetic images is enough: take 50 JPEGs, split them into 32 KB clusters, shuffle them inside a disk image and measure the percentage of perfect photos versus the greedy heuristic.

---

## 9. Sources consulted
- GitHub API: `api.github.com/repos/{owner}/{repo}` for all repositories in the table.
- GitHub READMEs: davichos2/API-ReescaladoMejora, anthwlock/untrunc, bookkojot/mp4fixer, luxora/mp4fixer, haiyanglx/mp4-recovery-untrack-with-no-moov, KeeeX/jpegfix, albmac/JPEGVisualRepairTool, parsingdata/jpeg-fragments, sleuthkit/scalpel, korczis/foremost, mipops/dvrescue, k4yt3x/video2x, xinntao/Real-ESRGAN, ckkelvinchan/RealBasicVSR, chaiNNer-org/chaiNNer, chaiNNer-org/spandrel, upscayl/upscayl, yxlu-0102/AP-BWE, haoheliu/versatile_audio_super_resolution, maum-ai/nuwave, maum-ai/nuwave2.
- https://www.cgsecurity.org/wiki/PhotoRec
- https://www.gnu.org/software/ddrescue/manual/ddrescue_manual.html
- https://djifix.live555.com/djifix.c (header and code structure, read only)
- Papers: van der Meer et al., DFRWS EU 2024 (https://dfrws.org/presentation/problem-solved-a-reliable-deterministic-method-for-jpeg-fragmentation-point-detection/); Sencar and Memon, DFRWS 2009; Pal, Sencar and Memon, DFRWS 2008; patents US7941464, US7895237 and US7756899.
- Pending verification: the exact command-line options of anthwlock/untrunc (the README does not list them; they are in `--help`); foremost's license; the details of recover_mp4 (the VideoHelp page has an anti-bot check); RealBasicVSR's pre-cleaning module and AudioSR's low-band replacement (described in their papers, not in the READMEs).
