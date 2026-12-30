#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$SCRIPT_DIR"
export LC_ALL=C TZ=UTC BLOOD_CPU="${BLOOD_CPU:-x86-64-v3}" BLOOD_STD_STORE=0 BLOOD_OBJ_CACHE=0

BLOOD_BIN="${BLOOD_BIN:-blood}"
BLOOD_REPO="${BLOOD_REPO:-}"
RYML_HDR="${RYML_HDR:-}"
LIBYAML_SRC="${LIBYAML_SRC:-}"
WORK_DIR="${WORK_DIR:-$SCRIPT_DIR/.work}"
BBENCH="${BBENCH:-bbench}"
BBENCH_PFX="${BBENCH_PFX:-}"
SKIP_BENCH="${SKIP_BENCH:-0}"
SKIP_BUILD="${SKIP_BUILD:-0}"
OUT_DIR="$SCRIPT_DIR/out"
RAW_DIR="$WORK_DIR/raw"
CORP="$WORK_DIR/corpus"
mkdir -p "$OUT_DIR" "$RAW_DIR" "$CORP"

[ -n "$BLOOD_REPO" ] || { echo "error: set BLOOD_REPO" >&2; exit 2; }
if [ -z "$RYML_HDR" ]; then
  RYML_HDR="$WORK_DIR/rapidyaml.v0.16.0.singlehdr.hpp"
  [ -f "$RYML_HDR" ] || curl -fsSL https://github.com/biojppm/rapidyaml/releases/download/v0.16.0/rapidyaml.v0.16.0.singlehdr.hpp -o "$RYML_HDR" || true
fi
[ -f "$RYML_HDR" ] || { echo "error: set RYML_HDR (rapidyaml.v0.16.0.singlehdr.hpp)" >&2; exit 2; }

if [ "$SKIP_BUILD" != "1" ]; then
WS="$WORK_DIR/ws"
rm -rf "$WS" "$WORK_DIR/db"
mkdir -p "$WS/pkg" "$WS/bench"
cp -al "$BLOOD_REPO/std" "$WS/std"
cp -al "$BLOOD_REPO/pkg/yaml" "$WS/pkg/yaml"
cp blood/package.blood blood/main.blood "$WS/bench/"
cat > "$WS/workspace.blood" <<'EOF'
Workspace { members: ["std", "pkg/yaml", "bench"] }
EOF
(cd "$WS" && "$BLOOD_BIN" --db "$WORK_DIR/db" load --stage-only . && "$BLOOD_BIN" --db "$WORK_DIR/db" --frozen build --release yamlbench.main -o "$OUT_DIR/yaml-blood")
GCC_DIR_FLAG=""; [ -d /usr/lib/gcc/x86_64-linux-gnu/13 ] && GCC_DIR_FLAG="--gcc-install-dir=/usr/lib/gcc/x86_64-linux-gnu/13"
"${CXX:-clang++}" -std=c++17 $GCC_DIR_FLAG -O3 -march=x86-64-v3 -DNDEBUG -I"$(dirname "$RYML_HDR")" cpp/main.cpp -o "$OUT_DIR/yaml-ryml"
if [ -n "$LIBYAML_SRC" ] && [ -f "$LIBYAML_SRC/libyaml.a" ]; then
  "${CC:-clang}" -O3 -march=x86-64-v3 -DNDEBUG -I"$LIBYAML_SRC/include" c/main.c "$LIBYAML_SRC/libyaml.a" -o "$OUT_DIR/yaml-libyaml"
else
  "${CC:-clang}" -O3 -march=x86-64-v3 -DNDEBUG c/main.c -lyaml -o "$OUT_DIR/yaml-libyaml"
fi

for b in yaml-blood yaml-ryml yaml-libyaml; do
  z="$(objdump -d "$OUT_DIR/$b" | grep -c '%zmm' || true)"
  [ "$z" -eq 0 ] || { echo "error: $b has $z %zmm" >&2; exit 1; }
done
echo "ok: 0 %zmm"

if [ ! -f "$CORP/k8s.yaml" ]; then
  env -u BLOOD_STD_STORE -u BLOOD_OBJ_CACHE "$BLOOD_BIN" run "$SCRIPT_DIR/../../tools/gen_yaml_corpus.blood" -- "$CORP"
fi

for f in k8s gha flow; do
  P="$CORP/${f}.yaml"
  HB="$("$OUT_DIR/yaml-blood" warm 1 "$P" 2>/dev/null)"
  HR="$("$OUT_DIR/yaml-ryml" warm 1 "$P" 2>/dev/null)"
  HL="$("$OUT_DIR/yaml-libyaml" 1 "$P" 2>/dev/null)"
  [ "$HB" = "$HR" ] && [ "$HB" = "$HL" ] || { echo "error: $f parity mismatch: B=[$HB] R=[$HR] L=[$HL]" >&2; exit 1; }
  echo "ok $f: $HB"
done

fi
[ "$SKIP_BENCH" = "1" ] && exit 0
wait_quiet() {
  local limit="${WAIT_LOAD:-0.42}" tries=0 l1
  while [ "$tries" -lt 36 ]; do
    l1="$(awk '{print $1}' /proc/loadavg)"
    if awk -v a="$l1" -v b="$limit" 'BEGIN{exit !(a<=b)}'; then return 0; fi
    sleep 5
    tries=$((tries + 1))
  done
  echo "warn: load_1m still ${l1} after wait" >&2
}
run_bb() {
  local name="$1"; shift
  local out="./.work/raw/${name}.json"
  rm -f "$out"
  local ml rc
  local limits="0.5"; [ "${ALLOW_RELAXED:-0}" = "1" ] && limits="0.5 1.0 2.0"
  for ml in $limits; do
    [ "$ml" != "0.5" ] && echo "WARN: relaxed max-load=$ml for $name" >&2
    wait_quiet
    rc=0
    taskset -c 2 $BBENCH_PFX "$BBENCH" --hw --lock --order abba --runs 10 --warmup 3 --max-load "$ml" --verify --export-json "$out" "$@" || rc=$?
    if [ "$rc" -eq 0 ] && [ -s "$out" ]; then
      if [ -n "$BBENCH_PFX" ]; then $BBENCH_PFX chmod 644 "$out"; fi
      return 0
    fi
  done
  return 2
}
run_bb k8s_warm -n blood-yaml --bin "./out/yaml-blood" "./out/yaml-blood warm 30 ./.work/corpus/k8s.yaml" -n rapidyaml-arena --bin "./out/yaml-ryml" "./out/yaml-ryml warm 30 ./.work/corpus/k8s.yaml" -n rapidyaml-inplace --bin "./out/yaml-ryml" "./out/yaml-ryml inplace 30 ./.work/corpus/k8s.yaml" -n libyaml --bin "./out/yaml-libyaml" "./out/yaml-libyaml 30 ./.work/corpus/k8s.yaml"
run_bb gha_warm -n blood-yaml --bin "./out/yaml-blood" "./out/yaml-blood warm 150 ./.work/corpus/gha.yaml" -n rapidyaml-arena --bin "./out/yaml-ryml" "./out/yaml-ryml warm 150 ./.work/corpus/gha.yaml" -n rapidyaml-inplace --bin "./out/yaml-ryml" "./out/yaml-ryml inplace 150 ./.work/corpus/gha.yaml" -n libyaml --bin "./out/yaml-libyaml" "./out/yaml-libyaml 150 ./.work/corpus/gha.yaml"
run_bb flow_warm -n blood-yaml --bin "./out/yaml-blood" "./out/yaml-blood warm 30 ./.work/corpus/flow.yaml" -n rapidyaml-arena --bin "./out/yaml-ryml" "./out/yaml-ryml warm 30 ./.work/corpus/flow.yaml" -n rapidyaml-inplace --bin "./out/yaml-ryml" "./out/yaml-ryml inplace 30 ./.work/corpus/flow.yaml" -n libyaml --bin "./out/yaml-libyaml" "./out/yaml-libyaml 30 ./.work/corpus/flow.yaml"
run_bb k8s_cold -n blood-yaml --bin "./out/yaml-blood" "./out/yaml-blood cold 15 ./.work/corpus/k8s.yaml" -n rapidyaml-arena --bin "./out/yaml-ryml" "./out/yaml-ryml cold 15 ./.work/corpus/k8s.yaml"
run_bb aa_control -n blood-a --bin "./out/yaml-blood" "./out/yaml-blood warm 30 ./.work/corpus/k8s.yaml" -n blood-b --bin "./out/yaml-blood" "./out/yaml-blood warm 30 ./.work/corpus/k8s.yaml"