#!/bin/sh
# POSIX sh runner for the markdown benchmark suite (pkg/md vs md4c, pulldown-cmark, comrak).
#
# Required:
#   BLOOD_REPO=/path/to/blood   Checkout containing std/, pkg/ansi/, pkg/html/, pkg/md/
#                                       at commit d55636d4ce536d48b0efaa3c3886f1fe924b7641.
# Optional:
#   BLOOD_BIN=blood                     Blood compiler binary (tested with blood 0.0.13)
#   BBENCH_BIN=bbench                   bbench runner binary
#   CC=clang-23                         C compiler for md4c
#   PIN_CPU=2                           CPU core for taskset -c
#   RUNS=10 WARMUP=3                    bbench sample counts
#   MAX_LOAD=0.5                        primary bbench --max-load threshold
#   MAX_LOAD_FALLBACK=0.5               fallback if host load exceeds MAX_LOAD (0.5 fails closed)
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BLOOD_BIN=${BLOOD_BIN:-blood}
BBENCH_BIN=${BBENCH_BIN:-bbench}
CC=${CC:-clang-23}
PIN_CPU=${PIN_CPU:-2}
RUNS=${RUNS:-10}
WARMUP=${WARMUP:-3}
MAX_LOAD=${MAX_LOAD:-0.5}
MAX_LOAD_FALLBACK=${MAX_LOAD_FALLBACK:-0.5}
OUT_DIR=${OUT_DIR:-"$DIR/out"}
BUILD_DIR=${BUILD_DIR:-"$DIR/build"}
DATA_DIR=${DATA_DIR:-"$DIR/data/generated"}
RAW_DIR="$DATA_DIR/raw"
DB_DIR=${DB_DIR:-"$DIR/.blood-db-markdown"}
RUNS_DIR="$OUT_DIR/runs"

if [ -z "${BLOOD_REPO:-}" ] || [ ! -d "$BLOOD_REPO/pkg/md" ]; then
    echo "error: set BLOOD_REPO to a blood checkout containing std/, pkg/ansi/, pkg/html/, pkg/md/" >&2
    exit 2
fi

export LC_ALL=C
export BLOOD_CPU=x86-64-v3
export BLOOD_JOBS=${BLOOD_JOBS:-3}
export RUSTFLAGS="-C target-cpu=x86-64-v3"

mkdir -p "$OUT_DIR" "$BUILD_DIR/vendor" "$RAW_DIR" "$RUNS_DIR"

echo "==> [1/4] Fetching and assembling pinned public Markdown corpora..."
fetch_checked() {
    name="$1"; url="$2"; want="$3"
    dest="$RAW_DIR/$name"
    if [ ! -f "$dest" ]; then
        curl -sfL "$url" -o "$dest"
    fi
    got=$(sha256sum "$dest" | awk '{print $1}')
    if [ "$got" != "$want" ]; then
        echo "error: SHA-256 mismatch for $name: got=$got want=$want" >&2
        exit 1
    fi
}

fetch_checked "rust_1.85.0_RELEASES.md" "https://raw.githubusercontent.com/rust-lang/rust/1.85.0/RELEASES.md" "7d6a1892e6ecf23f5cb5056f57e6db0ba0be95915843f69d663e403a80fa4c61"
fetch_checked "node_v22.14.0_CHANGELOG_V22.md" "https://raw.githubusercontent.com/nodejs/node/v22.14.0/doc/changelogs/CHANGELOG_V22.md" "b287c0c8e7712e8e8ce4d41b387540ff01bc8ab55d0651b91fa9c3d3825e90b4"
fetch_checked "node_v22.14.0_CHANGELOG_V20.md" "https://raw.githubusercontent.com/nodejs/node/v22.14.0/doc/changelogs/CHANGELOG_V20.md" "92f66acde6895fbdbbaf6ddf4debe54c27334bbe7dab09d60b022959d388cce2"
fetch_checked "cargo_0.86.0_CHANGELOG.md" "https://raw.githubusercontent.com/rust-lang/cargo/0.86.0/CHANGELOG.md" "f66cd9d4b25fc9635f545e2ca0961bc3d190df0c95b2c8766792794da3c6021d"
fetch_checked "node_v22.14.0_fs.md" "https://raw.githubusercontent.com/nodejs/node/v22.14.0/doc/api/fs.md" "e3d3f53503aa16aa72bfee4f9e14a43cdec61b9b7a4a2d303624dbec7761adea"
fetch_checked "ruff_0.9.7_CHANGELOG.md" "https://raw.githubusercontent.com/astral-sh/ruff/0.9.7/CHANGELOG.md" "b6cf48856623a419610f5a96a74a4735acc7338abb867251a13e01849c181d54"
fetch_checked "gfm_spec_0.29.0.gfm.14.txt" "https://raw.githubusercontent.com/github/cmark-gfm/0.29.0.gfm.14/test/spec.txt" "7d8e5814befec287ac116786d81ff14e0adc9b13295b4494649e995408fd871c"
fetch_checked "cm_spec_0.31.2.txt" "https://raw.githubusercontent.com/commonmark/commonmark-spec/0.31.2/spec.txt" "257c41ad946f7a1414a499aca402a1aa8fdac3678532266611348c1cf54f4b80"
fetch_checked "node_v22.14.0_crypto.md" "https://raw.githubusercontent.com/nodejs/node/v22.14.0/doc/api/crypto.md" "ccd599b27df99c7a52add5515e66c5a971cbbd74fa27f29adca48cd9a6324b2e"
fetch_checked "node_v22.14.0_stream.md" "https://raw.githubusercontent.com/nodejs/node/v22.14.0/doc/api/stream.md" "edfd61d554e94406479701f101f84a93fb1f9d2c1698a78332b32954642d3952"
fetch_checked "ripgrep_14.1.1_CHANGELOG.md" "https://raw.githubusercontent.com/BurntSushi/ripgrep/14.1.1/CHANGELOG.md" "d60f8cf2583aa295378437ca8856246991107a2c24aec62e329ef6a016bb84f4"
fetch_checked "ripgrep_14.1.1_GUIDE.md" "https://raw.githubusercontent.com/BurntSushi/ripgrep/14.1.1/GUIDE.md" "9dd96f163700ab5b41296cef3555b535c80c19e2ea25c7925c21b133d96d9537"
fetch_checked "md4c_v0.6.0_README.md" "https://raw.githubusercontent.com/mity/md4c/v0.6.0/README.md" "d41d56bff54ca8aa9b3fd6635fd305a1b82a82d8089cfb468c3b0800331347f6"
fetch_checked "pulldown_0.13.6_README.md" "https://raw.githubusercontent.com/pulldown-cmark/pulldown-cmark/v0.13.6/README.md" "83c86a8d5c92c4d033667da29bc16288cdf6ba855cb8368f296bd35d49eb163d"
fetch_checked "rust_1.85.0_README.md" "https://raw.githubusercontent.com/rust-lang/rust/1.85.0/README.md" "0f0d7a250d44e4f69929d45a1128d7ec341a4291ffc0c0a9686344cc46d8dedf"
fetch_checked "cm_spec_0.31.2.json" "https://spec.commonmark.org/0.31.2/spec.json" "d431b29d97b6f73e69d547109cf5081578fac931e72afe95639ebe766c1b2a20"
cp "$RAW_DIR/cm_spec_0.31.2.json" "$DATA_DIR/cm_spec_0.31.2.json"

repeat_file_nl() {
    rf_src="$1"; rf_n="$2"; rf_dst="$3"; rf_i=1
    : > "$rf_dst"
    while [ "$rf_i" -le "$rf_n" ]; do
        if [ "$rf_i" -gt 1 ]; then printf '\n' >> "$rf_dst"; fi
        cat "$rf_src" >> "$rf_dst"
        rf_i=$((rf_i + 1))
    done
}
repeat_file_nl "$RAW_DIR/cm_spec_0.31.2.txt" 20 "$DATA_DIR/cm_spec_20x.md"
repeat_file_nl "$RAW_DIR/gfm_spec_0.29.0.gfm.14.txt" 16 "$DATA_DIR/gfm_spec_16x.md"
: > "$DATA_DIR/real_docs.md"
first_doc=1
for n in \
    rust_1.85.0_RELEASES.md \
    node_v22.14.0_CHANGELOG_V22.md \
    node_v22.14.0_CHANGELOG_V20.md \
    cargo_0.86.0_CHANGELOG.md \
    node_v22.14.0_fs.md \
    ruff_0.9.7_CHANGELOG.md \
    gfm_spec_0.29.0.gfm.14.txt \
    cm_spec_0.31.2.txt \
    node_v22.14.0_crypto.md \
    node_v22.14.0_stream.md \
    ripgrep_14.1.1_CHANGELOG.md \
    ripgrep_14.1.1_GUIDE.md \
    md4c_v0.6.0_README.md \
    pulldown_0.13.6_README.md \
    rust_1.85.0_README.md
do
    if [ "$first_doc" -eq 0 ]; then printf '\n' >> "$DATA_DIR/real_docs.md"; fi
    first_doc=0
    cat "$RAW_DIR/$n" >> "$DATA_DIR/real_docs.md"
    if [ ! -s "$RAW_DIR/$n" ] || [ "$(tail -c 1 "$RAW_DIR/$n" | wc -l | tr -d ' ')" -eq 0 ]; then
        printf '\n' >> "$DATA_DIR/real_docs.md"
    fi
done

echo "==> [2/4] Building Blood harness and C/Rust rivals (x86-64-v3)..."
if [ ! -d "$BUILD_DIR/vendor/md4c" ]; then
    git clone --depth 1 --branch v0.6.0 https://github.com/mity/md4c.git "$BUILD_DIR/vendor/md4c"
fi

"$CC" -O3 -DNDEBUG -march=x86-64-v3 -I"$BUILD_DIR/vendor/md4c/src" \
    "$DIR/c/main.c" "$BUILD_DIR/vendor/md4c/src/md4c.c" "$BUILD_DIR/vendor/md4c/src/md4c-html.c" "$BUILD_DIR/vendor/md4c/src/entity.c" \
    -o "$OUT_DIR/md_md4c_rel"
"$CC" -O3 -DNDEBUG -march=x86-64-v3 -flto=thin -fuse-ld=lld -I"$BUILD_DIR/vendor/md4c/src" \
    "$DIR/c/main.c" "$BUILD_DIR/vendor/md4c/src/md4c.c" "$BUILD_DIR/vendor/md4c/src/md4c-html.c" "$BUILD_DIR/vendor/md4c/src/entity.c" \
    -o "$OUT_DIR/md_md4c_thin"

for spec in "rust-pulldown:md_pulldown" "rust-pulldown-simd:md_pulldown_simd" "rust-comrak:md_comrak"; do
    crate=${spec%%:*}; bin=${spec#*:}
    (cd "$DIR/$crate" && cargo build --release --locked && cargo build --profile release-thin --locked)
    cp "$DIR/$crate/target/release/$bin" "$OUT_DIR/${bin}_rel"
    cp "$DIR/$crate/target/release-thin/$bin" "$OUT_DIR/${bin}_thin"
done

WS_DIR="$BUILD_DIR/ws"
rm -rf "$WS_DIR" "$DB_DIR"
mkdir -p "$WS_DIR/pkg"
cp -a "$BLOOD_REPO/std" "$WS_DIR/std"
cp -a "$BLOOD_REPO/pkg/ansi" "$WS_DIR/pkg/ansi"
cp -a "$BLOOD_REPO/pkg/html" "$WS_DIR/pkg/html"
cp -a "$BLOOD_REPO/pkg/md" "$WS_DIR/pkg/md"
cp -a "$DIR/blood" "$WS_DIR/md_bench"
cat > "$WS_DIR/workspace.blood" <<'EOF'
Workspace {
    members: ["std", "pkg/ansi", "pkg/html", "pkg/md", "md_bench"]
}
EOF
(
    cd "$WS_DIR"
    "$BLOOD_BIN" --db "$DB_DIR" load .
    "$BLOOD_BIN" --db "$DB_DIR" check md_bench
    "$BLOOD_BIN" --db "$DB_DIR" lint md_bench
    BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$BLOOD_BIN" --db "$DB_DIR" test pkg/md/
    "$BLOOD_BIN" --db "$DB_DIR" build --release md_bench.main -o "$OUT_DIR/md_blood_rel"
    "$BLOOD_BIN" --db "$DB_DIR" build --release --lto=thin md_bench.main -o "$OUT_DIR/md_blood_thin"
)

echo "==> [3/4] Checking %zmm ISA and output parity..."
for b in md_blood_rel md_blood_thin md_md4c_rel md_md4c_thin md_pulldown_rel md_pulldown_thin md_pulldown_simd_rel md_pulldown_simd_thin md_comrak_rel md_comrak_thin; do
    z=$(objdump -d "$OUT_DIR/$b" | grep -c '%zmm' || true)
    printf "  %-24s zmm=%d\n" "$b" "$z"
    case "$b" in
        md_comrak_*) ;; # Runtime-dispatched AVX-512 in memchr-n / fearless_simd
        *) if [ "$z" -ne 0 ]; then echo "error: unexpected %zmm in $b" >&2; exit 1; fi ;;
    esac
done
python3 "$DIR/data/verify.py" "$OUT_DIR" "$DATA_DIR"

echo "==> [4/4] Running bbench (order=abba, runs=$RUNS, warmup=$WARMUP, pin=$PIN_CPU)..."
run_bb() {
    name="$1"; shift
    if taskset -c "$PIN_CPU" "$BBENCH_BIN" --hw --lock --order abba --runs "$RUNS" --warmup "$WARMUP" --max-load "$MAX_LOAD" --json "$RUNS_DIR/${name}.json" --markdown "$RUNS_DIR/${name}.md" "$@"; then
        :
    else
        rc=$?
        if [ "$rc" -eq 2 ] && [ "$MAX_LOAD_FALLBACK" != "$MAX_LOAD" ]; then
            taskset -c "$PIN_CPU" "$BBENCH_BIN" --hw --lock --order abba --runs "$RUNS" --warmup "$WARMUP" --max-load "$MAX_LOAD_FALLBACK" --json "$RUNS_DIR/${name}.json" --markdown "$RUNS_DIR/${name}.md" "$@"
        else
            exit "$rc"
        fi
    fi
}

run_bb aa_control_real_docs_cm \
    --bin "$OUT_DIR/md_blood_thin" --bin "$OUT_DIR/md_blood_thin" \
    -n blood-thin-a "$OUT_DIR/md_blood_thin commonmark $DATA_DIR/real_docs.md" \
    -n blood-thin-b "$OUT_DIR/md_blood_thin commonmark $DATA_DIR/real_docs.md"

for spec in "cm_spec_20x:commonmark:cm_spec_20x.md" "real_docs_cm:commonmark:real_docs.md" "gfm_spec_16x:gfm:gfm_spec_16x.md" "real_docs_gfm:gfm:real_docs.md"; do
    wname=${spec%%:*}; rest=${spec#*:}; mode=${rest%%:*}; file=${rest#*:}
    run_bb "$wname" --no-verify \
        --bin "$OUT_DIR/md_blood_rel" --bin "$OUT_DIR/md_blood_thin" \
        --bin "$OUT_DIR/md_md4c_rel" --bin "$OUT_DIR/md_md4c_thin" \
        --bin "$OUT_DIR/md_pulldown_rel" --bin "$OUT_DIR/md_pulldown_thin" \
        --bin "$OUT_DIR/md_pulldown_simd_rel" --bin "$OUT_DIR/md_pulldown_simd_thin" \
        --bin "$OUT_DIR/md_comrak_rel" --bin "$OUT_DIR/md_comrak_thin" \
        -n blood-rel "$OUT_DIR/md_blood_rel $mode $DATA_DIR/$file" \
        -n blood-thin "$OUT_DIR/md_blood_thin $mode $DATA_DIR/$file" \
        -n md4c-rel "$OUT_DIR/md_md4c_rel $mode $DATA_DIR/$file" \
        -n md4c-thin "$OUT_DIR/md_md4c_thin $mode $DATA_DIR/$file" \
        -n pulldown-rel "$OUT_DIR/md_pulldown_rel $mode $DATA_DIR/$file" \
        -n pulldown-thin "$OUT_DIR/md_pulldown_thin $mode $DATA_DIR/$file" \
        -n pulldown-simd-rel "$OUT_DIR/md_pulldown_simd_rel $mode $DATA_DIR/$file" \
        -n pulldown-simd-thin "$OUT_DIR/md_pulldown_simd_thin $mode $DATA_DIR/$file" \
        -n comrak-rel "$OUT_DIR/md_comrak_rel $mode $DATA_DIR/$file" \
        -n comrak-thin "$OUT_DIR/md_comrak_thin $mode $DATA_DIR/$file"
done

run_bb real_docs_blood_modes --no-verify \
    --bin "$OUT_DIR/md_blood_rel" --bin "$OUT_DIR/md_blood_thin" \
    --bin "$OUT_DIR/md_blood_rel" --bin "$OUT_DIR/md_blood_thin" \
    --bin "$OUT_DIR/md_blood_rel" --bin "$OUT_DIR/md_blood_thin" \
    --bin "$OUT_DIR/md_blood_rel" --bin "$OUT_DIR/md_blood_thin" \
    -n blood-rel-cm "$OUT_DIR/md_blood_rel commonmark $DATA_DIR/real_docs.md" \
    -n blood-thin-cm "$OUT_DIR/md_blood_thin commonmark $DATA_DIR/real_docs.md" \
    -n blood-rel-gfm "$OUT_DIR/md_blood_rel gfm $DATA_DIR/real_docs.md" \
    -n blood-thin-gfm "$OUT_DIR/md_blood_thin gfm $DATA_DIR/real_docs.md" \
    -n blood-rel-plain "$OUT_DIR/md_blood_rel plain $DATA_DIR/real_docs.md" \
    -n blood-thin-plain "$OUT_DIR/md_blood_thin plain $DATA_DIR/real_docs.md" \
    -n blood-rel-ansi "$OUT_DIR/md_blood_rel ansi $DATA_DIR/real_docs.md" \
    -n blood-thin-ansi "$OUT_DIR/md_blood_thin ansi $DATA_DIR/real_docs.md"

echo "Done. Raw bbench receipts written to $RUNS_DIR/"
