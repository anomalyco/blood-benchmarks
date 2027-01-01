#!/bin/sh
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BLOOD_BIN=${BLOOD_BIN:-}

if [ -z "$BLOOD_BIN" ]; then
    BLOOD_BIN=$(command -v blood || true)
fi
if [ -z "$BLOOD_BIN" ]; then
    echo "Set BLOOD_BIN to the v0.0.25 executable." >&2
    exit 2
fi
export BLOOD_BIN

case "${1:-}" in
    --smoke)
        cargo fmt --manifest-path "$DIR/rust/Cargo.toml" --check
        cargo test --locked --manifest-path "$DIR/rust/Cargo.toml"
        temp_dir=$(mktemp -d)
        trap 'rm -rf "$temp_dir"' EXIT HUP INT TERM
        (
            cd "$DIR/blood"
            "$BLOOD_BIN" check --db "$temp_dir/blood-check"
            "$BLOOD_BIN" lint --db "$temp_dir/blood-lint"
            BLOOD_NO_VERDICT_CACHE=1 "$BLOOD_BIN" test --db "$temp_dir/blood-test"
        )
        ;;
    --measure)
        exec cargo run --locked --manifest-path "$DIR/rust/Cargo.toml" --bin benchmark_iteration
        ;;
    *)
        echo "Usage: $0 --smoke | --measure" >&2
        exit 2
        ;;
esac
