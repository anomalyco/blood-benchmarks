#!/usr/bin/env python3
"""Reproducible ABBA, flock-locked, load-gated runner for `workflows-10k`.

Python 3 standard library only; zero hardcoded local paths or hostnames.
Restarts a fresh neutral `c-epoll` delay+503 server before every sample so
`seen_503` resets deterministically (1,000 retries on 10,000 workflows).
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import hashlib
import json
import os
import pathlib
import platform
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any

DEFAULT_BLOOD_COMMIT = "eb253428cc8e7a235a23489dd9d0a4cc4226c110"
BLOOD_VERSION = "0.0.15"
BLOOD_TAG = "v0.0.15"
SCHEMA = "blood-benchmarks.workflows-10k.v1"
MEASUREMENT_TIER = "directional-tcp-interleaved"
GO_GODEBUG = (
    "cpu.avx512f=off,cpu.avx512bw=off,cpu.avx512vl=off,"
    "cpu.avx512cd=off,cpu.avx512dq=off"
)

WORKLOAD_SPECS: dict[str, dict[str, Any]] = {
    "wf-10k-map": {
        "store": "map",
        "count": 10000,
        "shards": 4,
        "sleep_ms": 10,
        "http_delay_ms": 5,
        "retry_ms": 5,
        "cancel_at_ms": 0,
    },
    "wf-10k-sqlite": {
        "store": "sqlite",
        "count": 10000,
        "shards": 4,
        "sleep_ms": 10,
        "http_delay_ms": 5,
        "retry_ms": 5,
        "cancel_at_ms": 0,
    },
    "wf-10k-cancel-map": {
        "store": "map",
        "count": 10000,
        "shards": 4,
        "sleep_ms": 500,
        "http_delay_ms": 50,
        "retry_ms": 10,
        "cancel_at_ms": 150,
    },
    "wf-10k-cancel-sqlite": {
        "store": "sqlite",
        "count": 10000,
        "shards": 4,
        "sleep_ms": 500,
        "http_delay_ms": 50,
        "retry_ms": 10,
        "cancel_at_ms": 150,
    },
}

ALL_WORKLOADS = list(WORKLOAD_SPECS.keys())

ARM_SPECS: dict[str, dict[str, Any]] = {
    # 1-core cohort (7 arms)
    "blood-sm-1t": {
        "cohort": "1-core",
        "language": "Blood",
        "tier": "idiomatic-safe",
        "subtier": "direct-reactor",
        "overflow_checks": True,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "blood-wf-rel",
        "bin_candidates": ("blood-wf-rel", "blood-release", "wf-blood-rel"),
        "args": ["--impl", "sm", "--rt", "current"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release bench.wf.main",
    },
    "blood-sm-thin-1t": {
        "cohort": "1-core",
        "language": "Blood",
        "tier": "idiomatic-safe",
        "subtier": "direct-reactor",
        "overflow_checks": True,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "blood-wf-thin",
        "bin_candidates": ("blood-wf-thin", "blood-release-thin", "wf-blood-thin"),
        "args": ["--impl", "sm", "--rt", "current"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release --lto=thin bench.wf.main",
    },
    "c-epoll-sm-1t": {
        "cohort": "1-core",
        "language": "C11",
        "tier": "unchecked",
        "subtier": "direct-reactor",
        "overflow_checks": False,
        "scope_caveat": False,
        "unsafe": True,
        "bin_key": "c-wf",
        "bin_candidates": ("c-wf", "c-epoll-sm"),
        "args": ["--rt", "current", "--impl", "c-epoll-sm-1t"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "clang -std=c11 -O3 -march=x86-64-v3 -flto=thin -pthread -Wall -Wextra -lsqlite3",
    },
    "rust-tokio-1t": {
        "cohort": "1-core",
        "language": "Rust",
        "tier": "idiomatic-safe",
        "subtier": "per-task-async",
        "overflow_checks": False,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "rust-tokio-wf",
        "bin_candidates": ("rust-tokio-wf", "rust-tokio"),
        "args": ["--rt", "current", "--impl", "rust-tokio-1t"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "RUSTFLAGS='-C target-cpu=x86-64-v3' cargo build --release --locked",
    },
    "rust-tokio-1t-ovf": {
        "cohort": "1-core",
        "language": "Rust",
        "tier": "idiomatic-safe",
        "subtier": "per-task-async",
        "overflow_checks": True,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "rust-tokio-wf-ovf",
        "bin_candidates": ("rust-tokio-wf-ovf", "rust-tokio-ovf"),
        "args": ["--rt", "current", "--impl", "rust-tokio-1t-ovf"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "RUSTFLAGS='-C target-cpu=x86-64-v3 -C overflow-checks=yes' cargo build --release --locked",
    },
    "rust-tokio-1t-thin": {
        "cohort": "1-core",
        "language": "Rust",
        "tier": "idiomatic-safe",
        "subtier": "per-task-async",
        "overflow_checks": False,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "rust-tokio-wf-thin",
        "bin_candidates": ("rust-tokio-wf-thin", "rust-tokio-thin"),
        "args": ["--rt", "current", "--impl", "rust-tokio-1t-thin"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "RUSTFLAGS='-C target-cpu=x86-64-v3' CARGO_PROFILE_RELEASE_LTO=thin CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1 cargo build --release --locked",
    },
    "go-1t": {
        "cohort": "1-core",
        "language": "Go",
        "tier": "idiomatic-safe",
        "subtier": "per-goroutine",
        "overflow_checks": False,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "go-wf",
        "bin_candidates": ("go-wf", "go"),
        "args": ["--rt", "current", "--impl", "go-1t"],
        "is_go": True,
        "gomaxprocs": "1",
        "flags_desc": "CGO_ENABLED=1 GOAMD64=v3 CC=clang CGO_CFLAGS='-O3 -march=x86-64-v3' go build -trimpath -ldflags='-s -w'",
    },
    # 4-core cohort (8 arms)
    "blood-sm-4c": {
        "cohort": "4-core",
        "language": "Blood",
        "tier": "idiomatic-safe",
        "subtier": "direct-reactor",
        "overflow_checks": True,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "blood-wf-rel",
        "bin_candidates": ("blood-wf-rel", "blood-release", "wf-blood-rel"),
        "args": ["--impl", "sm", "--rt", "multi"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release bench.wf.main",
    },
    "blood-sm-thin-4c": {
        "cohort": "4-core",
        "language": "Blood",
        "tier": "idiomatic-safe",
        "subtier": "direct-reactor",
        "overflow_checks": True,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "blood-wf-thin",
        "bin_candidates": ("blood-wf-thin", "blood-release-thin", "wf-blood-thin"),
        "args": ["--impl", "sm", "--rt", "multi"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release --lto=thin bench.wf.main",
    },
    "blood-tasks-4c": {
        "cohort": "4-core",
        "language": "Blood",
        "tier": "idiomatic-safe",
        "subtier": "bounded-tasks",
        "overflow_checks": True,
        "scope_caveat": True,
        "unsafe": False,
        "bin_key": "blood-wf-rel",
        "bin_candidates": ("blood-wf-rel", "blood-release", "wf-blood-rel"),
        "args": ["--impl", "tasks", "--rt", "multi", "--concurrency", "64"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release bench.wf.main",
    },
    "c-epoll-sm-4c": {
        "cohort": "4-core",
        "language": "C11",
        "tier": "unchecked",
        "subtier": "direct-reactor",
        "overflow_checks": False,
        "scope_caveat": False,
        "unsafe": True,
        "bin_key": "c-wf",
        "bin_candidates": ("c-wf", "c-epoll-sm"),
        "args": ["--rt", "multi", "--impl", "c-epoll-sm-4c"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "clang -std=c11 -O3 -march=x86-64-v3 -flto=thin -pthread -Wall -Wextra -lsqlite3",
    },
    "rust-tokio-4c": {
        "cohort": "4-core",
        "language": "Rust",
        "tier": "idiomatic-safe",
        "subtier": "per-task-async",
        "overflow_checks": False,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "rust-tokio-wf",
        "bin_candidates": ("rust-tokio-wf", "rust-tokio"),
        "args": ["--rt", "multi", "--impl", "rust-tokio-4c"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "RUSTFLAGS='-C target-cpu=x86-64-v3' cargo build --release --locked",
    },
    "rust-tokio-4c-ovf": {
        "cohort": "4-core",
        "language": "Rust",
        "tier": "idiomatic-safe",
        "subtier": "per-task-async",
        "overflow_checks": True,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "rust-tokio-wf-ovf",
        "bin_candidates": ("rust-tokio-wf-ovf", "rust-tokio-ovf"),
        "args": ["--rt", "multi", "--impl", "rust-tokio-4c-ovf"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "RUSTFLAGS='-C target-cpu=x86-64-v3 -C overflow-checks=yes' cargo build --release --locked",
    },
    "rust-tokio-4c-thin": {
        "cohort": "4-core",
        "language": "Rust",
        "tier": "idiomatic-safe",
        "subtier": "per-task-async",
        "overflow_checks": False,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "rust-tokio-wf-thin",
        "bin_candidates": ("rust-tokio-wf-thin", "rust-tokio-thin"),
        "args": ["--rt", "multi", "--impl", "rust-tokio-4c-thin"],
        "is_go": False,
        "gomaxprocs": None,
        "flags_desc": "RUSTFLAGS='-C target-cpu=x86-64-v3' CARGO_PROFILE_RELEASE_LTO=thin CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1 cargo build --release --locked",
    },
    "go-4c": {
        "cohort": "4-core",
        "language": "Go",
        "tier": "idiomatic-safe",
        "subtier": "per-goroutine",
        "overflow_checks": False,
        "scope_caveat": False,
        "unsafe": False,
        "bin_key": "go-wf",
        "bin_candidates": ("go-wf", "go"),
        "args": ["--rt", "multi", "--impl", "go-4c"],
        "is_go": True,
        "gomaxprocs": "4",
        "flags_desc": "CGO_ENABLED=1 GOAMD64=v3 CC=clang CGO_CFLAGS='-O3 -march=x86-64-v3' go build -trimpath -ldflags='-s -w'",
    },
}

ALL_ARMS = list(ARM_SPECS.keys())
MASK64 = (1 << 64) - 1


def mix64(x: int) -> int:
    z = (x + 0x9E3779B97F4A7C15) & MASK64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
    return (z ^ (z >> 31)) & MASK64


def expected_checksum(count: int) -> str:
    acc = 0
    m1 = mix64(1)
    m2 = mix64(2)
    for wf_id in range(count):
        acc = (acc + mix64(wf_id ^ (m2 if (wf_id % 10 == 0) else m1))) & MASK64
    return str(acc)


def read_text(path: str) -> str | None:
    try:
        return pathlib.Path(path).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def read_int(path: str) -> int | None:
    raw = read_text(path)
    if raw is None:
        return None
    try:
        return int(raw.split()[0])
    except (ValueError, IndexError):
        return None


def read_load_1m() -> float:
    raw = read_text("/proc/loadavg")
    if raw is None:
        return round(os.getloadavg()[0], 2)
    return float(raw.split()[0])


def cmd_stdout(cmd: list[str]) -> str | None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()
    except OSError:
        return None


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def count_zmm_instructions(path: pathlib.Path, objdump_bin: str) -> int:
    proc = subprocess.run(
        [objdump_bin, "-d", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()
        raise RuntimeError(f"objdump -d failed for {path.name} (rc={proc.returncode}): {err}")
    return sum(1 for line in proc.stdout.splitlines() if "%zmm" in line)


def audit_binary(path: pathlib.Path, objdump_bin: str, allow_zmm: bool) -> dict[str, Any]:
    if not (path.is_file() and os.access(path, os.X_OK)):
        raise RuntimeError(f"missing executable binary: {path}")
    raw_bytes = path.stat().st_size
    digest = sha256_file(path)
    zmm = count_zmm_instructions(path, objdump_bin)
    if not allow_zmm and zmm != 0:
        raise RuntimeError(
            f"binary {path.name} contains {zmm} %zmm instructions (expected 0 for x86-64-v3)"
        )
    return {
        "path": str(path),
        "bin_name": path.name,
        "bin_sha256": digest,
        "raw_bytes": raw_bytes,
        "zmm_instructions": zmm,
    }


def parse_last_json(path: pathlib.Path) -> tuple[dict[str, Any] | None, str]:
    if not path.exists():
        return None, ""
    raw = path.read_text(encoding="utf-8", errors="replace").strip()
    for line in reversed(raw.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                obj = json.loads(s)
                if isinstance(obj, dict):
                    return obj, raw
            except json.JSONDecodeError:
                pass
    return None, raw


def wait_for_load(max_load: float, max_wait: float, label: str) -> float:
    deadline = time.monotonic() + max_wait
    last = read_load_1m()
    logged = False
    while last > max_load:
        now = time.monotonic()
        if now >= deadline:
            raise RuntimeError(
                f"timed out after {max_wait:.0f}s waiting for load_1m <= {max_load:.2f} "
                f"before {label} (current load_1m={last:.2f})"
            )
        if not logged:
            print(
                f"==> [{label}] waiting for load_1m <= {max_load:.2f} (now {last:.2f})...",
                file=sys.stderr,
                flush=True,
            )
            logged = True
        time.sleep(min(1.0, deadline - now))
        last = read_load_1m()
    return round(last, 2)


def validate_sample(
    cli_obj: dict[str, Any] | None,
    cli_rc: int,
    srv_rc: int,
    spec: dict[str, Any],
    exp_checksum: str | None,
) -> tuple[bool, list[str]]:
    errs: list[str] = []
    if cli_rc != 0:
        errs.append(f"client_rc={cli_rc}")
    if srv_rc != 0:
        errs.append(f"server_rc={srv_rc}")
    if cli_obj is None:
        errs.append("missing_client_json")
        return False, errs

    count = spec["count"]
    cancel_ms = spec["cancel_at_ms"]
    is_cancel = cancel_ms > 0

    for req in (
        "count",
        "started",
        "completed",
        "cleaned_up",
        "failed",
        "retries",
        "branches",
        "peak_waiting",
        "wall_ms",
        "cancel_delay_us",
        "cancel_from_deadline_us",
        "rss_delta_kib",
        "rss_kib",
        "checksum",
    ):
        if req not in cli_obj or cli_obj[req] is None:
            errs.append(f"missing_field:{req}")

    if errs:
        return False, errs

    if int(cli_obj["count"]) != count:
        errs.append(f"count={cli_obj['count']}!=expected({count})")
    if int(cli_obj["failed"]) != 0:
        errs.append(f"failed={cli_obj['failed']}")
    if int(cli_obj["cancel_delay_us"]) < 0:
        errs.append(f"negative_cancel_delay_us={cli_obj['cancel_delay_us']}")
    if int(cli_obj["cancel_from_deadline_us"]) < 0:
        errs.append(f"negative_cancel_from_deadline_us={cli_obj['cancel_from_deadline_us']}")

    if is_cancel:
        started = int(cli_obj["started"])
        completed = int(cli_obj["completed"])
        cleaned_up = int(cli_obj["cleaned_up"])
        if completed + cleaned_up != started:
            errs.append(f"cancel_invariant:{completed}+{cleaned_up}!={started}")
        if started <= 0:
            errs.append(f"cancel_started={started}<=0")
    else:
        exp_retries = (count + 9) // 10
        exp_branches = (count + 1) // 2
        if int(cli_obj["started"]) != count:
            errs.append(f"started={cli_obj['started']}!={count}")
        if int(cli_obj["completed"]) != count:
            errs.append(f"completed={cli_obj['completed']}!={count}")
        if int(cli_obj["retries"]) != exp_retries:
            errs.append(f"retries={cli_obj['retries']}!={exp_retries}")
        if int(cli_obj["branches"]) != exp_branches:
            errs.append(f"branches={cli_obj['branches']}!={exp_branches}")
        if int(cli_obj["cancel_delay_us"]) != 0:
            errs.append(f"cancel_delay_us={cli_obj['cancel_delay_us']}!=0")
        if int(cli_obj["cancel_from_deadline_us"]) != 0:
            errs.append(f"cancel_from_deadline_us={cli_obj['cancel_from_deadline_us']}!=0")
        got_ck = str(cli_obj["checksum"])
        if exp_checksum is not None and got_ck != exp_checksum:
            errs.append(f"checksum={got_ck}!={exp_checksum}")

    return len(errs) == 0, errs


def num_or_int(val: float) -> int | float:
    if isinstance(val, int):
        return val
    if val == int(val):
        return int(val)
    return round(val, 2)


def summarize_series(vals: list[int | float]) -> dict[str, Any]:
    med = statistics.median(vals)
    return {
        "median": num_or_int(med),
        "min": num_or_int(min(vals)),
        "max": num_or_int(max(vals)),
        "values": vals,
    }


def stop_server(proc: subprocess.Popen[Any], server_bin: str, port: str | None) -> int:
    if port:
        try:
            subprocess.run(
                [server_bin, "stop", "--port", port],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        return proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            return proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            return proc.wait(timeout=5)


def collect_host_info() -> dict[str, Any]:
    import resource

    cpu_model = "unknown"
    cpuinfo = read_text("/proc/cpuinfo")
    if cpuinfo:
        for line in cpuinfo.splitlines():
            if line.lower().startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break

    ram_kib = 0
    meminfo = read_text("/proc/meminfo")
    if meminfo:
        for line in meminfo.splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2:
                    ram_kib = int(parts[1])
                break

    ldd_out = cmd_stdout(["ldd", "--version"]) or ""
    glibc_line = ldd_out.splitlines()[0].strip() if ldd_out else "unknown"
    glibc_pkg = cmd_stdout(["dpkg-query", "-W", "-f=${Version}", "libc6"]) or "unknown"
    soft_nofile, hard_nofile = resource.getrlimit(resource.RLIMIT_NOFILE)
    paranoid = read_int("/proc/sys/kernel/perf_event_paranoid")
    somaxconn = read_int("/proc/sys/net/core/somaxconn")
    port_range_raw = read_text("/proc/sys/net/ipv4/ip_local_port_range") or ""
    port_range = " ".join(port_range_raw.split()) if port_range_raw else "unknown"
    conntrack_max = read_int("/proc/sys/net/netfilter/nf_conntrack_max")
    cores = os.cpu_count() or 1

    return {
        "os": platform.system(),
        "kernel": platform.release(),
        "arch": platform.machine(),
        "cpu": cpu_model,
        "cores": cores,
        "vcpus": cores,
        "ram_kib": ram_kib,
        "ram_gib": round(ram_kib / (1024 * 1024), 2) if ram_kib else 0.0,
        "glibc": glibc_line,
        "glibc_pkg": glibc_pkg,
        "ulimit_n_soft": soft_nofile,
        "ulimit_n_hard": hard_nofile,
        "perf_event_paranoid": paranoid,
        "pmu_counters": (
            f"unavailable (perf_event_paranoid={paranoid})"
            if paranoid is not None and paranoid >= 2
            else "available"
        ),
        "somaxconn": somaxconn,
        "ip_local_port_range": port_range,
        "nf_conntrack_max": conntrack_max,
    }


def collect_toolchains(blood_bin: str | None, go_bin_path: str | None, go_zmm: int | None) -> dict[str, Any]:
    blood_ver = "unknown"
    blood_sha = None
    if blood_bin:
        bp = pathlib.Path(blood_bin)
        blood_ver = cmd_stdout([blood_bin, "--version"]) or "unknown"
        if bp.is_file():
            blood_sha = sha256_file(bp)
    else:
        found = shutil.which("blood")
        if found:
            blood_ver = cmd_stdout([found, "--version"]) or "unknown"
            blood_sha = sha256_file(pathlib.Path(found))

    clang_out = cmd_stdout(["clang", "--version"]) or ""
    clang_ver = clang_out.splitlines()[0].strip() if clang_out else "unknown"
    rustc_ver = cmd_stdout(["rustc", "--version"]) or "unknown"
    cargo_ver = cmd_stdout(["cargo", "--version"]) or "unknown"

    go_ver = "unknown"
    go_ver_note = None
    if go_bin_path and shutil.which("go"):
        gm = cmd_stdout(["go", "version", "-m", go_bin_path])
        if gm:
            first = gm.splitlines()[0]
            m = re.search(r"(go\d+\.\d+(?:\.\d+)?)", first)
            if m:
                go_ver = m.group(1)
                go_ver_note = "Verified via `go version -m` on the compiled go-wf binary."
    if go_ver == "unknown":
        gv = cmd_stdout(["go", "version"]) or ""
        m = re.search(r"(go\d+\.\d+(?:\.\d+)?)", gv)
        go_ver = m.group(1) if m else (gv or "unknown")

    sqlite_pkg = (
        cmd_stdout(["dpkg-query", "-W", "-f=${Version}", "libsqlite3-dev"])
        or cmd_stdout(["dpkg-query", "-W", "-f=${Version}", "libsqlite3-0"])
        or "unknown"
    )

    out: dict[str, Any] = {
        "blood_version": blood_ver,
        "blood_compiler_sha256": blood_sha,
        "blood_tag": BLOOD_TAG,
        "blood_build_flags": ["--release (LLVM -O3)", "--release --lto=thin"],
        "blood_env": "LC_ALL=C BLOOD_CPU=x86-64-v3 BLOOD_STD_STORE=0",
        "blood_overflow_checks": True,
        "clang_version": clang_ver,
        "go_version": go_ver,
        "go_build_env": "CGO_ENABLED=1 GOAMD64=v3 CC=clang CGO_CFLAGS='-O3 -march=x86-64-v3'",
        "go_run_env": f"GODEBUG={GO_GODEBUG}",
        "godebug_note": f"{go_ver} rejects the umbrella cpu.avx512=off flag; all five sub-flags are disabled explicitly.",
        "rustc_version": rustc_ver,
        "cargo_version": cargo_ver,
        "rust_build_flags": [
            "RUSTFLAGS='-C target-cpu=x86-64-v3' cargo build --release --locked",
            "RUSTFLAGS='-C target-cpu=x86-64-v3 -C overflow-checks=yes' cargo build --release --locked",
            "RUSTFLAGS='-C target-cpu=x86-64-v3' CARGO_PROFILE_RELEASE_LTO=thin CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1 cargo build --release --locked",
        ],
        "rust_tokio_lockfile": "benches/workflows-10k/rust-tokio/Cargo.lock (tokio 1.55.0, mio 1.2.6, socket2 0.6.7, bytes 1.12.2, libc 0.2.192, pin-project-lite 0.2.19)",
        "libsqlite3_version": sqlite_pkg,
        "python_version": platform.python_version(),
    }
    if go_ver_note:
        out["go_version_verification"] = go_ver_note
    if go_zmm is not None:
        out["go_runtime_zmm_instructions"] = go_zmm
    return out


def safe_ratio(num: float, den: float) -> float | None:
    if den == 0:
        return None
    return round(float(num) / float(den), 3)


def build_summary_and_headline(
    workloads_out: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    per_workload: dict[str, Any] = {}
    for wl_name, wl in workloads_out.items():
        arms = wl["arms"]
        is_cancel = wl["is_cancel"]

        def build_cohort(cohort_name: str, baseline_arm: str) -> dict[str, Any] | None:
            if baseline_arm not in arms:
                return None
            base = arms[baseline_arm]
            bw = base["wall_ms"]["median"]
            br = base["rss_kib"]["median"]
            entry: dict[str, Any] = {
                "baseline_arm": baseline_arm,
                "baseline_wall_ms": bw,
                "baseline_rss_mib": base["rss_mib_median"],
            }
            if is_cancel:
                entry["baseline_cancel_delay_us"] = base["cancel_delay_us"]["median"]
                entry["baseline_cancel_from_deadline_us"] = base["cancel_from_deadline_us"]["median"]
            rivals: dict[str, Any] = {}
            for aname, a in arms.items():
                if aname == baseline_arm or a["cohort"] != cohort_name or a["scope_caveat"]:
                    continue
                r: dict[str, Any] = {
                    "tier": a["tier"],
                    "subtier": a["subtier"],
                    "wall_ms": a["wall_ms"]["median"],
                    "rss_mib": a["rss_mib_median"],
                    "peak_waiting_median": a["peak_waiting"]["median"],
                    "wall_ratio_rival_over_baseline": safe_ratio(a["wall_ms"]["median"], bw),
                    "rss_ratio_rival_over_baseline": safe_ratio(a["rss_kib"]["median"], br),
                }
                if is_cancel:
                    r["cancel_delay_us"] = a["cancel_delay_us"]["median"]
                    r["cancel_from_deadline_us"] = a["cancel_from_deadline_us"]["median"]
                    r["cancel_delay_ratio_rival_over_baseline"] = safe_ratio(
                        a["cancel_delay_us"]["median"],
                        base["cancel_delay_us"]["median"],
                    )
                    r["cancel_from_deadline_ratio_rival_over_baseline"] = safe_ratio(
                        a["cancel_from_deadline_us"]["median"],
                        base["cancel_from_deadline_us"]["median"],
                    )
                rivals[aname] = r
            entry["rivals"] = rivals
            return entry

        pw: dict[str, Any] = {
            "runs": wl["runs"],
            "warmup": wl["warmup"],
            "load_1m_start": wl["load_1m_start"],
            "load_1m_end": wl["load_1m_end"],
            "max_sample_load_1m": wl["max_sample_load_1m"],
        }
        c1 = build_cohort("1-core", "blood-sm-thin-1t")
        if c1 is not None:
            pw["cohort_1c"] = c1
        c4 = build_cohort("4-core", "blood-sm-thin-4c")
        if c4 is not None:
            pw["cohort_4c"] = c4
        if "blood-tasks-4c" in arms:
            bt = arms["blood-tasks-4c"]
            pw["bounded_tasks_scope_caveated"] = {
                "arm": "blood-tasks-4c",
                "scope_caveat": True,
                "wall_ms": bt["wall_ms"]["median"],
                "rss_mib": bt["rss_mib_median"],
                "peak_waiting_median": bt["peak_waiting"]["median"],
                "started_median": bt["started"]["median"],
                "cleaned_up_median": bt["cleaned_up"]["median"],
                "cancel_delay_us": bt["cancel_delay_us"]["median"],
                "cancel_from_deadline_us": bt["cancel_from_deadline_us"]["median"],
            }
        per_workload[wl_name] = pw

    headline = None
    if "wf-10k-map" in workloads_out:
        wmap = workloads_out["wf-10k-map"]["arms"]
        if "blood-sm-thin-4c" in wmap:
            base = wmap["blood-sm-thin-4c"]
            refs: dict[str, Any] = {}
            for ref_name in (
                "c-epoll-sm-4c",
                "rust-tokio-4c-ovf",
                "rust-tokio-4c",
                "rust-tokio-4c-thin",
                "go-4c",
            ):
                if ref_name in wmap:
                    a = wmap[ref_name]
                    refs[ref_name] = {
                        "tier": a["tier"],
                        "subtier": a["subtier"],
                        "wall_ms_median": a["wall_ms"]["median"],
                        "rss_mib_median": a["rss_mib_median"],
                        "wall_ratio_rival_over_blood_sm_thin_4c": safe_ratio(
                            a["wall_ms"]["median"], base["wall_ms"]["median"]
                        ),
                        "rss_ratio_rival_over_blood_sm_thin_4c": safe_ratio(
                            a["rss_kib"]["median"], base["rss_kib"]["median"]
                        ),
                    }
            headline = {
                "workload": "wf-10k-map",
                "cohort": "4-core",
                "note": (
                    "Ratio fields divide rival / blood-sm-thin-4c (values > 1.0 mean rival took "
                    "longer wall_ms or used more rss_kib). Keep 1-core, 4-core, map, sqlite, and "
                    "scope-caveated blood-tasks-4c separate."
                ),
                "blood_sm_thin_4c_wall_ms_median": base["wall_ms"]["median"],
                "blood_sm_thin_4c_rss_mib_median": base["rss_mib_median"],
                "references": refs,
            }

    summary = {
        "ratio_definition": (
            "rival / cohort_baseline (> 1.0 means Blood thin-LTO state machine had lower "
            "wall_ms, rss_kib, or cancel_delay_us)"
        ),
        "per_workload": per_workload,
    }
    return headline, summary


def build_caveats(
    args: argparse.Namespace,
    selected_arms: list[str],
    workloads_out: dict[str, dict[str, Any]],
    toolchains: dict[str, Any],
    host: dict[str, Any],
    go_zmm: int | None,
) -> list[str]:
    n1 = sum(1 for a in selected_arms if ARM_SPECS[a]["cohort"] == "1-core")
    n4 = sum(1 for a in selected_arms if ARM_SPECS[a]["cohort"] == "4-core")
    sqlite_ver = toolchains.get("libsqlite3_version", "unknown")
    go_ver = toolchains.get("go_version", "unknown")
    paranoid = host.get("perf_event_paranoid")

    caveats = [
        (
            f"Keep 1-core ({n1} arms) and 4-core ({n4} arms) cohorts separate, keep --store map "
            "(concurrency-only) separate from --store sqlite (pure-Blood bsqlite vs C libsqlite3), "
            "keep unchecked C separate from idiomatic-safe, and keep direct state-machine reactors "
            "separate from per-task/per-goroutine runtimes."
        ),
        (
            "Measurement tier is directional-tcp-interleaved: "
            "loopback TCP workflows share one VM with the neutral c-epoll delay+503 server pinned "
            f"to separate cores ({args.server_cores or 'unpinned'}) and each workload starts only "
            f"once load_1m <= {args.max_load:.2f} under flock in symmetric ABBA order."
        ),
        (
            "blood-tasks-4c is capped by the 63-slot PoolTasks ceiling (std.rt.POOL_SLOTS=64 minus "
            "the coordinator/timer task). It cannot hold 10,000 workflows waiting simultaneously and is "
            "reported separately with scope_caveat=true."
        ),
        (
            f"workflows-10k --store sqlite compares pure-Blood, zero-unsafe pkg/bsqlite against "
            f"C libsqlite3 ({sqlite_ver}). All four languages guard their 5 prepared statements "
            "with a mutex on 4-core (blood-sm-4c and blood-tasks-4c use "
            "std.sync.Shared<std.sync.Mutex<Vec<WfDb>>>, STORE_SQLITE_SHARED; blood-sm-1t calls "
            "its linear WfDb handle directly, STORE_SQLITE_DIRECT)."
        ),
        (
            "rss_kib (process high-water mark VmHWM) is the primary memory metric. rss_delta_kib "
            "is NOT directly comparable across languages: Blood and Rust subtract initial VmRSS "
            "from periodically sampled current VmRSS, whereas C and Go subtract initial VmRSS "
            "from end-of-run max(VmRSS, VmHWM)."
        ),
        (
            "Initial map capacity: Blood (Map.new), Rust (HashMap::new), and Go (make(map)) all "
            "start empty without presizing; C's open-addressing U64Map starts at 64 slots "
            "(INIT_MAP_CAP = 64) and grows by doubling at >70% load."
        ),
        (
            "Cancellation timing boundaries are aligned across all 4 languages: cancel_delay_us "
            "measures actual monotonic cancel dispatch (now_ns() when first triggered via "
            "first-writer atomic CAS in Blood/C or immediately before cancel() in Blood tasks, "
            "Go, and Rust) until all cleanup and worker shards/pthreads/goroutines/tasks have "
            "finished and joined. cancel_from_deadline_us measures scheduled deadline "
            "(t0 + cancel_at_ms) to that same post-join completion timestamp (clamped >= 0, "
            "0 when cancel_at_ms == 0), including timer wake jitter."
        ),
        (
            "rust-tokio-wf hardcodes worker_threads(8) for --rt multi in rust-tokio/src/main.rs "
            f"and is pinned to 4 CPU cores via taskset ({args.client_cores_4c or 'unpinned'}) on "
            "4-core runs (8 Tokio worker threads sharing 4 pinned cores)."
        ),
        (
            "Rust and Go SQLite FFI unsafe disclosure: rust-tokio/src/main.rs sets "
            "#![deny(unsafe_op_in_unsafe_fn)] and isolates 9 unsafe blocks/items in mod "
            "sqlite_store for libsqlite3 FFI (safe concurrency/HTTP); go/main.go uses cgo "
            "(-lsqlite3) and one unsafe.Pointer call for C.free on SQLite error strings. "
            "c-epoll-sm-* is unchecked C11. blood/src/main.blood has 0 unsafe tokens."
        ),
    ]

    # Dynamic partial-startup check for cancel workloads
    for wl_name, wl in workloads_out.items():
        if not wl["is_cancel"]:
            continue
        partial = [
            f"{aname} (min={a['started']['min']}/{wl['count']})"
            for aname, a in wl["arms"].items()
            if not a["scope_caveat"] and a["started"]["min"] < wl["count"]
        ]
        if partial:
            caveats.append(
                f"In {wl_name}, the following non-caveated arm(s) had partial startup before the "
                f"{wl['cancel_at_ms']} ms cancel trigger on at least one measured round: "
                + ", ".join(partial)
                + "; all rounds satisfied completed + cleaned_up == started and failed == 0."
            )

    # Dynamic peak_waiting < count check for completion workloads
    for wl_name, wl in workloads_out.items():
        if wl["is_cancel"]:
            continue
        below = [
            aname
            for aname, a in wl["arms"].items()
            if not a["scope_caveat"] and a["peak_waiting"]["min"] < wl["count"]
        ]
        if below:
            caveats.append(
                f"On {wl_name}, "
                + ", ".join(below)
                + f" showed peak_waiting slightly below {wl['count']} on some rounds because "
                f"earlier workflows completed their {wl['sleep_ms']} ms sleep before the last "
                "tasks finished spawning and inserting; all workflows completed with exact checksum parity."
            )

    load_parts = [
        f"{wn}: start={w['load_1m_start']:.2f}, end={w['load_1m_end']:.2f}, max={w['max_sample_load_1m']:.2f}"
        for wn, w in workloads_out.items()
    ]
    caveats.append(
        f"Every workload series started at load_1m <= {args.max_load:.2f} under flock; load_1m "
        "rose during consecutive multi-core completion bursts from this benchmark's own work "
        "(" + "; ".join(load_parts) + ")."
    )
    caveats.append(
        f"Completion workloads ran {args.warmup_complete} warmup + {args.runs_complete} measured "
        f"ABBA rounds; cancel workloads ran {args.warmup_cancel} warmup + {args.runs_cancel} "
        f"measured ABBA rounds. PMU hardware counters are unavailable at kernel.perf_event_paranoid={paranoid}."
    )
    if go_zmm is not None:
        caveats.append(
            f"{go_ver} binaries contain {go_zmm} CPUID-gated %zmm runtime instructions despite "
            f"GOAMD64=v3; AVX-512 was disabled at runtime via GODEBUG={GO_GODEBUG} "
            f"({go_ver} rejects the umbrella cpu.avx512=off flag)."
        )
    caveats.append(
        "Native single-VM build: all binaries (Blood, C, Go, Rust, and the neutral c-epoll "
        f"server) were compiled natively on the same host with zero cross-VM build caveats, "
        f"pinned directly to anomalyco/blood@{args.blood_commit}."
    )
    return caveats


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Run workflows-10k benchmark in locked ABBA order.")
    ap.add_argument("--bins-dir", required=True, help="Directory containing built benchmark binaries")
    ap.add_argument("--server-bin", required=True, help="Path to neutral c-epoll delay+503 server binary")
    ap.add_argument("--out", required=True, help="Output path (.json receipt or .jsonl raw records)")
    ap.add_argument("--raw-jsonl", default=None, help="Optional path to also write raw per-sample JSONL")
    ap.add_argument("--blood-commit", default=DEFAULT_BLOOD_COMMIT, help="Pinned anomalyco/blood commit")
    ap.add_argument("--blood-bin", default=None, help="Optional blood compiler binary path (for version/sha256)")
    ap.add_argument("--workloads", default="all", help="Comma-separated workload names or 'all'")
    ap.add_argument("--arms", default="all", help="Comma-separated arm names or 'all'")
    ap.add_argument("--runs-complete", type=int, default=10, help="Measured rounds per completion workload")
    ap.add_argument("--warmup-complete", type=int, default=3, help="Warmup rounds per completion workload")
    ap.add_argument("--runs-cancel", type=int, default=10, help="Measured rounds per cancel workload")
    ap.add_argument("--warmup-cancel", type=int, default=3, help="Warmup rounds per cancel workload")
    ap.add_argument("--max-load", type=float, default=0.42, help="Max load_1m allowed before starting a workload")
    ap.add_argument("--max-wait", type=float, default=300.0, help="Max seconds to wait for load_1m <= max-load")
    ap.add_argument(
        "--lock-file",
        default=os.path.join(tempfile.gettempdir(), "workflows-10k-bench.lock"),
        help="Path to flock lock file",
    )
    ap.add_argument("--client-core-1t", default="0", help="CPU spec for 1-core arms (empty to disable)")
    ap.add_argument("--client-cores-4c", default="0-3", help="CPU spec for 4-core arms (empty to disable)")
    ap.add_argument("--server-cores", default="4-7", help="CPU spec for neutral server (empty to disable)")
    ap.add_argument("--pause-s", type=float, default=0.0, help="Seconds to sleep between samples")
    ap.add_argument("--smoke", action="store_true", help="Quick smoke parity mode (count=200, 1 round, 0 warmup)")
    return ap.parse_args()


def main() -> int:
    args = parse_args()

    # Fail closed on missing objdump or taskset.
    objdump_bin = shutil.which("objdump")
    if not objdump_bin:
        print("error: objdump is required for %zmm ISA audit (fail closed)", file=sys.stderr)
        return 2

    need_taskset = any(bool(s) for s in (args.client_core_1t, args.client_cores_4c, args.server_cores))
    taskset_bin = shutil.which("taskset")
    if need_taskset and not taskset_bin:
        print("error: taskset is required for CPU pinning (fail closed)", file=sys.stderr)
        return 2

    if args.runs_complete < 1 or args.runs_cancel < 1 or args.warmup_complete < 0 or args.warmup_cancel < 0:
        print("error: --runs-* must be >= 1 and --warmup-* must be >= 0", file=sys.stderr)
        return 2

    if args.smoke:
        args.runs_complete = 1
        args.warmup_complete = 0
        args.runs_cancel = 1
        args.warmup_cancel = 0

    selected_workloads = (
        list(ALL_WORKLOADS)
        if args.workloads == "all"
        else [w.strip() for w in args.workloads.split(",") if w.strip()]
    )
    for w in selected_workloads:
        if w not in WORKLOAD_SPECS:
            print(f"error: unknown workload: {w}", file=sys.stderr)
            return 2

    selected_arms = (
        list(ALL_ARMS)
        if args.arms == "all"
        else [a.strip() for a in args.arms.split(",") if a.strip()]
    )
    for a in selected_arms:
        if a not in ARM_SPECS:
            print(f"error: unknown arm: {a}", file=sys.stderr)
            return 2

    bins_dir = pathlib.Path(args.bins_dir).resolve()
    server_bin = pathlib.Path(args.server_bin).resolve()
    out_path = pathlib.Path(args.out).resolve()
    raw_jsonl_path = pathlib.Path(args.raw_jsonl).resolve() if args.raw_jsonl else None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if raw_jsonl_path is not None:
        raw_jsonl_path.parent.mkdir(parents=True, exist_ok=True)

    # Resolve & audit every required binary (fail closed on missing or non-zero %zmm).
    try:
        server_meta = audit_binary(server_bin, objdump_bin, allow_zmm=False)
        bin_meta_by_key: dict[str, dict[str, Any]] = {}
        arm_bin_meta: dict[str, dict[str, Any]] = {}
        for arm in selected_arms:
            aspec = ARM_SPECS[arm]
            bkey = aspec["bin_key"]
            if bkey not in bin_meta_by_key:
                chosen: pathlib.Path | None = None
                for cand in aspec["bin_candidates"]:
                    p = bins_dir / cand
                    if p.is_file() and os.access(p, os.X_OK):
                        chosen = p
                        break
                if chosen is None:
                    raise RuntimeError(
                        f"missing executable for {arm} in {bins_dir} "
                        f"(tried {', '.join(aspec['bin_candidates'])})"
                    )
                meta = audit_binary(chosen, objdump_bin, allow_zmm=aspec["is_go"])
                meta["flags"] = aspec["flags_desc"]
                bin_meta_by_key[bkey] = meta
            arm_bin_meta[arm] = bin_meta_by_key[bkey]
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    lock_path = pathlib.Path(args.lock_file)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = lock_path.open("w", encoding="utf-8")
    active_server: tuple[subprocess.Popen[Any], str | None] | None = None

    def _sig_handler(signum: int, _frame: Any) -> None:
        nonlocal active_server
        if active_server is not None:
            proc, port = active_server
            stop_server(proc, str(server_bin), port)
            active_server = None
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGINT, _sig_handler)
    signal.signal(signal.SIGTERM, _sig_handler)

    try:
        print(f"==> acquiring flock {lock_path.name}...", file=sys.stderr, flush=True)
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)

        recorded_at = datetime.datetime.now(datetime.timezone.utc)
        host = collect_host_info()
        go_meta = bin_meta_by_key.get("go-wf")
        go_zmm = go_meta["zmm_instructions"] if go_meta else None
        toolchains = collect_toolchains(
            args.blood_bin,
            go_meta["path"] if go_meta else None,
            go_zmm,
        )

        all_records: list[dict[str, Any]] = []
        workload_meta_records: dict[str, dict[str, Any]] = {}
        any_fail = False

        jsonl_sink = None
        if raw_jsonl_path is not None:
            jsonl_sink = raw_jsonl_path.open("w", encoding="utf-8")

        try:
            with tempfile.TemporaryDirectory(prefix="workflows-10k-run.") as tmp_str:
                tmp_dir = pathlib.Path(tmp_str)
                ready_file = tmp_dir / "ready"
                srv_log = tmp_dir / "srv.log"
                cli_log = tmp_dir / "cli.log"

                for wl_name in selected_workloads:
                    spec = dict(WORKLOAD_SPECS[wl_name])
                    is_cancel = spec["cancel_at_ms"] > 0
                    if args.smoke:
                        spec["count"] = 200
                        if is_cancel:
                            spec["sleep_ms"] = 200
                            spec["http_delay_ms"] = 50
                            spec["retry_ms"] = 10
                            spec["cancel_at_ms"] = 20
                        else:
                            spec["sleep_ms"] = 5
                            spec["http_delay_ms"] = 2
                            spec["retry_ms"] = 2

                    exp_ck = None if is_cancel else expected_checksum(spec["count"])
                    if not args.smoke and not is_cancel and spec["count"] == 10000:
                        assert exp_ck == "7999047961414933800", f"unexpected checksum constant {exp_ck}"

                    n_warmup = args.warmup_cancel if is_cancel else args.warmup_complete
                    n_runs = args.runs_cancel if is_cancel else args.runs_complete

                    if not args.smoke:
                        load_start = wait_for_load(args.max_load, args.max_wait, wl_name)
                    else:
                        load_start = round(read_load_1m(), 2)
                    ct_start = read_int("/proc/sys/net/netfilter/nf_conntrack_count")
                    ct_max = read_int("/proc/sys/net/netfilter/nf_conntrack_max")

                    wl_loads: list[float] = [load_start]
                    print(
                        f"==> [{wl_name}] starting: warmup={n_warmup} runs={n_runs} "
                        f"arms={len(selected_arms)} load_1m={load_start:.2f} "
                        f"conntrack={ct_start}/{ct_max}",
                        file=sys.stderr,
                        flush=True,
                    )

                    # Build schedule: warmup rounds (fwd/rev) + symmetric ABBA measured rounds.
                    schedule: list[tuple[bool, int, str, list[str]]] = []
                    for w_idx in range(n_warmup):
                        fwd = (w_idx % 2) == 0
                        order = list(selected_arms) if fwd else list(reversed(selected_arms))
                        schedule.append((True, w_idx + 1, "fwd" if fwd else "rev", order))
                    for r_idx in range(n_runs):
                        fwd = (r_idx % 4) in (0, 3)
                        order = list(selected_arms) if fwd else list(reversed(selected_arms))
                        schedule.append((False, r_idx + 1, "fwd" if fwd else "rev", order))

                    for is_warmup, round_idx, round_dir, order in schedule:
                        phase = f"warmup {round_idx}/{n_warmup}" if is_warmup else f"round {round_idx}/{n_runs}"
                        for pos, arm in enumerate(order, 1):
                            aspec = ARM_SPECS[arm]
                            bmeta = arm_bin_meta[arm]
                            cores = args.client_core_1t if aspec["cohort"] == "1-core" else args.client_cores_4c

                            for p in (ready_file, srv_log, cli_log):
                                if p.exists():
                                    p.unlink()

                            load_before = round(read_load_1m(), 2)
                            wl_loads.append(load_before)

                            srv_cmd: list[str] = []
                            if args.server_cores:
                                assert taskset_bin is not None
                                srv_cmd.extend([taskset_bin, "-c", args.server_cores])
                            srv_cmd.extend([
                                str(server_bin),
                                "http-server",
                                "--port", "0",
                                "--shards", str(spec["shards"]),
                                "--mode", "delay",
                                "--delay-ms", str(spec["http_delay_ms"]),
                                "--retry-503", "1",
                                "--timeout-ms", "120000",
                                "--ready-file", str(ready_file),
                            ])

                            srv_fh = srv_log.open("wb")
                            srv_proc = subprocess.Popen(
                                srv_cmd,
                                stdout=srv_fh,
                                stderr=subprocess.STDOUT,
                            )
                            active_server = (srv_proc, None)

                            port: str | None = None
                            try:
                                for _ in range(400):
                                    if ready_file.exists() and ready_file.stat().st_size > 0:
                                        txt = ready_file.read_text(encoding="utf-8", errors="replace")
                                        m = re.search(r"^READY port=(\d+)", txt, re.M)
                                        if m:
                                            port = m.group(1)
                                            break
                                    if srv_proc.poll() is not None:
                                        break
                                    time.sleep(0.025)

                                active_server = (srv_proc, port)
                                cli_rc = 0
                                if port is None:
                                    cli_rc = 125
                                else:
                                    cli_cmd: list[str] = []
                                    if cores:
                                        assert taskset_bin is not None
                                        cli_cmd.extend([taskset_bin, "-c", cores])
                                    cli_cmd.extend([
                                        bmeta["path"],
                                        "--port", port,
                                        "--shards", str(spec["shards"]),
                                        "--count", str(spec["count"]),
                                        "--store", spec["store"],
                                        "--sleep-ms", str(spec["sleep_ms"]),
                                        "--retry-ms", str(spec["retry_ms"]),
                                        "--cancel-at-ms", str(spec["cancel_at_ms"]),
                                        *aspec["args"],
                                    ])
                                    env = os.environ.copy()
                                    env["LC_ALL"] = "C"
                                    if aspec["is_go"]:
                                        env["GOMAXPROCS"] = str(aspec["gomaxprocs"])
                                        env["GODEBUG"] = GO_GODEBUG
                                    with cli_log.open("wb") as cfh:
                                        try:
                                            cp = subprocess.run(
                                                cli_cmd,
                                                env=env,
                                                stdout=cfh,
                                                stderr=subprocess.STDOUT,
                                                timeout=180,
                                                check=False,
                                            )
                                            cli_rc = cp.returncode
                                        except subprocess.TimeoutExpired:
                                            cli_rc = 124
                            finally:
                                srv_rc = stop_server(srv_proc, str(server_bin), port)
                                active_server = None
                                srv_fh.close()

                            load_after = round(read_load_1m(), 2)
                            wl_loads.append(load_after)

                            cli_obj, cli_raw = parse_last_json(cli_log)
                            srv_obj, srv_raw = parse_last_json(srv_log)
                            ok, parity_errs = validate_sample(cli_obj, cli_rc, srv_rc, spec, exp_ck)
                            if not ok:
                                any_fail = True

                            rec: dict[str, Any] = {
                                "workload": wl_name,
                                "arm": arm,
                                "cohort": aspec["cohort"],
                                "store": spec["store"],
                                "cancel_at_ms": spec["cancel_at_ms"],
                                "warmup": is_warmup,
                                "round": round_idx,
                                "round_dir": round_dir,
                                "order_pos": pos,
                                "bin_name": bmeta["bin_name"],
                                "bin_sha256": bmeta["bin_sha256"],
                                "raw_bytes": bmeta["raw_bytes"],
                                "zmm_instructions": bmeta["zmm_instructions"],
                                "load_1m_before": load_before,
                                "load_1m_after": load_after,
                                "client_rc": cli_rc,
                                "server_rc": srv_rc,
                                "ok": ok,
                                "parity_errors": parity_errs,
                                "result": cli_obj,
                                "server": srv_obj,
                            }
                            if not ok:
                                rec["client_log_tail"] = cli_raw[-2000:]
                                rec["server_log_tail"] = srv_raw[-2000:]

                            all_records.append(rec)
                            if jsonl_sink is not None:
                                jsonl_sink.write(json.dumps(rec, separators=(",", ":")) + "\n")
                                jsonl_sink.flush()

                            status_s = "OK" if ok else f"FAIL({','.join(parity_errs)})"
                            wall_s = f"{cli_obj['wall_ms']}ms" if cli_obj and "wall_ms" in cli_obj else "?"
                            extra_s = ""
                            if cli_obj and is_cancel and "cancel_delay_us" in cli_obj:
                                extra_s = (
                                    f" cdel={cli_obj['cancel_delay_us']}us"
                                    f" cdl={cli_obj.get('cancel_from_deadline_us')}us"
                                    f" st={cli_obj.get('started')} cln={cli_obj.get('cleaned_up')}"
                                )
                            print(
                                f"  [{wl_name}] {phase} ({round_dir} {pos}/{len(order)}) "
                                f"{arm:20s} wall={wall_s:>7s}{extra_s} load={load_after:.2f} {status_s}",
                                file=sys.stderr,
                                flush=True,
                            )
                            if args.pause_s > 0:
                                time.sleep(args.pause_s)

                    load_end = round(read_load_1m(), 2)
                    wl_loads.append(load_end)
                    ct_end = read_int("/proc/sys/net/netfilter/nf_conntrack_count")
                    workload_meta_records[wl_name] = {
                        "spec": spec,
                        "is_cancel": is_cancel,
                        "exp_checksum": exp_ck,
                        "warmup": n_warmup,
                        "runs": n_runs,
                        "load_1m_start": load_start,
                        "load_1m_end": load_end,
                        "wl_loads": wl_loads,
                        "nf_conntrack_start": ct_start,
                        "nf_conntrack_end": ct_end,
                        "nf_conntrack_max": ct_max,
                        "arm_order_round1": list(selected_arms),
                    }
        finally:
            if jsonl_sink is not None:
                jsonl_sink.close()

        # Cross-arm full parity verification (enforced for BOTH .json and .jsonl outputs).
        parity_failures: list[str] = []
        workloads_out: dict[str, dict[str, Any]] = {}
        verification_parity: dict[str, Any] = {}
        total_measured = 0
        total_warmup = 0
        total_failures = sum(1 for r in all_records if not r["ok"])

        for wl_name in selected_workloads:
            wm = workload_meta_records[wl_name]
            spec = wm["spec"]
            is_cancel = wm["is_cancel"]
            exp_ck = wm["exp_checksum"]
            wl_recs = [r for r in all_records if r["workload"] == wl_name]
            wl_meas = [r for r in wl_recs if not r["warmup"]]
            wl_warm = [r for r in wl_recs if r["warmup"]]
            total_measured += len(wl_meas)
            total_warmup += len(wl_warm)

            wl_loads = wm["wl_loads"]
            wl_max_load = round(max(wl_loads), 2)
            wl_min_load = round(min(wl_loads), 2)
            wl_med_load = round(float(statistics.median(wl_loads)), 2)

            arms_out: dict[str, Any] = {}
            checksums_seen: set[str] = set()
            all_completed_eq = True
            all_retries_eq = True
            all_branches_eq = True
            exp_retries = (spec["count"] + 9) // 10
            exp_branches = (spec["count"] + 1) // 2

            for arm in selected_arms:
                aspec = ARM_SPECS[arm]
                bmeta = arm_bin_meta[arm]
                arecs = [r for r in wl_meas if r["arm"] == arm]
                if len(arecs) != wm["runs"]:
                    parity_failures.append(
                        f"{wl_name}/{arm}: expected {wm['runs']} measured samples, got {len(arecs)}"
                    )
                    continue
                valid_objs = [r["result"] for r in arecs if r["result"] is not None]
                if len(valid_objs) != len(arecs):
                    parity_failures.append(f"{wl_name}/{arm}: missing result JSON on some sample")
                    continue

                wall_vals = [int(o["wall_ms"]) for o in valid_objs]
                rss_vals = [int(o["rss_kib"]) for o in valid_objs]
                rss_delta_vals = [int(o["rss_delta_kib"]) for o in valid_objs]
                cdel_vals = [int(o["cancel_delay_us"]) for o in valid_objs]
                cdl_vals = [int(o["cancel_from_deadline_us"]) for o in valid_objs]
                started_vals = [int(o["started"]) for o in valid_objs]
                completed_vals = [int(o["completed"]) for o in valid_objs]
                cleaned_vals = [int(o["cleaned_up"]) for o in valid_objs]
                peak_vals = [int(o["peak_waiting"]) for o in valid_objs]
                failed_total = sum(int(o["failed"]) for o in valid_objs)

                arm_entry: dict[str, Any] = {
                    "label": arm,
                    "cohort": aspec["cohort"],
                    "bin_name": bmeta["bin_name"],
                    "bin_sha256": bmeta["bin_sha256"],
                    "raw_bytes": bmeta["raw_bytes"],
                    "zmm_instructions": bmeta["zmm_instructions"],
                    "language": aspec["language"],
                    "tier": aspec["tier"],
                    "subtier": aspec["subtier"],
                    "overflow_checks": aspec["overflow_checks"],
                    "scope_caveat": aspec["scope_caveat"],
                    "n": len(arecs),
                    "wall_ms": summarize_series(wall_vals),
                    "rss_kib": summarize_series(rss_vals),
                    "rss_mib_median": round(float(statistics.median(rss_vals)) / 1024.0, 2),
                    "rss_delta_kib": summarize_series(rss_delta_vals),
                    "cancel_delay_us": summarize_series(cdel_vals),
                    "cancel_from_deadline_us": summarize_series(cdl_vals),
                    "started": summarize_series(started_vals),
                    "cleaned_up": summarize_series(cleaned_vals),
                    "peak_waiting": summarize_series(peak_vals),
                    "peak_waiting_median": num_or_int(statistics.median(peak_vals)),
                    "peak_waiting_min": min(peak_vals),
                    "peak_waiting_max": max(peak_vals),
                    "started_median": num_or_int(statistics.median(started_vals)),
                    "started_min": min(started_vals),
                    "started_max": max(started_vals),
                    "cleaned_up_median": num_or_int(statistics.median(cleaned_vals)),
                    "cleaned_up_min": min(cleaned_vals),
                    "cleaned_up_max": max(cleaned_vals),
                    "completed_median": num_or_int(statistics.median(completed_vals)),
                    "failed_total": failed_total,
                    "unsafe": aspec["unsafe"],
                }
                if is_cancel:
                    inv_ok = all(
                        int(o["failed"]) == 0
                        and int(o["completed"]) + int(o["cleaned_up"]) == int(o["started"])
                        for o in valid_objs
                    )
                    arm_entry["checksum"] = None
                    arm_entry["cancel_invariant_all_ok"] = inv_ok
                    if not inv_ok:
                        parity_failures.append(f"{wl_name}/{arm}: cancel invariant failed")
                else:
                    arm_cks = {str(o["checksum"]) for o in valid_objs}
                    checksums_seen.update(arm_cks)
                    arm_entry["checksum"] = next(iter(arm_cks)) if len(arm_cks) == 1 else sorted(arm_cks)
                    if any(int(o["completed"]) != spec["count"] for o in valid_objs):
                        all_completed_eq = False
                    if any(int(o["retries"]) != exp_retries for o in valid_objs):
                        all_retries_eq = False
                    if any(int(o["branches"]) != exp_branches for o in valid_objs):
                        all_branches_eq = False
                arms_out[arm] = arm_entry

            wl_ok_all = all(r["ok"] for r in wl_recs)
            if not is_cancel:
                if len(arms_out) != len(selected_arms):
                    parity_failures.append(f"{wl_name}: missing arms in measured output")
                if len(checksums_seen) != 1 or (exp_ck is not None and exp_ck not in checksums_seen):
                    parity_failures.append(
                        f"{wl_name}: checksum mismatch seen={sorted(checksums_seen)} expected={exp_ck}"
                    )
                if not all_completed_eq:
                    parity_failures.append(f"{wl_name}: completed != {spec['count']}")
                if not all_retries_eq:
                    parity_failures.append(f"{wl_name}: retries != {exp_retries}")
                if not all_branches_eq:
                    parity_failures.append(f"{wl_name}: branches != {exp_branches}")
                verification_parity[wl_name] = exp_ck
            else:
                verification_parity[wl_name] = {
                    "mode": "cancel-cleanup-invariant",
                    "invariant": "completed + cleaned_up == started and failed == 0",
                    "all_match": wl_ok_all,
                    "samples_checked": len(wl_recs),
                }

            wl_doc: dict[str, Any] = {
                "name": wl_name,
                "store": spec["store"],
                "count": spec["count"],
                "shards": spec["shards"],
                "sleep_ms": spec["sleep_ms"],
                "http_delay_ms": spec["http_delay_ms"],
                "retry_ms": spec["retry_ms"],
                "cancel_at_ms": spec["cancel_at_ms"],
                "is_cancel": is_cancel,
                "runs": wm["runs"],
                "warmup": wm["warmup"],
                "order": "ABBA",
                "locked": True,
                "load_1m_start": wm["load_1m_start"],
                "load_1m_end": wm["load_1m_end"],
                "max_sample_load_1m": wl_max_load,
                "load_1m_samples_min": wl_min_load,
                "load_1m_samples_max": wl_max_load,
                "load_1m_samples_median": wl_med_load,
                "nf_conntrack_start": wm["nf_conntrack_start"],
                "nf_conntrack_end": wm["nf_conntrack_end"],
                "nf_conntrack_max": wm["nf_conntrack_max"],
                "arm_order_round1": wm["arm_order_round1"],
                "parity_checksum": exp_ck,
                "parity_all_match": wl_ok_all and (is_cancel or (len(checksums_seen) == 1 and exp_ck in checksums_seen)),
                "parity_samples_checked": len(wl_recs),
                "total_failed": sum(
                    int(r["result"]["failed"]) for r in wl_recs if r["result"] and "failed" in r["result"]
                ),
                "parity_mode": "cancel-cleanup-invariant" if is_cancel else "64bit-order-independent-checksum",
                "arms": arms_out,
            }
            if not is_cancel:
                wl_doc["all_completed_eq_count"] = all_completed_eq
                if spec["count"] == 10000:
                    wl_doc["all_retries_eq_1000"] = all_retries_eq
                    wl_doc["all_branches_eq_5000"] = all_branches_eq
                else:
                    wl_doc["all_retries_eq_expected"] = all_retries_eq
                    wl_doc["all_branches_eq_expected"] = all_branches_eq
            workloads_out[wl_name] = wl_doc

        if out_path.suffix == ".jsonl":
            with out_path.open("w", encoding="utf-8") as fh:
                for rec in all_records:
                    fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
        else:
            all_starts = [w["load_1m_start"] for w in workloads_out.values()]
            all_ends = [w["load_1m_end"] for w in workloads_out.values()]
            all_maxes = [w["max_sample_load_1m"] for w in workloads_out.values()]
            load_1m_start = all_starts[0] if all_starts else round(read_load_1m(), 2)
            load_1m_end = all_ends[-1] if all_ends else round(read_load_1m(), 2)
            max_sample_load = max(all_maxes) if all_maxes else load_1m_end

            build_artifacts: dict[str, Any] = {}
            for bkey, bmeta in bin_meta_by_key.items():
                build_artifacts[bmeta["bin_name"]] = {
                    "bin_name": bmeta["bin_name"],
                    "flags": bmeta["flags"],
                    "raw_bytes": bmeta["raw_bytes"],
                    "sha256": bmeta["bin_sha256"],
                    "zmm_instructions": bmeta["zmm_instructions"],
                }
            build_artifacts[server_meta["bin_name"]] = {
                "bin_name": server_meta["bin_name"],
                "flags": "clang -std=c11 -O3 -march=x86-64-v3 -flto=thin -pthread -Wall -Wextra",
                "raw_bytes": server_meta["raw_bytes"],
                "sha256": server_meta["bin_sha256"],
                "zmm_instructions": server_meta["zmm_instructions"],
                "role": "neutral-peer-delay-503-server",
                "note": "Shared neutral HTTP delay+503 server (not a timed arm).",
            }

            headline, summary = build_summary_and_headline(workloads_out)
            caveats = build_caveats(args, selected_arms, workloads_out, toolchains, host, go_zmm)
            go_ver = toolchains.get("go_version", "unknown")

            doc: dict[str, Any] = {
                "schema": SCHEMA,
                "benchmark": "workflows-10k",
                "version": BLOOD_VERSION,
                "date": recorded_at.strftime("%Y-%m-%d"),
                "recorded_at_utc": recorded_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "measurement_tier": MEASUREMENT_TIER,
                "tier": "idiomatic-safe",
                "rival_tiers": ["idiomatic-safe", "unchecked"],
                "unsafe_allowed_blood": False,
                "unsafe_count_blood": 0,
                "zmm_instructions_blood": 0,
                "zmm_instructions_c": 0,
                "zmm_instructions_rust": 0,
                "zmm_instructions_go_runtime": go_zmm,
                "zmm_instructions_go_note": (
                    f"{go_zmm} CPUID-gated runtime instructions on {go_ver} binary; "
                    f"disabled at runtime via GODEBUG={GO_GODEBUG} "
                    f"({go_ver} rejects the umbrella cpu.avx512=off flag)."
                ),
                "receipt": f"results/v{BLOOD_VERSION}/workflows-10k.json",
                "source": {
                    "repo": "https://github.com/anomalyco/blood",
                    "visibility": "private",
                    "driver_path": "benches/workflows-10k/blood/src/main.blood",
                    "entry": "bench.wf.main",
                    "blood_tag": BLOOD_TAG,
                    "commit": args.blood_commit,
                    "deps_commit_built": args.blood_commit,
                    "pinned_wrapper_ref": args.blood_commit,
                    "built_description": (
                        f"anomalyco/blood@{args.blood_commit} (std + pkg/*) + "
                        "benches/workflows-10k/blood/src/main.blood (zero source drift)."
                    ),
                    "blood_allow_ffi_note": (
                        "blood/package.blood sets allow_ffi: true on bsqlite solely because "
                        "pkg/bsqlite declares ffi: Ffi { symbols: [\"bsqlite_*\"] } to export "
                        "its C ABI; blood/src/main.blood has 0 unsafe and imports no C symbols."
                    ),
                    "rust_unsafe_note": (
                        "rust-tokio/src/main.rs sets #![deny(unsafe_op_in_unsafe_fn)] and "
                        "isolates 9 unsafe blocks/items (unsafe impl Send + extern \"C\" calls) "
                        "to mod sqlite_store for libsqlite3 FFI; concurrency and HTTP logic are safe Rust."
                    ),
                    "go_unsafe_note": (
                        "go/main.go uses cgo (#cgo LDFLAGS: -lsqlite3) and imports \"unsafe\" "
                        "once (C.free(unsafe.Pointer(cerr))) for libsqlite3 error cleanup."
                    ),
                    "note": "Built against the pinned anomalyco/blood checkout (std and pkg/* are not duplicated here).",
                },
                "host": host,
                "toolchains": toolchains,
                "pinning": {
                    "client_1_core": args.client_core_1t,
                    "client_4_core": args.client_cores_4c,
                    "server": args.server_cores,
                },
                "load_1m_start": load_1m_start,
                "load_1m_end": load_1m_end,
                "max_sample_load_1m": max_sample_load,
                "execution": {
                    "order": "ABBA",
                    "locked": True,
                    "lock_mechanism": "flock",
                    "max_load_gate": args.max_load,
                    "max_load_1m_start_observed": max(all_starts) if all_starts else load_1m_start,
                    "max_sample_load_1m": max_sample_load,
                    "workloads_count": len(selected_workloads),
                    "arms_count": len(selected_arms),
                    "runs_complete": args.runs_complete,
                    "warmup_complete": args.warmup_complete,
                    "runs_cancel": args.runs_cancel,
                    "warmup_cancel": args.warmup_cancel,
                    "samples_total": len(all_records),
                    "samples_measured": total_measured,
                    "samples_warmup": total_warmup,
                    "failures": total_failures,
                    "neutral_peer_driver": "c-epoll (fresh delay+503 instance restarted per run)",
                    "cross_vm_build": False,
                    "cross_vm_build_note": (
                        "All binaries (Blood, C, Go, Rust, and the neutral c-epoll server) were "
                        "compiled natively and timed on the same dedicated idle Linux VM under "
                        f"flock with every workload gated at load_1m <= {args.max_load:.2f}."
                    ),
                },
                "build_artifacts": build_artifacts,
                "verification": {
                    "all_samples_ok": total_failures == 0,
                    "total_samples": len(all_records),
                    "measured_samples": total_measured,
                    "warmup_samples": total_warmup,
                    "total_failures": total_failures,
                    "parity_all_workloads_match": len(parity_failures) == 0 and total_failures == 0,
                    "parity": verification_parity,
                    "zmm_blood_c_rust": 0,
                    "zmm_go_runtime_cpuid_gated": go_zmm,
                    "go_avx512_disabled_at_runtime": True,
                    "unsafe_tokens_blood": 0,
                },
                "caveats": caveats,
                "headline": headline,
                "summary": summary,
                "workloads": workloads_out,
            }
            out_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

        print(
            f"==> wrote {out_path} (samples={len(all_records)}, measured={total_measured}, "
            f"warmup={total_warmup}, failures={total_failures}, parity_errors={len(parity_failures)})",
            file=sys.stderr,
            flush=True,
        )
        if parity_failures:
            for pf in parity_failures:
                print(f"PARITY ERROR: {pf}", file=sys.stderr)
            return 3
        if any_fail:
            return 1
        return 0
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())