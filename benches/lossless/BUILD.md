# Lossless audio and video

[See the measurements](RESULTS.md) for fresh, single-threaded conversions between memory buffers. This suite compares Blood’s `flac` package with libFLAC and `ffv1` with FFmpeg’s libavcodec. Source lives in [the Blood repository](https://github.com/anomalyco/blood).

## Run

Use Linux x86-64-v3 with Clang 21 (`clang-21`), NASM, GNU make, binutils, coreutils, GNU time (`/usr/bin/time`), util-linux, curl, xz, jq, Git, Bash and Python 3.11+ for `tomllib`. The [manifest](bench.toml) pins the compiler, Blood source, upstream releases, presets, input bytes and trial counts.

Set `BLOOD_BIN` to `blood` extracted from the [Linux x86-64 release](https://github.com/anomalyco/blood/releases/tag/v0.0.19). Fetch the pinned release tag (`v0.0.19`) in an existing clone of `anomalyco/blood`, or export `BLOOD_ARCHIVE` from it.

```sh
export BLOOD_REPO=/path/to/blood-checkout
export BLOOD_BIN=/path/to/blood
git -C "$BLOOD_REPO" fetch origin tag v0.0.19
bash benches/lossless/run.sh run.json
jq -er -f benches/lossless/report.jq run.json
```

- `CHECK_ONLY=1` builds the drivers and runs the verification phase alone. Choose a new output path for each run. `JOBS` controls build parallelism. The default CPU is 2; if unavailable, set `CPU` to one allowed core. The receipt records the actual choice.
- Sources and inputs are cached by SHA-256 in `out/cache` under this suite or in `$CACHE`. The runner verifies the contents on each run. To use a local archive, set `BLOOD_ARCHIVE` in place of `BLOOD_REPO` to the output of `git archive --format=tar.gz <commit> std pkg/verify pkg/binfmt pkg/flac pkg/ffv1 apps/bbench`. Both routes check the extracted files.
- `build.sh` isolates the compiler, disables the object cache and bundled standard library, then builds the driver and `bbench` from the snapshot. The C drivers link the pinned libraries statically. All builds use Clang 21, `-O3`, x86-64-v3, LTO off and PGO off. The runner disassembles the compiler and every executable and checks for ZMM registers. The `bbench` ISA check covers the two executables in each comparison. System libraries can still select instructions at runtime.

## Inputs and timing

| Input | Conversion | Reference |
|:--|:--|:--|
| `cd`, `hd`, `speech` | Complete FLAC streams from the IETF subset (01 and 28) and Whisper’s JFK speech clip ↔ packed signed little-endian PCM | libFLAC at level 5 (default), 0 (fast), and 8 (max); one decode of the original stream per pair |
| `park`, `rush`, `foreman` | First frame of Xiph’s Park Joy, Rush Hour and Foreman ↔ FFV1 configuration plus keyframe | FFmpeg level 3, default range coder, context 0, four slices with CRC, 8-bit planar YUV 4:2:0 |

Range requests fetch each Y4M header and its first frame. The reference produces the raw audio or compressed video input once. SHA-256 pins these bytes as well as the downloads.

Each process reads one input before starting a monotonic timer and writes the result after stopping it. The timer includes a fresh codec, allocation, prediction, checksums and conversion to an owned result. For FLAC the C driver packs the decoder’s planar integers and widens packed samples in blocks for the encoder. Both writers reserve output space up front. Blood uses fixed and up to 12th-order linear predictors with partitioned Rice coding in all three comparisons.

The video driver lends the input to FFmpeg through a read-only buffer reference. It retains the encoded packet, copies the small configuration record and packs the decoder’s planes into a contiguous result. Both decoders release their configuration state inside the timed region. Both encoders write an unknown sample aspect ratio as 0/0, as required by [RFC 9043 §§4.6.8–9](https://www.rfc-editor.org/rfc/rfc9043.html#section-4.6.8). FFmpeg 9.1 warns on that value even for its own output. The adapter checks for exactly one such warning per slice. Other warnings or errors fail the conversion, including errors followed by a concealed picture.

Peak RSS includes the whole process and input. Blood uses its default allocator. The C drivers use glibc and the codec libraries’ allocators. Binary sizes include both codecs for Blood and one codec per C driver.

## Verification and limits

Before sampling, both decoders must recover every byte from the original compressed input and each encoder’s output. Both must reject a one-bit payload change, a one-bit final checksum change, truncation, and a changed FLAC MD5 or damaged FFV1 configuration. Every trial, including warmups, must exit successfully with empty diagnostics. Encodes go through the reference decoder. `cmp` and SHA-256 cover every recovered sample. FLAC checks include sample rate, channels, depth, total samples and the MD5 of the original PCM. The FFV1 packets must match byte for byte. The configuration records have separate pinned hashes and their sizes count toward the total.

`compare.sh` runs a reference/reference control followed by reference/Blood for each row. The order reverses every pair. `bbench --ingest-jsonl` judges the measured pairs; its reports retain raw times, sequence, peak RSS and the paired intervals. The outer receipt records the plan, CPU, per-trial load, checks and build hashes. Ingest reports show `ingested` order, zero warmups and null load because the driver handles those steps.

These are **exploratory shared-VM results**. A lock excludes other copies of this suite for the same user on that CPU. There is no global load cap or exclusive CPU reservation. The results stay outside headline counts. Timings cover fresh codec calls. Container I/O, seeking, long-lived streams, color conversion, resampling and complete editing workflows need separate measurements.

Run `bash benches/lossless/verify.sh` to check the committed receipt and regenerate the table in memory. This check works offline with no network access.
