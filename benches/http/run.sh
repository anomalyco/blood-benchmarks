#!/usr/bin/env sh
# Build, verify, and run the `http` benchmark suite on Linux x86_64.
#
# Required env:
#   BLOOD_REPO   Path to an anomalyco/blood checkout at commit
#                d55636d4ce536d48b0efaa3c3886f1fe924b7641 (providing std/ and pkg/).
# Optional env:
#   BLOOD        Path to blood-0.0.13 binary (default: blood)
#   BBENCH       Path to bbench binary (default: bbench)
#   WORK_DIR     Scratch directory for builds and corpus (default: ./out)
#   MAX_LOAD     bbench --max-load threshold (default: 0.5)
set -eu

SUITE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BLOOD_REPO=${BLOOD_REPO:?set BLOOD_REPO to an anomalyco/blood checkout}
BLOOD=${BLOOD:-blood}
BBENCH=${BBENCH:-bbench}
WORK_DIR=${WORK_DIR:-"$SUITE_DIR/out"}
MAX_LOAD=${MAX_LOAD:-0.5}

export BLOOD_CPU=x86-64-v3
export BLOOD_JOBS=${BLOOD_JOBS:-3}
export LC_ALL=C

mkdir -p "$WORK_DIR/bin" "$WORK_DIR/c-src" "$WORK_DIR/results"

PICO_COMMIT="066d2b1e9ab820703db0837a7255d92d30f0c9f5"
PICO_H_SHA="0113b9f8c6237f7163d99b320a2390983b27c6d56e32700682b73302e183b347"
PICO_C_SHA="177196a72fb3b480de80485a17b5509578f3e2c1e4343dcb1f2b2cf94255065a"

if [ ! -f "$WORK_DIR/c-src/picohttpparser.h" ]; then
    curl -fsSL "https://raw.githubusercontent.com/h2o/picohttpparser/$PICO_COMMIT/picohttpparser.h" -o "$WORK_DIR/c-src/picohttpparser.h"
fi
if [ ! -f "$WORK_DIR/c-src/picohttpparser.c" ]; then
    curl -fsSL "https://raw.githubusercontent.com/h2o/picohttpparser/$PICO_COMMIT/picohttpparser.c" -o "$WORK_DIR/c-src/picohttpparser.c"
fi
echo "$PICO_H_SHA  $WORK_DIR/c-src/picohttpparser.h" | sha256sum -c - >/dev/null
echo "$PICO_C_SHA  $WORK_DIR/c-src/picohttpparser.c" | sha256sum -c - >/dev/null

# 1. Build C picohttpparser (unchecked tier)
clang-23 -O3 -march=x86-64-v3 -flto=thin -Wall -Wextra -Wno-unused-parameter -pthread \
    -I"$WORK_DIR/c-src" "$SUITE_DIR/c-pico/main.c" "$WORK_DIR/c-src/picohttpparser.c" \
    -o "$WORK_DIR/bin/httpbench-cpico"

# 2. Build Go net/http and fasthttp
(cd "$SUITE_DIR/go-nethttp" && GOAMD64=v3 go build -trimpath -ldflags="-s -w" -o "$WORK_DIR/bin/httpbench-nethttp" .)
(cd "$SUITE_DIR/go-fasthttp" && GOAMD64=v3 go build -trimpath -ldflags="-s -w" -o "$WORK_DIR/bin/httpbench-fasthttp" .)

# 3. Assemble minimal Blood workspace (no pkg/std vendored in this repo)
rm -rf "$WORK_DIR/ws" "$WORK_DIR/db"
mkdir -p "$WORK_DIR/ws/pkg"
cp -a "$BLOOD_REPO/std" "$WORK_DIR/ws/std"
# pkg/tls includes pkg/tls/io
for p in http schedule tls verify; do
    cp -a "$BLOOD_REPO/pkg/$p" "$WORK_DIR/ws/pkg/$p"
done
cp -a "$SUITE_DIR/blood" "$WORK_DIR/ws/httpbench"
cat > "$WORK_DIR/ws/workspace.blood" <<'WS'
Workspace {
    members: ["std", "pkg/http", "pkg/schedule", "pkg/tls", "pkg/tls/io", "pkg/verify", "httpbench"]
}
WS

(cd "$WORK_DIR/ws" && \
    "$BLOOD" --db "$WORK_DIR/db" load . && \
    "$BLOOD" --db "$WORK_DIR/db" check httpbench/ && \
    "$BLOOD" --db "$WORK_DIR/db" lint httpbench/ && \
    "$BLOOD" --db "$WORK_DIR/db" build --release httpbench.main -o "$WORK_DIR/bin/httpbench-blood-rel" && \
    "$BLOOD" --db "$WORK_DIR/db" build --release --lto=thin httpbench.main -o "$WORK_DIR/bin/httpbench-blood-thin")

# 4. ISA & scrub verification
for b in httpbench-blood-rel httpbench-blood-thin httpbench-cpico; do
    zmm=$(objdump -d "$WORK_DIR/bin/$b" | grep -c '%zmm' || true)
    if [ "$zmm" -ne 0 ]; then
        echo "FAIL: $b contains $zmm %zmm instructions" >&2
        exit 1
    fi
done
BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$WORK_DIR/bin/httpbench-blood-rel" selftest
BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$WORK_DIR/bin/httpbench-blood-thin" selftest

# 5. In-process parse+route benchmark (500,000 requests)
"${TOOLS_BLOOD:-$BLOOD}" run "$SUITE_DIR/../../tools/gen_http_corpus.blood" -- "$WORK_DIR/corpus.bin" 1000
"$BBENCH" --hw --max-load "$MAX_LOAD" --lock --order abba --runs 10 --warmup 3 \
    --bin "$WORK_DIR/bin/httpbench-blood-rel" \
    --bin "$WORK_DIR/bin/httpbench-blood-thin" \
    --bin "$WORK_DIR/bin/httpbench-nethttp" \
    --bin "$WORK_DIR/bin/httpbench-fasthttp" \
    --bin "$WORK_DIR/bin/httpbench-cpico" \
    --json "$WORK_DIR/results/parse-500k.json" \
    -n "blood-0.0.13-release" "taskset -c 2 $WORK_DIR/bin/httpbench-blood-rel parse $WORK_DIR/corpus.bin 500" \
    -n "blood-0.0.13-thin-lto" "taskset -c 2 $WORK_DIR/bin/httpbench-blood-thin parse $WORK_DIR/corpus.bin 500" \
    -n "go-nethttp" "env GOMAXPROCS=1 GODEBUG=cpu.avx512=off taskset -c 2 $WORK_DIR/bin/httpbench-nethttp parse $WORK_DIR/corpus.bin 500" \
    -n "go-fasthttp" "env GOMAXPROCS=1 GODEBUG=cpu.avx512=off taskset -c 2 $WORK_DIR/bin/httpbench-fasthttp parse $WORK_DIR/corpus.bin 500" \
    -n "c-picohttpparser" "taskset -c 2 $WORK_DIR/bin/httpbench-cpico parse $WORK_DIR/corpus.bin 500"

# 6. Loopback wrk benchmarks (ABBA, 3 x 5s + 2s warmup, pinned cores)
python3 "$SUITE_DIR/run_wrk.py"     --bin-dir "$WORK_DIR/bin"     --pipeline-lua "$SUITE_DIR/pipeline16.lua"     --out "$WORK_DIR/results/wrk-loopback.json"     --warmup 2 --burst 5 --bursts 3 --mode all