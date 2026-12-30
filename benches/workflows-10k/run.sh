#!/usr/bin/env bash
# Build, audit (0 %zmm), and run the `workflows-10k` benchmark suite on Linux x86_64.
#
# Delegates timed execution, flock locking, load gating, symmetric ABBA ordering,
# per-sample server restarts, parity enforcement, and receipt generation to
# `harness.py` (Python 3 stdlib only).
set -euo pipefail
unset CDPATH

SUITE_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
BLOOD_COMMIT="eb253428cc8e7a235a23489dd9d0a4cc4226c110"
CONNTRACK_PATH="/proc/sys/net/netfilter/nf_conntrack_max"
CONNTRACK_TARGET="${CONNTRACK_TARGET:-4194304}"

ALL_ARMS=(
    blood-sm-1t
    blood-sm-thin-1t
    c-epoll-sm-1t
    rust-tokio-1t
    rust-tokio-1t-ovf
    rust-tokio-1t-thin
    go-1t
    blood-sm-4c
    blood-sm-thin-4c
    blood-tasks-4c
    c-epoll-sm-4c
    rust-tokio-4c
    rust-tokio-4c-ovf
    rust-tokio-4c-thin
    go-4c
)

BINS_DIR="${BINS_DIR:-$SUITE_DIR/out/bin}"
OUT_FILE="${OUT_FILE:-$SUITE_DIR/out/workflows-10k.json}"
RAW_JSONL="${RAW_JSONL:-}"
SERVER_BIN="${SERVER_BIN:-}"
BLOOD_REPO="${BLOOD_REPO:-${BLOOD_SRC:-}}"
BLOOD="${BLOOD:-blood}"
CLANG="${CLANG:-clang}"
BLOOD_JOBS="${BLOOD_JOBS:-4}"
ALLOW_UNPINNED=0
BUILD_ONLY=0
REBUILD=0
SKIP_BUILD=0
SMOKE=0

WORKLOADS_ARG="all"
ARMS_ARG="all"
RUNS_COMPLETE="${RUNS_COMPLETE:-10}"
WARMUP_COMPLETE="${WARMUP_COMPLETE:-3}"
RUNS_CANCEL="${RUNS_CANCEL:-10}"
WARMUP_CANCEL="${WARMUP_CANCEL:-3}"
MAX_LOAD="${MAX_LOAD:-0.42}"
MAX_WAIT="${MAX_WAIT:-300}"
LOCK_FILE="${LOCK_FILE:-}"
CLIENT_CORE_1T="${CLIENT_CORE_1T:-0}"
CLIENT_CORES_4C="${CLIENT_CORES_4C:-0-3}"
SERVER_CORES="${SERVER_CORES:-4-7}"
PAUSE_S="${PAUSE_S:-0}"

usage() {
    cat >&2 <<USAGE
usage: run.sh [options]
  --bins-dir DIR           Directory for built/prebuilt binaries (default: ./out/bin)
  --out FILE               Output receipt path (.json or .jsonl; default: ./out/workflows-10k.json)
  --raw-jsonl FILE         Optional path to also write raw per-sample JSONL
  --server-bin PATH        Path to neutral c-epoll delay+503 server binary (required unless
                           ../http-c10k/c-epoll or \$BINS_DIR/c-epoll is present)
  --blood-repo DIR         Path to anomalyco/blood checkout (pinned: ${BLOOD_COMMIT})
  --allow-unpinned         Allow --blood-repo HEAD to differ from ${BLOOD_COMMIT}
  --blood BIN              Path to blood compiler binary (default: blood)
  --clang BIN              Path to clang compiler binary (default: clang)
  --build-only             Build missing (or --rebuild all) binaries, audit 0 %zmm, and exit
  --rebuild                Force rebuild of all selected binaries
  --skip-build             Never compile; require binaries in --bins-dir
  --workloads LIST         Comma-separated workload names or "all" (default: all)
  --arms LIST              Comma-separated arm names or "all" (default: all)
  --runs N                 Shorthand for --runs-complete N --runs-cancel N
  --runs-complete N        Measured ABBA rounds per completion workload (default: 10)
  --warmup-complete N      Warmup rounds per completion workload (default: 3)
  --runs-cancel N          Measured ABBA rounds per cancel workload (default: 10)
  --warmup-cancel N        Warmup rounds per cancel workload (default: 3)
  --max-load F             Max load_1m gate before starting each workload (default: 0.42)
  --max-wait S             Max seconds to wait for load gate (default: 300)
  --lock-file PATH         flock lock file path (default: tempdir/workflows-10k-bench.lock)
  --client-core-1t CPU     CPU core for 1-core arms via taskset (default: 0; "" to disable)
  --client-cores-4c SPEC   CPU list for 4-core arms via taskset (default: 0-3; "" to disable)
  --server-cores SPEC      CPU list for neutral delay server via taskset (default: 4-7; "" to disable)
  --pause-s N              Seconds to sleep between samples (default: 0)
  --smoke                  Quick smoke parity mode (count=200, 1 round, 0 warmup)
  -h, --help               Show this help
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
        --server-bin) require_val "$@"; SERVER_BIN=$2; shift 2 ;;
        --server-bin=*) SERVER_BIN=${1#--server-bin=}; shift ;;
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
        --runs) require_val "$@"; RUNS_COMPLETE=$2; RUNS_CANCEL=$2; shift 2 ;;
        --runs=*) RUNS_COMPLETE=${1#--runs=}; RUNS_CANCEL=${1#--runs=}; shift ;;
        --runs-complete) require_val "$@"; RUNS_COMPLETE=$2; shift 2 ;;
        --runs-complete=*) RUNS_COMPLETE=${1#--runs-complete=}; shift ;;
        --warmup-complete) require_val "$@"; WARMUP_COMPLETE=$2; shift 2 ;;
        --warmup-complete=*) WARMUP_COMPLETE=${1#--warmup-complete=}; shift ;;
        --runs-cancel) require_val "$@"; RUNS_CANCEL=$2; shift 2 ;;
        --runs-cancel=*) RUNS_CANCEL=${1#--runs-cancel=}; shift ;;
        --warmup-cancel) require_val "$@"; WARMUP_CANCEL=$2; shift 2 ;;
        --warmup-cancel=*) WARMUP_CANCEL=${1#--warmup-cancel=}; shift ;;
        --max-load) require_val "$@"; MAX_LOAD=$2; shift 2 ;;
        --max-load=*) MAX_LOAD=${1#--max-load=}; shift ;;
        --max-wait) require_val "$@"; MAX_WAIT=$2; shift 2 ;;
        --max-wait=*) MAX_WAIT=${1#--max-wait=}; shift ;;
        --lock-file) require_val "$@"; LOCK_FILE=$2; shift 2 ;;
        --lock-file=*) LOCK_FILE=${1#--lock-file=}; shift ;;
        --client-core-1t) require_val "$@"; CLIENT_CORE_1T=$2; shift 2 ;;
        --client-core-1t=*) CLIENT_CORE_1T=${1#--client-core-1t=}; shift ;;
        --client-cores-4c) require_val "$@"; CLIENT_CORES_4C=$2; shift 2 ;;
        --client-cores-4c=*) CLIENT_CORES_4C=${1#--client-cores-4c=}; shift ;;
        --server-cores) require_val "$@"; SERVER_CORES=$2; shift 2 ;;
        --server-cores=*) SERVER_CORES=${1#--server-cores=}; shift ;;
        --pause-s) require_val "$@"; PAUSE_S=$2; shift 2 ;;
        --pause-s=*) PAUSE_S=${1#--pause-s=}; shift ;;
        --allow-unpinned) ALLOW_UNPINNED=1; shift ;;
        --build-only) BUILD_ONLY=1; shift ;;
        --rebuild) REBUILD=1; shift ;;
        --skip-build) SKIP_BUILD=1; shift ;;
        --smoke) SMOKE=1; shift ;;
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

BINS_DIR=$(abs_path "$BINS_DIR")
OUT_FILE=$(abs_path "$OUT_FILE")
mkdir -p "$BINS_DIR" "$(dirname -- "$OUT_FILE")"
if [ -n "$RAW_JSONL" ]; then
    RAW_JSONL=$(abs_path "$RAW_JSONL")
    mkdir -p "$(dirname -- "$RAW_JSONL")"
fi

if [ -n "$SERVER_BIN" ]; then
    SERVER_BIN=$(abs_path "$SERVER_BIN")
elif [ -x "$SUITE_DIR/../http-c10k/c-epoll/c-epoll" ]; then
    SERVER_BIN=$(abs_path "$SUITE_DIR/../http-c10k/c-epoll/c-epoll")
elif [ -x "$SUITE_DIR/../http-c10k/out/bin/c-epoll" ]; then
    SERVER_BIN=$(abs_path "$SUITE_DIR/../http-c10k/out/bin/c-epoll")
elif [ -x "$BINS_DIR/c-epoll" ]; then
    SERVER_BIN="$BINS_DIR/c-epoll"
else
    SERVER_BIN=""
fi

if [ "$ARMS_ARG" = "all" ]; then
    ARMS=("${ALL_ARMS[@]}")
else
    IFS=',' read -r -a ARMS <<< "$ARMS_ARG"
fi

WORK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/workflows-10k.XXXXXX")
ORIG_CONNTRACK=""

set_conntrack_max() {
    local val=$1
    if [ ! -e "$CONNTRACK_PATH" ]; then
        return 0
    fi
    if [ -w "$CONNTRACK_PATH" ]; then
        printf '%s\n' "$val" > "$CONNTRACK_PATH"
    elif command -v sudo >/dev/null 2>&1 && sudo -n true >/dev/null 2>&1; then
        sudo -n sysctl -q -w "net.netfilter.nf_conntrack_max=${val}"
    else
        return 1
    fi
}

cleanup() {
    local rc=$?
    if [ -n "$ORIG_CONNTRACK" ]; then
        if ! set_conntrack_max "$ORIG_CONNTRACK"; then
            printf 'warning: failed to restore %s to %s\n' "$CONNTRACK_PATH" "$ORIG_CONNTRACK" >&2
        else
            printf '==> restored %s=%s\n' "$CONNTRACK_PATH" "$ORIG_CONNTRACK" >&2
        fi
        ORIG_CONNTRACK=""
    fi
    rm -rf "$WORK_DIR"
    return "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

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
        blood-sm-1t|blood-sm-4c|blood-tasks-4c)
            resolve_bin blood-wf-rel blood-release wf-blood-rel || printf '%s/blood-wf-rel\n' "$BINS_DIR" ;;
        blood-sm-thin-1t|blood-sm-thin-4c)
            resolve_bin blood-wf-thin blood-release-thin wf-blood-thin || printf '%s/blood-wf-thin\n' "$BINS_DIR" ;;
        c-epoll-sm-1t|c-epoll-sm-4c)
            resolve_bin c-wf c-epoll-sm || printf '%s/c-wf\n' "$BINS_DIR" ;;
        rust-tokio-1t|rust-tokio-4c)
            resolve_bin rust-tokio-wf rust-tokio || printf '%s/rust-tokio-wf\n' "$BINS_DIR" ;;
        rust-tokio-1t-ovf|rust-tokio-4c-ovf)
            resolve_bin rust-tokio-wf-ovf rust-tokio-ovf || printf '%s/rust-tokio-wf-ovf\n' "$BINS_DIR" ;;
        rust-tokio-1t-thin|rust-tokio-4c-thin)
            resolve_bin rust-tokio-wf-thin rust-tokio-thin || printf '%s/rust-tokio-wf-thin\n' "$BINS_DIR" ;;
        go-1t|go-4c)
            resolve_bin go-wf go || printf '%s/go-wf\n' "$BINS_DIR" ;;
        *) printf 'error: unknown arm: %s\n' "$1" >&2; exit 2 ;;
    esac
}

need_build() {
    local p=$1
    [ "$SKIP_BUILD" -eq 0 ] && { [ "$REBUILD" -eq 1 ] || [ ! -x "$p" ]; }
}

check_zmm() {
    local bp=$1
    if ! command -v objdump >/dev/null 2>&1; then
        printf 'error: objdump is required for %%zmm audit (fail closed)\n' >&2
        exit 2
    fi
    local disasm zmm
    if ! disasm=$(objdump -d "$bp" 2>"$WORK_DIR/objdump.err"); then
        printf 'error: objdump -d failed on %s: %s\n' "$bp" "$(cat "$WORK_DIR/objdump.err")" >&2
        exit 1
    fi
    zmm=$(printf '%s\n' "$disasm" | grep -c '%zmm' || true)
    if [ "$zmm" -ne 0 ]; then
        printf 'error: %s contains %s %%zmm instructions (expected 0 for x86-64-v3)\n' "$bp" "$zmm" >&2
        exit 1
    fi
}

export LC_ALL=C

need_blood_rel=0
need_blood_thin=0
need_c=0
need_rust=0
need_rust_ovf=0
need_rust_thin=0
need_go=0

for arm in "${ARMS[@]}"; do
    case "$arm" in
        blood-sm-1t|blood-sm-4c|blood-tasks-4c) need_blood_rel=1 ;;
        blood-sm-thin-1t|blood-sm-thin-4c) need_blood_thin=1 ;;
        c-epoll-sm-1t|c-epoll-sm-4c) need_c=1 ;;
        rust-tokio-1t|rust-tokio-4c) need_rust=1 ;;
        rust-tokio-1t-ovf|rust-tokio-4c-ovf) need_rust_ovf=1 ;;
        rust-tokio-1t-thin|rust-tokio-4c-thin) need_rust_thin=1 ;;
        go-1t|go-4c) need_go=1 ;;
        *) printf 'error: unknown arm: %s\n' "$arm" >&2; exit 2 ;;
    esac
done

EFFECTIVE_BLOOD_COMMIT="prebuilt-unverified"

build_blood() {
    EFFECTIVE_BLOOD_COMMIT="$BLOOD_COMMIT"
    local want_rel=$1
    local want_thin=$2
    if [ -z "$BLOOD_REPO" ]; then
        printf 'error: set --blood-repo or BLOOD_REPO to anomalyco/blood @ %s\n' "$BLOOD_COMMIT" >&2
        exit 2
    fi
    local repo
    repo=$(abs_path "$BLOOD_REPO")
    local blood_bin=$BLOOD
    case "$blood_bin" in
        /*) ;;
        */*) blood_bin=$(abs_path "$blood_bin") ;;
    esac
    if command -v git >/dev/null 2>&1 && git -C "$repo" rev-parse HEAD >/dev/null 2>&1; then
        local got
        got=$(git -C "$repo" rev-parse HEAD)
        if [ "$got" != "$BLOOD_COMMIT" ]; then
            if [ "$ALLOW_UNPINNED" -ne 1 ]; then
                printf 'error: BLOOD_REPO HEAD is %s (pinned commit is %s); pass --allow-unpinned to override\n' "$got" "$BLOOD_COMMIT" >&2
                exit 2
            fi
            printf 'warning: allowing unpinned BLOOD_REPO HEAD %s (pinned: %s)\n' "$got" "$BLOOD_COMMIT" >&2
            EFFECTIVE_BLOOD_COMMIT="$got"
        fi
    elif [ "$ALLOW_UNPINNED" -ne 1 ]; then
        printf 'error: %s is not a git checkout (cannot verify pinned commit %s); pass --allow-unpinned to override\n' "$repo" "$BLOOD_COMMIT" >&2
        exit 2
    else
        EFFECTIVE_BLOOD_COMMIT="unpinned-non-git"
    fi

    local ws="$WORK_DIR/blood-ws"
    rm -rf "$ws"
    mkdir -p "$ws/bench"
    if command -v git >/dev/null 2>&1 && git -C "$repo" rev-parse HEAD >/dev/null 2>&1; then
        git -C "$repo" archive HEAD std pkg | tar -x -C "$ws"
    else
        cp -R "$repo/std" "$ws/std"
        cp -R "$repo/pkg" "$ws/pkg"
    fi
    cp -R "$SUITE_DIR/blood" "$ws/bench/wf-bench"

    {
        printf 'Workspace {\n    members: ["std"'
        while IFS= read -r m; do
            [ "$m" = "std" ] && continue
            printf ', "%s"' "$m"
        done < <(cd "$ws" && find . -path './.blood' -prune -o -name package.blood -print | sed 's|^\./||; s|/package\.blood$||; s|^package\.blood$|.|' | LC_ALL=C sort)
        printf ']\n}\n'
    } > "$ws/workspace.blood"

    printf '==> staging & building Blood wf-bench (deps @ %s)\n' "$EFFECTIVE_BLOOD_COMMIT" >&2
    (
        cd "$ws"
        BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 BLOOD_JOBS="$BLOOD_JOBS" \
            "$blood_bin" load --stage-only .
        BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 BLOOD_JOBS="$BLOOD_JOBS" \
            "$blood_bin" --frozen check bench/wf-bench/
        BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 BLOOD_JOBS="$BLOOD_JOBS" \
            "$blood_bin" --frozen lint bench/wf-bench/
        if [ "$want_rel" -eq 1 ]; then
            BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 BLOOD_JOBS="$BLOOD_JOBS" \
                "$blood_bin" --frozen build --release bench.wf.main -o "$BINS_DIR/blood-wf-rel"
        fi
        if [ "$want_thin" -eq 1 ]; then
            BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 BLOOD_JOBS="$BLOOD_JOBS" \
                "$blood_bin" --frozen build --release --lto=thin bench.wf.main -o "$BINS_DIR/blood-wf-thin"
        fi
    )
}

build_rust() {
    local out_name=$1
    local rflags=$2
    local lto=$3
    local cgu=$4
    local td="$WORK_DIR/cargo-$out_name"
    printf '==> building %s (%s lto=%s cgu=%s)\n' "$out_name" "$rflags" "$lto" "$cgu" >&2
    (
        cd "$SUITE_DIR/rust-tokio"
        local -a extra_env=()
        if [ -n "$lto" ]; then extra_env+=("CARGO_PROFILE_RELEASE_LTO=$lto"); fi
        if [ -n "$cgu" ]; then extra_env+=("CARGO_PROFILE_RELEASE_CODEGEN_UNITS=$cgu"); fi
        env "${extra_env[@]}" RUSTFLAGS="$rflags" CARGO_TARGET_DIR="$td" \
            cargo build --release --locked
    )
    cp "$td/release/rust-tokio-wf" "$BINS_DIR/$out_name"
    chmod +x "$BINS_DIR/$out_name"
}

if [ "$BUILD_ONLY" -eq 0 ] && [ -z "$SERVER_BIN" ] && [ "$SKIP_BUILD" -eq 0 ]; then
    http_c_src="$SUITE_DIR/../http-c10k/c-epoll"
    if [ -f "$http_c_src/main.c" ]; then
        SERVER_BIN="$BINS_DIR/c-epoll"
        printf '==> building neutral c-epoll delay server -> %s\n' "$SERVER_BIN" >&2
        mkdir -p "$(dirname -- "$SERVER_BIN")"
        make -C "$http_c_src" \
            CC="$CLANG" \
            CFLAGS="-std=c11 -O3 -march=x86-64-v3 -flto=thin -pthread -Wall -Wextra" \
            LDFLAGS="-pthread -flto=thin" \
            OUT="$SERVER_BIN"
    fi
fi

do_b_rel=0
do_b_thin=0
if [ "$need_blood_rel" -eq 1 ] && need_build "$(arm_bin_path blood-sm-1t)"; then do_b_rel=1; fi
if [ "$need_blood_thin" -eq 1 ] && need_build "$(arm_bin_path blood-sm-thin-1t)"; then do_b_thin=1; fi
if [ "$do_b_rel" -eq 1 ] || [ "$do_b_thin" -eq 1 ]; then
    build_blood "$do_b_rel" "$do_b_thin"
    if [ "$need_blood_rel" -ne "$do_b_rel" ] || [ "$need_blood_thin" -ne "$do_b_thin" ]; then
        EFFECTIVE_BLOOD_COMMIT="partial-prebuilt-unverified"
    fi
fi

if [ "$need_c" -eq 1 ] && need_build "$(arm_bin_path c-epoll-sm-1t)"; then
    printf '==> building c-wf\n' >&2
    make -C "$SUITE_DIR/c-epoll" \
        CC="$CLANG" \
        CFLAGS="-std=c11 -O3 -march=x86-64-v3 -flto=thin -pthread -Wall -Wextra" \
        LDFLAGS="-flto=thin -pthread -lsqlite3" \
        OUT="$BINS_DIR/c-wf"
fi

if [ "$need_rust" -eq 1 ] && need_build "$(arm_bin_path rust-tokio-1t)"; then
    build_rust "rust-tokio-wf" "-C target-cpu=x86-64-v3" "" ""
fi
if [ "$need_rust_ovf" -eq 1 ] && need_build "$(arm_bin_path rust-tokio-1t-ovf)"; then
    build_rust "rust-tokio-wf-ovf" "-C target-cpu=x86-64-v3 -C overflow-checks=yes" "" ""
fi
if [ "$need_rust_thin" -eq 1 ] && need_build "$(arm_bin_path rust-tokio-1t-thin)"; then
    build_rust "rust-tokio-wf-thin" "-C target-cpu=x86-64-v3" "thin" "1"
fi

if [ "$need_go" -eq 1 ] && need_build "$(arm_bin_path go-1t)"; then
    printf '==> building go-wf (cgo + libsqlite3)\n' >&2
    (
        cd "$SUITE_DIR/go"
        CGO_ENABLED=1 GOAMD64=v3 CC="$CLANG" CGO_CFLAGS="-O3 -march=x86-64-v3" \
            go build -trimpath -ldflags="-s -w" -o "$BINS_DIR/go-wf" .
    )
fi

declare -A checked_paths=()
for arm in "${ARMS[@]}"; do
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
        go-1t|go-4c) ;;
        *) check_zmm "$bp" ;;
    esac
done

if [ "$BUILD_ONLY" -eq 1 ]; then
    printf '==> build complete: %s\n' "$BINS_DIR" >&2
    exit 0
fi

if [ -z "$SERVER_BIN" ] || [ ! -x "$SERVER_BIN" ]; then
    cat >&2 <<'MSG'
error: missing neutral c-epoll delay+503 server binary.
This suite (PR 2: benches/workflows-10k) depends on benches/http-c10k's neutral
c-epoll server (not duplicated here). Either pass --server-bin /path/to/c-epoll,
place a compiled c-epoll binary in --bins-dir, or check out benches/http-c10k
beside this suite (../http-c10k/c-epoll/main.c).
MSG
    exit 1
fi
check_zmm "$SERVER_BIN"

ulimit -n 262144 2>/dev/null || ulimit -n 65536 2>/dev/null || true
cur_nofile=$(ulimit -n 2>/dev/null || echo 0)
case "$cur_nofile" in
    ''|*[!0-9]*) ;;
    *)
        if [ "$cur_nofile" -lt 24000 ]; then
            printf 'warning: ulimit -n is %s (10k workflows needs >=24k FDs across client/server)\n' "$cur_nofile" >&2
        fi
        ;;
esac

if [ "$SMOKE" -eq 0 ] && [ -r "$CONNTRACK_PATH" ]; then
    cur_ct=$(cat "$CONNTRACK_PATH" 2>/dev/null || echo 0)
    case "$cur_ct" in
        ''|*[!0-9]*) ;;
        *)
            if [ "$cur_ct" -lt "$CONNTRACK_TARGET" ]; then
                if set_conntrack_max "$CONNTRACK_TARGET"; then
                    ORIG_CONNTRACK="$cur_ct"
                    printf '==> raised %s from %s to %s (will restore on exit)\n' \
                        "$CONNTRACK_PATH" "$cur_ct" "$CONNTRACK_TARGET" >&2
                else
                    printf 'warning: could not raise %s (%s < %s); TIME_WAIT churn may exhaust conntrack\n' \
                        "$CONNTRACK_PATH" "$cur_ct" "$CONNTRACK_TARGET" >&2
                fi
            fi
            ;;
    esac
fi

harness_args=(
    --bins-dir "$BINS_DIR"
    --server-bin "$SERVER_BIN"
    --out "$OUT_FILE"
    --blood-commit "$EFFECTIVE_BLOOD_COMMIT"
    --workloads "$WORKLOADS_ARG"
    --arms "$ARMS_ARG"
    --runs-complete "$RUNS_COMPLETE"
    --warmup-complete "$WARMUP_COMPLETE"
    --runs-cancel "$RUNS_CANCEL"
    --warmup-cancel "$WARMUP_CANCEL"
    --max-load "$MAX_LOAD"
    --max-wait "$MAX_WAIT"
    --client-core-1t "$CLIENT_CORE_1T"
    --client-cores-4c "$CLIENT_CORES_4C"
    --server-cores "$SERVER_CORES"
    --pause-s "$PAUSE_S"
)
if [ -n "$RAW_JSONL" ]; then
    harness_args+=(--raw-jsonl "$RAW_JSONL")
fi
if [ -n "$LOCK_FILE" ]; then
    harness_args+=(--lock-file "$LOCK_FILE")
fi
if [ -n "$BLOOD" ]; then
    harness_args+=(--blood-bin "$BLOOD")
fi
if [ "$SMOKE" -eq 1 ]; then
    harness_args+=(--smoke)
fi

# Do NOT use `exec` here so the EXIT trap always restores nf_conntrack_max and cleans WORK_DIR.
python3 -B "$SUITE_DIR/harness.py" "${harness_args[@]}"