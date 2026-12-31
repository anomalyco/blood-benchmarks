#!/usr/bin/env sh
set -eu

# Reproducible build, parity, sanitizer, and locked bbench runner for tree-sitter (bsitter).
#
# Environment overrides:
#   BLOOD_BIN       Blood compiler binary (default: blood)
#   BBENCH_BIN      bbench binary (default: bbench)
#   CC              C compiler (default: clang-23)
#   CC_EXTRA_FLAGS  Extra C compiler flags (auto-detects --gcc-install-dir=.../13 on clang if unset)
#   TS_REF          Directory for pinned upstream clones (default: .work/ref)
#   WORK_DIR        Scratch directory (default: .work)
#   DB_DIR          Blood store directory (default: .blood-db)
#   PIN_CPU         CPU core for taskset (default: 2)
#   RUNS            Timed runs per arm (default: 10)
#   WARMUP          Warmup runs per arm (default: 3)
#   MAX_LOAD_LIST   Space-separated --max-load limits to try in order (default: "0.5")
#   WAIT_LOAD       If 1, wait until 1-minute load average <= 0.45 before each bbench call (default: 0)
#   SKIP_BUILD      If 1, reuse existing binaries in out/ (default: 0)
#   SKIP_ASAN       If 1, skip ASan+UBSan bump-arena build/checks (default: 0)
#   SKIP_PARITY     If 1, skip pre-timing parity/scrub checks (default: 0)
#   SKIP_BENCH      If 1, build and verify only; skip bbench (default: 0)

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$SCRIPT_DIR"

export BLOOD_CPU="${BLOOD_CPU:-x86-64-v3}"
export BLOOD_JOBS="${BLOOD_JOBS:-3}"
export LC_ALL=C

BLOOD_BIN="${BLOOD_BIN:-${BLOOD:-blood}}"
BBENCH_BIN="${BBENCH_BIN:-bbench}"
CC="${CC:-clang-23}"
WORK_DIR="${WORK_DIR:-$SCRIPT_DIR/.work}"
TS_REF="${TS_REF:-$WORK_DIR/ref}"
DB_DIR="${DB_DIR:-$SCRIPT_DIR/.blood-db}"
RAW_DIR="${RAW_DIR:-$WORK_DIR/raw}"
PIN_CPU="${PIN_CPU:-2}"
RUNS="${RUNS:-10}"
WARMUP="${WARMUP:-3}"
MAX_LOAD_LIST="${MAX_LOAD_LIST:-0.5}"
WAIT_LOAD="${WAIT_LOAD:-0}"
SKIP_BUILD="${SKIP_BUILD:-0}"
SKIP_ASAN="${SKIP_ASAN:-0}"
SKIP_PARITY="${SKIP_PARITY:-0}"
SKIP_BENCH="${SKIP_BENCH:-0}"

# Pinned upstream commits (must match results/v0.0.14/tree-sitter.json and bench.toml).
TS_COMMIT="dd909459af39a0dabdbbf3762626f5bbd10bd7bb"
TS_JSON_COMMIT="254c42a6476413b776221e03982ac8ae159eeb72"
TS_REGEX_COMMIT="b2ac15e27fce703d2f37a79ccd94a5c0cbe9720b"
TS_C_COMMIT="b780e47fc780ddc8da13afa35a3f4ed5c157823d"
TS_JS_COMMIT="58404d8cf191d69f2674a8fd507bd5776f46cb11"
LODASH_COMMIT="2b5e6f7399a7b48005140b5d5c6bc6c0e62919a8"
# microsoft/mimalloc tag v2.5.5 commit SHA (dereferenced annotated tag)
MIMALLOC_TAG="v2.5.5"
MIMALLOC_COMMIT="20b6189728baa066d555ab39982275c861b27994"

if [ -z "${CC_EXTRA_FLAGS+x}" ]; then
  CC_EXTRA_FLAGS=""
  case "$CC" in
    *clang*)
      if [ -d /usr/lib/gcc/x86_64-linux-gnu/13 ]; then
        CC_EXTRA_FLAGS="--gcc-install-dir=/usr/lib/gcc/x86_64-linux-gnu/13"
      fi
      ;;
  esac
fi

mkdir -p out data/generated "$WORK_DIR" "$TS_REF" "$RAW_DIR"

clone_pin() {
  name="$1"
  url="$2"
  sha="$3"
  dest="$TS_REF/$name"
  if [ -d "$dest/.git" ] && [ "$(git -C "$dest" rev-parse HEAD 2>/dev/null || true)" = "$sha" ]; then
    echo "ok (cached): $name @ $sha"
    return 0
  fi
  rm -rf "$dest"
  git init -q "$dest"
  git -C "$dest" remote add origin "$url"
  git -C "$dest" fetch -q --depth 1 origin "$sha"
  git -C "$dest" checkout -q FETCH_HEAD
  echo "cloned: $name @ $(git -C "$dest" rev-parse HEAD)"
}

echo "==> Fetching pinned upstream repos into $TS_REF"
clone_pin tree-sitter            https://github.com/tree-sitter/tree-sitter.git            "$TS_COMMIT"
clone_pin tree-sitter-json       https://github.com/tree-sitter/tree-sitter-json.git       "$TS_JSON_COMMIT"
clone_pin tree-sitter-regex      https://github.com/tree-sitter/tree-sitter-regex.git      "$TS_REGEX_COMMIT"
clone_pin tree-sitter-c          https://github.com/tree-sitter/tree-sitter-c.git          "$TS_C_COMMIT"
clone_pin tree-sitter-javascript https://github.com/tree-sitter/tree-sitter-javascript.git "$TS_JS_COMMIT"
clone_pin mimalloc               https://github.com/microsoft/mimalloc.git                 "$MIMALLOC_COMMIT"

echo "==> Generating and verifying pinned benchmark fixtures"
if [ ! -s data/generated/bench_1mb.json ]; then
  "${TOOLS_BLOOD:-$BLOOD_BIN}" run "$SCRIPT_DIR/../../tools/gen_ts_json.blood" -- data/generated/bench_1mb.json
fi
if [ ! -s data/generated/bench_c.c ] || [ ! -s data/generated/bench_js.js ]; then
  python3 data/build_corpus.py --ref "$TS_REF" --fetch --out data/generated
fi
if [ ! -s data/generated/cluster.c ]; then
  cp "$TS_REF/tree-sitter-c/examples/cluster.c" data/generated/cluster.c
fi
if [ ! -s data/generated/lodash.js ]; then
  curl -sfL --retry 3 --max-time 30 \
    "https://raw.githubusercontent.com/lodash/lodash/${LODASH_COMMIT}/lodash.js" \
    -o data/generated/lodash.js
fi
sha256sum -c --quiet <<'SUMS'
7782d93acb0b7b9209a35e0412bcda5fe9d1a445924ca38cea91928d61901ac5  data/generated/bench_1mb.json
396e0618e38856f24b7f3a0c618d6d7c65fe17ee9cfa3c3f90392470182d51d4  data/generated/bench_c.c
7c1ea6952c8a6da90950c64329cfba8589d2cdf9e8d7391a55394e17fbaaffe0  data/generated/bench_js.js
6be2385d2c5cc453479e99dc89e881e58d5cca6f4bbb08198bc09af3931d8486  data/generated/cluster.c
9bd765def21a6704a6d7e54ecf76004811ba7df19b387b60e04740785794e376  data/generated/lodash.js
SUMS
echo "ok: all 5 pinned fixtures verified"

TS_INC_A="$TS_REF/tree-sitter/lib/include"
TS_INC_B="$TS_REF/tree-sitter/lib/src"
TS_LIB="$TS_REF/tree-sitter/lib/src/lib.c"
MI_INC="$TS_REF/mimalloc/include"
MI_SRC="$TS_REF/mimalloc/src/static.c"

build_c_lang() {
  lang="$1"
  sym="$2"
  gdir="$3"
  scanner="$4"

  # 1. release (glibc malloc/free, no LTO)
  # shellcheck disable=SC2086
  "$CC" $CC_EXTRA_FLAGS -O3 -DNDEBUG -march=x86-64-v3 \
    -I"$TS_INC_A" -I"$TS_INC_B" -I"$gdir/src" -Dtree_sitter_json="$sym" \
    "$TS_LIB" "$gdir/src/parser.c" $scanner c/main.c -o "out/ts_${lang}"

  # 2. thin-LTO (glibc malloc/free)
  # shellcheck disable=SC2086
  "$CC" $CC_EXTRA_FLAGS -O3 -DNDEBUG -march=x86-64-v3 -flto=thin \
    -I"$TS_INC_A" -I"$TS_INC_B" -I"$gdir/src" -Dtree_sitter_json="$sym" \
    "$TS_LIB" "$gdir/src/parser.c" $scanner c/main.c -o "out/ts_${lang}_lto"

  # 3. thin-LTO + pinned mimalloc via ts_set_allocator (no libc malloc override)
  # shellcheck disable=SC2086
  "$CC" $CC_EXTRA_FLAGS -O3 -DNDEBUG -march=x86-64-v3 -flto=thin -DTS_ALLOC_MIMALLOC \
    -I"$MI_INC" -I"$TS_INC_A" -I"$TS_INC_B" -I"$gdir/src" -Dtree_sitter_json="$sym" \
    "$TS_LIB" "$gdir/src/parser.c" $scanner c/main.c "$WORK_DIR/mimalloc_lto.o" \
    -lpthread -o "out/ts_${lang}_lto_mimalloc"

  # 4. thin-LTO + 16B-aligned chunked bump arena via ts_set_allocator
  # shellcheck disable=SC2086
  "$CC" $CC_EXTRA_FLAGS -std=c11 -O3 -DNDEBUG -march=x86-64-v3 -flto=thin -DTS_ALLOC_BUMP \
    -Wall -Wextra -Werror \
    -I"$TS_INC_A" -I"$TS_INC_B" -I"$gdir/src" -Dtree_sitter_json="$sym" \
    -c c/main.c -o "$WORK_DIR/main_${lang}_bump.o"
  # shellcheck disable=SC2086
  "$CC" $CC_EXTRA_FLAGS -O3 -DNDEBUG -march=x86-64-v3 -flto=thin -DTS_ALLOC_BUMP \
    -I"$TS_INC_A" -I"$TS_INC_B" -I"$gdir/src" -Dtree_sitter_json="$sym" \
    "$TS_LIB" "$gdir/src/parser.c" $scanner "$WORK_DIR/main_${lang}_bump.o" \
    -o "out/ts_${lang}_lto_bump"
}

if [ "$SKIP_BUILD" != "1" ]; then
  echo "==> Building mimalloc ${MIMALLOC_TAG} (${MIMALLOC_COMMIT}) single-file static.c"
  # Leave MI_MALLOC_OVERRIDE undefined (mimalloc tests `#ifdef`, not `#if`).
  # shellcheck disable=SC2086
  "$CC" $CC_EXTRA_FLAGS -O3 -DNDEBUG -march=x86-64-v3 -flto=thin -UMI_MALLOC_OVERRIDE \
    -I"$MI_INC" -c "$MI_SRC" -o "$WORK_DIR/mimalloc_lto.o"

  echo "==> Building C libtree-sitter rivals (glibc, thin-LTO, thin-LTO+mimalloc, thin-LTO+bump)"
  build_c_lang json tree_sitter_json       "$TS_REF/tree-sitter-json"       ""
  build_c_lang c    tree_sitter_c          "$TS_REF/tree-sitter-c"          ""
  build_c_lang js   tree_sitter_javascript "$TS_REF/tree-sitter-javascript" "$TS_REF/tree-sitter-javascript/src/scanner.c"

  # Parity-only regex driver
  # shellcheck disable=SC2086
  "$CC" $CC_EXTRA_FLAGS -O3 -DNDEBUG -march=x86-64-v3 \
    -I"$TS_INC_A" -I"$TS_INC_B" -I"$TS_REF/tree-sitter-regex/src" -Dtree_sitter_json=tree_sitter_regex \
    "$TS_LIB" "$TS_REF/tree-sitter-regex/src/parser.c" c/main.c -o out/ts_regex

  echo "==> Building standalone Blood bsitter (rel, o3, thin) with $BLOOD_BIN"
  rm -rf "$DB_DIR"
  (
    cd blood
    "$BLOOD_BIN" --db "$DB_DIR" load .
    "$BLOOD_BIN" --db "$DB_DIR" check .
    "$BLOOD_BIN" --db "$DB_DIR" build --release bsitter.main -o "$SCRIPT_DIR/out/bsitter-rel"
    "$BLOOD_BIN" --db "$DB_DIR" build --release --opt 3 bsitter.main -o "$SCRIPT_DIR/out/bsitter-o3"
    "$BLOOD_BIN" --db "$DB_DIR" build --release --lto=thin bsitter.main -o "$SCRIPT_DIR/out/bsitter-thin"
  )
fi

echo "==> Checking %zmm instructions (0 required on all Blood binaries)"
for b in \
  bsitter-rel bsitter-o3 bsitter-thin \
  ts_json ts_json_lto ts_json_lto_mimalloc ts_json_lto_bump \
  ts_c ts_c_lto ts_c_lto_mimalloc ts_c_lto_bump \
  ts_js ts_js_lto ts_js_lto_mimalloc ts_js_lto_bump; do
  z="$(objdump -d "out/$b" | grep -c '%zmm' || true)"
  printf "  %-24s %s %%zmm\n" "$b" "$z"
  case "$b" in
    bsitter-*)
      if [ "$z" -ne 0 ]; then
        echo "error: $b contains $z %zmm instructions" >&2
        exit 1
      fi
      ;;
  esac
done

if [ "$SKIP_ASAN" != "1" ]; then
  echo "==> Running ASan+UBSan+LSan on bump-arena driver (with manual ASan poisoning)"
  # shellcheck disable=SC2086
  "$CC" $CC_EXTRA_FLAGS -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all -DTS_ALLOC_BUMP \
    -I"$TS_INC_A" -I"$TS_INC_B" -I"$TS_REF/tree-sitter-json/src" -Dtree_sitter_json=tree_sitter_json \
    "$TS_LIB" "$TS_REF/tree-sitter-json/src/parser.c" c/main.c -o "$WORK_DIR/ts_json_bump_asan"
  # shellcheck disable=SC2086
  "$CC" $CC_EXTRA_FLAGS -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all -DTS_ALLOC_BUMP \
    -I"$TS_INC_A" -I"$TS_INC_B" -I"$TS_REF/tree-sitter-c/src" -Dtree_sitter_json=tree_sitter_c \
    "$TS_LIB" "$TS_REF/tree-sitter-c/src/parser.c" c/main.c -o "$WORK_DIR/ts_c_bump_asan"
  # Upstream tree-sitter-javascript/src/scanner.c:17 declares create() with empty K&R parens;
  # compile c/main.c + c/arena.h with full -fsanitize=undefined (incl. function) and disable
  # only -fsanitize=function on the upstream JS translation units.
  # shellcheck disable=SC2086
  "$CC" $CC_EXTRA_FLAGS -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all -DTS_ALLOC_BUMP \
    -I"$TS_INC_A" -I"$TS_INC_B" -I"$TS_REF/tree-sitter-javascript/src" -Dtree_sitter_json=tree_sitter_javascript \
    -c c/main.c -o "$WORK_DIR/main_js_bump_asan.o"
  # shellcheck disable=SC2086
  "$CC" $CC_EXTRA_FLAGS -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize=function -fno-sanitize-recover=all \
    -I"$TS_INC_A" -I"$TS_INC_B" -I"$TS_REF/tree-sitter-javascript/src" \
    "$TS_LIB" "$TS_REF/tree-sitter-javascript/src/parser.c" "$TS_REF/tree-sitter-javascript/src/scanner.c" \
    "$WORK_DIR/main_js_bump_asan.o" -o "$WORK_DIR/ts_js_bump_asan"

  ASAN_OPTIONS="detect_leaks=1:abort_on_error=1:check_initialization_order=1"
  UBSAN_OPTIONS="print_stacktrace=1:halt_on_error=1"
  export ASAN_OPTIONS UBSAN_OPTIONS
  "$WORK_DIR/ts_json_bump_asan" fresh json data/generated/bench_1mb.json 3 >/dev/null
  "$WORK_DIR/ts_json_bump_asan" inc   json data/generated/bench_1mb.json 200 527685 1 2 >/dev/null
  "$WORK_DIR/ts_c_bump_asan"    fresh c    data/generated/cluster.c 3 >/dev/null
  "$WORK_DIR/ts_c_bump_asan"    inc   c    data/generated/cluster.c 200 114551 1 2 >/dev/null
  "$WORK_DIR/ts_js_bump_asan"   fresh js   data/generated/lodash.js 3 >/dev/null
  "$WORK_DIR/ts_js_bump_asan"   inc   js   data/generated/lodash.js 200 302803 1 2 >/dev/null
  echo "ok: ASan+UBSan+LSan passed (0 errors)"
fi

if [ "$SKIP_PARITY" != "1" ]; then
  echo "==> Checking byte-for-byte sexp/points/stats parity across all 7 arms and 5 inputs"
  for spec in \
    "json data/json.bstb data/generated/bench_1mb.json" \
    "c data/c.bstb data/generated/cluster.c" \
    "c data/c.bstb data/generated/bench_c.c" \
    "js data/javascript.bstb data/generated/lodash.js" \
    "js data/javascript.bstb data/generated/bench_js.js"; do
    # shellcheck disable=SC2086
    set -- $spec
    lang="$1"; bstb="$2"; f="$3"
    for mode in sexp points stats; do
      base_h="$("./out/ts_${lang}" "$mode" "$lang" "$f" | sha256sum | awk '{print $1}')"
      for suf in _lto _lto_mimalloc _lto_bump; do
        h="$("./out/ts_${lang}${suf}" "$mode" "$lang" "$f" | sha256sum | awk '{print $1}')"
        [ "$h" = "$base_h" ] || { echo "MISMATCH $mode $f ts_${lang}${suf}" >&2; exit 1; }
      done
      for b in rel o3 thin; do
        h="$("./out/bsitter-${b}" "$mode" "$bstb" "$f" | sha256sum | awk '{print $1}')"
        [ "$h" = "$base_h" ] || { echo "MISMATCH $mode $f bsitter-${b}" >&2; exit 1; }
      done
    done
  done
  echo "ok: sexp+points+stats parity PASS (5 inputs x 3 modes x 7 arms)"

  echo "==> Checking BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1"
  for b in rel o3 thin; do
    BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "./out/bsitter-${b}" fresh data/json.bstb data/generated/bench_1mb.json 1 >/dev/null
    BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "./out/bsitter-${b}" inc data/json.bstb data/generated/bench_1mb.json 200 527685 1 2 >/dev/null
    BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "./out/bsitter-${b}" fresh data/c.bstb data/generated/cluster.c 1 >/dev/null
    BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "./out/bsitter-${b}" fresh data/javascript.bstb data/generated/lodash.js 1 >/dev/null
  done
  echo "ok: SCRUB+NOCACHE PASS"

  echo "==> Checking upstream corpus parity"
  python3 data/verify.py corpus json  ./out/ts_json  ./out/bsitter-thin data/json.bstb       "$TS_REF/tree-sitter-json/test/corpus"
  python3 data/verify.py corpus regex ./out/ts_regex ./out/bsitter-thin data/regex.bstb      "$TS_REF/tree-sitter-regex/test/corpus"
  python3 data/verify.py corpus c     ./out/ts_c     ./out/bsitter-thin data/c.bstb          "$TS_REF/tree-sitter-c/test/corpus"
  python3 data/verify.py corpus js    ./out/ts_js    ./out/bsitter-thin data/javascript.bstb "$TS_REF/tree-sitter-javascript/test/corpus"
fi

if [ "$SKIP_BENCH" = "1" ]; then
  echo "SKIP_BENCH=1; stopping before bbench."
  exit 0
fi

wait_for_quiet() {
  if [ "$WAIT_LOAD" != "1" ]; then
    return 0
  fi
  waited=0
  while :; do
    load="$(awk '{print $1}' /proc/loadavg)"
    ok="$(awk -v l="$load" 'BEGIN { print (l <= 0.45) ? 1 : 0 }')"
    if [ "$ok" = "1" ]; then
      return 0
    fi
    if [ "$waited" -ge 300 ]; then
      echo "warn: load_1m still $load after ${waited}s; proceeding to bbench gate" >&2
      return 0
    fi
    echo "  waiting for load_1m <= 0.45 (now $load, waited ${waited}s)..."
    sleep 10
    waited=$((waited + 10))
  done
}

run_suite() {
  wname="$1"
  lang="$2"
  bstb="$3"
  mode="$4"
  shift 4
  c_args="$*"
  out="$RAW_DIR/${wname}.json"
  log="$RAW_DIR/${wname}.log"
  rm -f "$out" "$log"

  wait_for_quiet

  # Pass one --bin per command in exact 1:1 positional order (bbench pairs --bin[i] with cmd[i]).
  for ml in $MAX_LOAD_LIST; do
    rc=0
    taskset -c "$PIN_CPU" "$BBENCH_BIN" --hw --lock --order abba \
      --runs "$RUNS" --warmup "$WARMUP" --max-load "$ml" --verify \
      --json "$out" \
      --bin "./out/ts_${lang}" \
      --bin "./out/ts_${lang}_lto" \
      --bin "./out/ts_${lang}_lto_mimalloc" \
      --bin "./out/ts_${lang}_lto_bump" \
      --bin "./out/bsitter-rel" \
      --bin "./out/bsitter-o3" \
      --bin "./out/bsitter-thin" \
      -n "c-libtree-sitter"              "./out/ts_${lang} ${mode} ${lang} ${c_args}" \
      -n "c-libtree-sitter-lto"          "./out/ts_${lang}_lto ${mode} ${lang} ${c_args}" \
      -n "c-libtree-sitter-lto-mimalloc" "./out/ts_${lang}_lto_mimalloc ${mode} ${lang} ${c_args}" \
      -n "c-libtree-sitter-lto-bump"     "./out/ts_${lang}_lto_bump ${mode} ${lang} ${c_args}" \
      -n "blood-bsitter-rel"             "./out/bsitter-rel ${mode} ${bstb} ${c_args}" \
      -n "blood-bsitter-o3"              "./out/bsitter-o3 ${mode} ${bstb} ${c_args}" \
      -n "blood-bsitter-thin"            "./out/bsitter-thin ${mode} ${bstb} ${c_args}" \
      > "$log" 2>&1 || rc=$?
    if [ "$rc" -eq 0 ] && [ -s "$out" ]; then
      load="$(awk '{print $1}' /proc/loadavg)"
      echo "done: $wname (--max-load $ml, post load_1m=$load)"
      return 0
    fi
    if [ "$rc" -eq 2 ] && grep -qi 'load' "$log"; then
      echo "  $wname exceeded --max-load $ml"
      continue
    fi
    cat "$log" >&2
    return "$rc"
  done
  cat "$log" >&2
  return 2
}

echo "==> Running 9 locked ABBA bbench suites (7 arms, --runs $RUNS, --warmup $WARMUP, --max-load in '$MAX_LOAD_LIST')"
run_suite json_fresh_1mb_10x    json data/json.bstb       fresh data/generated/bench_1mb.json 10
run_suite json_inc_1byte_1000x  json data/json.bstb       inc   data/generated/bench_1mb.json 1000 527685 1 2
run_suite json_inc_1byte_20000x json data/json.bstb       inc   data/generated/bench_1mb.json 20000 527685 1 2
run_suite c_fresh_cluster_10x   c    data/c.bstb          fresh data/generated/cluster.c 10
run_suite c_fresh_corpus_10x    c    data/c.bstb          fresh data/generated/bench_c.c 10
run_suite c_inc_1byte_10000x    c    data/c.bstb          inc   data/generated/cluster.c 10000 114551 1 2
run_suite js_fresh_lodash_10x   js   data/javascript.bstb fresh data/generated/lodash.js 10
run_suite js_fresh_corpus_5x    js   data/javascript.bstb fresh data/generated/bench_js.js 5
run_suite js_inc_1byte_10000x   js   data/javascript.bstb inc   data/generated/lodash.js 10000 302803 1 2

echo "Raw bbench receipts written to $RAW_DIR"