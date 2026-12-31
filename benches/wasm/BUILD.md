# Wasm32 Duel — Freestanding Blood vs Rust (`wasm32-unknown-unknown`)

Pinned thin wrapper for the 6-workload freestanding `wasm32-unknown-unknown` Blood-vs-Rust duel (`bench/wasm/`) in `anomalyco/blood` at `bcacd7b04e26af0800db9f49193a6f3a68c6b8b5` (`v0.0.16`), driven by `run.mjs` on Node (V8) and Bun (JSC).

> **Scope note:** This suite measures freestanding `wasm32-unknown-unknown` guest kernels compiled from Blood vs Rust. It is distinct from [`benches/wasm-opt/`](../wasm-opt/) (the native `bwasmopt` validator, stripper, and optimizer).

> **Source note:** Blood sources (`std`, `pkg/csv`, `pkg/regex`, `bench/wasm/blood`) and the Rust rival crate are not vendored here; pass `BLOOD_SRC=/path/to/blood` to `./run.sh`.

> **Status:** Pending a fresh `v0.0.16` receipt under `results/`. The upstream README withdrew its earlier 2026-12-09 speed tables as unverified; zero performance numbers are copied here.

## Quick start

```sh
# Build both wasm32 modules and run run.mjs on Node (V8) and Bun (JSC)
BLOOD_SRC=/path/to/blood ./run.sh

# Run with explicit output directory (writes wasm-duel-node.json, wasm-duel-bun.json, report-*.md)
BLOOD_SRC=/path/to/blood OUT=out/wasm ./run.sh

# Override tool paths
BLOOD_SRC=/path/to/blood BLOOD=/path/to/blood RUSTC=rustc NODE=node BUN=bun ./run.sh
```

`run.sh` never mutates `BLOOD_SRC`. It stages:
- a temporary Blood workspace (`std`, `pkg/csv`, `pkg/regex`, `pkg/verify`, `bench/wasm/blood`) because `bench/wasm/blood` is not listed in the root `workspace.blood` by default,
- a temporary copy of `bench/wasm/rust/` for `cargo build --release --target wasm32-unknown-unknown`, and
- a temporary runner directory (`run.mjs`, `expected.tsv`, `fixtures/SHA256SUMS`) so `run.mjs` writes generated fixtures and reports inside `data/generated/`.

If `BLOOD_SRC` is unset, `run.sh` clones `anomalyco/blood` at `bcacd7b04e26af0800db9f49193a6f3a68c6b8b5` into `data/generated/blood`.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `BLOOD_SRC` | *(unset; clones pinned commit)* | Existing checkout of `anomalyco/blood` |
| `BLOOD` | `blood` | Blood compiler binary (`0.0.16`) |
| `RUSTC` | `rustc` | Rust compiler binary (passed to `cargo build`) |
| `CARGO` | `cargo` | Cargo binary for building `bench/wasm/rust` |
| `NODE` | `node` | Node.js binary (V8 engine) |
| `BUN` | `bun` | Bun binary (JSC engine) |
| `OUT` | `out` | Output directory (or `.json` path when targeting a single runtime) |

At least one of `NODE` or `BUN` must be installed and executable.

## Prerequisites

- `blood` `0.0.16` plus `clang-23` and `wasm-ld` (for `--cdylib --target wasm32-unknown-unknown`)
- `rustc` / `cargo` with the `wasm32-unknown-unknown` target installed (`rustup target add wasm32-unknown-unknown`)
- `node` (V8) and/or `bun` (JSC)

## Build flags

- **Blood:** `blood build bench.wasm.root --cdylib --target wasm32-unknown-unknown -o blood_bench.wasm` — zero `unsafe`, zero `.copy()`, zero host imports, default overflow traps (explicit `@overflow(wrap)` on FNV-1a fold and wrapping helpers), `--stack-first -zstack-size=1048576`.
- **Rust:** `cargo build --release --target wasm32-unknown-unknown` using the pinned `Cargo.lock` and `.cargo/config.toml` (`opt-level=3`, `lto=fat`, `codegen-units=1`, `panic=abort`, `strip=symbols`, `-C target-feature=+simd128`, `--stack-first`, `-zstack-size=1048576`; 3 `unsafe` blocks strictly outside kernels for `bench_alloc`/`bench_free`/slice FFI).
- Neither binary runs `wasm-opt`.

## The six workloads & `expected.tsv` parity

`run.mjs` checks every workload's payload checksum (`iters = 1, seed = 0`) and fixture byte length against `bench/wasm/expected.tsv`, plus the per-sample FNV-1a fold across all warmups and timed samples:

| # | Workload | Fixture | Bytes | Pinned `expected.tsv` checksum | Notes |
| --- | --- | --- | ---: | --- | --- |
| 1 | `csv_parse` | `csv_18k.csv` | `881,124` | `13248063396657084256` | `csv.fold_all` vs hand-written RFC 4180 span walk |
| 2 | `csv_count` | `csv_18k.csv` | `881,124` | `17577162451458092539` | `csv.scan_all` (SIMD 64B masks) vs hand-written counter |
| 3 | `regex_teddy` † | `regex_corpus.txt` | `4,670,098` | `16875476589529824599` | Asymmetric (`v128` Teddy vs scalar `aho-corasick`); excluded from wins |
| 4 | `json_ndjson` | `ndjson_64k.ndjson` | `6,143,230` | `1914450096090144537` | `std.json.Framer` + `decode_bytes` vs `serde_json::from_slice` |
| 5 | `blake3_4mb` | `rand_4mb.bin` | `4,194,304` | `10519852384278614064` | Equal-SIMD (`std.hash.blake3` vs `blake3` `wasm32_simd`) |
| 6 | `sha256_4mb` | `rand_4mb.bin` | `4,194,304` | `4850105615561900680` | `std.crypto.sha256` vs `sha2` (scalar on wasm32) |

*(Note: verify `expected.tsv` SHA-256 `d05364542fe655769a6de19b42648840766a4c1bc9d61523fe6a3bb8879d284a`; all 6 workload checksums are checked verbatim by `run.sh` and `run.mjs` against `expected.tsv`.)*

## Anti-cheat & parity gates (`run.mjs`)

1. Fixture bytes match `fixtures/SHA256SUMS` (regenerated deterministically when absent).
2. Zero host imports (`WebAssembly.Module.imports(mod).length === 0`) on both modules.
3. No `name` custom section (both stripped).
4. Both export `memory` and all six kernels; fixtures are copied once outside the timed loop.
5. Blood and Rust module SHA-256 digests differ (refuses self-comparison).
6. Both payload checksums match each other and `expected.tsv`.
7. Every warmup and timed sample matches the FNV-1a fold recomputed in JS.
8. 21 ABBA-interleaved samples (`blood, rust, rust, blood`) of `>= 25 ms` after 5 warmups.
9. Liveness: `T(10 × iters) / T(iters) ∈ [8.5, 11.5]` independently for each module.
10. Sizes are measured on the exact executed bytes (raw and `gzip -9 -n`); no `wasm-opt`.
11. Zero benchmark-only compiler path; Blood calls shipping `pkg/csv`, `pkg/regex`, `std/json`, `std/hash`, and `std/crypto`.

## Optional resolver stack regression probe

Inside `BLOOD_SRC`, `bench/wasm/resolver-probe/run.mjs` verifies the 1 MiB wasm stack on the parse→resolve path:

```sh
BLOOD=/path/to/blood node bench/wasm/resolver-probe/run.mjs
```
