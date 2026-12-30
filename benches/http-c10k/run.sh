#!/usr/bin/env bash
# Build, audit (0 %zmm), and run the `http-c10k` benchmark suite on Linux x86_64.
#
# Usage:
#   ./run.sh [--bins-dir DIR] [--out FILE] [--raw-jsonl FILE]
#            [--blood-repo DIR] [--blood BIN] [--clang BIN]
#            [--allow-unpinned] [--build-only] [--rebuild] [--skip-build]
#            [--workloads LIST|all] [--arms LIST|all]
#            [--runs-10k N] [--warmup-10k N] [--runs-100k N] [--warmup-100k N]
#            [--runs N] [--max-load F] [--max-wait S] [--lock-file FILE]
#            [--conntrack-limit N] [--conntrack-max N] [--no-raise-conntrack]
#            [--no-conntrack-check] [--skip-100k] [--smoke]
#            [--server-cores-10k SPEC] [--client-cores-10k SPEC]
#            [--server-cores-100k SPEC] [--client-cores-100k SPEC]
#            [--server-cores SPEC] [--client-cores SPEC] [--pause-s N]
set -euo pipefail
unset CDPATH

SUITE_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
BLOOD_COMMIT="eb253428cc8e7a235a23489dd9d0a4cc4226c110"
CONNTRACK_MAX_FILE="/proc/sys/net/netfilter/nf_conntrack_max"

ALL_ARMS=(
    blood-rel
    blood-thin
    blood-core-thin
    c-epoll
    rust-mio
    rust-mio-thin
    rust-mio-ovf
    rust-tokio
    rust-tokio-thin
    rust-tokio-ovf
    go-goroutine
    go-nethttp
)

BINS_DIR="${BINS_DIR:-$SUITE_DIR/out/bin}"
OUT_FILE="${OUT_FILE:-$SUITE_DIR/out/http-c10k.json}"
RAW_JSONL="${RAW_JSONL:-}"
BLOOD_REPO="${BLOOD_REPO:-${BLOOD_SRC:-}}"
BLOOD="${BLOOD:-blood}"
CLANG="${CLANG:-clang}"
BLOOD_JOBS="${BLOOD_JOBS:-4}"
WORKLOADS_ARG="all"
ARMS_ARG="all"
RUNS_10K="${RUNS_10K:-10}"
WARMUP_10K="${WARMUP_10K:-3}"
RUNS_100K="${RUNS_100K:-6}"
WARMUP_100K="${WARMUP_100K:-1}"
MAX_LOAD="${MAX_LOAD:-0.42}"
MAX_WAIT="${MAX_WAIT:-300}"
LOCK_FILE="${LOCK_FILE-${TMPDIR:-/tmp}/http-c10k-bench.lock}"
CONNTRACK_LIMIT="${CONNTRACK_LIMIT:-2600000}"
TARGET_CONNTRACK_MAX="${TARGET_CONNTRACK_MAX:-4194304}"
SERVER_CORES_10K="${SERVER_CORES_10K:-0-1}"
CLIENT_CORES_10K="${CLIENT_CORES_10K:-2-3}"
SERVER_CORES_100K="${SERVER_CORES_100K:-0-3}"
CLIENT_CORES_100K="${CLIENT_CORES_100K:-4-7}"
SERVER_CORES="${SERVER_CORES:-}"
CLIENT_CORES="${CLIENT_CORES:-}"
PAUSE_S="${PAUSE_S:-0}"
BUILD_ONLY=0
REBUILD=0
SKIP_BUILD=0
SKIP_100K=0
SMOKE=0
ALLOW_UNPINNED=0
CHECK_CONNTRACK=1
RAISE_CONNTRACK=1

usage() {
    cat >&2 <<'USAGE'
usage: run.sh [options]
  --bins-dir DIR             Directory for built/prebuilt binaries (default: ./out/bin)
  --out FILE                 Output receipt path (.json or .jsonl; default: ./out/http-c10k.json)
  --raw-jsonl FILE           Optional path to write full per-sample raw JSONL
  --blood-repo DIR           Path to anomalyco/blood checkout (env: BLOOD_REPO)
  --blood BIN                Path to blood compiler binary (default: blood)
  --clang BIN                Path to clang compiler binary (default: clang)
  --allow-unpinned           Allow building when BLOOD_REPO HEAD != pinned commit
  --build-only               Build missing (or --rebuild all) binaries, audit 0 %zmm, and exit
  --rebuild                  Force rebuild of all selected binaries
  --skip-build               Never compile; require binaries in --bins-dir
  --workloads LIST           Comma-separated workload names or "all" (default: all)
  --arms LIST                Comma-separated arm names or "all" (default: all)
  --runs-10k N               Measured ABBA rounds for 10k workloads (default: 10)
  --warmup-10k N             Warmup rounds for 10k workloads (default: 3)
  --runs-100k N              Measured ABBA rounds for 100k workloads (default: 6)
  --warmup-100k N            Warmup rounds for 100k workloads (default: 1)
  --runs N                   Shorthand setting both --runs-10k and --runs-100k
  --max-load F               Max load_1m before starting each workload (default: 0.42)
  --max-wait S               Max seconds to wait for load/conntrack gates (default: 300)
  --lock-file FILE           flock path for exclusive execution (default: tempdir/http-c10k-bench.lock; "" disables)
  --conntrack-limit N        Wait until nf_conntrack_count < N before 100k rounds (default: 2600000)
  --conntrack-max N          Temporarily raise nf_conntrack_max to N for 100k runs (default: 4194304)
  --no-raise-conntrack       Do not modify net.netfilter.nf_conntrack_max
  --no-conntrack-check       Skip nf_conntrack wait/headroom checks before 100k rounds
  --skip-100k                Skip the four 100k workloads
  --smoke                    Quick smoke run (1 run, 0 warmup, skips 100k, no load wait)
  --server-cores-10k SPEC    taskset CPU list for 10k server (default: 0-1)
  --client-cores-10k SPEC    taskset CPU list for 10k client (default: 2-3)
  --server-cores-100k SPEC   taskset CPU list for 100k server (default: 0-3)
  --client-cores-100k SPEC   taskset CPU list for 100k client (default: 4-7)
  --server-cores SPEC        Override server CPU list for both 10k and 100k
  --client-cores SPEC        Override client CPU list for both 10k and 100k
  --pause-s N                Seconds to sleep between samples (default: 0)
  -h, --help                 Show this help
USAGE
}

require_val() {
    if [ "$#" -lt 2 ]; then
        printf 'error: missing value for %s\n' "$1" >&2
        exit 2
    fi
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --bins-dir) require_val "$@"; BINS_DIR=$2; shift 2 ;;
        --bins-dir=*) BINS_DIR=${1#--bins-dir=}; shift ;;
        --out) require_val "$@"; OUT_FILE=$2; shift 2 ;;
        --out=*) OUT_FILE=${1#--out=}; shift ;;
        --raw-jsonl) require_val "$@"; RAW_JSONL=$2; shift 2 ;;
        --raw-jsonl=*) RAW_JSONL=${1#--raw-jsonl=}; shift ;;
        --blood-repo) require_val "$@"; BLOOD_REPO=$2; shift 2 ;;
        --blood-repo=*) BLOOD_REPO=${1#--blood-repo=}; shift ;;
        --blood) require_val "$@"; BLOOD=$2; shift 2 ;;
        --blood=*) BLOOD=${1#--blood=}; shift ;;
        --clang) require_val "$@"; CLANG=$2; shift 2 ;;
        --clang=*) CLANG=${1#--clang=}; shift ;;
        --workloads) require_val "$@"; WORKLOADS_ARG=$2; shift 2 ;;
        --workloads=*) WORKLOADS_ARG=${1#--workloads=}; shift ;;
        --arms) require_val "$@"; ARMS_ARG=$2; shift 2 ;;
        --arms=*) ARMS_ARG=${1#--arms=}; shift ;;
        --runs-10k) require_val "$@"; RUNS_10K=$2; shift 2 ;;
        --runs-10k=*) RUNS_10K=${1#--runs-10k=}; shift ;;
        --warmup-10k) require_val "$@"; WARMUP_10K=$2; shift 2 ;;
        --warmup-10k=*) WARMUP_10K=${1#--warmup-10k=}; shift ;;
        --runs-100k) require_val "$@"; RUNS_100K=$2; shift 2 ;;
        --runs-100k=*) RUNS_100K=${1#--runs-100k=}; shift ;;
        --warmup-100k) require_val "$@"; WARMUP_100K=$2; shift 2 ;;
        --warmup-100k=*) WARMUP_100K=${1#--warmup-100k=}; shift ;;
        --runs) require_val "$@"; RUNS_10K=$2; RUNS_100K=$2; shift 2 ;;
        --runs=*) RUNS_10K=${1#--runs=}; RUNS_100K=${1#--runs=}; shift ;;
        --max-load) require_val "$@"; MAX_LOAD=$2; shift 2 ;;
        --max-load=*) MAX_LOAD=${1#--max-load=}; shift ;;
        --max-wait) require_val "$@"; MAX_WAIT=$2; shift 2 ;;
        --max-wait=*) MAX_WAIT=${1#--max-wait=}; shift ;;
        --lock-file) require_val "$@"; LOCK_FILE=$2; shift 2 ;;
        --lock-file=*) LOCK_FILE=${1#--lock-file=}; shift ;;
        --conntrack-limit) require_val "$@"; CONNTRACK_LIMIT=$2; shift 2 ;;
        --conntrack-limit=*) CONNTRACK_LIMIT=${1#--conntrack-limit=}; shift ;;
        --conntrack-max) require_val "$@"; TARGET_CONNTRACK_MAX=$2; shift 2 ;;
        --conntrack-max=*) TARGET_CONNTRACK_MAX=${1#--conntrack-max=}; shift ;;
        --server-cores-10k) require_val "$@"; SERVER_CORES_10K=$2; shift 2 ;;
        --server-cores-10k=*) SERVER_CORES_10K=${1#--server-cores-10k=}; shift ;;
        --client-cores-10k) require_val "$@"; CLIENT_CORES_10K=$2; shift 2 ;;
        --client-cores-10k=*) CLIENT_CORES_10K=${1#--client-cores-10k=}; shift ;;
        --server-cores-100k) require_val "$@"; SERVER_CORES_100K=$2; shift 2 ;;
        --server-cores-100k=*) SERVER_CORES_100K=${1#--server-cores-100k=}; shift ;;
        --client-cores-100k) require_val "$@"; CLIENT_CORES_100K=$2; shift 2 ;;
        --client-cores-100k=*) CLIENT_CORES_100K=${1#--client-cores-100k=}; shift ;;
        --server-cores) require_val "$@"; SERVER_CORES=$2; shift 2 ;;
        --server-cores=*) SERVER_CORES=${1#--server-cores=}; shift ;;
        --client-cores) require_val "$@"; CLIENT_CORES=$2; shift 2 ;;
        --client-cores=*) CLIENT_CORES=${1#--client-cores=}; shift ;;
        --pause-s) require_val "$@"; PAUSE_S=$2; shift 2 ;;
        --pause-s=*) PAUSE_S=${1#--pause-s=}; shift ;;
        --build-only) BUILD_ONLY=1; shift ;;
        --rebuild) REBUILD=1; shift ;;
        --skip-build) SKIP_BUILD=1; shift ;;
        --skip-100k) SKIP_100K=1; shift ;;
        --smoke) SMOKE=1; shift ;;
        --allow-unpinned) ALLOW_UNPINNED=1; shift ;;
        --no-conntrack-check) CHECK_CONNTRACK=0; shift ;;
        --no-raise-conntrack) RAISE_CONNTRACK=0; shift ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'error: unknown argument: %s\n' "$1" >&2; usage; exit 2 ;;
    esac
done

abs_path() {
    case "$1" in
        /*) printf '%s\n' "$1" ;;
        *) printf '%s/%s\n' "$(pwd)" "$1" ;;
    esac
}

set_sysctl() {
    local kv=$1
    if [ "$(id -u)" -eq 0 ]; then
        sysctl -q -w "$kv"
    else
        sudo -n sysctl -q -w "$kv"
    fi
}

BINS_DIR=$(abs_path "$BINS_DIR")
OUT_FILE=$(abs_path "$OUT_FILE")
mkdir -p "$BINS_DIR" "$(dirname -- "$OUT_FILE")"
if [ -n "$RAW_JSONL" ]; then
    RAW_JSONL=$(abs_path "$RAW_JSONL")
    mkdir -p "$(dirname -- "$RAW_JSONL")"
fi
if [ -n "$LOCK_FILE" ]; then
    LOCK_FILE=$(abs_path "$LOCK_FILE")
fi

case "$BLOOD" in
    /*) ;;
    */*) BLOOD=$(abs_path "$BLOOD") ;;
esac

if ! command -v objdump >/dev/null 2>&1; then
    printf 'error: objdump is required (fail-closed %%zmm audit)\n' >&2
    exit 1
fi
if [ "$BUILD_ONLY" -eq 0 ]; then
    if ! command -v taskset >/dev/null 2>&1; then
        printf 'error: taskset is required for core pinning\n' >&2
        exit 1
    fi
    if ! command -v python3 >/dev/null 2>&1; then
        printf 'error: python3 is required to run harness.py\n' >&2
        exit 1
    fi
fi

normalize_arm() {
    case "$1" in
        blood-release|blood-poll-rel) printf 'blood-rel\n' ;;
        blood-release-thin|blood-poll-thin) printf 'blood-thin\n' ;;
        blood-rel|blood-thin|blood-core-thin|c-epoll|rust-mio|rust-mio-thin|rust-mio-ovf|rust-tokio|rust-tokio-thin|rust-tokio-ovf|go-goroutine|go-nethttp)
            printf '%s\n' "$1" ;;
        *) printf 'error: unknown arm: %s\n' "$1" >&2; exit 2 ;;
    esac
}

if [ "$ARMS_ARG" = "all" ]; then
    ARMS=("${ALL_ARMS[@]}")
else
    ARMS=()
    IFS=',' read -r -a _raw_arms <<< "$ARMS_ARG"
    for _a in "${_raw_arms[@]}"; do
        ARMS+=("$(normalize_arm "$_a")")
    done
fi

WORK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/http-c10k.XXXXXX")
ORIG_CONNTRACK_MAX=""
RESTORE_CONNTRACK=0

cleanup() {
    if [ "$RESTORE_CONNTRACK" -eq 1 ] && [ -n "$ORIG_CONNTRACK_MAX" ]; then
        if set_sysctl "net.netfilter.nf_conntrack_max=$ORIG_CONNTRACK_MAX"; then
            printf '==> restored net.netfilter.nf_conntrack_max=%s\n' "$ORIG_CONNTRACK_MAX" >&2
        else
            printf 'warning: failed to restore net.netfilter.nf_conntrack_max=%s\n' "$ORIG_CONNTRACK_MAX" >&2
        fi
        RESTORE_CONNTRACK=0
    fi
    rm -rf "$WORK_DIR"
}
trap cleanup EXIT
trap 'cleanup; trap - EXIT; exit 130' INT
trap 'cleanup; trap - EXIT; exit 143' TERM

resolve_bin() {
    local name
    for name in "$@"; do
        if [ -x "$BINS_DIR/$name" ]; then
            printf '%s\n' "$BINS_DIR/$name"
            return 0
        fi
    done
    return 1
}

arm_bin_path() {
    case "$1" in
        blood-rel) resolve_bin blood-c10k-rel blood-release || printf '%s/blood-c10k-rel\n' "$BINS_DIR" ;;
        blood-thin|blood-core-thin) resolve_bin blood-c10k-thin blood-release-thin || printf '%s/blood-c10k-thin\n' "$BINS_DIR" ;;
        c-epoll) resolve_bin c-epoll || printf '%s/c-epoll\n' "$BINS_DIR" ;;
        rust-mio) resolve_bin rust-mio-c10k rust-mio || printf '%s/rust-mio-c10k\n' "$BINS_DIR" ;;
        rust-mio-thin) resolve_bin rust-mio-thin rust-mio-c10k-thin || printf '%s/rust-mio-thin\n' "$BINS_DIR" ;;
        rust-mio-ovf) resolve_bin rust-mio-c10k-ovf rust-mio-ovf || printf '%s/rust-mio-c10k-ovf\n' "$BINS_DIR" ;;
        rust-tokio) resolve_bin rust-tokio-c10k rust-tokio || printf '%s/rust-tokio-c10k\n' "$BINS_DIR" ;;
        rust-tokio-thin) resolve_bin rust-tokio-thin rust-tokio-c10k-thin || printf '%s/rust-tokio-thin\n' "$BINS_DIR" ;;
        rust-tokio-ovf) resolve_bin rust-tokio-c10k-ovf rust-tokio-ovf || printf '%s/rust-tokio-c10k-ovf\n' "$BINS_DIR" ;;
        go-goroutine|go-nethttp) resolve_bin go-c10k go || printf '%s/go-c10k\n' "$BINS_DIR" ;;
        *) printf 'error: unknown arm: %s\n' "$1" >&2; exit 2 ;;
    esac
}

need_build() {
    local p=$1
    [ "$SKIP_BUILD" -eq 0 ] && { [ "$REBUILD" -eq 1 ] || [ ! -x "$p" ]; }
}

export LC_ALL=C

need_blood_rel=0
need_blood_thin=0
need_c=0
need_mio=0
need_mio_thin=0
need_mio_ovf=0
need_tokio=0
need_tokio_thin=0
need_tokio_ovf=0
need_go=0

for arm in "${ARMS[@]}"; do
    case "$arm" in
        blood-rel) need_blood_rel=1 ;;
        blood-thin|blood-core-thin) need_blood_thin=1 ;;
        c-epoll) need_c=1 ;;
        rust-mio) need_mio=1 ;;
        rust-mio-thin) need_mio_thin=1 ;;
        rust-mio-ovf) need_mio_ovf=1 ;;
        rust-tokio) need_tokio=1 ;;
        rust-tokio-thin) need_tokio_thin=1 ;;
        rust-tokio-ovf) need_tokio_ovf=1 ;;
        go-goroutine|go-nethttp) need_go=1 ;;
    esac
done
if [ "$BUILD_ONLY" -eq 0 ]; then
    need_c=1
fi

build_blood() {
    local want_rel=$1
    local want_thin=$2
    if [ -z "$BLOOD_REPO" ]; then
        printf 'error: set --blood-repo or BLOOD_REPO to anomalyco/blood @ %s\n' "$BLOOD_COMMIT" >&2
        exit 2
    fi
    local repo
    repo=$(abs_path "$BLOOD_REPO")
    if [ -e "$repo/.git" ] && command -v git >/dev/null 2>&1; then
        local got
        got=$(git -C "$repo" rev-parse HEAD)
        if [ "$got" != "$BLOOD_COMMIT" ]; then
            if [ "$ALLOW_UNPINNED" -eq 1 ]; then
                printf 'warning: BLOOD_REPO HEAD is %s (pinned commit is %s); continuing due to --allow-unpinned\n' "$got" "$BLOOD_COMMIT" >&2
            else
                printf 'error: BLOOD_REPO HEAD is %s (expected pinned %s; pass --allow-unpinned to override)\n' "$got" "$BLOOD_COMMIT" >&2
                exit 2
            fi
        fi
    fi
    local ws="$WORK_DIR/blood-ws"
    rm -rf "$ws"
    mkdir -p "$ws/bench"
    cp -R "$repo/std" "$ws/std"
    cp -R "$repo/pkg" "$ws/pkg"
    cp -R "$repo/bench/concurrency-arena" "$ws/bench/concurrency-arena"
    rm -rf "$ws/bench/concurrency-arena/out" "$ws/bench/concurrency-arena/concurrency-arena"
    {
        printf 'Workspace {\n    members: [\n'
        if [ -f "$ws/std/package.blood" ]; then
            printf '        "std"\n'
        fi
        while IFS= read -r m; do
            [ "$m" = "std" ] && continue
            printf '        "%s"\n' "$m"
        done < <(cd "$ws" && find . -name package.blood | sed 's|^\./||; s|/package\.blood$||; s|^package\.blood$|.|' | LC_ALL=C sort)
        printf '    ]\n}\n'
    } > "$ws/workspace.blood"
    printf '==> building Blood concurrency-arena (%s)\n' "$BLOOD_COMMIT" >&2
    (
        cd "$ws"
        BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 BLOOD_JOBS="$BLOOD_JOBS" \
            "$BLOOD" load --stage-only .
        BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 BLOOD_JOBS="$BLOOD_JOBS" \
            "$BLOOD" --frozen check bench/concurrency-arena/
        if [ "$want_rel" -eq 1 ]; then
            BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 BLOOD_JOBS="$BLOOD_JOBS" \
                "$BLOOD" --frozen build --release bench.conc.main -o "$BINS_DIR/blood-c10k-rel"
        fi
        if [ "$want_thin" -eq 1 ]; then
            BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 BLOOD_JOBS="$BLOOD_JOBS" \
                "$BLOOD" --frozen build --release --lto=thin bench.conc.main -o "$BINS_DIR/blood-c10k-thin"
        fi
    )
}

build_rust() {
    local crate_dir=$1
    local pkg_bin=$2
    local out_name=$3
    local rflags=$4
    local thin_lto=${5:-0}
    local td="$WORK_DIR/cargo-$out_name"
    if [ ! -f "$crate_dir/Cargo.lock" ]; then
        printf 'error: missing Cargo.lock in %s (reproducible builds require --locked)\n' "$crate_dir" >&2
        exit 1
    fi
    printf '==> building %s (%s, thin_lto=%s)\n' "$out_name" "$rflags" "$thin_lto" >&2
    (
        cd "$crate_dir"
        if [ "$thin_lto" -eq 1 ]; then
            CARGO_PROFILE_RELEASE_LTO=thin CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1 \
                RUSTFLAGS="$rflags" CARGO_TARGET_DIR="$td" \
                cargo build --release --locked
        else
            RUSTFLAGS="$rflags" CARGO_TARGET_DIR="$td" \
                cargo build --release --locked
        fi
    )
    cp "$td/release/$pkg_bin" "$BINS_DIR/$out_name"
    chmod +x "$BINS_DIR/$out_name"
}

if [ "$need_c" -eq 1 ] && need_build "$(arm_bin_path c-epoll)"; then
    printf '==> building c-epoll\n' >&2
    make -C "$SUITE_DIR/c-epoll" \
        CC="$CLANG" \
        CFLAGS="-O3 -march=x86-64-v3 -flto=thin -pthread -Wall -Wextra -std=c11" \
        LDFLAGS="-pthread -flto=thin" \
        OUT="$BINS_DIR/c-epoll"
fi

do_b_rel=0
do_b_thin=0
if [ "$need_blood_rel" -eq 1 ] && need_build "$(arm_bin_path blood-rel)"; then do_b_rel=1; fi
if [ "$need_blood_thin" -eq 1 ] && need_build "$(arm_bin_path blood-thin)"; then do_b_thin=1; fi
if [ "$do_b_rel" -eq 1 ] || [ "$do_b_thin" -eq 1 ]; then
    build_blood "$do_b_rel" "$do_b_thin"
fi

if [ "$need_mio" -eq 1 ] && need_build "$(arm_bin_path rust-mio)"; then
    build_rust "$SUITE_DIR/rust-mio" "rust-mio-c10k" "rust-mio-c10k" "-C target-cpu=x86-64-v3" 0
fi
if [ "$need_mio_thin" -eq 1 ] && need_build "$(arm_bin_path rust-mio-thin)"; then
    build_rust "$SUITE_DIR/rust-mio" "rust-mio-c10k" "rust-mio-thin" "-C target-cpu=x86-64-v3" 1
fi
if [ "$need_mio_ovf" -eq 1 ] && need_build "$(arm_bin_path rust-mio-ovf)"; then
    build_rust "$SUITE_DIR/rust-mio" "rust-mio-c10k" "rust-mio-c10k-ovf" "-C target-cpu=x86-64-v3 -C overflow-checks=yes" 0
fi
if [ "$need_tokio" -eq 1 ] && need_build "$(arm_bin_path rust-tokio)"; then
    build_rust "$SUITE_DIR/rust-tokio" "rust-tokio-c10k" "rust-tokio-c10k" "-C target-cpu=x86-64-v3" 0
fi
if [ "$need_tokio_thin" -eq 1 ] && need_build "$(arm_bin_path rust-tokio-thin)"; then
    build_rust "$SUITE_DIR/rust-tokio" "rust-tokio-c10k" "rust-tokio-thin" "-C target-cpu=x86-64-v3" 1
fi
if [ "$need_tokio_ovf" -eq 1 ] && need_build "$(arm_bin_path rust-tokio-ovf)"; then
    build_rust "$SUITE_DIR/rust-tokio" "rust-tokio-c10k" "rust-tokio-c10k-ovf" "-C target-cpu=x86-64-v3 -C overflow-checks=yes" 0
fi
if [ "$need_go" -eq 1 ] && need_build "$(arm_bin_path go-goroutine)"; then
    printf '==> building go-c10k\n' >&2
    (
        cd "$SUITE_DIR/go"
        GOAMD64=v3 go build -trimpath -ldflags="-s -w" -o "$BINS_DIR/go-c10k" .
    )
fi

# Fail-closed binary existence and 0 %zmm audit on Blood, C, and Rust.
check_arms=("${ARMS[@]}")
if [ "$need_c" -eq 1 ]; then
    check_arms+=(c-epoll)
fi
declare -A checked_paths=()
for arm in "${check_arms[@]}"; do
    bp=$(arm_bin_path "$arm")
    if [ -n "${checked_paths[$bp]:-}" ]; then
        continue
    fi
    checked_paths[$bp]=1
    if [ ! -x "$bp" ]; then
        printf 'error: missing executable for %s: %s\n' "$arm" "$bp" >&2
        exit 1
    fi
    case "$arm" in
        go-goroutine|go-nethttp) ;;
        *)
            obj_tmp="$WORK_DIR/objdump.txt"
            objdump -d "$bp" > "$obj_tmp"
            grc=0
            zmm=$(grep -c '%zmm' "$obj_tmp") || grc=$?
            rm -f "$obj_tmp"
            if [ "$grc" -ne 0 ] && [ "$grc" -ne 1 ]; then
                printf 'error: grep failed while auditing %s (rc=%s)\n' "$bp" "$grc" >&2
                exit 1
            fi
            if [ "$zmm" -ne 0 ]; then
                printf 'error: %s contains %s %%zmm instructions (expected 0 for x86-64-v3)\n' "$bp" "$zmm" >&2
                exit 1
            fi
            ;;
    esac
done

if [ "$BUILD_ONLY" -eq 1 ]; then
    printf '==> build complete: %s\n' "$BINS_DIR" >&2
    exit 0
fi

ulimit -n 262144 2>/dev/null || ulimit -n 65536 2>/dev/null || true
cur_nofile=$(ulimit -n 2>/dev/null || echo 0)
case "$cur_nofile" in
    ''|*[!0-9]*) ;;
    *)
        if [ "$cur_nofile" -lt 24000 ]; then
            printf 'warning: ulimit -n is %s (10k needs >=24k, 100k needs >=204800)\n' "$cur_nofile" >&2
        fi
        ;;
esac

if [ -r /proc/sys/net/core/somaxconn ]; then
    somax=$(cat /proc/sys/net/core/somaxconn)
    if [ "$somax" -lt 4096 ]; then
        printf 'warning: net.core.somaxconn is %s (< 4096; listen backlog will be clamped)\n' "$somax" >&2
    fi
fi

# Temporarily raise nf_conntrack_max for timed runs (restored in EXIT trap; never exec).
# Even back-to-back 10k runs accumulate >400k TIME_WAIT entries within 120s.
if [ "$RAISE_CONNTRACK" -eq 1 ] && [ -r "$CONNTRACK_MAX_FILE" ]; then
    cur_ct_max=$(cat "$CONNTRACK_MAX_FILE")
    if [ "$cur_ct_max" -lt "$TARGET_CONNTRACK_MAX" ]; then
        if set_sysctl "net.netfilter.nf_conntrack_max=$TARGET_CONNTRACK_MAX"; then
            ORIG_CONNTRACK_MAX="$cur_ct_max"
            RESTORE_CONNTRACK=1
            printf '==> raised net.netfilter.nf_conntrack_max from %s to %s (will restore on exit)\n' \
                "$ORIG_CONNTRACK_MAX" "$TARGET_CONNTRACK_MAX" >&2
        else
            printf 'warning: could not raise net.netfilter.nf_conntrack_max from %s to %s (passwordless sudo/root unavailable)\n' \
                "$cur_ct_max" "$TARGET_CONNTRACK_MAX" >&2
        fi
    fi
fi

h_args=(
    --bins-dir "$BINS_DIR"
    --out "$OUT_FILE"
    --blood-commit "$BLOOD_COMMIT"
    --blood-bin "$BLOOD"
    --clang-bin "$CLANG"
    --workloads "$WORKLOADS_ARG"
    --arms "$ARMS_ARG"
    --runs-10k "$RUNS_10K"
    --warmup-10k "$WARMUP_10K"
    --runs-100k "$RUNS_100K"
    --warmup-100k "$WARMUP_100K"
    --max-load "$MAX_LOAD"
    --max-wait "$MAX_WAIT"
    --conntrack-limit "$CONNTRACK_LIMIT"
    --server-cores-10k "$SERVER_CORES_10K"
    --client-cores-10k "$CLIENT_CORES_10K"
    --server-cores-100k "$SERVER_CORES_100K"
    --client-cores-100k "$CLIENT_CORES_100K"
    --pause-s "$PAUSE_S"
)
if [ -n "$RAW_JSONL" ]; then
    h_args+=(--raw-jsonl "$RAW_JSONL")
fi
if [ -n "$LOCK_FILE" ]; then
    h_args+=(--lock-file "$LOCK_FILE")
fi
if [ -n "$SERVER_CORES" ]; then
    h_args+=(--server-cores "$SERVER_CORES")
fi
if [ -n "$CLIENT_CORES" ]; then
    h_args+=(--client-cores "$CLIENT_CORES")
fi
if [ "$SKIP_100K" -eq 1 ]; then
    h_args+=(--skip-100k)
fi
if [ "$SMOKE" -eq 1 ]; then
    h_args+=(--smoke)
fi
if [ "$CHECK_CONNTRACK" -eq 0 ]; then
    h_args+=(--no-conntrack-check)
fi

rc=0
python3 -B "$SUITE_DIR/harness.py" "${h_args[@]}" || rc=$?
exit "$rc"