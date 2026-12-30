#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$SCRIPT_DIR"
export LC_ALL=C TZ=UTC BLOOD_CPU="${BLOOD_CPU:-x86-64-v3}" BLOOD_STD_STORE=0 BLOOD_OBJ_CACHE=0

BLOOD_BIN="${BLOOD_BIN:-blood}"
BLOOD_REPO="${BLOOD_REPO:-}"
WORK_DIR="${WORK_DIR:-$SCRIPT_DIR/.work}"
BBENCH="${BBENCH:-bbench}"
BBENCH_PFX="${BBENCH_PFX:-}"
SKIP_BENCH="${SKIP_BENCH:-0}"
SKIP_BUILD="${SKIP_BUILD:-0}"
OUT_DIR="$SCRIPT_DIR/out"
RAW_DIR="$WORK_DIR/raw"
CORP="$WORK_DIR/corpus"
DUMP="$WORK_DIR/dump"
mkdir -p "$OUT_DIR" "$RAW_DIR" "$CORP" "$DUMP"

[ -n "$BLOOD_REPO" ] || { echo "error: set BLOOD_REPO" >&2; exit 2; }

if [ "$SKIP_BUILD" != "1" ]; then
WS="$WORK_DIR/ws"
rm -rf "$WS" "$WORK_DIR/db"
mkdir -p "$WS/pkg" "$WS/bench"
cp -al "$BLOOD_REPO/std" "$WS/std"
cp -al "$BLOOD_REPO/pkg/image" "$WS/pkg/image"
# Hardlink optional sibling packages referenced by pkg/image when present
for dep in color abi verify; do
  [ -d "$BLOOD_REPO/pkg/$dep" ] && cp -al "$BLOOD_REPO/pkg/$dep" "$WS/pkg/$dep" || true
done
cp blood/package.blood blood/main.blood "$WS/bench/"
cat > "$WS/workspace.blood" <<'EOF'
Workspace { members: ["std", "pkg/**", "bench"] }
EOF
(cd "$WS" && "$BLOOD_BIN" --db "$WORK_DIR/db" load --stage-only . && "$BLOOD_BIN" --db "$WORK_DIR/db" --frozen build --release imgbench.main -o "$OUT_DIR/img-blood")
"${CC:-clang}" -O3 -march=x86-64-v3 -DNDEBUG c/main.c -lpng -ljpeg -lwebp -lm -o "$OUT_DIR/img-c"

for b in img-blood img-c; do
  z="$(objdump -d "$OUT_DIR/$b" | grep -c '%zmm' || true)"
  [ "$z" -eq 0 ] || { echo "error: $b has $z %zmm" >&2; exit 1; }
done
echo "ok: 0 %zmm"

if [ ! -f "$CORP/photo_4k.png" ] || [ ! -f "$CORP/photo_4k.rgba" ]; then
  "$OUT_DIR/img-c" gen "$CORP"
fi

# Verify exact parity (lossless) and maxd + PSNR (lossy)
for pair in \
  "photo_4k.png:0" \
  "ui_4k.png:0" \
  "ui_4k_vp8l.webp:0" \
  "photo_4k_420_q85.jpg:1" \
  "photo_4k_444_q85.jpg:1" \
  "photo_4k_vp8_q80.webp:1"; do
  IFS=: read -r fn lossy <<< "$pair"
  mode="dec"
  [ "$lossy" = "1" ] && mode="dec_lossy"
  bp="$DUMP/$fn.b.rgba"
  cp_out="$DUMP/$fn.c.rgba"
  bo="$("$OUT_DIR/img-blood" "$mode" 1 "$bp" "$CORP/$fn")"
  co="$("$OUT_DIR/img-c" "$mode" 1 "$cp_out" "$CORP/$fn")"
  do_out="$("$OUT_DIR/img-c" diff "$bp" "$cp_out")"
  maxd=""
  psnr=""
  for tok in $do_out; do
    case "$tok" in
      maxd=*) maxd="${tok#maxd=}" ;;
      psnr=*) psnr="${tok#psnr=}" ;;
    esac
  done
  if [ -z "$maxd" ] || [ -z "$psnr" ]; then
    echo "error: $fn: could not parse diff output ($do_out)" >&2
    exit 1
  fi
  if [ "$lossy" = "0" ]; then
    if [ "$bo" != "$co" ] || [ "$maxd" -ne 0 ]; then
      echo "error: $fn: lossless mismatch! $bo vs $co ($do_out)" >&2
      exit 1
    fi
    echo "ok lossless $fn: $do_out ($bo)"
  else
    echo "ok lossy    $fn: $do_out ($bo)"
    if [ "$maxd" -gt 4 ] && ! awk -v p="$psnr" 'BEGIN{exit !(p+0 >= 48.0)}'; then
      echo "error: $fn: excessive diff $do_out" >&2
      exit 1
    fi
  fi
done

# Verify encoded outputs decode cleanly via img-c and record byte sizes + maxd/PSNR vs raw .rgba reference
: > "$WORK_DIR/enc_parity.txt"
for pair in "enc_png:photo_4k:png:1" "enc_png:ui_4k:png:1" "enc_jpg420_85:photo_4k:jpg:0" "enc_jpg85:photo_4k:jpg:0" "enc_webp:ui_4k:webp:1"; do
  IFS=: read -r m stem ext lossless <<< "$pair"
  "$OUT_DIR/img-blood" "$m" 1 "$DUMP/enc_b_$stem.$ext" "$CORP/$stem.rgba" 2>"$DUMP/eb.err" >/dev/null
  "$OUT_DIR/img-c" "$m" 1 "$DUMP/enc_c_$stem.$ext" "$CORP/$stem.rgba" 2>"$DUMP/ec.err" >/dev/null
  "$OUT_DIR/img-c" dec_lossy 1 "$DUMP/dec_b_$stem.rgba" "$DUMP/enc_b_$stem.$ext" >/dev/null
  "$OUT_DIR/img-c" dec_lossy 1 "$DUMP/dec_c_$stem.rgba" "$DUMP/enc_c_$stem.$ext" >/dev/null
  tail -c +9 "$CORP/$stem.rgba" > "$DUMP/ref_$stem.rgba"
  DB="$("$OUT_DIR/img-c" diff "$DUMP/ref_$stem.rgba" "$DUMP/dec_b_$stem.rgba")"
  DC="$("$OUT_DIR/img-c" diff "$DUMP/ref_$stem.rgba" "$DUMP/dec_c_$stem.rgba")"
  if [ "$lossless" = "1" ]; then
    echo "$DB" | grep -q "maxd=0 " || { echo "error: $m $stem blood encode not lossless: $DB" >&2; exit 1; }
    echo "$DC" | grep -q "maxd=0 " || { echo "error: $m $stem c encode not lossless: $DC" >&2; exit 1; }
  fi
  echo "$m $stem B=[$(cat "$DUMP/eb.err") | $DB] C=[$(cat "$DUMP/ec.err") | $DC]" | tee -a "$WORK_DIR/enc_parity.txt"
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
run_bb dec_photo_4k_png -n blood-image --bin "./out/img-blood" "./out/img-blood dec 5 - ./.work/corpus/photo_4k.png" -n libpng --bin "./out/img-c" "./out/img-c dec 5 - ./.work/corpus/photo_4k.png"
run_bb dec_ui_4k_png -n blood-image --bin "./out/img-blood" "./out/img-blood dec 5 - ./.work/corpus/ui_4k.png" -n libpng --bin "./out/img-c" "./out/img-c dec 5 - ./.work/corpus/ui_4k.png"
run_bb dec_photo_4k_jpg420 -n blood-image --bin "./out/img-blood" "./out/img-blood dec_lossy 10 - ./.work/corpus/photo_4k_420_q85.jpg" -n libjpeg-turbo --bin "./out/img-c" "./out/img-c dec_lossy 10 - ./.work/corpus/photo_4k_420_q85.jpg"
run_bb dec_photo_4k_vp8 -n blood-image --bin "./out/img-blood" "./out/img-blood dec_lossy 5 - ./.work/corpus/photo_4k_vp8_q80.webp" -n libwebp --bin "./out/img-c" "./out/img-c dec_lossy 5 - ./.work/corpus/photo_4k_vp8_q80.webp"
run_bb dec_ui_4k_vp8l -n blood-image --bin "./out/img-blood" "./out/img-blood dec 10 - ./.work/corpus/ui_4k_vp8l.webp" -n libwebp --bin "./out/img-c" "./out/img-c dec 10 - ./.work/corpus/ui_4k_vp8l.webp"
run_bb enc_photo_4k_png -n blood-image --bin "./out/img-blood" "./out/img-blood enc_png 1 - ./.work/corpus/photo_4k.rgba" -n libpng --bin "./out/img-c" "./out/img-c enc_png 1 - ./.work/corpus/photo_4k.rgba"
run_bb enc_photo_4k_jpg420 -n blood-image --bin "./out/img-blood" "./out/img-blood enc_jpg420_85 10 - ./.work/corpus/photo_4k.rgba" -n libjpeg-turbo --bin "./out/img-c" "./out/img-c enc_jpg420_85 10 - ./.work/corpus/photo_4k.rgba"
run_bb enc_ui_4k_vp8l -n blood-image --bin "./out/img-blood" "./out/img-blood enc_webp 5 - ./.work/corpus/ui_4k.rgba" -n libwebp --bin "./out/img-c" "./out/img-c enc_webp 5 - ./.work/corpus/ui_4k.rgba"
run_bb aa_control -n blood-a --bin "./out/img-blood" "./out/img-blood dec 2 - ./.work/corpus/photo_4k.png" -n blood-b --bin "./out/img-blood" "./out/img-blood dec 2 - ./.work/corpus/photo_4k.png"
