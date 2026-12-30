# Blood Benchmarks — Agent & Contributor Contract

This repository proves **zero-`unsafe` Blood** against the fastest real-world Rust, C, C++, Go, and Rattle rivals. Every claim here must survive a hostile, skeptical external reviewer. **Be relentlessly fair — and whenever Blood loses fairly, improve Blood until it wins fairly.**

## Core rules (refuse to publish if broken)

1. **Zero hand-typed numbers.** Every published number in `README.md`, `site/index.html`, and `site/charts/` must come from raw `bbench` JSON receipts under `results/<version>/` via `harness/gen_site.py` and `harness/gen_charts.py`. Always verify `gen_site.py --check` and `gen_charts.py --check` before committing.
2. **Zero `unsafe` in Blood code.** Never use `unsafe` or disable bounds/overflow checks in Blood benchmarks to chase a number. Check `0 %zmm` via `objdump -d` when targeting `x86-64-v3`.
3. **Never mix tiers.** Keep `strict-1to1`, `idiomatic-safe`, and `simd-specialized` in separate rows and separate geomeans.
4. **No shortcut win counts.** A workload counts as a **Win** *only* when:
   - output parity is verified (`PASS`, exact BLAKE3/SHA-256 digest),
   - scope and tier match (no `*` scope caveat),
   - both binaries ran **interleaved in the same locked session** (never divide across sessions), and
   - the direct paired statistical verdict is `Faster` (never `> 1.05×` by median ratio alone).
   - `Inconclusive` is **never** a tie or a win; exclude `Inconclusive` and `Bimodal` rows from headline ranges and win counts.
5. **Quiet, locked runs for official receipts.** Run with `bbench --hw --lock --order abba --runs 10 --warmup 3 --max-load 0.5` (pin single-threaded runs with `taskset -c <core>`). Any run exceeding `load_1m = 0.5` or run unlocked is **directional only** and may not enter headline wins.
6. **Match ISA, LTO, timers, allocators & sandboxes.** Compile rivals with matching flags (`-O3 -march=x86-64-v3`, `-C target-cpu=x86-64-v3`, `GOAMD64=v3`). If a rival is a prebuilt baseline `x86-64` distro binary (`git`, `resvg`, `qpdf`, `pdftotext`), include a baseline `x86-64` Blood control or disclose prominently. Never compare mismatched timers (e.g. internal loop vs single-shot CLI).
7. **Hash real output, not lengths.** Parsers must hash parsed component bytes or canonical structural checksums. Encoders, renderers, and optimizers must report **output byte delta and quality/pixel error** right beside speed.
8. **Publish rival code & pinned corpus recipes.** Commit rival drivers/adapters (or pin exact URL + SHA-256). Do not commit generated corpus data > 2 MB (`.gitignore` it and fetch/generate in `run.sh`). If a benchmark's Blood source lives in a private repo, label it explicitly as requiring access.
9. **Sub-5 ms startup & real inputs.** For CLI benchmarks under 5 ms, report an empty-input control or in-process loop. Never headline a synthetic debug-heavy input as representative without a real-world payload.
10. **Pin single-source-of-truth libraries.** Libraries that live in `anomalyco/blood` (`pkg/*`, `std/*`, `bench/*`) or their own repository should be referenced as **thin pinned wrappers** (commit SHA + tiny harness + `run.sh` + `bench.toml` + `BUILD.md`), not duplicated.
11. **Zero private metadata.** Never commit internal hostnames, local filesystem paths, session IDs, tailnet URLs, or unreleased model names anywhere in this repo.
12. **Zero AI co-author trailers.** Keep commit history clean with standard author attribution only.

## Repository boundary — Option #1 (Per-PR vs. Per-Release)

- **`anomalyco/blood`** keeps only the fast per-PR Blood-vs-Blood `perf-ratchet` (no duplicate published rival benchmark tables or giant raw receipts).
- **`anomalyco/blood-benchmarks`** is the single source of truth for **all** external-rival benchmarks (stdlib, libraries, concurrency, CLI tools, `wasm32`), locked `bbench.v1` receipts, pinned rivals/corpora, and published numbers — run per release tag or nightly.
- **Private standalone receipts** carry `source.visibility = "private"`, must never enter `README.md` or `site/` (enforced by `harness/validate_receipts.py`), and belong in a separate private-only repository.

## Directory layout

- `benches/<suite>/` — `bench.toml` (pre-declared headline, variant, rival, tier, caveats), `BUILD.md` (matching receipt verbatim), `run.sh` (reproducible shell script, POSIX sh or bash 4+), plus harness/rival code.
- `results/<version>/` — sanitized raw `bbench` JSON receipts (`v0.0.12/`, `v0.0.13/`, etc.).
- `workspace.blood`: single pinned `toolchain:` version and root workspace for `tools/` (locked by `package.lock`).
- `tools/`: pure-Blood CI checks (`python_files.blood` no-new-Python ratchet, `check_repo.blood`, `toml_json.blood`). Write all new tooling, generators, and verifiers in Blood.
- `harness/` — receipt-driven generators (`gen_site.py`, `gen_charts.py`).
- `site/` — generated showcase (`index.html`, `charts/`).

## When a benchmark loses

1. Publish the loss honestly (never hide it, drop a rival flag, or relax validation).
2. Profile it (`bbench --hw` counters, `blood profile --prove --static --alloc`, `objdump -d`).
3. Fix the root cause in Blood (`compiler/`, `std/`, `pkg/`) or with a cleaner safe idiom, verify on a fresh build, and record the new receipt alongside the old one.