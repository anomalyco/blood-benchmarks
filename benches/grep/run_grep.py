#!/usr/bin/env python3
"""Fair, reproducible bgrep vs ripgrep 16.0.0 benchmark runner (stdlib only).

Features:
  - Real pipe draining via pmu_spawn (never /dev/null) with separate child and
    drainer CPU pinning and accurate peak RSS (no Python fork() RSS floor).
  - Optional Linux perf_event_open PMU counters (cycles:u, instructions:u,
    branch_misses:u) with 100% residency checking (zero multiplexing).
  - Strict exit-code, byte-count, line-count, and SHA-256 parity gate (exact
    for single-file t1, LC_ALL=C sorted-line for tree/MT).
  - Refuses ripgrep < 16.0.0 unless --allow-old-rg is passed.
  - Binary provenance + objdump %ymm/%zmm ISA audit (no hostnames or raw paths
    in emitted JSON).
  - Both idle and busy-jiffy KVM steal probes plus per-case /proc/stat steal
    and unstolen CPU-seconds.
  - Rotated + odd-round-reversed interleaving, optional A/A noise control,
    and per-case rg-best aggregation across all rg-* arms.
  - Offline --smoke mode on a tiny deterministic synthetic fixture.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import gzip
import hashlib
import json
import math
import os
import pathlib
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
MIN_RG_VERSION = (16, 0, 0)


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def digest_output(path: pathlib.Path, sort_lines: bool) -> dict[str, Any]:
    data = path.read_bytes()
    n_bytes = len(data)
    if not sort_lines:
        n_lines = data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
        return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": n_bytes, "lines": n_lines}
    lines = data.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()
    lines.sort()
    h = hashlib.sha256()
    for ln in lines:
        h.update(ln)
        h.update(b"\n")
    return {"sha256": h.hexdigest(), "bytes": n_bytes, "lines": len(lines)}


def parse_semver(text: str) -> tuple[int, int, int] | None:
    m = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", text)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def count_isa_regs(path: pathlib.Path) -> dict[str, int | None]:
    if platform.machine() not in ("x86_64", "AMD64"):
        return {"ymm": None, "zmm": None}
    objdump = shutil.which("objdump")
    if not objdump:
        return {"ymm": None, "zmm": None}
    try:
        proc = subprocess.Popen(
            [objdump, "-d", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert proc.stdout is not None
        ymm = 0
        zmm = 0
        for line in proc.stdout:
            if b"%zmm" in line:
                zmm += 1
            elif b"%ymm" in line:
                ymm += 1
        proc.wait(timeout=120)
        if proc.returncode != 0:
            return {"ymm": None, "zmm": None}
        return {"ymm": ymm, "zmm": zmm}
    except Exception:
        return {"ymm": None, "zmm": None}


def inspect_binary(name: str, path: pathlib.Path, allow_old_rg: bool, skip_isa: bool) -> dict[str, Any]:
    if not path.is_file() or not os.access(path, os.X_OK):
        raise SystemExit(f"error: arm {name} binary not executable: {path}")
    ver_out = subprocess.run(
        [str(path), "--version"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    ver_line = (ver_out.stdout.splitlines() or ["unknown"])[0].strip()
    if name.startswith("rg") and not allow_old_rg:
        sv = parse_semver(ver_line)
        if sv is None or sv < MIN_RG_VERSION:
            raise SystemExit(
                f"error: arm {name} reports '{ver_line}', expected ripgrep >= "
                f"{'.'.join(map(str, MIN_RG_VERSION))} (pass --allow-old-rg to override)"
            )
    isa = {"ymm": None, "zmm": None} if skip_isa else count_isa_regs(path)
    return {
        "name": name,
        "path": f"<bin>/{name}",
        "version": ver_line,
        "file_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "isa_ymm_insns": isa["ymm"],
        "isa_zmm_insns": isa["zmm"],
    }


def read_proc_stat(cpu: int | None = None) -> list[int] | None:
    p = pathlib.Path("/proc/stat")
    if not p.is_file():
        return None
    key = "cpu" if cpu is None else f"cpu{cpu}"
    for line in p.read_text(encoding="ascii").splitlines():
        parts = line.split()
        if parts and parts[0] == key:
            return [int(x) for x in parts[1:]]
    return None


def stat_delta(a: list[int] | None, b: list[int] | None) -> dict[str, Any] | None:
    if not a or not b or len(a) < 8 or len(b) < 8:
        return None
    d = [max(0, y - x) for x, y in zip(a, b)]
    total = sum(d[:8])
    user = d[0] + d[1]
    system = d[2]
    idle = d[3] + d[4]
    steal = d[7]
    busy = max(0, total - idle)
    hz = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    return {
        "total_jiffies": total,
        "busy_jiffies": busy,
        "steal_jiffies": steal,
        "steal_pct_of_total": round(100.0 * steal / total, 3) if total > 0 else 0.0,
        "steal_pct_of_busy": round(100.0 * steal / busy, 3) if busy > 0 else 0.0,
        "unstolen_cpu_s": round((user + system) / float(hz), 4),
    }


def probe_steal(pin_cpu: int | None, seconds: float = 1.0) -> dict[str, Any]:
    if not pathlib.Path("/proc/stat").is_file() or seconds <= 0:
        return {"supported": False}
    a0 = read_proc_stat(None)
    time.sleep(min(0.5, seconds))
    a1 = read_proc_stat(None)
    idle = stat_delta(a0, a1)

    # Busy probe: spin on pin_cpu (or current CPU) so KVM steal actually shows up.
    old_aff = None
    target_cpu = pin_cpu if (pin_cpu is not None and pin_cpu >= 0) else None
    if target_cpu is not None and hasattr(os, "sched_getaffinity"):
        try:
            old_aff = os.sched_getaffinity(0)
            os.sched_setaffinity(0, {target_cpu})
        except OSError:
            old_aff = None
            target_cpu = None
    b0 = read_proc_stat(target_cpu)
    deadline = time.monotonic() + seconds
    acc = 0
    while time.monotonic() < deadline:
        for k in range(1, 5000):
            acc = (acc * 1664525 + k + 1013904223) & 0xFFFFFFFF
    b1 = read_proc_stat(target_cpu)
    if old_aff is not None:
        try:
            os.sched_setaffinity(0, old_aff)
        except OSError:
            pass
    busy = stat_delta(b0, b1)
    return {
        "supported": True,
        "probe_cpu": target_cpu,
        "idle": idle,
        "busy": busy,
        "sink": acc & 1,
    }


def wait_quiet(max_load: float, timeout_s: float = 180.0) -> dict[str, Any]:
    if max_load <= 0 or not hasattr(os, "getloadavg"):
        return {"checked": False, "passed": True}
    start = time.monotonic()
    first = os.getloadavg()[0]
    cur = first
    while cur > max_load and (time.monotonic() - start) < timeout_s:
        time.sleep(2.0)
        cur = os.getloadavg()[0]
    return {
        "checked": True,
        "max_load": max_load,
        "initial_load_1m": round(first, 3),
        "final_load_1m": round(cur, 3),
        "waited_s": round(time.monotonic() - start, 2),
        "passed": cur <= max_load,
    }


def cpu_model() -> str:
    p = pathlib.Path("/proc/cpuinfo")
    if p.is_file():
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    return platform.processor() or platform.machine()


def run_spawn(
    spawner: pathlib.Path,
    argv: list[str],
    env: dict[str, str],
    cwd: pathlib.Path,
    pin_cpu: int | None = None,
    drain_cpu: int | None = None,
    pmu: bool = False,
    stdout_file: pathlib.Path | None = None,
    stderr_file: pathlib.Path | None = None,
) -> dict[str, Any]:
    cmd = [str(spawner)]
    if pin_cpu is not None and pin_cpu >= 0:
        cmd += ["--pin", str(pin_cpu)]
    if drain_cpu is not None and drain_cpu >= 0:
        cmd += ["--drain-pin", str(drain_cpu)]
    if pmu:
        cmd.append("--pmu")
    if stdout_file is not None:
        cmd += ["--stdout-file", str(stdout_file)]
    if stderr_file is not None:
        cmd += ["--stderr-file", str(stderr_file)]
    cmd.append("--")
    cmd.extend(argv)
    proc = subprocess.run(cmd, env=env, cwd=str(cwd), capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"pmu_spawn failed (rc={proc.returncode}): {proc.stderr.strip()}")
    return json.loads(proc.stdout.strip())


def build_case_argv(
    bin_path: pathlib.Path,
    common_flags: list[str],
    mode_flags: list[str],
    case: dict[str, Any],
    corpus_rel: str,
) -> list[str]:
    argv = [str(bin_path), *common_flags, *mode_flags, *case["flags"]]
    if case["pattern"] is not None:
        argv += ["-e", case["pattern"]]
    argv += ["--", corpus_rel]
    return argv


def geomean(vals: list[float]) -> float | None:
    pos = [v for v in vals if v > 0 and math.isfinite(v)]
    if not pos:
        return None
    return math.exp(sum(math.log(v) for v in pos) / len(pos))


def pmu_residency_ok(pmu: dict[str, Any] | None) -> bool:
    if not pmu or not pmu.get("ok"):
        return False
    for k in ("cycles", "instructions", "branch_misses"):
        en = pmu.get(f"{k}_en", 0)
        run = pmu.get(f"{k}_run", 0)
        if en <= 0 or run != en:
            return False
    return True


def make_smoke_corpus(root: pathlib.Path) -> dict[str, str]:
    linux = root / "linux"
    (linux / "drivers").mkdir(parents=True)
    (linux / ".gitignore").write_text("ignored.c\n", encoding="utf-8")
    (linux / "ignored.c").write_text("static int PM_RESUME = 1;\n", encoding="utf-8")
    (linux / "drivers" / "pm.c").write_text(
        "\n".join(
            [
                "/* alpha \u03b1 \u0391 beta */",
                "static int pm_resume_cb(void) { return PM_RESUME; }",
                "static int DEV_RESUME = 2; /* pm_resume */",
                "static int ERR_SYS = 3; /* pme_turn_off */",
                "/* xAh hello world again today folks */",
                "/* line after */",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    subs = root / "en.txt"
    subs_text = (
        "\n".join(
            [
                "Sherlock Holmes met John Watson in London near the police station.",
                "sherlock holmes drank coffee at a CAF\u00c9 with a na\u00efve fianc\u00e9.",
                "Mister Holmes smiled after solving the murder.",
                "alpha bravo delta gamma omega sigma theta",
                "Ordinary subtitle line without a match.",
            ]
        )
        + "\n"
    )
    subs.write_text(subs_text * 50, encoding="utf-8")
    subs_gz = root / "en_100m.txt.gz"
    with subs_gz.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", compresslevel=6, fileobj=raw, mtime=0) as gz:
            gz.write(subs.read_bytes())
    return {"linux": "linux", "subs": "en.txt", "subs_gz": "en_100m.txt.gz"}


def summarize_subset(
    case_records: list[dict[str, Any]],
    baseline: str,
    rival: str,
    is_best: bool = False,
    rg_arms: list[str] | None = None,
) -> dict[str, Any]:
    med_ratios: list[float] = []
    min_ratios: list[float] = []
    paired_ratios: list[float] = []
    cyc_ratios: list[float] = []
    ins_ratios: list[float] = []
    wins = 0
    losses = 0
    ties = 0
    skipped_parity = 0

    for rec in case_records:
        if not rec["parity_ok"]:
            skipped_parity += 1
            continue
        arms = rec["arms"]
        b = arms[baseline]
        b_med = b["median_ms"]
        b_min = b["min_ms"]
        b_samples = b["wall_ms"]
        if is_best:
            assert rg_arms
            r_med = min(arms[r]["median_ms"] for r in rg_arms)
            r_min = min(arms[r]["min_ms"] for r in rg_arms)
            r_samples = [min(arms[r]["wall_ms"][k] for r in rg_arms) for k in range(len(b_samples))]
            r_cycs = [arms[r]["pmu"]["cycles_u"] for r in rg_arms if pmu_residency_ok(arms[r].get("pmu"))]
            r_inss = [arms[r]["pmu"]["instructions_u"] for r in rg_arms if pmu_residency_ok(arms[r].get("pmu"))]
            r_cyc = min(r_cycs) if len(r_cycs) == len(rg_arms) else None
            r_ins = min(r_inss) if len(r_inss) == len(rg_arms) else None
        else:
            r = arms[rival]
            r_med = r["median_ms"]
            r_min = r["min_ms"]
            r_samples = r["wall_ms"]
            r_cyc = r["pmu"]["cycles_u"] if pmu_residency_ok(r.get("pmu")) else None
            r_ins = r["pmu"]["instructions_u"] if pmu_residency_ok(r.get("pmu")) else None

        if b_med <= 0 or r_med <= 0:
            continue
        ratio = r_med / b_med
        med_ratios.append(ratio)
        if b_min > 0 and r_min > 0:
            min_ratios.append(r_min / b_min)
        pairs = [rs / bs for bs, rs in zip(b_samples, r_samples) if bs > 0 and rs > 0]
        if pairs:
            paired_ratios.append(statistics.median(pairs))

        b_pmu = b.get("pmu")
        if r_cyc is not None and pmu_residency_ok(b_pmu) and b_pmu["cycles_u"] > 0:
            cyc_ratios.append(r_cyc / b_pmu["cycles_u"])
        if r_ins is not None and pmu_residency_ok(b_pmu) and b_pmu["instructions_u"] > 0:
            ins_ratios.append(r_ins / b_pmu["instructions_u"])

        if ratio > 1.02:
            wins += 1
        elif ratio < 0.98:
            losses += 1
        else:
            ties += 1

    def r4(v: float | None) -> float | None:
        return round(v, 4) if v is not None else None

    return {
        "n_scored": len(med_ratios),
        "n_parity_failed": skipped_parity,
        "geomean_median": r4(geomean(med_ratios)),
        "geomean_paired_median": r4(geomean(paired_ratios)),
        "geomean_min": r4(geomean(min_ratios)),
        "geomean_cycles_u": r4(geomean(cyc_ratios)),
        "geomean_instructions_u": r4(geomean(ins_ratios)),
        "wins_gt_2pct": wins,
        "ties_within_2pct": ties,
        "losses_gt_2pct": losses,
        "min_ratio": r4(min(med_ratios)) if med_ratios else None,
        "max_ratio": r4(max(med_ratios)) if med_ratios else None,
    }


def render_markdown(doc: dict[str, Any]) -> str:
    m = doc["meta"]
    lines = [
        "# bgrep vs ripgrep Benchmark Report",
        "",
        f"- **Generated (UTC):** `{m['generated_at']}`",
        f"- **Publication tier:** `{m['publication_tier']}`",
        f"- **Host:** `{m['os']} {m['arch']}`, `{m['cpu_model']}`, `{m['vcpus']}` CPUs, kernel `{m['kernel']}`",
        f"- **Config:** `runs={m['runs']}`, `warmup={m['warmup']}`, `stdout=pipe`, `order=rotated-reversed`, `locked={m['locked']}`, `max_load={m['max_load']}`",
        f"- **Ratio convention:** `rival / {m['baseline']}` (`> 1.00x` means `{m['baseline']}` is faster).",
        "",
        "## Binaries",
        "",
        "| Arm | Version | Bytes | `%ymm` | `%zmm` | SHA-256 (12) |",
        "|---|---|---:|---:|---:|---|",
    ]
    for b in doc["binaries"]:
        lines.append(
            f"| `{b['name']}` | {b['version']} | {b['file_bytes']:,} | "
            f"{b['isa_ymm_insns'] if b['isa_ymm_insns'] is not None else 'n/a'} | "
            f"{b['isa_zmm_insns'] if b['isa_zmm_insns'] is not None else 'n/a'} | "
            f"`{b['sha256'][:12]}` |"
        )
    if doc.get("aa_control"):
        aa = doc["aa_control"]
        lines += [
            "",
            "## A/A Noise Control",
            "",
            f"- Arm `{aa['arm']}` on `{aa['case']}` (`{aa['mode']}`): A `{aa['a_median_ms']:.2f} ms` vs B `{aa['b_median_ms']:.2f} ms` (ratio `{aa['ratio']:.4f}x`).",
        ]
    for mode_name, md in doc["modes"].items():
        sp = md.get("steal_probe", {})
        busy_pct = sp.get("busy", {}).get("steal_pct_of_busy") if sp.get("busy") else None
        win_pct = md.get("window_stat", {}).get("steal_pct_of_busy") if md.get("window_stat") else None
        lines += [
            "",
            f"## Mode: `{mode_name}` (flags: `{md['flags']}`)",
            "",
            f"- Parity: `{md['parity_passed']}/{md['parity_total']}` | "
            f"Busy-probe steal: `{busy_pct if busy_pct is not None else 'n/a'}%` | "
            f"Window busy steal: `{win_pct if win_pct is not None else 'n/a'}%`",
            "",
            "| Rival | Subset | N | Geomean (med) | Paired | Min | `cycles:u` | `insns:u` | W/T/L (>2%) |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for rival, subs in md["summary"].items():
            for sub_name, s in subs.items():
                if s["n_scored"] == 0 and s["n_parity_failed"] == 0:
                    continue
                fmt = lambda v: f"{v:.3f}x" if v is not None else "n/a"
                lines.append(
                    f"| `{rival}` | `{sub_name}` | {s['n_scored']} | {fmt(s['geomean_median'])} | "
                    f"{fmt(s['geomean_paired_median'])} | {fmt(s['geomean_min'])} | "
                    f"{fmt(s['geomean_cycles_u'])} | {fmt(s['geomean_instructions_u'])} | "
                    f"{s['wins_gt_2pct']}/{s['ties_within_2pct']}/{s['losses_gt_2pct']} |"
                )
        lines += [
            "",
            "| Case | Concurrency | Parity | " + " | ".join(f"`{a}` med ms (RSS MiB)" for a in doc["arm_order"]) + " |",
            "|---|---|---|" + "---|" * len(doc["arm_order"]),
        ]
        for c in md["cases"]:
            if not c["parity_ok"]:
                cells = ["SKIP (parity)"] * len(doc["arm_order"])
            else:
                cells = [
                    f"{c['arms'][a]['median_ms']:.2f} ({c['arms'][a]['maxrss_mib_median']:.1f})"
                    for a in doc["arm_order"]
                ]
            lines.append(
                f"| `{c['id']}` | `{c['concurrency']}` | {'OK' if c['parity_ok'] else 'FAIL'} | "
                + " | ".join(cells)
                + " |"
            )
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Run fair bgrep vs ripgrep 16.0.0 benchmark suite.")
    ap.add_argument("--spawner", required=True, type=pathlib.Path, help="Path to compiled pmu_spawn binary")
    ap.add_argument("--cases", default=HERE / "cases.json", type=pathlib.Path)
    ap.add_argument("--data-dir", type=pathlib.Path, help="Directory holding linux-6.12/, en.txt, en_100m.txt.gz")
    ap.add_argument("--arm", action="append", required=True, metavar="NAME=PATH", help="Arm name and binary path (first is baseline)")
    ap.add_argument("--modes", default="t1,default", help="Comma-separated modes: t1, default")
    ap.add_argument("--subset", default="all", choices=["all", "core18", "extra"])
    ap.add_argument("--filter", default="", help="Optional substring filter on case id")
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--warmup", type=int, default=2)
    ap.add_argument("--max-load", type=float, default=0.5)
    ap.add_argument("--quiet-timeout", type=float, default=180.0)
    ap.add_argument("--pin-cpu", type=int, default=-1, help="Pin t1 child to this CPU (Linux)")
    ap.add_argument("--drain-cpu", type=int, default=-1, help="Pin pipe drainer to this CPU (Linux)")
    ap.add_argument("--lock", type=pathlib.Path, help="Optional exclusive flock path")
    ap.add_argument("--pmu", action="store_true", help="Collect 1-shot Linux perf_event_open PMU counters per case/arm")
    ap.add_argument("--aa-control", action="store_true", help="Run an A/A noise control on the first case")
    ap.add_argument("--allow-old-rg", action="store_true", help="Allow ripgrep < 16.0.0 (for smoke/debug only)")
    ap.add_argument("--skip-isa", action="store_true", help="Skip objdump %%ymm/%%zmm scan")
    ap.add_argument("--smoke", action="store_true", help="Run on a tiny deterministic synthetic fixture")
    ap.add_argument("--out", required=True, type=pathlib.Path)
    ap.add_argument("--report", type=pathlib.Path)
    args = ap.parse_args()

    if args.runs < 1 or args.warmup < 0:
        raise SystemExit("error: --runs must be >= 1 and --warmup >= 0")
    if not args.spawner.is_file() or not os.access(args.spawner, os.X_OK):
        raise SystemExit(f"error: spawner not executable: {args.spawner}")

    arm_paths: dict[str, pathlib.Path] = {}
    arm_order: list[str] = []
    for spec in args.arm:
        if "=" not in spec:
            raise SystemExit(f"error: --arm expects NAME=PATH, got {spec!r}")
        name, raw = spec.split("=", 1)
        name = name.strip()
        if not name or name in arm_paths:
            raise SystemExit(f"error: invalid or duplicate arm name {name!r}")
        arm_paths[name] = pathlib.Path(raw).resolve()
        arm_order.append(name)
    if len(arm_order) < 2:
        raise SystemExit("error: provide at least 2 --arm entries (baseline first)")
    baseline = arm_order[0]
    rg_arms = [a for a in arm_order[1:] if a.startswith("rg")]

    lock_fh = None
    if args.lock:
        args.lock.parent.mkdir(parents=True, exist_ok=True)
        lock_fh = args.lock.open("w")
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)

    tmp_ctx = tempfile.TemporaryDirectory(prefix="grep-bench-")
    tmp_dir = pathlib.Path(tmp_ctx.name)
    try:
        if args.smoke:
            data_dir = tmp_dir / "corpus"
            corpus_map = make_smoke_corpus(data_dir)
        else:
            if not args.data_dir:
                raise SystemExit("error: --data-dir is required unless --smoke is set")
            data_dir = args.data_dir.resolve()
            corpus_map = {"linux": "linux-6.12", "subs": "en.txt", "subs_gz": "en_100m.txt.gz"}

        cases_doc = json.loads(args.cases.read_text(encoding="utf-8"))
        common_flags: list[str] = cases_doc["common_flags"]
        cases = [
            c for c in cases_doc["cases"]
            if (args.subset == "all" or c["subset"] == args.subset)
            and (not args.filter or args.filter in c["id"])
        ]
        if not cases:
            raise SystemExit("error: no cases matched --subset / --filter")

        for c in cases:
            cp = data_dir / corpus_map[c["corpus"]]
            if not cp.exists():
                raise SystemExit(f"error: missing corpus {cp} for case {c['id']}")

        binaries = [inspect_binary(a, arm_paths[a], args.allow_old_rg or args.smoke, args.skip_isa or args.smoke) for a in arm_order]

        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_dir / "home"),
            "LC_ALL": "C",
            "TZ": "UTC",
            "BGREP_NO_CACHE": "1",
        }
        (tmp_dir / "home").mkdir(exist_ok=True)

        modes_req = [m.strip() for m in args.modes.split(",") if m.strip()]
        mode_defs = {"t1": ["-j1"], "default": []}
        for m in modes_req:
            if m not in mode_defs:
                raise SystemExit(f"error: unknown mode {m!r}")

        modes_out: dict[str, Any] = {}
        all_parity_ok = True
        all_quiet_ok = True
        max_steal_seen = 0.0
        steal_known = False

        for mode_name in modes_req:
            mflags = mode_defs[mode_name]
            pin = args.pin_cpu if (mode_name == "t1" and args.pin_cpu >= 0) else None
            drain = args.drain_cpu if (mode_name == "t1" and args.drain_cpu >= 0 and args.drain_cpu != pin) else None
            quiet = wait_quiet(0.0 if args.smoke else args.max_load, args.quiet_timeout)
            if not quiet["passed"]:
                all_quiet_ok = False
                print(f"warn: [{mode_name}] quiet gate did not pass: load_1m={quiet['final_load_1m']} > {args.max_load}", file=sys.stderr)
            sprobe = probe_steal(pin, 0.0 if args.smoke else 1.0)
            if sprobe.get("busy"):
                steal_known = True
                max_steal_seen = max(max_steal_seen, sprobe["busy"]["steal_pct_of_busy"])

            w0 = read_proc_stat(None)
            case_records: list[dict[str, Any]] = []
            parity_passed = 0

            for idx, case in enumerate(cases, 1):
                cid = case["id"]
                crel = corpus_map[case["corpus"]]
                sort_lines = not (case["parity"] == "exact_t1" and mode_name == "t1")
                concurrency = "matched-1t" if mode_name == "t1" else case["concurrency_default"]

                # 1. Parity pre-gate (stdout written to temp file, hashed, removed).
                parity_info: dict[str, Any] = {}
                parity_ok = True
                ref_digest: dict[str, Any] | None = None
                for a in arm_order:
                    out_f = tmp_dir / f"parity.{a}.out"
                    err_f = tmp_dir / f"parity.{a}.err"
                    argv = build_case_argv(arm_paths[a], common_flags, mflags, case, crel)
                    res = run_spawn(args.spawner, argv, env, data_dir, stdout_file=out_f, stderr_file=err_f)
                    dig = digest_output(out_f, sort_lines)
                    out_f.unlink(missing_ok=True)
                    err_f.unlink(missing_ok=True)
                    entry = {
                        "exit_code": res["exit_code"],
                        "signal": res["signal"],
                        "sha256": dig["sha256"],
                        "bytes": dig["bytes"],
                        "lines": dig["lines"],
                        "sorted": sort_lines,
                    }
                    parity_info[a] = entry
                    if res["signal"] != 0 or res["exit_code"] != case["expect_rc"]:
                        parity_ok = False
                    if ref_digest is None:
                        ref_digest = dig
                    elif dig["sha256"] != ref_digest["sha256"] or dig["lines"] != ref_digest["lines"]:
                        parity_ok = False

                if not parity_ok:
                    all_parity_ok = False
                    print(f"[{mode_name} {idx}/{len(cases)}] {cid}: PARITY FAIL {json.dumps(parity_info)}", file=sys.stderr)
                    case_records.append({
                        "id": cid,
                        "subset": case["subset"],
                        "group": case["group"],
                        "corpus": case["corpus"],
                        "flags": case["flags"],
                        "pattern": case["pattern"],
                        "expect_rc": case["expect_rc"],
                        "concurrency": concurrency,
                        "parity_ok": False,
                        "parity": parity_info,
                        "arms": {},
                    })
                    continue

                parity_passed += 1
                expected_bytes = parity_info[baseline]["bytes"]

                # 2. Warmup + rotated/reversed timed rounds (real pipe drain).
                samples: dict[str, list[dict[str, Any]]] = {a: [] for a in arm_order}
                total_rounds = args.warmup + args.runs
                c_stat0 = read_proc_stat(pin if mode_name == "t1" else None)
                load_before = round(os.getloadavg()[0], 3) if hasattr(os, "getloadavg") else None
                n_arms = len(arm_order)
                for r in range(total_rounds):
                    order = arm_order[r % n_arms:] + arm_order[:r % n_arms]
                    if r % 2 == 1:
                        order.reverse()
                    for a in order:
                        argv = build_case_argv(arm_paths[a], common_flags, mflags, case, crel)
                        res = run_spawn(args.spawner, argv, env, data_dir, pin_cpu=pin, drain_cpu=drain)
                        if res["signal"] != 0 or res["exit_code"] != case["expect_rc"] or res["stdout_bytes"] != expected_bytes:
                            raise RuntimeError(
                                f"{mode_name}/{cid}/{a} round {r}: unexpected rc={res['exit_code']} "
                                f"sig={res['signal']} bytes={res['stdout_bytes']} (expected {expected_bytes})"
                            )
                        if r >= args.warmup:
                            samples[a].append(res)
                c_stat1 = read_proc_stat(pin if mode_name == "t1" else None)
                load_after = round(os.getloadavg()[0], 3) if hasattr(os, "getloadavg") else None
                c_delta = stat_delta(c_stat0, c_stat1)

                # 3. Optional 1-shot untimed PMU counters (separate from wall timing).
                arms_rec: dict[str, Any] = {}
                for a in arm_order:
                    ss = samples[a]
                    walls = [s["wall_ns"] / 1e6 for s in ss]
                    rss_mib = [s["maxrss_kib"] / 1024.0 for s in ss]
                    pmu_rec = None
                    if args.pmu:
                        argv = build_case_argv(arm_paths[a], common_flags, mflags, case, crel)
                        pres = run_spawn(args.spawner, argv, env, data_dir, pin_cpu=pin, drain_cpu=drain, pmu=True)
                        pmu_rec = pres.get("pmu")
                        if pmu_rec is not None:
                            pmu_rec["residency_100pct"] = pmu_residency_ok(pmu_rec)
                    arms_rec[a] = {
                        "wall_ms": [round(w, 3) for w in walls],
                        "median_ms": round(statistics.median(walls), 3),
                        "min_ms": round(min(walls), 3),
                        "max_ms": round(max(walls), 3),
                        "user_ms_median": round(statistics.median(s["user_us"] / 1e3 for s in ss), 3),
                        "sys_ms_median": round(statistics.median(s["sys_us"] / 1e3 for s in ss), 3),
                        "maxrss_mib_median": round(statistics.median(rss_mib), 2),
                        "minflt_median": int(statistics.median(s["minflt"] for s in ss)),
                        "majflt_median": int(statistics.median(s["majflt"] for s in ss)),
                        "stdout_bytes": expected_bytes,
                        "pmu": pmu_rec,
                    }

                b_med = arms_rec[baseline]["median_ms"]
                r_str = " ".join(f"{a}={arms_rec[a]['median_ms']:.1f}ms" for a in arm_order[1:])
                print(f"[{mode_name} {idx}/{len(cases)}] {cid}: {baseline}={b_med:.1f}ms {r_str}", file=sys.stderr)

                case_records.append({
                    "id": cid,
                    "subset": case["subset"],
                    "group": case["group"],
                    "corpus": case["corpus"],
                    "flags": case["flags"],
                    "pattern": case["pattern"],
                    "expect_rc": case["expect_rc"],
                    "concurrency": concurrency,
                    "parity_ok": True,
                    "parity": parity_info,
                    "load_1m": [load_before, load_after],
                    "stat": c_delta,
                    "arms": arms_rec,
                })

            w1 = read_proc_stat(None)
            w_delta = stat_delta(w0, w1)
            if w_delta:
                steal_known = True
                max_steal_seen = max(max_steal_seen, w_delta["steal_pct_of_busy"])

            subsets = {
                "all": case_records,
                "core18": [c for c in case_records if c["subset"] == "core18"],
                "linux10": [c for c in case_records if c["group"] == "linux10"],
                "subs8": [c for c in case_records if c["group"] == "subs8"],
                "extra": [c for c in case_records if c["subset"] == "extra"],
            }
            summary: dict[str, Any] = {}
            for rival in arm_order[1:]:
                summary[rival] = {sn: summarize_subset(sc, baseline, rival) for sn, sc in subsets.items()}
            if len(rg_arms) >= 2:
                summary["rg-best"] = {
                    sn: summarize_subset(sc, baseline, "rg-best", is_best=True, rg_arms=rg_arms)
                    for sn, sc in subsets.items()
                }

            modes_out[mode_name] = {
                "flags": mflags,
                "pin_cpu": pin,
                "drain_cpu": drain,
                "quiet_gate": quiet,
                "steal_probe": sprobe,
                "window_stat": w_delta,
                "parity_passed": parity_passed,
                "parity_total": len(cases),
                "summary": summary,
                "cases": case_records,
            }

        aa_control = None
        if args.aa_control and cases:
            aa_mode = modes_req[0]
            aa_case = cases[0]
            aa_arm = rg_arms[0] if rg_arms else baseline
            aa_pin = args.pin_cpu if (aa_mode == "t1" and args.pin_cpu >= 0) else None
            aa_drain = args.drain_cpu if (aa_mode == "t1" and args.drain_cpu >= 0 and args.drain_cpu != aa_pin) else None
            aa_argv = build_case_argv(arm_paths[aa_arm], common_flags, mode_defs[aa_mode], aa_case, corpus_map[aa_case["corpus"]])
            a_vals: list[float] = []
            b_vals: list[float] = []
            for r in range(args.runs):
                seq = ("A", "B") if r % 2 == 0 else ("B", "A")
                for slot in seq:
                    res = run_spawn(args.spawner, aa_argv, env, data_dir, pin_cpu=aa_pin, drain_cpu=aa_drain)
                    (a_vals if slot == "A" else b_vals).append(res["wall_ns"] / 1e6)
            am = statistics.median(a_vals)
            bm = statistics.median(b_vals)
            aa_control = {
                "arm": aa_arm,
                "case": aa_case["id"],
                "mode": aa_mode,
                "runs": args.runs,
                "a_median_ms": round(am, 3),
                "b_median_ms": round(bm, 3),
                "ratio": round(bm / am, 4) if am > 0 else None,
            }

        publishable = (
            not args.smoke
            and not args.allow_old_rg
            and args.runs >= 10
            and lock_fh is not None
            and 0 < args.max_load <= 0.5
            and all_quiet_ok
            and all_parity_ok
            and steal_known
            and max_steal_seen < 1.0
        )

        doc = {
            "schema": "blood-benchmarks.grep.v1",
            "meta": {
                "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "publication_tier": "publishable" if publishable else "exploratory",
                "smoke": args.smoke,
                "os": platform.system(),
                "arch": platform.machine(),
                "kernel": platform.release(),
                "cpu_model": cpu_model(),
                "vcpus": os.cpu_count() or 1,
                "baseline": baseline,
                "runs": args.runs,
                "warmup": args.warmup,
                "stdout_mode": "pipe",
                "order": "rotated-reversed",
                "locked": lock_fh is not None,
                "max_load": args.max_load,
                "all_quiet_ok": all_quiet_ok,
                "all_parity_ok": all_parity_ok,
                "max_busy_steal_pct": round(max_steal_seen, 3) if steal_known else None,
                "common_flags": common_flags,
                "env": {"BGREP_NO_CACHE": "1", "LC_ALL": "C", "TZ": "UTC"},
            },
            "arm_order": arm_order,
            "binaries": binaries,
            "aa_control": aa_control,
            "modes": modes_out,
        }

        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(render_markdown(doc), encoding="utf-8")
        return 0 if all_parity_ok else 1
    finally:
        tmp_ctx.cleanup()
        if lock_fh is not None:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())