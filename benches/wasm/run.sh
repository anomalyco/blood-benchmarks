#!/bin/sh
# Reproducible POSIX sh wrapper for suite: wasm (pinned to anomalyco/blood).
# Builds the 6-workload freestanding wasm32-unknown-unknown Blood-vs-Rust duel
# (`bench/wasm/`) from isolated staged workspaces (never mutating BLOOD_SRC),
# verifies expected.tsv parity, and runs `run.mjs` on Node (V8) and Bun (JSC).
#
# Distinct from `benches/wasm-opt` (native bwasmopt optimizer) and the private
# standalone `bwasm` runtime.
#
# Environment knobs:
#   BLOOD_SRC=/path/to/blood   (optional local checkout; otherwise clones BLOOD_REPO)
#   BLOOD=blood                        (path to Blood 0.0.16 compiler binary)
#   RUSTC=rustc                        (path to rustc with wasm32-unknown-unknown target)
#   CARGO=cargo                        (path to cargo binary)
#   NODE=node                          (path to Node.js binary for V8)
#   BUN=bun                            (path to Bun binary for JSC)
#   OUT=benches/wasm/out               (output directory, or .json path for JSON report)
#   BLOOD_JOBS=3                       (parallel Blood compiler jobs)
#   VERIFY_EXPECTED_SHA=1              (set to 0 to skip checking expected.tsv pinned SHA-256)
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
CALL_PWD=$(pwd)

BLOOD_REPO="${BLOOD_REPO:-https://github.com/anomalyco/blood.git}"
BLOOD_COMMIT="bcacd7b04e26af0800db9f49193a6f3a68c6b8b5"
EXPECTED_TSV_SHA256="d05364542fe655769a6de19b42648840766a4c1bc9d61523fe6a3bb8879d284a"

BLOOD=${BLOOD:-blood}
RUSTC=${RUSTC:-rustc}
CARGO=${CARGO:-cargo}
NODE=${NODE:-node}
BUN=${BUN:-bun}
OUT=${OUT:-"$DIR/out"}
VERIFY_EXPECTED_SHA=${VERIFY_EXPECTED_SHA:-1}

export LC_ALL=C
export BLOOD_JOBS=${BLOOD_JOBS:-3}
export BLOOD_STD_STORE=${BLOOD_STD_STORE:-0}

GEN_DIR=${GEN_DIR:-"$DIR/data/generated"}
DB_DIR=${DB_DIR:-"$DIR/.blood-db-wasm"}

abs_path() {
    case "$1" in
        /*) printf '%s\n' "$1" ;;
        *) printf '%s/%s\n' "$CALL_PWD" "$1" ;;
    esac
}

resolve_cmd() {
    case "$1" in
        */*)
            p=$(abs_path "$1")
            if [ -x "$p" ] && [ ! -d "$p" ]; then
                printf '%s\n' "$p"
                return 0
            fi
            return 1
            ;;
        *)
            command -v "$1" 2>/dev/null || return 1
            ;;
    esac
}

file_sha256() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print $1}'
    else
        echo "error: neither sha256sum nor shasum found" >&2
        exit 2
    fi
}

BLOOD_BIN=$(resolve_cmd "$BLOOD") || {
    echo "error: Blood compiler not found or not executable: $BLOOD" >&2
    exit 2
}
RUSTC_BIN=$(resolve_cmd "$RUSTC") || {
    echo "error: rustc not found or not executable: $RUSTC" >&2
    exit 2
}
CARGO_BIN=$(resolve_cmd "$CARGO") || {
    echo "error: cargo not found or not executable: $CARGO" >&2
    exit 2
}

NODE_BIN=""
if NODE_BIN=$(resolve_cmd "$NODE"); then :; else NODE_BIN=""; fi
BUN_BIN=""
if BUN_BIN=$(resolve_cmd "$BUN"); then :; else BUN_BIN=""; fi
if [ -z "$NODE_BIN" ] && [ -z "$BUN_BIN" ]; then
    echo "error: neither NODE ($NODE) nor BUN ($BUN) is executable" >&2
    exit 2
fi

OUT_ABS=$(abs_path "$OUT")
case "$OUT_ABS" in
    *.json)
        OUT_IS_JSON=1
        OUT_DIR=$(dirname -- "$OUT_ABS")
        ;;
    *)
        OUT_IS_JSON=0
        OUT_DIR="$OUT_ABS"
        ;;
esac
mkdir -p "$OUT_DIR" "$GEN_DIR"

echo "==> [1/4] Locating $BLOOD_REPO @ $BLOOD_COMMIT" >&2
if [ -n "${BLOOD_SRC:-}" ]; then
    SRC_ROOT=$(abs_path "$BLOOD_SRC")
    if [ ! -d "$SRC_ROOT" ]; then
        echo "error: BLOOD_SRC does not exist: $SRC_ROOT" >&2
        exit 2
    fi
    if [ "${ALLOW_UNPINNED_SRC:-0}" != "1" ]; then
        if [ -d "$SRC_ROOT/.git" ] || [ -f "$SRC_ROOT/.git" ]; then
            ACTUAL_COMMIT=$(git -C "$SRC_ROOT" rev-parse HEAD 2>/dev/null || true)
            if [ "$ACTUAL_COMMIT" != "$BLOOD_COMMIT" ]; then
                echo "error: BLOOD_SRC HEAD ($ACTUAL_COMMIT) != pinned $BLOOD_COMMIT (set ALLOW_UNPINNED_SRC=1 to override)" >&2
                exit 2
            fi
            if [ -n "$(git -C "$SRC_ROOT" status --porcelain --untracked-files=no 2>/dev/null)" ]; then
                echo "error: BLOOD_SRC has uncommitted tracked changes (set ALLOW_UNPINNED_SRC=1 to override)" >&2
                exit 2
            fi
        else
            echo "error: BLOOD_SRC is not a git checkout; cannot verify pinned $BLOOD_COMMIT (set ALLOW_UNPINNED_SRC=1 to override)" >&2
            exit 2
        fi
    fi
else
    SRC_ROOT="$GEN_DIR/blood"
    if [ ! -d "$SRC_ROOT/.git" ]; then
        git clone --filter=blob:none --no-checkout "$BLOOD_REPO" "$SRC_ROOT" >&2
    fi
    git -C "$SRC_ROOT" fetch --depth 1 origin "$BLOOD_COMMIT" >/dev/null 2>&1 || true
    git -C "$SRC_ROOT" checkout --detach "$BLOOD_COMMIT" >&2
fi
SRC_ROOT=$(CDPATH= cd -- "$SRC_ROOT" && pwd)

WASM_SRC="$SRC_ROOT/bench/wasm"
EXPECTED_SRC="$WASM_SRC/expected.tsv"
if [ ! -f "$EXPECTED_SRC" ]; then
    echo "error: missing $EXPECTED_SRC" >&2
    exit 2
fi

if [ "$VERIFY_EXPECTED_SHA" -eq 1 ]; then
    got_sha=$(file_sha256 "$EXPECTED_SRC")
    if [ "$got_sha" != "$EXPECTED_TSV_SHA256" ]; then
        echo "error: expected.tsv SHA-256 mismatch: got $got_sha, expected $EXPECTED_TSV_SHA256" >&2
        exit 1
    fi
fi
for wl in csv_parse csv_count regex_teddy json_ndjson blake3_4mb sha256_4mb; do
    if ! grep -Eq "^${wl}[[:space:]]+[0-9]+[[:space:]]+[0-9]+$" "$EXPECTED_SRC"; then
        echo "error: expected.tsv missing pinned row for workload: $wl" >&2
        exit 1
    fi
done

echo "==> [2/4] Staging isolated Blood workspace and building blood_bench.wasm" >&2
WS_DIR="$GEN_DIR/ws"
rm -rf "$WS_DIR" "$DB_DIR"
mkdir -p "$WS_DIR/pkg" "$WS_DIR/bench/wasm"
cp -R "$SRC_ROOT/std" "$WS_DIR/std"
cp -R "$SRC_ROOT/pkg/csv" "$WS_DIR/pkg/csv"
cp -R "$SRC_ROOT/pkg/regex" "$WS_DIR/pkg/regex"
if [ -d "$SRC_ROOT/pkg/verify" ]; then
    cp -R "$SRC_ROOT/pkg/verify" "$WS_DIR/pkg/verify"
    WS_MEMBERS='["std", "pkg/csv", "pkg/regex", "pkg/verify", "bench/wasm/blood"]'
else
    WS_MEMBERS='["std", "pkg/csv", "pkg/regex", "bench/wasm/blood"]'
fi
cp -R "$WASM_SRC/blood" "$WS_DIR/bench/wasm/blood"
printf 'Workspace {\n    members: %s\n}\n' "$WS_MEMBERS" > "$WS_DIR/workspace.blood"

BLOOD_WASM="$OUT_DIR/blood_bench.wasm"
(
    cd "$WS_DIR"
    "$BLOOD_BIN" --db "$DB_DIR" load --stage-only . >&2
    "$BLOOD_BIN" --db "$DB_DIR" check bench/wasm/blood/ >&2
    "$BLOOD_BIN" --db "$DB_DIR" build bench.wasm.root \
        --emit cdylib --target wasm32-unknown-unknown -o "$BLOOD_WASM" >&2
)

echo "==> [3/4] Staging Rust rival and building rust_bench.wasm" >&2
RUST_STAGE="$GEN_DIR/rust"
RUST_TARGET_DIR="$GEN_DIR/rust-target"
rm -rf "$RUST_STAGE"
cp -R "$WASM_SRC/rust" "$RUST_STAGE"
RUST_WASM="$OUT_DIR/rust_bench.wasm"
(
    cd "$RUST_STAGE"
    RUSTC="$RUSTC_BIN" CARGO_TARGET_DIR="$RUST_TARGET_DIR" \
        "$CARGO_BIN" build --release --locked --target wasm32-unknown-unknown >&2
)
cp "$RUST_TARGET_DIR/wasm32-unknown-unknown/release/bench_wasm_rust.wasm" "$RUST_WASM"

echo "==> [4/4] Running run.mjs duel with expected.tsv parity" >&2
RUN_STAGE="$GEN_DIR/wasm-run"
mkdir -p "$RUN_STAGE/fixtures" "$RUN_STAGE/out"
cp "$WASM_SRC/run.mjs" "$RUN_STAGE/run.mjs"
cp "$EXPECTED_SRC" "$RUN_STAGE/expected.tsv"
cp "$WASM_SRC/fixtures/SHA256SUMS" "$RUN_STAGE/fixtures/SHA256SUMS"

BOTH=0
if [ -n "$NODE_BIN" ] && [ -n "$BUN_BIN" ]; then
    BOTH=1
fi

run_rt() {
    rt_name="$1"
    rt_bin="$2"
    if [ "$OUT_IS_JSON" -eq 1 ]; then
        if [ "$BOTH" -eq 1 ]; then
            json_out="${OUT_ABS%.json}-${rt_name}.json"
        else
            json_out="$OUT_ABS"
        fi
    else
        json_out="$OUT_DIR/wasm-duel-${rt_name}.json"
    fi
    echo ">>> $rt_name ($rt_bin)" >&2
    "$rt_bin" "$RUN_STAGE/run.mjs" \
        --blood "$BLOOD_WASM" \
        --rust "$RUST_WASM" \
        --fixtures "$RUN_STAGE/fixtures" \
        --expected "$RUN_STAGE/expected.tsv" \
        --json "$json_out"
    if [ -f "$RUN_STAGE/out/report-${rt_name}.md" ]; then
        cp "$RUN_STAGE/out/report-${rt_name}.md" "$OUT_DIR/report-${rt_name}.md"
    fi
}

if [ -n "$NODE_BIN" ]; then
    run_rt node "$NODE_BIN"
fi
if [ -n "$BUN_BIN" ]; then
    run_rt bun "$BUN_BIN"
fi

echo "Done. Wasm duel outputs written to $OUT_DIR" >&2
