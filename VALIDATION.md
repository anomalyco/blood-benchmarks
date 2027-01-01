# Validation

Base branch: `main` at
`510e46f8465c8fdc10e6c19ef990510a5fadd637`.

At PR source commit `5b1c8fe9b1a12679b9b8a2f8d592902124f391d9`,
`sh benches/reader-text-iteration/run.sh --smoke` passed with Rust/Cargo
1.99.1 and Blood 0.0.25. `cargo fmt --check` passed, Cargo reported 13 Rust
tests passing, Blood `check` passed, `lint` reported 0 findings, and Blood
reported 13 tests passing. The Rust and Blood source files also match the
published small-slice prototype; the normalization FFI spike is not part of
this suite.

The base branch passes the generated-file checks at the SHA above. Adding
this suite changes the generated suite counts and pending inventory, so this
proposal regenerates `README.md`, `site/index.html`, and the scoreboard chart
spec with the repository generators. `gen_charts.py --check`,
`gen_site.py --check`, and `validate_receipts.py` pass on the updated tree; all
162 existing receipt files and 3 chart specs validate. No receipt or measured
headline was added.

The CI workflow now includes this suite in its path filter and manual suite
selector, runs its shell/Python syntax checks, and reads a suite-local
`.blood-version` when present (falling back to the root pin otherwise). This
suite uses Blood 0.0.25; the root pin remains unchanged for existing suites.
Because this change modifies the workflow file, the repository's existing
`toolchain` path filter will run the full suite matrix as well as this suite.
The prior fork PR run was `action_required` with no jobs, so the repository
maintainer must approve Actions for this fork before GitHub can report those
checks.

The pull request remains exploratory and makes no official performance
claim.

The pilot results are directional only: seven samples, no locked `bbench`
session, and one-minute host load around 3, above the repository's 0.5 gate.
`pilot-results.json` preserves the samples and load readings.
