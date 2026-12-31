# `http` — TechEmpower-Style HTTP/1.1 Loopback & Parse+Route Benchmark

Compares Blood's zero-`unsafe` `pkg/http` (`http.Router`, `http.PreparedReply`, `http.serve_handler`, and `http.serve_sharded_until` with `SO_REUSEPORT` shards) against:

- **Go stdlib `net/http`** (`idiomatic-safe`, `http.ServeMux` with Go 1.22+ pattern routing)
- **Go `fasthttp` v1.83.0 + `fasthttp/router` v1.5.4** (`idiomatic-safe`; note `fasthttp` uses `unsafe` internally for zero-copy byte/string conversions)
- **C `epoll` + `h2o/picohttpparser`** (`unchecked` tier — bare-metal loopback ceiling, never mixed into `idiomatic-safe` rows)

## Routes & parity contract

| Route | Status | `Content-Type` | Body | Body SHA-256 |
|---|---|---|---|---|
| `GET /plaintext` | 200 | `text/plain` | `Hello, World!` (13 B) | `dffd6021bb2bd5b0af676290809ec3a53191dd81c7f70a4b28688a362182986f` |
| `GET /json` | 200 | `application/json` | `{"message":"Hello, World!"}` (27 B) | `8811a6f55cb434d10921bccf7108016db61792083bb929eef0e592e376a0db9a` |
| `GET /users/{id}/posts/{pid}` | 200 | `application/json` | `{"user":"<id>","post":"<pid>"}` (e.g. 26 B for `42`/`100`) | `9a8db1bf9fd9855e038e33b132eccfb6022bf5a39f508267ba51b01b075be12a` |
| `HEAD /plaintext` | 200 | `text/plain` | empty (`Content-Length: 13`) | — |
| `GET /missing` | 404 | — | empty | — |
| `POST /plaintext` | 405 | — | empty | — |

Every 200 response emits RFC 9110 `Date`, `Server`, `Content-Type`, and `Content-Length`.

- **`/plaintext`** uses a pre-serialized response head/body with a per-second cached `Date` header in Blood (`http.PreparedReply`) and C, and a static `[]byte("Hello, World!")` body in Go `net/http` and `fasthttp` (matching TechEmpower plaintext rules).
- **`/json`** serializes dynamically on every request: `@derive(std.Json)` struct via a reused `std.json.Writer` in Blood, pooled `encoding/json.Encoder` (`SetEscapeHTML(false)`) in Go `net/http` and `fasthttp`, and RFC 8259 string escaping into a stack buffer in C.
- **`/users/{id}/posts/{pid}`** extracts both dynamic segments through each stack's router and emits RFC 8259-escaped JSON (`std.json.push_str_bytes` in Blood, pooled `encoding/json.Encoder` in Go, RFC 8259 escaper in C).

## Files

| File | Role |
|---|---|
| `blood/package.blood` | Minimal Blood package manifest depending on `http` (no `std/` or `pkg/` vendored) |
| `blood/main.blood` | Zero-`unsafe` driver (`serve`, `parse`, `selftest`), 0 lint findings |
| `go-nethttp/` | Go stdlib `net/http` + `ServeMux` rival (`serve`, `parse`) |
| `go-fasthttp/` | Pinned `fasthttp v1.83.0` + `fasthttp/router v1.5.4` rival (`serve`, `parse`) |
| `c-pico/main.c` | Minimal `epoll` + `SO_REUSEPORT` server & parser driver over upstream `h2o/picohttpparser` (`066d2b1e9ab820703db0837a7255d92d30f0c9f5`, fetched & SHA-256-checked by `run.sh`) |
| `../../tools/gen_http_corpus.blood` | Deterministic generator for the 1,000-request `parse` corpus (`98,783` B, SHA-256 `d8ff37aec04fe954bdba9c8c7f75fdde5ccfe820de9f06e5c2ea43079232d500`) |
| `pipeline16.lua` | `wrk` Lua script for HTTP/1.1 pipelining depth 16 |
| `run_wrk.py` | Parity-verifying ABBA-interleaved `wrk` runner with `taskset` pinning and `VmHWM` capture |
| `run.sh` | End-to-end build, ISA/scrub audit, `bbench` parse+route, and `wrk` loopback script |
| `bench.toml` | Pinned versions, commits, SHA-256s, flags, and workload definitions |

## Build & run

Requires a checkout of `anomalyco/blood` at `d55636d4ce536d48b0efaa3c3886f1fe924b7641`, `blood` `0.0.13`, `bbench` `0.1.0`, `clang-23`, `go` `1.27.4`, `wrk`, `taskset`, `objdump`, and `python3`:

```sh
BLOOD_REPO=/path/to/blood BLOOD=blood-0.0.13 ./run.sh
```

`run.sh` assembles a temporary workspace containing `std` and only the 5 transitive `pkg/http` dependencies (`http`, `schedule`, `tls`, `tlsio`, `verify`), checks and lints `httpbench`, builds `--release` and `--release --lto=thin` with `BLOOD_CPU=x86-64-v3`, verifies `0 %zmm` on Blood and C binaries, runs `BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 httpbench selftest`, runs `bbench --hw --lock --order abba --runs 10 --warmup 3` on `parse-route-500k`, and runs `run_wrk.py` in ABBA order (2 s warmup + 3 × 5 s bursts per server).

## ISA & allocator notes

- **Blood `0.0.13` compiler & built binaries:** `0 %zmm` instructions (`BLOOD_CPU=x86-64-v3`, dynamic link against `libc.so.6` only; note glibc `2.39` `libc.so.6` itself carries 654 runtime-dispatched IFUNC `%zmm` instructions).
- **Blood `--release` vs `--release --lto=thin`:** In Blood `0.0.13`, default `--release` matches `--lto=off` byte-for-byte; both `--release` and `--release --lto=thin` are built and timed separately.
- **C `picohttpparser`:** `0 %zmm` instructions (`clang-23 -O3 -march=x86-64-v3 -flto=thin -pthread`).
- **Go `1.27.4` (`net/http` and `fasthttp`):** Built with `GOAMD64=v3`. Both binaries contain 496 CPUID-dispatched runtime `%zmm` instructions (`internal/runtime/gc/scan.*AVX512*`: 421, `runtime.asyncPreempt`: 64, `hash/crc32.ieeeCLMUL`: 11); both are executed with `GODEBUG=cpu.avx512=off`.

## Results (`Blood 0.0.13`, `2026-12-20`)

Full raw samples, latencies, and hardware counters live in `results/v0.0.13/http.json`.

### In-process `parse-route-500k` (`bbench --hw --lock --order abba --runs 10 --warmup 3`, core `2`)

500,000 requests (1,000-request corpus × 500). Exact stdout BLAKE3 parity across all 5 binaries (`95509ed07dde51eb25224e307f1be46674477a7045cd538260a3afeac52e2ac5`, 93 B, exit 0). Ran at `load_1m = 1.95` (`--max-load 2.0` fallback); wall-clock CV was 12.1–21.7% due to an unrelated compiler job on the shared 8-vCPU host, while user-space `instructions:u` are deterministic.

| Implementation | Tier | Median ± MAD | Instructions (500k) | Insns/req | Cycles | IPC | Branch misses | Peak RSS | Stripped binary |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `blood-0.0.13-release` | `idiomatic-safe` | 84.36 ± 14.46 ms | 1,138.96M | 2,278 | 302.12M | 3.77 | 43.5K | 2.14 MiB | 623,504 B |
| `blood-0.0.13-thin-lto` | `idiomatic-safe` | 81.19 ± 12.95 ms | 1,026.21M | 2,052 | 290.83M | 3.53 | 27.2K | 2.25 MiB | 666,656 B |
| `go-fasthttp` | `idiomatic-safe` | 360.14 ± 71.19 ms | 2,954.25M | 5,909 | 1,165.84M | 2.53 | 658.1K | 12.32 MiB | 7,061,632 B |
| `go-nethttp` | `idiomatic-safe` | 1,221.19 ± 47.70 ms | 9,704.78M | 19,410 | 4,308.70M | 2.25 | 6,849.4K | 12.83 MiB | 6,652,032 B |
| `c-picohttpparser` | `unchecked` | 40.73 ± 5.38 ms | 447.34M | 895 | 129.02M | 3.47 | 30.5K | 1.81 MiB | 23,032 B |

- Within `idiomatic-safe`, `blood-0.0.13-thin-lto` executes **2.88× fewer instructions** than `go-fasthttp` (4.44× faster median wall) and **9.46× fewer instructions** than `go-nethttp` (15.04× faster median wall). `--lto=thin` cuts Blood instructions by 9.9% (`1.11×`) and branch misses by 37.4% vs `--release` (`--lto=off`).
- Against the `unchecked`-tier `c-picohttpparser` reference, `blood-0.0.13-thin-lto` executes **2.29× more instructions** (1.99× slower median wall), reflecting two-pass `scan_head` + `parse_head` and full RFC 9112 validation (`Host`, `Content-Length`, `Transfer-Encoding`, `Connection`) that `phr_parse_request` does not perform.

### Loopback HTTP/1.1 (`wrk 4.1.0`, ABBA, 2 s warmup + 3 × 5 s bursts, 0 non-2xx, 0 socket errors)

#### Single-threaded (`1T`: server on core `0`, `wrk -t4 -c64` on cores `4–7`)

| Workload | `blood-rel` (safe) | `blood-thin` (safe) | `go-fasthttp` (safe) | `go-nethttp` (safe) | `c-pico` (unchecked ref) |
|---|---:|---:|---:|---:|---:|
| `plaintext-1t` | 114,838 req/s | 131,200 req/s | 71,912 req/s | 56,575 req/s | 132,806 req/s |
| `json-1t` | 112,262 req/s | 112,217 req/s | 59,809 req/s | 43,739 req/s | 111,676 req/s |
| `users-param-1t` | 97,070 req/s | 109,608 req/s | 76,518 req/s | 40,019 req/s | 132,441 req/s |
| `plaintext-p16-1t` (pipe 16) | 742,212 req/s | 740,360 req/s | 438,088 req/s | 54,932 req/s | 1,517,561 req/s |

Peak RSS on 1T: Blood `2.0–2.1 MiB`, `c-pico` `3.2–3.3 MiB`, `go-fasthttp` `8.9–14.1 MiB`, `go-nethttp` `13.7–14.1 MiB`.

#### 4-shard (`4T`: server on cores `0–3`, `wrk -t4 -c256` on cores `4–7`, quiet host)

| Workload | `blood-rel` (safe) | `blood-thin` (safe) | `go-fasthttp` (safe) | `go-nethttp` (safe) | `c-pico` (unchecked ref) |
|---|---:|---:|---:|---:|---:|
| `plaintext-4t` | 369,986 req/s | 356,494 req/s | 260,879 req/s | 125,281 req/s | 368,339 req/s |
| `json-4t` | 357,993 req/s | 340,365 req/s | 212,059 req/s | 137,868 req/s | 353,305 req/s |
| `users-param-4t` | 400,973 req/s | 382,963 req/s | 264,146 req/s | 129,178 req/s | 404,628 req/s |

Peak RSS on 4T: Blood `2.5–2.7 MiB`, `c-pico` `7.8 MiB`, `go-fasthttp` `14.3–20.8 MiB`, `go-nethttp` `20.3–21.1 MiB`.

## #1 Bottleneck (vs `unchecked` C on pipelined & parse-only)

1. **Per-response wire re-parsing (`pkg/http/conn.blood:529`, `613`, `799`):** For every keep-alive response produced by a raw `http.Handler` (including immutable `PreparedReply`), `conn.blood` invokes `answer_closes` → `final_wire_head` → `scan_wire_head` → `scan_head`, re-scanning and validating the entire outgoing response head and every header line. Skipping `answer_closes` for typed/verified `PreparedReply` and `ResponseWriter` frames is the single biggest win for `plaintext-p16-1t` (`742k` vs `1.52M` req/s, `0.49×` of C).
2. **Two-pass request head parsing (`pkg/http/http.blood:568`, `1053`):** `scan_head` locates `\r\n\r\n`, then `parse_head` re-walks from byte 0 with full RFC 9112 validation (`2,052` insns/req with `--lto=thin` vs `895` insns/req in single-pass `picohttpparser`).
3. **Loopback ceiling on 4T non-pipelined:** On `plaintext-4t`, `json-4t`, and `users-param-4t`, both Blood and `c-picohttpparser` saturate around `353–405k req/s` because 4 `wrk` client threads + kernel TCP loopback dominate per-request cost.

## Methodology change (2026-12-21): single-pass `http.next_head`

- `blood/main.blood` (`cmd_parse` and `cmd_selftest`) now calls `http.next_head` with `last_scan = 0` instead of the two-pass `http.scan_head` + `http.parse_head` sequence.
- This matches both `c-pico/main.c` (which passes `last_len = 0` to `phr_parse_request`, skipping its completeness pre-scan) and Blood's own HTTP servers (`pkg/http/h1/conn.blood` and `pkg/http/server/app_service.blood`), which call `next_head` on the request path.
- `http.next_request` is not used because `cmd_parse` and `cmd_selftest` are head-only (matching the prior `scan_head` + `parse_head` loop, `phr_parse_request`, and `pkg/http`'s server loop), whereas `next_request` layers body-framing checks on top of `next_head` (refusing chunked framing with `501` and `content_length > max_body` with `413`, and returning `More` when a non-zero `Content-Length` body is not yet present; the current corpus's 100 `POST` requests all use `Content-Length: 0`).
- Full RFC 9110/9112 head validation and exact stdout parity (`93` B, BLAKE3 `95509ed07dde51eb25224e307f1be46674477a7045cd538260a3afeac52e2ac5`, exit `0`) are unchanged.
- **Comparability:** Historical receipts recorded before this change (`v0.0.13`–`v0.0.15`) used two-pass `scan_head` + `parse_head` and are not directly comparable to post-change `parse-route-500k` runs; re-run earlier Blood versions using `http.next_head` (on each version's compatible harness) for apples-to-apples version comparisons.
