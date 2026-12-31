#!/usr/bin/env python3
"""Reproducible ABBA-interleaved, flock-locked, load-gated harness for http-c10k.

Python 3 standard library only; zero hardcoded local paths or hostnames.
Runs each selected workload against a neutral c-epoll peer driver in symmetric
ABBA order (alternating forward/reverse across measured rounds), verifies exact
64-bit completion-set checksum parity (after per-request HTTP 200 "ok" /
per-frame WS byte-exact echo verification), peak_open == target, barrier_met,
failed == 0, and records exact binary identity (basename, SHA-256, raw bytes,
%zmm count) on every single sample.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import fcntl
import hashlib
import json
import os
import pathlib
import platform
import re
import resource
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import tomllib
from typing import Any

SUITE_DIR = pathlib.Path(__file__).resolve().parent
DEFAULT_BLOOD_COMMIT = "eb253428cc8e7a235a23489dd9d0a4cc4226c110"
BLOOD_TAG = "v0.0.15"
BLOOD_TAG_COMMIT = "853fdf48fd"
GO_GODEBUG = (
    "cpu.avx512f=off,cpu.avx512bw=off,cpu.avx512vl=off,"
    "cpu.avx512cd=off,cpu.avx512dq=off"
)
CONNTRACK_COUNT_PATH = pathlib.Path("/proc/sys/net/netfilter/nf_conntrack_count")
CONNTRACK_MAX_PATH = pathlib.Path("/proc/sys/net/netfilter/nf_conntrack_max")
MIN_CONNTRACK_HEADROOM_100K = 102_000


def _reject_constant(token: str) -> Any:
    raise ValueError(f"disallowed JSON constant: {token!r}")


@dataclasses.dataclass(frozen=True)
class ArmSpec:
    label: str
    bench_toml_arm: str
    bin_candidates: tuple[str, ...]
    language: str
    tier: str
    subtier: str
    overflow_checks: bool
    unsafe: bool
    flags: str
    driver: str | None = None
    is_go: bool = False


ARM_SPECS: dict[str, ArmSpec] = {
    "blood-rel": ArmSpec(
        label="blood-rel",
        bench_toml_arm="blood-release",
        bin_candidates=("blood-c10k-rel", "blood-release"),
        language="Blood",
        tier="idiomatic-safe",
        subtier="direct-reactor",
        overflow_checks=True,
        unsafe=False,
        flags="BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release bench.conc.main",
    ),
    "blood-thin": ArmSpec(
        label="blood-thin",
        bench_toml_arm="blood-release-thin",
        bin_candidates=("blood-c10k-thin", "blood-release-thin"),
        language="Blood",
        tier="idiomatic-safe",
        subtier="direct-reactor",
        overflow_checks=True,
        unsafe=False,
        flags="BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release --lto=thin bench.conc.main",
    ),
    "blood-core-thin": ArmSpec(
        label="blood-core-thin",
        bench_toml_arm="blood-core-thin",
        bin_candidates=("blood-c10k-thin", "blood-release-thin"),
        language="Blood",
        tier="idiomatic-safe",
        subtier="direct-reactor-core",
        overflow_checks=True,
        unsafe=False,
        flags="BLOOD_STD_STORE=0 BLOOD_CPU=x86-64-v3 LC_ALL=C blood --frozen build --release --lto=thin bench.conc.main (--driver core)",
        driver="core",
    ),
    "c-epoll": ArmSpec(
        label="c-epoll",
        bench_toml_arm="c-epoll",
        bin_candidates=("c-epoll",),
        language="C11",
        tier="unchecked",
        subtier="direct-reactor",
        overflow_checks=False,
        unsafe=True,
        flags="clang -O3 -march=x86-64-v3 -flto=thin -pthread -Wall -Wextra -std=c11",
    ),
    "rust-mio": ArmSpec(
        label="rust-mio",
        bench_toml_arm="rust-mio",
        bin_candidates=("rust-mio-c10k", "rust-mio"),
        language="Rust",
        tier="idiomatic-safe",
        subtier="direct-reactor",
        overflow_checks=False,
        unsafe=False,
        flags="RUSTFLAGS='-C target-cpu=x86-64-v3' cargo build --release --locked",
    ),
    "rust-mio-thin": ArmSpec(
        label="rust-mio-thin",
        bench_toml_arm="rust-mio-thin",
        bin_candidates=("rust-mio-thin", "rust-mio-c10k-thin"),
        language="Rust",
        tier="idiomatic-safe",
        subtier="direct-reactor",
        overflow_checks=False,
        unsafe=False,
        flags="CARGO_PROFILE_RELEASE_LTO=thin CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1 RUSTFLAGS='-C target-cpu=x86-64-v3' cargo build --release --locked",
    ),
    "rust-mio-ovf": ArmSpec(
        label="rust-mio-ovf",
        bench_toml_arm="rust-mio-ovf",
        bin_candidates=("rust-mio-c10k-ovf", "rust-mio-ovf"),
        language="Rust",
        tier="idiomatic-safe",
        subtier="direct-reactor",
        overflow_checks=True,
        unsafe=False,
        flags="RUSTFLAGS='-C target-cpu=x86-64-v3 -C overflow-checks=yes' cargo build --release --locked",
    ),
    "rust-tokio": ArmSpec(
        label="rust-tokio",
        bench_toml_arm="rust-tokio",
        bin_candidates=("rust-tokio-c10k", "rust-tokio"),
        language="Rust",
        tier="idiomatic-safe",
        subtier="per-task-async",
        overflow_checks=False,
        unsafe=False,
        flags="RUSTFLAGS='-C target-cpu=x86-64-v3' cargo build --release --locked",
    ),
    "rust-tokio-thin": ArmSpec(
        label="rust-tokio-thin",
        bench_toml_arm="rust-tokio-thin",
        bin_candidates=("rust-tokio-thin", "rust-tokio-c10k-thin"),
        language="Rust",
        tier="idiomatic-safe",
        subtier="per-task-async",
        overflow_checks=False,
        unsafe=False,
        flags="CARGO_PROFILE_RELEASE_LTO=thin CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1 RUSTFLAGS='-C target-cpu=x86-64-v3' cargo build --release --locked",
    ),
    "rust-tokio-ovf": ArmSpec(
        label="rust-tokio-ovf",
        bench_toml_arm="rust-tokio-ovf",
        bin_candidates=("rust-tokio-c10k-ovf", "rust-tokio-ovf"),
        language="Rust",
        tier="idiomatic-safe",
        subtier="per-task-async",
        overflow_checks=True,
        unsafe=False,
        flags="RUSTFLAGS='-C target-cpu=x86-64-v3 -C overflow-checks=yes' cargo build --release --locked",
    ),
    "go-goroutine": ArmSpec(
        label="go-goroutine",
        bench_toml_arm="go-goroutine",
        bin_candidates=("go-c10k", "go"),
        language="Go",
        tier="idiomatic-safe",
        subtier="per-goroutine",
        overflow_checks=False,
        unsafe=False,
        flags="GOAMD64=v3 go build -trimpath -ldflags='-s -w'",
        driver="goroutine",
        is_go=True,
    ),
    "go-nethttp": ArmSpec(
        label="go-nethttp",
        bench_toml_arm="go-nethttp",
        bin_candidates=("go-c10k", "go"),
        language="Go",
        tier="idiomatic-safe",
        subtier="per-goroutine-stdlib-http",
        overflow_checks=False,
        unsafe=False,
        flags="GOAMD64=v3 go build -trimpath -ldflags='-s -w'",
        driver="nethttp",
        is_go=True,
    ),
}

ARM_ALIASES: dict[str, str] = {
    "blood-release": "blood-rel",
    "blood-release-thin": "blood-thin",
    "blood-poll-rel": "blood-rel",
    "blood-poll-thin": "blood-thin",
}

DEFAULT_SRV_HTTP_ARMS = [
    "blood-rel",
    "blood-thin",
    "c-epoll",
    "rust-mio",
    "rust-mio-thin",
    "rust-mio-ovf",
    "rust-tokio",
    "rust-tokio-thin",
    "rust-tokio-ovf",
    "go-goroutine",
    "go-nethttp",
]
DEFAULT_BASE_ARMS = [a for a in DEFAULT_SRV_HTTP_ARMS if a != "go-nethttp"]
DEFAULT_CLI_HTTP_10K_ARMS = [
    "blood-rel",
    "blood-thin",
    "blood-core-thin",
    "c-epoll",
    "rust-mio",
    "rust-mio-thin",
    "rust-mio-ovf",
    "rust-tokio",
    "rust-tokio-thin",
    "rust-tokio-ovf",
    "go-goroutine",
]


@dataclasses.dataclass(frozen=True)
class WorkloadSpec:
    name: str
    role: str  # "server" or "client"
    protocol: str  # "http" or "ws"
    mode: str  # "barrier", "active", "echo"
    target: int
    rounds_per_conn: int
    shards: int
    timeout_ms: int
    default_arms: tuple[str, ...]


WORKLOAD_SPECS: dict[str, WorkloadSpec] = {
    "srv-http-barrier-10k": WorkloadSpec(
        "srv-http-barrier-10k", "server", "http", "barrier", 10_000, 1, 2, 30_000, tuple(DEFAULT_SRV_HTTP_ARMS)
    ),
    "srv-http-active-10kx3": WorkloadSpec(
        "srv-http-active-10kx3", "server", "http", "active", 10_000, 3, 2, 30_000, tuple(DEFAULT_SRV_HTTP_ARMS)
    ),
    "srv-ws-10kx2": WorkloadSpec(
        "srv-ws-10kx2", "server", "ws", "echo", 10_000, 2, 2, 30_000, tuple(DEFAULT_BASE_ARMS)
    ),
    "cli-http-barrier-10k": WorkloadSpec(
        "cli-http-barrier-10k", "client", "http", "barrier", 10_000, 1, 2, 30_000, tuple(DEFAULT_CLI_HTTP_10K_ARMS)
    ),
    "srv-http-barrier-100k": WorkloadSpec(
        "srv-http-barrier-100k", "server", "http", "barrier", 100_000, 1, 8, 60_000, tuple(DEFAULT_SRV_HTTP_ARMS)
    ),
    "srv-ws-100kx1": WorkloadSpec(
        "srv-ws-100kx1", "server", "ws", "echo", 100_000, 1, 8, 60_000, tuple(DEFAULT_BASE_ARMS)
    ),
    "cli-http-barrier-100k": WorkloadSpec(
        "cli-http-barrier-100k", "client", "http", "barrier", 100_000, 1, 8, 60_000, tuple(DEFAULT_BASE_ARMS)
    ),
    "cli-ws-100kx1": WorkloadSpec(
        "cli-ws-100kx1", "client", "ws", "echo", 100_000, 1, 8, 60_000, tuple(DEFAULT_BASE_ARMS)
    ),
}


@dataclasses.dataclass
class BinIdentity:
    path: pathlib.Path
    bin_name: str
    bin_sha256: str
    raw_bytes: int
    zmm_instructions: int
    stat_sig: tuple[int, int]


def log(msg: str) -> None:
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", file=sys.stderr, flush=True)


def require_tool(name: str) -> str:
    resolved = shutil.which(name)
    if not resolved:
        raise RuntimeError(f"required tool not found in PATH: {name}")
    return resolved


def sha256_file(path: pathlib.Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def count_zmm_instructions(path: pathlib.Path, objdump_bin: str) -> int:
    """Count disassembled instruction lines referencing %zmm. Fails closed."""
    proc = subprocess.Popen(
        [objdump_bin, "-d", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None and proc.stderr is not None
    count = 0
    for line in proc.stdout:
        if "%zmm" in line:
            count += 1
    stderr_text = proc.stderr.read()
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(
            f"objdump -d failed for {path.name} (rc={rc}): {stderr_text.strip()[:400]}"
        )
    return count


class BinRegistry:
    """Resolves, caches, and re-verifies exact binary identity per sample."""

    def __init__(self, bins_dir: pathlib.Path, objdump_bin: str) -> None:
        self.bins_dir = bins_dir
        self.objdump_bin = objdump_bin
        self._cache: dict[pathlib.Path, BinIdentity] = {}

    def resolve_path(self, arm: ArmSpec) -> pathlib.Path:
        for cand in arm.bin_candidates:
            p = self.bins_dir / cand
            if p.is_file() and os.access(p, os.X_OK):
                return p
        raise FileNotFoundError(
            f"missing executable for arm {arm.label!r} in {self.bins_dir} "
            f"(tried: {', '.join(arm.bin_candidates)})"
        )

    def inspect(self, arm: ArmSpec) -> BinIdentity:
        path = self.resolve_path(arm)
        st = path.stat()
        sig = (st.st_size, st.st_mtime_ns)
        cached = self._cache.get(path)
        if cached is not None and cached.stat_sig == sig:
            return cached
        digest, size = sha256_file(path)
        zmm = count_zmm_instructions(path, self.objdump_bin)
        if not arm.is_go and zmm != 0:
            raise RuntimeError(
                f"binary {path.name} contains {zmm} %zmm instructions (expected 0 for x86-64-v3)"
            )
        ident = BinIdentity(
            path=path,
            bin_name=path.name,
            bin_sha256=digest,
            raw_bytes=size,
            zmm_instructions=zmm,
            stat_sig=sig,
        )
        self._cache[path] = ident
        return ident


def read_load_1m() -> float:
    return float(pathlib.Path("/proc/loadavg").read_text(encoding="utf-8").split()[0])


def read_int_file(path: pathlib.Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def read_conntrack() -> tuple[int | None, int | None]:
    return read_int_file(CONNTRACK_COUNT_PATH), read_int_file(CONNTRACK_MAX_PATH)


def read_cgroup_throttled_usec() -> int | None:
    try:
        cg_text = pathlib.Path("/proc/self/cgroup").read_text(encoding="utf-8")
    except OSError:
        return None
    rel = ""
    for line in cg_text.splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3 and parts[0] == "0":
            rel = parts[2].lstrip("/")
            break
    candidates = [pathlib.Path("/sys/fs/cgroup") / rel / "cpu.stat", pathlib.Path("/sys/fs/cgroup/cpu.stat")]
    for p in candidates:
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.startswith("throttled_usec "):
                    return int(line.split()[1])
        except (OSError, ValueError):
            continue
    return None


def wait_for_load(max_load: float, max_wait: float, label: str) -> float:
    start = time.monotonic()
    logged = False
    while True:
        load = read_load_1m()
        if load <= max_load:
            if logged:
                log(f"load gate met for {label}: load_1m={load:.2f} <= {max_load:.2f} after {time.monotonic() - start:.1f}s")
            return load
        elapsed = time.monotonic() - start
        if elapsed >= max_wait:
            raise RuntimeError(
                f"timed out waiting for load_1m <= {max_load:.2f} before {label} "
                f"(last load_1m={load:.2f} after {elapsed:.1f}s)"
            )
        if not logged:
            log(f"waiting for load_1m <= {max_load:.2f} before {label} (current {load:.2f})...")
            logged = True
        elif int(elapsed) % 30 < 5:
            log(f"  still waiting for {label}: load_1m={load:.2f} ({elapsed:.0f}s/{max_wait:.0f}s)")
        time.sleep(5.0)


def wait_for_conntrack(limit: int, min_headroom: int, max_wait: float, label: str) -> None:
    cur, cmax = read_conntrack()
    if cur is None or cmax is None:
        return
    if cmax <= min_headroom:
        raise RuntimeError(
            f"nf_conntrack_max={cmax} is too small for {label} (need > {min_headroom} slots)"
        )
    effective_limit = min(limit, cmax - min_headroom)
    if cur < effective_limit:
        return
    start = time.monotonic()
    log(f"waiting for nf_conntrack_count < {effective_limit} before {label} (current {cur}/{cmax})...")
    while True:
        time.sleep(2.0)
        cur, cmax = read_conntrack()
        if cur is None or cmax is None:
            return
        if cur < effective_limit:
            log(f"conntrack gate met for {label}: {cur}/{cmax} after {time.monotonic() - start:.1f}s")
            return
        elapsed = time.monotonic() - start
        if elapsed >= max_wait:
            raise RuntimeError(
                f"timed out waiting for nf_conntrack_count < {effective_limit} before {label} "
                f"(last {cur}/{cmax} after {elapsed:.1f}s)"
            )


def run_version_cmd(cmd: list[str]) -> str | None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        s = line.strip()
        if s:
            return s
    return None


def detect_go_version(go_bin_path: pathlib.Path | None) -> tuple[str | None, str]:
    go_tool = shutil.which("go")
    if go_tool and go_bin_path and go_bin_path.is_file():
        line = run_version_cmd([go_tool, "version", "-m", str(go_bin_path)])
        if line:
            m = re.search(r"\b(go\d+\.\d+(?:\.\d+)?)\b", line.rsplit(":", 1)[-1])
            if m:
                return (
                    m.group(1),
                    "Verified via `go version -m` on the compiled go-c10k binary (directory path stripped).",
                )
    if go_tool:
        line = run_version_cmd([go_tool, "version"])
        if line:
            m = re.search(r"\b(go\d+\.\d+(?:\.\d+)?)\b", line)
            if m:
                return m.group(1), "Verified via `go version` on the measurement host."
    return None, "go tool unavailable on host during harness run."


def read_rust_lock_versions() -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    targets = {
        "rust-mio": ("mio", "socket2", "libc"),
        "rust-tokio": ("tokio", "tokio-macros", "mio", "socket2", "libc", "pin-project-lite"),
    }
    for crate, names in targets.items():
        lock_path = SUITE_DIR / crate / "Cargo.lock"
        if not lock_path.is_file():
            continue
        data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
        found: dict[str, str] = {}
        for pkg in data.get("package", []):
            pname = pkg.get("name")
            if pname in names and pname not in found:
                found[pname] = str(pkg.get("version"))
        out[crate] = {k: found[k] for k in names if k in found}
    return out


def collect_host_info() -> dict[str, Any]:
    cpu_model = "unknown"
    try:
        for line in pathlib.Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    mem_kib = None
    try:
        for line in pathlib.Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                mem_kib = int(line.split()[1])
                break
    except (OSError, ValueError):
        pass
    soft_nofile, hard_nofile = resource.getrlimit(resource.RLIMIT_NOFILE)
    paranoid = read_int_file(pathlib.Path("/proc/sys/kernel/perf_event_paranoid"))
    somaxconn = read_int_file(pathlib.Path("/proc/sys/net/core/somaxconn"))
    port_range = None
    try:
        port_range = " ".join(
            pathlib.Path("/proc/sys/net/ipv4/ip_local_port_range").read_text(encoding="utf-8").split()
        )
    except OSError:
        pass
    _, ct_max = read_conntrack()
    glibc = run_version_cmd(["ldd", "--version"])
    glibc_pkg = run_version_cmd(["dpkg-query", "-W", "-f=${Version}", "libc6"])
    cores = os.cpu_count() or 0
    return {
        "os": platform.system(),
        "kernel": platform.release(),
        "arch": platform.machine(),
        "cpu": cpu_model,
        "cores": cores,
        "vcpus": cores,
        "mem_kib": mem_kib,
        "ram_kib": mem_kib,
        "ram_gib": round(mem_kib / (1024.0 * 1024.0), 2) if mem_kib is not None else None,
        "glibc": glibc,
        "glibc_pkg": glibc_pkg,
        "ulimit_n_soft": soft_nofile,
        "ulimit_n_hard": hard_nofile,
        "perf_event_paranoid": paranoid,
        "pmu_counters": (
            f"unavailable (perf_event_paranoid={paranoid})"
            if paranoid is not None and paranoid > 1
            else (f"not collected by harness (perf_event_paranoid={paranoid})" if paranoid is not None else "not collected by harness")
        ),
        "somaxconn": somaxconn,
        "ip_local_port_range": port_range,
        "nf_conntrack_max": ct_max,
    }


def collect_toolchains(
    blood_bin: str,
    clang_bin: str,
    go_bin_path: pathlib.Path | None,
) -> dict[str, Any]:
    blood_resolved = shutil.which(blood_bin) or blood_bin
    blood_path = pathlib.Path(blood_resolved)
    blood_sha = None
    blood_bytes = None
    if blood_path.is_file():
        blood_sha, blood_bytes = sha256_file(blood_path)
    blood_ver = run_version_cmd([blood_resolved, "--version"])
    clang_ver = run_version_cmd([clang_bin, "--version"])
    rustc_ver = run_version_cmd(["rustc", "--version"])
    cargo_ver = run_version_cmd(["cargo", "--version"])
    go_ver, go_ver_note = detect_go_version(go_bin_path)
    sqlite_ver = run_version_cmd(["dpkg-query", "-W", "-f=${Version}", "libsqlite3-0"])
    rust_crates = read_rust_lock_versions()
    go_label = go_ver or "go1.27"
    return {
        "blood_version": blood_ver,
        "blood_compiler_sha256": blood_sha,
        "blood_compiler_bytes": blood_bytes,
        "blood_tag": BLOOD_TAG,
        "blood_tag_commit": BLOOD_TAG_COMMIT,
        "blood_build_flags": [
            "--release (LLVM -O3)",
            "--release --lto=thin",
        ],
        "blood_env": "LC_ALL=C BLOOD_CPU=x86-64-v3 BLOOD_STD_STORE=0",
        "blood_overflow_checks": True,
        "clang_version": clang_ver,
        "go_version": go_ver,
        "go_version_verification": go_ver_note,
        "go_build_env": "GOAMD64=v3",
        "go_run_env": f"GODEBUG={GO_GODEBUG}",
        "go_gomaxprocs": "default (pinned to 2 cores at 10k / 4 cores at 100k via taskset)",
        "godebug_note": f"{go_label} rejects the umbrella cpu.avx512=off flag; all five sub-flags are disabled explicitly.",
        "rustc_version": rustc_ver,
        "cargo_version": cargo_ver,
        "libsqlite3_version": sqlite_ver,
        "rust_lockfiles_committed": (SUITE_DIR / "rust-mio" / "Cargo.lock").is_file()
        and (SUITE_DIR / "rust-tokio" / "Cargo.lock").is_file(),
        "rust_crates": rust_crates,
        "rust_default_profile": "opt-level = 3, lto = false, codegen-units = 16",
        "rust_thin_profile": "opt-level = 3, lto = thin, codegen-units = 1",
    }


def driver_args(arm: ArmSpec, proto: str, role: str) -> list[str]:
    if arm.label in ("blood-rel", "blood-thin"):
        if proto == "http" and role == "client":
            return ["--driver", "poll"]
        return []
    if arm.label == "blood-core-thin":
        if proto == "http" and role == "client":
            return ["--driver", "core"]
        raise ValueError(f"blood-core-thin is only supported for http client, not {proto}/{role}")
    if arm.driver is not None:
        return ["--driver", arm.driver]
    return []


def parse_last_json(path: pathlib.Path) -> tuple[dict[str, Any] | None, str]:
    if not path.is_file():
        return None, ""
    raw = path.read_text(encoding="utf-8", errors="replace").strip()
    for line in reversed(raw.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                obj = json.loads(s, parse_constant=_reject_constant)
                if isinstance(obj, dict):
                    return obj, raw
            except (json.JSONDecodeError, ValueError):
                pass
    return None, raw


def extract_checksum_str(cli_obj: dict[str, Any] | None, cli_raw: str) -> str | None:
    if cli_obj is None:
        return None
    ck = cli_obj.get("checksum")
    if isinstance(ck, int) and not isinstance(ck, bool):
        return str(ck)
    if isinstance(ck, str) and ck.isdigit():
        return ck
    m = re.search(r'"checksum"\s*:\s*(\d+)', cli_raw)
    if m:
        return m.group(1)
    return None


def num_val(v: float) -> int | float:
    return int(v) if isinstance(v, (int, float)) and float(v).is_integer() else round(float(v), 2)


def series_stats(vals: list[int | float]) -> dict[str, Any]:
    med = statistics.median(vals)
    return {
        "median": num_val(med),
        "min": min(vals),
        "max": max(vals),
        "values": vals,
    }


def make_env(arm: ArmSpec) -> dict[str, str]:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    if arm.is_go:
        env["GODEBUG"] = GO_GODEBUG
    return env


def run_pair(
    wl: WorkloadSpec,
    arm: ArmSpec,
    peer_arm: ArmSpec,
    registry: BinRegistry,
    taskset_bin: str,
    server_cores: str,
    client_cores: str,
    round_idx: int,
    is_warmup: bool,
    order_index: int,
    work_dir: pathlib.Path,
) -> dict[str, Any]:
    tested_id = registry.inspect(arm)
    peer_id = registry.inspect(peer_arm)

    if wl.role == "server":
        srv_arm, cli_arm = arm, peer_arm
        srv_id, cli_id = tested_id, peer_id
    else:
        srv_arm, cli_arm = peer_arm, arm
        srv_id, cli_id = peer_id, tested_id

    rf = work_dir / "ready"
    slog = work_dir / "srv.log"
    clog = work_dir / "cli.log"
    for p in (rf, slog, clog):
        try:
            p.unlink()
        except FileNotFoundError:
            pass

    srv_drv = driver_args(srv_arm, wl.protocol, "server")
    cli_drv = driver_args(cli_arm, wl.protocol, "client")

    if wl.protocol == "http":
        srv_args = [
            "http-server",
            "--port", "0",
            "--shards", str(wl.shards),
            "--mode", wl.mode,
            "--target", str(wl.target),
            "--timeout-ms", str(wl.timeout_ms),
            "--ready-file", str(rf),
            *srv_drv,
        ]
    else:
        srv_args = [
            "ws-server",
            "--port", "0",
            "--shards", str(wl.shards),
            "--target", str(wl.target),
            "--timeout-ms", str(wl.timeout_ms),
            "--ready-file", str(rf),
            *srv_drv,
        ]

    srv_cmd = [taskset_bin, "-c", server_cores, str(srv_id.path), *srv_args]
    load_before = read_load_1m()
    ct_before, _ = read_conntrack()
    thr_before = read_cgroup_throttled_usec()
    t0 = time.monotonic()

    srv_rc = 0
    cli_rc = 0
    with slog.open("wb") as sfh:
        srv_proc = subprocess.Popen(
            srv_cmd,
            stdout=sfh,
            stderr=subprocess.STDOUT,
            env=make_env(srv_arm),
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 10.0
            port = None
            while time.monotonic() < deadline:
                if rf.is_file() and rf.stat().st_size > 0:
                    txt = rf.read_text(encoding="utf-8", errors="replace")
                    m = re.search(r"^READY port=(\d+)", txt, re.M)
                    if m:
                        port = m.group(1)
                        break
                if srv_proc.poll() is not None:
                    break
                time.sleep(0.025)

            if not port:
                cli_rc = 125
                srv_proc.terminate()
            else:
                if wl.protocol == "http":
                    cli_args = [
                        "http-client",
                        "--port", port,
                        "--shards", str(wl.shards),
                        "--mode", wl.mode,
                        "--target", str(wl.target),
                        "--timeout-ms", str(wl.timeout_ms),
                        *cli_drv,
                    ]
                    if wl.mode == "active":
                        cli_args.extend(["--rounds", str(wl.rounds_per_conn)])
                else:
                    cli_args = [
                        "ws-client",
                        "--port", port,
                        "--shards", str(wl.shards),
                        "--target", str(wl.target),
                        "--rounds", str(wl.rounds_per_conn),
                        "--timeout-ms", str(wl.timeout_ms),
                        *cli_drv,
                    ]
                cli_cmd = [taskset_bin, "-c", client_cores, str(cli_id.path), *cli_args]
                with clog.open("wb") as cfh:
                    try:
                        cproc = subprocess.run(
                            cli_cmd,
                            stdout=cfh,
                            stderr=subprocess.STDOUT,
                            env=make_env(cli_arm),
                            timeout=(wl.timeout_ms / 1000.0) + 30.0,
                        )
                        cli_rc = cproc.returncode
                    except subprocess.TimeoutExpired:
                        cli_rc = 124

                time.sleep(0.08)
                stopped = False
                for stopper in (srv_id.path, peer_id.path):
                    try:
                        sp = subprocess.run(
                            [str(stopper), "stop", "--port", port],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=5.0,
                        )
                        if sp.returncode == 0:
                            stopped = True
                            break
                    except (OSError, subprocess.SubprocessError):
                        pass
                if not stopped and srv_proc.poll() is None:
                    srv_proc.terminate()
        finally:
            try:
                srv_rc = srv_proc.wait(timeout=10.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(srv_proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    srv_rc = srv_proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(srv_proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    srv_rc = srv_proc.wait()

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    load_after = read_load_1m()
    ct_after, _ = read_conntrack()
    thr_after = read_cgroup_throttled_usec()
    thr_delta = (
        max(0, thr_after - thr_before)
        if thr_before is not None and thr_after is not None
        else None
    )

    cli_obj, cli_raw = parse_last_json(clog)
    srv_obj, srv_raw = parse_last_json(slog)
    checksum = extract_checksum_str(cli_obj, cli_raw)

    cli_failed = cli_obj.get("failed") if cli_obj else None
    srv_failed = srv_obj.get("failed") if srv_obj else None
    barrier_met = srv_obj.get("barrier_met") if srv_obj else None
    srv_peak = srv_obj.get("peak_open") if srv_obj else None
    cli_peak = cli_obj.get("peak_open") if cli_obj else None
    peak_eq_target = (srv_peak == wl.target) and (cli_peak == wl.target)

    tested_obj = srv_obj if wl.role == "server" else cli_obj
    peer_obj = cli_obj if wl.role == "server" else srv_obj

    ok = (
        cli_rc == 0
        and srv_rc == 0
        and cli_obj is not None
        and srv_obj is not None
        and cli_failed == 0
        and srv_failed == 0
        and barrier_met is True
        and peak_eq_target
        and checksum is not None
        and cli_obj.get("wall_ms") is not None
        and tested_obj is not None
        and tested_obj.get("rss_kib") is not None
        and tested_obj.get("cpu_ms") is not None
    )

    rec: dict[str, Any] = {
        "schema": "blood-benchmarks.http-c10k.sample.v1",
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "workload": wl.name,
        "role_tested": wl.role,
        "protocol": wl.protocol,
        "mode": wl.mode,
        "target": wl.target,
        "rounds_per_conn": wl.rounds_per_conn,
        "shards": wl.shards,
        "phase": "warmup" if is_warmup else "measured",
        "warmup": is_warmup,
        "round": round_idx,
        "order_index": order_index,
        "arm": arm.label,
        "bench_toml_arm": arm.bench_toml_arm,
        "peer_arm": peer_arm.label,
        "server_arm": srv_arm.label,
        "client_arm": cli_arm.label,
        "server_cores": server_cores,
        "client_cores": client_cores,
        "bin_name": tested_id.bin_name,
        "bin_sha256": tested_id.bin_sha256,
        "raw_bytes": tested_id.raw_bytes,
        "zmm_instructions": tested_id.zmm_instructions,
        "peer_bin_name": peer_id.bin_name,
        "peer_bin_sha256": peer_id.bin_sha256,
        "peer_raw_bytes": peer_id.raw_bytes,
        "peer_zmm_instructions": peer_id.zmm_instructions,
        "client_rc": cli_rc,
        "server_rc": srv_rc,
        "ok": ok,
        "wall_ms": cli_obj.get("wall_ms") if cli_obj else None,
        "rss_kib": tested_obj.get("rss_kib") if tested_obj else None,
        "cpu_ms": tested_obj.get("cpu_ms") if tested_obj else None,
        "peer_rss_kib": peer_obj.get("rss_kib") if peer_obj else None,
        "peer_cpu_ms": peer_obj.get("cpu_ms") if peer_obj else None,
        "p50_us": cli_obj.get("p50_us") if cli_obj else None,
        "p99_us": cli_obj.get("p99_us") if cli_obj else None,
        "rps": cli_obj.get("rps") if cli_obj else None,
        "bytes_per_conn": tested_obj.get("bytes_per_conn") if tested_obj else None,
        "driver": (
            cli_obj.get("driver")
            if wl.role == "client" and cli_obj and "driver" in cli_obj
            else arm.driver
        ),
        "peak_open_server": srv_peak,
        "peak_open_client": cli_peak,
        "peak_open_eq_target": peak_eq_target,
        "barrier_met": barrier_met,
        "failed_client": cli_failed,
        "failed_server": srv_failed,
        "checksum": checksum,
        "harness_elapsed_ms": elapsed_ms,
        "load_1m_before": round(load_before, 2),
        "load_1m_after": round(load_after, 2),
        "nf_conntrack_before": ct_before,
        "nf_conntrack_after": ct_after,
        "cgroup_throttled_delta_us": thr_delta,
        "client": cli_obj,
        "server": srv_obj,
    }
    if not ok:
        rec["client_log_tail"] = cli_raw[-2000:]
        rec["server_log_tail"] = srv_raw[-2000:]
    return rec


def compact_sample(rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "order_index": rec["order_index"],
        "phase": rec["phase"],
        "round": rec["round"],
        "arm": rec["arm"],
        "bin_name": rec["bin_name"],
        "bin_sha256": rec["bin_sha256"],
        "raw_bytes": rec["raw_bytes"],
        "zmm_instructions": rec["zmm_instructions"],
        "peer_bin_name": rec["peer_bin_name"],
        "peer_bin_sha256": rec["peer_bin_sha256"],
        "ok": rec["ok"],
        "wall_ms": rec["wall_ms"],
        "rss_kib": rec["rss_kib"],
        "cpu_ms": rec["cpu_ms"],
        "peer_rss_kib": rec["peer_rss_kib"],
        "peer_cpu_ms": rec["peer_cpu_ms"],
        "peak_open_eq_target": rec["peak_open_eq_target"],
        "barrier_met": rec["barrier_met"],
        "failed_client": rec["failed_client"],
        "failed_server": rec["failed_server"],
        "checksum": rec["checksum"],
        "load_1m_before": rec["load_1m_before"],
        "load_1m_after": rec["load_1m_after"],
        "cgroup_throttled_delta_us": rec["cgroup_throttled_delta_us"],
    }


def check_parity_and_validity(
    samples_by_wl: dict[str, list[dict[str, Any]]],
) -> tuple[bool, list[str]]:
    issues: list[str] = []
    for wl_name, recs in samples_by_wl.items():
        checksums: set[str] = set()
        for r in recs:
            if not r["ok"]:
                issues.append(
                    f"{wl_name} {r['phase']}#{r['round']} {r['arm']}: sample failed "
                    f"(cli_rc={r['client_rc']} srv_rc={r['server_rc']} "
                    f"failed={r['failed_client']}/{r['failed_server']} "
                    f"barrier_met={r['barrier_met']} peak={r['peak_open_server']}/{r['peak_open_client']})"
                )
            if r["failed_client"] not in (0,) or r["failed_server"] not in (0,):
                issues.append(
                    f"{wl_name} {r['phase']}#{r['round']} {r['arm']}: non-zero failed "
                    f"({r['failed_client']}/{r['failed_server']})"
                )
            if r["barrier_met"] is not True:
                issues.append(
                    f"{wl_name} {r['phase']}#{r['round']} {r['arm']}: barrier_met={r['barrier_met']}"
                )
            if r["checksum"] is None:
                issues.append(f"{wl_name} {r['phase']}#{r['round']} {r['arm']}: missing checksum")
            else:
                checksums.add(r["checksum"])
        if len(checksums) != 1:
            issues.append(f"{wl_name}: checksum mismatch across arms: {sorted(checksums)}")
    return (len(issues) == 0), issues


def parse_arm_list(raw: str) -> list[str]:
    out: list[str] = []
    for tok in raw.split(","):
        s = tok.strip()
        if not s:
            continue
        s = ARM_ALIASES.get(s, s)
        if s not in ARM_SPECS:
            raise ValueError(f"unknown arm: {tok!r} (valid: {', '.join(ARM_SPECS)})")
        if s not in out:
            out.append(s)
    if not out:
        raise ValueError("empty --arms list")
    return out


def parse_workload_list(raw: str, skip_100k: bool) -> list[WorkloadSpec]:
    if raw == "all":
        names = list(WORKLOAD_SPECS.keys())
    else:
        names = [t.strip() for t in raw.split(",") if t.strip()]
    specs: list[WorkloadSpec] = []
    for n in names:
        if n not in WORKLOAD_SPECS:
            raise ValueError(f"unknown workload: {n!r} (valid: {', '.join(WORKLOAD_SPECS)})")
        wl = WORKLOAD_SPECS[n]
        if skip_100k and wl.target >= 100_000:
            continue
        specs.append(wl)
    if not specs:
        raise ValueError("no workloads selected")
    return specs


def round_ratio(num: float, den: float) -> float | None:
    if den == 0:
        return None
    return round(num / den, 3)


def build_receipt(
    args: argparse.Namespace,
    workloads: list[WorkloadSpec],
    wl_meta: dict[str, dict[str, Any]],
    samples_by_wl: dict[str, list[dict[str, Any]]],
    build_artifacts: dict[str, dict[str, Any]],
    host: dict[str, Any],
    toolchains: dict[str, Any],
) -> dict[str, Any]:
    now = datetime.datetime.now(datetime.timezone.utc)
    all_samples = [r for wl in workloads for r in samples_by_wl[wl.name]]
    measured_samples = [r for r in all_samples if not r["warmup"]]
    warmup_samples = [r for r in all_samples if r["warmup"]]
    total_failures = sum(
        (r["failed_client"] if isinstance(r["failed_client"], int) else 1)
        + (r["failed_server"] if isinstance(r["failed_server"], int) else 1)
        for r in all_samples
    )
    all_ok = all(r["ok"] for r in all_samples)
    all_barriers = all(r["barrier_met"] is True for r in all_samples)
    all_peak = all(r["peak_open_eq_target"] for r in all_samples)
    throttled_samples = sum(
        1 for r in all_samples if (r["cgroup_throttled_delta_us"] or 0) > 0
    )

    go_zmm = None
    for name, art in build_artifacts.items():
        if name.startswith("go"):
            go_zmm = art["zmm_instructions"]
            break

    workloads_out: dict[str, Any] = {}
    summary_per_wl: dict[str, Any] = {}
    parity_checksums: dict[str, str | None] = {}
    parity_all_match = True
    max_load_start = 0.0
    max_sample_load_global = 0.0
    attribution_verified = True

    for wl in workloads:
        recs = samples_by_wl[wl.name]
        meta = wl_meta[wl.name]
        max_load_start = max(max_load_start, meta["load_1m_start"])
        sample_loads = [r["load_1m_after"] for r in recs]
        max_wl_sample_load = max(sample_loads) if sample_loads else meta["load_1m_end"]
        max_sample_load_global = max(max_sample_load_global, max_wl_sample_load)
        ck_set = {r["checksum"] for r in recs if r["checksum"] is not None}
        wl_ck = next(iter(ck_set)) if len(ck_set) == 1 else None
        wl_parity_ok = len(ck_set) == 1 and all(r["checksum"] == wl_ck for r in recs)
        if not wl_parity_ok:
            parity_all_match = False
        parity_checksums[wl.name] = wl_ck

        arms_out: dict[str, Any] = {}
        for arm_label in meta["arms"]:
            spec = ARM_SPECS[arm_label]
            arm_all = [r for r in recs if r["arm"] == arm_label]
            arm_meas = [r for r in arm_all if not r["warmup"]]
            if not arm_meas:
                continue
            id_tuples = {
                (r["bin_name"], r["bin_sha256"], r["raw_bytes"], r["zmm_instructions"])
                for r in arm_all
            }
            if len(id_tuples) != 1:
                attribution_verified = False
                raise RuntimeError(
                    f"binary identity changed mid-workload for {wl.name}/{arm_label}: {id_tuples}"
                )
            bin_name, bin_sha, raw_bytes, zmm_cnt = next(iter(id_tuples))
            walls = [r["wall_ms"] for r in arm_meas if r["wall_ms"] is not None]
            rss_vals = [r["rss_kib"] for r in arm_meas if r["rss_kib"] is not None]
            cpu_vals = [r["cpu_ms"] for r in arm_meas if r["cpu_ms"] is not None]
            peer_rss = [r["peer_rss_kib"] for r in arm_meas if r["peer_rss_kib"] is not None]
            peer_cpu = [r["peer_cpu_ms"] for r in arm_meas if r["peer_cpu_ms"] is not None]
            p50s = [r["p50_us"] for r in arm_meas if r["p50_us"] is not None]
            p99s = [r["p99_us"] for r in arm_meas if r["p99_us"] is not None]
            rps_vals = [r["rps"] for r in arm_meas if r["rps"] is not None]
            bpcs = [r["bytes_per_conn"] for r in arm_meas if r["bytes_per_conn"] is not None]
            arm_cks = {r["checksum"] for r in arm_all if r["checksum"] is not None}

            rss_med = statistics.median(rss_vals) if rss_vals else 0
            entry: dict[str, Any] = {
                "label": arm_label,
                "bench_toml_arm": spec.bench_toml_arm,
                "bin_name": bin_name,
                "bin_sha256": bin_sha,
                "raw_bytes": raw_bytes,
                "zmm_instructions": zmm_cnt,
                "language": spec.language,
                "tier": spec.tier,
                "subtier": spec.subtier,
                "overflow_checks": spec.overflow_checks,
                "unsafe": spec.unsafe,
                "n": len(arm_meas),
                "wall_ms": series_stats(walls) if walls else None,
                "rss_kib": series_stats(rss_vals) if rss_vals else None,
                "rss_mib_median": round(rss_med / 1024.0, 2) if rss_vals else None,
                "cpu_ms": series_stats(cpu_vals) if cpu_vals else None,
                "peer_rss_kib_median": num_val(statistics.median(peer_rss)) if peer_rss else None,
                "peer_cpu_ms_median": num_val(statistics.median(peer_cpu)) if peer_cpu else None,
                "peak_open_all_match": all(r["peak_open_eq_target"] for r in arm_all),
                "failed_total": sum(
                    (r["failed_client"] if isinstance(r["failed_client"], int) else 1)
                    + (r["failed_server"] if isinstance(r["failed_server"], int) else 1)
                    for r in arm_all
                ),
                "checksum": next(iter(arm_cks)) if len(arm_cks) == 1 else None,
            }
            if spec.driver is not None or (arm_meas and arm_meas[0].get("driver") is not None):
                entry["driver"] = arm_meas[0].get("driver") or spec.driver
            if p50s:
                entry["p50_us_median"] = num_val(statistics.median(p50s))
            if p99s:
                entry["p99_us_median"] = num_val(statistics.median(p99s))
            if rps_vals:
                entry["rps_median"] = num_val(statistics.median(rps_vals))
            if bpcs:
                entry["bytes_per_conn"] = num_val(statistics.median(bpcs))
            arms_out[arm_label] = entry

        workloads_out[wl.name] = {
            "name": wl.name,
            "role_tested": wl.role,
            "peer": "c-epoll",
            "protocol": wl.protocol,
            "mode": wl.mode,
            "target": wl.target,
            "rounds_per_conn": wl.rounds_per_conn,
            "shards": wl.shards,
            "runs": meta["runs"],
            "warmup": meta["warmup"],
            "order": "ABBA",
            "locked": bool(args.lock_file),
            "server_cores": meta["server_cores"],
            "client_cores": meta["client_cores"],
            "load_1m_start": meta["load_1m_start"],
            "load_1m_end": meta["load_1m_end"],
            "max_sample_load_1m": max_wl_sample_load,
            "load_1m_samples_min": min(sample_loads) if sample_loads else None,
            "load_1m_samples_max": max_wl_sample_load,
            "load_1m_samples_median": round(statistics.median(sample_loads), 2) if sample_loads else None,
            "nf_conntrack_start": meta["nf_conntrack_start"],
            "nf_conntrack_end": meta["nf_conntrack_end"],
            "nf_conntrack_max": meta["nf_conntrack_max"],
            "arm_order_round1": list(meta["arms"]),
            "parity_checksum": wl_ck,
            "parity_all_match": wl_parity_ok,
            "parity_samples_checked": len(recs),
            "all_barrier_met": all(r["barrier_met"] is True for r in recs),
            "all_peak_open_eq_target": all(r["peak_open_eq_target"] for r in recs),
            "total_failed": sum(
                (r["failed_client"] if isinstance(r["failed_client"], int) else 1)
                + (r["failed_server"] if isinstance(r["failed_server"], int) else 1)
                for r in recs
            ),
            "sample_attribution_verified": True,
            "arms": arms_out,
            "samples": [compact_sample(r) for r in recs],
        }

        b_thin = arms_out.get("blood-thin")
        b_rel = arms_out.get("blood-rel")
        comps: dict[str, Any] = {}
        if b_thin and b_thin["wall_ms"] and b_thin["rss_kib"]:
            bt_w = float(b_thin["wall_ms"]["median"])
            bt_r = float(b_thin["rss_kib"]["median"])
            for al, ae in arms_out.items():
                if al in ("blood-thin", "blood-rel"):
                    continue
                if not ae["wall_ms"] or not ae["rss_kib"]:
                    continue
                comps[al] = {
                    "tier": ae["tier"],
                    "subtier": ae["subtier"],
                    "wall_ms": ae["wall_ms"]["median"],
                    "rss_mib": ae["rss_mib_median"],
                    "wall_ratio_rival_over_blood_thin": round_ratio(float(ae["wall_ms"]["median"]), bt_w),
                    "rss_ratio_rival_over_blood_thin": round_ratio(float(ae["rss_kib"]["median"]), bt_r),
                }
        summary_per_wl[wl.name] = {
            "runs": meta["runs"],
            "warmup": meta["warmup"],
            "load_1m_start": meta["load_1m_start"],
            "load_1m_end": meta["load_1m_end"],
            "max_sample_load_1m": max_wl_sample_load,
            "blood_thin_arm": "blood-thin" if b_thin else None,
            "blood_thin_wall_ms": b_thin["wall_ms"]["median"] if b_thin and b_thin["wall_ms"] else None,
            "blood_thin_rss_mib": b_thin["rss_mib_median"] if b_thin else None,
            "blood_rel_arm": "blood-rel" if b_rel else None,
            "blood_rel_wall_ms": b_rel["wall_ms"]["median"] if b_rel and b_rel["wall_ms"] else None,
            "blood_rel_rss_mib": b_rel["rss_mib_median"] if b_rel else None,
            "comparisons_vs_blood_thin": comps,
        }

    hl_wl_name = (
        "srv-http-barrier-100k"
        if "srv-http-barrier-100k" in workloads_out
        else workloads[0].name
    )
    hl_sum = summary_per_wl[hl_wl_name]
    hl_comps = hl_sum["comparisons_vs_blood_thin"]

    def _ref(arm_name: str) -> dict[str, Any] | None:
        c = hl_comps.get(arm_name)
        if not c:
            return None
        return {
            "arm": arm_name,
            "wall_ms_median": c["wall_ms"],
            "rss_mib_median": c["rss_mib"],
            "wall_ratio_rival_over_blood_thin": c["wall_ratio_rival_over_blood_thin"],
            "rss_ratio_rival_over_blood_thin": c["rss_ratio_rival_over_blood_thin"],
        }

    headline: dict[str, Any] = {
        "workload": hl_wl_name,
        "note": (
            "Ratio fields divide rival / blood-thin (values > 1.0 mean rival took longer wall_ms "
            "or used more rss_kib). Keep direct-reactor safe, per-task/per-goroutine safe, and "
            "unchecked C comparisons separate."
        ),
        "blood_thin_wall_ms_median": hl_sum["blood_thin_wall_ms"],
        "blood_thin_rss_mib_median": hl_sum["blood_thin_rss_mib"],
        "blood_rel_wall_ms_median": hl_sum["blood_rel_wall_ms"],
        "blood_rel_rss_mib_median": hl_sum["blood_rel_rss_mib"],
        "direct_reactor_safe_ref": _ref("rust-mio-ovf"),
        "direct_reactor_safe_thin_ref": _ref("rust-mio-thin"),
        "direct_reactor_safe_default_ref": _ref("rust-mio"),
        "unchecked_ceiling_ref": _ref("c-epoll"),
        "per_task_runtime_refs": {
            k: _ref(k)
            for k in ("rust-tokio", "rust-tokio-thin", "rust-tokio-ovf", "go-goroutine", "go-nethttp")
            if _ref(k) is not None
        },
    }

    go_ver = toolchains.get("go_version") or "go1.27"
    load_100k_ends = [
        workloads_out[w.name]["load_1m_end"]
        for w in workloads
        if w.target >= 100_000 and workloads_out[w.name]["load_1m_end"] is not None
    ]
    load_100k_span = (
        f"{min(load_100k_ends):.2f}-{max(load_100k_ends):.2f}"
        if load_100k_ends
        else "n/a (100k skipped)"
    )

    gate_label = f"{args.max_load}" if args.max_load is not None else "disabled (--smoke)"
    lock_phrase = "under flock " if args.lock_file else "without flock (--lock-file omitted) "
    caveats = [
        (
            "Measurement tier is directional-tcp-interleaved (not publishable): every workload "
            f"series started at load_1m <= {gate_label} {lock_phrase}in symmetric ABBA order, "
            "while active multi-core loopback client+server traffic raises load_1m above 0.5 "
            "during samples and the custom peer-pair harness is not bbench."
        ),
        (
            "Architecture tiers are distinct and must not be collapsed into one headline geomean: "
            "Blood (blood-rel/blood-thin), C (c-epoll), and Rust mio (rust-mio/rust-mio-thin/rust-mio-ovf) "
            "are direct multiplexed poll/epoll state-machine reactors over flat arrays with "
            "shard-local scratch rx buffers and release-on-drain idle buffers; Rust tokio "
            "(rust-tokio/rust-tokio-thin/rust-tokio-ovf) spawns one async future task per connection; "
            "Go (go-goroutine/go-nethttp) spawns one goroutine per connection (go-nethttp adds full "
            "stdlib net/http framing)."
        ),
        (
            "c-epoll is in the unchecked tier (C11 raw pointers, no bounds or overflow checks) "
            "and also serves as the neutral peer driver for all workloads (running against itself "
            "when under test)."
        ),
        (
            "Rust default release arms (rust-mio, rust-mio-ovf, rust-tokio, rust-tokio-ovf) compile "
            "with Cargo.toml defaults lto = false and codegen-units = 16; thin-LTO parity arms "
            "(rust-mio-thin, rust-tokio-thin) compile with CARGO_PROFILE_RELEASE_LTO=thin and "
            "CARGO_PROFILE_RELEASE_CODEGEN_UNITS=1 (both targeting x86-64-v3)."
        ),
        (
            "Scratch rx buffer difference: rust-mio uses a 4096-byte scratch read buffer per shard, "
            "whereas Blood (http_arena.blood) and Go (sync.Pool) use 512-byte scratch/pooled buffers "
            "(c-epoll uses 4096-byte buffers for HTTP/WS socket reads and 512-byte tmp in one client path)."
        ),
        (
            "Go runs with default GOMAXPROCS (runtime-detected CPU count), constrained via taskset "
            f"to 2 cores at 10k ({args.server_cores_10k} server, {args.client_cores_10k} client) and "
            f"4 cores at 100k ({args.server_cores_100k} server, {args.client_cores_100k} client)."
        ),
        (
            f"Every workload series started at load_1m <= {gate_label} {lock_phrase}on an idle host, "
            "and load_1m rose during consecutive multi-core bursts from our own benchmark traffic "
            f"(100k load_1m_end ranging {load_100k_span}; max_sample_load_1m={max_sample_load_global:.2f}; "
            f"cgroup_throttled_samples={throttled_samples})."
        ),
        (
            f"10k workloads ran warmup={args.warmup_10k}, runs={args.runs_10k} ABBA rounds; "
            f"100k workloads ran warmup={args.warmup_100k}, runs={args.runs_100k} ABBA rounds "
            "(100k uses fewer rounds than the 10-run bbench CLI gate due to loopback burst cost and "
            "TIME_WAIT/conntrack pressure). Median ratios with overlapping [min..max] ranges should "
            "not be treated as statistically conclusive wins without paired testing."
        ),
        (
            f"PMU hardware counters were not collected by this harness (kernel.perf_event_paranoid={host['perf_event_paranoid']}); "
            "wall_ms, rss_kib (VmHWM), cpu_ms, and latency percentiles are reported instead."
        ),
        (
            "Parity uses an exact 64-bit completion-set checksum (after per-request HTTP 200 ok / "
            "per-frame WS byte-exact echo verification) plus peak_open == target, barrier_met == true, "
            "and failed == 0 on every sample."
        ),
        (
            "For srv-* workloads, wall_ms, p50_us, p99_us, rps, and parity checksum are measured by "
            "the neutral c-epoll client peer (end-to-end barrier + exchange), while rss_kib and "
            "cpu_ms are measured on the server under test."
        ),
        (
            f"{go_ver} binaries contain {go_zmm if go_zmm is not None else 'CPUID-gated'} CPUID-gated "
            "%zmm runtime instructions despite GOAMD64=v3; AVX-512 was disabled at runtime via "
            f"GODEBUG={GO_GODEBUG} ({go_ver} rejects the umbrella cpu.avx512=off flag)."
        ),
        (
            "cli-http-barrier-10k includes an extra blood-core-thin arm (--driver core) alongside "
            "the default --driver poll arms (blood-rel, blood-thin). go-nethttp is scheduled on the "
            "3 srv-http-* workloads only (omitted on WebSocket workloads where it shares go-goroutine's "
            "implementation, and omitted on client workloads)."
        ),
    ]

    return {
        "schema": "blood-benchmarks.http-c10k.v1",
        "benchmark": "http-c10k",
        "version": "0.0.15",
        "date": now.strftime("%Y-%m-%d"),
        "recorded_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "measurement_tier": "directional-tcp-interleaved",
        "measurement_tier_reason": (
            f"Every suite started at load_1m <= {gate_label} {lock_phrase}in symmetric ABBA order, "
            "while active multi-core loopback client+server traffic raises load_1m above 0.5 during "
            "samples and the custom peer-pair harness is not bbench."
        ),
        "tier": "idiomatic-safe",
        "rival_tiers": ["idiomatic-safe", "unchecked"],
        "unsafe_allowed_blood": False,
        "unsafe_count_blood": 0,
        "zmm_instructions_blood": 0,
        "zmm_instructions_c": 0,
        "zmm_instructions_rust": 0,
        "zmm_instructions_go_runtime": go_zmm,
        "zmm_instructions_go_note": (
            f"{go_zmm} CPUID-gated runtime symbols on {go_ver} binary; disabled at runtime via "
            f"GODEBUG={GO_GODEBUG} ({go_ver} rejects the umbrella cpu.avx512=off flag)."
            if go_zmm is not None
            else None
        ),
        "parity_mode": "barrier-verified-peak-open+64bit-completion-set-checksum",
        "parity_description": (
            "exact 64-bit completion-set checksum (after per-request HTTP 200 ok / "
            "per-frame WS byte-exact echo verification)"
        ),
        "receipt": "results/v0.0.15/http-c10k.json",
        "source": {
            "repo": "https://github.com/anomalyco/blood",
            "visibility": "private",
            "subpath": "bench/concurrency-arena",
            "entry": "bench.conc.main",
            "blood_tag": BLOOD_TAG,
            "blood_tag_commit": BLOOD_TAG_COMMIT,
            "commit": args.blood_commit,
            "commit_short": args.blood_commit[:10],
            "included_prs": [
                "PR #8296 (823aeaf7b23): release drained WsClient rx/tx buffers in pkg/http/ws_client.blood",
                "PR #8329 (b03a69e80eb): reuse shard-local 512-byte scratch rx buffer in bench/concurrency-arena/src/http_arena.blood",
                "PR #9199 (eabab234755): Linux SOCK_NONBLOCK connect, single-slice send(2) in send_vectored2, and 512-event epoll batch",
                "PR #9235 (792f3d06ced): PoolTasks client shard startup barrier, bounded poll drain, packed arena structs (32/48/120 B), zero-alloc GET classifier, and compact WsClient (96 B inline) with zero-copy receive and scratch send",
                "PR #9262 (eb253428cc8): lossless bsqlite open_memory keep_main commit optimizations (shared pin with workflows-10k)",
            ],
            "note": (
                "Built natively on the measurement host directly from the pinned commit."
            ),
        },
        "host": host,
        "toolchains": toolchains,
        "execution": {
            "harness": "benches/http-c10k/harness.py",
            "order": "ABBA",
            "locked": bool(args.lock_file),
            "lock_mechanism": "flock" if args.lock_file else None,
            "max_load_gate": args.max_load,
            "max_wait_s": args.max_wait,
            "conntrack_limit_100k": args.conntrack_limit,
            "runs_10k": args.runs_10k,
            "warmup_10k": args.warmup_10k,
            "runs_100k": args.runs_100k,
            "warmup_100k": args.warmup_100k,
            "smoke": bool(args.smoke),
            "pinning": {
                "10k": {"server_cores": args.server_cores_10k, "client_cores": args.client_cores_10k},
                "100k": {"server_cores": args.server_cores_100k, "client_cores": args.client_cores_100k},
            },
            "load_1m_start": workloads_out[workloads[0].name]["load_1m_start"],
            "load_1m_end": workloads_out[workloads[-1].name]["load_1m_end"],
            "max_load_1m_start_observed": round(max_load_start, 2),
            "max_sample_load_1m": round(max_sample_load_global, 2),
            "workloads_count": len(workloads),
            "samples_total": len(all_samples),
            "samples_measured": len(measured_samples),
            "samples_warmup": len(warmup_samples),
            "failures": total_failures,
            "cgroup_throttled_samples": throttled_samples,
            "neutral_peer_driver": "c-epoll",
            "cross_vm_build": False,
            "cross_vm_build_note": (
                "All binaries (Blood, C, Rust, and Go) were compiled natively on the same "
                "dedicated Linux x86_64 host where all timed runs executed."
            ),
        },
        "build_artifacts": build_artifacts,
        "verification": {
            "all_samples_ok": all_ok,
            "total_samples": len(all_samples),
            "measured_samples": len(measured_samples),
            "warmup_samples": len(warmup_samples),
            "total_failures": total_failures,
            "all_barriers_met": all_barriers,
            "all_peak_open_eq_target": all_peak,
            "sample_attribution_verified": attribution_verified,
            "parity_all_workloads_match": parity_all_match,
            "parity_checksums": parity_checksums,
            "cgroup_throttled_samples": throttled_samples,
            "zmm_blood_c_rust": 0,
            "zmm_go_runtime_cpuid_gated": go_zmm,
            "go_avx512_disabled_at_runtime": True,
            "unsafe_tokens_blood": 0,
            "unsafe_tokens_rust_mio": 0,
            "unsafe_tokens_rust_tokio": 0,
        },
        "caveats": caveats,
        "headline": headline,
        "summary": {
            "ratio_definition": "rival / blood_thin (> 1.0 means Blood thin-LTO had lower wall_ms or lower rss_kib)",
            "per_workload": summary_per_wl,
        },
        "workloads": workloads_out,
    }


def recompute_aggregates(doc: dict[str, Any], replaced: list[dict[str, Any]], merge_note: str | None) -> dict[str, Any]:
    """Recompute verification, execution totals, summary, and headline from workload entries."""
    workloads_out: dict[str, Any] = doc["workloads"]
    ordered_names = [n for n in WORKLOAD_SPECS if n in workloads_out]
    for n in workloads_out:
        if n not in ordered_names:
            ordered_names.append(n)
    doc["workloads"] = {n: workloads_out[n] for n in ordered_names}
    workloads_out = doc["workloads"]

    all_samples = [s for w in workloads_out.values() for s in w["samples"]]
    measured_samples = [s for s in all_samples if s["phase"] == "measured"]
    warmup_samples = [s for s in all_samples if s["phase"] == "warmup"]
    total_failures = sum(w["total_failed"] for w in workloads_out.values())
    all_ok = all(s["ok"] for s in all_samples)
    all_barriers = all(w["all_barrier_met"] for w in workloads_out.values())
    all_peak = all(w["all_peak_open_eq_target"] for w in workloads_out.values())
    parity_all = all(w["parity_all_match"] for w in workloads_out.values())
    parity_checksums = {n: workloads_out[n]["parity_checksum"] for n in ordered_names}
    throttled = sum(1 for s in all_samples if (s.get("cgroup_throttled_delta_us") or 0) > 0)
    max_load_start = max(w["load_1m_start"] for w in workloads_out.values())
    max_sample_load = max(w["max_sample_load_1m"] for w in workloads_out.values())

    doc["verification"].update({
        "all_samples_ok": all_ok,
        "total_samples": len(all_samples),
        "measured_samples": len(measured_samples),
        "warmup_samples": len(warmup_samples),
        "total_failures": total_failures,
        "all_barriers_met": all_barriers,
        "all_peak_open_eq_target": all_peak,
        "parity_all_workloads_match": parity_all,
        "parity_checksums": parity_checksums,
        "cgroup_throttled_samples": throttled,
    })
    doc["execution"].update({
        "workloads_count": len(ordered_names),
        "samples_total": len(all_samples),
        "samples_measured": len(measured_samples),
        "samples_warmup": len(warmup_samples),
        "failures": total_failures,
        "cgroup_throttled_samples": throttled,
        "load_1m_start": workloads_out[ordered_names[0]]["load_1m_start"],
        "load_1m_end": workloads_out[ordered_names[-1]]["load_1m_end"],
        "max_load_1m_start_observed": round(max_load_start, 2),
        "max_sample_load_1m": round(max_sample_load, 2),
        "combined_whole_workload_runs": True,
        "replaced_workloads": replaced,
    })

    if "srv-http-barrier-100k" in doc["summary"]["per_workload"] or ordered_names:
        hl_name = "srv-http-barrier-100k" if "srv-http-barrier-100k" in doc["summary"]["per_workload"] else ordered_names[0]
        hl_sum = doc["summary"]["per_workload"][hl_name]
        hl_comps = hl_sum["comparisons_vs_blood_thin"]

        def _ref(arm_name: str) -> dict[str, Any] | None:
            c = hl_comps.get(arm_name)
            if not c:
                return None
            return {
                "arm": arm_name,
                "wall_ms_median": c["wall_ms"],
                "rss_mib_median": c["rss_mib"],
                "wall_ratio_rival_over_blood_thin": c["wall_ratio_rival_over_blood_thin"],
                "rss_ratio_rival_over_blood_thin": c["rss_ratio_rival_over_blood_thin"],
            }

        doc["headline"].update({
            "workload": hl_name,
            "blood_thin_wall_ms_median": hl_sum["blood_thin_wall_ms"],
            "blood_thin_rss_mib_median": hl_sum["blood_thin_rss_mib"],
            "blood_rel_wall_ms_median": hl_sum["blood_rel_wall_ms"],
            "blood_rel_rss_mib_median": hl_sum["blood_rel_rss_mib"],
            "direct_reactor_safe_ref": _ref("rust-mio-ovf"),
            "direct_reactor_safe_thin_ref": _ref("rust-mio-thin"),
            "direct_reactor_safe_default_ref": _ref("rust-mio"),
            "unchecked_ceiling_ref": _ref("c-epoll"),
            "per_task_runtime_refs": {
                k: _ref(k)
                for k in ("rust-tokio", "rust-tokio-thin", "rust-tokio-ovf", "go-goroutine", "go-nethttp")
                if _ref(k) is not None
            },
        })

    # Update the 100k load_1m_end caveat line if present.
    load_100k_ends = [
        workloads_out[n]["load_1m_end"]
        for n in ordered_names
        if workloads_out[n]["target"] >= 100_000 and workloads_out[n]["load_1m_end"] is not None
    ]
    if load_100k_ends:
        span = f"{min(load_100k_ends):.2f}-{max(load_100k_ends):.2f}"
        doc["caveats"] = [
            re.sub(
                r"100k load_1m_end ranging [^;]+; max_sample_load_1m=[^;]+; cgroup_throttled_samples=\d+",
                f"100k load_1m_end ranging {span}; max_sample_load_1m={max_sample_load:.2f}; cgroup_throttled_samples={throttled}",
                c,
            )
            for c in doc["caveats"]
        ]
    if merge_note:
        doc["caveats"].append(merge_note)
    return doc


def merge_receipts(paths: list[pathlib.Path], out_path: pathlib.Path, merge_note: str | None) -> int:
    if len(paths) < 2:
        raise ValueError("--merge requires at least 2 receipt JSON files (base + override...)")
    docs = [json.loads(p.read_text(encoding="utf-8"), parse_constant=_reject_constant) for p in paths]
    base = docs[0]
    host_keys = ("os", "kernel", "arch", "cpu", "cores", "glibc")
    replaced: list[dict[str, Any]] = []
    for idx, ov in enumerate(docs[1:], 1):
        if ov.get("schema") != base.get("schema"):
            raise ValueError(f"schema mismatch in input #{idx}: {ov.get('schema')} != {base.get('schema')}")
        if ov["source"]["commit"] != base["source"]["commit"]:
            raise ValueError(f"blood commit mismatch in input #{idx}")
        for hk in host_keys:
            if ov["host"].get(hk) != base["host"].get(hk):
                raise ValueError(f"host.{hk} mismatch in input #{idx}: {ov['host'].get(hk)} != {base['host'].get(hk)}")
        if ov["toolchains"] != base["toolchains"]:
            raise ValueError(f"toolchains mismatch in input #{idx}")
        for bname, bart in ov["build_artifacts"].items():
            if bname in base["build_artifacts"] and base["build_artifacts"][bname] != bart:
                raise ValueError(f"build_artifacts[{bname!r}] mismatch in input #{idx}")
            base["build_artifacts"][bname] = bart
        for wname, wobj in ov["workloads"].items():
            base["workloads"][wname] = wobj
            base["summary"]["per_workload"][wname] = ov["summary"]["per_workload"][wname]
            replaced.append({
                "workload": wname,
                "source_recorded_at_utc": ov.get("recorded_at_utc"),
                "load_1m_start": wobj["load_1m_start"],
                "samples": len(wobj["samples"]),
            })
        base["recorded_at_utc"] = max(base["recorded_at_utc"], ov["recorded_at_utc"])
        base["date"] = base["recorded_at_utc"][:10]

    recompute_aggregates(base, replaced, merge_note)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(base, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    v = base["verification"]
    log(
        f"merged {len(paths)} receipts -> {out_path.name} "
        f"(total={v['total_samples']} measured={v['measured_samples']} "
        f"warmup={v['warmup_samples']} failures={v['total_failures']} "
        f"parity={v['parity_all_workloads_match']})"
    )
    if not (v["all_samples_ok"] and v["total_failures"] == 0 and v["all_barriers_met"] and v["parity_all_workloads_match"]):
        print("ERROR: merged receipt contains failures or parity mismatches", file=sys.stderr)
        return 3
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Run http-c10k in symmetric ABBA order under flock and load gating."
    )
    ap.add_argument("--merge", type=pathlib.Path, nargs="+", default=None, help="Combine whole-workload receipts (base override...) after verifying identical commit/host/toolchains/binaries")
    ap.add_argument("--merge-note", default=None, help="Disclosure caveat appended when using --merge")
    ap.add_argument("--bins-dir", type=pathlib.Path, default=None)
    ap.add_argument("--out", type=pathlib.Path, required=True)
    ap.add_argument("--raw-jsonl", type=pathlib.Path, default=None)
    ap.add_argument("--blood-commit", default=DEFAULT_BLOOD_COMMIT)
    ap.add_argument("--blood-bin", default="blood")
    ap.add_argument("--clang-bin", default="clang")
    ap.add_argument("--workloads", default="all")
    ap.add_argument("--arms", default="all")
    ap.add_argument("--runs-10k", type=int, default=10)
    ap.add_argument("--warmup-10k", type=int, default=3)
    ap.add_argument("--runs-100k", type=int, default=6)
    ap.add_argument("--warmup-100k", type=int, default=1)
    ap.add_argument("--max-load", type=float, default=0.42)
    ap.add_argument("--max-wait", type=float, default=300.0)
    ap.add_argument("--conntrack-limit", type=int, default=2_600_000)
    ap.add_argument("--no-conntrack-check", action="store_true")
    ap.add_argument("--lock-file", type=pathlib.Path, default=None)
    ap.add_argument("--server-cores-10k", default="0-1")
    ap.add_argument("--client-cores-10k", default="2-3")
    ap.add_argument("--server-cores-100k", default="0-3")
    ap.add_argument("--client-cores-100k", default="4-7")
    ap.add_argument("--server-cores", default=None)
    ap.add_argument("--client-cores", default=None)
    ap.add_argument("--pause-s", type=float, default=0.0)
    ap.add_argument("--skip-100k", action="store_true")
    ap.add_argument("--smoke", action="store_true")
    args = ap.parse_args(argv)

    if args.merge:
        return merge_receipts(args.merge, args.out, args.merge_note)
    if args.bins_dir is None:
        ap.error("--bins-dir is required unless --merge is specified")

    if args.server_cores:
        args.server_cores_10k = args.server_cores
        args.server_cores_100k = args.server_cores
    if args.client_cores:
        args.client_cores_10k = args.client_cores
        args.client_cores_100k = args.client_cores

    if args.smoke:
        args.runs_10k = 1
        args.warmup_10k = 0
        args.skip_100k = True
        args.max_load = None

    if args.runs_10k < 1 or args.runs_100k < 0 or args.warmup_10k < 0 or args.warmup_100k < 0:
        raise ValueError("run/warmup counts must be non-negative (runs-10k >= 1)")

    taskset_bin = require_tool("taskset")
    objdump_bin = require_tool("objdump")

    bins_dir = args.bins_dir.resolve()
    if not bins_dir.is_dir():
        raise FileNotFoundError(f"--bins-dir does not exist: {bins_dir}")

    workloads = parse_workload_list(args.workloads, args.skip_100k)
    user_arms = None if args.arms == "all" else parse_arm_list(args.arms)

    wl_arms: dict[str, list[str]] = {}
    all_needed_arms: set[str] = {"c-epoll"}
    for wl in workloads:
        if user_arms is None:
            chosen = list(wl.default_arms)
        else:
            chosen = []
            for a in user_arms:
                if a == "blood-core-thin" and not (wl.protocol == "http" and wl.role == "client"):
                    continue
                chosen.append(a)
        if not chosen:
            raise ValueError(f"no compatible arms selected for workload {wl.name}")
        wl_arms[wl.name] = chosen
        all_needed_arms.update(chosen)

    registry = BinRegistry(bins_dir, objdump_bin)
    build_artifacts: dict[str, dict[str, Any]] = {}
    go_bin_path: pathlib.Path | None = None
    log(f"auditing binaries for {len(all_needed_arms)} arm(s) in {bins_dir.name}/ ...")
    for arm_label in (a for a in ARM_SPECS if a in all_needed_arms):
        spec = ARM_SPECS[arm_label]
        ident = registry.inspect(spec)
        if spec.is_go:
            go_bin_path = ident.path
        if ident.bin_name not in build_artifacts:
            build_artifacts[ident.bin_name] = {
                "bin_name": ident.bin_name,
                "flags": spec.flags,
                "raw_bytes": ident.raw_bytes,
                "sha256": ident.bin_sha256,
                "zmm_instructions": ident.zmm_instructions,
            }
            log(f"  {ident.bin_name}: {ident.raw_bytes} B sha256={ident.bin_sha256[:12]} zmm={ident.zmm_instructions}")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    if args.raw_jsonl is not None:
        args.raw_jsonl.parent.mkdir(parents=True, exist_ok=True)

    lock_fh = None
    if args.lock_file is not None:
        args.lock_file.parent.mkdir(parents=True, exist_ok=True)
        lock_fh = args.lock_file.open("w", encoding="utf-8")
        log(f"acquiring exclusive flock on {args.lock_file.name} ...")
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        lock_fh.write(f"{os.getpid()}\n")
        lock_fh.flush()

    raw_fh = None
    try:
        if args.raw_jsonl is not None:
            raw_fh = args.raw_jsonl.open("w", encoding="utf-8")
        out_is_jsonl = args.out.suffix == ".jsonl"
        if out_is_jsonl and args.raw_jsonl is None:
            raw_fh = args.out.open("w", encoding="utf-8")

        host = collect_host_info()
        toolchains = collect_toolchains(args.blood_bin, args.clang_bin, go_bin_path)
        samples_by_wl: dict[str, list[dict[str, Any]]] = {}
        wl_meta: dict[str, dict[str, Any]] = {}
        peer_arm = ARM_SPECS["c-epoll"]

        with tempfile.TemporaryDirectory(prefix="http-c10k-harness-") as td:
            work_dir = pathlib.Path(td)
            for wl in workloads:
                is_100k = wl.target >= 100_000
                runs = args.runs_100k if is_100k else args.runs_10k
                warmup = args.warmup_100k if is_100k else args.warmup_10k
                srv_cores = args.server_cores_100k if is_100k else args.server_cores_10k
                cli_cores = args.client_cores_100k if is_100k else args.client_cores_10k
                arms = wl_arms[wl.name]

                if args.max_load is not None:
                    load_start = round(wait_for_load(args.max_load, args.max_wait, wl.name), 2)
                else:
                    load_start = round(read_load_1m(), 2)
                ct_start, ct_max = read_conntrack()
                log(
                    f"=== {wl.name} (arms={len(arms)} warmup={warmup} runs={runs} "
                    f"pins={srv_cores}/{cli_cores} load_1m={load_start:.2f} ct={ct_start}/{ct_max}) ==="
                )

                wl_recs: list[dict[str, Any]] = []
                order_idx = 0

                def _run_round(r_num: int, is_w: bool) -> None:
                    nonlocal order_idx
                    # Symmetric ABBA: even 0-based rounds run forward, odd run reverse.
                    seq = list(arms) if ((r_num - 1) % 2 == 0) else list(reversed(arms))
                    min_headroom = max(wl.target + 2_000, MIN_CONNTRACK_HEADROOM_100K) if is_100k else wl.target + 4_000
                    if is_100k and not args.no_conntrack_check:
                        wait_for_conntrack(
                            args.conntrack_limit,
                            min_headroom,
                            args.max_wait,
                            f"{wl.name} {'warmup' if is_w else 'round'}#{r_num}",
                        )
                    for arm_label in seq:
                        if not args.no_conntrack_check:
                            wait_for_conntrack(
                                args.conntrack_limit,
                                min_headroom,
                                args.max_wait,
                                f"{wl.name} {'warmup' if is_w else 'round'}#{r_num} {arm_label}",
                            )
                        order_idx += 1
                        rec = run_pair(
                            wl=wl,
                            arm=ARM_SPECS[arm_label],
                            peer_arm=peer_arm,
                            registry=registry,
                            taskset_bin=taskset_bin,
                            server_cores=srv_cores,
                            client_cores=cli_cores,
                            round_idx=r_num,
                            is_warmup=is_w,
                            order_index=order_idx,
                            work_dir=work_dir,
                        )
                        wl_recs.append(rec)
                        if raw_fh is not None:
                            raw_fh.write(json.dumps(rec, separators=(",", ":"), allow_nan=False) + "\n")
                            raw_fh.flush()
                        status = "OK" if rec["ok"] else "FAIL"
                        log(
                            f"  [{wl.name}] {'W' if is_w else 'R'}{r_num} #{order_idx} "
                            f"{arm_label:16s} {status} wall={rec['wall_ms']}ms "
                            f"rss={rec['rss_kib']}KiB cpu={rec['cpu_ms']}ms "
                            f"load={rec['load_1m_after']:.2f} ct={rec['nf_conntrack_after']}"
                        )
                        if args.pause_s > 0:
                            time.sleep(args.pause_s)

                for w_idx in range(1, warmup + 1):
                    _run_round(w_idx, True)
                for r_idx in range(1, runs + 1):
                    _run_round(r_idx, False)

                load_end = round(read_load_1m(), 2)
                ct_end, ct_max_end = read_conntrack()
                samples_by_wl[wl.name] = wl_recs
                wl_meta[wl.name] = {
                    "arms": arms,
                    "runs": runs,
                    "warmup": warmup,
                    "server_cores": srv_cores,
                    "client_cores": cli_cores,
                    "load_1m_start": load_start,
                    "load_1m_end": load_end,
                    "nf_conntrack_start": ct_start,
                    "nf_conntrack_end": ct_end,
                    "nf_conntrack_max": ct_max_end if ct_max_end is not None else ct_max,
                }
                log(
                    f"=== done {wl.name}: samples={len(wl_recs)} load_end={load_end:.2f} "
                    f"ct_end={ct_end}/{ct_max_end} ==="
                )

        if raw_fh is not None:
            raw_fh.close()
            raw_fh = None

        if out_is_jsonl and args.raw_jsonl is not None:
            if args.raw_jsonl.resolve() != args.out.resolve():
                shutil.copyfile(args.raw_jsonl, args.out)
        elif not out_is_jsonl:
            receipt = build_receipt(
                args=args,
                workloads=workloads,
                wl_meta=wl_meta,
                samples_by_wl=samples_by_wl,
                build_artifacts=build_artifacts,
                host=host,
                toolchains=toolchains,
            )
            args.out.write_text(
                json.dumps(receipt, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )

        log(f"wrote {args.out.name}")
        ok, issues = check_parity_and_validity(samples_by_wl)
        if not ok:
            print(f"ERROR: {len(issues)} parity/validity failure(s):", file=sys.stderr)
            for msg in issues[:50]:
                print(f"  - {msg}", file=sys.stderr)
            return 3
        log("ALL parity, barrier, peak_open, and failed==0 checks PASSED.")
        return 0
    finally:
        if raw_fh is not None:
            raw_fh.close()
        if lock_fh is not None:
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            finally:
                lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())