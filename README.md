# blood-benchmarks

Reproducible benchmark suite comparing **Blood** against Rust, C, C++, Go, and Zig across classic language leaderboards, libraries, and CLI tools — including honest losses and noise disclosures.

- **Compiler pin:** [`workspace.blood`](workspace.blood) (`toolchain: "0.0.29"`); **displayed receipts:** `results/v0.0.17/` (pre-launch captures; `v0.0.29` reruns in progress). `v0.0.19` is the first public `anomalyco/blood` release tarball.
- **Compiler optimization:** As of Blood `v0.0.15` (`#7875`), plain `blood --release` defaults to LLVM `-O3` (matching `rustc --release` / `clang -O3`; `v0.0.13`–`v0.0.14` defaulted to `-O1` via `#4735`), while `blood --release --lto=thin` adds ThinLTO at `-O3`.
- **Fairness contract:** [METHODOLOGY.md](METHODOLOGY.md).
- **Interactive showcase:** [`site/index.html`](site/index.html) (dark mode, zero external dependencies).
- **Measurement tier & driver status:** `v0.0.17` receipts were captured on a shared 8-vCPU cloud VM and are tagged **`exploratory`** (not bare-metal publishable). `harness/run.sh` defaults to `bbench --hw --max-load 0.5 --lock --json`: **235/235** deduplicated `bbench.v1` docs (235 raw) met the 4-field config gate (`ABBA/random, >=10 runs, max_load <= 0.5, locked`; `0` relaxed; **38/235** had 0 `NOISY` rows). Parity: **233** parity-checked, **2** parity-skipped (`--no-verify`, externally verified over normalized unified hunks in `film-cli6.json`), **564/887** `NOISY` command rows, and **1/6** A/A-gated qualified headline suites. Numeric table values, verdicts, encode sizes, host/driver labels, and chart specs are computed from `results/`.

## Scoreboard

<!-- bench:begin -->
![6 measured suites: 1 qualified, 1 dir-consistent, 2 inconclusive, 2 provisional](site/charts/01-scoreboard.png)

### Highlights

- **JSON (std.json) in Blood 0.0.17: up to 1.43× qualified vs C/C++.** --lto=thin (LLVM -O3); > 1.0× faster. Includes 1 loss. ([chart](site/charts/04-stdlib-wins.png))
- **Where Blood still trails (strictly < 1.0×).** Rival median ÷ Blood median, sorted worst-first. 10 of 41 ingested Blood 0.0.17 rows < 1.0× (other on-disk receipts may also have < 1.0× pairs). ([chart](site/charts/06-honest-gaps.png))

![JSON (std.json) in Blood 0.0.17: up to 1.43× qualified vs C/C++](site/charts/04-stdlib-wins.png)

All 3 charts and every receipt are in the interactive showcase: [`site/index.html`](site/index.html). Charts are regenerated from receipts by `harness/gen_charts.py`.

> **Generated from `results/v0.0.17/`** · Compiler: **`blood 0.0.17 (#e0a1eb2f)`** · Host (from receipts): `AMD EPYC 9554P 64-Core Processor (1/8 vCPU, Linux x86_64)` · Driver: `bbench 0.1.0` · **42 suites** (6 measured, 10 on disk awaiting ingestion, 26 pending without receipt + 5 companion receipts on disk (`clbg-binary-trees-arena.json`, `compile-scale-x64.json`, `film-cli6-aa.json`, `film-cli6.json`, `float-parse.json`)) · **0 `unsafe`** across 112 `.blood` files (3/48 `package.blood` manifests declare non-empty `ffi:`; excludes upstream `std/` `@intrinsic`, `extern service`, and `std.Unsafe` in `anomalyco/blood`).<br>
> **Headline verdicts (6 measured):** **1 qualified** (1 faster, 0 slower) · **1 direction-consistent** (1 faster, 0 slower; 1 exploratory (gate gap)) · **2 inconclusive** · **2 unqualified/provisional**.  
> **Measurement tier (shared VM — exploratory, not bare-metal publishable):** **235/235** met the 4-field config gate (`ABBA/random, ≥10 runs, max_load ≤ 0.5, locked`; 235 raw incl. 0 embedded copies; 0 relaxed; **38/235** with 0 `NOISY` rows) · **Parity:** **233** parity-checked, **2** parity-skipped (`--no-verify` — see `film-cli6.json` (`git-diff-myers`, externally verified over normalized unified hunks)) · **NOISY rows:** **564/887** · **Qualified headline suites:** **1/6** (A/A-gated).  
> **Compiler optimization:** As of Blood `v0.0.15` (`#7875`), plain `blood --release` defaults to LLVM `-O3` (matching `rustc --release` / `clang -O3`; `v0.0.13`–`v0.0.14` defaulted to `-O1` via `#4735`), while `blood --release --lto=thin` adds ThinLTO at `-O3`. See each suite's site variant label and raw receipt for `--release` (`-O3`) vs `--lto=thin` (`-O3` + ThinLTO) (the summary tables below do not add a separate build-flag column, and most receipts do not record explicit CLI build flags).  
> **Convention:** `> 1.00×` = Blood faster, `< 1.00×` = Blood slower. Verdicts come from each receipt's `bbench.v1` judge (or paired bootstrap for non-baseline pairs), not a ±5% point-ratio cutoff. Tiers are never mixed. `*` = scope difference vs rival; `†` = synthetic fixture.

### 42-Suite Scoreboard

| Suite | Tier | Headline workload | Blood | Rival | Relative | Verdict | RSS | Bin | Parity | Receipt |
| :--- | :--- | :--- | ---: | ---: | ---: | :--- | ---: | ---: | :---: | :--- |
| [`image`](benches/image/)† | Idiomatic safe | 4K photo PNG decode (headline) | 272.1 ms | 882.2 ms (libpng 1.6.43) | **3.24×** | qualified faster | 87.7 MiB | 1.15 MiB | `PASS (stdout)` | [`image.json`](results/v0.0.17/image.json) |
| [`zlib`](benches/zlib/) | Idiomatic safe | Silesia-12 zlib decompress (headline) | 945.8 ms | 1204 ms (libdeflate (x86-64-v3)) | **1.27×** | dir. faster (expl.) | 332 MiB | 366 KiB | `PASS (stdout)` | [`zlib.json`](results/v0.0.17/zlib.json) |
| [`json`](benches/json/) | Idiomatic safe | twitter.json DOM tier (std.json.Doc vs yyjson) | 30.55 ms | 31.54 ms (yyjson (notrim)) | 1.03× | inconclusive | 3.4 MiB | 758 KiB | `PASS (stdout)` | [`json.json`](results/v0.0.17/json.json) |
| [`lz4`](benches/lz4/) | Idiomatic safe | Silesia-12 block decompress (headline) | 1116 ms | 1046 ms (liblz4 1.10.0) | 0.94× | inconclusive | 349 MiB | 212 KiB | `PASS (stdout)` | [`lz4.json`](results/v0.0.17/lz4.json) |
| [`compile-scale`](benches/compile-scale/)\*† | Idiomatic safe | 1.045M LOC leaf body edit check (n=3, vs batch cargo check) | 77.84 ms | 541.2 ms (cargo check --workspace) | 6.95× | provisional | — | — | `PASS (file digest)` | [`compile-scale.json`](results/v0.0.17/compile-scale.json) |
| [`clbg-kernels`](benches/clbg-kernels/) | Strict 1:1 | 5-kernel geomean vs clang-23 (runs=10; RSS/bin = 5-kernel medians) | 5 kernels | 1.00× base (clang-23 -O3) | 0.98× | provisional | 1.6 MiB | 115 KiB | `PASS (stdout)` | [`clbg-kernels.json`](results/v0.0.17/clbg-kernels.json) |
| [`blood-test`](benches/blood-test/) | Idiomatic safe | On disk (awaiting unified bbench.v1 ingestion) | — | — | — | on disk | — | — | `ON DISK` | [`blood-test.json`](results/v0.0.17/blood-test.json) |
| [`bsqlite`](benches/bsqlite/) | Idiomatic safe | On disk (awaiting unified bbench.v1 ingestion) | — | — | — | on disk | — | — | `ON DISK` | [`bsqlite.json`](results/v0.0.17/bsqlite.json) |
| [`bvr41`](benches/bvr41/) | Strict 1:1 | On disk (awaiting unified bbench.v1 ingestion) | — | — | — | on disk | — | — | `ON DISK` | [`bvr41.json`](results/v0.0.17/bvr41.json) |
| [`cli-suite`](benches/cli-suite/) | Idiomatic safe | On disk (awaiting unified bbench.v1 ingestion) | — | — | — | on disk | — | — | `ON DISK` | [`cli-suite.json`](results/v0.0.17/cli-suite.json) |
| [`compile-time`](benches/compile-time/) | Idiomatic safe | On disk (awaiting unified bbench.v1 ingestion) | — | — | — | on disk | — | — | `ON DISK` | [`compile-time.json`](results/v0.0.17/compile-time.json) |
| [`csv`](benches/csv/) | Idiomatic safe | On disk (awaiting unified bbench.v1 ingestion) | — | — | — | on disk | — | — | `ON DISK` | [`csv.json`](results/v0.0.17/csv.json) |
| [`http-c10k`](benches/http-c10k/) | Idiomatic safe | On disk (awaiting unified bbench.v1 ingestion) | — | — | — | on disk | — | — | `ON DISK` | [`http-c10k.json`](results/v0.0.17/http-c10k.json) |
| [`regex`](benches/regex/) | Idiomatic safe | On disk (awaiting unified bbench.v1 ingestion) | — | — | — | on disk | — | — | `ON DISK` | [`regex.json`](results/v0.0.17/regex.json) |
| [`scheduler`](benches/scheduler/) | Idiomatic safe | On disk (awaiting unified bbench.v1 ingestion) | — | — | — | on disk | — | — | `ON DISK` | [`scheduler.json`](results/v0.0.17/scheduler.json) |
| [`workflows-10k`](benches/workflows-10k/) | Idiomatic safe | On disk (awaiting unified bbench.v1 ingestion) | — | — | — | on disk | — | — | `ON DISK` | [`workflows-10k.json`](results/v0.0.17/workflows-10k.json) |
| [`1brc`](benches/1brc/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`bob-3d`](benches/bob-3d/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`brotli`](benches/brotli/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`float-url`](benches/float-url/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`grep`](benches/grep/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`http`](benches/http/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`lossless`](benches/lossless/) | Idiomatic safe | Pending for 0.0.17 | — | — | — | pending | — | — | `PENDING` | [Separate results](benches/lossless/RESULTS.md) |
| [`markdown`](benches/markdown/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`ninja`](benches/ninja/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`order-book`](benches/order-book/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`parquet`](benches/parquet/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`pdf-toolkit`](benches/pdf-toolkit/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`proto`](benches/proto/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`reader-text-iteration`](benches/reader-text-iteration/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`related-post-gen`](benches/related-post-gen/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`smhasher3-hash`](benches/smhasher3-hash/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`svg-render`](benches/svg-render/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`temporal-mini`](benches/temporal-mini/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`toml`](benches/toml/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`tree-sitter`](benches/tree-sitter/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`wasm`](benches/wasm/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`wasm-opt`](benches/wasm-opt/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`wireguard`](benches/wireguard/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`yaml`](benches/yaml/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`zoekt`](benches/zoekt/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |
| [`zstd`](benches/zstd/) | Idiomatic safe | Pending (no receipt yet) | — | — | — | pending | — | — | `PENDING` | — |

### Compile-Scale (1,044,881 LOC Synthetic & Self-Build — Provisional)

Parsed directly from [`compile-scale.json`](results/v0.0.17/compile-scale.json) (custom `CLOCK_MONOTONIC` timer, sequential `n=1–3`, **not** `bbench.v1` — always provisional).

| Large-scale workflow | Blood | Cargo | Go | Blood vs Cargo | Trials (B/C) |
| :--- | ---: | ---: | ---: | ---: | :---: |
| `body_edit_leaf_check` | 77.84 ms | 541.2 ms | — | 6.95× | 3/3 |
| `body_edit_mid_check` | 80.53 ms | 7568 ms | — | 93.99× | 3/3 |
| `sig_edit_mid_break_check` | 455.8 ms | 573.7 ms | — | 1.26× | 3/3 |
| `body_edit_leaf_build_dev` | 9480 ms | 742.9 ms | 1458 ms | **0.08×** (12.8× slower) | 2/3 |
| `body_edit_mid_build_dev` | 11258 ms | 7374 ms | 2431 ms | **0.65×** (1.5× slower) | 3/3 |
| `body_edit_leaf_test_one` | 1056 ms | 667.3 ms | 1246 ms | **0.63×** (1.6× slower) | 3/3 |
| `cold_build_dev` | 37713 ms | 48205 ms | 34195 ms | 1.28× | 2/2 |
| `cold_build_release` | 62462 ms | 41805 ms | — | **0.67×** (1.5× slower) | 2/2 |
| `warm_noop_test` | 46.71 ms | 14182 ms | 427.4 ms | 303.60× | 3/3 |

> **Compile-scale caveats:** Strict 50-package **linear chain** (forces Cargo to check 26 crates serially on mid-chain edits); strictly monomorphic `u64` functions (no generics, traits, macros, or async); compares against **batch `cargo check --workspace`**, **not** `rust-analyzer`; `cold_build_dev` compares Blood without DWARF against Cargo with debuginfo (24.6 MiB vs 101.6 MiB); `warm_noop_test` ran `cargo test --workspace` without `--lib` (triggering 50 doctests); bare `blood lint` on mid edit: 13741 ms. `n=3` sequential trials (`n=1–2` cold/self-build) with **536.98 CPU-s** total timed VM steal (41,376 matrix + 12,322 self-build jiffies). **Self-build (`bootstrap_closure`, 1,581,180 non-blank / 1,690,402 total LOC):** cold `blood load .` 83257 ms, `body_edit_check` median 143.0 ms (`[109.4, 143.0, 389.3] ms`), `body_edit_build_dev` 24898 ms.

### Honest Losses & Trade-offs

- **`compile-scale (leaf body edit dev build)` — 0.08×** vs cargo build --offline (9480 ms vs 742.9 ms): n=2/3, steal 291/28 jiffies; Go 1458 ms.
- **`compile-scale (leaf single test)` — 0.63×** vs cargo test -p pkg_49 --lib (1056 ms vs 667.3 ms): n=3/3, steal 34/58 jiffies; Go 1246 ms.
- **`compile-scale (mid body edit dev build)` — 0.65×** vs cargo build --offline (11258 ms vs 7374 ms): n=3/3, steal 880/705 jiffies; Go 2431 ms.
- **`compile-scale (cold release build)` — 0.67×** vs cargo build --release (62462 ms vs 41805 ms): n=2/2, steal 10071/1781 jiffies.
- **`json (typed twitter)` — 0.72×** vs yyjson extract (pool) (48.35 ms vs 34.84 ms): 5.81× vs go-typed, 0.98× vs blood-typed-rel; 342.6M vs 323.4M insns.
- **`spectral-norm` — 0.83×** vs clang-23 c-o3 (394.5 ms vs 329.4 ms): Strict 1:1 eigenvalue power iteration (note: vs blood-release baseline, c-o3 is faster; blood-thin vs c-o3 is non-baseline).
- **`nbody` — 0.93×** vs clang-23 c-o3 (198.6 ms vs 185.5 ms): SoA [f64; 5] in both; 0.934× vs clang -O3 (0 vs 3 FMA).
- **`lz4 (block decompress)` — 0.94×** vs liblz4 1.10.0 (1116 ms vs 1046 ms): 5.85B vs 5.97B insns.
- **`lz4 (frame compress)` — 0.95×** vs liblz4 1.10.0 (1190 ms vs 1128 ms): 5.83B vs 5.40B insns.
- **`lz4 (frame decompress)` — 0.96×** vs liblz4 1.10.0 (981.2 ms vs 938.9 ms): 3.89B vs 3.94B insns.
- **Scope caveats (`*`) & measured-receipt metadata:** `image`† uses deterministic synthetic 4K fixtures and links Ubuntu 24.04 distro `libpng`/`libjpeg-turbo`/`libwebp` (0 `%zmm` verified; Blood is `x86-64-v3`); encode rows (`*`) compare default presets (PNG photo 4K: 10,022,933 vs 11,194,344 B (-10.46%); WebP VP8L UI 4K: 2,436 vs 2,700 B (-9.78%); JPEG 4:2:0 q85: 1,229,263 B (bit-identical)) (note: `v0.0.17` `libpng` encoded RGBA8 while Blood auto-stripped opaque alpha to RGB8; fixed in `benches/image/c/main.c` for `v0.1.0`); `zlib` compiles `libdeflate` with AVX-512/AVX-VNNI/VPCLMULQDQ disabled for matched `x86-64-v3` 0 `%zmm` (L1: 76,697,134 vs 73,503,064 B (+4.35%); L6: 66,789,619 vs 67,510,056 B (-1.07%); L9: 65,153,365 vs 66,715,157 B (-2.34%)); `json` compiles `simdjson` with AVX-512 `icelake` disabled (0 `%zmm`), and process peak RSS is unadjusted for runtime libraries (`libstdc++.so.6` vs `libc.so.6` only; `peak_rss_floor_bytes` not recorded); `v0.0.17` receipt predates the FNV-1a-64 key/string byte-hash upgrade; `compile-scale`*† uses a 50-package linear chain of monomorphic `u64` functions against batch `cargo check` (not `rust-analyzer`), `n=1–3` sequential trials, no DWARF on Blood dev builds; measured A/A controls (5 suites): widest 95% CI `[0.860, 1.093]` on `zlib`; noisy A/A: `zlib`.
- **PMU counters & host load:** Hardware PMU counters (`instructions:u`) are recorded on 5/6 measured headline suites (`clbg-kernels`, `image`, `json`, `lz4`, `zlib`). Measured suites with any receipt above load 1.0: none.

<details>
<summary><strong>Full sub-workload breakdown (41 measured rows)</strong></summary>

| Suite | Workload | Tier | Blood | Rival | Relative | Verdict | Parity | Notes |
| :--- | :--- | :--- | ---: | ---: | ---: | :--- | :---: | :--- |
| `compile-scale (warm no-op test)`\*† | 1.045M LOC — warm no-op test (Cargo ran without --lib; 50 doctests) | Idiomatic safe | 46.71 ms | 14182 ms (cargo test --workspace) | 304× | provisional | `PASS (file digest)` | n=3/3, steal 10/1203 jiffies; Go 427.4 ms. |
| `compile-scale (mid body edit check)`\*† | 1.045M LOC (50-pkg linear chain) — warm mid body edit check | Idiomatic safe | 80.53 ms | 7568 ms (cargo check --workspace) | 94.0× | provisional | `PASS (file digest)` | n=3/3, steal 1/171 jiffies. |
| `image (WebP VP8L enc 4K)`\*† | 3840×2160 raw RGBA8 × 5 — lossless WebP (2.44 vs 2.70 KB, -9.8%; fast vs default) | Idiomatic safe | 84.70 ms | 1208 ms (libwebp 1.3.2) | **14.3×** | qualified faster | `PASS (stdout)` | 412.0M vs 10.12B insns. |
| `image (PNG enc photo 4K)`\*† | 3840×2160 raw RGBA8 × 1 — PNG encode (10.02 vs 11.19 MB, -10.5%; default presets) | Idiomatic safe | 305.6 ms | 3870 ms (libpng 1.6.43) | **12.7×** | qualified faster | `PASS (stdout)` | 2.10B vs 14.57B insns. |
| `compile-scale (leaf body edit check)`\*† | 1.045M LOC (50-pkg linear chain) — warm leaf body edit check | Idiomatic safe | 77.84 ms | 541.2 ms (cargo check --workspace) | 6.95× | provisional | `PASS (file digest)` | n=3/3, steal 0/20 jiffies. |
| `image (PNG dec UI 4K)`† | 3840×2160 UI PNG × 5 — decode | Idiomatic safe | 124.1 ms | 540.3 ms (libpng 1.6.43) | **4.35×** | qualified faster | `PASS (stdout)` | 348.8M vs 2.61B insns. |
| `image (PNG dec photo 4K)`† | 3840×2160 photo PNG × 5 — decode | Idiomatic safe | 272.1 ms | 882.2 ms (libpng 1.6.43) | **3.24×** | qualified faster | `PASS (stdout)` | 1.76B vs 5.15B insns. |
| `zlib (compress L1)` | Silesia-12 (211.9 MB) — zlib compress L1 (76.70 vs 73.50 MB, +4.3%) | Idiomatic safe | 685.2 ms | 1206 ms (libdeflate (x86-64-v3)) | **1.76×** | dir. faster (expl.) | `PASS (stdout)` | 3.72B vs 6.38B insns. |
| `json (stream gsoc)` | gsoc-2018.json — stream tier (std.json.Pull vs simdjson OD) | Idiomatic safe | 17.57 ms | 25.14 ms (simdjson OD (reuse)) | **1.43×** | qualified faster | `PASS (stdout)` | 13.6× vs go-decoder, 1.01× vs blood-pull-rel, RSS 5.11 vs 9.74 MiB (unadjusted); 142.8M vs 186.5M insns. |
| `zlib (compress L6)` | Silesia-12 (211.9 MB) — zlib compress L6 (66.79 vs 67.51 MB, -1.1%) | Idiomatic safe | 1826 ms | 2517 ms (libdeflate (x86-64-v3)) | **1.38×** | dir. faster (expl.) | `PASS (stdout)` | 14.68B vs 18.66B insns. |
| `json (typed canada)` | canada.json — typed tier (@derive(std.Json) vs yyjson) | Idiomatic safe | 37.04 ms | 49.95 ms (yyjson extract (pool)) | 1.35× | inconclusive | `PASS (stdout)` | 9.91× vs go-typed, 1.13× vs blood-typed-rel; 544.5M vs 723.0M insns. |
| `zlib (compress L9)` | Silesia-12 (211.9 MB) — zlib compress L9 (65.15 vs 66.72 MB, -2.3%) | Idiomatic safe | 3995 ms | 5375 ms (libdeflate (x86-64-v3)) | **1.35×** | dir. faster (expl.) | `PASS (stdout)` | 28.26B vs 49.04B insns. |
| `image (JPEG 4:2:0 enc 4K)`† | 3840×2160 raw RGBA8 × 10 — JPEG 4:2:0 q85 (1.23 vs 1.23 MB, exact) | Idiomatic safe | 259.5 ms | 347.0 ms (libjpeg-turbo 2.1.5) | 1.34× | inconclusive | `PASS (stdout)` | 1.82B vs 2.16B insns. |
| `image (WebP VP8L dec 4K)`† | 3840×2160 UI VP8L × 10 — decode | Idiomatic safe | 184.0 ms | 245.9 ms (libwebp 1.3.2) | **1.34×** | qualified faster | `PASS (stdout)` | 531.5M vs 1.57B insns. |
| `json (typed citm)` | citm_catalog.json — typed tier (@derive(std.Json) vs yyjson) | Idiomatic safe | 22.30 ms | 28.55 ms (yyjson extract (pool)) | **1.28×** | qualified faster | `PASS (stdout)` | 8.45× vs go-typed, 1.03× vs blood-typed-rel; 228.4M vs 325.6M insns. |
| `compile-scale (cold dev build)`\*† | 1.045M LOC — cold dev build (Blood no DWARF vs Cargo debuginfo) | Idiomatic safe | 37713 ms | 48205 ms (cargo build --offline) | 1.28× | provisional | `PASS (file digest)` | n=2/2, steal 3629/2743 jiffies; Go 34195 ms. |
| `json (stream canada)` | canada.json — stream tier (std.json.Pull vs simdjson OD) | Idiomatic safe | 62.02 ms | 79.19 ms (simdjson OD (reuse)) | **1.28×** | qualified faster | `PASS (stdout)` | 6.82× vs go-decoder, 1.07× vs blood-pull-rel, RSS 4.16 vs 6.97 MiB (unadjusted); 714.2M vs 865.9M insns. |
| `zlib (decompress Silesia)` | Silesia-12 (211.9 MB) × 3 — zlib decompress | Idiomatic safe | 945.8 ms | 1204 ms (libdeflate (x86-64-v3)) | **1.27×** | dir. faster (expl.) | `PASS (stdout)` | 5.83B vs 5.75B insns. |
| `json (DOM gsoc)` | gsoc-2018.json — DOM tier (std.json.Doc vs yyjson) | Idiomatic safe | 23.32 ms | 29.57 ms (yyjson (notrim)) | 1.27× | inconclusive | `PASS (stdout)` | 1.19× vs simdjson-dom-reuse, 18.6× vs go-json, 1.01× vs blood-doc-rel; 175.2M vs 270.8M insns. |
| `compile-scale (mid sig-break check)`\*† | 1.045M LOC (50-pkg linear chain) — warm mid breaking sig edit | Idiomatic safe | 455.8 ms | 573.7 ms (cargo check --workspace) | 1.26× | provisional | `PASS (file digest)` | n=3/3, steal 1/6 jiffies. |
| `image (JPEG 4:2:0 dec 4K)`† | 3840×2160 photo JPEG 4:2:0 × 10 — decode | Idiomatic safe | 257.6 ms | 316.2 ms (libjpeg-turbo 2.1.5) | **1.23×** | qualified faster | `PASS (stdout)` | 1.60B vs 2.31B insns. |
| `json (stream citm)` | citm_catalog.json — stream tier (std.json.Pull vs simdjson OD) | Idiomatic safe | 29.48 ms | 35.56 ms (simdjson OD (reuse)) | **1.21×** | qualified faster | `PASS (stdout)` | 7.11× vs go-decoder, 1.00× vs blood-pull-rel, RSS 3.72 vs 5.87 MiB (unadjusted); 272.4M vs 302.1M insns. |
| `json (DOM citm)` | citm_catalog.json — DOM tier (std.json.Doc vs yyjson) | Idiomatic safe | 30.17 ms | 35.68 ms (yyjson (notrim)) | 1.18× | inconclusive | `PASS (stdout)` | 1.05× vs simdjson-dom-reuse, 26.5× vs go-json, 1.10× vs blood-doc-rel; 284.1M vs 349.3M insns. |
| `json (DOM canada)` | canada.json — DOM tier (std.json.Doc vs yyjson) | Idiomatic safe | 50.51 ms | 57.30 ms (yyjson (notrim)) | 1.13× | inconclusive | `PASS (stdout)` | 1.34× vs simdjson-dom-reuse, 20.6× vs go-json, 1.15× vs blood-doc-rel; 693.4M vs 853.4M insns. |
| `binary-trees` | N=16 (CLBG) | Strict 1:1 | 289.4 ms | 315.9 ms (clang-23 c-o3) | 1.09× | inconclusive | `PASS (stdout)` | Direct recursive enum (24 B Node cell via std/rt_slab vs C 16 B raw malloc; 9.4 MiB vs 10.0 MiB RSS). |
| `json (stream twitter)` | twitter.json — stream tier (std.json.Pull vs simdjson OD) | Idiomatic safe | 28.95 ms | 31.01 ms (simdjson OD (reuse)) | 1.07× | inconclusive | `PASS (stdout)` | 11.3× vs go-decoder, 0.99× vs blood-pull-rel, RSS 2.66 vs 4.70 MiB (unadjusted); 277.4M vs 290.9M insns. |
| `fannkuch-redux` | N=10 (CLBG) | Strict 1:1 | 222.0 ms | 235.5 ms (clang-23 c-o3) | 1.06× | inconclusive | `PASS (stdout)` | Strict 1:1 permutation flips. |
| `json (DOM twitter)` | twitter.json — DOM tier (std.json.Doc vs yyjson) | Idiomatic safe | 30.55 ms | 31.54 ms (yyjson (notrim)) | 1.03× | inconclusive | `PASS (stdout)` | 1.03× vs simdjson-dom-reuse, 29.9× vs go-json, 1.12× vs blood-doc-rel; 276.7M vs 304.9M insns. |
| `mandelbrot` | N=4,000 (CLBG) | Strict 1:1 | 1001 ms | 1023 ms (clang-23 c-o3-nofma) | 1.02× | inconclusive | `PASS (stdout)` | C requires -ffp-contract=off to match IEEE-754 boundary pixels; byte-identical 2 MB PBM. |
| `lz4 (block compress)` | Silesia-12 (211.9 MB) × 3 — raw block encode (100.88 vs 100.88 MB, exact) | Idiomatic safe | 1328 ms | 1343 ms (liblz4 1.10.0) | 1.01× | inconclusive | `PASS (stdout)` | 8.41B vs 8.12B insns. |
| `image (WebP VP8 dec 4K)`† | 3840×2160 photo VP8 × 5 — decode | Idiomatic safe | 397.9 ms | 398.6 ms (libwebp 1.3.2) | 1.00× | inconclusive | `PASS (stdout)` | 2.63B vs 3.04B insns. |
| `lz4 (frame decompress)` | Silesia-12 (211.9 MB) × 5 — Frame v1.6.4 decode | Idiomatic safe | 981.2 ms | 938.9 ms (liblz4 1.10.0) | 0.96× | inconclusive | `PASS (stdout)` | 3.89B vs 3.94B insns. |
| `lz4 (frame compress)` | Silesia-12 (211.9 MB) × 2 — Frame v1.6.4 encode (100.93 vs 100.93 MB, +72 B) | Idiomatic safe | 1190 ms | 1128 ms (liblz4 1.10.0) | 0.95× | inconclusive | `PASS (stdout)` | 5.83B vs 5.40B insns. |
| `lz4 (block decompress)` | Silesia-12 (211.9 MB) × 10 — raw block decode | Idiomatic safe | 1116 ms | 1046 ms (liblz4 1.10.0) | 0.94× | inconclusive | `PASS (stdout)` | 5.85B vs 5.97B insns. |
| `nbody` | N=5,000,000 (CLBG) | Strict 1:1 | 198.6 ms | 185.5 ms (clang-23 c-o3) | 0.93× | inconclusive | `PASS (stdout)` | SoA [f64; 5] in both; 0.934× vs clang -O3 (0 vs 3 FMA). |
| `spectral-norm` | N=2,500 (CLBG) | Strict 1:1 | 394.5 ms | 329.4 ms (clang-23 c-o3) | **0.83×** | dir. slower | `PASS (stdout)` | Strict 1:1 eigenvalue power iteration (note: vs blood-release baseline, c-o3 is faster; blood-thin vs c-o3 is non-baseline). |
| `json (typed twitter)` | twitter.json — typed tier (@derive(std.Json) vs yyjson) | Idiomatic safe | 48.35 ms | 34.84 ms (yyjson extract (pool)) | 0.72× | inconclusive | `PASS (stdout)` | 5.81× vs go-typed, 0.98× vs blood-typed-rel; 342.6M vs 323.4M insns. |
| `compile-scale (cold release build)`\*† | 1.045M LOC — cold release build | Idiomatic safe | 62462 ms | 41805 ms (cargo build --release) | 0.67× | provisional | `PASS (file digest)` | n=2/2, steal 10071/1781 jiffies. |
| `compile-scale (mid body edit dev build)`\*† | 1.045M LOC (50-pkg linear chain) — warm mid dev build | Idiomatic safe | 11258 ms | 7374 ms (cargo build --offline) | 0.65× | provisional | `PASS (file digest)` | n=3/3, steal 880/705 jiffies; Go 2431 ms. |
| `compile-scale (leaf single test)`\*† | 1.045M LOC (50-pkg linear chain) — warm leaf single test | Idiomatic safe | 1056 ms | 667.3 ms (cargo test -p pkg_49 --lib) | 0.63× | provisional | `PASS (file digest)` | n=3/3, steal 34/58 jiffies; Go 1246 ms. |
| `compile-scale (leaf body edit dev build)`\*† | 1.045M LOC (50-pkg linear chain) — warm leaf dev build | Idiomatic safe | 9480 ms | 742.9 ms (cargo build --offline) | 0.08× | provisional | `PASS (file digest)` | n=2/3, steal 291/28 jiffies; Go 1458 ms. |

</details>
<!-- bench:end -->

## Layout

```text
blood-benchmarks/
├── workspace.blood          # pinned Blood toolchain version and tools/ workspace
├── package.lock             # locked Blood package dependencies for tools/
├── tools/                   # pure-Blood CI checks (Python ratchet, JSON, unsafe/FFI, TOML)
├── benches/<name>/          # self-contained benchmark with package.blood + bench.toml
├── harness/
│   ├── run.sh               # thin wrapper around bbench (--hw --max-load 0.5 --lock --json)
│   ├── gen_charts.py        # zero-dep Python 3 chart-spec generator (renders PNGs with the chart CLI)
│   ├── gen_site.py          # zero-dep Python 3 generator for README.md and site/index.html
│   └── validate_receipts.py # zero-dep CI validator for receipt JSON, parity & chart invariants
├── results/<version>/       # immutable JSON receipts
├── site/index.html          # generated static dark-mode showcase
├── site/charts/             # generated chart specs (*.json) and 2x dark PNGs
└── METHODOLOGY.md           # fairness rules & submission guide
```

## Quickstart: Verify & Reproduce

> **Toolchain note:** [`workspace.blood`](workspace.blood) pins `toolchain: "0.0.29"` (the [`anomalyco/blood` `v0.0.29`](https://github.com/anomalyco/blood/releases/tag/v0.0.29) public release tarball). The pure-Blood checks and Steps 2-3 require `blood` and `clang` (plus `jq` for `benches/lossless/verify.sh` and `BLOOD_SRC` for repository-backed suites); the remaining `harness/*.py` scripts require Python 3.11+ while they are migrated to Blood.

### 1. Verify committed receipts, charts, and site

```sh
blood run tools.python_files.main
blood run tools.check_repo.main -- all
python3 -B harness/gen_charts.py --check
python3 -B harness/gen_site.py --check
python3 -B harness/validate_receipts.py
bash benches/lossless/verify.sh
```

### 2. Build and verify a standalone suite (requires `blood` and `clang`)

```sh
cd benches/clbg-kernels/fannkuch-redux
blood build --release fannkuch_redux.main -o /tmp/fk-blood
${CC:-clang} -O3 -march=x86-64-v3 c/main.c -o /tmp/fk-c
diff -u <(/tmp/fk-blood 10) <(/tmp/fk-c 10) && echo 'exact parity OK'
```

### 3. Record a receipt and regenerate charts/site

```sh
# Record a receipt with pinned methodology flags (set BBENCH=/path/to/bbench if not on PATH)
harness/run.sh results/v0.0.17/my-bench.json -n blood './blood-bin' -n rival './rival-bin'

# Regenerate chart specs (zero-dep; add --render with --chart PATH or CHART_BIN to render PNGs)
python3 harness/gen_charts.py

# Regenerate README.md and site/index.html from results/
python3 harness/gen_site.py
```

### Suites requiring `BLOOD_SRC` / external repos (25/42)

Of 42 suites, **25** declare `blood_repo_dep = true` or `external_wrapper = true` in `bench.toml` and need a local `anomalyco/blood` checkout (passed via `BLOOD_SRC` or `BLOOD_REPO`; e.g. `benches/json/blood` depends on `bench/jsonbench/` and is staged by `benches/json/run.sh`):

<details><summary>List of suites requiring `BLOOD_SRC` / external repos</summary>

`1brc`, `blood-test`, `brotli`, `bsqlite`, `bvr41`, `cli-suite`, `compile-scale`, `csv`, `grep`, `http`, `http-c10k`, `image`, `json`, `lossless`, `lz4`, `markdown`, `proto`, `regex`, `scheduler`, `toml`, `wasm`, `workflows-10k`, `yaml`, `zlib`, `zstd`

</details>
