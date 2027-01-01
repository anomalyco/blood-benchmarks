# Validation

Base branch: `main` at
`0e90979cd3e180ba52350dc0aea21c9154237f90`.

The suite source matches the small Rust and Blood slices in the public
prototype repository. That source has been checked with Rust/Cargo 1.99.1 and
Blood 0.0.25: Rust formatting passed, 13 Rust tests passed, and Blood `check`,
`lint`, and 7 Blood tests passed. The normalization FFI spike is not part of
this suite.

For this branch, `python3 -m py_compile` and `sh -n` passed for the new runner.
The repository-wide `harness/validate_receipts.py` passed all 162 receipt
files, 3 chart specs, and receipt/parity invariants. This proposal adds no
receipt and changes no generated scoreboard files.

On the base branch, `harness/gen_charts.py --check` reports that the
`01-scoreboard` spec is out of date, and `harness/gen_site.py --check` reports
that `README.md` and `site/index.html` are out of date. Those files are
unchanged by this proposal. The validator also reports that the current CI
path filter does not yet name this suite. The current workflow also reads the
root `.blood-version` rather than a suite-local pin. These integration details
need maintainer review before the suite is ready to enter routine CI. The pull
request is a source-only draft; it makes no official performance claim.

The pilot results are directional only: seven samples, no locked `bbench`
session, and one-minute host load around 3, above the repository's 0.5 gate.
`pilot-results.json` preserves the samples and load readings.
