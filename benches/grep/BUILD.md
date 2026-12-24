# `benches/grep` - `bgrep` vs `ripgrep 16.0.0`

A standalone, reproducible 28-search benchmark suite comparing zero-`unsafe` Blood `bgrep` against `ripgrep 16.0.0` on real, SHA-256-pinned corpora.

## Quick start

Offline self-test (no downloads, runs in a few seconds on a synthetic fixture):

```sh
sh benches/grep/run.sh --smoke
```

Full Linux x86-64 run (downloads Linux 6.12, 1 GB of OPUS OpenSubtitles v2016 `en.txt`, and `ripgrep 16.0.0`):

```sh
BLOOD=/path/to/blood sh benches/grep/run.sh
```

Outputs are written to `benches/grep/out/grep.json` and `benches/grep/out/REPORT.md`.

## Fairness rules

1. **Current rival version:** `run_grep.py` refuses `ripgrep < 16.0.0` (so stale distro packages like `14.1.0` are never benchmarked by accident).
2. **Matched and unrestricted ISA arms:**
   - `bgrep-v3`: `BLOOD_CPU=x86-64-v3`, `--release`, `BGREP_NO_CACHE=1`.
   - `rg-musl`: official upstream `ripgrep 16.0.0` `x86_64-unknown-linux-musl` release binary (`+pcre2`).
   - `rg-v3`: `ripgrep 16.0.0` built from crates.io with `RUSTFLAGS="-C target-cpu=x86-64-v3" --features pcre2` (strictly ISA-matched to `bgrep-v3`).
   - `rg-native`: `ripgrep 16.0.0` built with `RUSTFLAGS="-C target-cpu=native" --features pcre2` (unrestricted, including AVX-512 when supported).
   - `rg-best`: per-case fastest of all `rg-*` arms.
   - Set `INCLUDE_BGREP_NATIVE=1` to also include `bgrep-native` (`BLOOD_CPU=native`).
   - Every binary is audited with `objdump -d` for `%ymm` and `%zmm` instruction counts.
3. **No `--sort path` trap:** Tree searches never pass `--sort path` (which forces `ripgrep` onto 1 thread). Parity is verified by sorting output lines under `LC_ALL=C` outside the timed window.
4. **Explicit concurrency tagging:** Both `t1` (`-j1`, strictly matched 1T) and `default` modes run. In `default` mode, single-file OpenSubtitles rows are tagged `asymmetric-single-file` because `bgrep` stripes a single large file across parallel `pread` workers while `ripgrep` runs 1T on a single file (and uses `mmap`).
5. **Real pipe draining:** `pmu_spawn.c` drains child `stdout` through a 1 MiB pipe (never `/dev/null`), verifying the exact `stdout_bytes` count on every timed round. In `t1`, the child and pipe drainer are pinned to separate CPUs (`PIN_CPU` and `DRAIN_CPU`).
6. **True peak RSS:** `pmu_spawn.c` is a tiny C binary and allocates its 1 MiB drain buffer after `fork()`, avoiding Python's ~22-30 MiB `fork()` `ru_maxrss` inheritance floor.
7. **Steal-free PMU counters and busy-steal probe:** On Linux, `pmu_spawn --pmu` collects 3 user-space hardware counters (`cycles:u`, `instructions:u`, `branch_misses:u`) via `perf_event_open` with `100%` residency verification. Before each mode, `run_grep.py` runs both an idle and a **busy** CPU-spin `/proc/stat` steal probe, because shared-host VMs often report `0%` idle steal and `20-60%` busy steal. `publication_tier` is only `publishable` when `runs >= 10`, locked, `max_load <= 0.5`, all parity checks pass, and busy steal is strictly under `1.0%`.
8. **`.gitignore` coverage:** `linux-6.12.tar.xz` has no `.git` directory, and both tools default to `--require-git`. The 10 classic `linux10` cases stay comparable to prior runs; `linux_11_gitignore_pm_resume` and `linux_12_gitignore_files` pass `--no-require-git` to exercise Linux's `.gitignore` files.
9. **Diagnostic `extra` subset (10 cases):** Kept separate from the 18-case `core18` geomean so historical comparisons stay clean while exposing real weaknesses: `.gitignore`, `--files`, `-l`, high-output pipe drain (`static int ` and 5-way subtitle alternation), zero-match exit 1, `-C 2` context, `--no-mmap` (to isolate `mmap` vs read-buffer), `-z` gzip (100 MB slice), and non-ASCII UTF-8 case folding.
10. **A/A control and sanitized output:** `--aa-control` runs the same binary against itself to expose the host noise floor. Emitted JSON omits hostnames and replaces local paths with `<bin>/<name>`.