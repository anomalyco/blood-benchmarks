# `http-c10k` — 10k–100k Concurrent HTTP/1.1 & WebSocket Arena

Measures simultaneous HTTP/1.1 and RFC 6455 WebSocket connections (10,000 and 100,000) with **overlap-barrier verification**: all `target` sockets must be open at the same time (`peak_open == target`, `barrier_met == true`) before the barrier releases and exchanges complete. Every client run reports an exact 64-bit completion-set checksum (after per-request HTTP 200 ok / per-frame WS byte-exact echo verification) for parity checking, plus `wall_ms`, `p50_us`, `p99_us`, `rss_kib` (`VmHWM`), and `cpu_ms`.

The Blood implementation is a **thin pinned wrapper** (per `AGENTS.md` rule 10 — not duplicated here) pointing at `anomalyco/blood` commit `eb253428cc8e7a235a23489dd9d0a4cc4226c110`, package `bench/concurrency-arena` (entry `bench.conc.main`, zero `unsafe`). All binaries in the `v0.0.15` receipt (Blood, C, Rust, and Go) were compiled natively on the exact same measurement host directly from that pinned commit and the committed rival sources/lockfiles (zero cross-VM build caveats and zero source drift). The pinned commit includes:

- `bench/concurrency-arena` (`http-server`, `http-client`, `ws-server`, `ws-client`, `stop`)
- **PR #8296** (`823aeaf7b23`): releases drained `WsClient` `rx`/`tx` buffers in `pkg/http/ws_client.blood`
- **PR #8329** (`b03a69e80eb`): reuses a shard-local 512-byte scratch `rx` buffer in `bench/concurrency-arena/src/http_arena.blood` and resets drained per-connection `rx` buffers to `Bytes.new()`
- **PR #9199** (`eabab234755`): Linux `SOCK_NONBLOCK` connect, single-slice `send(2)` in `send_vectored2`, and 512-event Linux epoll batch
- **PR #9235** (`792f3d06ced`): `PoolTasks` client shard startup barrier, bounded poll drain, packed arena structs (`32`/`48`/`120 B`), zero-alloc `GET` classifier, and compact `WsClient` (`96 B` inline) with zero-copy receive and scratch send
- **PR #9262** (`eb253428cc8`): lossless `bsqlite` `open_memory` `keep_main` commit optimizations (shared pin with `workflows-10k`)

## Tiers & fairness contract

Keep the three architecture/safety groups strictly separate — never collapse them into a single headline geomean:

| Group | Arms | Concurrency model |
|---|---|---|
| `idiomatic-safe` (direct reactor) | `blood-release`, `blood-release-thin`, `blood-core-thin`, `rust-mio`, `rust-mio-thin`, `rust-mio-ovf` | Direct multiplexed `poll`/`epoll` state-machine reactors over flat arrays, shard-local scratch `rx` buffers, freeing idle `rx`/`tx` buffers on drain, listen backlog `4096`. **Primary apples-to-apples safe comparison.** |
| `idiomatic-safe` (per-task / per-goroutine) | `rust-tokio`, `rust-tokio-thin`, `rust-tokio-ovf`, `go-goroutine`, `go-nethttp` | Higher-level concurrency: Tokio spawns one async future task per connection (`worker_threads = shards`), Go spawns one goroutine per connection (`go-nethttp` adds full stdlib `net/http` framing/transport). Reported as an ergonomic runtime reference, not an apples-to-apples match for a hand-written flat-array reactor. |
| `unchecked` (direct reactor) | `c-epoll` | C11 raw-pointer `epoll` state-machine reactor (no bounds or overflow checks). Bare-metal ceiling; never mixed into `idiomatic-safe` rows. |

Additional fairness controls & disclosures:

- **Neutral peer driver:** `c-epoll` acts as the client on all `srv-*` workloads and as the server on all `cli-*` workloads so every candidate faces identical peer behavior. When `c-epoll` itself is measured, it runs against itself.
- **Overflow checks:** Blood enables integer overflow checks by default. Rust rivals are built with default release settings (`rust-mio`, `rust-tokio`), ThinLTO (`rust-mio-thin`, `rust-tokio-thin`), and `-C overflow-checks=yes` (`rust-mio-ovf`, `rust-tokio-ovf`).
- **Rust LTO parity:** Both Rust manifests set `opt-level = 3`, `lto = false`, and `codegen-units = 16` for the default and `-ovf` arms. `rust-mio-thin` and `rust-tokio-thin` set `CARGO_PROFILE_RELEASE_LTO=thin` and `CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1` (targeting `x86-64-v3`) to compare directly against `blood-release-thin` and `c-epoll -flto=thin`.
- **Scratch `rx` buffer size:** `rust-mio` uses a 4096-byte scratch buffer per shard vs 512 bytes in Blood (`http_arena.blood`) and Go (`sync.Pool`).
- **Go `GOMAXPROCS` & pinning:** Go runs with default `GOMAXPROCS` (runtime-detected CPU count), pinned via `taskset` to 2 cores at 10k (`0-1` server, `2-3` client) and 4 cores at 100k (`0-3` server, `4-7` client).
- **Zero `unsafe`:** Blood (`bench/concurrency-arena`) and both Rust crates (`#![forbid(unsafe_code)]`) have `0` non-comment `unsafe` tokens.
- **ISA & `0 %zmm`:** All binaries target `x86-64-v3`. Blood, C, and Rust binaries are verified to contain `0 %zmm` instructions via `objdump -d` (fail-closed in both `run.sh` and `harness.py`). Go `1.27.3` binaries contain `496` CPUID-gated `%zmm` instructions in the Go runtime despite `GOAMD64=v3`, so Go is executed with `GODEBUG=cpu.avx512f=off,cpu.avx512bw=off,cpu.avx512vl=off,cpu.avx512cd=off,cpu.avx512dq=off` (`go1.27.3` rejects the umbrella `cpu.avx512=off` flag).
- **PMU counters:** Hardware PMU counters are not collected by this harness (`kernel.perf_event_paranoid = 1` on the R3 measurement host); `wall_ms`, `rss_kib` (`VmHWM`), `cpu_ms`, and latency percentiles are recorded instead.
- **Per-workload arm differences:** `cli-http-barrier-10k` includes an extra `blood-core-thin` arm (`--driver core`) alongside `blood-rel`/`blood-thin` (`--driver poll`). `rust-tokio-ovf` is included on all 8 workloads. `go-nethttp` runs on the 3 `srv-http-*` workloads only (omitted on WebSocket workloads where `go/main.go` delegates `--driver goroutine` and `--driver nethttp` to the same helper, and omitted on client workloads).
- **Symmetric ABBA & binary attribution:** `harness.py` executes alternating forward/reverse ABBA rounds under optional `fcntl.flock`, gates each workload start on `load_1m <= 0.42`, and records resolved `bin_name` (basename only), `bin_sha256`, `raw_bytes`, and `zmm_instructions` on every single sample.

## Rivals, exact toolchains & build flags

Host toolchains used for the `v0.0.15` receipt (all built natively on one AMD EPYC 9554P 8-vCPU Linux `6.12.115` `x86_64` VM, glibc `2.39-0ubuntu8.9`, `libsqlite3-0` `3.45.1-1ubuntu2.9`):

- **Blood:** `blood 0.0.15 (#c7556dd3, store vintage #94b1ac13)`
- **Clang:** `Ubuntu clang version 18.1.3 (1ubuntu1)`
- **Rust / Cargo:** `rustc 1.100.1 (20ddd0171 2026-11-25)` / `cargo 1.100.1 (3acc79c0c 2026-11-05)`
- **Go:** `go1.27.3` (verified via `go version -m` on `go-c10k`)

Committed `Cargo.lock` files are built with `cargo build --release --locked`:

- `rust-mio/Cargo.lock`: `mio = 1.2.6`, `socket2 = 0.6.7`, `libc = 0.2.192`
- `rust-tokio/Cargo.lock`: `tokio = 1.55.0`, `tokio-macros = 2.7.2`, `mio = 1.2.6`, `socket2 = 0.6.7`, `libc = 0.2.192`, `pin-project-lite = 0.2.19`

| Arm (`bench.toml` / receipt label) | Tier / subtier | Build command / flags | Runtime env | Notes |
|---|---|---|---|---|
| `blood-release` (`blood-rel`) | `idiomatic-safe` / direct reactor | `BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release bench.conc.main` | `LC_ALL=C` | LLVM `-O3`, 0 `unsafe`, 0 `%zmm`, overflow checks on, `--driver poll` on HTTP client |
| `blood-release-thin` (`blood-thin`) | `idiomatic-safe` / direct reactor | `BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release --lto=thin bench.conc.main` | `LC_ALL=C` | ThinLTO, 0 `unsafe`, 0 `%zmm`, overflow checks on, `--driver poll` on HTTP client |
| `blood-core-thin` | `idiomatic-safe` / direct reactor (`core`) | Same binary as `blood-release-thin` (`blood-c10k-thin`) | `LC_ALL=C` | `--driver core`, scheduled on `cli-http-barrier-10k` only |
| `c-epoll` | `unchecked` / direct reactor | `clang -O3 -march=x86-64-v3 -flto=thin -pthread -Wall -Wextra -std=c11` | `LC_ALL=C` | 0 `%zmm`, raw pointers, also neutral peer |
| `rust-mio` | `idiomatic-safe` / direct reactor | `RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --release --locked` | `LC_ALL=C` | `lto=false, codegen-units=16`, `mio 1.2.6`, `socket2 0.6.7` |
| `rust-mio-thin` | `idiomatic-safe` / direct reactor | `CARGO_PROFILE_RELEASE_LTO=thin CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1 RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --release --locked` | `LC_ALL=C` | ThinLTO parity arm, `codegen-units=1` |
| `rust-mio-ovf` | `idiomatic-safe` / direct reactor | `RUSTFLAGS="-C target-cpu=x86-64-v3 -C overflow-checks=yes" cargo build --release --locked` | `LC_ALL=C` | `lto=false, codegen-units=16`, overflow checks on |
| `rust-tokio` | `idiomatic-safe` / per-task async | `RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --release --locked` | `LC_ALL=C` | `lto=false, codegen-units=16`, `tokio 1.55.0` |
| `rust-tokio-thin` | `idiomatic-safe` / per-task async | `CARGO_PROFILE_RELEASE_LTO=thin CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1 RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --release --locked` | `LC_ALL=C` | ThinLTO parity arm, `codegen-units=1` |
| `rust-tokio-ovf` | `idiomatic-safe` / per-task async | `RUSTFLAGS="-C target-cpu=x86-64-v3 -C overflow-checks=yes" cargo build --release --locked` | `LC_ALL=C` | `lto=false, codegen-units=16`, overflow checks on |
| `go-goroutine` | `idiomatic-safe` / per-goroutine | `GOAMD64=v3 go build -trimpath -ldflags="-s -w"` | `GODEBUG=cpu.avx512f=off,cpu.avx512bw=off,cpu.avx512vl=off,cpu.avx512cd=off,cpu.avx512dq=off` | `--driver goroutine`, `net.Conn` + `sync.Pool` 512 B buffers |
| `go-nethttp` | `idiomatic-safe` / per-goroutine | Same binary (`go-c10k`) | Same `GODEBUG` | `--driver nethttp` (`srv-http-*` only) |

## Workloads (8)

| Workload | Under test | Neutral peer | Protocol / mode | Target | Rounds | Shards | Timeout | Pins (srv / cli) |
|---|---|---|---|---:|---:|---:|---:|---|
| `srv-http-barrier-10k` | server | `c-epoll` client | HTTP `barrier` | 10,000 | 1 | 2 | 30 s | `0-1` / `2-3` |
| `srv-http-active-10kx3` | server | `c-epoll` client | HTTP `active` (keep-alive) | 10,000 | 3 | 2 | 30 s | `0-1` / `2-3` |
| `srv-ws-10kx2` | server | `c-epoll` client | WS echo | 10,000 | 2 | 2 | 30 s | `0-1` / `2-3` |
| `cli-http-barrier-10k` | client | `c-epoll` server | HTTP `barrier` | 10,000 | 1 | 2 | 30 s | `0-1` / `2-3` |
| `srv-http-barrier-100k` | server | `c-epoll` client | HTTP `barrier` | 100,000 | 1 | 8 | 60 s | `0-3` / `4-7` |
| `srv-ws-100kx1` | server | `c-epoll` client | WS echo | 100,000 | 1 | 8 | 60 s | `0-3` / `4-7` |
| `cli-http-barrier-100k` | client | `c-epoll` server | HTTP `barrier` | 100,000 | 1 | 8 | 60 s | `0-3` / `4-7` |
| `cli-ws-100kx1` | client | `c-epoll` server | WS echo | 100,000 | 1 | 8 | 60 s | `0-3` / `4-7` |

## Host requirements (Linux x86_64)

- **File descriptors:** `ulimit -n 262144` (a 100k run opens >200k sockets across client and server plus listeners and epoll FDs). `run.sh` attempts `ulimit -n 262144` automatically (falling back to `65536` with a warning).
- **Listen backlog:** `net.core.somaxconn >= 4096` so `listen(..., 4096)` is not silently clamped.
- **Required tools:** `objdump`, `taskset`, `python3` (stdlib only), `clang`, `cargo`/`rustc`, `go`, and `blood`. Both `objdump` and `taskset` fail closed if absent or non-zero.
- **Loopback sharding:** Shards bind `127.0.0.1..127.0.0.N` (`2` for 10k, `8` for 100k) so each shard has its own ephemeral port range (`ip_local_port_range`, ~28k default on Linux). On Linux the entire `127.0.0.0/8` range is routable on `lo` without extra aliases.
- **`nf_conntrack_max`:** When `nf_conntrack` is loaded (typical default `262144`), running back-to-back 10k or 100k loopback bursts within 120 s fills the table with `TIME_WAIT` entries and causes the kernel to silently drop loopback SYNs. `run.sh` temporarily raises `net.netfilter.nf_conntrack_max` to `4194304` (when root or `sudo -n` succeeds) and restores the original value in its `EXIT` trap (invoking `harness.py` without `exec`). `harness.py` also waits for `nf_conntrack_count < 2,600,000` before each 100k round and sufficient headroom before every sample (override with `--no-raise-conntrack` / `--no-conntrack-check`).

## Build & run

```sh
# Build all binaries into ./out/bin and run the full 8-workload matrix via harness.py:
BLOOD_REPO=/path/to/blood BLOOD=blood ./run.sh \
    --bins-dir ./out/bin \
    --lock-file ./out/http-c10k.lock \
    --out ./out/http-c10k.json \
    --raw-jsonl ./out/http-c10k.jsonl

# Run using already-built binaries (skipping compilation):
./run.sh --bins-dir /path/to/bins --skip-build \
    --runs-10k 10 --warmup-10k 3 --runs-100k 6 --warmup-100k 1 \
    --max-load 0.42 --lock-file ./out/http-c10k.lock \
    --out ./out/http-c10k.json

# Quick smoke check (1 run, 0 warmup, skips 100k, no load wait):
./run.sh --bins-dir /path/to/bins --skip-build --smoke --out ./out/smoke.json
```

Expected binary filenames inside `--bins-dir` (legacy aliases are also accepted): `blood-c10k-rel`, `blood-c10k-thin`, `c-epoll`, `rust-mio-c10k`, `rust-mio-thin`, `rust-mio-c10k-ovf`, `rust-tokio-c10k`, `rust-tokio-thin`, `rust-tokio-c10k-ovf`, and `go-c10k`. `run.sh` fails if `BLOOD_REPO` `HEAD` differs from `eb253428cc8e7a235a23489dd9d0a4cc4226c110` unless `--allow-unpinned` is passed. If `--out` ends with `.jsonl`, `harness.py` writes one tagged JSON record per line; otherwise it writes the full `blood-benchmarks.http-c10k.v1` receipt directly. Both modes enforce exact 64-bit completion-set checksum parity, `failed == 0`, `barrier_met == true`, and `peak_open == target`.

## Status

`directional-tcp-interleaved` — symmetric-ABBA `v0.0.15` receipt recorded in `results/v0.0.15/http-c10k.json`. Every suite started at `load_1m <= 0.42` (without `--lock-file` on the R3 dedicated idle-host run, so `locked = false`; `run.sh` now defaults to `tempdir/http-c10k-bench.lock` for future runs) with ABBA order, while active multi-core loopback client+server traffic raises `load_1m` above `0.5` during samples and the custom peer-pair harness (`harness.py`) is not `bbench`. Per `AGENTS.md` rule 1, no benchmark numbers are hand-typed here.