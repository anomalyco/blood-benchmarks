#!/usr/bin/env sh
# Reproducible runner for the `regex` benchmark suite (Blood `pkg/regex` vs Rust `regex`,
# C `pcre2` JIT, and Go `regexp` on pathological scaling).
#
# Usage:
#   BLOOD_SRC=/path/to/blood ./run.sh
#
# Optional environment variables:
#   BLOOD_BIN      Path to `blood` compiler (default: `blood`)
#   BBENCH_BIN     Path to `bbench` runner (default: `bbench`)
#   CC             C compiler for PCRE2 + C harness (default: `clang-23`)
#   CPU_CORE       Single core index for `taskset -c` (default: `2`)
#   RUNS           Timed runs per pair (default: `10`)
#   WARMUP         Warmup runs per pair (default: `3`)
#   MAX_LOAD       Max 1-minute load average gate (default: `0.5`)
#   OUT_DIR        Output directory for raw bbench JSONs (default: `./out/raw`)
#   KEEP_WORK      Set to `1` to keep temporary build artifacts under `./ws`
set -eu

export LC_ALL=C
export BLOOD_CPU="${BLOOD_CPU:-x86-64-v3}"
export BLOOD_JOBS="${BLOOD_JOBS:-3}"

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
BLOOD_BIN="${BLOOD_BIN:-blood}"
BBENCH_BIN="${BBENCH_BIN:-bbench}"
CC="${CC:-clang-23}"
CPU_CORE="${CPU_CORE:-2}"
RUNS="${RUNS:-10}"
WARMUP="${WARMUP:-3}"
MAX_LOAD="${MAX_LOAD:-0.5}"
OUT_DIR="${OUT_DIR:-$SCRIPT_DIR/out/raw}"
DATA_DIR="$SCRIPT_DIR/data"
BIN_DIR="$SCRIPT_DIR/out/bin"
WS_DIR="$SCRIPT_DIR/ws"
DB_DIR="$SCRIPT_DIR/.blood-db"

REBAR_COMMIT="463d00f31887e84c38467805b9e3122c314b9521"
EN_URL="https://raw.githubusercontent.com/BurntSushi/rebar/${REBAR_COMMIT}/benchmarks/haystacks/opensubtitles/en-sampled.txt"
EN_SHA="0d40805f6d02c8fe02bd75945b98911891f707e8ecb939e018446858065d76ea"
SRC_URL="https://raw.githubusercontent.com/BurntSushi/rebar/${REBAR_COMMIT}/benchmarks/haystacks/rust-src-tools-3b0d4813.txt"
SRC_SHA="7d43cc8dfd053b083b809bd7ce7d4a074f2fd24a6b7ec38908b3966f3324fa36"
PCRE2_VER="10.50"
PCRE2_URL="https://github.com/PCRE2Project/pcre2/releases/download/pcre2-${PCRE2_VER}/pcre2-${PCRE2_VER}.tar.gz"
PCRE2_SHA="6b82c13aec938cc8187e31d067277160ebd2262524c3ecd2dbf392511d623e4d"

if [ -z "${BLOOD_SRC:-}" ]; then
    echo "error: set BLOOD_SRC to a checkout of anomalyco/blood (tag v0.0.14 or later, providing std/ and pkg/regex/)" >&2
    exit 2
fi
if [ ! -d "$BLOOD_SRC/std" ] || [ ! -d "$BLOOD_SRC/pkg/regex" ] || [ ! -d "$BLOOD_SRC/pkg/verify" ]; then
    echo "error: BLOOD_SRC must contain std/, pkg/regex/, and pkg/verify/" >&2
    exit 2
fi

mkdir -p "$DATA_DIR" "$BIN_DIR" "$OUT_DIR"

fetch_verified() {
    url="$1"
    dest="$2"
    want="$3"
    if [ ! -f "$dest" ]; then
        curl -fsSL "$url" -o "$dest"
    fi
    got="$(sha256sum "$dest" | awk '{print $1}')"
    if [ "$got" != "$want" ]; then
        echo "error: SHA-256 mismatch for $dest: got $got, want $want" >&2
        exit 1
    fi
}

echo "==> Fetching pinned corpora"
fetch_verified "$EN_URL" "$DATA_DIR/en-sampled.txt" "$EN_SHA"
fetch_verified "$SRC_URL" "$DATA_DIR/rust-src-tools.txt" "$SRC_SHA"
repeat_str() {
    rs_s="$1"; rs_n="$2"; rs_i=0
    while [ "$rs_i" -lt "$rs_n" ]; do
        printf '%s' "$rs_s"
        rs_i=$((rs_i + 1))
    done
}

sh_quote() {
    case "$1" in
        '') printf "''" ;;
        *[!a-zA-Z0-9_@%+=:,./-]*)
            printf "'%s'" "$(printf '%s\n' "$1" | sed "s/'/'\\\\''/g")"
            ;;
        *) printf '%s' "$1" ;;
    esac
}

for n in 20 25 30 50 100; do
    if [ ! -f "$DATA_DIR/a${n}.txt" ]; then
        repeat_str a "$n" > "$DATA_DIR/a${n}.txt"
    fi
done

echo "==> Building Blood pkg/regex harness (--release and --release --lto=thin)"
rm -rf "$WS_DIR" "$DB_DIR"
mkdir -p "$WS_DIR/pkg" "$WS_DIR/regex_bench"
cp -al "$BLOOD_SRC/std" "$WS_DIR/std" 2>/dev/null || cp -a "$BLOOD_SRC/std" "$WS_DIR/std"
cp -al "$BLOOD_SRC/pkg/regex" "$WS_DIR/pkg/regex" 2>/dev/null || cp -a "$BLOOD_SRC/pkg/regex" "$WS_DIR/pkg/regex"
cp -al "$BLOOD_SRC/pkg/verify" "$WS_DIR/pkg/verify" 2>/dev/null || cp -a "$BLOOD_SRC/pkg/verify" "$WS_DIR/pkg/verify"
cp "$SCRIPT_DIR/blood/package.blood" "$SCRIPT_DIR/blood/main.blood" "$WS_DIR/regex_bench/"
cat > "$WS_DIR/workspace.blood" <<'EOF'
Workspace {
    members: ["std", "pkg/regex", "pkg/verify", "regex_bench"]
}
EOF
(
    cd "$WS_DIR"
    "$BLOOD_BIN" --db "$DB_DIR" load .
    "$BLOOD_BIN" --db "$DB_DIR" check regex_bench/
    "$BLOOD_BIN" --db "$DB_DIR" lint regex_bench/
    "$BLOOD_BIN" --db "$DB_DIR" build --release regex_bench.main -o "$BIN_DIR/blood-rel"
    "$BLOOD_BIN" --db "$DB_DIR" build --release --lto=thin regex_bench.main -o "$BIN_DIR/blood-thin"
)

echo "==> Building Rust regex harness (x86-64-v3, release and release-thin)"
(
    cd "$SCRIPT_DIR/rust"
    RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --release --locked
    RUSTFLAGS="-C target-cpu=x86-64-v3" cargo build --profile release-thin --locked
    cp target/release/regex-bench-rust "$BIN_DIR/rust-rel"
    cp target/release-thin/regex-bench-rust "$BIN_DIR/rust-thin"
)

echo "==> Building PCRE2 ${PCRE2_VER} static library + C harness (${CC} -O3 -march=x86-64-v3, JIT)"
PCRE2_SRC="$SCRIPT_DIR/pcre2-src"
PCRE2_INST="$SCRIPT_DIR/pcre2-install"
mkdir -p "$PCRE2_SRC"
fetch_verified "$PCRE2_URL" "$PCRE2_SRC/pcre2-${PCRE2_VER}.tar.gz" "$PCRE2_SHA"
if [ ! -f "$PCRE2_INST/lib/libpcre2-8.a" ]; then
    tar xzf "$PCRE2_SRC/pcre2-${PCRE2_VER}.tar.gz" -C "$PCRE2_SRC"
    (
        cd "$PCRE2_SRC/pcre2-${PCRE2_VER}"
        CC="$CC" CFLAGS="-O3 -march=x86-64-v3" ./configure \
            --prefix="$PCRE2_INST" \
            --disable-shared --enable-static \
            --enable-pcre2-8 --disable-pcre2-16 --disable-pcre2-32 \
            --enable-jit \
            --disable-pcre2grep-libz --disable-pcre2grep-libbz2 \
            --disable-pcre2test-libedit --disable-pcre2test-libreadline >/dev/null
        make -j"$BLOOD_JOBS" >/dev/null
        make install >/dev/null
    )
fi
"$CC" -O3 -march=x86-64-v3 -I"$PCRE2_INST/include" \
    "$SCRIPT_DIR/pcre2/main.c" "$PCRE2_INST/lib/libpcre2-8.a" \
    -o "$BIN_DIR/pcre2-rel"

if command -v go >/dev/null 2>&1; then
    echo "==> Building Go regexp harness (GOAMD64=v3, pathological reference)"
    (
        cd "$SCRIPT_DIR/go"
        GOAMD64=v3 go build -o "$BIN_DIR/go-rel" .
    )
fi

echo "==> Checking 0 %zmm on Blood, Rust, and PCRE2 binaries"
for b in blood-rel blood-thin rust-rel rust-thin pcre2-rel; do
    zmm="$(objdump -d "$BIN_DIR/$b" | grep -c '%zmm' || true)"
    echo "  $b: %zmm = $zmm"
    if [ "$zmm" -ne 0 ]; then
        echo "error: unexpected %zmm instructions in $b" >&2
        exit 1
    fi
done

echo "==> Running BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 sanity check"
BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$BIN_DIR/blood-rel" find_all 'Sherlock' "$DATA_DIR/en-sampled.txt" 1 >/dev/null
BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$BIN_DIR/blood-rel" find_all '\w+ing\b' "$DATA_DIR/en-sampled.txt" 1 >/dev/null
BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$BIN_DIR/blood-rel" find_all '[0-9]{4}-[0-9]{2}-[0-9]{2}' "$DATA_DIR/rust-src-tools.txt" 1 >/dev/null

run_pair() {
    tag="$1"; na="$2"; ca="$3"; nb="$4"; cb="$5"; r="${6:-$RUNS}"; w="${7:-$WARMUP}"
    echo "==> $tag (runs=$r warmup=$w)"
    taskset -c "$CPU_CORE" "$BBENCH_BIN" \
        --hw --lock --order abba --runs "$r" --warmup "$w" \
        --max-load "$MAX_LOAD" \
        --json "$OUT_DIR/${tag}.json" \
        -n "$na" "$ca" -n "$nb" "$cb"
}

F_EN="$DATA_DIR/en-sampled.txt"
F_SRC="$DATA_DIR/rust-src-tools.txt"

run_pair "aa_control__literal_sherlock" \
    "blood-thin-a" "$BIN_DIR/blood-thin find_all Sherlock $F_EN 1000" \
    "blood-thin-b" "$BIN_DIR/blood-thin find_all Sherlock $F_EN 1000"

bench_workload() {
    wname="$1"; pat="$2"; file="$3"; iters="$4"
    qp="$(sh_quote "$pat")"
    run_pair "${wname}__rust_rel_vs_blood_rel" \
        "rust-rel"   "$BIN_DIR/rust-rel find_all $qp $file $iters" \
        "blood-rel"  "$BIN_DIR/blood-rel find_all $qp $file $iters"
    run_pair "${wname}__rust_rel_vs_blood_thin" \
        "rust-rel"   "$BIN_DIR/rust-rel find_all $qp $file $iters" \
        "blood-thin" "$BIN_DIR/blood-thin find_all $qp $file $iters"
    run_pair "${wname}__rust_thin_vs_blood_thin" \
        "rust-thin"  "$BIN_DIR/rust-thin find_all $qp $file $iters" \
        "blood-thin" "$BIN_DIR/blood-thin find_all $qp $file $iters"
    run_pair "${wname}__pcre2_jit_vs_blood_thin" \
        "pcre2-jit"  "$BIN_DIR/pcre2-rel jit_find_all $qp $file $iters" \
        "blood-thin" "$BIN_DIR/blood-thin find_all $qp $file $iters"
}

bench_workload "literal_sherlock" 'Sherlock' "$F_EN" 1000
bench_workload "alt7_names"       'Sherlock|Holmes|Watson|Irene|Adler|Inspector|Lestrade' "$F_EN" 300
bench_workload "ci_sherlock"      '(?i)sherlock' "$F_EN" 200
bench_workload "word_ing"         '\w+ing\b' "$F_EN" 40
bench_workload "email_src"        '[\w.+-]+@[\w-]+\.[\w.-]+' "$F_SRC" 10
bench_workload "date_iso"         '[0-9]{4}-[0-9]{2}-[0-9]{2}' "$F_SRC" 25
bench_workload "bounded_dot"      'Sherlock.{0,20}Holmes' "$F_EN" 250
bench_workload "quoted_str"       '"[^"]{0,30}"' "$F_SRC" 15

# Diagnostic ASCII/bytes mode for (?i)sherlock
run_pair "diag_ci_ascii__rust_rel_vs_blood_rel" \
    "rust-rel-bytes"  "$BIN_DIR/rust-rel bytes_find_all '(?i)sherlock' $F_EN 1000" \
    "blood-rel-bytes" "$BIN_DIR/blood-rel bytes_find_all '(?i)sherlock' $F_EN 1000"
run_pair "diag_ci_ascii__rust_rel_vs_blood_thin" \
    "rust-rel-bytes"   "$BIN_DIR/rust-rel bytes_find_all '(?i)sherlock' $F_EN 1000" \
    "blood-thin-bytes" "$BIN_DIR/blood-thin bytes_find_all '(?i)sherlock' $F_EN 1000"
run_pair "diag_ci_ascii__pcre2_jit_vs_blood_thin" \
    "pcre2-jit-bytes"  "$BIN_DIR/pcre2-rel jit_bytes_find_all '(?i)sherlock' $F_EN 1000" \
    "blood-thin-bytes" "$BIN_DIR/blood-thin bytes_find_all '(?i)sherlock' $F_EN 1000"

# Pathological backtracking check: a?^25 a^25 on a^25
PAT25="$(repeat_str 'a?' 25)$(repeat_str 'a' 25)"
run_pair "pathological_a25__rust_rel_vs_blood_rel" \
    "rust-rel"  "$BIN_DIR/rust-rel find_all '$PAT25' $DATA_DIR/a25.txt 200000" \
    "blood-rel" "$BIN_DIR/blood-rel find_all '$PAT25' $DATA_DIR/a25.txt 200000"
run_pair "pathological_a25__rust_rel_vs_blood_thin" \
    "rust-rel"   "$BIN_DIR/rust-rel find_all '$PAT25' $DATA_DIR/a25.txt 200000" \
    "blood-thin" "$BIN_DIR/blood-thin find_all '$PAT25' $DATA_DIR/a25.txt 200000"
if [ -x "$BIN_DIR/go-rel" ]; then
    run_pair "pathological_a25__go_rel_vs_blood_thin" \
        "go-rel"     "$BIN_DIR/go-rel find_all '$PAT25' $DATA_DIR/a25.txt 20000" \
        "blood-thin" "$BIN_DIR/blood-thin find_all '$PAT25' $DATA_DIR/a25.txt 20000"
fi

for n in 20 25 30 50 100; do
    PATN="$(repeat_str 'a?' "$n")$(repeat_str 'a' "$n")"
    run_pair "pathological_scale_n${n}__rust_rel_vs_blood_thin" \
        "rust-rel"   "$BIN_DIR/rust-rel find_all '$PATN' $DATA_DIR/a${n}.txt 100000" \
        "blood-thin" "$BIN_DIR/blood-thin find_all '$PATN' $DATA_DIR/a${n}.txt 100000" \
        5 1
done

echo "==> Done. Raw bbench JSONs written to $OUT_DIR"
