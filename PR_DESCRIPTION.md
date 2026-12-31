# Proposed PR: add strict fixed-schema JSON aggregation comparison against Rust serde_json

Hi maintainers! I experimented with Blood 0.0.23 and Rust 1.101.0 using equivalent, fail-closed validation. I would like to propose an optional companion benchmark under `benches/json/strict-aggregation/` to compare idiomatic safe, streaming aggregators on a deterministic synthetic schema, including strict rejection cases.

The suite:
- Validates all four required record fields, Unicode, duplicate/unknown/missing fields, trailing data, wrong types and checked aggregate overflow before accepting input.
- Produces a structural checksum over every decoded field, row/error counts and checked latency sum; compares stdout SHA-256 with an independent Python oracle.
- Builds release/ThinLTO Blood and default/overflow-checked Rust variants, checks x86-64-v3 disassembly, and includes normal plus BLOOD_RT_SCRUB=1 parity.
- Generates small, medium and large synthetic inputs locally; large data and binaries stay ignored. No additional runtime dependency or existing benchmark logic is changed.
- Has a --measure runner using the upstream bbench wrapper and separate A/A controls.

Local smoke and full-corpus parity passed: 207 independently specified JSON cases × six binaries = 1,242 invocations per normal or scrub pass, plus exact workload hashes for all three sizes. Blood check/lint/test and Rust test passed. Repository receipt and generated spec/site checks pass. The root compiler pin is unchanged; a suite-local 0.0.23 pin is explicit. README, site and chart specification changes are generated source-count updates only.

This is a source-only proposal for maintainer review, NOT a benchmark result, and does not introduce any new headline measurement. I do not have qualified bbench hardware/lock receipts here; the scoreboard PNG may need to be re-rendered with the upstream chart CLI. I welcome feedback on the schema, placement, Rust rival or runner before measurements are published. If the team prefers a different submission route or does not want external PRs here, please let me know.
