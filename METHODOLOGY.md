# Methodology & Fairness Contract

Every benchmark in `blood-benchmarks` is designed to be reproducible, verifiable, and honest — including losses.

## Three separate tiers (never mixed)

1. **Strict 1:1:** line-for-line equivalent algorithm. Bounds and overflow checks are explicitly labeled (`Blood`, `Rust -O`, `Rust -O -C overflow-checks=yes`, `C -O3`, etc.).
2. **Idiomatic safe (0 `unsafe`):** idiomatic, memory-safe implementations (e.g. `std.simd`, arena/slab pools, `PoolTasks`).
3. **Unchecked:** implementations using `unsafe`, `get_unchecked`, C/C++ raw pointers, or unchecked assembly modes.

## Confounders matched on every row

- **CPU target:** identical target flags (`x86-64-v3` on Linux x86-64, `0 %zmm` unless explicitly testing AVX-512).
- **Allocator:** explicitly named (`glibc`, `musl`, `mimalloc`, Blood's default).
- **Overflow checks:** Rust is run with both default `-O` and `-O -C overflow-checks=yes` when comparing against Blood's default overflow-checked builds.
- **LTO:** test `--release` and `--release --lto=thin` separately; never assume `--lto=full` is faster.
- **Parity before timing:** verify stdout `BLAKE3` / `SHA-256` (or pixel `maxd = 0` / volume `dvol = 0.000%`) before accepting any timing run, plus a `BLOOD_RT_SCRUB=1` pass.
- **Sandboxing:** untrusted third-party binaries run inside `bwrap` with SHA-256 verification.

## Primary metrics

Every benchmark emits an immutable `bbench` JSON receipt under `results/<blood-version>/<bench>.json` containing:

- `instructions:u` (deterministic hardware counter, immune to noisy neighbors)
- Wall-clock median & CI (ABBA interleaved, `--max-load 0.5`, `--runs >= 10`)
- `cycles:u`, peak RSS, and stripped binary size
- Exact compiler versions, flags, LTO mode, and parity digest
