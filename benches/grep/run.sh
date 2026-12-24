#!/bin/sh
# Reproducible POSIX sh wrapper for benches/grep (bgrep vs ripgrep 16.0.0).
#
# Quick offline self-test (uses any rg/bgrep on PATH, or RG_BIN/BGREP_BIN):
#   sh benches/grep/run.sh --smoke
#
# Full run (downloads & SHA-256-verifies Linux 6.12, 1 GB OpenSubtitles en.txt,
# and ripgrep 16.0.0; builds rg-v3, rg-native, and bgrep-v3):
#   BLOOD=/path/to/blood sh benches/grep/run.sh
#
# Environment knobs:
#   BLOOD=blood                    Blood compiler binary (v0.0.21)
#   BLOOD_SRC=                     Optional local anomalyco/blood checkout
#   ALLOW_UNPINNED_SRC=0           Set 1 to allow BLOOD_SRC != pinned commit
#   BLOOD_CC=clang                 C compiler for blood build (if needed)
#   BLOOD_JOBS=4                   Parallel Blood compiler jobs
#   BGREP_BIN=                     Optional prebuilt bgrep-v3 binary
#   INCLUDE_BGREP_NATIVE=0         Set 1 to also build bgrep-native (BLOOD_CPU=native)
#   RG_MUSL_BIN=                   Optional prebuilt ripgrep 16.0.0 musl binary
#   RG_V3_BIN=                     Optional prebuilt ripgrep 16.0.0 x86-64-v3 binary
#   RG_NATIVE_BIN=                 Optional prebuilt ripgrep 16.0.0 native binary
#   SKIP_CARGO_RG=0                Set 1 to skip building rg-v3 and rg-native
#   DATA_DIR=benches/grep/data     Corpus cache directory
#   OUT_DIR=benches/grep/out       Output and built-binary directory
#   MODES=t1,default               Comma-separated modes (t1, default)
#   SUBSET=all                     all | core18 | extra
#   RUNS=10                        Timed rounds per case
#   WARMUP=2                       Warmup rounds per case
#   MAX_LOAD=0.5                   Pre-mode load_1m quiet gate
#   PIN_CPU=2                      CPU for pinned t1 child (Linux; -1 disables)
#   DRAIN_CPU=3                    CPU for pipe drainer (Linux; -1 disables)
#   LOCK_FILE=/tmp/blood-grep.lock Exclusive flock path
#   PMU=1                          Collect 1-shot perf_event_open counters (Linux)
set -eu

DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BLOOD_REPO="${BLOOD_REPO:-https://github.com/anomalyco/blood.git}"
BLOOD_TAG="v0.0.21"
BLOOD_COMMIT="37743b769c9addf5c6ed0357caede6d6e8979992"

RG_VERSION="16.0.0"
RG_MUSL_TAR="ripgrep-${RG_VERSION}-x86_64-unknown-linux-musl.tar.gz"
RG_MUSL_URL="https://github.com/BurntSushi/ripgrep/releases/download/${RG_VERSION}/${RG_MUSL_TAR}"
RG_MUSL_SHA256="54268ab4643c00a290a29b0086066d64b3f56236dd805ec64629a86f9bd29fd0"

LINUX_TAR="linux-6.12.tar.xz"
LINUX_URL="https://cdn.kernel.org/pub/linux/kernel/v6.x/${LINUX_TAR}"
LINUX_SHA256="b1a2562be56e42afb3f8489d4c2a7ac472ac23098f1ef1c1e40da601f54625eb"

SUBS_URL="https://object.pouta.csc.fi/OPUS-OpenSubtitles/v2016/mono/en.txt.gz"
SUBS_BYTES="1000000000"
SUBS_SHA256="5631cfa8c1980c75ce5108161a515511255042789b1eb6a388b8c7ba47c98197"

OUT_DIR="${OUT_DIR:-$DIR/out}"
BIN_DIR="$OUT_DIR/bin"
DATA_DIR="${DATA_DIR:-$DIR/data}"
CC_BIN="${CC:-cc}"

mkdir -p "$BIN_DIR"

echo "==> Compiling pmu_spawn" >&2
"$CC_BIN" -O2 -Wall -Wextra -o "$BIN_DIR/pmu_spawn" "$DIR/pmu_spawn.c"

if [ "${1:-}" = "--smoke" ]; then
    shift
    RG_SMOKE="${RG_BIN:-$(command -v rg || true)}"
    if [ -z "$RG_SMOKE" ]; then
        echo "error: --smoke requires rg on PATH or RG_BIN=/path/to/rg" >&2
        exit 2
    fi
    BG_SMOKE="${BGREP_BIN:-$(command -v bgrep || true)}"
    if [ -z "$BG_SMOKE" ]; then
        BG_SMOKE="$RG_SMOKE"
        echo "note: bgrep not found; running --smoke self-check with rg vs rg" >&2
    fi
    exec python3 -B "$DIR/run_grep.py" \
        --smoke \
        --spawner "$BIN_DIR/pmu_spawn" \
        --arm "bgrep=$BG_SMOKE" \
        --arm "rg=$RG_SMOKE" \
        --runs 2 \
        --warmup 0 \
        --aa-control \
        --out "$OUT_DIR/smoke.json" \
        --report "$OUT_DIR/smoke.md" \
        "$@"
fi

verify_sha256() {
    file="$1"
    expected="$2"
    actual=$(sha256sum "$file" | awk '{print $1}')
    if [ "$actual" != "$expected" ]; then
        echo "error: SHA-256 mismatch for $file: got $actual, expected $expected" >&2
        exit 2
    fi
}

mkdir -p "$DATA_DIR"

echo "==> [1/4] Preparing corpora in $DATA_DIR" >&2
if [ ! -d "$DATA_DIR/linux-6.12" ]; then
    if [ ! -f "$DATA_DIR/$LINUX_TAR" ]; then
        curl -fL --retry 3 -o "$DATA_DIR/$LINUX_TAR.part" "$LINUX_URL"
        mv "$DATA_DIR/$LINUX_TAR.part" "$DATA_DIR/$LINUX_TAR"
    fi
    verify_sha256 "$DATA_DIR/$LINUX_TAR" "$LINUX_SHA256"
    tar -xJf "$DATA_DIR/$LINUX_TAR" -C "$DATA_DIR"
fi

if [ ! -f "$DATA_DIR/en.txt" ]; then
    curl -fL --retry 3 "$SUBS_URL" | gzip -dc | head -c "$SUBS_BYTES" > "$DATA_DIR/en.txt.part"
    verify_sha256 "$DATA_DIR/en.txt.part" "$SUBS_SHA256"
    mv "$DATA_DIR/en.txt.part" "$DATA_DIR/en.txt"
else
    verify_sha256 "$DATA_DIR/en.txt" "$SUBS_SHA256"
fi

if [ ! -f "$DATA_DIR/en_100m.txt.gz" ]; then
    head -c 100000000 "$DATA_DIR/en.txt" | gzip -n -6 > "$DATA_DIR/en_100m.txt.gz.part"
    mv "$DATA_DIR/en_100m.txt.gz.part" "$DATA_DIR/en_100m.txt.gz"
fi

echo "==> [2/4] Preparing ripgrep ${RG_VERSION} arms" >&2
RG_MUSL="${RG_MUSL_BIN:-$BIN_DIR/rg-musl}"
if [ ! -x "$RG_MUSL" ]; then
    curl -fL --retry 3 -o "$OUT_DIR/$RG_MUSL_TAR" "$RG_MUSL_URL"
    verify_sha256 "$OUT_DIR/$RG_MUSL_TAR" "$RG_MUSL_SHA256"
    rm -rf "$OUT_DIR/rg-musl-extract"
    mkdir -p "$OUT_DIR/rg-musl-extract"
    tar -xzf "$OUT_DIR/$RG_MUSL_TAR" -C "$OUT_DIR/rg-musl-extract" --strip-components=1
    cp "$OUT_DIR/rg-musl-extract/rg" "$BIN_DIR/rg-musl"
    chmod +x "$BIN_DIR/rg-musl"
    rm -rf "$OUT_DIR/rg-musl-extract" "$OUT_DIR/$RG_MUSL_TAR"
    RG_MUSL="$BIN_DIR/rg-musl"
fi

build_cargo_rg() {
    label="$1"
    cpu="$2"
    dest="$BIN_DIR/$label"
    if [ -x "$dest" ]; then
        return 0
    fi
    root="$OUT_DIR/cargo-$label"
    RUSTC_WRAPPER="" RUSTFLAGS="-C target-cpu=$cpu" \
        cargo install ripgrep --version "$RG_VERSION" --locked --features pcre2 --root "$root" --force
    cp "$root/bin/rg" "$dest"
    rm -rf "$root"
}

if [ "${SKIP_CARGO_RG:-0}" != "1" ]; then
    RG_V3="${RG_V3_BIN:-$BIN_DIR/rg-v3}"
    if [ ! -x "$RG_V3" ]; then
        build_cargo_rg "rg-v3" "x86-64-v3"
        RG_V3="$BIN_DIR/rg-v3"
    fi
    RG_NATIVE="${RG_NATIVE_BIN:-$BIN_DIR/rg-native}"
    if [ ! -x "$RG_NATIVE" ]; then
        build_cargo_rg "rg-native" "native"
        RG_NATIVE="$BIN_DIR/rg-native"
    fi
fi

echo "==> [3/4] Preparing bgrep" >&2
BGREP_V3="${BGREP_BIN:-$BIN_DIR/bgrep-v3}"
build_bgrep() {
    cpu="$1"
    dest="$2"
    BLOOD_BIN="${BLOOD:-blood}"
    if [ -n "${BLOOD_SRC:-}" ]; then
        SRC="$BLOOD_SRC"
        if [ "${ALLOW_UNPINNED_SRC:-0}" != "1" ]; then
            actual=$(git -C "$SRC" rev-parse HEAD)
            if [ "$actual" != "$BLOOD_COMMIT" ]; then
                echo "error: BLOOD_SRC HEAD ($actual) != pinned $BLOOD_COMMIT (set ALLOW_UNPINNED_SRC=1)" >&2
                exit 2
            fi
        fi
    else
        SRC="$OUT_DIR/blood-src"
        if [ ! -d "$SRC/.git" ]; then
            git clone --depth 1 --branch "$BLOOD_TAG" "$BLOOD_REPO" "$SRC"
        fi
    fi
    DB="$OUT_DIR/.blood-db-bgrep-$cpu"
    rm -rf "$DB"
    (
        cd "$SRC"
        BLOOD_STD_STORE=0 "$BLOOD_BIN" --db "$DB" load --stage-only .
        BLOOD_STD_STORE=0 BLOOD_OBJ_CACHE=0 BLOOD_CPU="$cpu" BLOOD_JOBS="${BLOOD_JOBS:-4}" \
            "$BLOOD_BIN" --db "$DB" --frozen build --release bgrep.main -o "$dest"
    )
    rm -rf "$DB"
}

if [ ! -x "$BGREP_V3" ]; then
    build_bgrep "x86-64-v3" "$BIN_DIR/bgrep-v3"
    BGREP_V3="$BIN_DIR/bgrep-v3"
fi

if [ "${INCLUDE_BGREP_NATIVE:-0}" = "1" ] && [ ! -x "$BIN_DIR/bgrep-native" ]; then
    build_bgrep "native" "$BIN_DIR/bgrep-native"
fi

echo "==> [4/4] Running benchmark" >&2
set -- \
    --spawner "$BIN_DIR/pmu_spawn" \
    --data-dir "$DATA_DIR" \
    --arm "bgrep-v3=$BGREP_V3" \
    --arm "rg-musl=$RG_MUSL"

if [ "${INCLUDE_BGREP_NATIVE:-0}" = "1" ]; then
    set -- "$@" --arm "bgrep-native=$BIN_DIR/bgrep-native"
fi
if [ "${SKIP_CARGO_RG:-0}" != "1" ]; then
    set -- "$@" --arm "rg-v3=$RG_V3" --arm "rg-native=$RG_NATIVE"
fi
if [ "${PMU:-1}" = "1" ]; then
    set -- "$@" --pmu
fi

exec python3 -B "$DIR/run_grep.py" \
    "$@" \
    --modes "${MODES:-t1,default}" \
    --subset "${SUBSET:-all}" \
    --runs "${RUNS:-10}" \
    --warmup "${WARMUP:-2}" \
    --max-load "${MAX_LOAD:-0.5}" \
    --pin-cpu "${PIN_CPU:-2}" \
    --drain-cpu "${DRAIN_CPU:-3}" \
    --lock "${LOCK_FILE:-/tmp/blood-grep.lock}" \
    --aa-control \
    --out "$OUT_DIR/grep.json" \
    --report "$OUT_DIR/REPORT.md"