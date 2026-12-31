# `zlib` — DEFLATE / zlib Compression & Decompression (`std.compress.deflate`)

> **Historical `v0.0.12` note (superseded):** The `v0.0.12` `1.52×` headline win described below is withdrawn and superseded by the full Silesia-12 paired `bbench.v1` receipts (latest: `results/v0.0.17/zlib.json`, `exploratory` shared-VM tier; note its A/A control was `Noisy` `[0.860, 1.093]` and `libdeflate` was built with AVX-512 disabled — an unrestricted rerun on quiet hardware is planned for `v0.1.0`). The sections below record the archived `v0.0.12` withdrawal rationale.
>
> The previously advertised **`1.52×`** win (Silesia warm zlib decompression vs `libdeflate-clang-v3`) is **withdrawn** and must not be counted as a win. The former `v0.0.12` `zlib.json` archive (since removed; superseded by `results/v0.0.15/` through `results/v0.0.17/`) was a custom summary JSON, not a `bbench.v1` receipt, with **no output digests (`NO DIGEST`), no raw samples, no run counts, no host metadata, no `load_1m`, no compiler/flag records, and no paired statistical verdicts**. In addition, the rival drivers, rival versions, pinned corpus manifests, and runner script are not yet published in this repository. All numbers below are archived and directional only until a full quiet **`v0.0.13`** rerun is completed.

## What is in this directory

- `blood/package.blood` — `zdriver` (`entry: "zdriver.main"`, zero `unsafe`, wraps `std.compress.deflate`).
- `blood/main.blood` — Blood benchmark driver (`0` non-comment `unsafe` tokens). Note: line 63 references `drivers/main.c`, which is **not** committed here yet.
- `bench.toml` — suite metadata and withdrawal status.
- `BUILD.md` — this file.

**Not yet published (blocks external reproduction):**
- Rival C/Rust driver sources (`drivers/main.c`, etc.), pinned versions, and exact build flags.
- Pinned Silesia and Canterbury corpus SHA-256 manifests and fetch/preparation recipe.
- `run.sh` (reproducible benchmark harness).

## Why the `v0.0.12` archive is unqualified

1. **Missing receipt metadata & parity digests:** The former `v0.0.12` summary contained only `compress`, `decompress`, and `per_file_silesia` (`[]`, empty). There are no digests (`NO DIGEST`), violating the "parity before timing" contract, and no raw samples, host CPU/OS, `load_1m`, compiler version, flags, run count, or paired intervals.
2. **Large unflagged noise:** `median_spread_pct` on `compress` rows was commonly `15-45%` (reaching `45.78%` on `libdeflate-clang-v3-novnni` Silesia fresh zlib L1; Silesia warm L6 `blood-v012`: `17.74%` for `zlib`, `38.59%` for `raw`). `decompress` rows recorded no spread metric at all.
3. **Internal contradictions in the archived data:**
   - `blood-v012` Silesia L6 `zlib` reports `144.108 MiB/s` in a fresh process vs `130.878 MiB/s` warm.
4. **Per-row build selection:** The previously reported L9 `2.23×` row used `blood-v012-ltofull` (`68.975 MiB/s`), while default `blood-v012` gave `1.78×` (`54.959 MiB/s`). Meanwhile `blood-v012-ltofull` was slower than `blood-v012` at L1 (`444.772` vs `507.347 MiB/s`), L6 (`123.999` vs `130.878 MiB/s`), and Silesia warm zlib decompress (`1,702.991` vs `1,839.134 MiB/s`). Both builds are shown side-by-side below; the `v0.0.13` rerun will predeclare one fixed build across all rows.
5. **Timer & output-buffer setup (correcting the cold-start claim):** `blood/main.blood` brackets only `code_one()` with `std.sys.Clock.now()` (lines 92 and 101) — **after** process startup, scratch allocation, empty-input warmup, and `std.sys.Fs.read(path)`. Process startup is outside the timed region, so prior wording blaming "process cold-start overhead" for the Canterbury fresh-process losses is inaccurate. However, for warm multi-file runs (`args.len() > 4`), `blood/main.blood` pre-faults a `64 MiB` (`67,108,864 B`) output buffer via `Vec.filled<u8>(ROOM, 1u8)` + `clear()`, whereas for fresh single-file runs (`args.len() <= 4`) it uses `Vec.with_capacity_u8(ROOM)` without pre-faulting. First-touch page faults are a plausible explanation for the fresh-process drop, but the archive does not test it, and whether the missing rival drivers pre-fault identically cannot be verified yet.
6. **Level numbers are not equal compression effort:** On Silesia warm zlib (`15,537,726 B` raw), L1 `blood-v012` outputs larger files (`33.43%`, `5,194,730 B`) than `libdeflate-clang-v3` (`32.86%`, `5,105,245 B`), whereas at L6 (`28.75%` vs `29.24%`) and L9 (`27.97%` vs `28.70%`) Blood compresses slightly tighter. Speed must be reported alongside output bytes/ratio as a curve.
7. **Previously omitted loss:** Canterbury fresh-process zlib decompression is a **`0.82×`** loss (`0.8222×` for `blood-v012`, `0.8520×` for `blood-v012-ltofull` vs `libdeflate-clang-v3`) and is included in full below alongside the other archived rows.

## Archived `v0.0.12` numbers (UNQUALIFIED — NOT claimed wins)

All figures below were copied verbatim from the removed `v0.0.12` custom summary (no digests, no raw samples, no paired verdicts) and are kept here solely to document the withdrawal.

### Decompression (`geomean_all_mibs`, `NO DIGEST`, no spread recorded)

| Corpus | Process | Format | `blood-v012` (MiB/s) | `blood-v012-ltofull` (MiB/s) | `libdeflate-clang-v3` (MiB/s) | `blood-v012` vs `libdeflate` | Status |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- |
| Silesia | warm | zlib | 1,839.134 | 1,702.991 | 1,210.568 | 1.52× (1.5192×) | `UNQUALIFIED` (withdrawn headline) |
| Silesia | fresh | zlib | 934.682 | 945.240 | 726.137 | 1.29× (1.2872×) | `UNQUALIFIED` |
| Silesia | warm | raw | 1,950.716 | 1,847.219 | 1,242.616 | 1.57× (1.5698×) | `UNQUALIFIED` |
| Canterbury | warm | zlib | 910.316 | 911.670 | 733.057 | 1.24× (1.2418×) | `UNQUALIFIED` |
| **Canterbury** | **fresh** | **zlib** | **462.380** | **479.175** | **562.390** | **0.82× (0.8222×)** | **`UNQUALIFIED` (loss vs libdeflate)** |
| Canterbury | warm | raw | 957.630 | 948.297 | 762.728 | 1.26× (1.2555×) | `UNQUALIFIED` |

### Selected compression rows (`geomean_mibs`, `NO DIGEST`, high spread)

| Corpus | Process | Format | Level | `blood-v012` (MiB/s / spread) | `blood-v012-ltofull` (MiB/s / spread) | `libdeflate-clang-v3` (MiB/s / spread) | Ratio (Blood / libdeflate) | `blood-v012` vs `libdeflate` |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- | ---: |
| Silesia | warm | zlib | 1 | 507.347 (6.89%) | 444.772 (22.20%) | 281.711 (17.79%) | 33.43% / 32.86% | 1.80× (1.8009×) |
| Silesia | warm | zlib | 6 | 130.878 (17.74%) | 123.999 (19.59%) | 87.524 (2.21%) | 28.75% / 29.24% | 1.50× (1.4953×) |
| Silesia | warm | raw | 6 | 133.251 (38.59%) | 121.750 (20.78%) | 85.705 (13.10%) | 28.75% / 29.24% | 1.55× (1.5548×) |
| Silesia | fresh | zlib | 6 | 144.108 (9.59%) | 101.261 (30.41%) | 83.568 (27.64%) | 28.75% / 29.24% | 1.72× (1.7244×) |
| Silesia | warm | zlib | 9 | 54.959 (25.64%) | 68.975 (18.59%) | 30.890 (13.00%) | 27.97% / 28.70% | 1.78× (1.7792×) |
| Canterbury | fresh | zlib | 6 | 67.230 (35.73%) | 67.215 (14.45%) | 84.466 (10.39%) | 24.59% / 25.68% | 0.80× (0.7960×) |

## Requirements for the `v0.0.13` rerun

1. Publish all rival drivers (including `drivers/main.c`), pinned versions, and exact compiler flags (`-O3 -march=x86-64-v3`, `-C target-cpu=x86-64-v3`, etc.).
2. Commit pinned Silesia and Canterbury corpus SHA-256 manifests and a reproducible `run.sh`.
3. Match output-buffer preparation (pre-faulted vs untouched) identically across Blood and all rivals.
4. Verify round-trip correctness and exact decompressed BLAKE3/SHA-256 digests for every codec and level.
5. Run interleaved under `bbench --hw --lock --order abba --runs 10 --warmup 3 --max-load 0.5` with `taskset` pinning, saving raw samples, host metadata, `load_1m`, and paired statistical verdicts.
6. Use one predeclared fixed Blood build across all rows (no per-row picking) and report compressed bytes/ratio alongside speed.