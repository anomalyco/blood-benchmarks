#!/usr/bin/env sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$SCRIPT_DIR"

export BLOOD_CPU="${BLOOD_CPU:-x86-64-v3}"
export BLOOD_JOBS="${BLOOD_JOBS:-3}"
export LC_ALL=C

BLOOD_BIN="${BLOOD_BIN:-${BLOOD:-blood}}"
BBENCH="${BBENCH:-bbench}"
if [ -z "${BLOOD_VER:-}" ]; then
  BLOOD_VER="$({ "$BLOOD_BIN" --version 2>/dev/null || true; } | awk 'NR==1 && $2 ~ /^[0-9]/ {print $2}')"
  BLOOD_VER="${BLOOD_VER:-0.0.14}"
fi
BLOOD_REPO="${BLOOD_REPO:-}"
WORK_DIR="${WORK_DIR:-$SCRIPT_DIR/.work}"
DB_DIR="${DB_DIR:-$SCRIPT_DIR/.blood-db}"
RAW_DIR="${RAW_DIR:-$WORK_DIR/raw}"
SKIP_BENCH="${SKIP_BENCH:-0}"
SKIP_EDIT="${SKIP_EDIT:-0}"
MAX_LOAD_LIST="${MAX_LOAD_LIST:-0.5}"

if [ -z "$BLOOD_REPO" ] || [ ! -f "$BLOOD_REPO/pkg/toml/package.blood" ]; then
  echo "error: set BLOOD_REPO to a checkout of anomalyco/blood containing pkg/toml/" >&2
  exit 2
fi

mkdir -p data/locks data/manifests out "$WORK_DIR" "$RAW_DIR"

fetch() {
  repo="$1"
  sha="$2"
  rpath="$3"
  dest="data/$4"
  if [ ! -s "$dest" ]; then
    curl -sfL --retry 3 --max-time 30 \
      "https://raw.githubusercontent.com/${repo}/${sha}/${rpath}" -o "$dest"
  fi
}

echo "==> Fetching pinned real Cargo.lock and Cargo.toml corpus"
fetch "zed-industries/zed"      "ea378e1a69fad0984c8507b5dfa1f3e126348d6c" "Cargo.lock" "locks/zed.Cargo.lock"
fetch "servo/servo"             "ab65dadcd50cef6b62241ff6878dcf343f465a81" "Cargo.lock" "locks/servo.Cargo.lock"
fetch "denoland/deno"           "e619bfc68843e4f0b4333622a979e2e9d47ae4b8" "Cargo.lock" "locks/deno.Cargo.lock"
fetch "astral-sh/uv"            "ddcca5d28fd71fe7c9a8848c5e1acbc192604e6b" "Cargo.lock" "locks/uv.Cargo.lock"
fetch "rust-lang/rust"          "3e298fb584504446fb68c1a92369b39ae1013aae" "Cargo.lock" "locks/rust.Cargo.lock"
fetch "astral-sh/ruff"          "3945055f401c53bfb392732823518ce29e0aaba9" "Cargo.lock" "locks/ruff.Cargo.lock"
fetch "rust-lang/cargo"         "6467ce41c65e55eaef372dbd8bb1ad48fc1988c0" "Cargo.lock" "locks/cargo.Cargo.lock"
fetch "rust-lang/rust-analyzer" "93f48034d8e96a3428438ad77da548025550bf84" "Cargo.lock" "locks/rust-analyzer.Cargo.lock"
fetch "toml-rs/toml"            "4e78d0dd506df435fd16f08224f5d4d746c79b25" "Cargo.lock" "locks/toml-rs.Cargo.lock"
fetch "BurntSushi/ripgrep"      "3e85c6c148fdce38a99ceeb9d2780dc7b03b4a4f" "Cargo.lock" "locks/ripgrep.Cargo.lock"

fetch "rust-lang/cargo"         "6467ce41c65e55eaef372dbd8bb1ad48fc1988c0" "Cargo.toml"                 "manifests/cargo.Cargo.toml"
fetch "rust-lang/rust"          "3e298fb584504446fb68c1a92369b39ae1013aae" "Cargo.toml"                 "manifests/rust.Cargo.toml"
fetch "zed-industries/zed"      "ea378e1a69fad0984c8507b5dfa1f3e126348d6c" "Cargo.toml"                 "manifests/zed.Cargo.toml"
fetch "servo/servo"             "ab65dadcd50cef6b62241ff6878dcf343f465a81" "Cargo.toml"                 "manifests/servo.Cargo.toml"
fetch "denoland/deno"           "e619bfc68843e4f0b4333622a979e2e9d47ae4b8" "Cargo.toml"                 "manifests/deno.Cargo.toml"
fetch "astral-sh/uv"            "ddcca5d28fd71fe7c9a8848c5e1acbc192604e6b" "Cargo.toml"                 "manifests/uv.Cargo.toml"
fetch "astral-sh/ruff"          "3945055f401c53bfb392732823518ce29e0aaba9" "Cargo.toml"                 "manifests/ruff.Cargo.toml"
fetch "rust-lang/rust-analyzer" "93f48034d8e96a3428438ad77da548025550bf84" "Cargo.toml"                 "manifests/rust-analyzer.Cargo.toml"
fetch "BurntSushi/ripgrep"      "3e85c6c148fdce38a99ceeb9d2780dc7b03b4a4f" "Cargo.toml"                 "manifests/ripgrep.Cargo.toml"
fetch "BurntSushi/ripgrep"      "3e85c6c148fdce38a99ceeb9d2780dc7b03b4a4f" "crates/ignore/Cargo.toml"   "manifests/ripgrep-ignore.Cargo.toml"
fetch "BurntSushi/ripgrep"      "3e85c6c148fdce38a99ceeb9d2780dc7b03b4a4f" "crates/regex/Cargo.toml"    "manifests/ripgrep-regex.Cargo.toml"
fetch "BurntSushi/ripgrep"      "3e85c6c148fdce38a99ceeb9d2780dc7b03b4a4f" "crates/searcher/Cargo.toml" "manifests/ripgrep-searcher.Cargo.toml"
fetch "toml-rs/toml"            "4e78d0dd506df435fd16f08224f5d4d746c79b25" "Cargo.toml"                 "manifests/toml-rs.Cargo.toml"
fetch "toml-rs/toml"            "4e78d0dd506df435fd16f08224f5d4d746c79b25" "crates/toml/Cargo.toml"     "manifests/toml-crate.Cargo.toml"
fetch "toml-rs/toml"            "4e78d0dd506df435fd16f08224f5d4d746c79b25" "crates/toml_edit/Cargo.toml" "manifests/toml-edit-crate.Cargo.toml"

if [ ! -s data/toml-test-1.6.0.tar.gz ]; then
  curl -sfL --retry 3 --max-time 60 \
    "https://github.com/toml-lang/toml-test/archive/refs/tags/v1.6.0.tar.gz" \
    -o data/toml-test-1.6.0.tar.gz
fi
if [ ! -d data/toml-test/tests ]; then
  mkdir -p data/toml-test
  tar -xzf data/toml-test-1.6.0.tar.gz -C data/toml-test --strip-components=1
fi

echo "==> Generating deterministic rich TOML 1.0 corpus and edit ops"
python3 gen_corpus.py data >/dev/null
(cd data && sha256sum -c "$SCRIPT_DIR/corpus.sha256" --quiet)
ls data/locks/*.Cargo.lock | sort > data/locks.list
ls data/manifests/*.Cargo.toml | sort > data/manifests.list
grep '^valid/.*\.toml$' data/toml-test/tests/files-toml-1.0.0 | sed 's|^|data/toml-test/tests/|' | sort > data/toml-test-valid.list
grep '^invalid/.*\.toml$' data/toml-test/tests/files-toml-1.0.0 | sed 's|^|data/toml-test/tests/|' | sort > data/toml-test-invalid.list

echo "==> Building Blood tomlbench against $BLOOD_REPO/pkg/toml"
rm -rf "$WORK_DIR/ws" "$DB_DIR"
mkdir -p "$WORK_DIR/ws"
cp -r "$BLOOD_REPO/pkg/toml" "$WORK_DIR/ws/toml"
cp -r "$SCRIPT_DIR/blood" "$WORK_DIR/ws/tomlbench"
cat > "$WORK_DIR/ws/workspace.blood" <<'EOF'
Workspace {
    members: ["toml", "tomlbench"]
}
EOF
(
  cd "$WORK_DIR/ws"
  "$BLOOD_BIN" --db "$DB_DIR" load .
  "$BLOOD_BIN" --db "$DB_DIR" check tomlbench/
  "$BLOOD_BIN" --db "$DB_DIR" lint tomlbench/
  "$BLOOD_BIN" --db "$DB_DIR" build --release tomlbench.main -o "$SCRIPT_DIR/out/toml-blood-rel"
  "$BLOOD_BIN" --db "$DB_DIR" build --release --opt 3 tomlbench.main -o "$SCRIPT_DIR/out/toml-blood-o3"
  "$BLOOD_BIN" --db "$DB_DIR" build --release --lto=thin tomlbench.main -o "$SCRIPT_DIR/out/toml-blood-thin"
)

echo "==> Building Rust rivals (x86-64-v3)"
(
  cd "$SCRIPT_DIR/rust"
  RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --release --locked --workspace
  for b in rtoml08 rtoml12 rtoml12-detable rtoml-edit rbasic-toml rtaplo; do
    cp "target/release/$b" "$SCRIPT_DIR/out/$b"
  done
  RUSTFLAGS="-C target-cpu=x86-64-v3 -C overflow-checks=yes" \
    cargo build --release --locked --target-dir target-ovf -p rtoml08 -p rtoml12 -p rtoml12-detable
  cp target-ovf/release/rtoml08 "$SCRIPT_DIR/out/rtoml08-ovf"
  cp target-ovf/release/rtoml12 "$SCRIPT_DIR/out/rtoml12-ovf"
  cp target-ovf/release/rtoml12-detable "$SCRIPT_DIR/out/rtoml12-detable-ovf"
  RUSTFLAGS="-C target-cpu=x86-64-v3" \
    cargo build --release --locked --target-dir target-thin \
    --config 'profile.release.lto="thin"' -p rtoml12 -p rtoml12-detable -p rtoml-edit
  cp target-thin/release/rtoml12 "$SCRIPT_DIR/out/rtoml12-thin"
  cp target-thin/release/rtoml12-detable "$SCRIPT_DIR/out/rtoml12-detable-thin"
  cp target-thin/release/rtoml-edit "$SCRIPT_DIR/out/rtoml-edit-thin"
)

echo "==> Building Go rival (GOAMD64=v3)"
(
  cd "$SCRIPT_DIR/go"
  GOAMD64=v3 go build -o "$SCRIPT_DIR/out/gtoml" .
)

echo "==> Checking %zmm instructions and stripped sizes (Blood and Rust must be 0 %zmm)"
ALL_NON_GO="toml-blood-rel toml-blood-o3 toml-blood-thin rtoml08 rtoml08-ovf rtoml12 rtoml12-thin rtoml12-ovf rtoml12-detable rtoml12-detable-thin rtoml12-detable-ovf rtoml-edit rtoml-edit-thin rbasic-toml rtaplo"
for b in $ALL_NON_GO; do
  z="$(objdump -d "out/$b" | grep -c '%zmm' || true)"
  if [ "$z" -ne 0 ]; then
    echo "error: $b contains $z %zmm instructions" >&2
    exit 1
  fi
  raw_sz="$(wc -c < "out/$b" | tr -d ' ')"
  cp "out/$b" "$WORK_DIR/$b.strip"
  strip "$WORK_DIR/$b.strip"
  str_sz="$(wc -c < "$WORK_DIR/$b.strip" | tr -d ' ')"
  rm -f "$WORK_DIR/$b.strip"
  printf "  %-22s raw=%-9s stripped=%-9s zmm=%s\n" "$b" "$raw_sz" "$str_sz" "$z"
done
echo "ok: 0 %zmm in all Blood and Rust binaries (Go runtime-dispatched %zmm: $(objdump -d out/gtoml | grep -c '%zmm' || true))"

echo "==> Verifying parse stdout byte-for-byte parity (Blood vs Rust/Go rivals)"
for args in \
  "parse data/locks/zed.Cargo.lock 1" \
  "parse-batch data/locks.list 1" \
  "parse-batch data/manifests.list 1" \
  "parse data/rich-config.toml 1"; do
  # shellcheck disable=SC2086
  ./out/toml-blood-rel $args > "$WORK_DIR/ref.out"
  for b in toml-blood-o3 toml-blood-thin rtoml08 rtoml08-ovf rtoml12 rtoml12-thin rtoml12-ovf rtoml12-detable rtoml12-detable-thin rtoml12-detable-ovf rtoml-edit rtaplo gtoml; do
    # shellcheck disable=SC2086
    ./out/$b $args > "$WORK_DIR/got.out"
    cmp -s "$WORK_DIR/ref.out" "$WORK_DIR/got.out" || { echo "parse parity diff: $b on $args" >&2; diff -u "$WORK_DIR/ref.out" "$WORK_DIR/got.out" >&2 || true; exit 1; }
  done
done
rm -f "$WORK_DIR/ref.out" "$WORK_DIR/got.out"
echo "ok: parse stdout parity passed"

echo "==> Running BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 sanity checks"
for args in \
  "parse data/locks/zed.Cargo.lock 1" \
  "parse-batch data/locks.list 1" \
  "parse-batch data/manifests.list 1" \
  "parse data/rich-config.toml 1" \
  "edit data/edit-config.toml data/edit-1.ops 1" \
  "edit data/edit-config.toml data/edit-10.ops 1" \
  "edit data/locks/zed.Cargo.lock data/edit-lock-1.ops 1"; do
  # shellcheck disable=SC2086
  a="$(./out/toml-blood-rel $args)"
  # shellcheck disable=SC2086
  b="$(BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 ./out/toml-blood-rel $args)"
  [ "$a" = "$b" ] || { echo "scrub mismatch on: $args" >&2; exit 1; }
done
echo "ok: scrub checks passed"

echo "==> Verifying CST edit byte-for-byte parity (Blood vs toml_edit)"
for pair in \
  "data/edit-config.toml data/edit-1.ops" \
  "data/edit-config.toml data/edit-10.ops" \
  "data/locks/zed.Cargo.lock data/edit-lock-1.ops" \
  "data/locks/zed.Cargo.lock data/edit-lock-10.ops"; do
  # shellcheck disable=SC2086
  ./out/toml-blood-rel edit-dump $pair > "$WORK_DIR/b.dump"
  # shellcheck disable=SC2086
  ./out/rtoml-edit edit-dump $pair > "$WORK_DIR/r.dump"
  cmp -s "$WORK_DIR/b.dump" "$WORK_DIR/r.dump" || { echo "edit diff on: $pair" >&2; exit 1; }
done
rm -f "$WORK_DIR/b.dump" "$WORK_DIR/r.dump"
echo "ok: CST edit byte-for-byte parity passed"

if [ "$SKIP_BENCH" = "1" ]; then
  echo "SKIP_BENCH=1; skipping bbench runs."
  exit 0
fi

run_bb() {
  wname="$1"
  shift
  out="$RAW_DIR/${wname}.json"
  rm -f "$out" "$RAW_DIR/${wname}.log"
  for ml in $MAX_LOAD_LIST; do
    set +e
    taskset -c 2 "$BBENCH" --hw --lock --order abba --runs 10 --warmup 3 --verify \
      --max-load "$ml" --json "$out" "$@" > "$RAW_DIR/${wname}.log" 2>&1
    rc=$?
    set -e
    if [ "$rc" -eq 0 ] && [ -s "$out" ]; then
      echo "done: $wname (--max-load $ml)"
      return 0
    fi
    if [ "$rc" -eq 2 ] && grep -qi 'load' "$RAW_DIR/${wname}.log"; then
      continue
    fi
    cat "$RAW_DIR/${wname}.log" >&2
    return "$rc"
  done
  cat "$RAW_DIR/${wname}.log" >&2
  return 2
}

run_pair() {
  pwname="$1"
  pname_a="$2"
  pbin_a="$3"
  pcmd_a="$4"
  pname_b="$5"
  pbin_b="$6"
  pcmd_b="$7"
  run_bb "$pwname" \
    -n "$pname_a" --bin "$pbin_a" "$pcmd_a" \
    -n "$pname_b" --bin "$pbin_b" "$pcmd_b"
}

# A/A control on the headline workload and direct 2-arm ABBA pairs against the
# borrowed rust-toml-1.2-detable arm (matched LTO and non-LTO).
run_pair aa_control_parse_zed_lock_10x \
  "blood-${BLOOD_VER}-thin-a" "./out/toml-blood-thin" "./out/toml-blood-thin parse data/locks/zed.Cargo.lock 10" \
  "blood-${BLOOD_VER}-thin-b" "./out/toml-blood-thin" "./out/toml-blood-thin parse data/locks/zed.Cargo.lock 10"

run_pair pair_parse_zed_lock_10x_thin \
  "blood-${BLOOD_VER}-thin" "./out/toml-blood-thin" "./out/toml-blood-thin parse data/locks/zed.Cargo.lock 10" \
  "rust-toml-1.2-detable-thin" "./out/rtoml12-detable-thin" "./out/rtoml12-detable-thin parse data/locks/zed.Cargo.lock 10"
run_pair pair_parse_zed_lock_10x_rel \
  "blood-${BLOOD_VER}-rel" "./out/toml-blood-rel" "./out/toml-blood-rel parse data/locks/zed.Cargo.lock 10" \
  "rust-toml-1.2-detable" "./out/rtoml12-detable" "./out/rtoml12-detable parse data/locks/zed.Cargo.lock 10"

run_pair pair_parse_locks_batch_5x_thin \
  "blood-${BLOOD_VER}-thin" "./out/toml-blood-thin" "./out/toml-blood-thin parse-batch data/locks.list 5" \
  "rust-toml-1.2-detable-thin" "./out/rtoml12-detable-thin" "./out/rtoml12-detable-thin parse-batch data/locks.list 5"
run_pair pair_parse_locks_batch_5x_rel \
  "blood-${BLOOD_VER}-rel" "./out/toml-blood-rel" "./out/toml-blood-rel parse-batch data/locks.list 5" \
  "rust-toml-1.2-detable" "./out/rtoml12-detable" "./out/rtoml12-detable parse-batch data/locks.list 5"

run_pair pair_parse_manifests_batch_20x_thin \
  "blood-${BLOOD_VER}-thin" "./out/toml-blood-thin" "./out/toml-blood-thin parse-batch data/manifests.list 20" \
  "rust-toml-1.2-detable-thin" "./out/rtoml12-detable-thin" "./out/rtoml12-detable-thin parse-batch data/manifests.list 20"
run_pair pair_parse_manifests_batch_20x_rel \
  "blood-${BLOOD_VER}-rel" "./out/toml-blood-rel" "./out/toml-blood-rel parse-batch data/manifests.list 20" \
  "rust-toml-1.2-detable" "./out/rtoml12-detable" "./out/rtoml12-detable parse-batch data/manifests.list 20"

run_pair pair_parse_rich_config_1x_thin \
  "blood-${BLOOD_VER}-thin" "./out/toml-blood-thin" "./out/toml-blood-thin parse data/rich-config.toml 1" \
  "rust-toml-1.2-detable-thin" "./out/rtoml12-detable-thin" "./out/rtoml12-detable-thin parse data/rich-config.toml 1"
run_pair pair_parse_rich_config_1x_rel \
  "blood-${BLOOD_VER}-rel" "./out/toml-blood-rel" "./out/toml-blood-rel parse data/rich-config.toml 1" \
  "rust-toml-1.2-detable" "./out/rtoml12-detable" "./out/rtoml12-detable parse data/rich-config.toml 1"

run_bb parse_zed_lock_10x \
  -n "blood-${BLOOD_VER}-rel"         "./out/toml-blood-rel parse data/locks/zed.Cargo.lock 10" \
  -n "blood-${BLOOD_VER}-o3"          "./out/toml-blood-o3 parse data/locks/zed.Cargo.lock 10" \
  -n "blood-${BLOOD_VER}-thin"        "./out/toml-blood-thin parse data/locks/zed.Cargo.lock 10" \
  -n "rust-toml-0.8"            "./out/rtoml08 parse data/locks/zed.Cargo.lock 10" \
  -n "rust-toml-0.8-ovf"        "./out/rtoml08-ovf parse data/locks/zed.Cargo.lock 10" \
  -n "rust-toml-1.2"            "./out/rtoml12 parse data/locks/zed.Cargo.lock 10" \
  -n "rust-toml-1.2-thin"       "./out/rtoml12-thin parse data/locks/zed.Cargo.lock 10" \
  -n "rust-toml-1.2-ovf"        "./out/rtoml12-ovf parse data/locks/zed.Cargo.lock 10" \
  -n "rust-toml-1.2-detable"      "./out/rtoml12-detable parse data/locks/zed.Cargo.lock 10" \
  -n "rust-toml-1.2-detable-thin" "./out/rtoml12-detable-thin parse data/locks/zed.Cargo.lock 10" \
  -n "rust-toml-1.2-detable-ovf"  "./out/rtoml12-detable-ovf parse data/locks/zed.Cargo.lock 10" \
  -n "rust-toml-edit"           "./out/rtoml-edit parse data/locks/zed.Cargo.lock 10" \
  -n "rust-basic-toml"          "./out/rbasic-toml parse data/locks/zed.Cargo.lock 10" \
  -n "rust-taplo"               "./out/rtaplo parse data/locks/zed.Cargo.lock 10" \
  -n "go-burntsushi-toml"       "./out/gtoml parse data/locks/zed.Cargo.lock 10"

run_bb parse_locks_batch_5x \
  -n "blood-${BLOOD_VER}-rel"         "./out/toml-blood-rel parse-batch data/locks.list 5" \
  -n "blood-${BLOOD_VER}-o3"          "./out/toml-blood-o3 parse-batch data/locks.list 5" \
  -n "blood-${BLOOD_VER}-thin"        "./out/toml-blood-thin parse-batch data/locks.list 5" \
  -n "rust-toml-0.8"            "./out/rtoml08 parse-batch data/locks.list 5" \
  -n "rust-toml-0.8-ovf"        "./out/rtoml08-ovf parse-batch data/locks.list 5" \
  -n "rust-toml-1.2"            "./out/rtoml12 parse-batch data/locks.list 5" \
  -n "rust-toml-1.2-thin"       "./out/rtoml12-thin parse-batch data/locks.list 5" \
  -n "rust-toml-1.2-ovf"        "./out/rtoml12-ovf parse-batch data/locks.list 5" \
  -n "rust-toml-1.2-detable"      "./out/rtoml12-detable parse-batch data/locks.list 5" \
  -n "rust-toml-1.2-detable-thin" "./out/rtoml12-detable-thin parse-batch data/locks.list 5" \
  -n "rust-toml-1.2-detable-ovf"  "./out/rtoml12-detable-ovf parse-batch data/locks.list 5" \
  -n "rust-toml-edit"           "./out/rtoml-edit parse-batch data/locks.list 5" \
  -n "rust-basic-toml"          "./out/rbasic-toml parse-batch data/locks.list 5" \
  -n "rust-taplo"               "./out/rtaplo parse-batch data/locks.list 5" \
  -n "go-burntsushi-toml"       "./out/gtoml parse-batch data/locks.list 5"

run_bb parse_manifests_batch_20x \
  -n "blood-${BLOOD_VER}-rel"         "./out/toml-blood-rel parse-batch data/manifests.list 20" \
  -n "blood-${BLOOD_VER}-o3"          "./out/toml-blood-o3 parse-batch data/manifests.list 20" \
  -n "blood-${BLOOD_VER}-thin"        "./out/toml-blood-thin parse-batch data/manifests.list 20" \
  -n "rust-toml-0.8"            "./out/rtoml08 parse-batch data/manifests.list 20" \
  -n "rust-toml-0.8-ovf"        "./out/rtoml08-ovf parse-batch data/manifests.list 20" \
  -n "rust-toml-1.2"            "./out/rtoml12 parse-batch data/manifests.list 20" \
  -n "rust-toml-1.2-thin"       "./out/rtoml12-thin parse-batch data/manifests.list 20" \
  -n "rust-toml-1.2-ovf"        "./out/rtoml12-ovf parse-batch data/manifests.list 20" \
  -n "rust-toml-1.2-detable"      "./out/rtoml12-detable parse-batch data/manifests.list 20" \
  -n "rust-toml-1.2-detable-thin" "./out/rtoml12-detable-thin parse-batch data/manifests.list 20" \
  -n "rust-toml-1.2-detable-ovf"  "./out/rtoml12-detable-ovf parse-batch data/manifests.list 20" \
  -n "rust-toml-edit"           "./out/rtoml-edit parse-batch data/manifests.list 20" \
  -n "rust-basic-toml"          "./out/rbasic-toml parse-batch data/manifests.list 20" \
  -n "rust-taplo"               "./out/rtaplo parse-batch data/manifests.list 20" \
  -n "go-burntsushi-toml"       "./out/gtoml parse-batch data/manifests.list 20"

run_bb parse_rich_config_1x \
  -n "blood-${BLOOD_VER}-rel"         "./out/toml-blood-rel parse data/rich-config.toml 1" \
  -n "blood-${BLOOD_VER}-o3"          "./out/toml-blood-o3 parse data/rich-config.toml 1" \
  -n "blood-${BLOOD_VER}-thin"        "./out/toml-blood-thin parse data/rich-config.toml 1" \
  -n "rust-toml-0.8"            "./out/rtoml08 parse data/rich-config.toml 1" \
  -n "rust-toml-0.8-ovf"        "./out/rtoml08-ovf parse data/rich-config.toml 1" \
  -n "rust-toml-1.2"            "./out/rtoml12 parse data/rich-config.toml 1" \
  -n "rust-toml-1.2-thin"       "./out/rtoml12-thin parse data/rich-config.toml 1" \
  -n "rust-toml-1.2-ovf"        "./out/rtoml12-ovf parse data/rich-config.toml 1" \
  -n "rust-toml-1.2-detable"      "./out/rtoml12-detable parse data/rich-config.toml 1" \
  -n "rust-toml-1.2-detable-thin" "./out/rtoml12-detable-thin parse data/rich-config.toml 1" \
  -n "rust-toml-1.2-detable-ovf"  "./out/rtoml12-detable-ovf parse data/rich-config.toml 1" \
  -n "rust-toml-edit"           "./out/rtoml-edit parse data/rich-config.toml 1" \
  -n "rust-taplo"               "./out/rtaplo parse data/rich-config.toml 1" \
  -n "go-burntsushi-toml"       "./out/gtoml parse data/rich-config.toml 1"

if [ "$SKIP_EDIT" = "1" ]; then
  echo "SKIP_EDIT=1; skipping CST edit bbench runs."
  echo "Raw bbench receipts written to $RAW_DIR"
  exit 0
fi

run_bb edit_config_1op_5x \
  -n "blood-${BLOOD_VER}-rel"     "./out/toml-blood-rel edit data/edit-config.toml data/edit-1.ops 5" \
  -n "blood-${BLOOD_VER}-thin"    "./out/toml-blood-thin edit data/edit-config.toml data/edit-1.ops 5" \
  -n "rust-toml-edit"       "./out/rtoml-edit edit data/edit-config.toml data/edit-1.ops 5" \
  -n "rust-toml-edit-thin"  "./out/rtoml-edit-thin edit data/edit-config.toml data/edit-1.ops 5"

run_bb edit_config_10op_3x \
  -n "blood-${BLOOD_VER}-rel"     "./out/toml-blood-rel edit data/edit-config.toml data/edit-10.ops 3" \
  -n "blood-${BLOOD_VER}-thin"    "./out/toml-blood-thin edit data/edit-config.toml data/edit-10.ops 3" \
  -n "rust-toml-edit"       "./out/rtoml-edit edit data/edit-config.toml data/edit-10.ops 3" \
  -n "rust-toml-edit-thin"  "./out/rtoml-edit-thin edit data/edit-config.toml data/edit-10.ops 3"

run_bb edit_zed_lock_1op_5x \
  -n "blood-${BLOOD_VER}-rel"     "./out/toml-blood-rel edit data/locks/zed.Cargo.lock data/edit-lock-1.ops 5" \
  -n "blood-${BLOOD_VER}-thin"    "./out/toml-blood-thin edit data/locks/zed.Cargo.lock data/edit-lock-1.ops 5" \
  -n "rust-toml-edit"       "./out/rtoml-edit edit data/locks/zed.Cargo.lock data/edit-lock-1.ops 5" \
  -n "rust-toml-edit-thin"  "./out/rtoml-edit-thin edit data/locks/zed.Cargo.lock data/edit-lock-1.ops 5"

run_bb edit_zed_lock_10op_3x \
  -n "blood-${BLOOD_VER}-rel"     "./out/toml-blood-rel edit data/locks/zed.Cargo.lock data/edit-lock-10.ops 3" \
  -n "blood-${BLOOD_VER}-thin"    "./out/toml-blood-thin edit data/locks/zed.Cargo.lock data/edit-lock-10.ops 3" \
  -n "rust-toml-edit"       "./out/rtoml-edit edit data/locks/zed.Cargo.lock data/edit-lock-10.ops 3" \
  -n "rust-toml-edit-thin"  "./out/rtoml-edit-thin edit data/locks/zed.Cargo.lock data/edit-lock-10.ops 3"

echo "Raw bbench receipts written to $RAW_DIR"