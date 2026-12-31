# Cross-Language Compile-Time & Workflow Suite

Self-contained compile-time, incremental-edit, peak compile RSS, binary size, and single-core runtime suite comparing zero-`unsafe` **Blood** against **Rust** (`rustc` and `cargo`), **C** (`clang`), and **Go** across 5 matched workloads.

> **Repository boundary:** `anomalyco/blood`'s `bench/compiler-perf/` remains the fast Blood-vs-Blood per-PR regression ratchet. This suite (`benches/compile-time/`) is the per-release cross-language source of truth.

> **Status:** Pending its first locked receipt under `results/`. Zero performance numbers are published here.

## Quick start

```sh
# Full run (3 compile runs, 5 runtime runs pinned to core 2, BLOOD_CPU=x86-64-v3)
BLOOD_CPU=x86-64-v3 ./run.sh --compile-runs 3 --runs 5 --core 2

# Specify a Blood compiler binary and output path
./run.sh --blood /path/to/blood --compile-runs 3 --runs 5 --core 2 --out out/compile-time.json

# Compile-only subset (skip runtime execution loops)
./run.sh --blood /path/to/blood --workflows cold-dev,check,warm-semantic-edit --workloads hello --skip-runtime
```

`run.sh` is a thin POSIX wrapper that defaults `BLOOD_CPU=x86-64-v3` and executes `python3 run.py "$@"`. Missing rival toolchains are skipped automatically; pass `--langs` to restrict the run (for example `--langs blood,rust`).

## CLI options

| Flag | Default | Purpose |
| --- | --- | --- |
| `--blood PATH` | `$BLOOD` or `blood` on `PATH` | Blood compiler binary (`0.0.16`) |
| `--blood-std DIR` | `$BLOOD_STD_STORE` or sibling `std-store` | Optional prebuilt Blood `std-store` directory |
| `--compile-runs N` | `3` | Timed iterations per compile/workflow measurement |
| `--runs N` | `5` | Interleaved runtime rounds per runtime workload (`0` skips runtime) |
| `--core N` | `2` | CPU core passed to `taskset -c` for runtime runs |
| `--out FILE\|-` | `out/compile-time.json` | JSON output path (`-` writes JSON to stdout; progress goes to stderr) |
| `--workflows CSV` | all 7 | Comma-separated workflow subset |
| `--workloads CSV` | all 5 | Comma-separated workload subset (`hello,sieve,mandelbrot,nbody,heapsort`) |
| `--langs CSV` | `blood,c,go,rust` | Comma-separated language subset |
| `--cpu-target CPU` | `$BLOOD_CPU` or `x86-64-v3` | Target CPU (applied on `x86_64` to match Blood and rivals) |
| `--skip-runtime` | off | Skip timed runtime phase |

## Workflows

1. **`cold-dev`** — clean-cache debug/dev build: `blood build --dev`, `cargo build --quiet --offline`, `rustc --edition=2024`, `clang -O0`.
2. **`cold-release`** — clean-cache optimized build: `blood build --release`, `cargo build --quiet --offline --release`, `rustc --edition=2024 -O`, `clang -O3`, `go build`.
3. **`check`** — clean-cache front-end check: `blood check`, `cargo check --quiet --offline`, `rustc --edition=2024 --emit=metadata`, `clang -fsyntax-only`.
4. **`warm-noop`** — repeated build with warm caches (`blood-dev`, `blood-release`, `cargo-dev`, `cargo-release`, `go`).
5. **`warm-comment-edit`** — warm rebuild after appending a 1-line `// bench-edit-<N>` comment to the staged source.
6. **`warm-semantic-edit`** — warm rebuild after a 1-line string literal change in `hello` (`hello` -> `hello-edit-<N>`), executing the rebuilt binary outside the timer to verify stdout updated.
7. **`warm-check-build-lint`** — Blood-only inner-loop hook running `blood check` -> `blood build --dev` -> `blood lint` sequentially on a warm staged workspace (reporting per-stage and total medians). Large multi-package workspace tracking is in `benches/compile-scale/`.

## Workloads & golden outputs

All four languages implement the same algorithm and must match the exact stdout line below:

| Workload | Description | Golden stdout |
| --- | --- | --- |
| `hello` | Minimal compile-time and binary-size probe | `hello` |
| `sieve` | Byte-array Sieve of Eratosthenes up to `10,000,000` (`count sum`) | `664579 3203324994356` |
| `mandelbrot` | `2000 x 2000`, `max_iter = 50` (`inside fnv1a64`) | `1588053 18172482385931557598` |
| `nbody` | 5-body orbital simulation, `5,000,000` steps, `dt = 0.01` | `-169075164 -169083134` |
| `heapsort` | `xorshift64` (`0x9e3779b97f4a7c15`), `500,000` `u64`s + FNV-1a-64 | `14304028541628899468` |

## Cache isolation & ISA parity

- **Staged copies:** `run.py` copies each workload into `out/work/stage/` before editing or compiling; tracked files under `langs/` are never modified in place.
- **Per-variant, per-workload caches:** every cold run wipes and recreates its isolated directories under `out/work/caches/`:
  - Blood: `--db`, `BLOOD_CACHE_DIR`, `BLOOD_OBJ_CACHE`
  - Cargo / Rust: `CARGO_TARGET_DIR` (preserving `CARGO_HOME` and `RUSTUP_HOME` so installed toolchains remain reachable)
  - Go: `GOCACHE`, `GOPATH`, `GOMODCACHE` (preserving `GOROOT` if set)
  - General: `HOME`, `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`
- **Scrubbed flags:** caller `RUSTFLAGS`, `RUSTC_WRAPPER`, `GOFLAGS`, `GOENV`, `GOWORK`, `LD_PRELOAD`, `DYLD_INSERT_LIBRARIES`, and stray `BLOOD_*` / `B2_*` variables are stripped before timing.
- **Matching ISA on `x86_64`:** when `BLOOD_CPU=x86-64-v3`, release builds pass `-march=x86-64-v3` (`clang`), `-C target-cpu=x86-64-v3` (`rustc` and `cargo`), and `GOAMD64=v3` (`go`).
- **Peak RSS:** collected via GNU `/usr/bin/time -q -f %M` when available; recorded as `null` otherwise.

## Included toolchains

`langs/` includes standard publicly available toolchains (`blood`, `c`, `go`, `rust`) so anyone can reproduce this suite without extra setup.

> **Privacy note:** `run.py` omits hostnames and absolute binary paths from its JSON output. Inspect and sanitize any custom fields before committing a receipt under `results/`.