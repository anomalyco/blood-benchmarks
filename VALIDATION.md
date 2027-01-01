# Validation

Base branch: `main` at
`ea998302e1b75bf83ada955fad752a2c7487bb68`.

On the rebased candidate, Rust/Cargo 1.99.1 and Blood 0.0.25 passed the Reader
suite checks: `cargo fmt --check`, 13 Rust tests, Blood `check`, `lint` (0
findings), and 13 Blood tests. The Rust iteration driver also completed a
seven-sample run on a disposable suite copy, emitted valid JSON, and restored
the two source limits. That run was discarded; the committed pilot results
remain the original exploratory sample. The Rust and Blood fixtures match the
published small-slice prototype; the normalization FFI spike is not included.

With the repository's Blood 0.0.26 pin, `pkg fetch`, frozen `check`, `lint`,
and `test` passed. The no-new-Python ratchet reported 22/22 allowed Python
files and 1/1 allowed inline call. The repository receipt/FFI check validated
159 receipt JSON files and found 0 non-comment unsafe tokens across 112 Blood
files.

The regenerated `README.md`, `site/index.html`, and scoreboard chart spec pass
`gen_charts.py --check`, `gen_site.py --check`, and
`validate_receipts.py`; the generated inventory has 42 suites, including this
pending suite, and no receipt or measured headline was added. The CI workflow
includes the suite in manual dispatch, installs its local Blood 0.0.25 pin
with a fallback to the root 0.0.26 pin, checks the shell runner, and formats
and tests the Rust fixture. Because CI and its install action changed, GitHub
will schedule the full standalone suite matrix.

The proposal remains exploratory and makes no official performance claim. The
committed pilot has seven samples, no locked `bbench` session, and one-minute
host load around 3, above the repository's 0.5 gate.

GitHub previously marked the fork workflow `action_required` with no jobs.
Maintainer approval is needed before the remote checks can start.
