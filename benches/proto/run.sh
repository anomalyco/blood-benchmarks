#!/bin/sh
# Reproducible POSIX sh runner for the `proto` suite:
# Compares Blood `pkg/proto` (pinned to anomalyco/blood@d55636d4) against
# Rust `prost` 0.14.6 and Go `google.golang.org/protobuf` v1.36.12.
#
# Usage:
#   BLOOD_REPO=/path/to/blood ./run.sh
#
# Optional environment knobs:
#   BLOOD=blood                 Path to Blood compiler binary
#   BBENCH=bbench               Path to bbench binary
#   BLOOD_CPU=x86-64-v3         Target CPU for Blood builds
#   BLOOD_JOBS=3                Parallel Blood compiler jobs
#   PIN_CPU=2                   CPU core for 1T taskset pinning
#   RUNS=10                     Timed ABBA runs per workload
#   WARMUP=3                    Untimed warmup runs per workload
#   MAX_LOAD=0.5                Primary bbench --max-load threshold
#   MAX_LOAD_FALLBACK=0.5       Fallback if host 1m load exceeds MAX_LOAD (0.5 fails closed)
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BLOOD_REPO=${BLOOD_REPO:-""}
if [ -z "$BLOOD_REPO" ] || [ ! -d "$BLOOD_REPO/pkg/proto" ]; then
    echo "error: set BLOOD_REPO to a checkout containing pkg/proto (pinned: d55636d4ce536d48b0efaa3c3886f1fe924b7641)" >&2
    exit 2
fi

BLOOD=${BLOOD:-blood}
BBENCH=${BBENCH:-bbench}
PIN_CPU=${PIN_CPU:-2}
RUNS=${RUNS:-10}
WARMUP=${WARMUP:-3}
MAX_LOAD=${MAX_LOAD:-0.5}
MAX_LOAD_FALLBACK=${MAX_LOAD_FALLBACK:-0.5}

export LC_ALL=C
export BLOOD_CPU=${BLOOD_CPU:-x86-64-v3}
export BLOOD_JOBS=${BLOOD_JOBS:-3}

WORK="$DIR/.work"
WS="$WORK/ws"
DB="$WORK/db-proto"
BIN="$WORK/bin"
DATA="$DIR/data/generated"
RES="$WORK/results"

rm -rf "$WORK" "$DATA"
mkdir -p "$WS/pkg" "$WS/proto_bench" "$BIN" "$DATA" "$RES"

echo "==> [1/6] Staging workspace and building Blood pkg/proto harness..."
cp -a "$BLOOD_REPO/pkg/proto" "$WS/pkg/proto"
cp "$DIR/blood/package.blood" "$DIR/blood/main.blood" "$WS/proto_bench/"
cat > "$WS/workspace.blood" <<'EOF'
Workspace {
    members: ["pkg/proto", "proto_bench"]
}
EOF

(
    cd "$WS"
    "$BLOOD" --db "$DB" load .
    "$BLOOD" --db "$DB" check proto_bench/
    "$BLOOD" --db "$DB" lint proto_bench/
    "$BLOOD" --db "$DB" test pkg/proto/wire_tests.blood pkg/proto/codec_tests.blood \
        pkg/proto/packed_tests.blood pkg/proto/limits_tests.blood \
        pkg/proto/scalar_tests.blood pkg/proto/message_tests.blood pkg/proto/unknown_tests.blood
    BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$BLOOD" --db "$DB" test proto_bench/main.blood
    "$BLOOD" --db "$DB" build --release proto_bench.main -o "$BIN/proto-blood-rel"
    "$BLOOD" --db "$DB" build --release --lto=thin proto_bench.main -o "$BIN/proto-blood-thin"
)

echo "==> [2/6] Building Rust prost 0.14.6 rivals..."
(
    cd "$DIR/rust"
    RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --release --locked
    cp target/release/proto-bench-rs "$BIN/proto-rust"
    CARGO_PROFILE_RELEASE_LTO=thin RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --release --locked --target-dir target-thin
    cp target-thin/release/proto-bench-rs "$BIN/proto-rust-thin"
    CARGO_PROFILE_RELEASE_OVERFLOW_CHECKS=true RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --release --locked --target-dir target-ovf
    cp target-ovf/release/proto-bench-rs "$BIN/proto-rust-ovf"
)

echo "==> [3/6] Building Go google.golang.org/protobuf v1.36.12 rival..."
(
    cd "$DIR/go"
    GOAMD64=v3 go build -o "$BIN/proto-go" .
)

echo "==> [4/6] Checking ISA (%zmm) and stripped sizes..."
for name in proto-blood-rel proto-blood-thin proto-rust proto-rust-thin proto-rust-ovf proto-go; do
    p="$BIN/$name"
    zmm=$(objdump -d "$p" | grep -c '%zmm' || true)
    raw=$(stat -c '%s' "$p")
    cp "$p" "$p.stripped"
    strip --strip-all "$p.stripped" 2>/dev/null || true
    str=$(stat -c '%s' "$p.stripped")
    rm -f "$p.stripped"
    printf "  %-18s raw=%s stripped=%s zmm=%s\n" "$name" "$raw" "$str" "$zmm"
    case "$name" in
        proto-go) ;;
        *)
            if [ "$zmm" != "0" ]; then
                echo "error: unexpected %zmm instructions in $name ($zmm)" >&2
                exit 1
            fi
            ;;
    esac
done

echo "==> [5/6] Generating corpora and verifying exact wire-byte & decoded parity..."
"$BIN/proto-blood-rel" dump 50000 "$DATA/telemetry.pb"
"$BIN/proto-rust" dump 50000 "$DATA/telemetry-rust.pb"
"$BIN/proto-go" dump 50000 "$DATA/telemetry-go.pb"
cmp "$DATA/telemetry.pb" "$DATA/telemetry-rust.pb"
cmp "$DATA/telemetry.pb" "$DATA/telemetry-go.pb"
rm -f "$DATA/telemetry-rust.pb" "$DATA/telemetry-go.pb"

"$BIN/proto-blood-rel" dump-long 20000 "$DATA/longstr.pb"
"$BIN/proto-rust" dump-long 20000 "$DATA/longstr-rust.pb"
"$BIN/proto-go" dump-long 20000 "$DATA/longstr-go.pb"
cmp "$DATA/longstr.pb" "$DATA/longstr-rust.pb"
cmp "$DATA/longstr.pb" "$DATA/longstr-go.pb"
rm -f "$DATA/longstr-rust.pb" "$DATA/longstr-go.pb"

for corpus in "$DATA/telemetry.pb" "$DATA/longstr.pb"; do
    sha256sum "$corpus"
    "$BIN/proto-blood-rel" hash "$corpus"
    if command -v protoc >/dev/null 2>&1; then
        protoc -I "$DIR/schema" --decode=bench.telemetry.LogBatch "$DIR/schema/telemetry.proto" < "$corpus" > /dev/null
    fi
    ref=$("$BIN/proto-blood-rel" verify "$corpus")
    echo "  verify: $ref"
    for name in proto-blood-thin proto-rust proto-rust-thin proto-rust-ovf proto-go; do
        got=$("$BIN/$name" verify "$corpus")
        if [ "$got" != "$ref" ]; then
            echo "error: verify mismatch for $name on $corpus: $got != $ref" >&2
            exit 1
        fi
    done
done

echo "==> Scrub/nocache sanity check..."
BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$BIN/proto-blood-thin" verify "$DATA/telemetry.pb" >/dev/null
BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$BIN/proto-blood-thin" verify "$DATA/longstr.pb" >/dev/null
BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$BIN/proto-blood-thin" roundtrip "$DATA/longstr.pb" 1 >/dev/null

echo "==> [6/6] Running bbench (--hw --lock --order abba --runs $RUNS --warmup $WARMUP)..."
run_wb() {
    wname="$1"
    shift
    out="$RES/${wname}.json"
    echo "--- $wname ---"
    rc=0
    taskset -c "$PIN_CPU" "$BBENCH" --hw --lock --order abba --runs "$RUNS" --warmup "$WARMUP" --max-load "$MAX_LOAD" --json "$out" "$@" || rc=$?
    if [ "$rc" -eq 0 ]; then
        return 0
    fi
    if [ "$rc" -eq 2 ] && [ "$MAX_LOAD_FALLBACK" != "$MAX_LOAD" ]; then
        echo "  retrying $wname with --max-load $MAX_LOAD_FALLBACK"
        rc=0
        taskset -c "$PIN_CPU" "$BBENCH" --hw --lock --order abba --runs "$RUNS" --warmup "$WARMUP" --max-load "$MAX_LOAD_FALLBACK" --json "$out" "$@" || rc=$?
    fi
    return "$rc"
}

run_wb decode_telemetry \
    -n blood-rel "$BIN/proto-blood-rel decode $DATA/telemetry.pb 5" \
    -n blood-thin "$BIN/proto-blood-thin decode $DATA/telemetry.pb 5" \
    -n rust-prost "$BIN/proto-rust decode $DATA/telemetry.pb 5" \
    -n rust-prost-thin "$BIN/proto-rust-thin decode $DATA/telemetry.pb 5" \
    -n rust-prost-ovf "$BIN/proto-rust-ovf decode $DATA/telemetry.pb 5" \
    -n go-protobuf "$BIN/proto-go decode $DATA/telemetry.pb 5"

run_wb encode_telemetry \
    -n blood-rel "$BIN/proto-blood-rel encode 50000 10" \
    -n blood-thin "$BIN/proto-blood-thin encode 50000 10" \
    -n rust-prost "$BIN/proto-rust encode 50000 10" \
    -n rust-prost-thin "$BIN/proto-rust-thin encode 50000 10" \
    -n rust-prost-ovf "$BIN/proto-rust-ovf encode 50000 10" \
    -n go-protobuf "$BIN/proto-go encode 50000 10"

run_wb encode_fresh_telemetry \
    -n blood-rel "$BIN/proto-blood-rel encode-fresh 50000 10" \
    -n blood-thin "$BIN/proto-blood-thin encode-fresh 50000 10" \
    -n rust-prost "$BIN/proto-rust encode-fresh 50000 10" \
    -n rust-prost-thin "$BIN/proto-rust-thin encode-fresh 50000 10" \
    -n rust-prost-ovf "$BIN/proto-rust-ovf encode-fresh 50000 10" \
    -n go-protobuf "$BIN/proto-go encode-fresh 50000 10"

run_wb roundtrip_telemetry \
    -n blood-rel "$BIN/proto-blood-rel roundtrip $DATA/telemetry.pb 5" \
    -n blood-thin "$BIN/proto-blood-thin roundtrip $DATA/telemetry.pb 5" \
    -n rust-prost "$BIN/proto-rust roundtrip $DATA/telemetry.pb 5" \
    -n rust-prost-thin "$BIN/proto-rust-thin roundtrip $DATA/telemetry.pb 5" \
    -n rust-prost-ovf "$BIN/proto-rust-ovf roundtrip $DATA/telemetry.pb 5" \
    -n go-protobuf "$BIN/proto-go roundtrip $DATA/telemetry.pb 5"

run_wb decode_longstr \
    -n blood-rel "$BIN/proto-blood-rel decode $DATA/longstr.pb 5" \
    -n blood-thin "$BIN/proto-blood-thin decode $DATA/longstr.pb 5" \
    -n rust-prost "$BIN/proto-rust decode $DATA/longstr.pb 5" \
    -n rust-prost-thin "$BIN/proto-rust-thin decode $DATA/longstr.pb 5" \
    -n rust-prost-ovf "$BIN/proto-rust-ovf decode $DATA/longstr.pb 5" \
    -n go-protobuf "$BIN/proto-go decode $DATA/longstr.pb 5"

run_wb encode_longstr \
    -n blood-rel "$BIN/proto-blood-rel encode-long 20000 10" \
    -n blood-thin "$BIN/proto-blood-thin encode-long 20000 10" \
    -n rust-prost "$BIN/proto-rust encode-long 20000 10" \
    -n rust-prost-thin "$BIN/proto-rust-thin encode-long 20000 10" \
    -n rust-prost-ovf "$BIN/proto-rust-ovf encode-long 20000 10" \
    -n go-protobuf "$BIN/proto-go encode-long 20000 10"

run_wb aa_control_decode_telemetry \
    -n blood-thin-a "$BIN/proto-blood-thin decode $DATA/telemetry.pb 5" \
    -n blood-thin-b "$BIN/proto-blood-thin decode $DATA/telemetry.pb 5"

echo "Done. Raw bbench receipts saved under $RES/"