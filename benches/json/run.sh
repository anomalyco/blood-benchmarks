#!/bin/sh
# Reproducible POSIX sh runner for the `json` benchmark suite.
# Downloads pinned simdjson-data corpora, yyjson 0.13.0, and simdjson v5.4.1
# (verifying SHA-256), builds Blood (--release and --release --lto=thin) plus
# C, C++, and Go harnesses, verifies 0 %zmm on Blood/yyjson (reporting simdjson/Go runtime AVX-512),
# runs BLOOD_RT_SCRUB=1 sanity checks, and invokes bbench across all tiers.
#
# Environment knobs:
#   BLOOD_SRC=/path/to/blood  (required: pinned checkout at d55636d4...)
#   BLOOD=blood                       (path to Blood 0.0.13 compiler)
#   BBENCH=bbench                     (path to bbench binary)
#   CC=clang-23                       (C compiler)
#   CXX=clang++-23                    (C++ compiler)
#   GO=go                             (Go compiler)
#   BLOOD_CPU=x86-64-v3
#   BLOOD_JOBS=3
#   PIN_CPU=2
#   RUNS=10
#   WARMUP=3
#   MAX_LOAD=0.5
#   MAX_LOAD_FALLBACK=0.5
#   RUN_DOM_DIRECT=0                  (set to 1 for direct blood-doc-thin vs simdjson-dom-reuse pairs)
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BLOOD=${BLOOD:-blood}
BBENCH=${BBENCH:-bbench}
CC=${CC:-clang-23}
CXX=${CXX:-clang++-23}
GO=${GO:-go}

export LC_ALL=C
export BLOOD_CPU=${BLOOD_CPU:-x86-64-v3}
export BLOOD_JOBS=${BLOOD_JOBS:-3}
export BLOOD_STD_STORE=0
export BLOOD_OBJ_CACHE=0

PIN_CPU=${PIN_CPU:-2}
RUNS=${RUNS:-10}
WARMUP=${WARMUP:-3}
MAX_LOAD=${MAX_LOAD:-0.5}
MAX_LOAD_FALLBACK=${MAX_LOAD_FALLBACK:-0.5}
RUN_DOM_DIRECT=${RUN_DOM_DIRECT:-0}
GO_DEBUG_NO_AVX512="cpu.avx512f=off,cpu.avx512cd=off,cpu.avx512bw=off,cpu.avx512dq=off,cpu.avx512vl=off"

OUT="$DIR/out"
DATA="$DIR/data"
VENDOR="$DIR/vendor"
WS="$DIR/ws"
DB="$DIR/.blood-db-json"
RES="$OUT/bbench"
LOCK="$OUT/bbench-epoch-lock"

if [ -z "${BLOOD_SRC:-}" ] || [ ! -d "$BLOOD_SRC/std" ]; then
    echo "error: set BLOOD_SRC to a checkout of anomalyco/blood (containing std/ and bench/jsonbench/)" >&2
    exit 1
fi

mkdir -p "$OUT" "$DATA" "$VENDOR" "$RES"

fetch_pinned() {
    url="$1"; dest="$2"; want="$3"
    if [ ! -f "$dest" ]; then
        curl -fsSL "$url" -o "$dest"
    fi
    got=$(sha256sum "$dest" | awk '{print $1}')
    if [ "$got" != "$want" ]; then
        echo "error: SHA-256 mismatch for $dest (got $got, want $want)" >&2
        exit 1
    fi
}

echo "==> [1/5] Fetching pinned corpora & vendor headers"
CORPUS_BASE="https://raw.githubusercontent.com/simdjson/simdjson-data/4197c425e857f0ec38e89822fdd0bd9ea21f4daf/jsonexamples"
fetch_pinned "$CORPUS_BASE/twitter.json"      "$DATA/twitter.json"      "30721e496a8d73cfc50658923c34eb2c0fbe15ee6835005e43ee624d8dedf200"
fetch_pinned "$CORPUS_BASE/citm_catalog.json" "$DATA/citm_catalog.json" "a73e7a883f6ea8de113dff59702975e60119b4b58d451d518a929f31c92e2059"
fetch_pinned "$CORPUS_BASE/canada.json"       "$DATA/canada.json"       "f83b3b354030d5dd58740c68ac4fecef64cb730a0d12a90362a7f23077f50d78"
fetch_pinned "$CORPUS_BASE/gsoc-2018.json"    "$DATA/gsoc-2018.json"    "72f1ef4898d88049da856c2ab8f4ec3e2c968ce209b2bbfd16cef842eb2e185f"

fetch_pinned "https://raw.githubusercontent.com/ibireme/yyjson/0.13.0/src/yyjson.h" \
    "$VENDOR/yyjson.h" "ef803cda5c06b8962face6dfa39c3284b3bcf3e73f4d7317664690cc779679ca"
fetch_pinned "https://raw.githubusercontent.com/ibireme/yyjson/0.13.0/src/yyjson.c" \
    "$VENDOR/yyjson.c" "d2d58ef0a3b2267862dc363832c4f3185fd375aea933d5d3419d1a940d6ece2e"
fetch_pinned "https://raw.githubusercontent.com/simdjson/simdjson/v5.4.1/singleheader/simdjson.h" \
    "$VENDOR/simdjson.h" "c2bd73e053456b3095dfa583c599ae223c17a5c980932ba3ab9b2ff8ddf48560"
fetch_pinned "https://raw.githubusercontent.com/simdjson/simdjson/v5.4.1/singleheader/simdjson.cpp" \
    "$VENDOR/simdjson.cpp" "f22871a7a0205bceb721620015e616bfad571f110f1b35e4bc1c65d459c55302"

echo "==> [2/5] Building C, C++, and Go rivals"
"$CC" -O3 -march=x86-64-v3 -flto=thin -I"$VENDOR" \
    "$DIR/c/yyjson_bench.c" "$VENDOR/yyjson.c" -o "$OUT/yyjson-bench"
# Both x86-64-v3 and unrestricted icelake/-march=native builds are supported.
"$CXX" -O3 -march=x86-64-v3 -mpclmul -flto=thin -std=c++17 \
    -DSIMDJSON_EXCEPTIONS=0 -I"$VENDOR" \
    "$DIR/cpp/simdjson_bench.cpp" "$VENDOR/simdjson.cpp" -o "$OUT/simdjson-bench"
(cd "$DIR/go" && GOAMD64=v3 "$GO" build -o "$OUT/go-json" .)

echo "==> [3/5] Building Blood harnesses (--release and --release --lto=thin)"
rm -rf "$WS" "$DB"
mkdir -p "$WS/jsonbench" "$WS/bench_json"
cp -a "$BLOOD_SRC/std" "$WS/std"
cp "$BLOOD_SRC/bench/jsonbench/schema.blood" "$WS/jsonbench/schema.blood"
cp "$BLOOD_SRC/bench/jsonbench/codecs.blood" "$WS/jsonbench/codecs.blood"
printf 'Package {\n    name: "jsonbench"\n    src: "."\n}\n' > "$WS/jsonbench/package.blood"
cp "$DIR/blood/package.blood" "$WS/bench_json/package.blood"
cp "$DIR/blood/main.blood" "$WS/bench_json/main.blood"
printf 'Workspace {\n    members: ["std", "jsonbench", "bench_json"]\n}\n' > "$WS/workspace.blood"

(cd "$WS" && "$BLOOD" --db "$DB" load . && "$BLOOD" --db "$DB" check bench_json/ && "$BLOOD" --db "$DB" lint bench_json/)
(cd "$WS" && "$BLOOD" --db "$DB" build bench_json.main --release -o "$OUT/blood-json-rel")
(cd "$WS" && "$BLOOD" --db "$DB" build bench_json.main --release --lto=thin -o "$OUT/blood-json-thin")

echo "==> [4/5] ISA check (0 %zmm on Blood/yyjson) & BLOOD_RT_SCRUB=1 sanity"
for b in blood-json-rel blood-json-thin yyjson-bench; do
    z=$(objdump -d "$OUT/$b" | grep -c '%zmm' || true)
    echo "    $b: %zmm=$z"
    if [ "$z" -ne 0 ]; then
        echo "error: unexpected %zmm instructions in $b" >&2
        exit 1
    fi
done
# Stock simdjson may include runtime-dispatched icelake AVX-512 kernels (and -march=native uses AVX-512).
sj_z=$(objdump -d "$OUT/simdjson-bench" | grep -c '%zmm' || true)
echo "    simdjson-bench: %zmm=$sj_z (reported; runtime-dispatched icelake allowed)"
"$OUT/simdjson-bench" info
for b in blood-json-rel blood-json-thin; do
    for mode in dom value pull; do
        ref=$("$OUT/$b" "$mode" "$DATA/twitter.json" 2)
        got=$(BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$OUT/$b" "$mode" "$DATA/twitter.json" 2)
        test "$ref" = "$got"
    done
    for pair in "typed-twitter:twitter.json" "typed-twitter-extract:twitter.json" "typed-citm:citm_catalog.json" "typed-canada:canada.json"; do
        mode=${pair%%:*}; f=${pair#*:}
        ref=$("$OUT/$b" "$mode" "$DATA/$f" 1)
        got=$(BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$OUT/$b" "$mode" "$DATA/$f" 1)
        test "$ref" = "$got"
    done
done

echo "==> [5/5] Running bbench (1T pinned to CPU $PIN_CPU)"
run_bb() {
    name="$1"; shift
    set +e
    taskset -c "$PIN_CPU" "$BBENCH" --hw --lock="$LOCK" --order abba \
        --runs "$RUNS" --warmup "$WARMUP" --max-load "$MAX_LOAD" --verify \
        -e GOMAXPROCS=1 -e "GODEBUG=$GO_DEBUG_NO_AVX512" \
        --json "$RES/${name}.json" --markdown "$RES/${name}.md" "$@"
    rc=$?
    set -e
    if [ "$rc" -eq 2 ] && [ "$MAX_LOAD_FALLBACK" != "$MAX_LOAD" ]; then
        taskset -c "$PIN_CPU" "$BBENCH" --hw --lock="$LOCK" --order abba \
            --runs "$RUNS" --warmup "$WARMUP" --max-load "$MAX_LOAD_FALLBACK" --verify \
            -e GOMAXPROCS=1 -e "GODEBUG=$GO_DEBUG_NO_AVX512" \
            --json "$RES/${name}.json" --markdown "$RES/${name}.md" "$@"
    elif [ "$rc" -ne 0 ]; then
        exit "$rc"
    fi
}

# Pass one --bin per command in exact positional order (bbench pairs --bin[i] with command[i]).
run_bb aa_control \
    --bin "$OUT/blood-json-thin" \
    --bin "$OUT/blood-json-thin" \
    -n blood-doc-thin-a "$OUT/blood-json-thin dom $DATA/twitter.json 80" \
    -n blood-doc-thin-b "$OUT/blood-json-thin dom $DATA/twitter.json 80"

for spec in "twitter:twitter.json:80" "citm:citm_catalog.json:30" "canada:canada.json:20" "gsoc:gsoc-2018.json:20"; do
    tag=${spec%%:*}; rest=${spec#*:}; f=${rest%%:*}; it=${rest#*:}
    run_bb "dom_${tag}" \
        --bin "$OUT/yyjson-bench" \
        --bin "$OUT/yyjson-bench" \
        --bin "$OUT/yyjson-bench" \
        --bin "$OUT/blood-json-rel" \
        --bin "$OUT/blood-json-thin" \
        --bin "$OUT/simdjson-bench" \
        --bin "$OUT/simdjson-bench" \
        --bin "$OUT/blood-json-rel" \
        --bin "$OUT/go-json" \
        -n yyjson-notrim      "$OUT/yyjson-bench dom-notrim $DATA/$f $it" \
        -n yyjson-pool        "$OUT/yyjson-bench dom-pool $DATA/$f $it" \
        -n yyjson-default     "$OUT/yyjson-bench dom $DATA/$f $it" \
        -n blood-doc-rel      "$OUT/blood-json-rel dom $DATA/$f $it" \
        -n blood-doc-thin     "$OUT/blood-json-thin dom $DATA/$f $it" \
        -n simdjson-dom       "$OUT/simdjson-bench dom $DATA/$f $it" \
        -n simdjson-dom-reuse "$OUT/simdjson-bench dom-reuse $DATA/$f $it" \
        -n blood-value-rel    "$OUT/blood-json-rel value $DATA/$f $it" \
        -n go-json            "$OUT/go-json dom $DATA/$f $it"
    run_bb "stream_${tag}" \
        --bin "$OUT/simdjson-bench" \
        --bin "$OUT/blood-json-rel" \
        --bin "$OUT/blood-json-thin" \
        --bin "$OUT/simdjson-bench" \
        --bin "$OUT/go-json" \
        -n simdjson-od-reuse "$OUT/simdjson-bench ondemand-reuse $DATA/$f $it" \
        -n blood-pull-rel    "$OUT/blood-json-rel pull $DATA/$f $it" \
        -n blood-pull-thin   "$OUT/blood-json-thin pull $DATA/$f $it" \
        -n simdjson-od       "$OUT/simdjson-bench ondemand $DATA/$f $it" \
        -n go-decoder        "$OUT/go-json decoder $DATA/$f $it"
done

run_bb "typed_twitter" \
    --bin "$OUT/yyjson-bench" \
    --bin "$OUT/yyjson-bench" \
    --bin "$OUT/blood-json-rel" \
    --bin "$OUT/blood-json-thin" \
    --bin "$OUT/blood-json-rel" \
    --bin "$OUT/blood-json-thin" \
    --bin "$OUT/go-json" \
    -n yyjson-extract-pool    "$OUT/yyjson-bench typed-twitter-pool $DATA/twitter.json 80" \
    -n yyjson-extract         "$OUT/yyjson-bench typed-twitter $DATA/twitter.json 80" \
    -n blood-typed-rel        "$OUT/blood-json-rel typed-twitter $DATA/twitter.json 80" \
    -n blood-typed-thin       "$OUT/blood-json-thin typed-twitter $DATA/twitter.json 80" \
    -n blood-extract-pool-rel "$OUT/blood-json-rel typed-twitter-extract $DATA/twitter.json 80" \
    -n blood-extract-pool-thin "$OUT/blood-json-thin typed-twitter-extract $DATA/twitter.json 80" \
    -n go-typed               "$OUT/go-json typed-twitter $DATA/twitter.json 80"

for spec in "citm:typed-citm:citm_catalog.json:30" "canada:typed-canada:canada.json:20"; do
    tag=${spec%%:*}; r1=${spec#*:}; mode=${r1%%:*}; r2=${r1#*:}; f=${r2%%:*}; it=${r2#*:}
    run_bb "typed_${tag}" \
        --bin "$OUT/yyjson-bench" \
        --bin "$OUT/yyjson-bench" \
        --bin "$OUT/blood-json-rel" \
        --bin "$OUT/blood-json-thin" \
        --bin "$OUT/go-json" \
        -n yyjson-extract-pool "$OUT/yyjson-bench ${mode}-pool $DATA/$f $it" \
        -n yyjson-extract      "$OUT/yyjson-bench $mode $DATA/$f $it" \
        -n blood-typed-rel     "$OUT/blood-json-rel $mode $DATA/$f $it" \
        -n blood-typed-thin    "$OUT/blood-json-thin $mode $DATA/$f $it" \
        -n go-typed            "$OUT/go-json $mode $DATA/$f $it"
done

if [ "$RUN_DOM_DIRECT" = "1" ]; then
    for spec in "twitter:twitter.json:80" "citm:citm_catalog.json:30" "canada:canada.json:20" "gsoc:gsoc-2018.json:20"; do
        tag=${spec%%:*}; rest=${spec#*:}; f=${rest%%:*}; it=${rest#*:}
        run_bb "dom_direct_${tag}" \
            --bin "$OUT/simdjson-bench" \
            --bin "$OUT/blood-json-thin" \
            -n simdjson-dom-reuse "$OUT/simdjson-bench dom-reuse $DATA/$f $it" \
            -n blood-doc-thin     "$OUT/blood-json-thin dom $DATA/$f $it"
    done
fi

echo "==> Done. Raw bbench receipts written to $RES/"