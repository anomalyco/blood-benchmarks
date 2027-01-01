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
