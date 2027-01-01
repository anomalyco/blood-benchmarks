# Small Reader Text Slice Iteration Probe

**Status:** exploratory source-only proposal. It has no official `bbench.v1`
receipt and contributes no number to the main scoreboard. The first local
pilot is kept in `pilot-results.json`; it ran on a busy host and did not use
the repository's locked `bbench` procedure.

## Scope

The same Rust and Blood fixtures cover four isolated text-processing slices:

- Hebrew head-vowel eligibility and its coverage threshold;
- default transliteration cleanup;
- footnote marker pairing;
- Unicode word splitting.

The Blood and Rust tests contain 13 corresponding test groups. This probes the
compiler/test feedback loop on small code. It does not measure runtime speed,
full-application builds, mobile targets, or the normalization FFI spike, which
is kept in the separate [public prototype repository](https://github.com/bayfitt/blood-reader-iteration).

## Run checks

Use the Blood v0.0.25 Linux toolchain and Rust/Cargo 1.99.1. The repository's
root compiler pin is unchanged; this suite has a local `.blood-version`.

```sh
sh benches/reader-text-iteration/run.sh --smoke
sh benches/reader-text-iteration/run.sh --measure
```

If Blood is not on `PATH`, set `BLOOD_BIN` to the installed v0.0.25
executable before running either command.

The smoke command runs Rust formatting and tests, then Blood `check`, `lint`,
and uncached tests. The measurement command alternates fresh source edits and
compiler/test commands, records warm no-op and edit-to-test timings, checks
Blood's executed/cached counts, and restores both sources to the baseline.
Each run rewrites the pilot JSON file; review it before committing a new
measurement.

## Pilot reading

The seven-sample edit-to-test medians were **252 ms for Rust** and **456 ms
for Blood**. Blood executed four affected groups and reused nine cached
results. With verdict caching disabled, the warm Blood median was **402 ms**
versus **61 ms** for Rust. An unchanged-source Blood result of **11.7 ms** was
a full cache hit and executed zero tests.

These timings are directional. The recorded one-minute host load was around
3, above the repository's 0.5 qualification gate; the pilot had seven samples,
not ten, and was not measured with `bbench --hw --lock`. Keep the suite
exploratory until a quiet-host run follows the repository methodology and
produces a reviewed receipt.

## Source and licenses

`SOURCE-NOTICE.md` describes the adapted Reader behavior and attribution.
The copied footnote helpers and Hebrew transliteration attribution retain
their full MIT notices in the suite directory. The full Reader application,
its data, private checkout metadata, and generated binaries are not included.
