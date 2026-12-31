#!/bin/sh
# Reproducible POSIX sh wrapper for suite: bsqlite (pkg/bsqlite vs C SQLite 3.45.1).
#
# Builds libbsqlite.so from a pinned checkout of anomalyco/blood
# (commit d55636d4ce536d48b0efaa3c3886f1fe924b7641) without vendoring std/ or
# pkg/bsqlite into blood-benchmarks, compiles the official SQLite 3.45.1
# amalgamation with clang-23 -O3 -march=x86-64-v3 -flto=thin, verifies 0 %zmm
# and exact parity, and runs both:
#   1. Suite C: upstream blood-dev bench-bsqlite (nomutex & fullmutex)
#   2. Suite A: bbench --hw --lock --order abba --runs 10 --warmup 3 via bench_cell.c
#               with strictly matched pragmas (cache_size=-65536, mmap_size=0,
#               temp_store=0, SQLITE_OPEN_NOMUTEX).
#
# Environment knobs:
#   BLOOD_SRC=/path/to/blood   (required unless already staged in GEN_DIR/blood-src)
#   BLOOD=blood                        (path to Blood compiler binary)
#   BLOOD_DEV=blood-dev                (path to blood-dev binary)
#   BBENCH=bbench                      (path to bbench binary)
#   CC=clang-23                        (C11 compiler)
#   BLOOD_CPU=x86-64-v3                (target CPU for Blood builds)
#   BLOOD_JOBS=3                       (parallel Blood compiler jobs)
#   PIN_CPU=2                          (CPU core for 1T taskset pinning)
#   MAX_LOAD=0.5                       (primary bbench --max-load threshold)
#   MAX_LOAD_FALLBACK=0.5              (fallback if host load exceeds MAX_LOAD; 0.5 fails closed)
#   V2_ROUNDS_NOMUTEX=5                (rounds for upstream bench_v2 nomutex)
#   V2_ROUNDS_FULLMUTEX=3              (rounds for upstream bench_v2 fullmutex)
#   BBENCH_RUNS=10                     (timed ABBA runs per Suite A workload)
#   BBENCH_WARMUP=3                    (warmup runs per Suite A workload)
#   OUT_DIR=...                        (build and output directory; default: benches/bsqlite/out)
set -eu
unset CDPATH

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BLOOD_COMMIT="d55636d4ce536d48b0efaa3c3886f1fe924b7641"
SQLITE_VER="3.45.1"
SQLITE_URL="https://www.sqlite.org/2024/sqlite-amalgamation-3450100.zip"
SQLITE_SHA256="5592243caf28b2cdef41e6ab58d25d653dfc53deded8450eb66072c929f030c4"

BLOOD=${BLOOD:-blood}
BLOOD_DEV=${BLOOD_DEV:-blood-dev}
BBENCH=${BBENCH:-bbench}
CC=${CC:-clang-23}

export LC_ALL=C
export BLOOD_CPU=${BLOOD_CPU:-x86-64-v3}
export BLOOD_JOBS=${BLOOD_JOBS:-3}
export BLOOD_CC=$(command -v "$CC")

PIN_CPU=${PIN_CPU:-2}
MAX_LOAD=${MAX_LOAD:-0.5}
MAX_LOAD_FALLBACK=${MAX_LOAD_FALLBACK:-0.5}
V2_ROUNDS_NOMUTEX=${V2_ROUNDS_NOMUTEX:-5}
V2_ROUNDS_FULLMUTEX=${V2_ROUNDS_FULLMUTEX:-3}
BBENCH_RUNS=${BBENCH_RUNS:-10}
BBENCH_WARMUP=${BBENCH_WARMUP:-3}

OUT_DIR=${OUT_DIR:-"$DIR/out"}
case "$OUT_DIR" in /*) ;; *) OUT_DIR="$PWD/$OUT_DIR" ;; esac
GEN_DIR=${GEN_DIR:-"$DIR/data/generated"}
DB_DIR=${DB_DIR:-"$OUT_DIR/.blood-db-bsqlite"}
WS_DIR="$GEN_DIR/ws"
SQ_DIR="$GEN_DIR/sqlite-amalgamation-3450100"
FIX_DIR="$GEN_DIR/fixtures"
WORK_DIR="$GEN_DIR/work"
WAL_TPL="$GEN_DIR/wal-tpl"
RES_DIR="$OUT_DIR/results"
RES_A="$RES_DIR/bbench-a"
RES_C="$RES_DIR/bench-v2"
LOCK_DIR="$GEN_DIR/bbench-epoch-lock"

mkdir -p "$OUT_DIR" "$GEN_DIR" "$FIX_DIR" "$WORK_DIR" "$WAL_TPL" "$RES_A" "$RES_C"

if [ -z "${BLOOD_SRC:-}" ]; then
    echo "error: set BLOOD_SRC to a clean checkout of anomalyco/blood @ $BLOOD_COMMIT" >&2
    exit 2
fi
[ -d "$BLOOD_SRC/std" ] || { echo "error: missing $BLOOD_SRC/std" >&2; exit 2; }
[ -d "$BLOOD_SRC/pkg/bsqlite" ] || { echo "error: missing $BLOOD_SRC/pkg/bsqlite" >&2; exit 2; }
[ -d "$BLOOD_SRC/pkg/verify" ] || { echo "error: missing $BLOOD_SRC/pkg/verify" >&2; exit 2; }
[ -f "$BLOOD_SRC/bench/bsqlite/bench_v2.c" ] || { echo "error: missing $BLOOD_SRC/bench/bsqlite/bench_v2.c" >&2; exit 2; }

echo "==> [1/6] Staging minimal Blood workspace (std + pkg/bsqlite + pkg/verify)"
rm -rf "$WS_DIR" "$DB_DIR"
mkdir -p "$WS_DIR/pkg" "$DB_DIR"
cp -R "$BLOOD_SRC/std" "$WS_DIR/std"
cp -R "$BLOOD_SRC/pkg/bsqlite" "$WS_DIR/pkg/bsqlite"
cp -R "$BLOOD_SRC/pkg/verify" "$WS_DIR/pkg/verify"
printf 'Workspace { members: ["std", "pkg/bsqlite", "pkg/verify"] }\n' > "$WS_DIR/workspace.blood"

echo "==> [2/6] Building libbsqlite.so (--release)"
(
    cd "$WS_DIR"
    "$BLOOD" --db "$DB_DIR" build --release --emit cdylib bsqlite \
        --emit-header "$OUT_DIR/blood_sqlite.h" \
        -o "$OUT_DIR/libbsqlite.so"
)

echo "==> [3/6] Fetching & building SQLite $SQLITE_VER amalgamation ($CC -O3 -march=x86-64-v3 -flto=thin)"
SQ_ZIP="$GEN_DIR/sqlite-amalgamation-3450100.zip"
if [ ! -f "$SQ_ZIP" ]; then
    curl -fsSL -o "$SQ_ZIP" "$SQLITE_URL"
fi
got_sha=$(sha256sum "$SQ_ZIP" | awk '{print $1}')
if [ "$got_sha" != "$SQLITE_SHA256" ]; then
    echo "error: SQLite archive SHA-256 mismatch: got $got_sha want $SQLITE_SHA256" >&2
    exit 1
fi
if [ ! -f "$SQ_DIR/sqlite3.c" ]; then
    unzip -q -o "$SQ_ZIP" -d "$GEN_DIR"
fi
"$CC" -O3 -march=x86-64-v3 -flto=thin -fPIC -shared \
    -DSQLITE_THREADSAFE=1 \
    -DSQLITE_DEFAULT_WAL_SYNCHRONOUS=2 \
    -DSQLITE_DEFAULT_SYNCHRONOUS=2 \
    -DSQLITE_ENABLE_FTS5 \
    -DSQLITE_ENABLE_RTREE \
    -DSQLITE_ENABLE_MATH_FUNCTIONS \
    -DSQLITE_ENABLE_COLUMN_METADATA \
    -DSQLITE_ENABLE_UPDATE_DELETE_LIMIT \
    -DSQLITE_DIRECT_OVERFLOW_READ \
    -DSQLITE_OMIT_DEPRECATED=0 \
    -Wl,-soname,libsqlite3.so.0 \
    "$SQ_DIR/sqlite3.c" -lm -lpthread -ldl \
    -o "$OUT_DIR/libsqlite3.so.0.8.6"
ln -sf libsqlite3.so.0.8.6 "$OUT_DIR/libsqlite3.so.0"
ln -sf libsqlite3.so.0.8.6 "$OUT_DIR/libsqlite3.so"
cp "$SQ_DIR/sqlite3.h" "$OUT_DIR/sqlite3.h"

echo "==> [4/6] Compiling matched C11 harnesses (bench_v2 + bench_cell) & checking 0 %zmm"
V2_SRC="$BLOOD_SRC/bench/bsqlite/bench_v2.c"
"$CC" -std=c11 -O3 -march=x86-64-v3 -Wall -Wextra -Werror \
    -DMODE_BSQLITE -DHAS_B6 -I"$OUT_DIR" "$V2_SRC" \
    -L"$OUT_DIR" -lbsqlite '-Wl,-rpath,$ORIGIN' -o "$OUT_DIR/bench_v2_bsqlite"
"$CC" -std=c11 -O3 -march=x86-64-v3 -Wall -Wextra -Werror \
    -DMODE_SQLITE -DHAS_B6 -I"$OUT_DIR" "$V2_SRC" \
    -L"$OUT_DIR" -lsqlite3 '-Wl,-rpath,$ORIGIN' -o "$OUT_DIR/bench_v2_sqlite"
"$CC" -std=c11 -O3 -march=x86-64-v3 -Wall -Wextra -Werror \
    -DMODE_DRIVER -I"$OUT_DIR" "$V2_SRC" \
    -L"$OUT_DIR" -lsqlite3 '-Wl,-rpath,$ORIGIN' -lm -o "$OUT_DIR/bench_v2_driver"

"$CC" -std=c11 -O3 -march=x86-64-v3 -Wall -Wextra -Werror \
    -DMODE_BSQLITE -I"$OUT_DIR" "$DIR/bench_cell.c" \
    -L"$OUT_DIR" -lbsqlite '-Wl,-rpath,$ORIGIN' -o "$OUT_DIR/bench_cell_bsqlite"
"$CC" -std=c11 -O3 -march=x86-64-v3 -Wall -Wextra -Werror \
    -DMODE_SQLITE -I"$OUT_DIR" "$DIR/bench_cell.c" \
    -L"$OUT_DIR" -lsqlite3 '-Wl,-rpath,$ORIGIN' -o "$OUT_DIR/bench_cell_sqlite"

if command -v objdump >/dev/null 2>&1; then
    for bin in \
        "$OUT_DIR/libbsqlite.so" "$OUT_DIR/libsqlite3.so.0.8.6" \
        "$OUT_DIR/bench_v2_bsqlite" "$OUT_DIR/bench_v2_sqlite" \
        "$OUT_DIR/bench_cell_bsqlite" "$OUT_DIR/bench_cell_sqlite"; do
        zmm=$(objdump -d "$bin" | grep -c '%zmm' || true)
        printf '    %%zmm=%s  %s\n' "$zmm" "$bin"
        if [ "$BLOOD_CPU" = "x86-64-v3" ] && [ "$zmm" -ne 0 ]; then
            echo "error: unexpected AVX-512 %zmm instruction in $bin" >&2
            exit 1
        fi
    done
fi

echo "==> [5/6] Running selftest, BLOOD_RT_SCRUB check, and upstream bench_v2 suite"
(cd "$BLOOD_SRC" && "$BLOOD_DEV" bench-bsqlite --out-dir "$OUT_DIR" --blood "$BLOOD" --selftest)

# Generate persistent fixtures + active-WAL template for Suite A
BENCH_V2_SQ_MUTEX=nomutex "$OUT_DIR/bench_v2_driver" 1 "$FIX_DIR" > "$RES_C/fixture_gen.log"
BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 BENCH_BSQLITE_DIR="$FIX_DIR" \
    taskset -c "$PIN_CPU" "$OUT_DIR/bench_v2_bsqlite" default bsqlite > "$RES_C/scrub_check.log"

cat <<'EOF' > "$GEN_DIR/mk_wal_tpl.c"
#include <stdio.h>
#include <sqlite3.h>
int main(int argc, char **argv) {
    if (argc != 2) return 2;
    sqlite3 *db = NULL;
    if (sqlite3_open(argv[1], &db) != SQLITE_OK) return 2;
    sqlite3_db_config(db, SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, 1, NULL);
    const char *sql = "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA wal_autocheckpoint=0; UPDATE items SET val = val + 7 WHERE id = 42;";
    if (sqlite3_exec(db, sql, NULL, NULL, NULL) != SQLITE_OK) { fprintf(stderr, "%s\n", sqlite3_errmsg(db)); return 2; }
    sqlite3_close(db);
    return 0;
}
EOF
"$CC" -O2 -I"$OUT_DIR" "$GEN_DIR/mk_wal_tpl.c" -L"$OUT_DIR" -lsqlite3 '-Wl,-rpath,$ORIGIN' -o "$OUT_DIR/mk_wal_tpl"
rm -f "$WAL_TPL/wal_100k.db" "$WAL_TPL/wal_100k.db-wal" "$WAL_TPL/wal_100k.db-shm"
cp "$FIX_DIR/fix_100k_wal_base.db" "$WAL_TPL/wal_100k.db"
"$OUT_DIR/mk_wal_tpl" "$WAL_TPL/wal_100k.db"

(cd "$BLOOD_SRC" && "$BLOOD_DEV" bench-bsqlite --out-dir "$OUT_DIR" --blood "$BLOOD" \
    --rounds "$V2_ROUNDS_NOMUTEX" --mutex nomutex --cpu "$PIN_CPU" \
    --out "$RES_C/v2_sqv3_nomutex.json")
(cd "$BLOOD_SRC" && "$BLOOD_DEV" bench-bsqlite --out-dir "$OUT_DIR" --blood "$BLOOD" \
    --rounds "$V2_ROUNDS_FULLMUTEX" --mutex fullmutex --cpu "$PIN_CPU" \
    --out "$RES_C/v2_sqv3_fullmutex.json")

echo "==> [6/6] Running Suite A (bbench --hw --lock --order abba --runs $BBENCH_RUNS --warmup $BBENCH_WARMUP)"
run_bb() {
    wl="$1"; prep="$2"
    out_json="$RES_A/${wl}.json"
    set -- "$BBENCH" --hw --lock="$LOCK_DIR" --order abba \
        --runs "$BBENCH_RUNS" --warmup "$BBENCH_WARMUP" --max-load "$MAX_LOAD" \
        --bin "$OUT_DIR/libbsqlite.so" --bin "$OUT_DIR/libsqlite3.so.0.8.6" \
        --json "$out_json"
    if [ -n "$prep" ]; then set -- "$@" --prepare "$prep"; fi
    set -- "$@" \
        -n bsqlite "taskset -c $PIN_CPU $OUT_DIR/bench_cell_bsqlite $FIX_DIR $WORK_DIR $wl" \
        -n sqlite3 "taskset -c $PIN_CPU $OUT_DIR/bench_cell_sqlite $FIX_DIR $WORK_DIR $wl"
    rc=0
    "$@" > "$RES_A/${wl}.log" 2>&1 || rc=$?
    if [ "$rc" -eq 2 ] && [ "$MAX_LOAD_FALLBACK" != "$MAX_LOAD" ] && grep -qi 'load' "$RES_A/${wl}.log"; then
        set -- "$BBENCH" --hw --lock="$LOCK_DIR" --order abba \
            --runs "$BBENCH_RUNS" --warmup "$BBENCH_WARMUP" --max-load "$MAX_LOAD_FALLBACK" \
            --bin "$OUT_DIR/libbsqlite.so" --bin "$OUT_DIR/libsqlite3.so.0.8.6" \
            --json "$out_json"
        if [ -n "$prep" ]; then set -- "$@" --prepare "$prep"; fi
        set -- "$@" \
            -n bsqlite "taskset -c $PIN_CPU $OUT_DIR/bench_cell_bsqlite $FIX_DIR $WORK_DIR $wl" \
            -n sqlite3 "taskset -c $PIN_CPU $OUT_DIR/bench_cell_sqlite $FIX_DIR $WORK_DIR $wl"
        "$@" > "$RES_A/${wl}.log" 2>&1
    elif [ "$rc" -ne 0 ]; then
        cat "$RES_A/${wl}.log" >&2
        exit "$rc"
    fi
}

PREP_WAL_READ="rm -f '$WORK_DIR/wal_100k.db' '$WORK_DIR/wal_100k.db-wal' '$WORK_DIR/wal_100k.db-shm' && cp '$WAL_TPL/wal_100k.db'* '$WORK_DIR/'"
PREP_WAL_20K="rm -f '$WORK_DIR/work_w.db' '$WORK_DIR/work_w.db-wal' '$WORK_DIR/work_w.db-shm' && cp '$FIX_DIR/fix_20k_wal_base.db' '$WORK_DIR/work_w.db'"
PREP_VAC="rm -f '$WORK_DIR/work_w.db' '$WORK_DIR/work_w.db-wal' '$WORK_DIR/work_w.db-shm' && cp '$FIX_DIR/fix_40k_del_half.db' '$WORK_DIR/work_w.db'"
PREP_IDX="rm -f '$WORK_DIR/work_w.db' '$WORK_DIR/work_w.db-wal' '$WORK_DIR/work_w.db-shm' && cp '$FIX_DIR/fix_50k_noidx.db' '$WORK_DIR/work_w.db'"
PREP_CLEAN="rm -f '$WORK_DIR/work_w.db' '$WORK_DIR/work_w.db-wal' '$WORK_DIR/work_w.db-shm'"

for wl in noop mem_pk_scatter_1 mem_pk_adj_1 mem_pk_scatter_3 prep_pk_1 img_pk_scatter_1 \
          del_ro_count del_ro_sum del_ro_filt_agg del_ro_group_by \
          top10 order_by_10k in_subq_100k join_10k_1k indexed_eq_100 \
          mem_ins50k_app mem_ins50k_rnd; do
    run_bb "$wl" ""
done
for wl in wal_ac_pk_scatter_1 wal_tx_pk_scatter_1 wal_tx_range100_sum wal_tx_range100_rows; do
    run_bb "$wl" "$PREP_WAL_READ"
done
for wl in wal_ins50k_app wal_ins50k_rnd wal_ac_ins1k wal_ac_ins1k_sync_off wal_ac_ins1k_excl; do
    run_bb "$wl" "$PREP_CLEAN"
done
for wl in wal_upd10k_plain wal_upd10k_add wal_del10k upd_20k_spilled; do
    run_bb "$wl" "$PREP_WAL_20K"
done
run_bb vacuum_delete_40k "$PREP_VAC"
run_bb create_index_50k "$PREP_IDX"

echo "==> Done. Results written under $RES_DIR"