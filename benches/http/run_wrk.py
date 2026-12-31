#!/usr/bin/env python3
"""Run ABBA-interleaved wrk loopback HTTP/1.1 benchmarks with pinned cores.

Verifies HTTP status, Content-Type, Date/Server presence, and exact body SHA-256
for every server before timing, runs 2s warmup + 5s timed bursts in ABBA order,
asserts zero socket/non-2xx errors, records peak RSS (VmHWM), and terminates
every server cleanly on exit.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import signal
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any

EXPECTED_SHAS = {
    "/plaintext": ("text/plain", "dffd6021bb2bd5b0af676290809ec3a53191dd81c7f70a4b28688a362182986f"),
    "/json": ("application/json", "8811a6f55cb434d10921bccf7108016db61792083bb929eef0e592e376a0db9a"),
    "/users/42/posts/100": ("application/json", "9a8db1bf9fd9855e038e33b132eccfb6022bf5a39f508267ba51b01b075be12a"),
}

LAT_RE = re.compile(r"^\s*Latency\s+([\d.]+)(us|ms|s)\s+([\d.]+)(us|ms|s)\s+([\d.]+)(us|ms|s)", re.M)
PCT_RE = re.compile(r"^\s*(50|75|90|99)%\s+([\d.]+)(us|ms|s)", re.M)
RPS_RE = re.compile(r"^Requests/sec:\s+([\d.]+)", re.M)
TX_RE = re.compile(r"^Transfer/sec:\s+([\d.]+)(B|KB|MB|GB)", re.M)
REQS_RE = re.compile(r"^\s*(\d+)\s+requests\s+in\s+([\d.]+)(s|m|ms)", re.M)
SOCK_ERR_RE = re.compile(r"Socket errors:\s*(.+)")
NON2XX_RE = re.compile(r"Non-2xx or 3xx responses:\s*(\d+)")
BLOOD_VER_RE = re.compile(r"^blood\s+v?(\d\S*)", re.IGNORECASE)


def _normalize_version(raw: str) -> str | None:
    ver = raw.strip()
    if len(ver) > 1 and ver[0] in ("v", "V") and ver[1].isdigit():
        ver = ver[1:]
    return ver or None


def resolve_blood_version(cli_version: str | None = None) -> str | None:
    """Resolve Blood version for labels: CLI, BLOOD_VERSION, $BLOOD --version, then workspace.blood."""
    for raw in (cli_version, os.environ.get("BLOOD_VERSION")):
        if raw:
            ver = _normalize_version(raw)
            if ver:
                return ver

    blood_bin = os.environ.get("BLOOD") or "blood"
    try:
        res = subprocess.run(
            [blood_bin, "--version"],
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5.0,
        )
        if res.returncode == 0:
            lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
            m = BLOOD_VER_RE.match(lines[0]) if lines else None
            if m:
                return m.group(1)
    except (OSError, subprocess.SubprocessError):
        pass

    parents = pathlib.Path(__file__).resolve().parents
    if len(parents) > 2:
        try:
            ws_text = (parents[2] / "workspace.blood").read_text(encoding="utf-8")
            m = re.search(r'^\s*toolchain:\s*"([^"]+)"\s*$', ws_text, re.MULTILINE)
            ver = _normalize_version(m.group(1)) if m else None
            if ver:
                return ver
        except OSError:
            pass

    return None


def to_us(val: str, unit: str) -> float:
    x = float(val)
    if unit == "us":
        return x
    if unit == "ms":
        return x * 1000.0
    if unit == "s":
        return x * 1_000_000.0
    raise ValueError(f"unknown time unit: {unit}")


def to_mib_s(val: str, unit: str) -> float:
    x = float(val)
    if unit == "B":
        return x / (1024.0 * 1024.0)
    if unit == "KB":
        return x / 1024.0
    if unit == "MB":
        return x
    if unit == "GB":
        return x * 1024.0
    raise ValueError(f"unknown size unit: {unit}")


def parse_wrk(output: str) -> dict[str, Any]:
    rps_m = RPS_RE.search(output)
    lat_m = LAT_RE.search(output)
    reqs_m = REQS_RE.search(output)
    tx_m = TX_RE.search(output)
    if not rps_m or not lat_m or not reqs_m:
        raise RuntimeError(f"failed to parse wrk output:\n{output}")
    pcts = {m.group(1): round(to_us(m.group(2), m.group(3)), 2) for m in PCT_RE.finditer(output)}
    sock_m = SOCK_ERR_RE.search(output)
    non2xx_m = NON2XX_RE.search(output)
    return {
        "requests_per_sec": round(float(rps_m.group(1)), 2),
        "total_requests": int(reqs_m.group(1)),
        "transfer_mib_s": round(to_mib_s(tx_m.group(1), tx_m.group(2)), 2) if tx_m else None,
        "latency_avg_us": round(to_us(lat_m.group(1), lat_m.group(2)), 2),
        "latency_stdev_us": round(to_us(lat_m.group(3), lat_m.group(4)), 2),
        "latency_max_us": round(to_us(lat_m.group(5), lat_m.group(6)), 2),
        "latency_p50_us": pcts.get("50"),
        "latency_p75_us": pcts.get("75"),
        "latency_p90_us": pcts.get("90"),
        "latency_p99_us": pcts.get("99"),
        "socket_errors": sock_m.group(1).strip() if sock_m else None,
        "non_2xx": int(non2xx_m.group(1)) if non2xx_m else 0,
    }


def read_vmhwm_kib(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/status", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1])
    except OSError:
        return None
    return None


def wait_ready(port: int, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    url = f"http://127.0.0.1:{port}/plaintext"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=0.2) as resp:
                if resp.status == 200 and resp.read() == b"Hello, World!":
                    return
        except Exception:
            time.sleep(0.03)
    raise RuntimeError(f"server on port {port} did not become ready in {timeout_s}s")


def verify_parity(port: int) -> None:
    for path, (exp_ct, exp_sha) in EXPECTED_SHAS.items():
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=1.0) as resp:
            body = resp.read()
            ct = resp.headers.get("Content-Type", "")
            date = resp.headers.get("Date", "")
            srv = resp.headers.get("Server", "")
            sha = hashlib.sha256(body).hexdigest()
            if resp.status != 200 or ct != exp_ct or sha != exp_sha or not date or not srv:
                raise RuntimeError(
                    f"parity mismatch on {path}: status={resp.status} ct={ct!r} "
                    f"sha={sha} date={bool(date)} srv={bool(srv)} body={body!r}"
                )
    req_404 = urllib.request.Request(f"http://127.0.0.1:{port}/missing")
    try:
        urllib.request.urlopen(req_404, timeout=1.0)
        raise RuntimeError("expected 404 on /missing")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise RuntimeError(f"expected 404 on /missing, got {e.code}")
    req_405 = urllib.request.Request(f"http://127.0.0.1:{port}/plaintext", method="POST", data=b"")
    try:
        urllib.request.urlopen(req_405, timeout=1.0)
        raise RuntimeError("expected 405 on POST /plaintext")
    except urllib.error.HTTPError as e:
        if e.code != 405:
            raise RuntimeError(f"expected 405 on POST /plaintext, got {e.code}")


def stop_proc(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2.0)


def run_burst(
    cmd: list[str],
    env_extra: dict[str, str],
    server_cpus: str,
    client_cpus: str,
    port: int,
    path: str,
    wrk_threads: int,
    wrk_conns: int,
    warmup_s: int,
    burst_s: int,
    script: str | None,
    check_parity: bool,
) -> dict[str, Any]:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    env.update(env_extra)
    full_cmd = ["taskset", "-c", server_cpus, *cmd]
    proc = subprocess.Popen(full_cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        wait_ready(port)
        if check_parity:
            verify_parity(port)
        url = f"http://127.0.0.1:{port}{path}"
        base_wrk = ["taskset", "-c", client_cpus, "wrk", f"-t{wrk_threads}", f"-c{wrk_conns}"]
        if script:
            base_wrk += ["-s", script]
        if warmup_s > 0:
            subprocess.run([*base_wrk, f"-d{warmup_s}s", url], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        res = subprocess.run([*base_wrk, f"-d{burst_s}s", "--latency", url], check=True, capture_output=True, text=True)
        hwm = read_vmhwm_kib(proc.pid)
        parsed = parse_wrk(res.stdout)
        parsed["peak_rss_kib"] = hwm
        if parsed["non_2xx"] != 0:
            raise RuntimeError(f"non-2xx responses ({parsed['non_2xx']}) on {cmd} {path}")
        if parsed["socket_errors"]:
            raise RuntimeError(f"socket errors ({parsed['socket_errors']}) on {cmd} {path}")
        return parsed
    finally:
        stop_proc(proc)
        if proc.stderr:
            proc.stderr.close()
        time.sleep(0.15)


def abba_schedule(names: list[str], bursts: int) -> list[str]:
    seq: list[str] = []
    for r in range(bursts):
        seq.extend(names if r % 2 == 0 else list(reversed(names)))
    return seq


def read_load1() -> float:
    with open("/proc/loadavg", "r", encoding="utf-8") as f:
        return float(f.read().split()[0])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pipeline-lua", required=True)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--burst", type=int, default=5)
    ap.add_argument("--bursts", type=int, default=3)
    ap.add_argument("--mode", choices=["1t", "4t", "all"], default="all")
    ap.add_argument("--base-port", type=int, default=18200)
    ap.add_argument(
        "--blood-version",
        default=None,
        help="Blood version for server labels (default: $BLOOD_VERSION, $BLOOD --version, workspace.blood)",
    )
    args = ap.parse_args()

    bd = args.bin_dir
    blood_ver = resolve_blood_version(args.blood_version)
    blood_prefix = f"blood-{blood_ver}" if blood_ver else "blood"
    blood_rel = f"{blood_prefix}-release"
    blood_thin = f"{blood_prefix}-thin-lto"

    servers_1t = [
        (blood_rel, "idiomatic-safe", lambda p: [f"{bd}/httpbench-blood-rel", "serve", str(p), "1", "10000"], {}),
        (blood_thin, "idiomatic-safe", lambda p: [f"{bd}/httpbench-blood-thin", "serve", str(p), "1", "10000"], {}),
        ("go-nethttp", "idiomatic-safe", lambda p: [f"{bd}/httpbench-nethttp", "serve", str(p)], {"GOMAXPROCS": "1", "GODEBUG": "cpu.avx512=off"}),
        ("go-fasthttp", "idiomatic-safe", lambda p: [f"{bd}/httpbench-fasthttp", "serve", str(p)], {"GOMAXPROCS": "1", "GODEBUG": "cpu.avx512=off"}),
        ("c-picohttpparser", "unchecked", lambda p: [f"{bd}/httpbench-cpico", "serve", str(p), "1", "10000"], {}),
    ]
    servers_4t = [
        (blood_rel, "idiomatic-safe", lambda p: [f"{bd}/httpbench-blood-rel", "serve", str(p), "4", "10000"], {}),
        (blood_thin, "idiomatic-safe", lambda p: [f"{bd}/httpbench-blood-thin", "serve", str(p), "4", "10000"], {}),
        ("go-nethttp", "idiomatic-safe", lambda p: [f"{bd}/httpbench-nethttp", "serve", str(p)], {"GOMAXPROCS": "4", "GODEBUG": "cpu.avx512=off"}),
        ("go-fasthttp", "idiomatic-safe", lambda p: [f"{bd}/httpbench-fasthttp", "serve", str(p)], {"GOMAXPROCS": "4", "GODEBUG": "cpu.avx512=off"}),
        ("c-picohttpparser", "unchecked", lambda p: [f"{bd}/httpbench-cpico", "serve", str(p), "4", "10000"], {}),
    ]

    workloads: list[dict[str, Any]] = []
    if args.mode in ("1t", "all"):
        workloads += [
            {"name": "plaintext-1t", "path": "/plaintext", "scpus": "0", "ccpus": "4-7", "t": 4, "c": 64, "script": None, "servers": servers_1t, "pipeline_depth": 1},
            {"name": "json-1t", "path": "/json", "scpus": "0", "ccpus": "4-7", "t": 4, "c": 64, "script": None, "servers": servers_1t, "pipeline_depth": 1},
            {"name": "users-param-1t", "path": "/users/42/posts/100", "scpus": "0", "ccpus": "4-7", "t": 4, "c": 64, "script": None, "servers": servers_1t, "pipeline_depth": 1},
            {"name": "plaintext-p16-1t", "path": "/plaintext", "scpus": "0", "ccpus": "4-7", "t": 4, "c": 64, "script": args.pipeline_lua, "servers": servers_1t, "pipeline_depth": 16},
        ]
    if args.mode in ("4t", "all"):
        workloads += [
            {"name": "plaintext-4t", "path": "/plaintext", "scpus": "0-3", "ccpus": "4-7", "t": 4, "c": 256, "script": None, "servers": servers_4t, "pipeline_depth": 1},
            {"name": "json-4t", "path": "/json", "scpus": "0-3", "ccpus": "4-7", "t": 4, "c": 256, "script": None, "servers": servers_4t, "pipeline_depth": 1},
            {"name": "users-param-4t", "path": "/users/42/posts/100", "scpus": "0-3", "ccpus": "4-7", "t": 4, "c": 256, "script": None, "servers": servers_4t, "pipeline_depth": 1},
        ]

    report: dict[str, Any] = {
        "warmup_s": args.warmup,
        "burst_s": args.burst,
        "bursts": args.bursts,
        "order": "abba",
        "workloads": {},
    }
    port = args.base_port
    verified: set[str] = set()

    for wl in workloads:
        smap = {name: (tier, mk, env) for name, tier, mk, env in wl["servers"]}
        names = [name for name, _, _, _ in wl["servers"]]
        sched = abba_schedule(names, args.bursts)
        samples: dict[str, list[dict[str, Any]]] = {n: [] for n in names}
        load_start = read_load1()
        print(f"=== {wl['name']} ({wl['path']}, scpus={wl['scpus']}, wrk -t{wl['t']} -c{wl['c']}, pipe={wl['pipeline_depth']}, load1={load_start:.2f}) ===", flush=True)
        for idx, name in enumerate(sched):
            tier, mk, env = smap[name]
            p = port
            port += 1
            vkey = f"{name}:{wl['scpus']}"
            do_verify = vkey not in verified
            try:
                sample = run_burst(
                    mk(p), env, wl["scpus"], wl["ccpus"], p, wl["path"],
                    wl["t"], wl["c"], args.warmup, args.burst, wl["script"], do_verify
                )
                verified.add(vkey)
                samples[name].append(sample)
                print(
                    f"  [{idx+1:2d}/{len(sched)}] {name:22s} rps={sample['requests_per_sec']:10.2f} "
                    f"avg={sample['latency_avg_us']:7.1f}us p99={sample['latency_p99_us'] or 0:7.1f}us "
                    f"rss={sample['peak_rss_kib'] or 0}KiB",
                    flush=True,
                )
            except Exception as exc:
                print(f"  [{idx+1:2d}/{len(sched)}] {name:22s} ERROR: {exc}", flush=True)
                samples[name].append({"error": str(exc)})
        summary: dict[str, Any] = {}
        for name in names:
            tier = smap[name][0]
            ok_samples = [s for s in samples[name] if "error" not in s]
            if not ok_samples:
                summary[name] = {"tier": tier, "status": "error", "samples": samples[name]}
                continue
            rpss = [s["requests_per_sec"] for s in ok_samples]
            avgs = [s["latency_avg_us"] for s in ok_samples]
            p50s = [s["latency_p50_us"] for s in ok_samples if s["latency_p50_us"] is not None]
            p99s = [s["latency_p99_us"] for s in ok_samples if s["latency_p99_us"] is not None]
            rsss = [s["peak_rss_kib"] for s in ok_samples if s["peak_rss_kib"] is not None]
            summary[name] = {
                "tier": tier,
                "status": "ok" if len(ok_samples) == args.bursts else "partial",
                "bursts_ok": len(ok_samples),
                "median_rps": round(statistics.median(rpss), 2),
                "min_rps": round(min(rpss), 2),
                "max_rps": round(max(rpss), 2),
                "rps_samples": rpss,
                "median_latency_avg_us": round(statistics.median(avgs), 2),
                "median_latency_p50_us": round(statistics.median(p50s), 2) if p50s else None,
                "median_latency_p99_us": round(statistics.median(p99s), 2) if p99s else None,
                "peak_rss_kib_max": max(rsss) if rsss else None,
                "total_non_2xx": sum(s["non_2xx"] for s in ok_samples),
                "samples": samples[name],
            }
        report["workloads"][wl["name"]] = {
            "path": wl["path"],
            "server_cores": wl["scpus"],
            "client_cores": wl["ccpus"],
            "wrk_threads": wl["t"],
            "wrk_connections": wl["c"],
            "pipeline_depth": wl["pipeline_depth"],
            "schedule": sched,
            "load_1m_start": load_start,
            "load_1m_end": read_load1(),
            "results": summary,
        }
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
    print(f"Wrote {args.out}", flush=True)


if __name__ == "__main__":
    main()