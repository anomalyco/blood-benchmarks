#!/bin/sh
# Local scheduler workloads. The optional upstream evaluation has its own protocol.
set -eu
export LC_ALL=C

fail() { printf 'run.sh: %s\n' "$*" >&2; exit 1; }
usage() { printf 'run.sh: %s\n' "$*" >&2; exit 2; }

# Both runners accept the same wire format. Keep u64 digests as decimal strings:
# conversion to a JSON floating-point number would lose low bits on some readers.
parse_result() {
    jq -eRsc --arg rt "$1" --arg id "$2" --arg arg "$3" --arg req "$4" '
        def uint:
            test("^(0|[1-9][0-9]*)$") and
            (length < 20 or (length == 20 and . <= "18446744073709551615"));
        def fields($tag; $names):
            split(" ") as $f |
            if $f[0] != $tag or ($f|length) != ($names|length)+1 then error("bad " + $tag) else
                reduce $f[1:][] as $item ({};
                    ($item|split("=")) as $kv |
                    if ($kv|length) != 2 or has($kv[0]) then error("bad field")
                    else .[$kv[0]] = $kv[1] end) |
                if keys != ($names|sort) then error("wrong fields") else . end
            end;
        def number: if uint then tonumber else error("expected unsigned integer") end;
        split("\n") | map(select(length > 0)) as $lines |
        ($lines[-1] | fields("RESULT";
            ["workload","runtime","threads","width","arg","elapsed_ns","cpu_ns","idle_cpu_ns",
             "ops","p50_ns","p99_ns","p999_ns","max_ns","checksum"])) |
        if .workload != $id or .arg != $arg or
           .runtime != {blood:"blood_pool",c:"c_pthreads",go:"go",rust:"rust_rt"}[$rt] or
           ($req != "auto" and $req != "0" and .threads != $req) or
           (.checksum|uint|not) or ($id == "steady" and .checksum != "0")
        then error("wrong row or checksum") else . end |
        if .threads == "auto" then .threads = "0" else . end |
        (.threads,.width,.elapsed_ns,.cpu_ns,.idle_cpu_ns,.ops,.p50_ns,.p99_ns,.p999_ns,.max_ns) |= number |
        if .elapsed_ns == 0 or .width == 0 then error("invalid time or width") else . end |
        .windows = [$lines[:-1][] | fields("WINDOW";
            ["sec","ops","width","lag_p50_ns","lag_p99_ns"]) | map_values(number)] |
        .requested = $req'
}
if [ "${1:-}" = --parse-result ]; then shift; parse_result "$@"; exit; fi

here=$(CDPATH= cd -P "$(dirname "$0")" && pwd -P)
root=$(CDPATH= cd -P "$here/../.." && pwd -P)
pin=21cb22747dc430b7e3b1e6e494995be96a04a7bf
BIN_DIR=${BIN_DIR:-${TMPDIR:-/tmp}/sched-bench-$(id -u)}
BLOOD=${BLOOD:-blood}
BLOOD_DEV=${BLOOD_DEV:-blood-dev}
BLOOD_WRAP=${BLOOD_WRAP:-}
CC=${CC:-cc}
GO=${GO:-go}
CARGO=${CARGO:-cargo}
RUNS=${RUNS:-6}
WARMUPS=${WARMUPS:-1}
THREADS=${THREADS:-8}
ONLY=${ONLY:-'s1 s2 s3 s4 s5 s6 r1 r2 r3 r4 steady'}
build=yes
measure=yes
wrapper=no
for opt do
    case "$opt" in
        --build-only) measure=no ;;
        --skip-build) build=no ;;
        --eval-wrapper) wrapper=yes ;;
        *) usage 'usage: run.sh [--build-only | --skip-build] [--eval-wrapper]' ;;
    esac
done
[ "$build$measure" != nono ] || usage 'conflicting build options'
case "$RUNS" in ''|0*|*[!0-9]*) usage 'RUNS must be positive' ;; esac
case "$WARMUPS" in ''|0?*|*[!0-9]*) usage 'invalid WARMUPS' ;; esac

# Resolve even a not-yet-created BIN_DIR via its nearest existing ancestor.
case "$BIN_DIR" in /*) ;; *) BIN_DIR=$PWD/$BIN_DIR ;; esac
parent=$BIN_DIR
while [ ! -d "$parent" ]; do
    case "${parent##*/}" in ..) usage 'unresolved .. in BIN_DIR' ;; esac
    parent=$(dirname "$parent")
done
outside() {
    real=$(CDPATH= cd -P "$1" && pwd -P)
    case "$real/" in "$root/"*) usage 'BIN_DIR must be outside the repository' ;; esac
}
outside "$parent"
mkdir -p "$BIN_DIR"
outside "$BIN_DIR"
BIN_DIR=$real
OUT=${OUT:-$BIN_DIR/scheduler.jsonl}
work=$(mktemp -d "$BIN_DIR/run.XXXXXXXX")
trap 'rm -rf "$work"' 0
trap 'exit 1' HUP INT TERM

# Resolve relative executable paths before entering staged packages.
executable() {
    case "$1" in /*) printf '%s\n' "$1" ;; */*) printf '%s\n' "$PWD/$1" ;; *) printf '%s\n' "$1" ;; esac
}
BLOOD=$(executable "$BLOOD")
BLOOD_DEV=$(executable "$BLOOD_DEV")
CC=$(executable "$CC")
GO=$(executable "$GO")
CARGO=$(executable "$CARGO")
if [ -n "${BLOOD_DB:-}" ]; then
    case "$BLOOD_DB" in /*) ;; *) BLOOD_DB=$PWD/$BLOOD_DB ;; esac
fi
if [ "$wrapper" = yes ]; then
    [ -n "${BLOOD_SRC:-}" ] || usage '--eval-wrapper requires BLOOD_SRC (private checkout)'
    [ "$(git -C "$BLOOD_SRC" rev-parse HEAD)" = "$pin" ] || usage 'wrong scheduler-eval revision'
    [ -z "$(git -C "$BLOOD_SRC" status --porcelain -- bench/scheduler-eval)" ] || usage 'modified scheduler-eval checkout'
fi

os=$(uname -s)
unset LD_PRELOAD BLOOD_THREADS GOMAXPROCS BLOOD_RT_SCRUB BLOOD_RT_NOCACHE RAYON_NUM_THREADS
case "$(uname -m)" in
    x86_64|amd64) target=x86-64-v3; isa=-march=$target; export GOAMD64=v3 GODEBUG=cpu.avx512f=off,cpu.avx512bw=off,cpu.avx512vl=off,cpu.avx512cd=off,cpu.avx512dq=off ;;
    *) target=native; isa=-mcpu=native ;;
esac

build_all() {
    mkdir "$work/blood"
    cp "$here"/blood/*.blood "$work/blood/"
    (
        cd "$work/blood"
        export BLOOD_CPU=$target BLOOD_DB=${BLOOD_DB:-$work/db}
        set -f
        # BLOOD_WRAP is a whitespace-separated argv prefix, as in scheduler-eval.
        # shellcheck disable=SC2086
        set -- $BLOOD_WRAP "$BLOOD"
        case "$("$@" --version)" in 'blood 0.0.'*|'blood 0.1.'*) ;; *) usage 'expected Blood 0.0.* or 0.1.*' ;; esac
        "$@" build --release bench.sched.main -o "$BIN_DIR/sched-bench-blood"
    )
    set --
    for src in "$here"/c/*.c; do
        case "$src" in */thread_count.c) continue ;; esac
        set -- "$@" "$src"
    done
    "$CC" -std=c11 -D_GNU_SOURCE -O3 "$isa" -pthread "$@" -o "$BIN_DIR/sched-bench-c"
    if [ "$os" = Linux ]; then
        "$CC" -std=c11 -D_GNU_SOURCE -O2 -fPIC -shared "$here/c/thread_count.c" \
            -o "$BIN_DIR/thread_count.so" -ldl -pthread
    fi
    (cd "$here/go" && "$GO" build -trimpath -buildvcs=false -o "$BIN_DIR/sched-bench-go" .)
    (
        cd "$here/rust"
        unset CARGO_ENCODED_RUSTFLAGS
        export CARGO_TARGET_DIR="$BIN_DIR/target" RUSTFLAGS="-C target-cpu=$target"
        "$CARGO" build --release --locked
        cp "$CARGO_TARGET_DIR/release/scheduler-bench" "$BIN_DIR/sched-bench-rust"
    )
}
if [ "$build" = yes ]; then
    for dest in sched-bench-blood sched-bench-c sched-bench-go sched-bench-rust thread_count.so target; do
        [ ! -L "$BIN_DIR/$dest" ] || usage 'unexpected symlink in BIN_DIR'
    done
    build_all >&2
fi
for rt in blood c go rust; do
    [ -x "$BIN_DIR/sched-bench-$rt" ] || fail "missing sched-bench-$rt"
done
if [ "$os" = Linux ]; then [ -f "$BIN_DIR/thread_count.so" ] || fail 'missing thread_count.so'; fi
[ "$measure" = yes ] || exit 0
command -v jq >/dev/null || usage 'jq 1.6 or newer is required'

# Upstream run.sh owns w1..w8. The same build exposes w9..w16 only as direct CLI workloads.
eval_wrapper() {
    eval_bin=$BIN_DIR/eval
    status=0
    BLOOD="$BLOOD" BLOOD_WRAP="$BLOOD_WRAP" CC="$CC" \
        "$BLOOD_DEV" bench-scheduler-eval --repo "$BLOOD_SRC" --bin-dir "$eval_bin" \
        -- --runs "$RUNS" --warmups "$WARMUPS" --rust rt >"$work/eval" || status=$?
    # Omit the upstream host and toolchain banner from shareable output.
    awk '/^w[1-8]  / { rows=1 } rows && !/^host: /' "$work/eval"
    case "$status" in 0|3) ;; *) exit "$status" ;; esac
    for w in w9 w10 w11 w12 w13 w14 w15 w16; do
        ref=
        for rt in blood c go rust; do
            if [ ! -x "$eval_bin/se-$rt" ]; then status=3; continue; fi
            set -- "$eval_bin/se-$rt" "$w"
            case "$rt" in blood) set -- "$@" pool ;; rust) set -- "$@" rt ;; esac
            set -- "$@" 8
            case "$w" in w15) set -- "$@" bitrev ;; esac
            rc=0
            BLOOD_THREADS=8 "$timeout_cmd" -k 1 30 "$@" > "$work/brownout" || rc=$?
            case "$rc" in
                0) ;;
                3|124|137) printf '%s %s incomplete (exit %s)\n' "$w" "$rt" "$rc" >&2; status=3; continue ;;
                *) fail "$w $rt failed (exit $rc)" ;;
            esac
            sum=$(sed -n 's/^RESULT .* checksum=\([0-9][0-9]*\)$/\1/p' "$work/brownout")
            [ -n "$sum" ] || fail "missing $w $rt checksum"
            ref=${ref:-$sum}
            [ "$ref" = "$sum" ] || fail "$w $rt checksum mismatch: $sum != $ref"
            cat "$work/brownout"
        done
    done
    return "$status"
}

# Keep the watchdog and the interposer out of the benchmark's measured region.
timeout_cmd=$(command -v timeout || command -v gtimeout || usage 'install timeout or gtimeout')
invoke() {
    set -- "$BIN_DIR/sched-bench-$rt" "$id" "$threads" "$arg"
    if [ "$phase" = verify ] && [ "$os" = Linux ]; then
        set -- env LD_PRELOAD="$BIN_DIR/thread_count.so" "$@"
    elif [ "$phase" = scrub ]; then
        set -- env BLOOD_RT_SCRUB=1 BLOOD_RT_NOCACHE=1 "$@"
    fi
    limit=60
    if [ "$id" = s1 ]; then limit=5; fi
    rc=0
    "$timeout_cmd" -k 1 "$limit" "$@" >"$work/stdout" 2>"$work/stderr" || rc=$?
    if [ "$rc" -ne 0 ]; then
        case "$rc" in 3|124|137) printf '%s %s %s incomplete (exit %s)\n' "$rt" "$id" "$arg" "$rc" >&2; exit 3 ;; esac
        fail "$rt $id $arg exited $rc ($phase)"
    fi
    result=$(parse_result "$rt" "$id" "$arg" "$threads" <"$work/stdout") || fail "invalid $rt $id $arg result"
    if [ "$id" != steady ]; then
        pair=$(printf '%s\n' "$result" | jq -r '"\(.checksum) \(.ops)"')
        got=${pair%% *}
        ops=${pair#* }
        want=${want:-$got}
        want_ops=${want_ops:-$ops}
        [ "$got" = "$want" ] || fail "checksum mismatch: $rt $id $arg ($phase) $got != $want"
        [ "$ops" = "$want_ops" ] || fail "ops mismatch: $rt $id $arg ($phase) $ops != $want_ops"
    fi
    case "$phase" in
        verify)
            awk '/^THREADS created=[0-9]+ peak=[0-9]+$/ {
                sub(/created=/,"",$2); sub(/peak=/,"",$3)
                printf "{\"created\":%s,\"peak\":%s}\n",$2,$3; seen=1
            } END {if (!seen) print "null"}' "$work/stderr" >"$work/$rt.threads"
            ;;
        timed)
            printf '%s\n' "$result" | jq -c --argjson round "$round" --argjson slot "$slot" \
                --slurpfile counts "$work/$rt.threads" \
                '. + {round:$round,slot:$slot,pthreads:$counts[0]}' >>"$OUT"
            ;;
    esac
}

run_row() {
    want=
    want_ops=
    phase=verify
    for rt in blood c go rust; do invoke; done
    if [ "$id" != steady ]; then rt=blood; phase=scrub; invoke; fi
    n=0
    set -- blood c go rust
    while [ "$n" -lt "$((RUNS + WARMUPS))" ]; do
        n=$((n + 1))
        round=$((n - WARMUPS))
        phase=warmup
        if [ "$round" -gt 0 ]; then phase=timed; fi
        slot=0
        for rt do
            slot=$((slot + 1))
            invoke
        done
        first=$1; shift; set -- "$@" "$first"
    done
}

set -f
mkdir -p "$(dirname "$OUT")"
: >"$OUT"
for threads in $(printf '%s\n' "$THREADS" | tr ',' ' '); do
    case "$threads" in
        0|auto) unset BLOOD_THREADS GOMAXPROCS ;;
        0*|*[!0-9]*) usage 'invalid THREADS' ;;
        *) export BLOOD_THREADS=$threads GOMAXPROCS=$threads ;;
    esac
    for row in $(printf '%s\n' "$ONLY" | tr ',' ' '); do
        id=${row%%=*}
        case "$id" in
            s1) arg=128 ;; s2) arg=bal:24 ;; s3) arg=64:1:8 ;; s4) arg=mpmc:64 ;;
            s5) arg=200:3 ;; s6) arg=99 ;; r1) arg=256:8 ;; r2) arg=64:4 ;;
            r3) arg=4:15000000:16:50 ;; r4) arg=50000 ;; steady) arg=4000:4 ;;
            *) usage 'ONLY accepts s1..s6, r1..r4 and steady' ;;
        esac
        if [ "$id" != "$row" ]; then arg=${row#*=}; fi
        case "$arg" in ''|*[!a-z0-9:]*) usage 'invalid workload argument' ;; esac
        if [ "$id" = r1 ]; then
            pairs=${arg%%:*}
            case "$pairs" in ''|0*|*[!0-9]*) usage 'invalid r1 pair count' ;; esac
            need=$((2 * pairs + 64))
            soft=$(ulimit -n)
            if [ "$soft" != unlimited ] && [ "$soft" -lt "$need" ]; then
                ulimit -Sn "$need" || { printf 'r1 needs at least %s file descriptors\n' "$need" >&2; exit 3; }
            fi
        fi
        run_row
    done
done
[ -s "$OUT" ] || usage 'empty selection'
printf '%s\n' '| Work | Arg | Requested | Runtime | Width | Median ms | Ops/s | p99 µs | pthreads created/peak |' \
    '|---|---|---:|---|---:|---:|---:|---:|---:|'
jq -rs '
    def med: sort | length as $n | (.[(($n-1)/2|floor)] + .[($n/2|floor)])/2;
    def ms: (med/1000|round)/1000;
    group_by(.workload,.arg,.requested,.runtime)[] |
    .[0] as $s | [$s.workload,$s.arg,$s.requested,$s.runtime,
      (map(.width)|unique|join(",")), (map(.elapsed_ns)|ms),
      (map(.ops*1e9/.elapsed_ns)|med|round), (map(.p99_ns)|med|round/1000),
      ($s.pthreads | if . == null then "—" else "\(.created)/\(.peak)" end)] |
    "| " + join(" | ") + " |"' "$OUT"
if [ "$wrapper" = yes ]; then unset BLOOD_THREADS GOMAXPROCS; eval_wrapper; fi
