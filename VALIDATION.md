# Validation

Base branch: `main` at
`3834e197aa3d716287d1f4e27a5f9e0a0bc3dbf5`.

On this rebased candidate, `sh benches/reader-text-iteration/run.sh --smoke`
passed with Rust/Cargo 1.99.1 and Blood 0.0.25: formatting, 13 Rust tests,
Blood `check`, `lint` (0 findings), and 13 Blood tests. The Rust iteration
driver also completed a seven-sample run on a disposable suite copy, emitted
valid JSON, and restored both source limits. That run was discarded; the
committed pilot remains the original exploratory sample. The normalization FFI
spike is not included.

With the repository's Blood 0.0.29 pin, `pkg fetch`, frozen `check`, `lint`,
and `test` passed. The no-new-Python ratchet reported 22/22 allowed Python
files and 1/1 allowed inline call. The repository receipt/FFI check validated
159 receipt JSON files and found 0 non-comment unsafe tokens across 112 Blood
files.

The regenerated `README.md`, `site/index.html`, and scoreboard chart spec pass
`gen_charts.py --check`, `gen_site.py --check`, and
`validate_receipts.py`. The generated inventory contains 42 suites, including
this pending suite; no receipt or measured headline was added. Host CI adds the
suite to manual dispatch, installs its local Blood 0.0.25 pin with a fallback
to the root 0.0.29 pin, checks the shell runner, and formats/tests the Rust
fixture.

Upstream `main` at this base passed CI run
[53045215462](https://github.com/anomalyco/blood-benchmarks/actions/runs/53045215462)
with 18 successful jobs. The only PR run observed before this rebase was
`53003291144`, which is `action_required` with zero jobs on the older head
`5e6d15484b2be5c554fc3657ee8d6dee54f8b048`; it does not validate this
candidate. Hosted checks for the rebased candidate must be assessed on its own
run.

The proposal remains exploratory and makes no official performance claim. The
committed pilot has seven samples, no locked `bbench` session, and one-minute
host load around 3, above the repository's 0.5 gate.
