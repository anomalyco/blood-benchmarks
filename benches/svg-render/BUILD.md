# `svg-render` (`bsvg`) — Wave-0 CPU SVG 1.1 Renderer

A self-contained, **zero-`unsafe`**, **zero-FFI** (`deps: []`) SVG 1.1 CPU renderer written in **Blood 0.0.12**, competing against **`resvg` 0.51.0** (Rust) on the Ghostscript Tiger and deterministic vector stress scenes.

> **Status & headline note (`2.7× WITHDRAWN / NEEDS_RERUN`):**
> - **Unqualified `2.7×` highlight withdrawn:** The previously surfaced `2.7×` end-to-end Tiger highlight (`tiger-1024` default `--png-level 1`, `2.65×`, `23.28 ms` vs `61.70 ms`) is **withdrawn**. It writes **`+43.4%`** more PNG bytes (`386,146 B` vs `269,211 B`). Even `--png-level 6` (`1.76×` raw median ratio, `34.96 ms` vs `61.70 ms`) writes **`+24.0%`** more PNG bytes (`333,838 B` vs `269,211 B`; straight MAE `0.3510/255`, PSNR `40.67 dB`, `3.89%` pixels `> 4/255`, max diff `224/255`) because `bsvg` uses a fixed `Sub` filter rather than `resvg`'s adaptive filtering.
> - **Timer & allocation mismatch (pure render):** `bsvg --bench 25` (`12`/`8` on other scenes) runs a **warm internal loop** (arithmetic mean reusing scratch buffers, with file read, `svg_context_new()`, `probe_svg_viewport()`, and `canvas_try_new()` allocated **outside** the timer, and `iter == 0` skipping canvas clear when `bg_premul == 0`), whereas `resvg --perf` is a **single-shot cold-process** 7-run median. Pure-render numbers also have no raw per-run samples stored in the receipt.
> - **ISA mismatch:** `bsvg` is compiled for **`x86-64-v3`** (AVX2/BMI2, explicit `std.simd.i32x8`/`u32x8`) against the upstream prebuilt baseline **`x86-64`** `resvg 0.51.0` binary (0 AVX2), with no baseline `x86-64` `bsvg` control in `v0.0.12`. **Both timer and ISA mismatches are queued for a locked, quiet, matched-timer/ISA rerun on `v0.0.13`.**
> - **Overflow checks:** Blood's default overflow checks are enabled, **except 7 hot kernel functions opt out via `@overflow(wrap)`** (6 in `raster.blood`, 1 in `png.blood`; listed below). Bounds checks remain on.
> - **Unlocked runs & verdicts:** All 4 end-to-end scenes ran **unlocked** (`locked: false`, `--max-load 2.0`, `load_1m` `0.26–0.425`) with `bsvg-release` (L1) as the `bbench` baseline. `bbench` marks `resvg` vs `bsvg-release` **`Inconclusive (Bimodal)`** on `tiger-1024`, `icons-grid`, and `curves-stress`, and `Slower` on `tiger-2048`. There is **no direct `bbench` paired verdict** for `bsvg-thinlto-l6` vs `resvg` in `v0.0.12`.

## Architecture & Layout

```text
benches/svg-render/
├── blood/
│   ├── package.blood        # self-contained manifest (`deps: []`, entry `bsvg.main`)
│   └── src/
│       ├── xml.blood        # zero-copy Span XML scanner, PI/DOCTYPE/comment/CDATA skip, entities (surrogate-rejecting), inline style, fast finite-checked f64 parser
│       ├── color.blood      # Rgba8, premultiplication, NaN-safe clamp, #rgb/#rrggbb/#rrggbbaa, rgb()/rgba() (int & %), none, currentColor, 148 SVG 1.1 named colors (sorted const table + binary search)
│       ├── transform.blood  # 2D affine matrices (matrix, translate, scale, rotate, skewX, skewY), invert, max_scale, non-finite rejection
│       ├── path.blood       # PathBuf, full SVG `d` grammar (including implicit moveto after `Z`), W3C F.6.5/F.6.6 elliptical arc-to-cubic conversion with non-finite guards, basic shape builders
│       ├── stroke.blood     # user-space continuous left/right offset contours (butt/round/square caps, miter/round/bevel joins, miter-limit, stack-array Bezier flattening with chord drain at cap)
│       ├── gradient.blood   # `<linearGradient>` with `gradientUnits`, `gradientTransform`, `spreadMethod`, `href` inheritance, 256-entry premul LUT
│       ├── raster.blood     # bounded canvas (`<= 32768` side, `<= 256 MiB` RGBA), typed `SvgError`, analytic AA scanline rasterizer (compact 24B f32 edges, intrusive buckets, AET, 16-bit fixed-point `delta` prefix sum, chord drain at flattening cap, AVX2 `i32x8`/`u32x8`)
│       ├── png.blood        # RGBA8 PNG encoder (unpremultiply, SWAR `Sub` filter, `std.compress.deflate` zlib levels 1..=9 with checked byte count or stored blocks for level 0, `IDAT` chunked `<= 1 MiB`, IEEE CRC-32), plus PPM and reusable-buffer raw RGBA8
│       ├── svg.blood        # viewport/`viewBox`/`preserveAspectRatio`, `<defs>`/`<use>` indexer (`Option<u64>` active gradient), ancestor-ID cycle check + `1,000,000`-visit budget + depth-16 cap, `<g>` inheritance, offscreen group opacity layers (unwound on EOF/budget cap)
│       ├── main.blood       # CLI (`<in.svg> <out.png|ppm|raw> [--width W] [--height H] [--bench N] [--png-level 0..9] [--no-filter] [--bg COLOR] [--perf]`)
│       └── tests.blood      # 13 unit, integration, and adversarial tests (colors, XML/entities, path `d`/arcs, transforms, winding/clipping, gradients/`<use>`, PNG round-trip/multi-IDAT, stroke/group opacity, `<use>` cycles/fan-out bomb, non-finite floats/surrogates/leading zeros, canvas limits, `Z L` implicit moveto, cubic cap drain, truncated XML)
├── data/
│   ├── fetch.sh             # fetches Ghostscript Tiger SVGs with pinned SHA-256 checksums
│   └── verify_parity.py     # pure-Python PNG decoder + gated straight & premultiplied MAE/RMSE/PSNR checker (exits non-zero on failure)
├── bench.toml               # workload, verification, safety-limit, and environment manifest
└── BUILD.md                 # this document
```

## Safety & Resource Limits

- **Canvas bounds:** maximum `32,768` px per side and `256 MiB` RGBA8 (`8192×8192` square). Oversized, zero, or non-finite canvas dimensions return a typed `SvgError` (`CanvasTooLarge` / `InvalidDimension`) instead of overflowing or allocating unbounded memory.
- **`<use>` cycle and fan-out protection:** tracks open ancestor element offsets (plus direct self-reference `<use id="u" href="#u"/>` and root `<svg id="root">`) so cyclic `<use>` targets are skipped immediately instead of expanding exponentially. Acyclic exponential DAGs ("billion laughs") are additionally bounded by a `1,000,000` global element-visit budget (`MAX_ELEMENT_VISITS`) and the depth-16 `<use>` nesting cap (`MAX_USE_DEPTH`), with open opacity layers unwound cleanly on budget exhaustion or truncated XML.
- **Non-finite float hygiene:** `parse_f64_at` rejects overflowing/non-finite exponents (e.g. `1e400`) and excludes leading zeros from its 18-digit mantissa budget; `parse_transform` returns identity on malformed or non-finite/overflowing matrices; `arc_to_cubics` falls back to a chord on non-finite intermediates and clamps segments to `1..=4`; `clamp_f64` returns `lo` on `NaN`; `build_edges` skips any path with non-finite transformed control points; `add_edge` bounds `|x0|, |dx/dy| <= 1e30` so `f32` scanline stepping stays finite across `h <= 32768`; and `accum_row_seg` clamps negative `x0` on near-vertical segments before `.to_u64()`.
- **PNG chunking & deflate check:** `encode_png` checks the byte count returned by `std.compress.deflate.deflate_zlib_level_with_scratch_into` (returning `SvgError.DeflateFailed` on zero/mismatch) and splits `IDAT` payloads into chunks of at most `1 MiB` (`1,048,576` bytes), avoiding PNG's 2 GiB single-chunk limit. `canvas_to_rgba8` reuses the caller's `out` buffer via `clear` + `reserve_u8`.
- **`RenderState` copying:** Blood 0.0.12's linter flags `@derive(Copy)` on the 168-byte `RenderState` (`large_copy_struct`, 64-byte limit) and automatically generates `.clone()` for non-linear structs by field. The manual 15-field `copy_state` helper is deleted and replaced with compiler-generated `.clone()`, giving 0 boilerplate and 0 lint findings.

## Supported SVG 1.1 Subset (Wave 0) & Honest Gaps

### Implemented
- **XML/SVG scanning:** zero-copy `Span` scanner over `[u8]`, `<?xml?>`, `<!-- -->`, `<!DOCTYPE>`, `<![CDATA[...]]>`, XML namespace prefix stripping (`xlink:href`), named (`&amp;`, `&lt;`, `&gt;`, `&quot;`, `&apos;`) and numeric (`&#...;`, `&#x...;`, rejecting UTF-16 surrogates `0xD800..=0xDFFF`) entity decoding, and inline `style="..."` CSS declarations (taking precedence over presentation attributes).
- **Viewport:** `<svg width height viewBox preserveAspectRatio>` (`none`, all 9 `xMin/Mid/Max YMin/Mid/Max` alignments, `meet`/`slice`), plus CSS length units (`px`, `pt`, `pc`, `in`, `cm`, `mm`, `%`).
- **Complete path `d` grammar:** `M/m L/l H/h V/v C/c S/s Q/q T/t A/a Z/z`, implicit repeated commands (`M -> L`, `m -> l`), implicit `moveto(sx, sy)` when a non-`M`/`m` drawing command follows `Z`/`z` (SVG 1.1 §8.3.3, also handled directly in `raster.blood` and `stroke.blood`), scientific notation, adjacent unseparated numbers (`M10-20.5.5`), compact adjacent arc flags (`a5 5 0 0110 0`), and W3C SVG 1.1 F.6.5/F.6.6 elliptical arc-to-cubic conversion.
- **Basic shapes:** `rect` (with `rx`/`ry`), `circle`, `ellipse`, `line`, `polyline`, `polygon`, `path`.
- **Grouping & styling:** `<g>` inheritance, 2D affine transforms, `fill`, `stroke`, `color` / `currentColor`, `stroke-width`, `stroke-linecap`, `stroke-linejoin`, `stroke-miterlimit`, `fill-rule` (`nonzero`/`evenodd`), `opacity` (offscreen layer compositing for `<g opacity>`), `fill-opacity`, `stroke-opacity`, `display="none"`, `visibility="hidden"`.
- **Colors & paint servers:** `#rgb`, `#rgba`, `#rrggbb`, `#rrggbbaa`, `rgb()`/`rgba()` (integer and percentage), `transparent`, `none`, `currentColor`, all 148 standard SVG 1.1 / CSS3 named colors, `<defs>`, `<linearGradient>` (`userSpaceOnUse`/`objectBoundingBox`, `gradientTransform`, `spreadMethod`, `href` inheritance, `<stop>`), and `<use href="#id" x y>` (ancestor cycle detection, `1,000,000` global visit budget, depth cap 16).
- **Outputs:** RGBA8 PNG (`--png-level 0..9`, optional `--no-filter`, default level 1 + `Sub`, `IDAT <= 1 MiB`), binary PPM (`P6`), raw straight RGBA8, and `--bench N` in-memory render with BLAKE3 digest.

### Known Wave-0 Gaps (Not Implemented)
- No `<text>`, `<tspan>`, `<textPath>`, or font loading/shaping.
- No `<filter>`, `<mask>`, `<clipPath>`, `<pattern>`, `<marker>`, or `<image>`.
- No `<radialGradient>` (only `<linearGradient>`).
- No external or `<style>` CSS stylesheets, selectors, or `mix-blend-mode`.
- No `stroke-dasharray` / `stroke-dashoffset`, `paint-order`, `vector-effect`, or `color-interpolation: linearRGB`.
- No SMIL/CSS animations or `<switch>`.
- No bounding-box fallback when `<svg>` omits both `width` and `viewBox` (uses SVG 1.1 default `300x150`, whereas `resvg` falls back to the drawing's tight bounding box).
- `objectBoundingBox` uses control-point bounds rather than tight Bezier extrema.
- Sharp cubic cusps at `stroke-linejoin="miter"` compare flattened chord tangents (`0.08 px` tolerance) rather than exact analytical endpoint derivatives, which can shift a handful of pixels around `stroke-miterlimit`.
- **Element-level `opacity` on shapes:** multiplied into `fill-opacity` and `stroke-opacity` separately instead of isolating fill + stroke in an offscreen layer (overlapping stroke over fill lets the fill bleed through).
- **`<use opacity>`:** multiplied into inherited `fill-opacity` and `stroke-opacity` separately instead of isolating the referenced subtree in an offscreen layer.
- **Root `<svg opacity>`:** parsed into root state and discarded rather than compositing the whole document through an offscreen layer.
- **Nested `<svg>` / `<symbol>` viewports:** `viewBox`, `x`, `y`, `width`, `height`, and `preserveAspectRatio` on nested `<svg>` and `<symbol>` elements are not applied (they behave like plain `<g>` groups).
- **Entity decoding outside `d`:** only `path/@d` runs `decode_entities_into`; `style`, `id`, `href`, `transform`, `points`, and other attributes are read raw.
- **Gradient `href` `%` coordinate inheritance:** child `<linearGradient>` coordinates are parsed against the child's own declared/default `gradientUnits` before inheriting `gradientUnits` from its `href` template, so percentage coordinates can be scaled incorrectly when `userSpaceOnUse` is inherited.
- **`url(#id) fallback` paint syntax:** optional fallback paint after `url(#id)` is ignored when the referenced gradient ID is missing or invalid.
- **`O(groups × W × H)` offscreen `<g opacity>` layers:** each nested translucent group allocates a fresh full-viewport `W×H` canvas and composites the whole frame rather than using a tight bounding-box or pooled layer.

## Reproducing

The verification commands below match `bench.toml` `[verify]`:

```sh
cd benches/svg-render
sh data/fetch.sh data/generated
blood run ../../tools/gen_svg_scenes.blood -- data/generated

export BLOOD_CPU=x86-64-v3 BLOOD_JOBS=3
mkdir -p out
blood --db out/db-svg-render load blood --all-errors
blood --db out/db-svg-render check --all-errors
blood --db out/db-svg-render lint --dead --entry bsvg.main
blood --db out/db-svg-render test
BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 blood --db out/db-svg-render test --release

blood --db out/db-svg-render build --release bsvg.main -o out/bsvg-release
blood --db out/db-svg-render build --release --lto=thin bsvg.main -o out/bsvg-thinlto

./out/bsvg-thinlto data/generated/tiger.svg out/tiger-blood.png --width 1024 --height 1024
resvg -w 1024 -h 1024 data/generated/tiger.svg out/tiger-resvg.png
python3 data/verify_parity.py --scene tiger-1024 out/tiger-blood.png out/tiger-resvg.png
```

## Verification Receipts

- **`blood check --all-errors`:** PASS (`ok: check`).
- **`blood lint --dead --entry bsvg.main`:** PASS (**0 lint findings**, **0 dead definitions**, **0 test-only exports**).
- **`blood test`:** 13/13 passed, 0 failed, 0 refused.
- **`BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1`:** PASS — fresh-store `blood test --release` (13/13 passed) plus CLI renders of `tiger-1024` (`release`), `icons-grid` (`thinlto`), and `curves-stress` (`release`).
- **Release vs Thin-LTO determinism:** byte-identical `tiger-1024` PNG (`cmp` exit 0) and matching RGBA8 BLAKE3 digests across all 4 scenes.
- **IDAT chunking:** verified all `IDAT` chunks are `<= 1,048,576` bytes (1 chunk on `tiger-1024`/`tiger-2048`, 2 chunks on `icons-grid` and `curves-stress`).
- **Safety & ISA audit:** 0 `unsafe` in code, 0 `@intrinsic`, 0 `extern service`, 0 `dbg(`, 0 `TODO`/`FIXME`, **0 `%zmm`** in `bsvg-release`, `bsvg-thinlto`, and `resvg`. Bounds checks are on everywhere; default integer overflow checks are on **except 7 hot functions with `@overflow(wrap)`**: `accum_row_seg`, `coverage_u32`, `scale_premul`, `blend_over_inv`, `blend_over_inv_8`, and `blend_over` in `blood/src/raster.blood`, plus `sub_u8x4` in `blood/src/png.blood`.
- **Image parity vs `bbench` stdout:** `bbench` runs with `--no-verify` because all variants write PNGs to disk and print 0 bytes to stdout (empty stdout is **not** image parity). Pixel parity is gated exclusively by `data/verify_parity.py` (which exits non-zero when below threshold; verified with a negative `tiger-1024` vs `icons-grid` check).

### Gated Pixel Parity vs `resvg 0.51.0`

*(Note: gate thresholds in `data/verify_parity.py` were fitted to the observed results, sitting ~1.5-2 dB and ~1.5 percentage points below the verified `bsvg` vs `resvg 0.51.0` baselines. `tiger.svg` is the only real-world SVG timed, at two sizes; `icons-grid` and `curves-stress` are synthetic outputs of `tools/gen_svg_scenes.blood`.)*

| Scene | Size | Straight MAE (/255) | Straight RMSE | Straight PSNR | Premul MAE (/255) | Premul PSNR | Exact % | `<= 2` % | `<= 4` % | Gate (premul PSNR / `<= 4`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `tiger-1024` | 1024×1024 | 0.3510 | 2.3607 | 40.67 dB | 0.3297 | 41.46 dB | 92.65% | 95.03% | 96.11% | `>= 39.5 dB` / `>= 94.5%` **PASS** |
| `tiger-2048` | 2048×2048 | 0.2105 | 1.9518 | 42.32 dB | 0.2051 | 42.55 dB | 96.16% | 97.39% | 97.92% | `>= 40.5 dB` / `>= 96.5%` **PASS** |
| `icons-grid` | 1024×1024 | 0.7871 | 2.6616 | 39.63 dB | 0.7871 | 39.63 dB | 46.48% | 86.22% | 89.91% | `>= 38.0 dB` / `>= 88.5%` **PASS** |
| `curves-stress` | 1024×1024 | 0.5242 | 0.8276 | 49.77 dB | 0.5242 | 49.77 dB | 5.91% | 97.52% | 99.91% | `>= 47.5 dB` / `>= 99.0%` **PASS** |
| `tiger-style-vb`* | 560×580 | 0.5699 | 3.6209 | 36.95 dB | 0.5105 | 38.60 dB | 89.28% | 92.71% | 94.45% | `>= 36.5 dB` / `>= 93.0%` **PASS** |

\*`tiger-style-vb` is the W3C inline `style="..."` Ghostscript Tiger with explicit `width="560" height="580" viewBox="0 0 560 580"`.

*Why `icons-grid` has 10.1% pixels with `max_diff > 4`:* Because 400 rotated 42×42 icons and 1,250 thin (`1.0–3.2 px`) strokes cover the 1024×1024 frame densely, **38.5%** of all pixels (`403,971 / 1,048,576`) lie on a high-contrast `3×3` edge (`gradient > 8` in `resvg`). Out of the `105,760` pixels with `max_diff > 4`, **105,759 lie on those edges** and only **1** lies on a flat interior. The diffs come from four sources: (1) `tiny-skia`'s 16-level (`4×4`) coverage quantization vs `bsvg`'s 256-level analytic signed-area coverage (up to `~16/255` on a single solid rotated edge, and up to `~29/255` where two opposing edges of a thin stroke share a pixel); (2) cubic flattening tolerances (`0.18 px` fill, `0.08 px` stroke); (3) 256-entry premultiplied gradient LUT rounding (`±1–2/255` on the background and 400 card fills, which explains `46.48%` exact vs `86.22%` `<= 2`); and (4) `132` pixels with `diff > 64` (max `104/255`) at sharp miter/cusp vertices (heart 180° cubic cusps and star polygon tips) where chord-tangent miter evaluation diverges from `tiny-skia`. On `curves-stress` (5,000 overlapping translucent layers), maximum channel diff across all 1,048,576 pixels is **10/255** (0 pixels `> 16`).

## Benchmark Results

- **Host:** Linux `7.0.0-linux-vm` `x86_64` (kernel suffix normalized from receipt), AMD EPYC 9554P (8 vCPU, 31.3 GiB RAM), `kernel.perf_event_paranoid = 1` (user-space PMU counters active), host load `0.26–0.425`.
- **Blood:** `blood 0.0.12 (#c289a641, store vintage #6d46aeab)`, `BLOOD_CPU=x86-64-v3`, bounds checks **on**, default overflow checks **on** with **7 `@overflow(wrap)` hot-kernel opt-outs** (6 in `raster.blood`, 1 in `png.blood`), 0 `%zmm`, single-threaded.
- **`resvg`:** `0.51.0` official prebuilt Linux **`x86-64` baseline** release binary (0 AVX2 / 0 AVX-512), overflow checks **off**, single-threaded (`0.74s` user / `0.76s` wall on `curves-stress`). **ISA mismatch vs `bsvg` (`x86-64-v3`); no baseline `x86-64` `bsvg` control was run.**
- **Harness:** `bbench 0.1.0 --hw --max-load 2.0 --order abba --no-verify` (**`locked: false`** on all 4 scenes; 12 runs + 3 warmup; 8 runs + 2 warmup on `curves-stress`). `bsvg-release` (L1) was passed as the `bbench` baseline rather than `resvg`. Full raw receipts live in `results/v0.0.12/svg-render.json`.
- **Shared-host noise & `bbench` verdicts:** VM wall-clock CV during this run was `8.3–16.7%` across `bsvg` and `resvg`. Deterministic PMU instruction counts confirm **+1.87% to +3.98%** instructions added by soundness/robustness hardening vs the pre-hardening build (`tiger-1024`: `+3.80%`, `tiger-2048`: `+2.19%`, `icons-grid`: `+3.98%`, `curves-stress`: `+1.87%`). Because `bsvg-release` was the baseline, `bbench` reported:
  - `resvg` vs `bsvg-release`: **`Inconclusive (Bimodal)`** on `tiger-1024`, `icons-grid`, and `curves-stress`; **`Slower`** on `tiger-2048`.
  - `bsvg-thinlto-l6` vs `bsvg-release`: **`Inconclusive (Bimodal)`** on `tiger-1024` and `curves-stress`; **`Slower`** on `tiger-2048` and `icons-grid`.
  - `bsvg-thinlto-l6` vs `resvg`: **no direct `bbench` paired verdict** in `v0.0.12` (ratios below are directional median ratios only).

### Pure Parse + Render — Directional / Mismatched Timer (`NEEDS_RERUN`)

*Timer & allocation mismatch (queued for `v0.0.13`):* `bsvg --bench N` reports a **warm in-process arithmetic mean** over `N` iterations reusing scratch buffers, with the SVG file read, `svg_context_new()`, `probe_svg_viewport()`, and `canvas_try_new()` allocation all executed **outside** the `Clock.now()` timer (and `iter == 0` skips clearing the zeroed canvas when `bg_premul == 0`; `canvas_to_rgba8` and `blake3` are also outside). `resvg --perf` reports the **7-run median of fresh cold single-shot processes** (`XML Parsing + SVG Parsing + Rendering`). Pure-render values have **no raw per-run samples** in `results/v0.0.12/svg-render.json`. Both rows also inherit the `x86-64-v3` vs baseline `x86-64` ISA mismatch.

| Scene | `bsvg-release` (warm mean) | `bsvg-thinlto` (warm mean) | `resvg` parse+render (cold med) | `resvg` save (% of total) | Raw Ratio (mismatched) | Pixel Error (straight MAE / PSNR / `>4` px / max) |
|---|---:|---:|---:|---:|---:|---:|
| `tiger-1024` (`N=25`, real) | 12.63 ms | 11.84 ms | 20.29 ms | 43.21 ms (68.0%) | 1.71x | 0.3510 / 40.67 dB / 3.89% / 224 |
| `tiger-2048` (`N=12`, real) | 31.00 ms | 24.94 ms | 49.77 ms | 125.96 ms (71.7%) | 2.00x | 0.2105 / 42.32 dB / 2.08% / 255 |
| `icons-grid` (`N=12`, synthetic) | 40.84 ms | 33.21 ms | 69.25 ms | 181.15 ms (72.3%) | 2.09x | 0.7871 / 39.63 dB / 10.09% / 104 |
| `curves-stress` (`N=8`, synthetic) | 179.00 ms | 174.75 ms | 480.08 ms | 330.92 ms (40.8%) | 2.75x | 0.5242 / 49.77 dB / 0.09% / 10 |

### End-to-End CLI — L6 PNG — Directional / Mismatched ISA (`NEEDS_RERUN`)

Both binaries read the SVG from disk and write a compressed RGBA8 PNG to disk (`bsvg` uses a fixed `Sub` filter + deflate level 6 with `IDAT <= 1 MiB`; `resvg` uses adaptive `Sub`/`Up`/`Avg`/`Paeth` + default zlib). Even at L6, outputs are **not** equal-size: `bsvg` writes `+16.5%` to `+27.8%` more bytes on 3 of 4 scenes (`+24.0%` on `tiger-1024`; `-4.6%` on `curves-stress`). Exact PNG byte delta, pixel error, and `bbench` verdict status are shown right beside speed:

| Scene | `bsvg-thinlto` (L6) | `bsvg` L6 PNG | `resvg 0.51.0` | `resvg` PNG | Size vs `resvg` | Raw Median Ratio (L6) | Pixel Error (straight MAE / PSNR / `>4` px) | Insns (L6 / `resvg`) | Peak RSS (L6 / `resvg`) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `tiger-1024` (real) | 34.96 ms | 333,838 B | 61.70 ms | 269,211 B | +24.0% | 1.76x *(no direct verdict)* | 0.3510 / 40.67 dB / 3.89% | 255.3M / 490.5M | 12.2 / 13.7 MiB |
| `tiger-2048` (real) | 104.03 ms | 781,751 B | 180.84 ms | 611,625 B | +27.8% | 1.74x *(no direct verdict)* | 0.2105 / 42.32 dB / 2.08% | 726.5M / 1.39B | 37.1 / 38.2 MiB |
| `icons-grid` (synthetic) | 85.07 ms | 1,090,116 B | 264.25 ms | 935,473 B | +16.5% | 3.11x *(no direct verdict)* | 0.7871 / 39.63 dB / 10.09% | 671.7M / 1.63B | 11.9 / 16.7 MiB |
| `curves-stress` (synthetic) | 279.04 ms | 1,188,668 B | 1,086.00 ms | 1,246,106 B | -4.6% | 3.89x *(no direct verdict)* | 0.5242 / 49.77 dB / 0.09% | 1.88B / 6.32B | 12.4 / 21.8 MiB |

### Secondary Reference: End-to-End CLI — Default L1 PNG (Withdrawn from Headline)

**Withdrawn from headline claims** — PNG encoding accounts for 68.0–72.3% of `resvg` total time on the first three scenes, so L1 PNG ratios mostly reflect lighter compression (**`+43.4%`** larger PNG on `tiger-1024`, `+7.6%` to `+47.6%` across all 4 scenes). The `bbench` verdict column shows `resvg` vs `bsvg-release` (the baseline used in the receipt):

| Scene | `bsvg-release` (L1) | `bsvg-thinlto` (L1) | `bsvg` L1 PNG | Size vs `resvg` | Raw Median Ratio (best) | `bbench` Verdict (`resvg` vs `bsvg-release`) | Pixel Error (straight MAE / PSNR / `>4` px) | Insns (best L1 / `resvg`) | Peak RSS (L1 / `resvg`) |
|---|---:|---:|---:|---:|---:|---|---:|---:|---:|
| `tiger-1024` (real) | 23.28 ms | 23.39 ms | 386,146 B | +43.4% | 2.65x *(withdrawn)* | Inconclusive (Bimodal) | 0.3510 / 40.67 dB / 3.89% | 130.6M / 490.5M | 11.6 / 13.7 MiB |
| `tiger-2048` (real) | 63.34 ms | 67.88 ms | 902,542 B | +47.6% | 2.86x *(withdrawn)* | Slower (`0.379x`) | 0.2105 / 42.32 dB / 2.08% | 316.5M / 1.39B | 36.4 / 38.2 MiB |
| `icons-grid` (synthetic) | 49.68 ms | 49.98 ms | 1,201,415 B | +28.4% | 5.32x *(withdrawn)* | Inconclusive (Bimodal) | 0.7871 / 39.63 dB / 10.09% | 438.3M / 1.63B | 11.4 / 16.7 MiB |
| `curves-stress` (synthetic) | 264.53 ms | 232.78 ms | 1,340,825 B | +7.6% | 4.67x *(withdrawn)* | Inconclusive (Bimodal) | 0.5242 / 49.77 dB / 0.09% | 1.51B / 6.32B | 12.5 / 21.8 MiB |

*(Note: `icons-grid` and `curves-stress` PNG sizes include +12 bytes vs a single-`IDAT` encoding for the second `IDAT` chunk header/CRC under the `<= 1 MiB` chunk cap.)*

### Binary Size (Stripped)

| Binary | File Bytes | Stripped Bytes | `.text` | Linkage | `%zmm` |
|---|---:|---:|---:|---|---:|
| `bsvg-release` | 448,656 | 448,648 (438.1 KiB) | 432,830 | `libc.so.6` | 0 |
| `bsvg-thinlto` | 428,224 | **428,216 (418.2 KiB)** | 420,339 | `libc.so.6` | 0 |
| `resvg 0.51.0` | 4,454,176 | 4,454,176 (4.25 MiB) | 4,314,711 | `libc.so.6`, `libm.so.6`, `libgcc_s.so.1` | 0 |

`bsvg-thinlto` is **10.40x smaller** than `resvg 0.51.0` (note `resvg` also embeds font/text, filter, and full CSS support).

## Fairness & Implementation Notes

1. **ISA asymmetry (queued for `v0.0.13`):** `bsvg` targets `x86-64-v3` (AVX2/BMI2, 0 `%zmm`, with explicit `std.simd.i32x8` delta zero-skipping and `std.simd.u32x8` 8-wide premultiplied alpha blending). `resvg 0.51.0` is the official upstream prebuilt Linux `x86-64` baseline binary (0 AVX2 instructions, overflow checks off) because `cargo` was unavailable on the host to rebuild from source with `-C target-cpu=x86-64-v3`, and no baseline `x86-64` `bsvg` control was run.
2. **Pure-render timer & allocation mismatch (queued for `v0.0.13`):** `bsvg --bench N` runs `N` iterations in a single warm process with reused scratch buffers and reports the arithmetic mean; `blood/src/main.blood` also executes file read, `svg_context_new()`, `probe_svg_viewport()`, and `canvas_try_new()` **outside** the `Clock.now()` timer (and skips clearing on `iter == 0` when `bg_premul == 0`). `resvg --perf` spawns a fresh cold process per run and reports the median of 7 runs. Raw per-run samples for pure render are not stored in `results/v0.0.12/svg-render.json`.
3. **PNG encoder trade-off:** `bsvg` uses a fixed `Sub` filter plus `std.compress.deflate` (`--png-level 6` vs `--png-level 1`), whereas `resvg` uses the `png` crate's adaptive filter selection (`Sub`/`Up`/`Avg`/`Paeth`) plus default zlib compression. On `tiger-1024`, L1 writes **`+43.4%`** more bytes (`386,146` vs `269,211 B`) and L6 writes **`+24.0%`** more bytes (`333,838` vs `269,211 B`). Across all 4 scenes, L6 yields `1.74x–3.89x` raw median ratios while producing `+16.5%` to `+27.8%` larger PNGs on 3 of 4 scenes and a `-4.6%` smaller PNG on `curves-stress` (`1,188,668 B` vs `1,246,106 B`).
4. **File output semantics:** Blood's `std.sys.Fs.write` performs `write_atomic` (temp file + rename, ~4.1 ms for 377 KB on ext4). To match `resvg`'s direct `File::create` behavior, `bsvg` uses `std.sys.Fs.open(..., OpenHow.Truncate)` + `write_all` + `defer close_quiet`.
5. **Stdlib optimization note:** `std.f64.floor` / `ceil` in Blood 0.0.12 are bit-twiddling functions rather than `vroundsd`, so `raster.blood` converts already-clamped, finite, non-negative coordinates directly via `.to_u64()` (`vcvttsd2si`).
6. **Overflow-check opt-outs:** default integer overflow checks are enabled, except **7 hot functions annotated `@overflow(wrap)`**: `accum_row_seg`, `coverage_u32`, `scale_premul`, `blend_over_inv`, `blend_over_inv_8`, and `blend_over` in `blood/src/raster.blood`, plus `sub_u8x4` in `blood/src/png.blood`. Bounds checks remain on.
7. **Parity gate & corpus composition:** `data/verify_parity.py` thresholds were fitted ~1.5-2 dB / ~1.5 pp below the verified `bsvg` baselines; `icons-grid` has `10.09%` of pixels differing by `> 4/255`. Only one real-world image (`tiger.svg`, at two sizes) is timed; `icons-grid` and `curves-stress` are synthetic outputs of `tools/gen_svg_scenes.blood`.
8. **Queued `v0.0.13` rerun:** rebuild `resvg 0.51.0` from source with `-C target-cpu=x86-64-v3` (and/or include a baseline `x86-64` `bsvg` control), match render timer/warm-up/allocation semantics and store raw samples, run locked (`--lock --max-load 0.5`) with `resvg` as the `bbench` baseline, and add more real-world SVG inputs.