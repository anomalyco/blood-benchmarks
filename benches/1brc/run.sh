#!/bin/sh
# Reproducible POSIX sh wrapper for suite: 1brc (pinned to anomalyco/blood).
# Builds blood_1brc (--release and --release --lto=thin), c_1brc, rust_1brc, and
# gen_1brc, verifies exact stdout parity on 10M and 1B rows (plus BLOOD_RT_SCRUB=1),
# checks 0 %zmm, and runs bbench with hardware PMU counters.
#
# Environment knobs:
#   BLOOD_SRC=/path/to/blood   (optional local checkout; otherwise clones BLOOD_REPO)
#   BLOOD=blood                        (path to Blood 0.0.13 compiler binary)
#   BBENCH=bbench                      (path to bbench binary)
#   CLANG=clang-23                     (path to clang binary)
#   RUSTC=rustc                        (path to rustc binary)
#   BLOOD_CPU=x86-64-v3                (target CPU)
#   BLOOD_JOBS=3                       (parallel Blood compiler jobs)
#   MAX_LOAD=0.5                       (primary bbench --max-load threshold)
#   MAX_LOAD_FALLBACK=0.5              (fallback if host load exceeds MAX_LOAD; 0.5 fails closed)
#   PIN_CPU=2                          (CPU core for 1T taskset pinning)
#   SKIP_1B=0                          (set to 1 to skip generating/timing the 12.85 GiB 1B file)
#   KEEP_DATA=0                        (set to 1 to keep generated measurements_*.txt files)
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BLOOD_REPO="${BLOOD_REPO:-https://github.com/anomalyco/blood.git}"
BLOOD_COMMIT="d55636d4ce536d48b0efaa3c3886f1fe924b7641"

BLOOD=${BLOOD:-blood}
BBENCH=${BBENCH:-bbench}
CLANG=${CLANG:-clang-23}
RUSTC=${RUSTC:-rustc}

export LC_ALL=C
export BLOOD_CPU=${BLOOD_CPU:-x86-64-v3}
export BLOOD_JOBS=${BLOOD_JOBS:-3}

MAX_LOAD=${MAX_LOAD:-0.5}
MAX_LOAD_FALLBACK=${MAX_LOAD_FALLBACK:-0.5}
PIN_CPU=${PIN_CPU:-2}
SKIP_1B=${SKIP_1B:-0}
KEEP_DATA=${KEEP_DATA:-0}

OUT_DIR=${OUT_DIR:-"$DIR/out"}
BIN_DIR="$OUT_DIR/bin"
RES_DIR="$OUT_DIR/bbench"
GEN_DIR=${GEN_DIR:-"$DIR/data/generated"}
DB_DIR=${DB_DIR:-"$DIR/.blood-db-1brc"}
WS_DIR="$GEN_DIR/ws"
LOCK_DIR="$GEN_DIR/bbench-epoch-lock"

mkdir -p "$BIN_DIR" "$RES_DIR" "$GEN_DIR"

cleanup() {
    if [ "$KEEP_DATA" -ne 1 ]; then
        rm -f "$GEN_DIR"/measurements_*.txt "$GEN_DIR"/measurements_*.txt.part*
    fi
}
trap cleanup EXIT INT TERM

echo "==> [1/6] Locating $BLOOD_REPO @ $BLOOD_COMMIT"
if [ -n "${BLOOD_SRC:-}" ]; then
    SRC_ROOT="$BLOOD_SRC"
else
    SRC_ROOT="$GEN_DIR/blood"
    if [ ! -d "$SRC_ROOT/.git" ]; then
        git clone --filter=blob:none --no-checkout "$BLOOD_REPO" "$SRC_ROOT"
    fi
    git -C "$SRC_ROOT" fetch --depth 1 origin "$BLOOD_COMMIT" 2>/dev/null || true
    git -C "$SRC_ROOT" checkout --detach "$BLOOD_COMMIT"
fi

echo "==> [2/6] Staging workspace and building Blood, C, Rust, and generator"
rm -rf "$WS_DIR" "$DB_DIR"
mkdir -p "$WS_DIR"
cp -a "$SRC_ROOT/std" "$WS_DIR/std"
cp -a "$SRC_ROOT/bench/1brc" "$WS_DIR/brc"
printf 'Workspace {\n    members: ["std", "brc"]\n}\n' > "$WS_DIR/workspace.blood"

(
    cd "$WS_DIR"
    "$BLOOD" --db "$DB_DIR" load .
    "$BLOOD" --db "$DB_DIR" check brc/
    "$BLOOD" --db "$DB_DIR" lint brc/
    BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$BLOOD" --db "$DB_DIR" test brc/
    "$BLOOD" --db "$DB_DIR" build brc.main --release -o "$BIN_DIR/blood_1brc"
    "$BLOOD" --db "$DB_DIR" build brc.main --release --lto=thin -o "$BIN_DIR/blood_1brc_thin"
)

"$CLANG" -O3 -march="$BLOOD_CPU" -pthread "$WS_DIR/brc/gen_1brc.c" -lm -o "$BIN_DIR/gen_1brc"
"$CLANG" -O3 -march="$BLOOD_CPU" -pthread "$WS_DIR/brc/c_1brc.c" -lm -o "$BIN_DIR/c_1brc"
"$CLANG" -O3 -march="$BLOOD_CPU" -flto=thin -pthread "$WS_DIR/brc/c_1brc.c" -lm -o "$BIN_DIR/c_1brc_thin"
"$RUSTC" -O -C target-cpu="$BLOOD_CPU" "$WS_DIR/brc/rust_1brc.rs" -o "$BIN_DIR/rust_1brc"
"$RUSTC" -C opt-level=3 -C lto=thin -C codegen-units=1 -C target-cpu="$BLOOD_CPU" -C panic=abort \
    "$WS_DIR/brc/rust_1brc.rs" -o "$BIN_DIR/rust_1brc_thin"

if command -v objdump >/dev/null 2>&1; then
    echo "==> [3/6] Verifying 0 %zmm instructions (BLOOD_CPU=$BLOOD_CPU)"
    for b in blood_1brc blood_1brc_thin c_1brc c_1brc_thin rust_1brc rust_1brc_thin; do
        zmm=$(objdump -d "$BIN_DIR/$b" | grep -c '%zmm' || true)
        echo "    %zmm=$zmm  $b"
        if [ "$BLOOD_CPU" = "x86-64-v3" ] && [ "$zmm" -ne 0 ]; then
            echo "error: unexpected AVX-512 %zmm instruction in $b" >&2
            exit 1
        fi
    done
fi

echo "==> [4/6] Generating 10M corpus and verifying parity + scrub"
M10="$GEN_DIR/measurements_10m.txt"
"$BIN_DIR/gen_1brc" 10000000 "$M10"
ref_sha=""
for b in blood_1brc blood_1brc_thin c_1brc c_1brc_thin rust_1brc rust_1brc_thin; do
    "$BIN_DIR/$b" "$M10" > "$GEN_DIR/${b}_10m.out"
    got=$(sha256sum "$GEN_DIR/${b}_10m.out" | awk '{print $1}')
    if [ -z "$ref_sha" ]; then
        ref_sha="$got"
    elif [ "$got" != "$ref_sha" ]; then
        echo "error: 10M parity mismatch for $b: $got != $ref_sha" >&2
        exit 1
    fi
done
for b in blood_1brc blood_1brc_thin; do
    BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$BIN_DIR/$b" "$M10" > "$GEN_DIR/${b}_10m_scrub.out"
    got=$(sha256sum "$GEN_DIR/${b}_10m_scrub.out" | awk '{print $1}')
    if [ "$got" != "$ref_sha" ]; then
        echo "error: 10M scrub parity mismatch for $b" >&2
        exit 1
    fi
done
echo "    10M parity OK (sha256=$ref_sha)"

run_bb() {
    name="$1"; mode="$2"; shift 2
    prefix=""
    if [ "$mode" = "1t" ] && command -v taskset >/dev/null 2>&1; then
        prefix="taskset -c $PIN_CPU"
    fi
    echo ">>> $name ($mode)"
    set +e
    # shellcheck disable=SC2086
    $prefix "$BBENCH" --hw --max-load "$MAX_LOAD" --lock="$LOCK_DIR" --color never --quiet \
        -e LC_ALL=C \
        --json "$RES_DIR/${name}.json" --markdown "$RES_DIR/${name}.md" \
        "$@"
    rc=$?
    set -e
    if [ "$rc" -eq 2 ] && [ "$MAX_LOAD_FALLBACK" != "$MAX_LOAD" ]; then
        echo "    host load > $MAX_LOAD; retrying with --max-load $MAX_LOAD_FALLBACK"
        # shellcheck disable=SC2086
        $prefix "$BBENCH" --hw --max-load "$MAX_LOAD_FALLBACK" --lock="$LOCK_DIR" --color never --quiet \
            -e LC_ALL=C \
            --json "$RES_DIR/${name}.json" --markdown "$RES_DIR/${name}.md" \
            "$@"
    elif [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi
}

echo "==> [5/6] Running 10M benchmarks"
run_bb 10m_mt_all6_abba mt --order abba --runs 10 --warmup 3 \
    -n c-rel "$BIN_DIR/c_1brc $M10" \
    -n c-thin "$BIN_DIR/c_1brc_thin $M10" \
    -n rust-rel "$BIN_DIR/rust_1brc $M10" \
    -n rust-thin "$BIN_DIR/rust_1brc_thin $M10" \
    -n blood-rel "$BIN_DIR/blood_1brc $M10" \
    -n blood-thin "$BIN_DIR/blood_1brc_thin $M10"

run_bb 10m_1t_abba 1t --order abba --runs 10 --warmup 3 \
    -n rust-rel "$BIN_DIR/rust_1brc $M10" \
    -n rust-thin "$BIN_DIR/rust_1brc_thin $M10" \
    -n blood-rel "$BIN_DIR/blood_1brc $M10" \
    -n blood-thin "$BIN_DIR/blood_1brc_thin $M10"

if [ "$SKIP_1B" -eq 1 ]; then
    echo "==> [6/6] SKIP_1B=1 set; skipping 1B corpus"
    exit 0
fi

echo "==> [6/6] Generating 1B corpus, verifying vs expected_1b.out, and running bbench"
M1B="$GEN_DIR/measurements_1b.txt"
EXP="$WS_DIR/brc/expected_1b.out"
"$BIN_DIR/gen_1brc" 1000000000 "$M1B"
for b in blood_1brc blood_1brc_thin c_1brc c_1brc_thin rust_1brc rust_1brc_thin; do
    "$BIN_DIR/$b" "$M1B" > "$GEN_DIR/${b}_1b.out"
    if ! cmp -s "$EXP" "$GEN_DIR/${b}_1b.out"; then
        echo "error: 1B parity mismatch vs expected_1b.out for $b" >&2
        exit 1
    fi
done
echo "    1B parity OK vs expected_1b.out"

run_bb 1b_mt_all6_abba mt --order abba --runs 5 --warmup 1 \
    -n c-rel "$BIN_DIR/c_1brc $M1B" \
    -n c-thin "$BIN_DIR/c_1brc_thin $M1B" \
    -n rust-rel "$BIN_DIR/rust_1brc $M1B" \
    -n rust-thin "$BIN_DIR/rust_1brc_thin $M1B" \
    -n blood-rel "$BIN_DIR/blood_1brc $M1B" \
    -n blood-thin "$BIN_DIR/blood_1brc_thin $M1B"

echo "Done. Raw bbench receipts written to $RES_DIR"
