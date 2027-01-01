# Reader text iteration suite

This is a source-only, exploratory companion to `compile-scale`. It compares
the edit-to-test loop for four small Reader text-processing slices in Rust and
Blood. The Rust and Blood fixtures exercise the same expected behavior.

The suite does not add a headline, chart, or official `bbench.v1` receipt. Its
pilot JSON is separate from `results/` because the initial run used seven
samples on a busy host and did not use the locked hardware-counter harness.
The suite stays pending until an official qualifying receipt is available.

The full application is not included. The copied helper attribution and
license notices are included next to the suite, and the source is also
available at <https://github.com/bayfitt/blood-reader-iteration>.

The generated README, site, and scoreboard spec are refreshed from the host's
generators. Host CI selects this suite, honors its local Blood 0.0.25 pin
(the root repository pin is 0.0.29), and checks the shell runner and Rust
fixture. The iteration driver is a Rust binary
so the repository's no-new-Python ratchet remains intact. Editing the shared
workflow and install action schedules the full standalone suite matrix. GitHub
gated the earlier fork run as `action_required` before starting jobs, so hosted
CI needs maintainer approval for this fork.

The latest upstream main CI run for `3834e197` passed all 18 jobs
([run](https://github.com/anomalyco/blood-benchmarks/actions/runs/53045215462)).
