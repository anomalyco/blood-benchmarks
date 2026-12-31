#!/bin/sh
set -eu
case "${1:---smoke}" in
  --smoke) MODE=smoke;;
  --measure) MODE=measure;;
  *) echo "Usage: $0 [--smoke|--measure]" >&2; exit 2;;
esac
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
TOP=$(CDPATH= cd -- "$HERE/../../.." && pwd)
BUILD="$HERE/build"
DATA="$HERE/data/generated"
mkdir -p "$BUILD" "$DATA"
export LC_ALL=C TZ=UTC BLOOD_CPU=x86-64-v3 BLOOD_DAEMON=0
# Use a locally verified, matching toolchain; do not silently update.
blood --version | grep -q '^blood 0\.0\.23 '
rustc --version | grep -q '^rustc 1\.101\.0 '
command -v objdump >/dev/null
command -v strip >/dev/null
if [ "${OFFLINE:-0}" != 1 ]; then (cd "$HERE/rust" && cargo fetch --locked); fi
(cd "$HERE/blood" && blood check && blood lint && blood test)
(cd "$HERE/rust" && cargo test --locked --offline --target-dir "$BUILD/rust-tests")

for lto in release thin; do
  if [ "$lto" = thin ]; then
    BLOOD_LTO=thin; RUST_LTO=thin
  else
    BLOOD_LTO=off; RUST_LTO=false
  fi
  (cd "$HERE/blood" && blood build --release --opt 3 --lto "$BLOOD_LTO" -o "$BUILD/blood-$lto")
  for overflow in default checked; do
    if [ "$overflow" = checked ]; then CHECKED=true; else CHECKED=false; fi
    variant="rust-$lto-$overflow"
    (cd "$HERE/rust" && CARGO_PROFILE_RELEASE_LTO="$RUST_LTO" CARGO_PROFILE_RELEASE_OVERFLOW_CHECKS="$CHECKED" RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --locked --offline --release --target-dir "$BUILD/$variant-target")
    cp "$BUILD/$variant-target/release/strict-json-aggregation" "$BUILD/$variant"
  done
done

# Keep build receipts local. Reject binaries whose disassembly uses ZMM registers.
for name in blood-release blood-thin rust-release-default rust-release-checked rust-thin-default rust-thin-checked; do
  strip --strip-all "$BUILD/$name"
  objdump -d "$BUILD/$name" > "$BUILD/$name.dis"
  if grep -Eq '%zmm[0-9]+' "$BUILD/$name.dis"; then
    echo "AVX-512 register present: $name. Refusing official measurement." >&2
    exit 1
  fi
  rm "$BUILD/$name.dis"
done
(cd "$BUILD" && sha256sum blood-release blood-thin rust-release-default rust-release-checked rust-thin-default rust-thin-checked > binaries.sha256)

if [ "$MODE" = smoke ]; then
  python3 "$HERE/corpus.py" generate --smoke --output "$DATA"
else
  python3 "$HERE/corpus.py" generate --output "$DATA"
fi
verify() {
  python3 "$HERE/corpus.py" verify --output "$DATA" \
   --bin "$BUILD/blood-release" --bin "$BUILD/blood-thin" \
   --bin "$BUILD/rust-release-default" --bin "$BUILD/rust-release-checked" \
   --bin "$BUILD/rust-thin-default" --bin "$BUILD/rust-thin-checked"
}
verify
BLOOD_RT_SCRUB=1 verify
if [ "$MODE" = smoke ]; then
  echo "Smoke parity verified, including scrub. No performance claims."
  exit 0
fi

# Official measurements are optional and require the upstream bbench tool.
# Never create substitute/handwritten receipts.
: "${BBENCH:=bbench}"
command -v "$BBENCH" >/dev/null || { echo "bbench missing; parity complete, no official receipt." >&2; exit 127; }
: "${PIN_CPU:=2}"
command -v taskset >/dev/null
# Avoid ambiguous command quoting in bbench string operands.
case "$HERE" in *[!a-zA-Z0-9_./-]*) echo "Run in a path without spaces or shell metacharacters." >&2; exit 2;; esac
for size in small medium large; do
  input="$DATA/$size.json"
  # The upstream wrapper enforces --hw --max-load 0.5 --lock --json.
  # A/A is separate from actual contenders; no comparison between LTO modes.
  for lto in release thin; do
    BBENCH="$BBENCH" taskset -c "$PIN_CPU" sh "$TOP/harness/run.sh" "$BUILD/aa-$size-$lto.json" \
      --order abba --runs 10 --warmup 3 --verify \
      -n aa-a "$BUILD/blood-$lto $input" -n aa-b "$BUILD/blood-$lto $input"
    BBENCH="$BBENCH" taskset -c "$PIN_CPU" sh "$TOP/harness/run.sh" "$BUILD/strict-aggregation-$size-$lto.json" \
      --order abba --runs 10 --warmup 3 --verify \
      -n "blood-$lto" "$BUILD/blood-$lto $input" \
      -n "rust-$lto-default" "$BUILD/rust-$lto-default $input" \
      -n "rust-$lto-checked" "$BUILD/rust-$lto-checked $input"
  done
done
echo "Local bbench receipts need maintainer review before publishing."
