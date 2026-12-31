# Proposed strict JSON aggregation companion suite

This is an **idiomatic safe** benchmark, not a line-for-line or general-purpose JSON decoder comparison. It supplements the existing JSON corpus with a deterministic fixed record schema and explicit validation equivalence. The source-only proposal adds no headline, chart, or official receipt; results must first be generated with the repository harness on a qualifying machine.

## Contract

An input is one UTF-8 JSON array of objects containing exactly one each of `id` (u64), `service` (Unicode string), `error` (Boolean), and `latency` (u64). Reject malformed JSON/UTF-8, unpaired surrogate escapes, duplicate/unknown/missing keys, wrong types, unsigned integer overflow, sum overflow and trailing content. Accept reorderings, Unicode escapes and valid surrogate pairs. On invalid input, return exit 1 without partial stdout.

For every valid record, compute an FNV-1a 64-bit digest over the decoded service UTF-8 bytes. Fold all records in source order: start at the FNV offset, fold id, service digest, error (0 or 1), latency using xor and multiplication by the FNV prime modulo 2^64. Output exactly one line: total record count, error count, checked sum of errored latencies and the structural digest. The digest is an additional structural checksum, not a cryptographic hash. The helper computes independent expected outputs and their SHA-256. The only modular arithmetic is the intentional checksum.

Blood uses `std.json.Pull` with rejecting surrogate policy, a required-field bitmap, a reused string scratch buffer and checked aggregation. Rust uses a map-only serde visitor, a string-digest visitor, `deny_unknown_fields`, and checked aggregation. Both stream records from a whole-file buffer; neither retains a document tree or vector of records. No application changes to library internals. All corpus data is fictional, generated with a deterministic seed, and not checked in.

## Build
Linux x86-64 with AVX2; Blood 0.0.23 official Linux release, expected archive SHA-256 `22bc7b4896607dfc0d69dab91db54416b94367b81646e77d12054f682866ec9a`, Rust 1.101.0, Clang ≥16, Python ≥3.11, binutils. The root repository's older compiler pin is not changed. Install the verified **suite-local** version and ensure it resolves first on PATH. Cargo.lock pins dependencies. Blood default allocator; Rust system allocator (glibc on this target). Both optimized for x86-64-v3, explicit separate no-LTO and ThinLTO tiers; Rust default and overflow-checked release builds. Untrusted prebuilt rival binaries are not used. Use an isolated build environment with dependency network access only when fetching pinned inputs.

From repository root:
```sh
# OFFLINE=1 after dependencies have already been fetched into the local cache
sh benches/json/strict-aggregation/run.sh --smoke
# Explicitly choose an allowed logical CPU on an otherwise idle host
PIN_CPU=2 BBENCH=bbench sh benches/json/strict-aggregation/run.sh --measure
```

Smoke runs unit tests/check/lint, builds six variants, strips binaries, verifies architecture disassembly, tests all small correctness fixtures and generated workload outputs (normal and BLOOD_RT_SCRUB=1). It does not measure wall clock. The measurement path generates small, medium and large corpora, verifies SHA-256 against the independent oracle, then runs same-binary A/A and contender sessions with the upstream wrapper using `--hw --lock --max-load 0.5 --order abba --runs 10 --warmup 3 --verify`. It writes local raw receipts under ignored `build/`, not the published results tree. If counters, locking, noise gate or the installed bbench binary are unavailable, the measurement is not qualified; do not fabricate a receipt. Review stdout digest, exit parity, CPU/allocator/build flags, cycles, user-space instructions, RSS, binary size and environment and A/A before proposing published headline rows. Small single-shot runs may be startup-dominated and are not headline claims.

## Limitations
This is a synthetic fixed shape, not a representative sample of arbitrary JSON, not a security certification and not a claim of universal language performance. No sensitive records, system-specific paths, cache files or generated large corpus included. Pending maintainer review and qualified receipts. No modification to the existing JSON suite, root pin, chart generator or results.
