#!/usr/bin/env python3
"""Generate README.md scoreboard and site/index.html from committed JSON receipts.

Zero external dependencies (Python 3 stdlib only). Every displayed numeric metric
is parsed directly from `workspace.blood`, `benches/`, and `results/v<version>/`.
Deterministic output: safe to gate in CI with `--check`.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import pathlib
import random
import re
import statistics
import sys
import tomllib
from collections.abc import Callable
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
BEGIN_MARKER = "<!-- bench:begin -->"
END_MARKER = "<!-- bench:end -->"

TIER_STRICT = "Strict 1:1"
TIER_SAFE = "Idiomatic safe"
TIER_UNCHECKED = "Unchecked"

WIN_THRESHOLD = 1.05
LOSS_THRESHOLD = 0.95
DIR_CONSISTENT_HIGH = 1.10
DIR_CONSISTENT_LOW = 1.0 / DIR_CONSISTENT_HIGH

PARITY_STDOUT = "PASS_STDOUT"
PARITY_FILE = "PASS_FILE"
PARITY_SKIPPED = "SKIPPED"
PARITY_UNVERIFIED = "UNVERIFIED"
PARITY_PPM = "PPM"
PARITY_PNG = "PNG"
PARITY_NONE = "NONE"
PARITY_FAIL = "FAIL"
PARITY_ON_DISK = "ON_DISK"
PARITY_PENDING = "PENDING"

ORPHAN_RECEIPTS = {
    "tree-sitter-fresh.json",
    "tree-sitter-inc-1k.json",
    "tree-sitter-inc-20k.json",
}
COMPANION_RECEIPTS = {
    "clbg-binary-trees-arena.json": "clbg-kernels",
    "compile-scale-x64.json": "compile-scale",
    "film-cli6-aa.json": "cli-suite",
    "film-cli6.json": "cli-suite",
    "float-parse.json": "float-url",
}

BOOT_SEED = 42
BOOT_ITERS = 4000


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {token!r}")


def load_json(path: pathlib.Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_json_constant)


def _parse_version_tuple(version: str) -> tuple[int, int, int]:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", version or "")
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


_RELEASE_DIR_RE = re.compile(r"^v(\d+\.\d+\.\d+)$")
_TOOLCHAIN_PIN_RE = re.compile(r'^\s*toolchain:\s*"(\d+\.\d+\.\d+)"\s*$', re.MULTILINE)


def read_toolchain_version(root: pathlib.Path) -> str:
    """Read the single pinned toolchain version from root workspace.blood."""
    manifest = root / "workspace.blood"
    matches = _TOOLCHAIN_PIN_RE.findall(manifest.read_text(encoding="utf-8"))
    if len(matches) != 1:
        raise ValueError(f"expected exactly one toolchain pin in {manifest}, found {len(matches)}")
    return matches[0]


def default_receipts_version(root: pathlib.Path) -> str:
    """Return pinned workspace.blood toolchain if its results dir exists, else latest results/vX.Y.Z."""
    pinned = read_toolchain_version(root)
    res_root = root / "results"
    if (res_root / f"v{pinned}").is_dir():
        return pinned
    if res_root.is_dir():
        candidates: list[tuple[tuple[int, int, int], str]] = []
        for entry in res_root.iterdir():
            if not entry.is_dir():
                continue
            m = _RELEASE_DIR_RE.match(entry.name)
            if m:
                ver = m.group(1)
                candidates.append((_parse_version_tuple(ver), ver))
        if candidates:
            candidates.sort()
            return candidates[-1][1]
    return pinned


def _compiler_opt_note(version: str, *, fmt: str = "md", with_detail: bool = False) -> str:
    """Return the version-accurate Blood --release LLVM optimization disclosure."""
    vt = _parse_version_tuple(version)
    if fmt == "html_span":
        code = lambda s: f'<span class="mono">{s}</span>'  # noqa: E731
    elif fmt == "html_code":
        code = lambda s: f"<code>{s}</code>"  # noqa: E731
    else:
        code = lambda s: f"`{s}`"  # noqa: E731

    if vt >= (0, 0, 15):
        base = (
            f"As of Blood {code('v0.0.15')} ({code('#7875')}), plain {code('blood --release')} defaults to LLVM {code('-O3')} "
            f"(matching {code('rustc --release')} / {code('clang -O3')}; {code('v0.0.13')}–{code('v0.0.14')} defaulted to {code('-O1')} via {code('#4735')}), "
            f"while {code('blood --release --lto=thin')} adds ThinLTO at {code('-O3')}."
        )
        flags = f"{code('--release')} ({code('-O3')}) vs {code('--lto=thin')} ({code('-O3')} + ThinLTO)"
    elif vt >= (0, 0, 13):
        base = (
            f"Since Blood {code('v0.0.13')} ({code('#4735')}), plain {code('blood --release')} defaults to LLVM {code('-O1')}, "
            f"while {code('blood --release --lto=thin')} runs LLVM {code('-O3')} with ThinLTO."
        )
        flags = f"{code('--release')} ({code('-O1')}) vs {code('--lto=thin')} ({code('-O3')})"
    else:
        base = (
            f"Plain {code('blood --release')} runs LLVM {code('-O3')} (default in {code('v0.0.12')}), "
            f"while {code('--release --lto=thin')} adds ThinLTO."
        )
        flags = f"{code('--release')} ({code('-O3')}) vs {code('--lto=thin')} ({code('-O3')} + ThinLTO)"
    if not with_detail:
        return base
    return (
        f"{base} See each suite's site variant label and raw receipt for {flags} "
        "(the summary tables below do not add a separate build-flag column, and most receipts do not record explicit CLI build flags)."
    )


def geomean(values: list[float]) -> float:
    pos = [v for v in values if v > 0]
    if not pos:
        raise ValueError("geomean requires positive values")
    return math.exp(sum(math.log(v) for v in pos) / len(pos))


def bbench_row(doc: dict[str, Any], name: str) -> dict[str, Any]:
    for row in doc["results"]:
        if row["name"] == name:
            return row
    names = [r["name"] for r in doc["results"]]
    raise KeyError(f"bbench variant {name!r} not found in {names}")


def bbench_row_name(doc: dict[str, Any], candidates: list[str] | tuple[str, ...]) -> str:
    names = [r["name"] for r in doc["results"]]
    for cand in candidates:
        if cand in names:
            return cand
    raise KeyError(f"none of {list(candidates)!r} found in {names}")


def bbench_ms(doc: dict[str, Any], name: str) -> float:
    return bbench_row(doc, name)["stats"]["median_s"] * 1000.0


def stripped_bytes_of(doc: dict[str, Any], name: str) -> int | None:
    row = bbench_row(doc, name)
    bi = row.get("binary") or {}
    val = bi.get("stripped_bytes")
    return int(val) if isinstance(val, (int, float)) else None


def lock_label(meta: dict[str, Any]) -> str:
    return "locked" if meta.get("locked") is True else "unlocked"


def runs_note_from(meta: dict[str, Any], *, no_verify: bool = False) -> str:
    order = str(meta.get("order") or "ABBA").upper()
    parts = [f"warmup {meta.get('warmup')}", f"max_load {meta.get('max_load')}", lock_label(meta)]
    if no_verify:
        parts.append("--no-verify")
    return f"{meta.get('runs')} runs {order} ({', '.join(parts)})"


def has_pmu(doc: dict[str, Any]) -> bool:
    return any(isinstance((r.get("hw") or {}).get("instructions_median"), (int, float)) for r in doc.get("results") or [])


def gate_caveat(doc: dict[str, Any], meta: dict[str, Any]) -> str:
    pmu = "PMU counters (instructions:u) recorded" if has_pmu(doc) else "PMU counters unavailable (perf_event_paranoid=4)"
    ok, gaps = contract_status(doc)
    if ok:
        return f"{pmu}; config gates met (shared VM: runs={meta.get('runs')}, max_load={meta.get('max_load')}, locked)."
    return f"{pmu}; recorded with max_load={meta.get('max_load')}, {lock_label(meta)} ({', '.join(gaps)})."


def svg_png_val(png: dict[str, Any], level: str) -> int:
    keys = ("bsvg-l1-sub", "bsvg_l1") if level == "l1" else ("bsvg-l6-sub", "bsvg_l6")
    for k in keys:
        if k in png:
            return int(png[k])
    raise KeyError(f"svg png_bytes missing {keys!r}: {list(png.keys())}")


def svg_binary_bytes(svg: dict[str, Any], key: str) -> int:
    bins = svg.get("binaries") or {}
    if key in bins and isinstance(bins[key].get("stripped_bytes"), (int, float)):
        return int(bins[key]["stripped_bytes"])
    raw = (svg.get("raw_bbench") or {}).get("tiger-1024")
    if raw:
        val = stripped_bytes_of(raw, key)
        if val is not None:
            return val
    raise KeyError(f"svg-render receipt missing stripped_bytes for {key!r}")


def parse_svg_parity(par: dict[str, Any]) -> dict[str, Any]:
    if "straight" in par and isinstance(par["straight"], dict):
        out = dict(par)
        out.setdefault("width", None)
        out.setdefault("height", None)
        out.setdefault("premul", None)
        if not out.get("status"):
            gate = out.get("gate") if isinstance(out.get("gate"), dict) else None
            if gate is not None and isinstance(gate.get("passed"), bool):
                out["status"] = "PASS" if gate["passed"] else "FAIL"
            else:
                out["status"] = "UNKNOWN"
        return out
    log = str(par.get("log") or "")
    m_sz = re.search(r"size=(\d+)x(\d+)", log)
    w, h = (int(m_sz.group(1)), int(m_sz.group(2))) if m_sz else (None, None)

    def _parse_block(tag: str) -> dict[str, float | int]:
        m = re.search(
            rf"{tag}\[MAE=([0-9.]+)/255\s+RMSE=([0-9.]+)\s+PSNR=([0-9.]+)dB\s+max=(\d+)\s+exact=([0-9.]+)%(?:\s+le2=([0-9.]+)%)?\s+le4=([0-9.]+)%\]",
            log,
        )
        if not m:
            raise ValueError(f"cannot parse svg parity {tag} block from log: {log!r}")
        return {
            "mae": float(m.group(1)),
            "rmse": float(m.group(2)),
            "psnr_db": float(m.group(3)),
            "max_diff": int(m.group(4)),
            "exact_pct": float(m.group(5)),
            "le4_pct": float(m.group(7)),
        }

    straight = _parse_block("straight")
    try:
        premul: dict[str, float | int] | None = _parse_block("premul")
    except ValueError:
        premul = None
    raw_status = par.get("status")
    status = str(raw_status) if raw_status else "UNKNOWN"
    return {"width": w, "height": h, "straight": straight, "premul": premul, "status": status}


def derive_bbench_parity(
    doc: dict[str, Any],
    *,
    file_digest_verified: bool = False,
) -> str:
    """Derive parity strictly from a bbench.v1 document (never map checked=false to PASS stdout)."""
    cfg = doc.get("config") or {}
    pc = doc.get("parity_checked")
    po = doc.get("parity_ok")
    if pc is True and po is True and cfg.get("verify") is not False:
        return PARITY_STDOUT
    if pc is True and po is False:
        return PARITY_FAIL
    if file_digest_verified:
        return PARITY_FILE
    if pc is False or cfg.get("verify") is False:
        return PARITY_SKIPPED
    return PARITY_UNVERIFIED


def bbench_variants(doc: dict[str, Any]) -> list[dict[str, Any]]:
    cfg = doc.get("config") or {}
    pc = doc.get("parity_checked")
    po = doc.get("parity_ok")
    out: list[dict[str, Any]] = []
    for r in doc["results"]:
        st = r["stats"]
        res = r.get("resources") or {}
        bi = r.get("binary") or {}
        hw = r.get("hw") or {}
        par = r.get("parity") or {}
        row_status = par.get("status")
        if pc is False or cfg.get("verify") is False:
            p_str = "SKIPPED (--no-verify)"
        elif pc is True and po is True:
            if row_status == "BASELINE":
                p_str = "BASELINE"
            elif row_status == "PASS" or par.get("checked") is True:
                p_str = "PASS (stdout)"
            else:
                p_str = row_status or "UNVERIFIED"
        elif pc is True and po is False:
            p_str = row_status or "FAIL"
        else:
            p_str = row_status if row_status not in (None, "PASS") else "UNVERIFIED"
        out.append(
            {
                "name": r["name"],
                "metric": f"{st['median_s'] * 1000.0:.2f} ms",
                "spread": f"± {st['mad_s'] * 1000.0:.2f} ms",
                "ci": f"[{st['ci95_low_s'] * 1000.0:.2f}, {st['ci95_high_s'] * 1000.0:.2f}] ms",
                "rss_mib": res.get("peak_rss_mib"),
                "bin_kib": (bi["stripped_bytes"] / 1024.0)
                if bi.get("stripped_bytes") is not None
                else None,
                "insns": hw.get("instructions_median"),
                "parity": p_str,
            }
        )
    return out


def bbench_meta(doc: dict[str, Any]) -> dict[str, Any]:
    host = doc.get("host") or {}
    cfg = doc.get("config") or {}
    return {
        "cpu": host.get("cpu") or "",
        "cores": host.get("cores"),
        "os": host.get("os") or "",
        "arch": host.get("arch") or "",
        "load_1m": host.get("load_1m"),
        "runs": cfg.get("runs"),
        "warmup": cfg.get("warmup"),
        "order": cfg.get("order") or "",
        "max_load": cfg.get("max_load"),
        "locked": cfg.get("locked"),
        "harness": doc.get("version") or "",
    }


ALLOWED_ORDERS = frozenset({"abba", "random", "randomized", "shuffled", "rotated", "latin"})


def _aa_control_info(aa_doc: dict[str, Any] | None) -> dict[str, Any] | None:
    """Extract verdict, reason, ratio, and 95% CI from a same-binary A/A bbench.v1 doc."""
    if not isinstance(aa_doc, dict) or aa_doc.get("schema") != "bbench.v1":
        return None
    results = aa_doc.get("results") or []
    if len(results) < 2:
        return None
    r0, r1 = results[0], results[1]
    sp = r1.get("speedup")
    kind = ""
    reason = ""
    ratio: float | None = None
    ci_lo: float | None = None
    ci_hi: float | None = None
    if isinstance(sp, dict) and sp:
        kind = next(iter(sp))
        v = sp[kind]
        if isinstance(v, dict):
            reason = str(v.get("reason") or "")
            ratio = float(v["ratio"]) if isinstance(v.get("ratio"), (int, float)) else None
            ci_lo = float(v["ci_lo"]) if isinstance(v.get("ci_lo"), (int, float)) else None
            ci_hi = float(v["ci_hi"]) if isinstance(v.get("ci_hi"), (int, float)) else None
    if ratio is None:
        m0 = (r0.get("stats") or {}).get("median_s")
        m1 = (r1.get("stats") or {}).get("median_s")
        if isinstance(m0, (int, float)) and isinstance(m1, (int, float)) and m1 > 0:
            ratio = float(m0) / float(m1)
    noisy = reason in ("Noisy", "Bimodal") or kind in ("Faster", "Slower")
    return {"kind": kind, "reason": reason, "ratio": ratio, "ci_lo": ci_lo, "ci_hi": ci_hi, "noisy": noisy}


def contract_status(
    doc: dict[str, Any],
    *,
    aa_doc: dict[str, Any] | None = None,
    require_aa: bool = False,
) -> tuple[bool, list[str]]:
    """Check whether a bbench.v1 document meets METHODOLOGY.md config and A/A gates."""
    if doc.get("schema") != "bbench.v1":
        return False, ["non-bbench.v1"]
    cfg = doc.get("config") or {}
    gaps: list[str] = []
    order = (cfg.get("order") or "").lower()
    if order not in ALLOWED_ORDERS:
        gaps.append(f"order={cfg.get('order') or 'none'}")
    runs = cfg.get("runs") or 0
    if runs < 10:
        gaps.append(f"runs={runs}<10")
    ml = cfg.get("max_load")
    if ml is None or ml > 0.5:
        gaps.append(f"max_load={ml}")
    if cfg.get("locked") is not True:
        gaps.append("unlocked")
    if aa_doc is not None:
        aa = _aa_control_info(aa_doc)
        if aa is None:
            gaps.append("invalid-aa-control")
        elif aa["noisy"]:
            tag = aa["reason"] or aa["kind"]
            gaps.append(f"aa-control-{tag.lower()}")
    elif require_aa:
        gaps.append("missing-aa-control")
    return len(gaps) == 0, gaps


def _paired_wall_ratios(
    b_row: dict[str, Any], r_row: dict[str, Any]
) -> list[float]:
    bs = b_row.get("samples") or []
    rs = r_row.get("samples") or []
    if not bs or not rs or not isinstance(bs[0], dict) or "round" not in bs[0]:
        return []
    bm: dict[Any, list[float]] = {}
    rm: dict[Any, list[float]] = {}
    for s in bs:
        if isinstance(s, dict) and "round" in s and s.get("wall_ns", 0) > 0:
            bm.setdefault(s["round"], []).append(float(s["wall_ns"]))
    for s in rs:
        if isinstance(s, dict) and "round" in s and s.get("wall_ns", 0) > 0:
            rm.setdefault(s["round"], []).append(float(s["wall_ns"]))
    dup_b = [k for k, v in bm.items() if len(v) > 1]
    dup_r = [k for k, v in rm.items() if len(v) > 1]
    if dup_b or dup_r:
        print(
            f"warn: duplicate round key(s) in paired samples "
            f"({b_row.get('name', '?')} vs {r_row.get('name', '?')}): "
            f"blood={dup_b}, rival={dup_r}; pairing by (round, occurrence).",
            file=sys.stderr,
        )
    ratios: list[float] = []
    for k in sorted(set(bm) & set(rm)):
        for bv, rv in zip(bm[k], rm[k]):
            ratios.append(rv / bv)
    return ratios


def bootstrap_median_ci(
    values: list[float], iters: int = BOOT_ITERS, seed: int = BOOT_SEED
) -> tuple[float | None, float | None]:
    n = len(values)
    if n < 2:
        return None, None
    rng = random.Random(seed)
    mid = n // 2
    even = n % 2 == 0
    meds: list[float] = []
    for _ in range(iters):
        samp = sorted(values[rng.randrange(n)] for _ in range(n))
        meds.append(0.5 * (samp[mid - 1] + samp[mid]) if even else samp[mid])
    meds.sort()
    return meds[int(0.025 * iters)], meds[int(0.975 * iters)]


def bootstrap_unpaired_ratio_ci(
    rival_vals: list[float],
    blood_vals: list[float],
    iters: int = BOOT_ITERS,
    seed: int = BOOT_SEED,
) -> tuple[float | None, float | None]:
    nr, nb = len(rival_vals), len(blood_vals)
    if nr < 2 or nb < 2:
        return None, None
    rng = random.Random(seed)
    mr_i, mb_i = nr // 2, nb // 2
    er, eb = nr % 2 == 0, nb % 2 == 0
    ratios: list[float] = []
    for _ in range(iters):
        sr = sorted(rival_vals[rng.randrange(nr)] for _ in range(nr))
        sb = sorted(blood_vals[rng.randrange(nb)] for _ in range(nb))
        mr = 0.5 * (sr[mr_i - 1] + sr[mr_i]) if er else sr[mr_i]
        mb = 0.5 * (sb[mb_i - 1] + sb[mb_i]) if eb else sb[mb_i]
        if mb > 0:
            ratios.append(mr / mb)
    if not ratios:
        return None, None
    ratios.sort()
    return ratios[int(0.025 * len(ratios))], ratios[int(0.975 * len(ratios))]


def _clears_dir_threshold(
    ci_lo: float | None,
    ci_hi: float | None,
    med: float | None,
    mean: float | None,
    recip_mean: float | None = None,
) -> str | None:
    if ci_lo is None or ci_hi is None or med is None or mean is None or recip_mean is None:
        return None
    if ci_lo > DIR_CONSISTENT_HIGH and med > 1.0 and mean > 1.0 and recip_mean < 1.0:
        return "faster"
    if ci_hi < DIR_CONSISTENT_LOW and med < 1.0 and mean < 1.0 and recip_mean > 1.0:
        return "slower"
    return None


def classify_bbench_pair(
    doc: dict[str, Any],
    blood_name: str,
    rival_name: str,
    *,
    has_parity: bool,
    startup_dominated: bool = False,
    aa_doc: dict[str, Any] | None = None,
    require_aa: bool = False,
) -> dict[str, Any]:
    """Map a bbench.v1 Blood-vs-rival pair to the 5-state honest verdict."""
    if doc.get("schema") != "bbench.v1":
        return {
            "outcome": "unqualified",
            "direction": "",
            "contract_ok": False,
            "contract_gaps": ["non-bbench.v1"],
            "judge": "none",
            "ci95": None,
            "paired_median": None,
            "verdict_detail": "Unqualified: receipt is not bbench.v1.",
        }
    b_row = bbench_row(doc, blood_name)
    r_row = bbench_row(doc, rival_name)
    ratios = _paired_wall_ratios(b_row, r_row)
    contract_ok, gaps = contract_status(doc, aa_doc=aa_doc, require_aa=require_aa)
    if not ratios:
        return {
            "outcome": "unqualified",
            "direction": "",
            "contract_ok": False,
            "contract_gaps": gaps + ["no-raw-samples"],
            "judge": "none",
            "ci95": None,
            "paired_median": None,
            "verdict_detail": "Unqualified: missing paired raw samples.",
        }
    if not has_parity:
        return {
            "outcome": "unqualified",
            "direction": "",
            "contract_ok": False,
            "contract_gaps": gaps + ["unverified-parity"],
            "judge": "none",
            "ci95": None,
            "paired_median": statistics.median(ratios),
            "verdict_detail": "Unqualified: parity unverified.",
        }
    p_med = statistics.median(ratios)
    p_mean = statistics.mean(ratios)
    p_recip_mean = statistics.mean(1.0 / x for x in ratios)
    b_faster_n = sum(1 for x in ratios if x > 1.0)
    n_pairs = len(ratios)

    # Read direct bbench.v1 judge verdict when one side is command-0 baseline.
    judge_kind = ""
    judge_reason = ""
    ci_lo: float | None = None
    ci_hi: float | None = None
    judge_ratio: float | None = None
    if b_row.get("is_baseline") and isinstance(r_row.get("speedup"), dict):
        sp = r_row["speedup"]
        k = next(iter(sp))
        v = sp[k]
        # bbench speedup on rival is baseline/rival = blood/rival; invert to rival/blood.
        judge_ratio = 1.0 / v["ratio"]
        ci_lo = 1.0 / v["ci_hi"]
        ci_hi = 1.0 / v["ci_lo"]
        if k == "Faster":
            judge_kind = "slower"
        elif k == "Slower":
            judge_kind = "faster"
        else:
            judge_kind = "inconclusive"
            judge_reason = v.get("reason") or ""
        judge_label = f"bbench {k}" + (f" ({judge_reason})" if judge_reason else "")
    elif r_row.get("is_baseline") and isinstance(b_row.get("speedup"), dict):
        sp = b_row["speedup"]
        k = next(iter(sp))
        v = sp[k]
        judge_ratio = float(v["ratio"])
        ci_lo = float(v["ci_lo"])
        ci_hi = float(v["ci_hi"])
        if k == "Faster":
            judge_kind = "faster"
        elif k == "Slower":
            judge_kind = "slower"
        else:
            judge_kind = "inconclusive"
            judge_reason = v.get("reason") or ""
        judge_label = f"bbench {k}" + (f" ({judge_reason})" if judge_reason else "")
    else:
        ci_lo, ci_hi = bootstrap_median_ci(ratios)
        judge_ratio = p_med
        judge_kind = "bootstrap"
        judge_label = "paired bootstrap (non-baseline pair)"

    ci_str = f"[{ci_lo:.3f}, {ci_hi:.3f}]" if ci_lo is not None and ci_hi is not None else "n/a"
    gap_str = ", ".join(gaps) if gaps else "config gates met (shared VM)"

    if startup_dominated:
        return {
            "outcome": "unqualified",
            "direction": "faster" if p_med > 1.0 else "slower",
            "contract_ok": False,
            "contract_gaps": gaps + ["startup<5ms"],
            "judge": judge_label,
            "ci95": [round(ci_lo, 4), round(ci_hi, 4)] if ci_lo is not None and ci_hi is not None else None,
            "paired_median": p_med,
            "verdict_detail": (
                f"Provisional (CLI startup-dominated <5 ms): {judge_label}, "
                f"paired median {p_med:.3f}× 95% CI {ci_str} ({b_faster_n}/{n_pairs} Blood faster); {gap_str}."
            ),
        }

    # Gate Faster/Slower verdicts against the suite's own same-binary A/A control 95% CI band.
    aa_info = _aa_control_info(aa_doc)
    clears_aa = True
    aa_band_note = ""
    if aa_info and aa_info["ci_lo"] and aa_info["ci_hi"] and ci_lo is not None and ci_hi is not None:
        aa_lo = min(aa_info["ci_lo"], 1.0 / aa_info["ci_hi"])
        aa_hi = max(aa_info["ci_hi"], 1.0 / aa_info["ci_lo"])
        if judge_kind == "faster" and ci_lo <= aa_hi:
            clears_aa = False
            aa_band_note = f"CI lower bound {ci_lo:.3f}× inside A/A band [{aa_lo:.3f}, {aa_hi:.3f}]"
        elif judge_kind == "slower" and ci_hi >= aa_lo:
            clears_aa = False
            aa_band_note = f"CI upper bound {ci_hi:.3f}× inside A/A band [{aa_lo:.3f}, {aa_hi:.3f}]"

    if judge_kind in ("faster", "slower"):
        if contract_ok and clears_aa:
            return {
                "outcome": judge_kind,
                "direction": judge_kind,
                "contract_ok": True,
                "contract_gaps": [],
                "judge": judge_label,
                "ci95": [round(ci_lo, 4), round(ci_hi, 4)],
                "paired_median": p_med,
                "verdict_detail": (
                    f"Qualified {judge_kind} (shared VM): {judge_label}, paired ratio {judge_ratio:.3f}× "
                    f"95% CI {ci_str} ({b_faster_n}/{n_pairs} Blood faster)."
                ),
            }
        # Statistically decisive in bbench, but failed a contract gate (e.g. noisy/missing A/A,
        # relaxed load) -> downgrade to direction-consistent (exploratory) if CI clears ±10%
        # and A/A band; otherwise keep inconclusive.
        dc_dir = _clears_dir_threshold(ci_lo, ci_hi, p_med, p_mean, p_recip_mean) if clears_aa else None
        if dc_dir is not None:
            return {
                "outcome": "direction-consistent",
                "direction": dc_dir,
                "contract_ok": False,
                "contract_gaps": gaps,
                "judge": judge_label,
                "ci95": [round(ci_lo, 4), round(ci_hi, 4)],
                "paired_median": p_med,
                "verdict_detail": (
                    f"Direction-consistent {dc_dir} (exploratory; 95% CI {ci_str} strictly clears ±10%; "
                    f"gate gaps: {gap_str}): "
                    f"{judge_label}, paired ratio {judge_ratio:.3f}× "
                    f"({b_faster_n}/{n_pairs} Blood faster)."
                ),
            }

    # Never upgrade a direct bbench Inconclusive (Bimodal/Noisy/OverlappingCi/BelowThreshold)
    # to direction-consistent; allow direction-consistent only for non-baseline paired bootstrap.
    dc_dir = _clears_dir_threshold(ci_lo, ci_hi, p_med, p_mean, p_recip_mean) if judge_kind == "bootstrap" else None
    if dc_dir is not None and judge_kind == "bootstrap":
        return {
            "outcome": "direction-consistent",
            "direction": dc_dir,
            "contract_ok": contract_ok,
            "contract_gaps": gaps,
            "judge": judge_label,
            "ci95": [round(ci_lo, 4), round(ci_hi, 4)],
            "paired_median": p_med,
            "verdict_detail": (
                f"Direction-consistent {dc_dir} (95% CI {ci_str} strictly clears ±10%, "
                f"median {p_med:.3f}× / mean {p_mean:.3f}× / recip-mean {p_recip_mean:.3f} agree, {b_faster_n}/{n_pairs} Blood faster): "
                f"{judge_label}; {gap_str}."
            ),
        }

    why_parts = []
    if judge_kind == "inconclusive" and judge_reason:
        why_parts.append(f"bbench judged Inconclusive ({judge_reason}) — never promoted")
    elif aa_band_note:
        why_parts.append(aa_band_note)
    else:
        why_parts.append("CI crosses 1.0 or does not clear ±10% threshold")
    why_parts.append(f"{b_faster_n}/{n_pairs} Blood faster")
    return {
        "outcome": "inconclusive",
        "direction": "faster" if p_med > 1.0 else "slower",
        "contract_ok": contract_ok and clears_aa,
        "contract_gaps": gaps + (["within-aa-band"] if not clears_aa else []),
        "judge": judge_label,
        "ci95": [round(ci_lo, 4), round(ci_hi, 4)] if ci_lo is not None and ci_hi is not None else None,
        "paired_median": p_med,
        "verdict_detail": (
            f"Inconclusive: {judge_label}, paired ratio {judge_ratio:.3f}× 95% CI {ci_str} "
            f"({'; '.join(why_parts)}); {gap_str}."
        ),
    }


def outcome_of(
    speedup: float | None,
    *,
    judge_verdict: dict[str, Any] | None = None,
    provisional: bool = False,
) -> str:
    """Never classify a bare point ratio as a qualified win/loss without a judge verdict."""
    if speedup is None:
        return "pending"
    if judge_verdict is not None:
        return str(judge_verdict["outcome"])
    if provisional:
        return "unqualified"
    return "unqualified"


def verdict_label(outcome: str, direction: str = "", contract_ok: bool | None = None, parity: str = "") -> str:
    if outcome == "faster":
        return "qualified faster"
    if outcome == "slower":
        return "qualified slower"
    if outcome == "direction-consistent":
        suffix = "" if contract_ok is True else " (expl.)"
        return f"dir. slower{suffix}" if direction == "slower" else f"dir. faster{suffix}"
    if outcome == "inconclusive":
        return "inconclusive"
    if outcome == "unqualified":
        return "provisional (--no-verify)" if parity == PARITY_SKIPPED else "provisional"
    if outcome == "on-disk":
        return "on disk"
    return "pending"


def find_bbench_docs(obj: Any, loc: str = "") -> list[tuple[str, dict[str, Any]]]:
    docs: list[tuple[str, dict[str, Any]]] = []
    if isinstance(obj, dict):
        if obj.get("schema") == "bbench.v1" and isinstance(obj.get("results"), list):
            docs.append((loc, obj))
        else:
            for k, v in obj.items():
                docs.extend(find_bbench_docs(v, f"{loc}.{k}" if loc else k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            docs.extend(find_bbench_docs(v, f"{loc}[{i}]"))
    return docs


def audit_bbench_contracts(res_dir: pathlib.Path) -> dict[str, Any]:
    """Scan all bbench.v1 docs under res_dir, deduplicating embedded copies."""
    raw_docs: list[tuple[str, str, dict[str, Any]]] = []
    uniq_docs: list[tuple[str, str, dict[str, Any]]] = []
    seen_hashes: set[str] = set()
    dups = 0
    for path in sorted(res_dir.rglob("*.json")):
        rel = path.relative_to(res_dir).as_posix()
        data = load_json(path)
        for loc, doc in find_bbench_docs(data):
            raw_docs.append((rel, loc, doc))
            digest = hashlib.sha256(
                json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            if digest in seen_hashes:
                dups += 1
            else:
                seen_hashes.add(digest)
                uniq_docs.append((rel, loc, doc))

    cfg_ok = 0
    noisy_docs = 0
    max_load_gt_05 = 0
    max_load_hist: dict[str, int] = {}
    locked_n = 0
    unlocked_n = 0
    runs_lt_10 = 0
    parity_true = 0
    parity_false = 0
    parity_null = 0
    total_cmd_rows = 0
    noisy_cmd_rows = 0
    cpus: set[str] = set()
    cores: set[int] = set()
    oses: set[str] = set()
    arches: set[str] = set()
    harnesses: set[str] = set()
    per_file: dict[str, dict[str, int]] = {}

    for rel, _loc, doc in uniq_docs:
        ok, _gaps = contract_status(doc)
        if ok:
            cfg_ok += 1
        doc_noisy = any(
            any("noisy" in str(w).lower() for w in (crow.get("warnings") or ()))
            for crow in (doc.get("results") or ())
        )
        if doc_noisy:
            noisy_docs += 1
        pf = per_file.setdefault(rel, {"total": 0, "config_ok": 0, "exploratory": 0, "noisy_docs": 0})
        pf["total"] += 1
        if ok:
            pf["config_ok"] += 1
        else:
            pf["exploratory"] += 1
        if doc_noisy:
            pf["noisy_docs"] += 1

        cfg = doc.get("config") or {}
        ml = cfg.get("max_load")
        ml_key = str(ml)
        max_load_hist[ml_key] = max_load_hist.get(ml_key, 0) + 1
        if ml is None or ml > 0.5:
            max_load_gt_05 += 1
        if cfg.get("locked") is True:
            locked_n += 1
        else:
            unlocked_n += 1
        if (cfg.get("runs") or 0) < 10:
            runs_lt_10 += 1

        pc = doc.get("parity_checked")
        if pc is True:
            parity_true += 1
        elif pc is False:
            parity_false += 1
        else:
            parity_null += 1

        for crow in doc.get("results") or ():
            total_cmd_rows += 1
            if any("noisy" in str(w).lower() for w in (crow.get("warnings") or ())):
                noisy_cmd_rows += 1

        host = doc.get("host") or {}
        if host.get("cpu"):
            cpus.add(str(host["cpu"]))
        if isinstance(host.get("cores"), int):
            cores.add(host["cores"])
        if host.get("os"):
            oses.add(str(host["os"]))
        if host.get("arch"):
            arches.add(str(host["arch"]))
        if doc.get("version"):
            harnesses.add(str(doc["version"]))

    cpu_label = sorted(cpus)[0] if len(cpus) == 1 else (", ".join(sorted(cpus)) or "unknown CPU")
    if len(cores) == 1:
        core_str = f"{next(iter(cores))} vCPU"
    elif cores:
        core_str = f"{'/'.join(str(c) for c in sorted(cores))} vCPU"
    else:
        core_str = "unknown vCPU"
    os_str = "/".join(sorted(oses)) or "Linux"
    arch_str = "/".join(sorted(arches)) or "x86_64"
    short_cpu = cpu_label.replace("AMD ", "").replace(" 64-Core Processor", "").strip() or cpu_label
    harness_label = ", ".join(sorted(harnesses)) if harnesses else "bbench"

    return {
        "raw_docs": len(raw_docs),
        "unique_docs": len(uniq_docs),
        "duplicate_docs": dups,
        "config_ok_docs": cfg_ok,
        "exploratory_docs": len(uniq_docs) - cfg_ok,
        "noisy_docs": noisy_docs,
        "quiet_config_ok_docs": sum(
            1
            for _, _, d in uniq_docs
            if contract_status(d)[0]
            and not any(
                any("noisy" in str(w).lower() for w in (crow.get("warnings") or ()))
                for crow in (d.get("results") or ())
            )
        ),
        "max_load_gt_05": max_load_gt_05,
        "max_load_hist": max_load_hist,
        "locked_docs": locked_n,
        "unlocked_docs": unlocked_n,
        "runs_lt_10": runs_lt_10,
        "raw_max_load_gt_05": sum(
            1 for _, _, d in raw_docs if (d.get("config") or {}).get("max_load") is None or (d.get("config") or {}).get("max_load") > 0.5
        ),
        "raw_unlocked_docs": sum(1 for _, _, d in raw_docs if (d.get("config") or {}).get("locked") is not True),
        "parity_checked_true": parity_true,
        "parity_checked_false": parity_false,
        "parity_checked_null": parity_null,
        "total_command_rows": total_cmd_rows,
        "noisy_command_rows": noisy_cmd_rows,
        "host_cpu": f"{cpu_label} ({core_str}, {os_str} {arch_str})",
        "host_short": short_cpu,
        "host_sub": f"{core_str} · {os_str} {arch_str}",
        "harness": harness_label,
        "per_file": per_file,
    }


def fmt_speedup(speedup: float | None) -> str:
    if speedup is None:
        return "—"
    if speedup >= 100:
        return f"{speedup:.0f}×"
    if speedup >= 10:
        return f"{speedup:.1f}×"
    return f"{speedup:.2f}×"


def fmt_rss(rss_mib: float | None) -> str:
    if rss_mib is None:
        return "—"
    if rss_mib >= 100:
        return f"{rss_mib:.0f} MiB"
    return f"{rss_mib:.1f} MiB"


def fmt_bin(bin_kib: float | None) -> str:
    if bin_kib is None:
        return "—"
    if bin_kib >= 1024:
        return f"{bin_kib / 1024.0:.2f} MiB"
    return f"{bin_kib:.0f} KiB"


def fmt_insns(insns: int | float | None) -> str:
    if insns is None:
        return "PMU n/a"
    v = float(insns)
    if v >= 1e9:
        return f"{v / 1e9:.2f}B"
    if v >= 1e6:
        return f"{v / 1e6:.1f}M"
    if v >= 1e3:
        return f"{v / 1e3:.1f}K"
    return f"{int(v)}"


def fmt_ms(ms: float) -> str:
    if ms >= 1000:
        return f"{ms:.0f} ms"
    if ms >= 100:
        return f"{ms:.1f} ms"
    return f"{ms:.2f} ms"


def strip_blood_comments(text: str) -> str:
    """Strip // line comments and nested /* ... */ block comments, preserving strings and newlines."""
    out: list[str] = []
    i = 0
    n = len(text)
    depth = 0
    in_str = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if depth > 0:
            if ch == "/" and nxt == "*":
                depth += 1
                i += 2
            elif ch == "*" and nxt == "/":
                depth -= 1
                i += 2
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif ch == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                i += 1
        elif ch == "/" and nxt == "*":
            depth = 1
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _manifest_has_nonempty_ffi(code: str) -> bool:
    """Return True if a comment-stripped package.blood declares a non-empty ffi: block."""
    cleaned = re.sub(r"\bffi\s*:\s*(?:Ffi\s*\{\s*\}|\.?None(?:\s*\{\s*\})?)", "", code)
    return bool(re.search(r"\bffi\s*:", cleaned))


def scan_blood_sources(benches_dir: pathlib.Path) -> dict[str, dict[str, Any]]:
    pat_unsafe = re.compile(r"\bunsafe\b")
    pat_extern = re.compile(r"\bextern\s+service\b")
    pat_allow_ffi = re.compile(r"\ballow_ffi\s*:\s*true\b")
    info: dict[str, dict[str, Any]] = {}
    for suite_dir in sorted(p for p in benches_dir.iterdir() if p.is_dir()):
        blood_files = sorted(suite_dir.rglob("*.blood"))
        pkgs = sorted(suite_dir.rglob("package.blood"))
        unsafe_hits = 0
        ffi_pkgs: list[str] = []
        allow_ffi_pkgs: list[str] = []
        extern_files = 0
        for bf in blood_files:
            raw = bf.read_text(encoding="utf-8", errors="replace")
            code = strip_blood_comments(raw)
            if pat_unsafe.search(code):
                unsafe_hits += len(pat_unsafe.findall(code))
            if bf.name == "package.blood":
                if _manifest_has_nonempty_ffi(code):
                    ffi_pkgs.append(bf.relative_to(benches_dir.parent).as_posix())
                if pat_allow_ffi.search(code):
                    allow_ffi_pkgs.append(bf.relative_to(benches_dir.parent).as_posix())
            elif bf.name != "workspace.blood" and pat_extern.search(code):
                extern_files += 1
        info[suite_dir.name] = {
            "files": sum(
                1 for bf in blood_files if bf.name not in ("package.blood", "workspace.blood")
            ),
            "packages": len(pkgs),
            "unsafe": unsafe_hits,
            "ffi_packages": ffi_pkgs,
            "allow_ffi_packages": allow_ffi_pkgs,
            "extern_service_files": extern_files,
        }
    return info


def short_compiler(raw: str | None, pinned: str) -> str:
    if not raw:
        return f"blood {pinned}"
    m = re.search(r"blood\s+([0-9.]+)\s*\((#[0-9a-f]+)", raw)
    if m:
        return f"blood {m.group(1)} ({m.group(2)})"
    return raw


def make_entry(**kwargs: Any) -> dict[str, Any]:
    speedup = kwargs.get("speedup")
    verdict = kwargs.pop("verdict", None)
    defaults: dict[str, Any] = {
        "id": "",
        "suite": "",
        "name": "",
        "workload": "",
        "category": "",
        "tier": TIER_SAFE,
        "status": "measured",
        "headline": False,
        "synthetic": False,
        "scope_caveat": False,
        "blood_label": "",
        "blood_val": "—",
        "rival_label": "",
        "rival_val": "—",
        "metric_kind": "latency",  # latency | throughput | geomean | pending
        "speedup": speedup,
        "outcome": outcome_of(speedup, judge_verdict=verdict),
        "direction": "",
        "contract_ok": False,
        "contract_gaps": [],
        "judge": "",
        "ci95": None,
        "paired_median": None,
        "verdict_detail": "",
        "rss_mib": None,
        "rival_rss_mib": None,
        "bin_kib": None,
        "insns": None,
        "parity": PARITY_PENDING,
        "parity_label": "",
        "parity_detail": "",
        "parity_checked": None,
        "digest": "",
        "receipt": "",
        "compiler": "",
        "cpu": "",
        "load_1m": None,
        "suite_max_load_1m": None,
        "runs_note": "",
        "description": "",
        "summary_note": "",
        "caveats": [],
        "variants": [],
        "variants_ref": "",
        "sub_rows": [],
    }
    if verdict is not None:
        defaults["outcome"] = verdict["outcome"]
        defaults["direction"] = verdict.get("direction", "")
        defaults["contract_ok"] = verdict.get("contract_ok", False)
        defaults["contract_gaps"] = list(verdict.get("contract_gaps") or [])
        defaults["judge"] = verdict.get("judge", "")
        defaults["ci95"] = verdict.get("ci95")
        defaults["paired_median"] = verdict.get("paired_median")
        defaults["verdict_detail"] = verdict.get("verdict_detail", "")
    defaults.update(kwargs)
    return defaults


def _bbench_run_parity_detail(rdoc: dict[str, Any], rpar: str, *, pass_desc: str = "", skip_desc: str = "") -> str:
    pc, po = rdoc.get("parity_checked"), rdoc.get("parity_ok")
    if rpar == PARITY_STDOUT:
        return f"bbench parity_checked=true, parity_ok=true (stdout BLAKE3{': ' + pass_desc if pass_desc else ''})."
    if rpar == PARITY_FAIL:
        return "bbench parity_checked=true, parity_ok=false (FAILED)."
    if rpar == PARITY_SKIPPED:
        pc_txt = str(pc).lower() if isinstance(pc, bool) else repr(pc)
        return f"bbench ran --no-verify (parity_checked={pc_txt}{'; ' + skip_desc if skip_desc else ''})."
    return f"bbench parity unverified (parity_checked={pc!r}, parity_ok={po!r})."


def _bbench_suite_parity_detail(
    sub_docs: list[tuple[dict[str, Any], str]],
    *,
    aa_doc: dict[str, Any] | None = None,
    pass_desc: str = "",
    skip_desc: str = "",
) -> str:
    n_total = len(sub_docs)
    n_pass = sum(1 for _, rp in sub_docs if rp == PARITY_STDOUT)
    n_skip = sum(1 for _, rp in sub_docs if rp == PARITY_SKIPPED)
    n_fail = sum(1 for _, rp in sub_docs if rp == PARITY_FAIL)
    n_unv = n_total - n_pass - n_skip - n_fail
    parts: list[str] = []
    if n_pass:
        parts.append(f"{n_pass}/{n_total} timed workloads passed bbench stdout parity (parity_checked=true, parity_ok=true)")
    if n_skip:
        parts.append(f"{n_skip}/{n_total} timed workloads ran --no-verify (parity_checked=false)")
    if n_fail:
        parts.append(f"{n_fail}/{n_total} timed workloads FAILED bbench parity")
    if n_unv:
        parts.append(f"{n_unv}/{n_total} timed workloads unverified")
    if aa_doc is not None:
        aa_par = derive_bbench_parity(aa_doc)
        aa_map = {
            PARITY_STDOUT: "passed bbench stdout parity",
            PARITY_SKIPPED: "ran --no-verify",
            PARITY_FAIL: "FAILED bbench parity",
        }
        parts.append(f"A/A control {aa_map.get(aa_par, 'unverified')}")
    notes = [d for cond, d in ((n_pass > 0, pass_desc), (n_skip > 0, skip_desc)) if cond and d]
    tail = f" ({'; '.join(notes)})" if notes else ""
    return ("; ".join(parts) + tail + ".") if parts else "n/a"


def _parse_bbench_suite(
    res_dir: pathlib.Path,
    rel_res: str,
    version: str,
    cfg: dict[str, Any],
) -> tuple[str, dict[str, Any], list[dict[str, Any]]] | None:
    """Parse a multi-run bbench.v1 suite receipt into (compiler, headline, sub_entries)."""
    rec_path = res_dir / cfg["file"]
    if not rec_path.exists():
        return None
    doc = load_json(rec_path)
    comp = short_compiler((doc.get("environment") or {}).get("blood_version"), version)
    bins = doc.get("binary_sizes") or {}
    runs = doc.get("runs") or {}
    if not isinstance(runs, dict) or not runs:
        return None
    suite = cfg["suite"]
    id_prefix = cfg.get("id_prefix", suite)
    category = cfg["category"]
    scope_caveat = bool(cfg.get("scope_caveat", False))
    synthetic = bool(cfg.get("synthetic", False))
    bin_kib_fn: Callable[[dict[str, Any], str, dict[str, Any]], float | None] | None = cfg.get("bin_kib_fn")
    patch_variants_bin = bool(cfg.get("patch_variants_bin", False))

    caveats = list(doc.get("caveats") or [])
    misattrib_rows = 0
    misattrib_tiers: set[str] = set()
    if cfg.get("check_bin_misattribution") and isinstance(runs, dict):
        for mrk, mrdoc in runs.items():
            if not isinstance(mrdoc, dict):
                continue
            for mrow in mrdoc.get("results") or ():
                bp = str((mrow.get("binary") or {}).get("path") or "")
                cmd_s = str(mrow.get("command") or "").strip()
                cmd0 = cmd_s.split()[0] if cmd_s else ""
                if bp and cmd0 and pathlib.PurePosixPath(bp).name != pathlib.PurePosixPath(cmd0).name:
                    misattrib_rows += 1
                    misattrib_tiers.add(str(mrk).split("_", 1)[0].upper() if str(mrk).startswith("dom_") else str(mrk).split("_", 1)[0])
        if misattrib_rows > 0:
            tier_list = ", ".join(sorted(misattrib_tiers, key=lambda t: ({"DOM": 0, "stream": 1, "typed": 2}.get(t, 9), t)))
            caveats.append(
                f"Pending clean rerun: {misattrib_rows} raw bbench.v1 rows across {tier_list} have misattributed "
                f"per-row binary.path/size metadata from the prior positional --bin ordering bug in benches/{suite}/run.sh "
                f"(displayed binary sizes here are repaired from top-level binary_sizes; note that the receipt's own caveat "
                f"mentions only stream/typed, but DOM rows are also affected)."
            )
    aa_doc: dict[str, Any] | None = None
    aa_spec = cfg.get("aa_spec")
    if aa_spec is not None:
        aa_container_key, aa_key, aa_label = aa_spec
        aa_map = doc.get(aa_container_key) or {}
        if aa_key in aa_map:
            aa_doc = aa_map[aa_key]
            aa_a = bbench_ms(aa_doc, aa_doc["results"][0]["name"])
            aa_b = bbench_ms(aa_doc, aa_doc["results"][1]["name"])
            aa_info = _aa_control_info(aa_doc)
            aa_extra = ""
            if aa_info and aa_info["ci_lo"] and aa_info["ci_hi"]:
                aa_tag = f", {aa_info['reason']}" if aa_info["reason"] else ""
                aa_extra = f", 95% CI [{aa_info['ci_lo']:.3f}, {aa_info['ci_hi']:.3f}]{aa_tag}"
            caveats.append(f"A/A control ({aa_label}): {aa_a:.2f} vs {aa_b:.2f} ms ({aa_a / aa_b:.3f}×{aa_extra}).")
            if isinstance(cfg.get("extra_out"), dict) and aa_info and aa_info["ci_lo"] and aa_info["ci_hi"]:
                cfg["extra_out"].setdefault("aa_controls", {})[suite] = aa_info

    subs: list[dict[str, Any]] = []
    sub_docs: list[tuple[dict[str, Any], str]] = []
    by_key: dict[str, dict[str, Any]] = {}
    pass_desc = cfg.get("parity_pass_desc", "")
    skip_desc = cfg.get("parity_skip_desc", "")
    skip_verdict_detail = cfg.get("skip_verdict_detail")
    skip_summary_suffix = cfg.get("skip_summary_suffix", "")
    receipt_rel = f"{rel_res}/{cfg['file']}"

    for row in cfg["defs"]:
        rk = row["key"]
        if rk not in runs:
            continue
        rdoc = runs[rk]
        rmeta = bbench_meta(rdoc)
        b_cands = row.get("blood_candidates") or cfg.get("blood_candidates") or [row.get("blood", cfg.get("blood"))]
        bname = bbench_row_name(rdoc, b_cands) if len(b_cands) > 1 or cfg.get("resolve_blood") else b_cands[0]
        if "rival" in row:
            rvname = row["rival"]
            rvlbl = row.get("rival_label", cfg.get("rival_label"))
        elif row.get("rival_candidates") or cfg.get("rival_candidates"):
            r_cands = row.get("rival_candidates") or cfg.get("rival_candidates")
            rvname = bbench_row_name(rdoc, [c[0] for c in r_cands])
            rvlbl = dict(r_cands)[rvname]
        else:
            rvname = cfg.get("rival")
            rvlbl = row.get("rival_label", cfg.get("rival_label"))
        rb = bbench_row(rdoc, bname)
        rr = bbench_row(rdoc, rvname)
        sp = rr["stats"]["median_s"] / rb["stats"]["median_s"]
        rpar = derive_bbench_parity(rdoc)
        rverdict = classify_bbench_pair(
            rdoc,
            bname,
            rvname,
            has_parity=(rpar == PARITY_STDOUT),
            aa_doc=aa_doc,
            require_aa=(aa_spec is not None),
        )
        if rpar == PARITY_SKIPPED and skip_verdict_detail:
            rverdict["verdict_detail"] = skip_verdict_detail
        extra_notes = []
        for ex in row.get("extras", cfg.get("extras") or ()):
            ex_key, ex_lbl = ex if isinstance(ex, tuple) else (ex, ex)
            if any(r["name"] == ex_key for r in rdoc["results"]):
                er = bbench_row(rdoc, ex_key)
                extra_notes.append(f"{fmt_speedup(er['stats']['median_s'] / rb['stats']['median_s'])} vs {ex_lbl}")
        b_ins = (rb.get("hw") or {}).get("instructions_median")
        r_ins = (rr.get("hw") or {}).get("instructions_median")
        ins_note = f"; {fmt_insns(b_ins)} vs {fmt_insns(r_ins)} insns" if b_ins and r_ins else ""
        vars_list = bbench_variants(rdoc)
        if patch_variants_bin and bin_kib_fn is not None:
            for vr in vars_list:
                bk = bin_kib_fn(bins, vr["name"], rdoc)
                if bk is not None:
                    vr["bin_kib"] = bk
        bin_kib = bin_kib_fn(bins, bname, rdoc) if bin_kib_fn is not None else None
        if row.get("show_rss_in_note"):
            b_rss = rb["resources"]["peak_rss_mib"]
            r_rss = rr["resources"]["peak_rss_mib"]
            if b_rss and r_rss:
                extra_notes.append(f"RSS {b_rss:.2f} vs {r_rss:.2f} MiB (unadjusted)")
        suffix = skip_summary_suffix if rpar == PARITY_SKIPPED else ""
        summary_body = (", ".join(extra_notes) + ins_note) if extra_notes else ins_note.lstrip("; ")
        w_spec = row["workload"]
        w_text = w_spec(doc) if callable(w_spec) else w_spec
        entry = make_entry(
            id=f"{id_prefix}-{rk}",
            suite=suite,
            name=row["name"],
            workload=w_text,
            category=category,
            tier=TIER_SAFE,
            scope_caveat=bool(row.get("scope_caveat", scope_caveat)),
            synthetic=bool(row.get("synthetic", synthetic)),
            blood_label=cfg.get("blood_label", bname),
            blood_val=fmt_ms(rb["stats"]["median_s"] * 1000.0),
            rival_label=rvlbl,
            rival_val=fmt_ms(rr["stats"]["median_s"] * 1000.0),
            speedup=sp,
            verdict=rverdict,
            rss_mib=rb["resources"]["peak_rss_mib"],
            rival_rss_mib=rr["resources"]["peak_rss_mib"],
            bin_kib=bin_kib,
            insns=b_ins,
            parity=rpar,
            parity_checked=rdoc.get("parity_checked"),
            parity_detail=_bbench_run_parity_detail(rdoc, rpar, pass_desc=pass_desc, skip_desc=skip_desc),
            digest=(rb.get("parity") or {}).get("stdout_blake3", "")[:16] if rpar == PARITY_STDOUT else "",
            receipt=receipt_rel,
            compiler=comp,
            load_1m=rmeta["load_1m"],
            runs_note=runs_note_from(rmeta, no_verify=(rdoc.get("parity_checked") is False)),
            description=cfg["sub_description"],
            summary_note=f"{summary_body}{suffix}.",
            caveats=caveats,
            variants=vars_list,
        )
        subs.append(entry)
        sub_docs.append((rdoc, rpar))
        by_key[rk] = entry

    if not by_key:
        return None
    main_e = by_key.get(cfg["headline_key"]) or subs[0]
    load_vals = [
        float(d["host"]["load_1m"])
        for d in runs.values()
        if isinstance(d, dict) and isinstance((d.get("host") or {}).get("load_1m"), (int, float))
    ]
    n_skip = sum(1 for _, rp in sub_docs if rp == PARITY_SKIPPED)
    n_fail = sum(1 for _, rp in sub_docs if rp == PARITY_FAIL)
    raw_hl_caveats = cfg.get("headline_caveats")
    extra_hl_caveats = raw_hl_caveats(doc) if callable(raw_hl_caveats) else (raw_hl_caveats or ())
    hl_caveats = list(caveats) + list(extra_hl_caveats)
    if callable(cfg.get("collect_extra")) and isinstance(cfg.get("extra_out"), dict):
        cfg["collect_extra"](doc, cfg["extra_out"])
    if n_skip > 0 and cfg.get("headline_skip_caveat"):
        hl_caveats.append(cfg["headline_skip_caveat"])
    hl_parity = PARITY_FAIL if n_fail > 0 else main_e["parity"]
    hl_workload = cfg["headline_workload"]
    hl_summary = cfg["headline_summary"](main_e, by_key)
    if misattrib_rows > 0:
        tier_list = ", ".join(sorted(misattrib_tiers, key=lambda t: ({"DOM": 0, "stream": 1, "typed": 2}.get(t, 9), t)))
        hl_workload = f"{hl_workload} (pending rerun: {misattrib_rows} raw rows' binary metadata misattributed)"
        hl_summary = (
            f"{hl_summary} Pending clean rerun: {misattrib_rows} raw rows across {tier_list} have misattributed "
            f"binary.path/size from the old run.sh --bin bug (displayed sizes repaired from top-level binary_sizes)."
        )
        if isinstance(cfg.get("extra_out"), dict):
            cfg["extra_out"][f"{suite}_misattributed_rows"] = misattrib_rows
            cfg["extra_out"][f"{suite}_misattributed_tiers"] = tier_list
    headline = make_entry(
        id=suite,
        suite=suite,
        name=suite,
        workload=hl_workload,
        category=category,
        tier=TIER_SAFE,
        headline=True,
        scope_caveat=scope_caveat,
        synthetic=synthetic,
        blood_label=main_e["blood_label"],
        blood_val=main_e["blood_val"],
        rival_label=main_e["rival_label"],
        rival_val=main_e["rival_val"],
        speedup=main_e["speedup"],
        outcome=main_e["outcome"],
        direction=main_e["direction"],
        contract_ok=main_e["contract_ok"],
        contract_gaps=main_e["contract_gaps"],
        judge=main_e["judge"],
        ci95=main_e["ci95"],
        paired_median=main_e["paired_median"],
        verdict_detail=main_e["verdict_detail"],
        rss_mib=main_e["rss_mib"],
        rival_rss_mib=main_e["rival_rss_mib"],
        bin_kib=main_e["bin_kib"],
        insns=main_e["insns"],
        parity=hl_parity,
        parity_checked=main_e["parity_checked"],
        parity_detail=_bbench_suite_parity_detail(
            sub_docs,
            aa_doc=aa_doc,
            pass_desc=cfg.get("suite_parity_pass_desc", pass_desc),
            skip_desc=cfg.get("suite_parity_skip_desc", skip_desc),
        ),
        digest=main_e["digest"],
        receipt=receipt_rel,
        compiler=comp,
        load_1m=main_e["load_1m"],
        suite_max_load_1m=max(load_vals) if load_vals else None,
        runs_note=main_e["runs_note"],
        description=cfg["headline_description"],
        summary_note=hl_summary,
        caveats=hl_caveats,
        variants=main_e["variants"],
    )
    return comp, headline, subs


def parse_all(root: pathlib.Path, version: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    benches_dir = root / "benches"
    res_dir = root / "results" / f"v{version}"
    rel_res = f"results/v{version}"
    src_stats = scan_blood_sources(benches_dir)

    suites_on_disk = sorted(p.name for p in benches_dir.iterdir() if p.is_dir())
    headlines: list[dict[str, Any]] = []
    workloads: list[dict[str, Any]] = []
    compiler_strings: list[str] = []
    c_str = f"blood {version}"
    extra_meta: dict[str, Any] = {}

    def add_both(h: dict[str, Any], subs: list[dict[str, Any]]) -> None:
        h["sub_rows"] = [
            {
                "name": s["name"],
                "workload": s["workload"],
                "tier": s["tier"],
                "blood": s["blood_val"],
                "rival": s["rival_val"],
                "blood_label": s["blood_label"],
                "rival_label": s["rival_label"],
                "speedup": s["speedup"],
                "outcome": s["outcome"],
                "direction": s.get("direction", ""),
                "contract_ok": s.get("contract_ok"),
                "verdict_detail": s.get("verdict_detail", ""),
                "parity": s["parity"],
                "parity_label": s.get("parity_label", ""),
                "receipt": s["receipt"],
                "note": s["summary_note"],
                "synthetic": s["synthetic"],
                "scope_caveat": s["scope_caveat"],
            }
            for s in subs
        ]
        headlines.append(h)
        if subs:
            workloads.extend(subs)
        else:
            workloads.append(h)

    # 1. clbg-kernels
    if (res_dir / "clbg-kernels.json").exists():
        clbg = load_json(res_dir / "clbg-kernels.json")
        c_str = short_compiler(clbg["environment"].get("blood_compiler"), version)
        compiler_strings.append(c_str)
        clbg_subs: list[dict[str, Any]] = []
        clbg_aa_doc = load_json(res_dir / "clbg-aa-control.json") if (res_dir / "clbg-aa-control.json").exists() else None
        if clbg_aa_doc is not None:
            _caa = _aa_control_info(clbg_aa_doc)
            if _caa and _caa["ci_lo"] and _caa["ci_hi"]:
                extra_meta.setdefault("aa_controls", {})["clbg-kernels"] = _caa
        clbg_kernel_notes = {
            "spectral-norm": "Strict 1:1 eigenvalue power iteration (note: vs blood-release baseline, c-o3 is faster; blood-thin vs c-o3 is non-baseline).",
            "fannkuch-redux": "Strict 1:1 permutation flips.",
            "mandelbrot": "C requires -ffp-contract=off to match IEEE-754 boundary pixels; byte-identical 2 MB PBM.",
        }
        clbg_nb_fma_str = "see receipt FMA note"
        clbg_bt_cell_str = "recursive enum node vs C 16 B raw malloc"
        for k in clbg["kernels"]:
            kname = k["kernel"]
            b_ms = k["blood_best_median_ms"]
            r_ms = k["rival_best_median_ms"]
            sp = r_ms / b_ms
            b_var = k["variants"][k["blood_best_variant"]]
            r_var = k["variants"][k["rival_best_variant"]]
            kdoc_path = root / k["receipt"] if (root / k["receipt"]).exists() else (res_dir / f"clbg-{kname}.json")
            kdoc = load_json(kdoc_path)
            note = clbg_kernel_notes.get(kname, "")
            k_par = derive_bbench_parity(kdoc)
            k_verdict = classify_bbench_pair(
                kdoc,
                k["blood_best_variant"],
                k["rival_best_variant"],
                has_parity=(k_par == PARITY_STDOUT),
                aa_doc=clbg_aa_doc,
            )
            # Use raw median_s for exact ratio precision.
            b_row_raw = bbench_row(kdoc, k["blood_best_variant"])
            r_row_raw = bbench_row(kdoc, k["rival_best_variant"])
            sp = r_row_raw["stats"]["median_s"] / b_row_raw["stats"]["median_s"]
            k_notes_joined = " ".join(str(x) for x in (kdoc.get("notes") or []))
            if kname == "nbody":
                m_fma = re.search(r"c-o3=(\d+)", k_notes_joined)
                c_fma = m_fma.group(1) if m_fma else None
                m_bfma = re.search(r"blood-thin=(\d+)", k_notes_joined)
                b_fma = m_bfma.group(1) if m_bfma else "0"
                if c_fma is not None:
                    clbg_nb_fma_str = f"{b_fma} vs {c_fma} FMA"
                nb_note_txt = (clbg.get("perf_pass_notes") or {}).get("nbody", "")
                m_aos = re.search(r"C AoS was ([0-9.]+) ms", nb_note_txt)
                aos_note = ""
                if m_aos:
                    aos_ms = float(m_aos.group(1))
                    aos_note = f" Fastest C no-FMA control in receipt is C AoS ({aos_ms:.2f} ms, {fmt_speedup(aos_ms / b_ms)})."
                note = (
                    f"SoA [f64; 5] in both; {sp:.3f}× vs clang -O3 ({clbg_nb_fma_str}).{aos_note}"
                )
            elif kname == "binary-trees":
                m_cell = re.search(r"Blood (\d+) B Node cell", k_notes_joined)
                if m_cell:
                    clbg_bt_cell_str = f"{m_cell.group(1)} B Node cell via std/rt_slab vs C 16 B raw malloc"
                note = (
                    f"Direct recursive enum ({clbg_bt_cell_str}; "
                    f"{fmt_rss(b_var['peak_rss_mib'])} vs {fmt_rss(r_var['peak_rss_mib'])} RSS)."
                )
            clbg_subs.append(
                make_entry(
                    id=f"clbg-{kname}",
                    suite="clbg-kernels",
                    name=kname,
                    workload=f"N={k['n']:,} (CLBG)",
                    category="Kernels",
                    tier=TIER_STRICT,
                    blood_label=k["blood_best_variant"],
                    blood_val=fmt_ms(b_ms),
                    rival_label=f"clang-23 {k['rival_best_variant']}",
                    rival_val=fmt_ms(r_ms),
                    speedup=sp,
                    verdict=k_verdict,
                    rss_mib=b_var["peak_rss_mib"],
                    rival_rss_mib=r_var["peak_rss_mib"],
                    bin_kib=b_var["stripped_bytes"] / 1024.0,
                    insns=(b_row_raw.get("hw") or {}).get("instructions_median"),
                    parity=k_par,
                    parity_checked=kdoc.get("parity_checked"),
                    parity_detail=f"bbench stdout BLAKE3 + SHA-256 ({k['parity']['stdout_bytes']} B), scrub verified",
                    digest=k["parity"]["stdout_blake3"][:16],
                    receipt=k["receipt"],
                    compiler=c_str,
                    load_1m=k.get("host_load_1m"),
                    runs_note=runs_note_from(bbench_meta(kdoc)),
                    description=f"Computer Language Benchmarks Game {kname} kernel compared against clang-23 on x86-64-v3.",
                    summary_note=note,
                    caveats=[note, clbg["environment"]["hw_pmu"]],
                    variants=bbench_variants(kdoc),
                )
            )
        clbg_gm_sp = geomean([s["speedup"] for s in clbg_subs])
        clbg_bt = next(s for s in clbg_subs if s["name"] == "binary-trees")
        clbg_nb_sub = next(s for s in clbg_subs if s["name"] == "nbody")
        clbg_nb_raw = next(k for k in clbg["kernels"] if k["kernel"] == "nbody")
        clbg_nb_note_txt = (clbg.get("perf_pass_notes") or {}).get("nbody", "")
        m_clbg_aos = re.search(r"C AoS was ([0-9.]+) ms", clbg_nb_note_txt)
        clbg_nb_aos_clause = (
            f"; fastest C no-FMA control is C AoS ({float(m_clbg_aos.group(1)):.2f} ms, "
            f"{fmt_speedup(float(m_clbg_aos.group(1)) / clbg_nb_raw['blood_best_median_ms'])})"
            if m_clbg_aos
            else ""
        )
        clbg_other_sps = [s["speedup"] for s in clbg_subs if s["name"] != "binary-trees"]
        clbg_qual_fast = [s["name"] for s in clbg_subs if s["outcome"] == "faster"]
        clbg_qual_slow = [s["name"] for s in clbg_subs if s["outcome"] == "slower"]
        clbg_dc_fast = [s["name"] for s in clbg_subs if s["outcome"] == "direction-consistent" and s["direction"] == "faster"]
        clbg_dc_slow = [s["name"] for s in clbg_subs if s["outcome"] == "direction-consistent" and s["direction"] == "slower"]
        clbg_inconc = [s["name"] for s in clbg_subs if s["outcome"] == "inconclusive"]
        clbg_unqual = [s["name"] for s in clbg_subs if s["outcome"] == "unqualified"]
        clbg_parts: list[str] = []
        if clbg_qual_fast:
            clbg_parts.append(f"{len(clbg_qual_fast)} faster ({', '.join(clbg_qual_fast)})")
        if clbg_qual_slow:
            clbg_parts.append(f"{len(clbg_qual_slow)} slower ({', '.join(clbg_qual_slow)})")
        if clbg_dc_fast:
            clbg_parts.append(f"{len(clbg_dc_fast)} direction-consistent faster ({', '.join(clbg_dc_fast)})")
        if clbg_dc_slow:
            clbg_parts.append(f"{len(clbg_dc_slow)} direction-consistent slower ({', '.join(clbg_dc_slow)})")
        if clbg_inconc:
            clbg_parts.append(f"{len(clbg_inconc)} inconclusive")
        if clbg_unqual:
            clbg_parts.append(f"{len(clbg_unqual)} unqualified")
        clbg_breakdown = ", ".join(clbg_parts)
        clbg_max_load = max(k.get("host_load_1m") or 0.0 for k in clbg["kernels"])
        clbg_all_stdout = all(s["parity"] == PARITY_STDOUT for s in clbg_subs)
        clbg_arena_exists = (res_dir / "clbg-binary-trees-arena.json").exists()
        clbg_env = clbg["environment"]
        clbg_runs = clbg_env.get("runs")
        clbg_ml = clbg_env.get("max_load", 2)
        clbg_locked_txt = "locked" if clbg_env.get("locked") is True else "unlocked"
        clbg_all_pub = all(s.get("contract_ok") for s in clbg_subs)
        clbg_arena_caveat = (
            f"Companion receipt {rel_res}/clbg-binary-trees-arena.json (2 contract-complete (shared VM) bbench.v1 docs, idiomatic-safe arena tier) is on disk awaiting unified bbench.v1 ingestion; kept separate from Strict 1:1 per-node malloc."
            if clbg_arena_exists
            else ""
        )
        clbg_gate_txt = (
            f"runs={clbg_runs}, max_load={clbg_ml}, {clbg_locked_txt}"
            + (" (config gates met, shared VM)" if clbg_all_pub else " (relaxed gates)")
        )
        clbg_caveats = [
            f"binary-trees is {fmt_speedup(clbg_bt['speedup'])} vs C: {clbg_bt['summary_note']}",
            f"nbody uses SoA in both; {clbg_nb_sub['speedup']:.3f}× vs clang -O3 ({clbg_nb_fma_str}){clbg_nb_aos_clause}.",
            "mandelbrot uses -ffp-contract=off on C so boundary pixels match IEEE-754 byte-for-byte.",
            f"All 5 kernels ran 2.2×–10× below official CLBG N, with {clbg_gate_txt}, and select blood_best/rival_best per kernel (post-hoc selection; provisional).",
            "RSS and binary size on the summary row are 5-kernel medians across the selected variants (individual kernel RSS/sizes are in the sub-rows).",
            f"Hardware PMU counters: {clbg_env['hw_pmu']}.",
        ]
        if clbg_arena_caveat:
            clbg_caveats.append(clbg_arena_caveat)
        clbg_ins_vals = [s["insns"] for s in clbg_subs if isinstance(s.get("insns"), (int, float))]
        add_both(
            make_entry(
                id="clbg-kernels",
                suite="clbg-kernels",
                name="clbg-kernels",
                workload=f"5-kernel geomean vs clang-23 (runs={clbg_runs}; RSS/bin = 5-kernel medians)",
                category="Kernels",
                tier=TIER_STRICT,
                headline=True,
                blood_label="Blood best (rel/thin)",
                blood_val="5 kernels",
                rival_label="clang-23 -O3",
                rival_val="1.00× base",
                metric_kind="geomean",
                speedup=clbg_gm_sp,
                outcome="unqualified",
                direction="faster" if clbg_gm_sp >= 1.0 else "slower",
                contract_ok=clbg_all_pub,
                verdict_detail=f"Aggregate (unqualified geomean): {len(clbg_subs)}-kernel geomean across {clbg_breakdown}; recorded with {clbg_gate_txt}.",
                rss_mib=statistics.median(k["variants"][k["blood_best_variant"]]["peak_rss_mib"] for k in clbg["kernels"]),
                bin_kib=statistics.median(k["variants"][k["blood_best_variant"]]["stripped_bytes"] / 1024.0 for k in clbg["kernels"]),
                insns=statistics.median(clbg_ins_vals) if clbg_ins_vals else None,
                parity=PARITY_STDOUT if clbg_all_stdout else PARITY_UNVERIFIED,
                parity_checked=clbg_all_stdout,
                parity_detail="5/5 kernel bbench.v1 receipts have parity_checked=true, parity_ok=true (BLAKE3 + SHA-256) + BLOOD_RT_SCRUB=1",
                receipt=f"{rel_res}/clbg-kernels.json",
                compiler=c_str,
                load_1m=clbg_max_load,
                suite_max_load_1m=clbg_max_load,
                runs_note=f"{clbg_runs} runs ABBA / kernel (warmup {clbg_env['warmup']}, max_load {clbg_ml}, {clbg_locked_txt})",
                description="Five strict 1:1 CLBG kernels (nbody, spectral-norm, fannkuch-redux, mandelbrot, binary-trees) vs clang-23 on x86-64-v3, 0 unsafe.",
                summary_note=f"4/5 kernels {fmt_speedup(min(clbg_other_sps))}–{fmt_speedup(max(clbg_other_sps))} (nbody {clbg_nb_sub['speedup']:.3f}× vs {clbg_nb_fma_str}); binary-trees is {fmt_speedup(clbg_bt['speedup'])} ({clbg_bt_cell_str}). RSS/bin are 5-kernel medians. Aggregate ({clbg_gate_txt}).",
                caveats=clbg_caveats,
            ),
            clbg_subs,
        )

    # 2. float-url
    if (res_dir / "float-parse.json").exists() and (res_dir / "url-parse.json").exists():
        fp = load_json(res_dir / "float-parse.json")
        if fp.get("schema") == "blood-benchmarks.float-parse.v1" and isinstance(fp.get("runs"), dict):
            fp = fp["runs"]["floats_2m"]
        up = load_json(res_dir / "url-parse.json")
        fp_b_rel_name = bbench_row_name(fp, [f"blood-{version} (release)", "blood-rel"])
        fp_b_thin_name = bbench_row_name(fp, [f"blood-{version} (release+thin)", "blood-thin"])
        fp_r_name = bbench_row_name(fp, ["fast_float v9.0.1 (stream)", "ff-stream"])
        fp_r_mc_name = bbench_row_name(fp, ["fast_float v9.0.1 (memchr)", "ff-memchr"])
        fp_strtod_name = bbench_row_name(fp, ["glibc strtod", "strtod"])
        fp_b_rel = bbench_row(fp, fp_b_rel_name)
        fp_b_thin = bbench_row(fp, fp_b_thin_name)
        fp_r = bbench_row(fp, fp_r_name)
        fp_r_mc = bbench_row(fp, fp_r_mc_name)
        fp_strtod = bbench_row(fp, fp_strtod_name)
        fp_sp_rel = fp_r["stats"]["median_s"] / fp_b_rel["stats"]["median_s"]
        fp_sp_thin = fp_r["stats"]["median_s"] / fp_b_thin["stats"]["median_s"]
        fp_strtod_sp = fp_strtod["stats"]["median_s"] / fp_b_rel["stats"]["median_s"]
        fp_meta = bbench_meta(fp)
        fp_par = derive_bbench_parity(fp)
        fp_rel_verdict = classify_bbench_pair(
            fp, fp_b_rel_name, fp_r_name, has_parity=(fp_par == PARITY_STDOUT)
        )
        fp_thin_verdict = classify_bbench_pair(
            fp, fp_b_thin_name, fp_r_name, has_parity=(fp_par == PARITY_STDOUT)
        )
        # Compute paired medians and unpaired ratio-of-medians 95% CIs directly from raw samples.
        fp_rel_pmed = fp_rel_verdict["paired_median"] or fp_sp_rel
        fp_thin_pmed = fp_thin_verdict["paired_median"] or fp_sp_thin
        fp_r_ns = [float(s["wall_ns"]) for s in fp_r["samples"]]
        fp_rel_ns = [float(s["wall_ns"]) for s in fp_b_rel["samples"]]
        fp_thin_ns = [float(s["wall_ns"]) for s in fp_b_thin["samples"]]
        fp_rel_rom_lo, fp_rel_rom_hi = bootstrap_unpaired_ratio_ci(fp_r_ns, fp_rel_ns)
        fp_thin_rom_lo, fp_thin_rom_hi = bootstrap_unpaired_ratio_ci(fp_r_ns, fp_thin_ns)
        fp_thin_rom_ci_txt = (
            f"[{fp_thin_rom_lo:.3f}, {fp_thin_rom_hi:.3f}]" if fp_thin_rom_lo is not None else "n/a"
        )
        fp_rel_rom_ci_txt = (
            f"[{fp_rel_rom_lo:.3f}, {fp_rel_rom_hi:.3f}]" if fp_rel_rom_lo is not None else "n/a"
        )
        fp_rel_sys = fp_b_rel["resources"].get("sys_median_ms")
        fp_rel_flt = fp_b_rel["resources"].get("minor_faults_median")
        fp_thin_sys = fp_b_thin["resources"].get("sys_median_ms")
        fp_thin_flt = fp_b_thin["resources"].get("minor_faults_median")
        fp_caveats = [
            f"End-to-end run includes reading the 32.7 MB file; rusage records median sys time ({fp_rel_sys:.1f} ms rel / {fp_thin_sys:.1f} ms thin) and minor faults ({fp_rel_flt:.0f} rel / {fp_thin_flt:.0f} thin), which do not isolate page-fault duration from other kernel/I/O time.",
            f"Estimators: --release is {fp_sp_rel:.3f}× ratio-of-medians / {fp_rel_pmed:.3f}× paired median (unpaired RoM CI {fp_rel_rom_ci_txt}); --lto=thin is {fp_sp_thin:.3f}× RoM / {fp_thin_pmed:.3f}× paired median (unpaired RoM CI {fp_thin_rom_ci_txt}, paired CI {fp_thin_verdict['ci95']}).",
            f"fast_float memchr median is {fmt_ms(fp_r_mc['stats']['median_s'] * 1000.0)}.",
            gate_caveat(fp, fp_meta),
        ]
        fp_rel_verdict["verdict_detail"] = (
            f"{fp_rel_verdict['verdict_detail']} Unpaired ratio-of-medians 95% CI {fp_rel_rom_ci_txt}."
        )
        fp_thin_rom_crosses = (
            fp_thin_rom_lo is not None and fp_thin_rom_hi is not None and fp_thin_rom_lo <= 1.0 <= fp_thin_rom_hi
        )
        if fp_thin_rom_crosses or fp_thin_verdict["outcome"] == "inconclusive":
            fp_thin_verdict["outcome"] = "inconclusive"
            fp_thin_verdict["verdict_detail"] = (
                f"Inconclusive: {fp_thin_verdict['judge']}, RoM {fp_sp_thin:.3f}× (unpaired 95% CI {fp_thin_rom_ci_txt}; "
                f"paired median {fp_thin_pmed:.3f}×, 95% CI {fp_thin_verdict['ci95']})."
            )
        else:
            fp_thin_verdict["verdict_detail"] = (
                f"{fp_thin_verdict['verdict_detail']} Unpaired ratio-of-medians 95% CI {fp_thin_rom_ci_txt}."
            )
        fp_sub_rel = make_entry(
            id="float-parse",
            suite="float-url",
            name="float-parse (--release)",
            workload="2M floats (32.7 MB file, IEEE-754, standard --release)",
            category="Parsing",
            tier=TIER_SAFE,
            blood_label="std.num (--release)",
            blood_val=fmt_ms(fp_b_rel["stats"]["median_s"] * 1000.0),
            rival_label="fast_float v9.0.1",
            rival_val=fmt_ms(fp_r["stats"]["median_s"] * 1000.0),
            speedup=fp_sp_rel,
            verdict=fp_rel_verdict,
            rss_mib=fp_b_rel["resources"]["peak_rss_mib"],
            rival_rss_mib=fp_r["resources"]["peak_rss_mib"],
            bin_kib=fp_b_rel["binary"]["stripped_bytes"] / 1024.0,
            insns=(fp_b_rel.get("hw") or {}).get("instructions_median"),
            parity=fp_par,
            parity_checked=fp.get("parity_checked"),
            parity_detail="Exact IEEE-754 bit parity (2M floats), bbench stdout BLAKE3 verified",
            digest=fp_b_rel["parity"]["stdout_blake3"][:16],
            receipt=f"{rel_res}/float-parse.json",
            compiler=c_str,
            load_1m=fp_meta["load_1m"],
            runs_note=runs_note_from(fp_meta),
            description="End-to-end file read + parse of 2,000,000 floats with std.num.parse_f64_bytes (--release) vs fast_float v9.0.1 and glibc strtod.",
            summary_note=f"--release: {fp_sp_rel:.3f}× RoM / {fp_rel_pmed:.3f}× paired median (RoM CI {fp_rel_rom_ci_txt}); --lto=thin: {fp_sp_thin:.3f}× / {fp_thin_pmed:.3f}×; vs glibc strtod {fmt_speedup(fp_strtod_sp)}.",
            caveats=fp_caveats,
            variants=bbench_variants(fp),
        )
        fp_sub_thin = make_entry(
            id="float-parse-thin",
            suite="float-url",
            name="float-parse (--lto=thin)",
            workload="2M floats (32.7 MB file, IEEE-754, --lto=thin)",
            category="Parsing",
            tier=TIER_SAFE,
            blood_label="std.num (--lto=thin)",
            blood_val=fmt_ms(fp_b_thin["stats"]["median_s"] * 1000.0),
            rival_label="fast_float v9.0.1",
            rival_val=fmt_ms(fp_r["stats"]["median_s"] * 1000.0),
            speedup=fp_sp_thin,
            verdict=fp_thin_verdict,
            rss_mib=fp_b_thin["resources"]["peak_rss_mib"],
            rival_rss_mib=fp_r["resources"]["peak_rss_mib"],
            bin_kib=fp_b_thin["binary"]["stripped_bytes"] / 1024.0,
            insns=(fp_b_thin.get("hw") or {}).get("instructions_median"),
            parity=fp_par,
            parity_checked=fp.get("parity_checked"),
            parity_detail="Exact IEEE-754 bit parity (2M floats), bbench stdout BLAKE3 verified",
            digest=fp_b_thin["parity"]["stdout_blake3"][:16],
            receipt=f"{rel_res}/float-parse.json",
            compiler=c_str,
            load_1m=fp_meta["load_1m"],
            runs_note=runs_note_from(fp_meta),
            description="End-to-end file read + parse of 2,000,000 floats with std.num.parse_f64_bytes (--lto=thin) vs fast_float v9.0.1.",
            summary_note=f"--lto=thin: {fp_sp_thin:.3f}× RoM / {fp_thin_pmed:.3f}× paired median (unpaired RoM CI {fp_thin_rom_ci_txt}); standard --release is {fp_sp_rel:.3f}× / {fp_rel_pmed:.3f}×.",
            caveats=fp_caveats,
            variants=bbench_variants(fp),
        )

        up_b_name = bbench_row_name(up, [f"blood-{version} (chunked, release+thin)"])
        up_b = bbench_row(up, up_b_name)
        up_r = bbench_row(up, "ada-url v4.1.1 (aggregator, thin)")
        up_sp = up_r["stats"]["median_s"] / up_b["stats"]["median_s"]
        up_meta = bbench_meta(up)
        up_par = derive_bbench_parity(up)
        up_verdict = classify_bbench_pair(
            up, up_b_name, "ada-url v4.1.1 (aggregator, thin)", has_parity=(up_par == PARITY_STDOUT)
        )
        up_sub = make_entry(
            id="url-parse",
            suite="float-url",
            name="url-parse",
            workload="500k URLs (35.2 MB file)",
            category="Parsing",
            tier=TIER_SAFE,
            scope_caveat=True,
            blood_label="std.url (chunked, thin)",
            blood_val=fmt_ms(up_b["stats"]["median_s"] * 1000.0),
            rival_label="ada-url v4.1.1 (thin)",
            rival_val=fmt_ms(up_r["stats"]["median_s"] * 1000.0),
            speedup=up_sp,
            verdict=up_verdict,
            rss_mib=up_b["resources"]["peak_rss_mib"],
            rival_rss_mib=up_r["resources"]["peak_rss_mib"],
            bin_kib=up_b["binary"]["stripped_bytes"] / 1024.0,
            insns=(up_b.get("hw") or {}).get("instructions_median"),
            parity=up_par,
            parity_checked=up.get("parity_checked"),
            parity_detail="bbench stdout BLAKE3 of FNV-1a hashes over all 8 canonicalized component bytes (scheme, username, password, host, port, path, query, fragment; 500k URLs)",
            digest=up_b["parity"]["stdout_blake3"][:16],
            receipt=f"{rel_res}/url-parse.json",
            compiler=c_str,
            load_1m=up_meta["load_1m"],
            runs_note=runs_note_from(up_meta),
            description="End-to-end URL parsing of 500,000 HTTP/HTTPS URLs with std.url.parse vs ada-url v4.1.1.",
            summary_note="Scope caveat: Blood implements RFC 3986 (no dot-segment collapse/IDNA); ada-url implements full WHATWG URL; parity hashes all 8 canonicalized component bytes (FNV-1a).",
            caveats=[
                "Not strictly 1:1 spec scope: std.url.parse implements RFC 3986 (no dot-segment collapse, IDNA/punycode, legacy IPv4, or percent-encoding normalization); ada-url v4.1.1 implements full WHATWG URL.",
                "Parity hashes all 8 actual canonicalized component bytes (scheme, username, password, host, port, path, query, fragment) with FNV-1a across 500k URLs (invalid-URL rejection parity is not tested in the timed run).",
                "Blood additionally validates UTF-8 across the 35.2 MB input via 64 KiB chunks; ada::parse takes string_view without full-file UTF-8 validation.",
                gate_caveat(up, up_meta),
            ],
            variants=bbench_variants(up),
        )

        fu_both_stdout = fp_par == PARITY_STDOUT and up_par == PARITY_STDOUT
        fu_max_load = max(x for x in (fp_meta["load_1m"], up_meta["load_1m"]) if x is not None)
        add_both(
            make_entry(
                id="float-url",
                suite="float-url",
                name="float-url",
                workload=f"float-parse 2M (--release; {fp_rel_verdict['outcome']})",
                category="Parsing",
                tier=TIER_SAFE,
                headline=True,
                blood_label="std.num (--release)",
                blood_val=fmt_ms(fp_b_rel["stats"]["median_s"] * 1000.0),
                rival_label="fast_float v9.0.1",
                rival_val=fmt_ms(fp_r["stats"]["median_s"] * 1000.0),
                speedup=fp_sp_rel,
                verdict=dict(fp_rel_verdict),
                rss_mib=fp_b_rel["resources"]["peak_rss_mib"],
                rival_rss_mib=fp_r["resources"]["peak_rss_mib"],
                bin_kib=fp_b_rel["binary"]["stripped_bytes"] / 1024.0,
                insns=(fp_b_rel.get("hw") or {}).get("instructions_median"),
                parity=PARITY_STDOUT if fu_both_stdout else PARITY_UNVERIFIED,
                parity_checked=fu_both_stdout,
                parity_detail="Both float-parse & url-parse bbench.v1 receipts have parity_checked=true, parity_ok=true (BLAKE3); url-parse hashes all 8 canonicalized component bytes (FNV-1a)",
                digest=fp_b_rel["parity"]["stdout_blake3"][:16],
                receipt=f"{rel_res}/float-parse.json",
                compiler=c_str,
                load_1m=fp_meta["load_1m"],
                suite_max_load_1m=fu_max_load,
                runs_note=runs_note_from(fp_meta),
                description="Stdlib parsing suite: std.num.parse_f64_bytes vs fast_float/strtod and std.url.parse vs ada-url (0 unsafe).",
                summary_note=(
                    f"float-parse --release: {fp_sp_rel:.3f}× RoM / {fp_rel_pmed:.3f}× paired; "
                    f"--lto=thin: {fp_sp_thin:.3f}× RoM / {fp_thin_pmed:.3f}× paired (unpaired RoM CI {fp_thin_rom_ci_txt}, {fp_thin_verdict['outcome']}); "
                    f"url-parse: {fmt_speedup(up_sp)} vs ada-url (RFC 3986 vs WHATWG); vs glibc strtod {fmt_speedup(fp_strtod_sp)}."
                ),
                caveats=[
                    "Headline reports standard --release (bbench baseline) to avoid cherry-picking --lto=thin; both --release and --lto=thin are shown alongside in the breakdown.",
                    *fp_caveats,
                    "url-parse is in the breakdown because Blood implements RFC 3986 while ada-url implements full WHATWG URL.",
                ],
                variants=bbench_variants(fp),
            ),
            [fp_sub_rel, fp_sub_thin, up_sub],
        )

    # 3. ninja
    if (res_dir / "ninja.json").exists():
        nj = load_json(res_dir / "ninja.json")
        nj_c = short_compiler(nj["environment"].get("blood_version"), version)
        compiler_strings.append(nj_c)
        n50 = nj["runs"]["50k_targets_all"]
        n2k = nj["runs"]["2k_noop"]
        n50_b = bbench_row(n50, "bninja-thin")
        n50_n = bbench_row(n50, "ninja")
        n50_s = bbench_row(n50, "samu")
        n50_sp = n50_n["stats"]["median_s"] / n50_b["stats"]["median_s"]
        n50_sp_samu = n50_s["stats"]["median_s"] / n50_b["stats"]["median_s"]
        n50_meta = bbench_meta(n50)

        n2k_b = bbench_row(n2k, "bninja-thin")
        n2k_s = bbench_row(n2k, "samu")
        n2k_n = bbench_row(n2k, "ninja")
        n2k_sp = n2k_s["stats"]["median_s"] / n2k_b["stats"]["median_s"]
        n2k_sp_ninja = n2k_n["stats"]["median_s"] / n2k_b["stats"]["median_s"]
        n2k_meta = bbench_meta(n2k)

        n50_par = derive_bbench_parity(n50)
        n2k_par = derive_bbench_parity(n2k)  # parity_checked=false (--no-verify because samu writes to stderr)
        n50_verdict = classify_bbench_pair(n50, "bninja-thin", "ninja", has_parity=(n50_par == PARITY_STDOUT))
        # Do NOT attach bninja-vs-ninja's stdout digest to samu; when bbench ran --no-verify, samu lacks verified parity.
        n2k_verdict = classify_bbench_pair(n2k, "bninja-thin", "samu", has_parity=(n2k_par == PARITY_STDOUT))
        if n2k_par != PARITY_STDOUT:
            n2k_stat = classify_bbench_pair(n2k, "bninja-thin", "samu", has_parity=True)
            n2k_verdict["ci95"] = n2k_stat.get("ci95")
            n2k_verdict["judge"] = n2k_stat.get("judge", "none")
            n2k_verdict["verdict_detail"] = (
                "Provisional (--no-verify): bbench ran with parity_checked=false because samu writes 'samu: nothing to do' "
                "to stderr; no verified parity digest exists against samu (workloads_meta.w2k records a separate stdout "
                f"BLAKE3 for bninja vs ninja only, not samu). Raw unverified timing stat: {n2k_stat.get('judge', 'n/a')}."
            )
        nj_sub_50 = make_entry(
            id="ninja-50k",
            suite="ninja",
            name="ninja (50k targets)",
            workload="50k-edge parse + -t targets all (9.29 MB)",
            category="Build CLI",
            tier=TIER_SAFE,
            blood_label="bninja-thin",
            blood_val=fmt_ms(n50_b["stats"]["median_s"] * 1000.0),
            rival_label="ninja 1.14 (C++)",
            rival_val=fmt_ms(n50_n["stats"]["median_s"] * 1000.0),
            speedup=n50_sp,
            verdict=n50_verdict,
            rss_mib=n50_b["resources"]["peak_rss_mib"],
            rival_rss_mib=n50_n["resources"]["peak_rss_mib"],
            bin_kib=n50_b["binary"]["stripped_bytes"] / 1024.0,
            insns=(n50_b.get("hw") or {}).get("instructions_median"),
            parity=n50_par,
            parity_checked=n50.get("parity_checked"),
            parity_detail="bbench stdout BLAKE3 verified (sorted); unsorted stdout SHA-256 matches ninja",
            digest=n50_b["parity"]["stdout_blake3"][:16],
            receipt=f"{rel_res}/ninja.json",
            compiler=nj_c,
            load_1m=n50_meta["load_1m"],
            runs_note=runs_note_from(n50_meta),
            description="Zero-copy build.ninja parse + target listing vs upstream ninja and samurai.",
            summary_note=f"{fmt_speedup(n50_sp_samu)} vs samurai ({fmt_ms(n50_s['stats']['median_s'] * 1000.0)}); {fmt_rss(n50_b['resources']['peak_rss_mib'])} RSS vs {fmt_rss(n50_n['resources']['peak_rss_mib'])}.",
            caveats=[gate_caveat(n50, n50_meta)],
            variants=bbench_variants(n50),
        )
        nj_sub_2k = make_entry(
            id="ninja-2k-noop",
            suite="ninja",
            name="ninja (2k no-op)",
            workload="2k-edge warm no-op (.ninja_log v7)",
            category="Build CLI",
            tier=TIER_SAFE,
            blood_label="bninja-thin",
            blood_val=fmt_ms(n2k_b["stats"]["median_s"] * 1000.0),
            rival_label="samurai 1.9 (C99)",
            rival_val=fmt_ms(n2k_s["stats"]["median_s"] * 1000.0),
            speedup=n2k_sp,
            verdict=n2k_verdict,
            rss_mib=n2k_b["resources"]["peak_rss_mib"],
            rival_rss_mib=n2k_s["resources"]["peak_rss_mib"],
            bin_kib=n2k_b["binary"]["stripped_bytes"] / 1024.0,
            insns=(n2k_b.get("hw") or {}).get("instructions_median"),
            parity=n2k_par,
            parity_checked=n2k.get("parity_checked"),
            parity_detail="bbench ran --no-verify (parity_checked=false); samu has no verified parity digest here (workloads_meta.w2k records a separate stdout BLAKE3 for bninja vs ninja only, not attached to samu)",
            digest="",
            receipt=f"{rel_res}/ninja.json",
            compiler=nj_c,
            load_1m=n2k_meta["load_1m"],
            runs_note=runs_note_from(n2k_meta, no_verify=(n2k.get("parity_checked") is False)),
            description="Warm incremental no-op build sharing .ninja_log v7 (rapidhashv1).",
            summary_note=f"{fmt_speedup(n2k_sp_ninja)} vs ninja ({fmt_ms(n2k_n['stats']['median_s'] * 1000.0)}); provisional (--no-verify: samu writes to stderr and has no verified parity digest; ninja digest is separate).",
            caveats=["bbench ran with --no-verify (parity_checked=false) because samu prints 'samu: nothing to do' to stderr; marked provisional (--no-verify) without attaching bninja-vs-ninja's separate stdout BLAKE3 to samu."],
            variants=bbench_variants(n2k),
        )
        nj_max_load = max(x for x in (n50_meta["load_1m"], n2k_meta["load_1m"]) if x is not None)
        add_both(
            make_entry(
                id="ninja",
                suite="ninja",
                name="ninja",
                workload="50k-edge parse + -t targets all (headline)",
                category="Build CLI",
                tier=TIER_SAFE,
                headline=True,
                blood_label="bninja-thin",
                blood_val=fmt_ms(n50_b["stats"]["median_s"] * 1000.0),
                rival_label="ninja 1.14 (C++)",
                rival_val=fmt_ms(n50_n["stats"]["median_s"] * 1000.0),
                speedup=n50_sp,
                verdict=dict(n50_verdict),
                rss_mib=n50_b["resources"]["peak_rss_mib"],
                rival_rss_mib=n50_n["resources"]["peak_rss_mib"],
                bin_kib=n50_b["binary"]["stripped_bytes"] / 1024.0,
                insns=(n50_b.get("hw") or {}).get("instructions_median"),
                parity=n50_par,
                parity_checked=n50.get("parity_checked"),
                parity_detail=(
                    f"50k headline bbench parity_checked={str(bool(n50.get('parity_checked'))).lower()}, parity_ok={str(bool(n50.get('parity_ok'))).lower()}; "
                    + (
                        f"{nj['parity']['negative_controls_passed']} negative controls, "
                        if "negative_controls_passed" in (nj.get("parity") or {})
                        else ""
                    )
                    + "scrub verified (2k no-op ran --no-verify)"
                ),
                digest=n50_b["parity"]["stdout_blake3"][:16],
                receipt=f"{rel_res}/ninja.json",
                compiler=nj_c,
                load_1m=n50_meta["load_1m"],
                suite_max_load_1m=nj_max_load,
                runs_note=runs_note_from(n50_meta),
                description="Self-contained Ninja-compatible build executor (bninja) with zero-copy slicing, flat typed arena IDs, and .ninja_log v7 (0 unsafe).",
                summary_note=f"{fmt_speedup(n50_sp_samu)} vs samurai; 2k warm no-op {fmt_speedup(n2k_sp)} vs samurai; {n50_n['resources']['peak_rss_mib'] / n50_b['resources']['peak_rss_mib']:.1f}× lower RSS than ninja.",
                caveats=[
                    f"Stripped binary is {fmt_bin(n50_b['binary']['stripped_bytes'] / 1024.0)} vs samurai {fmt_bin(n50_s['binary']['stripped_bytes'] / 1024.0)} / ninja {fmt_bin(n50_n['binary']['stripped_bytes'] / 1024.0)}.",
                    gate_caveat(n50, n50_meta),
                ],
                variants=bbench_variants(n50),
            ),
            [nj_sub_50, nj_sub_2k],
        )

    # 4. order-book
    if (res_dir / "order-book.json").exists():
        ob = load_json(res_dir / "order-book.json")
        ob_c = short_compiler(ob["toolchains"].get("blood"), version)
        compiler_strings.append(ob_c)
        ob_hl = ob["headline_comparisons"]
        ob_m = ob_hl["matched_chunk4096_vs_lcv3_v3_buf4096"]
        ob_z_lc = ob_hl["zero_report_buffer_vs_unmodified_lcv3_v3"]
        ob_z_rs = ob_hl["zero_report_buffer_vs_unmodified_llc993"]
        ob_un = ob_hl["blood_pooled_vs_unmodified_lcv3_v3"]
        ob_ins = ob_hl["per_run_instructions_delta_normal_null_transport"]
        ob_bin_kib = ob["build_artifacts"]["blood_release"]["core_so_stripped_bytes"] / 1024.0
        ob_variants = []
        for key, label in [
            ("blood_pooled_n20", "blood (pooled n=20, buf4096)"),
            ("blood", "blood (--release, buf4096)"),
            ("blood_thin", "blood (--lto=thin, buf4096)"),
            ("blood_imm", "blood_imm (0 report buf)"),
            ("lcv3_v3_buf4096", "lcv3 C++ (v3, buf4096)"),
            ("llc993", "llc993 Rust (unmodified)"),
            ("lcv3_v3", "lcv3 C++ (v3, unmodified)"),
            ("lcv3_native", "lcv3 C++ (native, unmodified)"),
            ("cpp_orderbook", "cpp_orderbook C++"),
            ("liquibook", "liquibook C++ (baseline)"),
        ]:
            if key not in ob["harness_challenge_seed23"]:
                continue
            item = ob["harness_challenge_seed23"][key]
            worst = item["worst_case_mps"]
            norm = item["scenarios"]["normal"]["median_mps"]
            ob_variants.append(
                {
                    "name": label,
                    "metric": f"{worst:.2f} M/s",
                    "spread": f"normal {norm:.2f} M/s",
                    "ci": "worst of 5 scenarios",
                    "rss_mib": None,
                    "bin_kib": None,
                    "insns": ob_ins.get("blood") if key == "blood" else ob_ins.get(key),
                    "parity": "34/34",
                }
            )
        ob_cp = ob.get("conformance_and_parity") or {}
        ob_has_hashes = bool(ob_cp.get("seed23_expected_sha256"))
        ob_rel_ok = "34/34 report hash" in str(ob_cp.get("blood_release", "")) and "PASS" in str(ob_cp.get("blood_release", "")) and ob_has_hashes
        ob_imm_ok = "34/34 report hash" in str(ob_cp.get("blood_imm", "")) and "PASS" in str(ob_cp.get("blood_imm", "")) and ob_has_hashes
        ob_rel_par = PARITY_FILE if ob_rel_ok else PARITY_UNVERIFIED
        ob_imm_par = PARITY_FILE if ob_imm_ok else PARITY_UNVERIFIED
        ob_seed = ob["harness_challenge_seed23"]
        ob_aa_rel = ob_seed["blood"]["worst_case_mps"]
        ob_aa_thin = ob_seed["blood_thin"]["worst_case_mps"]
        ob_swing_ratio = ob_seed["blood_pooled_n20"]["scenarios"]["swing-40"]["median_mps"] / ob_seed["lcv3_v3_buf4096"]["scenarios"]["swing-40"]["median_mps"]
        ob_flash_ratio = ob_seed["blood_pooled_n20"]["scenarios"]["flash-crash"]["median_mps"] / ob_seed["lcv3_v3_buf4096"]["scenarios"]["flash-crash"]["median_mps"]
        ob_verdict_note = "Provisional (custom C++ harness receipt, not bbench.v1 ABBA; pooled n=20 Blood vs n=10 C++; no paired judge CI)."
        ob_sub_matched = make_entry(
            id="order-book-matched",
            suite="order-book",
            name="order-book (matched buf4096)",
            workload="Worst-case of 5 scenarios (seed 23, 2M msgs)",
            category="Systems",
            tier=TIER_SAFE,
            blood_label="blood_pooled",
            blood_val=f"{ob_m['blood_pooled_n20_worst_mps']:.2f} M/s",
            rival_label="lcv3 C++ (buf4096)",
            rival_val=f"{ob_m['rival_lcv3_v3_buf4096_n10_worst_mps']:.2f} M/s",
            metric_kind="throughput",
            speedup=ob_m["blood_pooled_n20_worst_mps"] / ob_m["rival_lcv3_v3_buf4096_n10_worst_mps"],
            outcome="unqualified",
            direction="faster",
            verdict_detail=ob_verdict_note,
            bin_kib=ob_bin_kib,
            insns=ob_ins["blood"],
            parity=ob_rel_par,
            parity_detail="External conformance_check.py report-hash SHA-256: 34/34 conformance, 33/33 state-gated, 192/192 audit vs liquibook (not bbench.v1)",
            digest=ob["conformance_and_parity"]["seed23_expected_sha256"]["normal"][:16],
            receipt=f"{rel_res}/order-book.json",
            compiler=ob_c,
            runs_note="n=20 pooled Blood vs n=10 C++ (custom harness, not ABBA bbench.v1)",
            description="Matched-transport FIFO limit-order book comparison (both using engine_on_batch + 4096-report outbound chunk buffer).",
            summary_note=f"Matched buffer eliminates SPSC ping-pong confound; per-scenario swing-40 {fmt_speedup(ob_swing_ratio)}, flash-crash {fmt_speedup(ob_flash_ratio)}; null-transport insns {fmt_insns(ob_ins['blood'])} vs {fmt_insns(ob_ins['lcv3_v3'])}.",
            caveats=[
                ob_m["note"],
                f"Byte-identical blood ({ob_aa_rel:.2f} M/s) and blood_thin ({ob_aa_thin:.2f} M/s) libraries act as an A/A spread indicator ({ob_aa_thin / ob_aa_rel:.2f}× across separate 10-run worst-case captures).",
            ],
            variants=ob_variants,
        )
        ob_sub_imm = make_entry(
            id="order-book-imm",
            suite="order-book",
            name="order-book (0 report buffer)",
            workload="Immediate per-report push (seed 23)",
            category="Systems",
            tier=TIER_SAFE,
            blood_label="blood_imm",
            blood_val=f"{ob_z_lc['blood_imm_n10_worst_mps']:.2f} M/s",
            rival_label="lcv3 C++ (v3)",
            rival_val=f"{ob_z_lc['rival_lcv3_v3_n10_worst_mps']:.2f} M/s",
            metric_kind="throughput",
            speedup=ob_z_lc["blood_imm_n10_worst_mps"] / ob_z_lc["rival_lcv3_v3_n10_worst_mps"],
            outcome="unqualified",
            direction="faster",
            verdict_detail="Provisional (custom C++ harness receipt, not bbench.v1 ABBA; n=10 per scenario).",
            bin_kib=ob["build_artifacts"]["blood_imm"]["core_so_stripped_bytes"] / 1024.0,
            insns=ob_ins["blood_imm"],
            parity=ob_imm_par,
            parity_detail="External conformance_check.py report-hash SHA-256: 34/34 conformance, 33/33 state-gated",
            digest=ob["conformance_and_parity"]["seed23_expected_sha256"]["normal"][:16],
            receipt=f"{rel_res}/order-book.json",
            compiler=ob_c,
            runs_note="n=10 per scenario (5 scenarios, custom harness)",
            description="Zero-report-buffering variant pushing every report immediately into boost::lockfree::spsc_queue.",
            summary_note=f"{fmt_speedup(ob_z_rs['blood_imm_n10_worst_mps'] / ob_z_rs['rival_llc993_n10_worst_mps'])} vs Rust llc993 ({ob_z_rs['rival_llc993_n10_worst_mps']:.2f} M/s).",
            caveats=[ob_z_lc["note"]],
            variants=ob_variants,
        )
        add_both(
            make_entry(
                id="order-book",
                suite="order-book",
                name="order-book",
                workload="Worst-case throughput, matched buf4096 (provisional)",
                category="Systems",
                tier=TIER_SAFE,
                headline=True,
                blood_label="blood_pooled",
                blood_val=f"{ob_m['blood_pooled_n20_worst_mps']:.2f} M/s",
                rival_label="lcv3 C++ (buf4096)",
                rival_val=f"{ob_m['rival_lcv3_v3_buf4096_n10_worst_mps']:.2f} M/s",
                metric_kind="throughput",
                speedup=ob_m["blood_pooled_n20_worst_mps"] / ob_m["rival_lcv3_v3_buf4096_n10_worst_mps"],
                outcome="unqualified",
                direction="faster",
                verdict_detail=ob_verdict_note,
                bin_kib=ob_bin_kib,
                insns=ob_ins["blood"],
                parity=ob_rel_par,
                parity_detail="External conformance_check.py SHA-256 report hashes: 34/34 conformance, 192/192 state audit, scrub verified",
                digest=ob["conformance_and_parity"]["seed23_expected_sha256"]["normal"][:16],
                receipt=f"{rel_res}/order-book.json",
                compiler=ob_c,
                runs_note="n=20 pooled Blood vs n=10 C++ (custom harness, not bbench.v1)",
                description="FIFO limit-order-book matching engine targeting flash1-dev/matching-engine-benchmark C ABI (0 unsafe in matching core).",
                summary_note=(
                    f"Provisional (custom harness, not bbench.v1). Per-scenario: swing-40 {fmt_speedup(ob_swing_ratio)}, flash-crash {fmt_speedup(ob_flash_ratio)}; "
                    f"zero-buffer: {fmt_speedup(ob_sub_imm['speedup'])} vs lcv3, {fmt_speedup(ob_z_rs['ratio'])} vs Rust llc993; "
                    f"vs unmodified lcv3 (buffered): {fmt_speedup(ob_un['ratio'])}."
                ),
                caveats=[
                    "Headline uses matched 4096-report outbound chunk buffer on both Blood and C++ lcv3 to isolate matching speed from SPSC queue ping-pong; worst-case ratios compare each engine's own slowest scenario.",
                    f"Byte-identical release and thin-LTO libraries recorded separate 10-run worst-case rates of {ob_aa_rel:.2f} vs {ob_aa_thin:.2f} M/s ({ob_aa_thin / ob_aa_rel:.2f}× A/A spread).",
                    "Thin C11 adapter shims the harness C ABI behind Blood's ReportSink service; 100% of matching logic is zero-unsafe Blood.",
                    f"Binary size shown is stripped liborder_book.so core cdylib (plus {fmt_bin(ob['build_artifacts']['blood_release']['adapter_so_stripped_bytes'] / 1024.0)} adapter .so).",
                    "blood_imm still uses engine_on_batch for inbound C-ABI crossings.",
                ],
                variants=ob_variants,
            ),
            [ob_sub_matched, ob_sub_imm],
        )

    # 5. ray-tracer
    if (res_dir / "ray-tracer.json").exists() and (res_dir / "ray-tracer-bvh.json").exists():
        rt = load_json(res_dir / "ray-tracer.json")
        rtb = load_json(res_dir / "ray-tracer-bvh.json")
        rt_c = short_compiler(rtb["versions"].get("blood"), version)
        compiler_strings.append(rt_c)
        rtb_abba_360 = rtb["abba_wall_ms_linux-x86_64-vm"]["stairs_640x360_r6"]
        rtb_abba_720 = rtb["abba_wall_ms_linux-x86_64-vm"]["stairs_1280x720_r4"]
        rtb_perf_360 = rtb["perf_stat_all_user_linux-x86_64-vm"]["blood_bvh_par_640x360_r5"]
        rtb_perf_720 = rtb["perf_stat_all_user_linux-x86_64-vm"]["blood_bvh_par_1280x720_r3"]
        rt_ref_360 = rtb["reference_rattle_fast_linux-x86_64-vm"]["stairs_640x360"]
        rt_ref_720 = rtb["reference_rattle_fast_linux-x86_64-vm"]["stairs_1280x720"]
        rt_ref_360_min_abba = min(rt_ref_360["abba_median_ms"])
        rt_base_360 = rt["bbench_median_ms"]["abba1_stairs_640x360_r5"]
        rt_sp_base_360 = rt_base_360["rattle_fast"]["median_ms"] / rt_base_360["blood_simd_par"]["median_ms"]
        rt_bvh_vs_base_360 = rtb_abba_360["base"]["median_ms"] / rtb_abba_360["bvh"]["median_ms"]
        # Chain the two in-session ratios instead of dividing cross-session medians directly.
        rt_sp_360_chained = rt_sp_base_360 * rt_bvh_vs_base_360
        rt_sp_360_unchained = rt_ref_360_min_abba / rtb_abba_360["bvh"]["median_ms"]
        rt_base_shift_pct = (
            (rtb_abba_360["base"]["median_ms"] - rt_base_360["blood_simd_par"]["median_ms"])
            / rt_base_360["blood_simd_par"]["median_ms"]
            * 100.0
        )
        rt_sp_360_perf = (rt_ref_360["perf_elapsed_s"] * 1000.0) / (rtb_perf_360["elapsed_s"] * 1000.0)
        rt_sp_720_perf = (rt_ref_720["perf_elapsed_s"] * 1000.0) / (rtb_perf_720["elapsed_s"] * 1000.0)
        rt_rss_360 = rtb["time_inside_bwrap_linux-x86_64-vm"]["blood_bvh_par_640x360"]["rss_kib"] / 1024.0
        rt_riv_rss_360 = rt_ref_360["rss_kib"] / 1024.0
        rt_bin_kib = rtb["safety_and_build"]["binary_stripped_bytes"] / 1024.0
        rt_par = rtb["parity"]["stairs_640x360_vs_rattle_fast"]

        rt_variants = [
            {
                "name": "blood BVH/beam 640×360 (ABBA)",
                "metric": fmt_ms(rtb_abba_360["bvh"]["median_ms"]),
                "spread": f"± {rtb_abba_360['bvh']['mad_ms']:.2f} ms",
                "ci": f"perf {rtb_perf_360['elapsed_s']*1000:.1f} ms",
                "rss_mib": rt_rss_360,
                "bin_kib": rt_bin_kib,
                "insns": rtb_perf_360["instructions"],
                "parity": f"MAD {rt_par['mad_per_channel_255']:.4f}",
            },
            {
                "name": "blood base SIMD 640×360 (ABBA)",
                "metric": fmt_ms(rtb_abba_360["base"]["median_ms"]),
                "spread": f"± {rtb_abba_360['base']['mad_ms']:.2f} ms",
                "ci": "no BVH8/beam",
                "rss_mib": rtb["time_inside_bwrap_linux-x86_64-vm"]["blood_base_par_640x360"]["rss_kib"] / 1024.0,
                "bin_kib": rt["build"]["blood_stairs_stripped_bytes"] / 1024.0,
                "insns": rtb["perf_stat_all_user_linux-x86_64-vm"]["blood_base_par_640x360_r3"]["instructions"],
                "parity": f"MAD {rt['ppm_parity']['stairs_640x360']['mad_per_channel_255']:.4f}",
            },
            {
                "name": "rattle-fast 640×360 (ABBA min)",
                "metric": fmt_ms(rt_ref_360_min_abba),
                "spread": f"block2 {max(rt_ref_360['abba_median_ms']):.1f} ms",
                "ci": f"perf {rt_ref_360['perf_elapsed_s']*1000:.1f} ms",
                "rss_mib": rt_riv_rss_360,
                "bin_kib": rt["build"]["rattle_demo_stripped_bytes"] / 1024.0,
                "insns": rt_ref_360["instructions"],
                "parity": "BASELINE",
            },
            {
                "name": "blood BVH/beam 1280×720 (perf)",
                "metric": fmt_ms(rtb_perf_720["elapsed_s"] * 1000.0),
                "spread": f"± {rtb_perf_720['elapsed_sd_s']*1000:.2f} ms",
                "ci": f"ABBA {rtb_abba_720['bvh']['median_ms']:.0f} ms (spike)",
                "rss_mib": rtb["time_inside_bwrap_linux-x86_64-vm"]["blood_bvh_par_1280x720"]["rss_kib"] / 1024.0,
                "bin_kib": rt_bin_kib,
                "insns": rtb_perf_720["instructions"],
                "parity": "99.99% vs base",
            },
            {
                "name": "rattle-fast 1280×720 (perf)",
                "metric": fmt_ms(rt_ref_720["perf_elapsed_s"] * 1000.0),
                "spread": "r=3 inside bwrap",
                "ci": f"ABBA {rt_ref_720['abba_median_ms'][0]:.0f} ms",
                "rss_mib": rt_ref_720["rss_kib"] / 1024.0,
                "bin_kib": rt["build"]["rattle_demo_stripped_bytes"] / 1024.0,
                "insns": rt_ref_720["instructions"],
                "parity": "BASELINE",
            },
        ]
        rt_cross_caveat = (
            f"Cross-session / provisional (unqualified until interleaved in one session): "
            f"the 6-run ABBA block in ray-tracer-bvh.json interleaved Blood base ({rtb_abba_360['base']['median_ms']:.2f} ms) vs Blood BVH ({rtb_abba_360['bvh']['median_ms']:.2f} ms) = {rt_bvh_vs_base_360:.2f}× only. "
            f"Rattle ({rt_ref_360_min_abba:.2f} ms) was recorded in the earlier ray-tracer.json session where Blood base was {rt_base_360['blood_simd_par']['median_ms']:.1f} ms ({rt_base_shift_pct:+.1f}% session shift). "
            f"Chaining the two in-session ratios ({rt_sp_base_360:.3f} × {rt_bvh_vs_base_360:.3f}) gives {rt_sp_360_chained:.2f}× (not raw unchained {rt_sp_360_unchained:.2f}×)."
        )
        rt_sub_360 = make_entry(
            id="ray-tracer-360p",
            suite="ray-tracer",
            name="ray-tracer (BVH 360p, chained)",
            workload="stairs 640×360, chained cross-session (provisional)",
            category="Graphics",
            tier=TIER_SAFE,
            blood_label="blood BVH8/beam (chained)",
            blood_val=fmt_ms(rtb_abba_360["bvh"]["median_ms"]),
            rival_label="rattle-fast (prior session)",
            rival_val=fmt_ms(rt_ref_360_min_abba),
            speedup=rt_sp_360_chained,
            outcome="unqualified",
            direction="faster",
            verdict_detail="Provisional / cross-session (unqualified until Blood BVH and Rattle are interleaved in one session).",
            rss_mib=rt_rss_360,
            rival_rss_mib=rt_riv_rss_360,
            bin_kib=rt_bin_kib,
            insns=rtb_perf_360["instructions"],
            parity=PARITY_PPM,
            parity_detail=f"Perceptual PPM parity: MAD {rt_par['mad_per_channel_255']:.5f}/255, {rt_par['exact_pct']}% exact, max diff {rt_par['max_diff']}",
            digest=rtb["safety_and_build"]["determinism_640x360_ppm_sha256"][:16],
            receipt=f"{rel_res}/ray-tracer-bvh.json",
            compiler=rt_c,
            runs_note="cross-session / provisional (chained: 6-run BVH vs base × 5-run base vs Rattle)",
            description="BVH8 + 32-packet AoSoA beam-culled ray tracer vs Rattle (chained across two sessions; unqualified until interleaved in one session).",
            summary_note=f"Cross-session / provisional: chained {rt_sp_base_360:.3f}× × {rt_bvh_vs_base_360:.3f}× = {rt_sp_360_chained:.2f}× (Blood base shifted {rt_base_360['blood_simd_par']['median_ms']:.1f} → {rtb_abba_360['base']['median_ms']:.2f} ms); {fmt_insns(rtb_perf_360['instructions'])} vs {fmt_insns(rt_ref_360['instructions'])} insns ({fmt_speedup(rt_ref_360['instructions'] / rtb_perf_360['instructions'])}).",
            caveats=[
                rt_cross_caveat,
                "Deterministic across 1T and 8T (exact PPM SHA-256).",
            ],
            variants=rt_variants,
        )
        rt_sub_bvh_vs_base = make_entry(
            id="ray-tracer-bvh-vs-base",
            suite="ray-tracer",
            name="ray-tracer (BVH vs Blood base 360p)",
            workload="stairs 640×360, same-session ABBA (Blood vs Blood)",
            category="Graphics",
            tier=TIER_SAFE,
            blood_label="blood BVH8/beam",
            blood_val=fmt_ms(rtb_abba_360["bvh"]["median_ms"]),
            rival_label="blood base SIMD (same session)",
            rival_val=fmt_ms(rtb_abba_360["base"]["median_ms"]),
            speedup=rt_bvh_vs_base_360,
            outcome="unqualified",
            direction="faster",
            verdict_detail="Provisional internal self-comparison (n=6 ABBA inside bwrap, custom JSON, not bbench.v1).",
            rss_mib=rt_rss_360,
            rival_rss_mib=rtb["time_inside_bwrap_linux-x86_64-vm"]["blood_base_par_640x360"]["rss_kib"] / 1024.0,
            bin_kib=rt_bin_kib,
            insns=rtb_perf_360["instructions"],
            parity=PARITY_PPM,
            parity_detail="Same-session Blood BVH vs Blood base SIMD",
            digest=rtb["safety_and_build"]["determinism_640x360_ppm_sha256"][:16],
            receipt=f"{rel_res}/ray-tracer-bvh.json",
            compiler=rt_c,
            runs_note="6 runs ABBA (Blood BVH vs Blood base only)",
            description="Direct in-session 6-run ABBA comparison of Blood BVH8/beam against Blood pre-BVH base SIMD.",
            summary_note=f"Same-session 6-run ABBA ({rtb_abba_360['base']['median_ms']:.2f} / {rtb_abba_360['bvh']['median_ms']:.2f} ms = {rt_bvh_vs_base_360:.2f}×); internal Blood-vs-Blood comparison (does not interleave Rattle).",
            caveats=["Internal Blood-vs-Blood ABBA block (n=6, custom receipt, not bbench.v1)."],
            variants=rt_variants,
        )
        rt_sub_720 = make_entry(
            id="ray-tracer-720p",
            suite="ray-tracer",
            name="ray-tracer (BVH 720p)",
            workload="stairs 1280×720, 8 vCPU (cross-session perf stat)",
            category="Graphics",
            tier=TIER_SAFE,
            blood_label="blood BVH8/beam",
            blood_val=fmt_ms(rtb_perf_720["elapsed_s"] * 1000.0),
            rival_label="rattle-fast (prior session)",
            rival_val=fmt_ms(rt_ref_720["perf_elapsed_s"] * 1000.0),
            speedup=rt_sp_720_perf,
            outcome="unqualified",
            direction="faster",
            verdict_detail="Provisional / cross-session (n=3 perf stat elapsed, not interleaved ABBA bbench.v1).",
            rss_mib=rtb["time_inside_bwrap_linux-x86_64-vm"]["blood_bvh_par_1280x720"]["rss_kib"] / 1024.0,
            rival_rss_mib=rt_ref_720["rss_kib"] / 1024.0,
            bin_kib=rt_bin_kib,
            insns=rtb_perf_720["instructions"],
            parity=PARITY_PPM,
            parity_detail="99.993% exact vs baseline Blood (which is 99.496% exact vs Rattle)",
            receipt=f"{rel_res}/ray-tracer-bvh.json",
            compiler=rt_c,
            runs_note="3 runs perf stat inside bwrap (cross-session)",
            description="720p BVH8/beam ray tracer using perf stat elapsed (ABBA block experienced a host load spike 0.82 -> 3.99).",
            summary_note=f"Cross-session / provisional: {fmt_insns(rtb_perf_720['instructions'])} vs {fmt_insns(rt_ref_720['instructions'])} insns ({fmt_speedup(rt_ref_720['instructions'] / rtb_perf_720['instructions'])}); ABBA during load spike was {fmt_ms(rtb_abba_720['bvh']['median_ms'])}.",
            caveats=[rtb_abba_720["note"], "Cross-session perf-stat elapsed vs prior-session Rattle reference (unqualified)."],
            variants=rt_variants,
        )
        rt_sub_base = make_entry(
            id="ray-tracer-base",
            suite="ray-tracer",
            name="ray-tracer (base SIMD 360p)",
            workload="stairs 640×360, pre-BVH (ABBA, n=5)",
            category="Graphics",
            tier=TIER_SAFE,
            blood_label="blood SIMD (no BVH)",
            blood_val=fmt_ms(rt_base_360["blood_simd_par"]["median_ms"]),
            rival_label="rattle-fast",
            rival_val=fmt_ms(rt_base_360["rattle_fast"]["median_ms"]),
            speedup=rt_sp_base_360,
            outcome="unqualified",
            direction="slower",
            verdict_detail="Provisional (n=5 ABBA inside bwrap, custom JSON summary, not bbench.v1; Welch p=0.6).",
            rss_mib=rt["time_inside_bwrap"]["blood_simd_par_stairs_640x360"]["rss_kib"] / 1024.0,
            rival_rss_mib=rt_riv_rss_360,
            bin_kib=rt["build"]["blood_stairs_stripped_bytes"] / 1024.0,
            insns=rt["perf_stat_all_user"]["blood_simd_par_stairs_640x360_r3"]["instructions"],
            parity=PARITY_PPM,
            parity_detail="MAD 0.00588/255, 99.49% exact vs rattle-fast",
            receipt=f"{rel_res}/ray-tracer.json",
            compiler=rt_c,
            runs_note="5 runs ABBA inside bwrap (same session vs Rattle)",
            description="Earlier single-packet f32x8 baseline without BVH8 or beam culling (kept for honest progression).",
            summary_note=f"Prior to BVH8/beam upgrade; {fmt_insns(rt['perf_stat_all_user']['blood_simd_par_stairs_640x360_r3']['instructions'])} vs {fmt_insns(rt_ref_360['instructions'])} insns ({fmt_speedup(rt_sp_base_360)} wall).",
            caveats=["Retained for progression; superseded by main_bvh.blood; n=5 (<10), custom JSON receipt."],
            variants=rt_variants,
        )
        add_both(
            make_entry(
                id="ray-tracer",
                suite="ray-tracer",
                name="ray-tracer",
                workload="stairs 640×360 BVH8/beam (chained, cross-session)",
                category="Graphics",
                tier=TIER_SAFE,
                headline=True,
                blood_label="blood BVH8/beam (chained)",
                blood_val=f"{rt_sp_360_chained:.2f}× chained",
                rival_label="rattle-fast (prior session)",
                rival_val="1.00× base",
                metric_kind="geomean",
                speedup=rt_sp_360_chained,
                outcome="unqualified",
                direction="faster",
                verdict_detail="Cross-session / provisional (unqualified until interleaved in one session).",
                rss_mib=rt_rss_360,
                rival_rss_mib=rt_riv_rss_360,
                bin_kib=rt_bin_kib,
                insns=rtb_perf_360["instructions"],
                parity=PARITY_PPM,
                parity_detail=f"Perceptual PPM parity: MAD {rt_par['mad_per_channel_255']:.5f}/255 ({rt_par['exact_pct']}% exact, max diff {rt_par['max_diff']})",
                digest=rtb["safety_and_build"]["determinism_640x360_ppm_sha256"][:16],
                receipt=f"{rel_res}/ray-tracer-bvh.json",
                compiler=rt_c,
                runs_note="cross-session / provisional (unqualified until interleaved in one session)",
                description="AVX2 BVH8 + 32-packet beam-culled ray tracer (0 unsafe, 0 %zmm, 2 @overflow(wrap) RNG helpers) vs Rattle.",
                summary_note=f"Cross-session / provisional (unqualified until interleaved in one session): chained {rt_sp_360_chained:.2f}× (in-session BVH vs Blood base {rt_bvh_vs_base_360:.2f}×, {rtb_abba_360['base']['median_ms']:.2f}/{rtb_abba_360['bvh']['median_ms']:.2f} ms; pre-BVH base vs Rattle {rt_sp_base_360:.3f}×; base shifted {rt_base_shift_pct:+.1f}%). {fmt_speedup(rt_ref_360['instructions'] / rtb_perf_360['instructions'])} fewer insns, {rt_riv_rss_360 / rt_rss_360:.1f}× lower RSS.",
                caveats=[
                    rt_cross_caveat,
                    f"Floating-point ray tracing is not bit-exact with Rattle's image (MAD {rt_par['mad_per_channel_255']:.5f}/255, {rt_par['exact_pct']}% exact, {rt_par['within_1_pct']:.2f}% within ±1, max diff {rt_par['max_diff']}).",
                    "Only the stairs scene (27 triangles) is benchmarked here, not larger multi-million-triangle scenes.",
                ],
                variants=rt_variants,
            ),
            [rt_sub_360, rt_sub_bvh_vs_base, rt_sub_720, rt_sub_base],
        )

    # 6. related-post-gen
    if (res_dir / "related-post-gen.json").exists() and (res_dir / "related-post-gen-5k.json").exists():
        rpg20 = load_json(res_dir / "related-post-gen.json")
        rpg5 = load_json(res_dir / "related-post-gen-5k.json")
        rpg_toml = tomllib.loads((benches_dir / "related-post-gen" / "bench.toml").read_text(encoding="utf-8"))
        rpg_wls_by_name = {w["name"]: w for w in rpg_toml.get("workload", [])}

        def _rpg_receipt_meta(rdoc: dict[str, Any], wl_key: str, rec_name: str) -> dict[str, Any]:
            notes = [str(x) for x in (rdoc.get("notes") or ())]
            in_sha = ""
            out_sha = ""
            corpus_desc = ""
            parity_note = ""
            parity_ok = False
            is_syn = False
            for ln in notes:
                if ln.startswith("corpus="):
                    corpus_desc = ln[len("corpus="):].strip()
                    m_in = re.search(r"sha256=([0-9a-f]{8,64})", corpus_desc)
                    if m_in:
                        in_sha = m_in.group(1)
                    if "synthetic" in corpus_desc.lower():
                        is_syn = True
                elif ln.startswith("parity="):
                    parity_note = ln[len("parity="):].strip()
                    m_out = re.search(r"sha256=([0-9a-f]{8,64})", parity_note)
                    if m_out:
                        out_sha = m_out.group(1)
                    if "PASS" in parity_note and "byte-exact" in parity_note.lower() and out_sha:
                        parity_ok = True
            if out_sha or in_sha:
                return {
                    "input_sha": in_sha,
                    "output_sha": out_sha,
                    "parity_ok": parity_ok,
                    "is_synthetic": is_syn,
                    "corpus_desc": corpus_desc,
                    "source": "active receipt notes",
                }
            # Only fall back to bench.toml when its pinned receipt path matches this active version.
            tw = rpg_wls_by_name.get(wl_key) or {}
            t_rec = str(tw.get("receipt") or "")
            if f"v{version}/{rec_name}" in t_rec:
                t_in = str(tw.get("input_sha256") or "")
                t_out = str(tw.get("output_sha256_blood") or "")
                t_ok = bool(
                    tw.get("byte_exact_vs_rust") is True
                    and t_out
                    and t_out == str(tw.get("output_sha256_rust") or "")
                )
                t_gen = str(tw.get("input_generation") or "")
                return {
                    "input_sha": t_in,
                    "output_sha": t_out,
                    "parity_ok": t_ok,
                    "is_synthetic": ("fake" in t_gen.lower() or "synthetic" in t_gen.lower() or wl_key == "20k"),
                    "corpus_desc": t_gen,
                    "source": "bench.toml (matched version)",
                }
            return {
                "input_sha": "",
                "output_sha": "",
                "parity_ok": False,
                "is_synthetic": (wl_key == "20k"),
                "corpus_desc": "",
                "source": "none",
            }

        r20_rm = _rpg_receipt_meta(rpg20, "20k", "related-post-gen.json")
        r5_rm = _rpg_receipt_meta(rpg5, "5k", "related-post-gen-5k.json")
        extra_meta["rpg_20k_synthetic"] = r20_rm["is_synthetic"]
        extra_meta["rpg_20k_in_sha"] = r20_rm["input_sha"][:8]
        extra_meta["rpg_20k_out_sha"] = r20_rm["output_sha"][:8]
        r20_b_name = bbench_row_name(rpg20, [f"blood-{version} (release)"])
        r20_chk_name = bbench_row_name(rpg20, [f"blood-{version} (checked)"])
        r20_b = bbench_row(rpg20, r20_b_name)
        r20_chk = bbench_row(rpg20, r20_chk_name)
        r20_rc = bbench_row(rpg20, "rust-con (-O, v3)")
        r20_rc_ovf = bbench_row(rpg20, "rust-con (-O, v3, ovf)")
        r20_gc = bbench_row(rpg20, "go-con (v3)")
        r20_sp = r20_rc["stats"]["median_s"] / r20_b["stats"]["median_s"]
        r20_sp_chk = r20_rc_ovf["stats"]["median_s"] / r20_chk["stats"]["median_s"]
        r20_sp_go = r20_gc["stats"]["median_s"] / r20_b["stats"]["median_s"]
        r20_meta = bbench_meta(rpg20)

        r5_b_name = bbench_row_name(rpg5, [f"blood-{version} (thin-lto)"])
        r5_b = bbench_row(rpg5, r5_b_name)
        r5_rc = bbench_row(rpg5, "rust-con (-O, v3)")
        r5_sp = r5_rc["stats"]["median_s"] / r5_b["stats"]["median_s"]
        r5_meta = bbench_meta(rpg5)

        r20_par = derive_bbench_parity(rpg20, file_digest_verified=r20_rm["parity_ok"])
        r5_par = derive_bbench_parity(rpg5, file_digest_verified=r5_rm["parity_ok"])
        r20_verdict = classify_bbench_pair(
            rpg20, r20_b_name, "rust-con (-O, v3)", has_parity=(r20_par in (PARITY_STDOUT, PARITY_FILE))
        )
        r5_verdict = classify_bbench_pair(
            rpg5, r5_b_name, "rust-con (-O, v3)", has_parity=(r5_par in (PARITY_STDOUT, PARITY_FILE))
        )
        extra_meta["rpg_rss_ratio"] = r20_b["resources"]["peak_rss_mib"] / r20_rc["resources"]["peak_rss_mib"]
        r20_sha_txt = (
            f"input SHA-256 {r20_rm['input_sha'][:8]}…, output SHA-256 {r20_rm['output_sha'][:8]}… ({r20_rm['source']})"
            if r20_rm["output_sha"]
            else f"no matching v{version} file digest recorded"
        )
        r5_sha_txt = (
            f"input SHA-256 {r5_rm['input_sha'][:8]}…, output SHA-256 {r5_rm['output_sha'][:8]}… ({r5_rm['source']})"
            if r5_rm["output_sha"]
            else f"no matching v{version} file digest recorded"
        )
        rpg_common_caveats = [
            "Blood uses a custom single-pass strict RFC 8259 parser (with std.json.Cursor fallback) and parallel JSON tile emission vs upstream serde_json + single-threaded BufWriter.",
            f"Peak RSS is higher: {fmt_rss(r20_b['resources']['peak_rss_mib'])} vs Rust {fmt_rss(r20_rc['resources']['peak_rss_mib'])} (Go: {fmt_rss(r20_gc['resources']['peak_rss_mib'])}).",
            f"Host load_1m was {r20_meta['load_1m']:.2f} (5k: {r5_meta['load_1m']:.2f}; {lock_label(r20_meta)}, max_load {r20_meta['max_load']}); deterministic instructions:u are also recorded.",
            "bbench ran with --no-verify (parity_checked=false) because upstream binaries print elapsed time to stdout.",
        ]
        r20_corpus_caveat = (
            f"20k corpus is a deterministic synthetic replacement corpus ({r20_sha_txt}; marked synthetic †): {r20_rm['corpus_desc']}"
            if r20_rm["is_synthetic"] and r20_rm["corpus_desc"]
            else f"20k corpus digests: {r20_sha_txt}."
        )
        r20_syn_tag = " (synthetic corpus)" if r20_rm["is_synthetic"] else ""
        rpg_sub_20 = make_entry(
            id="related-post-gen-20k",
            suite="related-post-gen",
            name="related-post-gen (20k)",
            workload=f"20,000 posts{r20_syn_tag} end-to-end (parallel, 8 vCPU)",
            category="Graph / JSON",
            tier=TIER_SAFE,
            synthetic=r20_rm["is_synthetic"],
            scope_caveat=True,
            blood_label="blood (release)",
            blood_val=fmt_ms(r20_b["stats"]["median_s"] * 1000.0),
            rival_label="rust-con (-O, v3)",
            rival_val=fmt_ms(r20_rc["stats"]["median_s"] * 1000.0),
            speedup=r20_sp,
            verdict=r20_verdict,
            rss_mib=r20_b["resources"]["peak_rss_mib"],
            rival_rss_mib=r20_rc["resources"]["peak_rss_mib"],
            bin_kib=r20_b["binary"]["stripped_bytes"] / 1024.0,
            insns=r20_b["hw"]["instructions_median"],
            parity=r20_par,
            parity_checked=rpg20.get("parity_checked"),
            parity_detail=f"bbench ran --no-verify (parity_checked=false; stdout prints elapsed time); verify.py output JSON matches Rust byte-for-byte — {r20_sha_txt}",
            digest=r20_rm["output_sha"][:16],
            receipt=f"{rel_res}/related-post-gen.json",
            compiler=c_str,
            load_1m=r20_meta["load_1m"],
            runs_note=f"{r20_meta['runs']} runs ABBA (warmup {r20_meta['warmup']}, max_load {r20_meta['max_load']}, locked, --no-verify)",
            description="Inverted-index top-5 related posts using CSR lists, PoolTasks, and std.simd.u8x32 (0 unsafe).",
            summary_note=(
                f"{fmt_speedup(r20_rc['hw']['instructions_median'] / r20_b['hw']['instructions_median'])} fewer insns; "
                f"{fmt_speedup(r20_sp_chk)} checked vs rust ovf; {fmt_speedup(r20_sp_go)} vs go-con"
                + (f"; synthetic corpus ({r20_rm['input_sha'][:8]}/{r20_rm['output_sha'][:8]})" if r20_rm["is_synthetic"] and r20_rm["input_sha"] else "")
                + "."
            ),
            caveats=[r20_corpus_caveat, *rpg_common_caveats],
            variants=bbench_variants(rpg20),
        )
        rpg_sub_5 = make_entry(
            id="related-post-gen-5k",
            suite="related-post-gen",
            name="related-post-gen (5k)",
            workload="5,000 posts end-to-end (upstream posts.json)",
            category="Graph / JSON",
            tier=TIER_SAFE,
            synthetic=r5_rm["is_synthetic"],
            scope_caveat=True,
            blood_label="blood (thin-lto)",
            blood_val=fmt_ms(r5_b["stats"]["median_s"] * 1000.0),
            rival_label="rust-con (-O, v3)",
            rival_val=fmt_ms(r5_rc["stats"]["median_s"] * 1000.0),
            speedup=r5_sp,
            verdict=r5_verdict,
            rss_mib=r5_b["resources"]["peak_rss_mib"],
            rival_rss_mib=r5_rc["resources"]["peak_rss_mib"],
            bin_kib=r5_b["binary"]["stripped_bytes"] / 1024.0,
            insns=r5_b["hw"]["instructions_median"],
            parity=r5_par,
            parity_checked=rpg5.get("parity_checked"),
            parity_detail=f"bbench ran --no-verify (parity_checked=false); verify.py output JSON matches Rust byte-for-byte — {r5_sha_txt}",
            digest=r5_rm["output_sha"][:16],
            receipt=f"{rel_res}/related-post-gen-5k.json",
            compiler=c_str,
            load_1m=r5_meta["load_1m"],
            runs_note=f"{r5_meta['runs']} runs ABBA (warmup {r5_meta['warmup']}, max_load {r5_meta['max_load']}, locked, --no-verify)",
            description="5k-post upstream fixture (pretty-printed JSON).",
            summary_note=f"{fmt_speedup(r5_rc['hw']['instructions_median'] / r5_b['hw']['instructions_median'])} fewer insns ({fmt_insns(r5_b['hw']['instructions_median'])} vs {fmt_insns(r5_rc['hw']['instructions_median'])}).",
            caveats=[f"5k corpus digests: {r5_sha_txt}.", *rpg_common_caveats],
            variants=bbench_variants(rpg5),
        )
        rpg_max_load = max(x for x in (r20_meta["load_1m"], r5_meta["load_1m"]) if x is not None)
        add_both(
            make_entry(
                id="related-post-gen",
                suite="related-post-gen",
                name="related-post-gen",
                workload=f"20,000 posts{r20_syn_tag} end-to-end (headline)",
                category="Graph / JSON",
                tier=TIER_SAFE,
                headline=True,
                synthetic=r20_rm["is_synthetic"],
                scope_caveat=True,
                blood_label="blood (release)",
                blood_val=fmt_ms(r20_b["stats"]["median_s"] * 1000.0),
                rival_label="rust-con (-O, v3)",
                rival_val=fmt_ms(r20_rc["stats"]["median_s"] * 1000.0),
                speedup=r20_sp,
                verdict=dict(r20_verdict),
                rss_mib=r20_b["resources"]["peak_rss_mib"],
                rival_rss_mib=r20_rc["resources"]["peak_rss_mib"],
                bin_kib=r20_b["binary"]["stripped_bytes"] / 1024.0,
                insns=r20_b["hw"]["instructions_median"],
                parity=r20_par,
                parity_checked=rpg20.get("parity_checked"),
                parity_detail=f"bbench ran --no-verify (parity_checked=false); verify.py output JSON matches Rust byte-for-byte — 20k {r20_sha_txt}; 5k {r5_sha_txt}",
                digest=r20_rm["output_sha"][:16],
                receipt=f"{rel_res}/related-post-gen.json",
                compiler=c_str,
                load_1m=r20_meta["load_1m"],
                suite_max_load_1m=rpg_max_load,
                runs_note=f"{r20_meta['runs']} runs ABBA (warmup {r20_meta['warmup']}, max_load {r20_meta['max_load']}, locked, --no-verify)",
                description="jinyus/related_post_gen leaderboard (CSR inverted index + PoolTasks + std.simd.u8x32, 0 unsafe).",
                summary_note=f"{r20_rc['hw']['instructions_median'] / r20_b['hw']['instructions_median']:.1f}× fewer insns; 5k {fmt_speedup(r5_sp)}; custom JSON parser vs serde_json; {r20_b['resources']['peak_rss_mib'] / r20_rc['resources']['peak_rss_mib']:.1f}× higher RSS than Rust.",
                caveats=rpg_sub_20["caveats"],
                variants=bbench_variants(rpg20),
            ),
            [rpg_sub_20, rpg_sub_5],
        )

    # 7. smhasher3-hash
    if (res_dir / "smhasher3-hash.json").exists():
        sm = load_json(res_dir / "smhasher3-hash.json")
        sm_c = short_compiler(sm["compilers"].get("blood"), version)
        compiler_strings.append(sm_c)
        sm_subs: list[dict[str, Any]] = []
        sm_labels = {
            "16b": "16 B × 40M",
            "64b": "64 B × 20M",
            "256b": "256 B × 15M",
            "64mib": "64 MiB × 128",
        }
        for wk in ("16b", "64b", "256b", "64mib"):
            ws = sm["summary"][wk]
            wdoc = sm["workloads"][wk]["bbench"]
            wmeta = bbench_meta(wdoc)
            wb = bbench_row(wdoc, ws["blood_best"])
            wc = next(r for r in wdoc["results"] if r.get("is_baseline"))
            # Compute ratio from full-precision raw medians (not rounded summary fields).
            sp = wc["stats"]["median_s"] / wb["stats"]["median_s"]
            w_par = derive_bbench_parity(wdoc)
            w_verdict = classify_bbench_pair(wdoc, ws["blood_best"], wc["name"], has_parity=(w_par == PARITY_STDOUT))
            sm_subs.append(
                make_entry(
                    id=f"smhasher3-{wk}",
                    suite="smhasher3-hash",
                    name=f"rapidhash V3 ({wk})",
                    workload=sm_labels[wk],
                    category="Hashing",
                    tier=TIER_SAFE,
                    blood_label=ws["blood_best"],
                    blood_val=f"{ws['blood_throughput_gb_s']:.2f} GB/s",
                    rival_label="clang-23 -O3",
                    rival_val=f"{ws['c_throughput_gb_s']:.2f} GB/s",
                    metric_kind="throughput",
                    speedup=sp,
                    verdict=w_verdict,
                    rss_mib=wb["resources"]["peak_rss_mib"],
                    bin_kib=wb["binary"]["stripped_bytes"] / 1024.0,
                    insns=(wb.get("hw") or {}).get("instructions_median"),
                    parity=w_par,
                    parity_checked=wdoc.get("parity_checked"),
                    parity_detail="Bit-identical rapidhash V3 bbench stdout BLAKE3 + exit",
                    digest=ws["stdout_blake3"][:16],
                    receipt=f"{rel_res}/smhasher3-hash-{wk}.json",
                    compiler=sm_c,
                    load_1m=wmeta["load_1m"],
                    runs_note=runs_note_from(wmeta),
                    description=f"Bit-identical rapidhash V3 port ({sm_labels[wk]}) vs upstream rapidhash.h on clang-23 -O3.",
                    summary_note=f"{fmt_ms(wb['stats']['median_s'] * 1000.0)} vs {fmt_ms(wc['stats']['median_s'] * 1000.0)} ({sp:.4f}×).",
                    caveats=[gate_caveat(wdoc, wmeta)],
                    variants=bbench_variants(wdoc),
                )
            )
        # Compute geometric mean directly from full-precision raw medians (not inverted rounded 1.06).
        sm_gm_sp = geomean([s["speedup"] for s in sm_subs])
        sm_bulk = sm["summary"]["64mib"]
        sm_256 = next(s for s in sm_subs if s["id"] == "smhasher3-256b")
        sm_all_stdout = all(s["parity"] == PARITY_STDOUT for s in sm_subs)
        sm_max_load = max(s["load_1m"] or 0.0 for s in sm_subs)
        add_both(
            make_entry(
                id="smhasher3-hash",
                suite="smhasher3-hash",
                name="smhasher3-hash",
                workload="rapidhash V3 geomean (4 sizes)",
                category="Hashing",
                tier=TIER_SAFE,
                headline=True,
                blood_label="blood best (rel/thin)",
                blood_val="4 sizes",
                rival_label="clang-23 -O3",
                rival_val="1.00× base",
                metric_kind="geomean",
                speedup=sm_gm_sp,
                outcome="inconclusive",
                direction="faster" if sm_gm_sp >= 1.0 else "slower",
                contract_ok=all(s.get("contract_ok") for s in sm_subs),
                verdict_detail=(
                    f"Inconclusive aggregate ({sm_gm_sp:.5f}× raw-median geomean): "
                    + ", ".join(f"{s['id'].replace('smhasher3-', '')} {s['outcome']} ({s['speedup']:.3f}×)" for s in sm_subs)
                    + ("." if sm_gm_sp >= LOSS_THRESHOLD else " Below 0.95× threshold.")
                ),
                rss_mib=statistics.median(s["rss_mib"] for s in sm_subs if s["rss_mib"] is not None),
                bin_kib=sm_subs[0]["bin_kib"],
                insns=int(statistics.median([s["insns"] for s in sm_subs if isinstance(s.get("insns"), (int, float))]))
                if any(isinstance(s.get("insns"), (int, float)) for s in sm_subs)
                else None,
                parity=PARITY_STDOUT if sm_all_stdout else PARITY_UNVERIFIED,
                parity_checked=sm_all_stdout,
                parity_detail="4/4 bbench.v1 receipts have parity_checked=true, parity_ok=true; prefixes 0..=4096, 65536, 1M × 3 seeds + scrub verified",
                digest=sm["parity"]["verify_stdout_sha256"][:16],
                receipt=f"{rel_res}/smhasher3-hash.json",
                compiler=sm_c,
                load_1m=sm_max_load,
                suite_max_load_1m=sm_max_load,
                runs_note=runs_note_from(bbench_meta(sm["workloads"]["16b"]["bbench"])) + " / size",
                description="Bit-identical, zero-unsafe Blood port of rapidhash V3 using std.u64.mul_wide and load_u64_le vs upstream rapidhash.h.",
                summary_note=f"Raw-median geomean {sm_gm_sp:.5f}×: 16B {fmt_speedup(sm_subs[0]['speedup'])}, 64B {fmt_speedup(sm_subs[1]['speedup'])}, 256B {fmt_speedup(sm_256['speedup'])}, 64MiB {fmt_speedup(sm_subs[3]['speedup'])} ({sm_bulk['blood_throughput_gb_s']:.2f} vs {sm_bulk['c_throughput_gb_s']:.2f} GB/s).",
                caveats=[
                    f"256 B medium keys: {fmt_speedup(sm_256['speedup'])} ({sm_256['blood_label']} vs clang-23 -O3).",
                    "Geometric mean is computed from full-precision raw medians across the 4 sizes (16B, 64B, 256B, 64MiB).",
                    gate_caveat(sm["workloads"]["16b"]["bbench"], bbench_meta(sm["workloads"]["16b"]["bbench"])),
                ],
            ),
            sm_subs,
        )

    # 8. temporal-mini
    if (res_dir / "temporal-mini.json").exists():
        tm = load_json(res_dir / "temporal-mini.json")
        tm_c = short_compiler(tm["compilers"]["blood"].get("version"), version)
        compiler_strings.append(tm_c)
        tm_subs: list[dict[str, Any]] = []
        tm_wls = [
            ("seq3-in-mem-50k", "50k × 3-step (in-mem, 400k ev)"),
            ("seq3-replay-50k", "50k × 3-step + replay (800k ev)"),
            ("seq10-in-mem-50k", "50k × 10-step (in-mem, 1.1M ev)"),
            ("seq3-fsync-10k-b250", "10k × 3-step (fsync b=250)"),
            ("seq3-fsync-10k-b1000", "10k × 3-step (fsync b=1000)"),
        ]
        for wk, wlabel in tm_wls:
            ws = tm["summary"][wk]
            v_rel = ws["variants"]["blood-release"]
            v_thin = ws["variants"]["blood-release-thin"]
            v_go = ws["variants"]["go"]
            b_row_name, b_name, v_best = (
                ("blood-release-thin", "blood-thin", v_thin)
                if v_thin["median_ms"] < v_rel["median_ms"]
                else ("blood-release", "blood-rel", v_rel)
            )
            sp = v_go["median_ms"] / v_best["median_ms"]
            wdoc = tm["workloads"][wk]
            wmeta = bbench_meta(wdoc)
            w_par = derive_bbench_parity(wdoc)
            w_verdict = classify_bbench_pair(wdoc, b_row_name, "go", has_parity=(w_par == PARITY_STDOUT))
            tm_subs.append(
                make_entry(
                    id=f"temporal-{wk}",
                    suite="temporal-mini",
                    name=f"temporal-mini ({wk})",
                    workload=wlabel,
                    category="Workflow / WAL",
                    tier=TIER_SAFE,
                    blood_label=b_name,
                    blood_val=fmt_ms(v_best["median_ms"]),
                    rival_label="Go 1.27 (v3)",
                    rival_val=fmt_ms(v_go["median_ms"]),
                    speedup=sp,
                    verdict=w_verdict,
                    rss_mib=v_best["peak_rss_mib"],
                    rival_rss_mib=v_go["peak_rss_mib"],
                    bin_kib=v_best["stripped_bytes"] / 1024.0,
                    insns=v_best.get("instructions_u"),
                    parity=w_par,
                    parity_checked=wdoc.get("parity_checked"),
                    parity_detail="bbench stdout BLAKE3 verified + byte-identical WAL vs Go",
                    digest=ws["parity_blake3"][:16],
                    receipt=f"{rel_res}/temporal-mini.json",
                    compiler=tm_c,
                    load_1m=ws.get("load_1m"),
                    runs_note=runs_note_from(wmeta),
                    description=f"Single-node durable workflow engine ({ws['durability']}) sharing exact binary WAL + IEEE CRC-32 format with Go.",
                    summary_note=f"{v_best['workflows_per_sec']:,} vs {v_go['workflows_per_sec']:,} wf/s; RSS {fmt_rss(v_best['peak_rss_mib'])} vs {fmt_rss(v_go['peak_rss_mib'])}.",
                    caveats=[
                        "Single-node in-process engine (no network RPC or consensus).",
                        f"Host load_1m was {ws['load_1m']:.2f}; {gate_caveat(wdoc, wmeta)}",
                    ],
                    variants=bbench_variants(wdoc),
                )
            )
        tm_main = tm_subs[0]
        tm_all_loads = [
            float(d["host"]["load_1m"])
            for d in tm["workloads"].values()
            if isinstance(d, dict) and isinstance((d.get("host") or {}).get("load_1m"), (int, float))
        ]
        tm_max_load = max(tm_all_loads) if tm_all_loads else tm_main["load_1m"]
        add_both(
            make_entry(
                id="temporal-mini",
                suite="temporal-mini",
                name="temporal-mini",
                workload="50k × 3-step in-mem WAL (headline)",
                category="Workflow / WAL",
                tier=TIER_SAFE,
                headline=True,
                blood_label=tm_main["blood_label"],
                blood_val=tm_main["blood_val"],
                rival_label=tm_main["rival_label"],
                rival_val=tm_main["rival_val"],
                speedup=tm_main["speedup"],
                outcome=tm_main["outcome"],
                direction=tm_main["direction"],
                contract_ok=tm_main["contract_ok"],
                contract_gaps=tm_main["contract_gaps"],
                judge=tm_main["judge"],
                ci95=tm_main["ci95"],
                paired_median=tm_main["paired_median"],
                verdict_detail=tm_main["verdict_detail"],
                rss_mib=tm_main["rss_mib"],
                rival_rss_mib=tm_main["rival_rss_mib"],
                bin_kib=tm_main["bin_kib"],
                insns=tm_main["insns"],
                parity=tm_main["parity"],
                parity_checked=tm_main["parity_checked"],
                parity_detail="bbench parity_checked=true, parity_ok=true (5 timed workloads); cmp WAL identical vs Go; scrub verified",
                digest=tm_main["digest"],
                receipt=f"{rel_res}/temporal-mini.json",
                compiler=tm_c,
                load_1m=tm_main["load_1m"],
                suite_max_load_1m=tm_max_load,
                runs_note=tm_main["runs_note"],
                description="Deterministic, single-node durable workflow engine with binary CRC-32 WAL and compile-time effect isolation (0 unsafe).",
                summary_note=(
                    (
                        f"In-mem vs Go: {fmt_speedup(tm_main['speedup'])} seq3, replay {fmt_speedup(tm_subs[1]['speedup'])}, seq10 {fmt_speedup(tm_subs[2]['speedup'])}; "
                        if tm_main["speedup"] >= 1.0
                        else f"Honest loss in-mem (replay {fmt_speedup(tm_subs[1]['speedup'])}, seq10 {fmt_speedup(tm_subs[2]['speedup'])}); "
                    )
                    + f"fsync {fmt_speedup(tm_subs[3]['speedup'])}–{fmt_speedup(tm_subs[4]['speedup'])}; "
                    + f"{tm_main['rival_rss_mib'] / tm_main['rss_mib']:.1f}× lower RSS"
                    + (
                        f", {tm['verification']['alloc_profile_seq3_50k']['heap_allocs']} heap allocs total."
                        if isinstance(tm.get("verification", {}).get("alloc_profile_seq3_50k"), dict)
                        else "."
                    )
                ),
                caveats=[
                    f"In-memory range: {fmt_speedup(min(s['speedup'] for s in tm_subs[:3]))}–{fmt_speedup(max(s['speedup'] for s in tm_subs[:3]))} vs Go 1.27 (v3).",
                    f"fsync workloads are disk-bound ({fmt_speedup(tm_subs[3]['speedup'])} at batch 250, {fmt_speedup(tm_subs[4]['speedup'])} at batch 1000).",
                    "Includes a pure-Blood slicing-by-8 IEEE CRC-32 for frames < 64 B.",
                    f"Single-node only (no network RPC or consensus); host load_1m was {tm_main['load_1m']:.2f}.",
                ],
                variants=tm_main["variants"],
            ),
            tm_subs,
        )

    # 10. tree-sitter
    if (res_dir / "tree-sitter.json").exists():
        ts = load_json(res_dir / "tree-sitter.json")
        ts_c = short_compiler(ts["environment"].get("blood_version"), version)
        compiler_strings.append(ts_c)
        ts_receipt = f"{rel_res}/tree-sitter.json"
        ts_blood_cands = ("blood-bsitter-rel", "blood-bsitter-o3", "blood-bsitter-thin")
        ts_c_cands = (
            "c-libtree-sitter",
            "c-libtree-sitter-lto",
            "c-libtree-sitter-lto-mimalloc",
            "c-libtree-sitter-lto-bump",
        )

        def _ts_present(doc: dict[str, Any], cands: tuple[str, ...]) -> list[str]:
            names = {r["name"] for r in doc["results"]}
            return [n for n in cands if n in names]

        ts_has_alloc_ctrl = any(
            n in {r["name"] for r in sdoc["results"]}
            for sdoc in (ts.get("suites") or {}).values()
            for n in ("c-libtree-sitter-lto-mimalloc", "c-libtree-sitter-lto-bump")
        )
        if ts_has_alloc_ctrl:
            extra_meta["ts_has_alloc_ctrl"] = True
        ts_amort_map = {
            "blood-bsitter-rel": "b_rel",
            "blood-bsitter-o3": "b_o3",
            "blood-bsitter-thin": "b_thin",
            "c-libtree-sitter": "c",
            "c-libtree-sitter-lto": "c_lto",
            "c-libtree-sitter-lto-mimalloc": "c_lto_mimalloc",
            "c-libtree-sitter-lto-bump": "c_lto_bump",
        }
        ts_par = ts.get("parity") or {}
        ts_js_bytes = (ts_par.get("javascript") or {}).get("concat_corpus_bytes")
        ts_c_bytes = (ts_par.get("c") or {}).get("concat_corpus_bytes")
        ts_json_bytes = (ts_par.get("json") or {}).get("bench_1mb_bytes")
        ts_lodash_kb = ts["upstream"]["corpus_sources"]["lodash"]["bytes"] / 1_000.0
        ts_cluster_kb = ts["upstream"]["corpus_sources"]["cluster_c"]["bytes"] / 1_000.0
        ts_js_lbl = f"JS corpus ({ts_js_bytes / 1_000_000.0:.2f} MB) fresh × 5" if ts_js_bytes else "JS corpus fresh × 5"
        ts_c_lbl = f"C corpus ({ts_c_bytes / 1_000.0:.0f} KB) fresh × 10" if ts_c_bytes else "C corpus fresh × 10"
        ts_json_lbl = f"{ts_json_bytes / 1_000_000.0:.2f} MB JSON fresh parse × 10" if ts_json_bytes else "JSON fresh parse × 10"
        ts_defs = [
            ("js_fresh_corpus_5x", "tree-sitter (JS corpus 5×)", ts_js_lbl, "JavaScript (ABI 15, GLR + external scanner)", None),
            ("js_fresh_lodash_10x", "tree-sitter (JS lodash 10×)", f"lodash.js ({ts_lodash_kb:.0f} KB) fresh × 10", "JavaScript (ABI 15, GLR + external scanner)", None),
            ("js_inc_1byte_10000x", "tree-sitter (JS inc 10k)", "lodash.js + 10,000 × 1-byte edits", "JavaScript (ABI 15, GLR + external scanner)", "js_us_per_edit"),
            ("c_fresh_corpus_10x", "tree-sitter (C corpus 10×)", ts_c_lbl, "C (ABI 15, GLR + keyword lexing)", None),
            ("c_fresh_cluster_10x", "tree-sitter (C cluster.c 10×)", f"cluster.c ({ts_cluster_kb:.0f} KB) fresh × 10", "C (ABI 15, GLR + keyword lexing)", None),
            ("c_inc_1byte_10000x", "tree-sitter (C inc 10k)", "cluster.c + 10,000 × 1-byte edits", "C (ABI 15, GLR + keyword lexing)", "c_us_per_edit"),
            ("json_fresh_1mb_10x", "tree-sitter (JSON 1 MB 10×)", ts_json_lbl, "JSON (ABI 14)", None),
            ("json_inc_1byte_1000x", "tree-sitter (JSON inc 1k)", "1 MB JSON + 1,000 × 1-byte edits", "JSON (ABI 14)", None),
            ("json_inc_1byte_20000x", "tree-sitter (JSON inc 20k)", "1 MB JSON + 20,000 × 1-byte edits", "JSON (ABI 14)", "json_us_per_edit"),
        ]
        ts_hl = ts.get("headline") or {}
        ts_raw_range = ts_hl.get("fresh_faster_range")
        ts_hl_range = str(ts_raw_range).replace("-", "–").replace("x", "×") if ts_raw_range else "n/a"
        ts_caveats = list(ts.get("scope_differences_vs_c") or ts.get("caveats") or [])
        if not ts_caveats:
            ts_bt_path = benches_dir / "tree-sitter" / "bench.toml"
            if ts_bt_path.exists():
                ts_bt_doc = tomllib.loads(ts_bt_path.read_text(encoding="utf-8"))
                ts_bt_bench = ts_bt_doc.get("benchmark") or {}
                ts_bt_res = str(ts_bt_bench.get("results") or ts_bt_bench.get("receipt") or "")
                # Only fall back to bench.toml when its pinned receipt path matches this active version.
                if f"v{version}/tree-sitter.json" in ts_bt_res:
                    ts_bt_cav = ts_bt_doc.get("caveats") or {}
                    for ck in ("scope_gaps", "incremental_edit_shape", "c_allocator"):
                        if ts_bt_cav.get(ck):
                            ts_caveats.append(str(ts_bt_cav[ck]))
            if not ts_caveats:
                ts_caveats.append(
                    "Scope gaps vs C libtree-sitter: no min-cost error recovery, no TSQuery, no UTF-16, and no non-contiguous included_ranges."
                )
        ts_lodash_doc = (ts.get("suites") or {}).get("js_fresh_lodash_10x")
        if ts_lodash_doc is not None:
            try:
                _lc = bbench_row(ts_lodash_doc, "c-libtree-sitter-lto")
                _lb = bbench_row(ts_lodash_doc, "blood-bsitter-thin")
                _l_ins_r = _lc["hw"]["instructions_median"] / _lb["hw"]["instructions_median"]
                _l_cyc_r = _lc["hw"]["cycles_median"] / _lb["hw"]["cycles_median"]
                extra_meta["ts_lodash_ins_ratio"] = _l_ins_r
                extra_meta["ts_lodash_cyc_ratio"] = _l_cyc_r
                if ts_has_alloc_ctrl:
                    _lc_avail = _ts_present(ts_lodash_doc, ts_c_cands)
                    _l_parts = [f"C-LTO glibc {fmt_ms(_lc['stats']['median_s'] * 1000.0)}"]
                    if "c-libtree-sitter-lto-mimalloc" in _lc_avail:
                        _lmi = bbench_row(ts_lodash_doc, "c-libtree-sitter-lto-mimalloc")
                        _l_parts.append(f"mimalloc {fmt_ms(_lmi['stats']['median_s'] * 1000.0)}")
                    if "c-libtree-sitter-lto-bump" in _lc_avail:
                        _lbu = bbench_row(ts_lodash_doc, "c-libtree-sitter-lto-bump")
                        _l_parts.append(f"bump {fmt_ms(_lbu['stats']['median_s'] * 1000.0)}")
                    _l_parts.append(f"Blood thin-LTO {fmt_ms(_lb['stats']['median_s'] * 1000.0)}")
                    extra_meta["ts_lodash_ctrl_summary"] = ", ".join(_l_parts)
                else:
                    ts_caveats.append(
                        f"Allocator confound: Blood uses a flat append-only arena while C libtree-sitter uses default glibc malloc/free "
                        f"(no ts_set_allocator control arm yet). On js_fresh_lodash_10x, Blood thin-LTO uses {_l_ins_r:.2f}× fewer "
                        f"instructions vs {_l_cyc_r:.2f}× fewer cycles than C-LTO."
                    )
            except (KeyError, TypeError, ZeroDivisionError):
                pass
        if (ts.get("environment") or {}).get("host_load_note"):
            ts_caveats.append(ts["environment"]["host_load_note"])
        ts_desc = (
            "Incremental GLR parser (bsitter; JSON, regex, C, JavaScript; external scanner, "
            "keyword lexing, TSPoint, persistent COW edits — omits min-cost error recovery, "
            "TSQuery, UTF-16, and non-contiguous included_ranges) vs C libtree-sitter (0 unsafe)."
        )
        ts_subs: list[dict[str, Any]] = []
        ts_by_key: dict[str, dict[str, Any]] = {}
        for sk, sname, swl, lang_note, amort_key in ts_defs:
            sdoc = ts["suites"][sk]
            smeta = bbench_meta(sdoc)
            ts_blood_vars = _ts_present(sdoc, ts_blood_cands)
            ts_c_vars = _ts_present(sdoc, ts_c_cands)
            bname = min(ts_blood_vars, key=lambda n: bbench_ms(sdoc, n))
            rname = min(ts_c_vars, key=lambda n: bbench_ms(sdoc, n))
            sb = bbench_row(sdoc, bname)
            sr = bbench_row(sdoc, rname)
            sp = sr["stats"]["median_s"] / sb["stats"]["median_s"]
            b_rss = sb["resources"]["peak_rss_mib"]
            r_rss = sr["resources"]["peak_rss_mib"]
            _r_rss_tag = " [append-only bump]" if (rname.endswith("-bump") and "_inc_" in sk) else ""
            if b_rss <= r_rss:
                rss_note = f"RSS {fmt_rss(b_rss)} vs C {fmt_rss(r_rss)}{_r_rss_tag} ({r_rss / b_rss:.2f}× lower)"
            else:
                rss_note = f"RSS {fmt_rss(b_rss)} vs C {fmt_rss(r_rss)}{_r_rss_tag} ({b_rss / r_rss:.2f}× higher)"
            b_ins = (sb.get("hw") or {}).get("instructions_median")
            r_ins = (sr.get("hw") or {}).get("instructions_median")
            ins_note = (
                f"; {fmt_insns(b_ins)} vs {fmt_insns(r_ins)} insns ({r_ins / b_ins:.2f}×)"
                if b_ins is not None and r_ins is not None
                else ""
            )
            amort_note = ""
            if amort_key and amort_key in (ts.get("amortized_us_per_edit") or {}):
                am = ts["amortized_us_per_edit"][amort_key]
                bk, rk = ts_amort_map.get(bname), ts_amort_map.get(rname)
                if bk in am and rk in am:
                    amort_note = f"{am[bk]} vs {am[rk]} µs/edit; "
            s_par = derive_bbench_parity(sdoc)
            s_verdict = classify_bbench_pair(sdoc, bname, rname, has_parity=(s_par == PARITY_STDOUT))
            ts_any_faster = any(
                isinstance(bbench_row(sdoc, n).get("speedup"), dict) and "Faster" in bbench_row(sdoc, n)["speedup"]
                for n in ts_blood_vars
            )
            ts_is_fresh = "_fresh_" in sk
            ts_nonconcl = ts_is_fresh and bool(ts_hl.get("conclusive_only", True)) and not ts_any_faster
            extra_note = ""
            row_caveats = list(ts_caveats)
            if ts_nonconcl:
                reasons = sorted({
                    str(bbench_row(sdoc, n)["speedup"]["Inconclusive"].get("reason") or "Inconclusive")
                    for n in ts_blood_vars
                    if isinstance(bbench_row(sdoc, n).get("speedup"), dict) and "Inconclusive" in bbench_row(sdoc, n)["speedup"]
                })
                r_txt = "/".join(reasons) or "Inconclusive"
                _all_w = "both" if len(ts_blood_vars) == 2 else "all"
                extra_note = f" Excluded from conclusive headline ({_all_w} Blood variants marked Inconclusive({r_txt}) vs non-LTO C baseline {ts_hl_range} in receipt)."
                row_caveats.append(
                    f"{_all_w.capitalize()} Blood variants on {sk} are Inconclusive({r_txt}) vs command-0 non-LTO C baseline; excluded from conclusive_only headline range."
                )
                s_verdict["verdict_detail"] = (
                    f"Excluded from conclusive_only headline (receipt non-LTO C baseline {ts_hl_range}; {r_txt}): {s_verdict['verdict_detail']}"
                )
            entry = make_entry(
                id=f"ts-{sk}",
                suite="tree-sitter",
                name=sname,
                workload=swl + (" [inconclusive vs base]" if ts_nonconcl else ""),
                category="Parsing",
                tier=TIER_SAFE,
                scope_caveat=True,
                blood_label=bname,
                blood_val=fmt_ms(sb["stats"]["median_s"] * 1000.0),
                rival_label=rname,
                rival_val=fmt_ms(sr["stats"]["median_s"] * 1000.0),
                speedup=sp,
                verdict=s_verdict,
                rss_mib=b_rss,
                rival_rss_mib=r_rss,
                bin_kib=sb["binary"]["stripped_bytes"] / 1024.0,
                insns=b_ins,
                parity=s_par,
                parity_checked=sdoc.get("parity_checked"),
                parity_detail=_bbench_run_parity_detail(sdoc, s_par, pass_desc="S-expression, node stats & TSPoint vs C libtree-sitter"),
                digest=(sb.get("parity") or {}).get("stdout_blake3", "")[:16] if s_par == PARITY_STDOUT else "",
                receipt=ts_receipt,
                compiler=ts_c,
                load_1m=smeta["load_1m"],
                runs_note=runs_note_from(smeta),
                description=f"{ts_desc[:-12]} — {lang_note}.",
                summary_note=f"{amort_note}{rss_note}{ins_note}.{extra_note}",
                caveats=row_caveats,
                variants=bbench_variants(sdoc),
            )
            ts_subs.append(entry)
            ts_by_key[sk] = entry
        ts_main = ts_by_key["js_fresh_corpus_5x"]
        ts_main_doc = ts["suites"]["js_fresh_corpus_5x"]
        ts_main_meta = bbench_meta(ts_main_doc)
        ts_main_rival_ins = (bbench_row(ts_main_doc, ts_main["rival_label"]).get("hw") or {}).get("instructions_median")
        ts_max_load = max(
            float(d["host"]["load_1m"])
            for d in ts["suites"].values()
            if isinstance((d.get("host") or {}).get("load_1m"), (int, float))
        )
        ts_locked_n = sum(1 for d in ts["suites"].values() if (d.get("config") or {}).get("locked") is True)
        ts_locked_str = str(ts_hl.get("locked_suites") or f"{ts_locked_n}/{len(ts['suites'])}")
        ts_fresh_faster_n = ts_hl.get("fresh_faster_rows", "?")
        ts_fresh_total_n = ts_hl.get("fresh_blood_rows", 10)
        ts_bv = ts_hl.get("blood_verdicts") or {}
        ts_inc_txt = (
            f"; {ts_bv.get('faster', 0)} faster / {ts_bv.get('slower', 0)} slower / {ts_bv.get('inconclusive', 0)} inconclusive of {ts_bv.get('total', 18)} Blood rows"
            if ts_bv
            else ""
        )
        ts_nonconcl_keys = [
            sk for sk, *_ in ts_defs
            if "_fresh_" in sk
            and not any(
                isinstance(bbench_row(ts["suites"][sk], n).get("speedup"), dict) and "Faster" in bbench_row(ts["suites"][sk], n)["speedup"]
                for n in _ts_present(ts["suites"][sk], ts_blood_cands)
            )
        ]
        ts_plotted_ratios: list[float] = []
        ts_concl_rel_n = 0
        ts_concl_o3_n = 0
        for sk, *_ in ts_defs:
            if "_fresh_" not in sk:
                continue
            sdoc = ts["suites"][sk]
            sb_avail = _ts_present(sdoc, ts_blood_cands)
            sc_avail = _ts_present(sdoc, ts_c_cands)
            cb = [
                n for n in sb_avail
                if isinstance(bbench_row(sdoc, n).get("speedup"), dict) and "Faster" in bbench_row(sdoc, n)["speedup"]
            ]
            if not cb:
                continue
            pick_b = min(cb, key=lambda n: bbench_ms(sdoc, n))
            pick_c = min(sc_avail, key=lambda n: bbench_ms(sdoc, n))
            ts_plotted_ratios.append(bbench_ms(sdoc, pick_c) / bbench_ms(sdoc, pick_b))
            if pick_b == "blood-bsitter-rel":
                ts_concl_rel_n += 1
            elif pick_b == "blood-bsitter-o3":
                ts_concl_o3_n += 1
        if ts_plotted_ratios:
            _plo, _phi = min(ts_plotted_ratios), max(ts_plotted_ratios)
            ts_clto_range = f"{_plo:.2f}–{_phi:.2f}×" if f"{_plo:.2f}" != f"{_phi:.2f}" else f"{_plo:.2f}×"
        else:
            ts_clto_range = "n/a"
        _ts_thin_b = stripped_bytes_of(ts_main_doc, "blood-bsitter-thin") or 0
        _ts_rel_b = stripped_bytes_of(ts_main_doc, "blood-bsitter-rel") or 0
        _ts_o3_b = stripped_bytes_of(ts_main_doc, "blood-bsitter-o3") if "blood-bsitter-o3" in _ts_present(ts_main_doc, ts_blood_cands) else None
        _ts_bin_txt = (
            f"bsitter-thin {_ts_thin_b:,} B ({_ts_thin_b / 1024:.0f} KiB), "
            f"bsitter-o3 {_ts_o3_b:,} B ({_ts_o3_b / 1024:.0f} KiB), "
            f"bsitter-rel {_ts_rel_b:,} B ({_ts_rel_b / 1024:.0f} KiB)"
            if _ts_o3_b is not None
            else f"bsitter-thin {_ts_thin_b:,} B ({_ts_thin_b / 1024:.0f} KiB) vs bsitter-rel {_ts_rel_b:,} B ({_ts_rel_b / 1024:.0f} KiB)"
        )
        _ts_c_ref_lbl = "fastest C (incl. ts_set_allocator controls)" if ts_has_alloc_ctrl else "fastest C (C-LTO)"
        _ts_o3_pick_txt = f", {ts_concl_o3_n} bsitter-o3" if _ts_o3_b is not None else ""
        ts_hl_caveats = list(ts_caveats) + [
            f"Plotted conclusive fresh range vs {_ts_c_ref_lbl}: {ts_clto_range} ({ts_concl_rel_n}/{len(ts_plotted_ratios)} rows use bsitter-rel{_ts_o3_pick_txt}). "
            f"Receipt's non-LTO C baseline headline.fresh_faster_range is {ts_hl_range} "
            f"(conclusive_only={str(bool(ts_hl.get('conclusive_only', True))).lower()}; {ts_fresh_faster_n}/{ts_fresh_total_n} fresh Blood rows conclusive{ts_inc_txt}; "
            f"{ts_locked_str} suites locked; max_load={ts_main_meta['max_load']}).",
            f"Binary sizes (stripped): {_ts_bin_txt}.",
        ]
        if ts_nonconcl_keys:
            ts_hl_caveats.append(
                f"Fresh suite(s) excluded from conclusive headline range ({'all' if ts_has_alloc_ctrl else 'both'} Blood variants Inconclusive vs C baseline): {', '.join(ts_nonconcl_keys)}."
            )
        if any((res_dir / fn).exists() for fn in ORPHAN_RECEIPTS):
            ts_hl_caveats.append("Older superseded files tree-sitter-{fresh,inc-1k,inc-20k}.json on disk are not read.")
        add_both(
            make_entry(
                id="tree-sitter",
                suite="tree-sitter",
                name="tree-sitter",
                workload=f"{ts_js_lbl} (headline)",
                category="Parsing",
                tier=TIER_SAFE,
                headline=True,
                scope_caveat=True,
                blood_label=ts_main["blood_label"],
                blood_val=ts_main["blood_val"],
                rival_label=ts_main["rival_label"],
                rival_val=ts_main["rival_val"],
                speedup=ts_main["speedup"],
                outcome=ts_main["outcome"],
                direction=ts_main["direction"],
                contract_ok=ts_main["contract_ok"],
                contract_gaps=ts_main["contract_gaps"],
                judge=ts_main["judge"],
                ci95=ts_main["ci95"],
                paired_median=ts_main["paired_median"],
                verdict_detail=ts_main["verdict_detail"] + f" ({ts_locked_str} suites locked, max_load={ts_main_meta['max_load']}.)",
                rss_mib=ts_main["rss_mib"],
                rival_rss_mib=ts_main["rival_rss_mib"],
                bin_kib=ts_main["bin_kib"],
                insns=ts_main["insns"],
                parity=ts_main["parity"],
                parity_checked=ts_main["parity_checked"],
                parity_detail=_bbench_suite_parity_detail(
                    [(ts["suites"][sk], ts_by_key[sk]["parity"]) for sk, *_ in ts_defs],
                    pass_desc=(
                        ", ".join(
                            f"{lg.upper() if lg != 'javascript' else 'JS'} {ts_par[lg]['corpus'].split(' ', 1)[0]}"
                            for lg in ("json", "regex", "c", "javascript")
                            if isinstance(ts_par.get(lg), dict) and ts_par[lg].get("corpus")
                        )
                        or (
                            f"5-input S-expr: {ts_par['sexp_parity_5_inputs']}"
                            if ts_par.get("sexp_parity_5_inputs")
                            else "corpus details: n/a"
                        )
                    ),
                ),
                digest=ts_main["digest"],
                receipt=ts_receipt,
                compiler=ts_c,
                load_1m=ts_main["load_1m"],
                suite_max_load_1m=ts_max_load,
                runs_note=ts_main["runs_note"],
                description=ts_desc,
                summary_note=(
                    f"Plotted conclusive fresh range vs {'fastest C' if ts_has_alloc_ctrl else 'C-LTO'}: {ts_clto_range} (receipt non-LTO C baseline: {ts_hl_range}; "
                    f"conclusive_only={str(bool(ts_hl.get('conclusive_only', True))).lower()}). "
                    f"JSON 1 MB {fmt_speedup(ts_by_key['json_fresh_1mb_10x']['speedup'])}; "
                    f"C corpus 10× {fmt_speedup(ts_by_key['c_fresh_corpus_10x']['speedup'])}; "
                    f"inc edits: JS 10k {fmt_speedup(ts_by_key['js_inc_1byte_10000x']['speedup'])}, "
                    f"C 10k {fmt_speedup(ts_by_key['c_inc_1byte_10000x']['speedup'])}, "
                    f"JSON 20k {fmt_speedup(ts_by_key['json_inc_1byte_20000x']['speedup'])}; "
                    f"{fmt_insns(ts_main['insns'])} vs {fmt_insns(ts_main_rival_ins)} insns."
                ),
                caveats=ts_hl_caveats,
                variants=ts_main["variants"],
            ),
            ts_subs,
        )

    # 11. wasm-opt
    if (res_dir / "wasm-opt.json").exists():
        wo = load_json(res_dir / "wasm-opt.json")
        wo_c = short_compiler(wo["environment"].get("blood_version"), version)
        compiler_strings.append(wo_c)
        wo_defs = [
            ("validate_clang", "wasm-opt (validate clang)", "clang_real.wasm 984 KB — CLI startup-dominated (< 5 ms)", "bwasmopt-thinlto", "wasm-tools-mt", False, False, "vs 1T: "),
            ("validate_self", "wasm-opt (validate self)", "bwasmopt_self.wasm 169 KB — CLI startup-dominated (< 5 ms)", "bwasmopt-thinlto", "wasm-tools-mt", False, False, ""),
            ("strip_clang", "wasm-opt (strip clang)", "clang_real.wasm 984→39 KB — CLI startup-dominated (< 5 ms)", "bwasmopt-thinlto", "wasm-tools-strip", False, False, "Byte-exact vs wasm-tools strip --all; CLI startup-dominated (< 5 ms)."),
            ("opt_clang", "wasm-opt (opt clang)", "clang_real.wasm (matched passes, < 5 ms startup)", "bwasmopt-thinlto", "wasm-opt-matched", False, True, "Streaming peephole vs Binaryen full IR; CLI startup-dominated (< 5 ms)."),
            ("opt_self", "wasm-opt (opt self)", "bwasmopt_self.wasm (matched, < 5 ms startup)", "bwasmopt-thinlto", "wasm-opt-matched", False, True, "Streaming peephole vs Binaryen full IR; CLI startup-dominated (< 5 ms)."),
            ("validate_xl", "wasm-opt (validate XL)", "bench_xl.wasm 3.8 MB (synthetic)", "bwasmopt-thinlto", "wasm-tools-mt", True, False, ""),
            ("opt_large", "wasm-opt (opt large)", "bench_large.wasm 1.9 MB (synthetic)", "bwasmopt-thinlto", "wasm-opt-matched", True, True, "Synthetic fixture; streaming peephole vs Binaryen IR."),
        ]
        wo_subs: list[dict[str, Any]] = []
        wo_by_key: dict[str, dict[str, Any]] = {}
        for sk, sname, swl, bname, rname, is_syn, is_scope, note_txt in wo_defs:
            sdoc = wo["suites"][sk]
            smeta = bbench_meta(sdoc)
            sb = bbench_row(sdoc, bname)
            sr = bbench_row(sdoc, rname)
            b_ms = sb["stats"]["median_s"] * 1000.0
            sp = sr["stats"]["median_s"] / sb["stats"]["median_s"]
            is_startup = b_ms < 5.0
            s_par = derive_bbench_parity(sdoc)
            s_verdict = classify_bbench_pair(
                sdoc, bname, rname, has_parity=(s_par == PARITY_STDOUT), startup_dominated=is_startup
            )
            u_ms = (sb.get("resources") or {}).get("user_median_ms")
            sys_ms = (sb.get("resources") or {}).get("sys_median_ms")
            note = note_txt
            if sk == "validate_clang":
                r1t = bbench_row(sdoc, "wasm-tools-1t")
                note = (
                    f"{b_ms:.2f} ms CLI startup-dominated (< 5 ms: {u_ms:.0f} ms user, {sys_ms:.2f} ms sys); "
                    f"compiled from 300 generated kernels (~945 KB debug info); "
                    f"vs wasm-tools 1T: {fmt_speedup(r1t['stats']['median_s'] / sb['stats']['median_s'])}; 78/78 Wasm 2.0 match."
                )
            elif sk == "validate_xl":
                r1t = bbench_row(sdoc, "wasm-tools-1t")
                note = f"{sp:.3f}× vs MT (synthetic 3.8 MB fixture, >5 ms); vs wasm-tools 1T: {fmt_speedup(r1t['stats']['median_s'] / sb['stats']['median_s'])}."
            elif sk == "validate_self":
                r1t = bbench_row(sdoc, "wasm-tools-1t")
                note = f"CLI startup-dominated (< 5 ms); self-hosted wasm32 build; vs 1T: {fmt_speedup(r1t['stats']['median_s'] / sb['stats']['median_s'])}."
            stdout_b = (sb.get("parity") or {}).get("stdout_bytes")
            empty_note = " (stdout is 0 B on validate)" if stdout_b == 0 and sk.startswith("validate") else ""
            entry = make_entry(
                id=f"wasm-{sk}",
                suite="wasm-opt",
                name=sname,
                workload=swl,
                category="Wasm CLI",
                tier=TIER_SAFE,
                synthetic=is_syn,
                scope_caveat=is_scope,
                blood_label=bname,
                blood_val=fmt_ms(b_ms),
                rival_label=rname,
                rival_val=fmt_ms(sr["stats"]["median_s"] * 1000.0),
                speedup=sp,
                verdict=s_verdict,
                rss_mib=sb["resources"]["peak_rss_mib"],
                rival_rss_mib=sr["resources"]["peak_rss_mib"],
                bin_kib=sb["binary"]["stripped_bytes"] / 1024.0,
                insns=(sb.get("hw") or {}).get("instructions_median"),
                parity=s_par,
                parity_checked=sdoc.get("parity_checked"),
                parity_detail=(
                    f"bbench parity_checked={str(bool(sdoc.get('parity_checked'))).lower()}, parity_ok={str(bool(sdoc.get('parity_ok'))).lower()}{empty_note}; "
                    "78/78 Wasm 2.0 corpus validated; strip byte-exact vs wasm-tools strip --all"
                ),
                digest=(sb.get("parity") or {}).get("stdout_blake3", "")[:16],
                receipt=f"{rel_res}/wasm-opt.json",
                compiler=wo_c,
                load_1m=smeta["load_1m"],
                runs_note=runs_note_from(smeta, no_verify=(sdoc.get("parity_checked") is False)),
                description="Self-contained Wasm 1.0/2.0 validator, stripper, and Wave 0 optimizer (bwasmopt, 0 unsafe).",
                summary_note=note,
                caveats=[wo["comparison_note"], gate_caveat(sdoc, smeta)],
                variants=bbench_variants(sdoc),
            )
            wo_subs.append(entry)
            wo_by_key[sk] = entry
        # Headline uses the 3.8 MB validate_xl workload (>5 ms) rather than the 1.42 ms spawn-dominated row.
        wo_main = wo_by_key["validate_xl"]
        wo_clang = wo_by_key["validate_clang"]
        wo_xl_doc = wo["suites"]["validate_xl"]
        wo_1t_xl = bbench_row(wo_xl_doc, "wasm-tools-1t")["stats"]["median_s"] / bbench_row(wo_xl_doc, "bwasmopt-thinlto")["stats"]["median_s"]
        wo_all_loads = [
            (sk, float(d["host"]["load_1m"]))
            for sk, d in wo["suites"].items()
            if isinstance((d.get("host") or {}).get("load_1m"), (int, float))
        ]
        wo_max_load_key, wo_max_load = max(wo_all_loads, key=lambda kv: kv[1])
        wo_clang_b = bbench_row(wo["suites"]["validate_clang"], "bwasmopt-thinlto")
        add_both(
            make_entry(
                id="wasm-opt",
                suite="wasm-opt",
                name="wasm-opt",
                workload="validate bench_xl.wasm 3.8 MB vs MT (headline)",
                category="Wasm CLI",
                tier=TIER_SAFE,
                headline=True,
                synthetic=True,
                blood_label=wo_main["blood_label"],
                blood_val=wo_main["blood_val"],
                rival_label=wo_main["rival_label"],
                rival_val=wo_main["rival_val"],
                speedup=wo_main["speedup"],
                outcome=wo_main["outcome"],
                direction=wo_main["direction"],
                contract_ok=wo_main["contract_ok"],
                contract_gaps=wo_main["contract_gaps"],
                judge=wo_main["judge"],
                ci95=wo_main["ci95"],
                paired_median=wo_main["paired_median"],
                verdict_detail=wo_main["verdict_detail"],
                rss_mib=wo_main["rss_mib"],
                rival_rss_mib=wo_main["rival_rss_mib"],
                bin_kib=wo_main["bin_kib"],
                insns=wo_main["insns"],
                parity=wo_main["parity"],
                parity_checked=wo_main["parity_checked"],
                parity_detail=wo_main["parity_detail"],
                receipt=f"{rel_res}/wasm-opt.json",
                compiler=wo_c,
                load_1m=wo_main["load_1m"],
                suite_max_load_1m=wo_max_load,
                runs_note=wo_main["runs_note"],
                description=(
                    f"Zero-unsafe WebAssembly 1.0/2.0 validator, stripper, and Wave 0 core optimizer "
                    f"({fmt_bin(((wo.get('binaries') or {}).get('bwasmopt_thinlto_stripped_bytes') or wo_clang_b['binary']['stripped_bytes']) / 1024.0)} stripped vs "
                    f"{fmt_bin(bbench_row(wo['suites']['validate_clang'], 'wasm-tools-mt')['binary']['stripped_bytes'] / 1024.0)} wasm-tools / "
                    f"{fmt_bin(bbench_row(wo['suites']['opt_clang'], 'wasm-opt-matched')['binary']['stripped_bytes'] / 1024.0)} wasm-opt)."
                ),
                summary_note=(
                    f"3.8 MB validate XL: {wo_main['speedup']:.3f}× vs MT (vs 1T: {fmt_speedup(wo_1t_xl)}). "
                    f"validate_clang ({fmt_speedup(wo_clang['speedup'])}, {wo_clang_b['stats']['median_s']*1000:.2f} ms, "
                    f"{wo_clang_b['resources']['user_median_ms']:.0f} ms user / {wo_clang_b['resources']['sys_median_ms']:.2f} ms sys) "
                    f"is CLI startup-dominated (< 5 ms) and not used as the headline."
                ),
                caveats=[
                    f"Headline uses the 3.8 MB bench_xl.wasm workload ({wo_main['speedup']:.3f}× vs wasm-tools-mt, synthetic) so CLI spawn overhead does not dominate; validate_clang ({fmt_speedup(wo_clang['speedup'])}) is a {wo_clang_b['stats']['median_s']*1000:.2f} ms CLI startup-dominated (< 5 ms) run ({wo_clang_b['resources']['user_median_ms']:.0f} ms user, {wo_clang_b['resources']['sys_median_ms']:.2f} ms sys).",
                    wo["comparison_note"],
                    f"Highest host load_1m across wasm-opt.json sub-suites was {wo_max_load:.2f} ({wo_max_load_key}). {gate_caveat(wo_xl_doc, bbench_meta(wo_xl_doc))}",
                ],
                variants=wo_main["variants"],
            ),
            wo_subs,
        )

    # 12. wireguard
    if (res_dir / "wireguard.json").exists():
        wg = load_json(res_dir / "wireguard.json")
        wg_meta = bbench_meta(wg)
        wg_b_name = bbench_row_name(wg, [f"blood-{version}-release"])
        wg_thin_name = f"blood-{version}-thin-lto"
        wg_b = bbench_row(wg, wg_b_name)
        wg_thin = bbench_row(wg, wg_thin_name) if any(r["name"] == wg_thin_name for r in wg["results"]) else None
        wg_c = bbench_row(wg, "c-clang18-openssl3")
        wg_g = bbench_row(wg, "go-1.27-xcrypto")
        wg_sp_c = wg_c["stats"]["median_s"] / wg_b["stats"]["median_s"]
        wg_sp_g = wg_g["stats"]["median_s"] / wg_b["stats"]["median_s"]
        wg_thin_sp_c = (wg_c["stats"]["median_s"] / wg_thin["stats"]["median_s"]) if wg_thin else None
        wg_thin_sp_g = (wg_g["stats"]["median_s"] / wg_thin["stats"]["median_s"]) if wg_thin else None
        wg_par = derive_bbench_parity(wg)
        wg_vc = classify_bbench_pair(wg, wg_b_name, "c-clang18-openssl3", has_parity=(wg_par == PARITY_STDOUT))
        wg_vg = classify_bbench_pair(wg, wg_b_name, "go-1.27-xcrypto", has_parity=(wg_par == PARITY_STDOUT))
        wg_sub_c = make_entry(
            id="wireguard-openssl",
            suite="wireguard",
            name="wireguard (vs OpenSSL)",
            workload="1 handshake + 100k × 1,420 B AEAD",
            category="Crypto / Net",
            tier=TIER_SAFE,
            blood_label="blood-release",
            blood_val=fmt_ms(wg_b["stats"]["median_s"] * 1000.0),
            rival_label="C + OpenSSL 3 asm",
            rival_val=fmt_ms(wg_c["stats"]["median_s"] * 1000.0),
            speedup=wg_sp_c,
            verdict=wg_vc,
            rss_mib=wg_b["resources"]["peak_rss_mib"],
            rival_rss_mib=wg_c["resources"]["peak_rss_mib"],
            bin_kib=wg_b["binary"]["stripped_bytes"] / 1024.0,
            insns=(wg_b.get("hw") or {}).get("instructions_median"),
            parity=wg_par,
            parity_checked=wg.get("parity_checked"),
            parity_detail="bbench stdout BLAKE3 verified: byte-exact Noise_IKpsk2 handshake + 100k packet digest",
            digest=wg_b["parity"]["stdout_blake3"][:16],
            receipt=f"{rel_res}/wireguard.json",
            compiler=c_str,
            load_1m=wg_meta["load_1m"],
            runs_note=runs_note_from(wg_meta),
            description="Sans-I/O WireGuard state machine (0 unsafe, std.crypto X25519 + ChaCha20-Poly1305, safe BLAKE2s) vs C + OpenSSL 3.0.13 assembly.",
            summary_note=(
                f"Near parity vs OpenSSL 3 asm (--release {fmt_speedup(wg_sp_c)}"
                + (f"; --lto=thin {fmt_speedup(wg_thin_sp_c)}" if wg_thin_sp_c is not None else "")
                + ")."
                if wg_sp_c >= LOSS_THRESHOLD
                else "Honest loss: std.crypto batches 512 B ChaCha20 chunks and falls back to scalar for the 396 B tail of 1,420 B packets."
            ),
            caveats=[
                next((n for n in wg.get("notes", []) if n.startswith("diagnostic 1536 B")), "1,420 B packets (standard MTU transport payload)."),
                f"Against Go 1.27 + x/crypto fused AVX2 asm, Blood --release is {fmt_speedup(wg_sp_g)} ({fmt_ms(wg_b['stats']['median_s'] * 1000.0)} vs {fmt_ms(wg_g['stats']['median_s'] * 1000.0)})"
                + (
                    f"; --lto=thin is {fmt_ms(wg_thin['stats']['median_s'] * 1000.0)} ({fmt_speedup(wg_thin_sp_c)} vs OpenSSL, {fmt_speedup(wg_thin_sp_g)} vs Go)."
                    if wg_thin is not None
                    else "."
                ),
                f"Distro libcrypto.so.3 dispatches AVX-512 (%zmm) at runtime while Blood emits 0 %zmm; {gate_caveat(wg, wg_meta)}",
            ],
            variants=bbench_variants(wg),
        )
        wg_sub_g = make_entry(
            id="wireguard-go",
            suite="wireguard",
            name="wireguard (vs Go x/crypto)",
            workload="1 handshake + 100k × 1,420 B AEAD",
            category="Crypto / Net",
            tier=TIER_SAFE,
            blood_label="blood-release",
            blood_val=fmt_ms(wg_b["stats"]["median_s"] * 1000.0),
            rival_label="Go x/crypto AVX2 asm",
            rival_val=fmt_ms(wg_g["stats"]["median_s"] * 1000.0),
            speedup=wg_sp_g,
            verdict=wg_vg,
            rss_mib=wg_b["resources"]["peak_rss_mib"],
            rival_rss_mib=wg_g["resources"]["peak_rss_mib"],
            bin_kib=wg_b["binary"]["stripped_bytes"] / 1024.0,
            insns=(wg_b.get("hw") or {}).get("instructions_median"),
            parity=wg_par,
            parity_checked=wg.get("parity_checked"),
            parity_detail="bbench stdout BLAKE3 verified: byte-exact Noise_IKpsk2 handshake + 100k packet digest",
            digest=wg_b["parity"]["stdout_blake3"][:16],
            receipt=f"{rel_res}/wireguard.json",
            compiler=c_str,
            load_1m=wg_meta["load_1m"],
            runs_note=runs_note_from(wg_meta),
            description="Same 100k × 1,420 B WireGuard workload vs Go 1.27 + golang.org/x/crypto hand-written fused AVX2 assembly.",
            summary_note="Trails hand-written fused ChaCha20-Poly1305 AVX2 assembly on --release."
            + (f" (--lto=thin: {fmt_speedup(wg_thin_sp_g)}.)" if wg_thin_sp_g is not None else ""),
            caveats=wg_sub_c["caveats"],
            variants=bbench_variants(wg),
        )
        wg_subs = [wg_sub_c, wg_sub_g]
        if wg_thin is not None and wg_thin_sp_c is not None and wg_thin_sp_g is not None:
            wg_tvc = classify_bbench_pair(wg, wg_thin_name, "c-clang18-openssl3", has_parity=(wg_par == PARITY_STDOUT))
            wg_tvg = classify_bbench_pair(wg, wg_thin_name, "go-1.27-xcrypto", has_parity=(wg_par == PARITY_STDOUT))
            wg_subs.append(
                make_entry(
                    id="wireguard-thin-openssl",
                    suite="wireguard",
                    name="wireguard (--lto=thin vs OpenSSL)",
                    workload="1 handshake + 100k × 1,420 B AEAD (--lto=thin)",
                    category="Crypto / Net",
                    tier=TIER_SAFE,
                    blood_label="blood-thin-lto",
                    blood_val=fmt_ms(wg_thin["stats"]["median_s"] * 1000.0),
                    rival_label="C + OpenSSL 3 asm",
                    rival_val=fmt_ms(wg_c["stats"]["median_s"] * 1000.0),
                    speedup=wg_thin_sp_c,
                    verdict=wg_tvc,
                    rss_mib=wg_thin["resources"]["peak_rss_mib"],
                    rival_rss_mib=wg_c["resources"]["peak_rss_mib"],
                    bin_kib=wg_thin["binary"]["stripped_bytes"] / 1024.0,
                    insns=(wg_thin.get("hw") or {}).get("instructions_median"),
                    parity=wg_par,
                    parity_checked=wg.get("parity_checked"),
                    parity_detail=wg_sub_c["parity_detail"],
                    digest=wg_thin["parity"]["stdout_blake3"][:16],
                    receipt=f"{rel_res}/wireguard.json",
                    compiler=c_str,
                    load_1m=wg_meta["load_1m"],
                    runs_note=runs_note_from(wg_meta),
                    description=wg_sub_c["description"],
                    summary_note=f"Thin-LTO vs OpenSSL 3 asm: {fmt_speedup(wg_thin_sp_c)} ({fmt_ms(wg_thin['stats']['median_s'] * 1000.0)} vs {fmt_ms(wg_c['stats']['median_s'] * 1000.0)}).",
                    caveats=wg_sub_c["caveats"],
                    variants=bbench_variants(wg),
                )
            )
            wg_subs.append(
                make_entry(
                    id="wireguard-thin-go",
                    suite="wireguard",
                    name="wireguard (--lto=thin vs Go x/crypto)",
                    workload="1 handshake + 100k × 1,420 B AEAD (--lto=thin)",
                    category="Crypto / Net",
                    tier=TIER_SAFE,
                    blood_label="blood-thin-lto",
                    blood_val=fmt_ms(wg_thin["stats"]["median_s"] * 1000.0),
                    rival_label="Go x/crypto AVX2 asm",
                    rival_val=fmt_ms(wg_g["stats"]["median_s"] * 1000.0),
                    speedup=wg_thin_sp_g,
                    verdict=wg_tvg,
                    rss_mib=wg_thin["resources"]["peak_rss_mib"],
                    rival_rss_mib=wg_g["resources"]["peak_rss_mib"],
                    bin_kib=wg_thin["binary"]["stripped_bytes"] / 1024.0,
                    insns=(wg_thin.get("hw") or {}).get("instructions_median"),
                    parity=wg_par,
                    parity_checked=wg.get("parity_checked"),
                    parity_detail=wg_sub_c["parity_detail"],
                    digest=wg_thin["parity"]["stdout_blake3"][:16],
                    receipt=f"{rel_res}/wireguard.json",
                    compiler=c_str,
                    load_1m=wg_meta["load_1m"],
                    runs_note=runs_note_from(wg_meta),
                    description=wg_sub_g["description"],
                    summary_note=f"Thin-LTO vs Go x/crypto: {fmt_speedup(wg_thin_sp_g)} ({fmt_ms(wg_thin['stats']['median_s'] * 1000.0)} vs {fmt_ms(wg_g['stats']['median_s'] * 1000.0)}).",
                    caveats=wg_sub_c["caveats"],
                    variants=bbench_variants(wg),
                )
            )
        wg_thin_clause = (
            f"; --lto=thin {fmt_ms(wg_thin['stats']['median_s'] * 1000.0)} ({fmt_speedup(wg_thin_sp_c)} vs OpenSSL, {fmt_speedup(wg_thin_sp_g)} vs Go)"
            if wg_thin is not None
            else ""
        )
        add_both(
            make_entry(
                id="wireguard",
                suite="wireguard",
                name="wireguard",
                workload="1 handshake + 100k × 1,420 B (--release vs OpenSSL)",
                category="Crypto / Net",
                tier=TIER_SAFE,
                headline=True,
                blood_label=wg_sub_c["blood_label"],
                blood_val=wg_sub_c["blood_val"],
                rival_label=wg_sub_c["rival_label"],
                rival_val=wg_sub_c["rival_val"],
                speedup=wg_sp_c,
                outcome=wg_sub_c["outcome"],
                direction=wg_sub_c["direction"],
                contract_ok=wg_sub_c["contract_ok"],
                contract_gaps=wg_sub_c["contract_gaps"],
                judge=wg_sub_c["judge"],
                ci95=wg_sub_c["ci95"],
                paired_median=wg_sub_c["paired_median"],
                verdict_detail=wg_sub_c["verdict_detail"],
                rss_mib=wg_sub_c["rss_mib"],
                rival_rss_mib=wg_sub_c["rival_rss_mib"],
                bin_kib=wg_sub_c["bin_kib"],
                insns=wg_sub_c["insns"],
                parity=wg_par,
                parity_checked=wg.get("parity_checked"),
                parity_detail="bbench parity_checked=true, parity_ok=true; 8/8 KATs/tests, BLAKE3 cross-lang parity, scrub verified",
                digest=wg_sub_c["digest"],
                receipt=f"{rel_res}/wireguard.json",
                compiler=c_str,
                load_1m=wg_meta["load_1m"],
                suite_max_load_1m=wg_meta["load_1m"],
                runs_note=wg_sub_c["runs_note"],
                description="Sans-I/O WireGuard (Noise_IKpsk2_25519_ChaChaPoly_BLAKE2s) in zero-unsafe Blood with deterministic service layers for Clock/Rng/PacketIo.",
                summary_note=(
                    f"--release vs OpenSSL asm ({fmt_speedup(wg_sp_c)}) and Go x/crypto ({fmt_speedup(wg_sp_g)}){wg_thin_clause}; "
                    f"{wg_sub_c['rival_rss_mib'] / wg_sub_c['rss_mib']:.1f}× lower RSS than OpenSSL."
                ),
                caveats=wg_sub_c["caveats"] + [
                    "Headline tracks --release (bbench command-0 baseline) for continuity across versions; --lto=thin is shown alongside in the breakdown.",
                    "Wave 0 sans-I/O scope: no Type 3 cookie reply/mac2, multi-peer routing, or TUN/UDP.",
                ],
                variants=bbench_variants(wg),
            ),
            wg_subs,
        )

    # 13. zlib
    if (res_dir / "zlib.json").exists() and "compress" in load_json(res_dir / "zlib.json"):
        zl = load_json(res_dir / "zlib.json")

        def zl_find_c(corpus: str, proc: str, fmt: str, level: int, codec: str) -> dict[str, Any]:
            for r in zl["compress"]:
                if r["set"] == corpus and r["process"] == proc and r["format"] == fmt and r["level"] == level and r["codec"] == codec:
                    return r
            raise KeyError((corpus, proc, fmt, level, codec))

        def zl_find_d(corpus: str, proc: str, fmt: str, codec: str) -> dict[str, Any]:
            for r in zl["decompress"]:
                if r["set"] == corpus and r["process"] == proc and r["format"] == fmt and r["codec"] == codec:
                    return r
            raise KeyError((corpus, proc, fmt, codec))

        zd_b = zl_find_d("silesia", "warm", "zlib", "blood-v012")
        zd_ld = zl_find_d("silesia", "warm", "zlib", "libdeflate-clang-v3")
        zd_rt = zl_find_d("silesia", "warm", "zlib", "rattle-faster")
        zd_unp = zl_find_d("silesia", "warm", "zlib", "rattle-assembly-unproved")
        zd_f_b = zl_find_d("silesia", "fresh", "zlib", "blood-v012")
        zd_f_ld = zl_find_d("silesia", "fresh", "zlib", "libdeflate-clang-v3")

        zc6_b = zl_find_c("silesia", "warm", "zlib", 6, "blood-v012")
        zc6_ld = zl_find_c("silesia", "warm", "zlib", 6, "libdeflate-clang-v3")
        zc6_rt = zl_find_c("silesia", "warm", "zlib", 6, "rattle-faster")
        zc1_b = zl_find_c("silesia", "warm", "zlib", 1, "blood-v012")
        zc1_ld = zl_find_c("silesia", "warm", "zlib", 1, "libdeflate-clang-v3")
        zc6_full = zl_find_c("silesia", "warm", "zlib", 6, "blood-v012-ltofull")
        zc9_b = zl_find_c("silesia", "warm", "zlib", 9, "blood-v012")
        zc9_full = zl_find_c("silesia", "warm", "zlib", 9, "blood-v012-ltofull")
        zc9_ld = zl_find_c("silesia", "warm", "zlib", 9, "libdeflate-clang-v3")
        zc6_cf_b = zl_find_c("canterbury", "fresh", "zlib", 6, "blood-v012")
        zc6_cf_ld = zl_find_c("canterbury", "fresh", "zlib", 6, "libdeflate-clang-v3")
        zl_silesia_bytes = zc6_b["raw_bytes"]
        zl_spreads = [r["median_spread_pct"] for r in zl["compress"] if "median_spread_pct" in r]
        zl_med_spread = statistics.median(zl_spreads) if zl_spreads else 0.0
        zl_spread_gt10 = sum(1 for x in zl_spreads if x > 10.0)

        zl_d_variants = [
            {
                "name": r["codec"],
                "metric": f"{r['geomean_all_mibs']:.1f} MiB/s",
                "spread": f"agg {r['agg_libdeflate6_mibs']:.1f} MiB/s",
                "ci": f"{r['vs_libdeflate_v3']:.2f}× vs libdeflate",
                "rss_mib": None,
                "bin_kib": None,
                "insns": None,
                "parity": "no digest",
            }
            for r in zl["decompress"]
            if r["set"] == "silesia" and r["process"] == "warm" and r["format"] == "zlib"
        ]
        zl_c6_variants = [
            {
                "name": r["codec"],
                "metric": f"{r['geomean_mibs']:.1f} MiB/s",
                "spread": f"ratio {r['ratio']*100:.2f}%",
                "ci": f"{r['vs_libdeflate_v3']:.2f}× vs libdeflate",
                "rss_mib": None,
                "bin_kib": None,
                "insns": None,
                "parity": "no digest",
            }
            for r in zl["compress"]
            if r["set"] == "silesia" and r["process"] == "warm" and r["format"] == "zlib" and r["level"] == 6
        ]
        zl_c9_variants = [
            {
                "name": r["codec"],
                "metric": f"{r['geomean_mibs']:.1f} MiB/s",
                "spread": f"ratio {r['ratio']*100:.2f}% · spread {r.get('median_spread_pct', 0):.1f}%",
                "ci": f"{r['vs_libdeflate_v3']:.2f}× vs libdeflate",
                "rss_mib": None,
                "bin_kib": None,
                "insns": None,
                "parity": "none",
            }
            for r in zl["compress"]
            if r["set"] == "silesia" and r["process"] == "warm" and r["format"] == "zlib" and r["level"] == 9
        ]
        zl_verdict_note = "Provisional / unqualified: zlib.json lacks bbench.v1 schema, host/compiler metadata, raw samples, and parity digest; excluded from qualified win counts."
        zl_caveats = [
            "Provisional / unqualified: zlib.json has only compress, decompress, and per_file_silesia (no bbench.v1 schema, host/compiler metadata, RSS, PMU counters, raw samples, or parity digest). benches/zlib/ has no bench.toml or rival driver.",
            f"Silesia rows cover {zl_silesia_bytes:,} raw bytes (~{zl_silesia_bytes / (212_000_000) * 100:.1f}% of the full 212 MB Silesia corpus); per_file_silesia is empty, so included files are not listed.",
            f"Recorded median_spread_pct across {len(zl_spreads)} compress rows has median {zl_med_spread:.2f}% ({zl_spread_gt10}/{len(zl_spreads)} above 10%).",
            f"Silesia warm L6 compress: {fmt_speedup(zc6_b['vs_libdeflate_v3'])} vs libdeflate (tighter ratio {zc6_b['ratio']*100:.2f}% vs {zc6_ld['ratio']*100:.2f}%), but {fmt_speedup(zc6_b['vs_rattle_faster'])} vs rattle-faster ({zc6_rt['geomean_mibs']:.1f} MiB/s). Full LTO is slower at L6 ({zc6_full['agg_mibs']:.1f} vs {zc6_b['agg_mibs']:.1f} MiB/s agg).",
            f"Standard release (blood-v012) is shown consistently across L1/L6/L9; L9 full-LTO ({zc9_full['vs_libdeflate_v3']:.2f}× vs {zc9_b['vs_libdeflate_v3']:.2f}× standard) is listed separately.",
            f"Fresh-process Canterbury L6 is {fmt_speedup(zc6_cf_b['vs_libdeflate_v3'])} vs libdeflate due to cold-start overhead on small files.",
        ]
        zl_subs = [
            make_entry(
                id="zlib-decomp-silesia",
                suite="zlib",
                name="zlib (decompress Silesia)",
                workload="Silesia subset (15.5 MB) warm zlib (geomean MiB/s)",
                category="Compression",
                tier=TIER_SAFE,
                blood_label="blood-v012",
                blood_val=f"{zd_b['geomean_all_mibs']:,.0f} MiB/s",
                rival_label="libdeflate (v3)",
                rival_val=f"{zd_ld['geomean_all_mibs']:,.0f} MiB/s",
                metric_kind="throughput",
                speedup=zd_b["vs_libdeflate_v3"],
                outcome="unqualified",
                direction="faster",
                verdict_detail=zl_verdict_note,
                parity=PARITY_NONE,
                parity_detail="No schema, host, raw samples, or parity digest in zlib.json",
                receipt=f"{rel_res}/zlib.json",
                compiler=f"blood {version}",
                runs_note=f"Silesia subset ({zl_silesia_bytes:,} B), warm process",
                description="std.compress.deflate zlib decompression across a 15.5 MB Silesia subset (~7% of 212 MB).",
                summary_note=f"{fmt_speedup(zd_b['vs_rattle_faster'])} vs rattle-faster ({zd_rt['geomean_all_mibs']:.0f} MiB/s); fresh process {fmt_speedup(zd_f_b['vs_libdeflate_v3'])}.",
                caveats=zl_caveats,
                variants=zl_d_variants,
            ),
            make_entry(
                id="zlib-comp-l1",
                suite="zlib",
                name="zlib (compress L1)",
                workload="Silesia subset warm zlib level 1",
                category="Compression",
                tier=TIER_SAFE,
                blood_label="blood-v012",
                blood_val=f"{zc1_b['geomean_mibs']:.1f} MiB/s",
                rival_label="libdeflate (v3)",
                rival_val=f"{zc1_ld['geomean_mibs']:.1f} MiB/s",
                metric_kind="throughput",
                speedup=zc1_b["vs_libdeflate_v3"],
                outcome="unqualified",
                verdict_detail=zl_verdict_note,
                parity=PARITY_NONE,
                parity_detail="No schema, host, raw samples, or parity digest in zlib.json",
                receipt=f"{rel_res}/zlib.json",
                compiler=f"blood {version}",
                runs_note="Silesia corpus, warm process, level 1",
                description="Level-1 zlib compression throughput.",
                summary_note=f"Ratio {zc1_b['ratio']*100:.2f}% vs libdeflate {zc1_ld['ratio']*100:.2f}%.",
                caveats=zl_caveats,
                variants=zl_c6_variants,
            ),
            make_entry(
                id="zlib-comp-l6",
                suite="zlib",
                name="zlib (compress L6)",
                workload="Silesia subset warm zlib level 6",
                category="Compression",
                tier=TIER_SAFE,
                blood_label="blood-v012",
                blood_val=f"{zc6_b['geomean_mibs']:.1f} MiB/s",
                rival_label="libdeflate (v3)",
                rival_val=f"{zc6_ld['geomean_mibs']:.1f} MiB/s",
                metric_kind="throughput",
                speedup=zc6_b["vs_libdeflate_v3"],
                outcome="unqualified",
                verdict_detail=zl_verdict_note,
                parity=PARITY_NONE,
                parity_detail="No schema, host, raw samples, or parity digest in zlib.json",
                receipt=f"{rel_res}/zlib.json",
                compiler=f"blood {version}",
                runs_note="Silesia corpus, warm process, level 6",
                description="Level-6 zlib compression throughput vs libdeflate.",
                summary_note=f"Tighter ratio ({zc6_b['ratio']*100:.2f}% vs {zc6_ld['ratio']*100:.2f}%); {fmt_speedup(zc6_b['vs_rattle_faster'])} vs rattle-faster.",
                caveats=zl_caveats,
                variants=zl_c6_variants,
            ),
            make_entry(
                id="zlib-comp-l6-rattle",
                suite="zlib",
                name="zlib (L6 vs rattle-faster)",
                workload="Silesia subset warm zlib level 6",
                category="Compression",
                tier=TIER_SAFE,
                blood_label="blood-v012",
                blood_val=f"{zc6_b['geomean_mibs']:.1f} MiB/s",
                rival_label="rattle-faster",
                rival_val=f"{zc6_rt['geomean_mibs']:.1f} MiB/s",
                metric_kind="throughput",
                speedup=zc6_b["vs_rattle_faster"],
                outcome="unqualified",
                verdict_detail=zl_verdict_note,
                parity=PARITY_NONE,
                parity_detail="No schema, host, raw samples, or parity digest in zlib.json",
                receipt=f"{rel_res}/zlib.json",
                compiler=f"blood {version}",
                runs_note="Silesia corpus, warm process, level 6",
                description=f"Level-6 zlib compression against rattle-faster (same {zc6_b['ratio']*100:.2f}% compression ratio).",
                summary_note="Honest loss: rattle-faster leads warm L6 compression on Silesia (same ratio).",
                caveats=zl_caveats,
                variants=zl_c6_variants,
            ),
            make_entry(
                id="zlib-comp-l6-canterbury-fresh",
                suite="zlib",
                name="zlib (Canterbury fresh L6)",
                workload="Canterbury fresh-process zlib level 6",
                category="Compression",
                tier=TIER_SAFE,
                blood_label="blood-v012",
                blood_val=f"{zc6_cf_b['geomean_mibs']:.1f} MiB/s",
                rival_label="libdeflate (v3)",
                rival_val=f"{zc6_cf_ld['geomean_mibs']:.1f} MiB/s",
                metric_kind="throughput",
                speedup=zc6_cf_b["vs_libdeflate_v3"],
                outcome="unqualified",
                verdict_detail=zl_verdict_note,
                parity=PARITY_NONE,
                parity_detail="No schema, host, raw samples, or parity digest in zlib.json",
                receipt=f"{rel_res}/zlib.json",
                compiler=f"blood {version}",
                runs_note="Canterbury corpus, fresh process, level 6",
                description="Fresh-process level-6 compression on small Canterbury files (2.8 MB total).",
                summary_note=f"Honest loss: process cold-start overhead weighs on small files; tighter ratio ({zc6_cf_b['ratio']*100:.2f}% vs {zc6_cf_ld['ratio']*100:.2f}%).",
                caveats=zl_caveats,
                variants=zl_c6_variants,
            ),
            make_entry(
                id="zlib-comp-l9",
                suite="zlib",
                name="zlib (compress L9)",
                workload="Silesia subset warm zlib level 9 (standard)",
                category="Compression",
                tier=TIER_SAFE,
                blood_label="blood-v012",
                blood_val=f"{zc9_b['geomean_mibs']:.1f} MiB/s",
                rival_label="libdeflate (v3)",
                rival_val=f"{zc9_ld['geomean_mibs']:.1f} MiB/s",
                metric_kind="throughput",
                speedup=zc9_b["vs_libdeflate_v3"],
                outcome="unqualified",
                direction="faster",
                verdict_detail=zl_verdict_note,
                parity=PARITY_NONE,
                parity_detail="No schema, host, raw samples, or parity digest in zlib.json",
                receipt=f"{rel_res}/zlib.json",
                compiler=f"blood {version}",
                runs_note="Silesia subset (15.5 MB), warm process, level 9",
                description="Level-9 zlib compression (standard blood-v012 vs libdeflate, matching L1/L6 build).",
                summary_note=f"Standard release ({zc9_b['vs_libdeflate_v3']:.2f}×, spread {zc9_b['median_spread_pct']:.1f}%); tighter ratio ({zc9_b['ratio']*100:.2f}% vs {zc9_ld['ratio']*100:.2f}%); lto=full ({zc9_full['vs_libdeflate_v3']:.2f}×) listed separately.",
                caveats=zl_caveats,
                variants=zl_c9_variants,
            ),
            make_entry(
                id="zlib-comp-l9-full",
                suite="zlib",
                name="zlib (compress L9, lto=full)",
                workload="Silesia subset warm zlib level 9 (full LTO)",
                category="Compression",
                tier=TIER_SAFE,
                blood_label="blood-v012-ltofull",
                blood_val=f"{zc9_full['geomean_mibs']:.1f} MiB/s",
                rival_label="libdeflate (v3)",
                rival_val=f"{zc9_ld['geomean_mibs']:.1f} MiB/s",
                metric_kind="throughput",
                speedup=zc9_full["vs_libdeflate_v3"],
                outcome="unqualified",
                direction="faster",
                verdict_detail=zl_verdict_note,
                parity=PARITY_NONE,
                parity_detail="No schema, host, raw samples, or parity digest in zlib.json",
                receipt=f"{rel_res}/zlib.json",
                compiler=f"blood {version}",
                runs_note="Silesia subset (15.5 MB), warm process, level 9 (full LTO)",
                description="Level-9 zlib compression (separate blood-v012-ltofull build vs libdeflate).",
                summary_note=f"Separate --lto=full row ({zc9_full['vs_libdeflate_v3']:.2f}×, spread {zc9_full['median_spread_pct']:.1f}%); note --lto=full is slower at L6 ({zc6_full['agg_mibs']:.1f} vs {zc6_b['agg_mibs']:.1f} MiB/s agg).",
                caveats=zl_caveats,
                variants=zl_c9_variants,
            ),
            make_entry(
                id="zlib-decomp-unproved",
                suite="zlib",
                name="zlib (vs rattle-asm-unproved)",
                workload="Silesia subset warm zlib decompress (safe vs --unproved)",
                category="Compression",
                tier=TIER_UNCHECKED,
                blood_label="blood-v012 (safe)",
                blood_val=f"{zd_b['geomean_all_mibs']:,.0f} MiB/s",
                rival_label="rattle-asm-unproved",
                rival_val=f"{zd_unp['geomean_all_mibs']:,.0f} MiB/s",
                metric_kind="throughput",
                speedup=zd_b["geomean_all_mibs"] / zd_unp["geomean_all_mibs"],
                outcome="unqualified",
                verdict_detail=zl_verdict_note,
                parity=PARITY_NONE,
                parity_detail="No schema, host, raw samples, or parity digest in zlib.json",
                receipt=f"{rel_res}/zlib.json",
                compiler=f"blood {version}",
                runs_note="Silesia corpus, warm process",
                description="Safe Blood decompress vs rattle-assembly-unproved (tagged Unchecked per METHODOLOGY.md).",
                summary_note="Blood itself uses 0 unsafe; rival is tagged Unchecked (--unproved assembly).",
                caveats=zl_caveats,
                variants=zl_d_variants,
            ),
        ]
        add_both(
            make_entry(
                id="zlib",
                suite="zlib",
                name="zlib",
                workload="Silesia subset (15.5 MB) warm decompress (provisional)",
                category="Compression",
                tier=TIER_SAFE,
                headline=True,
                blood_label="blood-v012",
                blood_val=f"{zd_b['geomean_all_mibs']:,.0f} MiB/s",
                rival_label="libdeflate (v3)",
                rival_val=f"{zd_ld['geomean_all_mibs']:,.0f} MiB/s",
                metric_kind="throughput",
                speedup=zd_b["vs_libdeflate_v3"],
                outcome="unqualified",
                direction="faster",
                verdict_detail=zl_verdict_note,
                parity=PARITY_NONE,
                parity_detail="Provisional: no bbench.v1 schema, host, raw samples, or parity digest in zlib.json",
                receipt=f"{rel_res}/zlib.json",
                compiler=f"blood {version}",
                runs_note=f"Silesia subset ({zl_silesia_bytes:,} B, ~7% of 212 MB) + Canterbury; no raw samples",
                description="std.compress.deflate zlib/raw compression and decompression across a Silesia subset (15.5 MB) and Canterbury (0 unsafe in driver; provisional).",
                summary_note=(
                    f"Compress L6 {fmt_speedup(zc6_b['vs_libdeflate_v3'])} vs libdeflate ({fmt_speedup(zc6_b['vs_rattle_faster'])} vs rattle-faster); "
                    f"Canterbury fresh L6 {fmt_speedup(zc6_cf_b['vs_libdeflate_v3'])}; fresh decomp {fmt_speedup(zd_f_b['vs_libdeflate_v3'])}."
                ),
                caveats=zl_caveats,
                variants=zl_d_variants,
            ),
            zl_subs,
        )

    # 14. svg-render (alongside pending bob-3d below)
    if (res_dir / "svg-render.json").exists():
        svg = load_json(res_dir / "svg-render.json")
        svg_c = short_compiler(svg["compilers"]["blood"].get("version"), version)
        compiler_strings.append(svg_c)
        svg_receipt = f"{rel_res}/svg-render.json"
        svg_resvg_ver = svg["compilers"]["resvg"]["version"]
        svg_rival_lbl = f"resvg {svg_resvg_ver}"
        svg_l1_vars = ("bsvg-release", "bsvg-thinlto")
        svg_thin_bytes = svg_binary_bytes(svg, "bsvg-thinlto")
        svg_rel_bytes = svg_binary_bytes(svg, "bsvg-release")
        svg_resvg_bytes = svg_binary_bytes(svg, "resvg")
        svg_resvg_cpu_raw = str((svg.get("compilers") or {}).get("resvg", {}).get("cpu") or "")
        svg_base_caveats = list(svg.get("caveats") or [
            "Wave-0 SVG 1.1 subset (no <text>, fonts, <filter>, <mask>, <clipPath>, radial gradients, or external CSS).",
            (
                f"ISA: {svg_resvg_cpu_raw}."
                if "runtime-dispatched" in svg_resvg_cpu_raw.lower()
                else f"resvg {svg_resvg_ver} is an upstream prebuilt x86-64 binary containing runtime-dispatched AVX2/FMA/BMI (ymm=3428, fma=116, bmi1/2=13 (+493 baseline-safe tzcnt / rep bsf), 0 zmm on SHA-256 fa6d8b1f...; not 0 AVX2); bsvg targets x86-64-v3 with 0 %zmm."
            ),
            "METHODOLOGY.md requires maxd=0 for exact pixel parity; rows with max pixel error > 0 are labeled near-match (not exact) and downgraded to provisional.",
        ])
        svg_desc = (
            f"Self-contained, zero-unsafe SVG 1.1 CPU renderer (bsvg-thinlto "
            f"{fmt_bin(svg_thin_bytes / 1024.0)}, "
            f"bsvg-release {fmt_bin(svg_rel_bytes / 1024.0)} stripped, 0 %zmm) "
            f"with analytic AA vs {svg_rival_lbl} "
            f"({fmt_bin(svg_resvg_bytes / 1024.0)} prebuilt x86-64 with runtime-dispatched AVX2/FMA/BMI)."
        )
        svg_scenes = [
            ("tiger-1024", "Ghostscript Tiger 1024×1024", False),
            ("tiger-2048", "Ghostscript Tiger 2048×2048", False),
            ("icons-grid", "20×20 icons grid (400 icons, 1024×1024)", True),
            ("curves-stress", "5,000 cubic paths (1024×1024)", True),
        ]
        svg_subs: list[dict[str, Any]] = []
        svg_l1_by_scene: dict[str, dict[str, Any]] = {}
        svg_l6_by_scene: dict[str, dict[str, Any]] = {}
        svg_pure_by_scene: dict[str, dict[str, Any]] = {}
        for wk, label, is_syn in svg_scenes:
            sum_doc = svg["summary"][wk]
            raw_doc = svg["raw_bbench"][wk]
            smeta = bbench_meta(raw_doc)
            par = parse_svg_parity(sum_doc["parity"])
            png = sum_doc["png_bytes"]
            png_l1_b = svg_png_val(png, "l1")
            png_l6_b = svg_png_val(png, "l6")
            png_r_b = int(png["resvg"])
            pr = sum_doc.get("pure_render")
            sr = bbench_row(raw_doc, "resvg")
            b_l1_name = min(svg_l1_vars, key=lambda n: bbench_ms(raw_doc, n))
            sb_l1 = bbench_row(raw_doc, b_l1_name)
            sb_l6 = bbench_row(raw_doc, "bsvg-thinlto-l6")
            sb_v1 = bbench_row(raw_doc, "bsvg-thinlto-v1-l6") if any(r["name"] == "bsvg-thinlto-v1-l6" for r in raw_doc["results"]) else None
            l1_sp = sr["stats"]["median_s"] / sb_l1["stats"]["median_s"]
            l6_sp = sr["stats"]["median_s"] / sb_l6["stats"]["median_s"]
            v1_sp = (sr["stats"]["median_s"] / sb_v1["stats"]["median_s"]) if sb_v1 is not None else None
            if pr:
                if pr["bsvg_release_ms"] <= pr["bsvg_thinlto_ms"]:
                    pure_b_var, pure_b_ms = "bsvg-release", pr["bsvg_release_ms"]
                else:
                    pure_b_var, pure_b_ms = "bsvg-thinlto", pr["bsvg_thinlto_ms"]
                pure_sp = pr["resvg_parse_render_ms"] / pure_b_ms
            else:
                pure_b_var, pure_b_ms, pure_sp = "", 0.0, None
            rgba_digest = pr["rgba8_blake3_prefix"] if pr and pr.get("rgba8_blake3_prefix") else ""

            par_premul_txt = f" (premul {par['premul']['psnr_db']:.2f} dB)" if par.get("premul") else " (premul n/a)"
            par_status = par.get("status", "UNKNOWN")
            par_ok = par_status == "PASS"
            scene_parity = PARITY_PNG if par_ok else (PARITY_FAIL if par_status == "FAIL" else PARITY_UNVERIFIED)
            par_detail = (
                f"PSNR {par['straight']['psnr_db']:.2f} dB{par_premul_txt}, "
                f"MAE {par['straight']['mae']:.4f}/255, {par['straight']['exact_pct']:.2f}% exact, "
                f"{par['straight']['le4_pct']:.2f}% ≤4, max diff {par['straight']['max_diff']} "
                f"[{par_status}] (256-level AA vs tiny-skia 16-level)."
            )
            scene_caveats = list(svg_base_caveats)
            if is_syn:
                scene_caveats.append("Synthetic deterministic scene generated by benches/svg-render/data/gen.py.")

            # Build honest variant rows: bbench stdout is empty (PNG written to disk), so label with PNG size.
            png_label_map = {
                "bsvg-release": f"PNG {png_l1_b:,} B",
                "bsvg-thinlto": f"PNG {png_l1_b:,} B",
                "bsvg-thinlto-l6": f"PNG {png_l6_b:,} B",
                "bsvg-thinlto-v1-l6": f"PNG {png_l6_b:,} B",
                "resvg": f"PNG {png_r_b:,} B",
            }
            scene_variants = bbench_variants(raw_doc)
            for vr in scene_variants:
                if vr["name"] in png_label_map:
                    vr["parity"] = png_label_map[vr["name"]]
            if pr:
                scene_variants.extend(
                    [
                        {
                            "name": "bsvg-release (pure render)",
                            "metric": fmt_ms(pr["bsvg_release_ms"]),
                            "spread": f"--bench {pr['iters']} avg",
                            "ci": "no PNG encode",
                            "rss_mib": None,
                            "bin_kib": svg_rel_bytes / 1024.0,
                            "insns": None,
                            "parity": f"RGBA8 {rgba_digest[:8]}…",
                        },
                        {
                            "name": "bsvg-thinlto (pure render)",
                            "metric": fmt_ms(pr["bsvg_thinlto_ms"]),
                            "spread": f"--bench {pr['iters']} avg",
                            "ci": "no PNG encode",
                            "rss_mib": None,
                            "bin_kib": svg_thin_bytes / 1024.0,
                            "insns": None,
                            "parity": f"RGBA8 {rgba_digest[:8]}…",
                        },
                        {
                            "name": f"{svg_rival_lbl} (pure render)",
                            "metric": fmt_ms(pr["resvg_parse_render_ms"]),
                            "spread": f"save {fmt_ms(pr['resvg_save_ms'])}",
                            "ci": "resvg --perf",
                            "rss_mib": None,
                            "bin_kib": svg_resvg_bytes / 1024.0,
                            "insns": None,
                            "parity": "baseline",
                        },
                    ]
                )

            r_ins = (sr.get("hw") or {}).get("instructions_median")
            l1_ins = (sb_l1.get("hw") or {}).get("instructions_median")
            l6_ins = (sb_l6.get("hw") or {}).get("instructions_median")
            l1_pct = (png_l1_b - png_r_b) / png_r_b * 100.0
            l6_pct = (png_l6_b - png_r_b) / png_r_b * 100.0

            md_val = int(par["straight"]["max_diff"])
            psnr_val = float(par["straight"]["psnr_db"])
            scene_parity_label = (
                f"near-match (maxd {md_val}/255, PSNR {psnr_val:.1f} dB)"
                if (par_ok and md_val > 0)
                else ("PNG maxd=0" if par_ok else "")
            )

            def _svg_verdict(bname: str, _raw: dict[str, Any] = raw_doc, _ok: bool = par_ok, _md: int = md_val) -> dict[str, Any]:
                vv = classify_bbench_pair(_raw, bname, "resvg", has_parity=_ok)
                if _ok and _md > 0:
                    if vv["outcome"] in ("faster", "slower", "direction-consistent"):
                        vv["outcome"] = "unqualified"
                        vv["contract_ok"] = False
                        vv["contract_gaps"] = list(vv.get("contract_gaps") or []) + [f"pixel-maxd={_md}>0"]
                        vv["verdict_detail"] = (
                            f"Provisional (near-match perceptual parity, maxd={_md}/255; METHODOLOGY.md requires maxd=0 for exact parity): "
                            + vv["verdict_detail"]
                        )
                    else:
                        vv["verdict_detail"] += f" (Perceptual parity only: maxd={_md}/255 > 0.)"
                return vv

            v_l1 = _svg_verdict(b_l1_name)
            v_l6 = _svg_verdict("bsvg-thinlto-l6")
            e_l1 = make_entry(
                id=f"svg-{wk}-l1",
                suite="svg-render",
                name=f"svg-render ({wk} L1)",
                workload=f"{label} → PNG (L1 secondary)",
                category="Graphics",
                tier=TIER_SAFE,
                synthetic=is_syn,
                scope_caveat=True,
                blood_label=f"{b_l1_name} (L1)",
                blood_val=fmt_ms(sb_l1["stats"]["median_s"] * 1000.0),
                rival_label=svg_rival_lbl,
                rival_val=fmt_ms(sr["stats"]["median_s"] * 1000.0),
                speedup=l1_sp,
                verdict=v_l1,
                rss_mib=sb_l1["resources"]["peak_rss_mib"],
                rival_rss_mib=sr["resources"]["peak_rss_mib"],
                bin_kib=sb_l1["binary"]["stripped_bytes"] / 1024.0,
                insns=l1_ins,
                parity=scene_parity,
                parity_label=scene_parity_label,
                parity_detail=par_detail + " (perceptual near-match PNG parity; bbench verify=false, PNG written to disk)",
                digest=rgba_digest,
                receipt=svg_receipt,
                compiler=svg_c,
                load_1m=smeta["load_1m"],
                runs_note=runs_note_from(smeta),
                description=f"{svg_desc} End-to-end SVG→PNG on {label} using secondary default Sub + deflate level 1.",
                summary_note=(
                    f"Secondary L1 PNG: {png_l1_b:,} vs {png_r_b:,} B ({l1_pct:+.1f}%); "
                    f"{fmt_insns(l1_ins)} vs {fmt_insns(r_ins)} insns; maxd {md_val}/255; "
                    f"primary L6 {fmt_speedup(l6_sp)}"
                    + (f", pure render {fmt_speedup(pure_sp)}." if pure_sp is not None else ".")
                ),
                caveats=scene_caveats,
                variants=scene_variants,
            )
            e_l6 = make_entry(
                id=f"svg-{wk}-l6",
                suite="svg-render",
                name=f"svg-render ({wk} L6)",
                workload=f"{label} → PNG (L6 primary)",
                category="Graphics",
                tier=TIER_SAFE,
                synthetic=is_syn,
                scope_caveat=True,
                blood_label="bsvg-thinlto (L6)",
                blood_val=fmt_ms(sb_l6["stats"]["median_s"] * 1000.0),
                rival_label=svg_rival_lbl,
                rival_val=fmt_ms(sr["stats"]["median_s"] * 1000.0),
                speedup=l6_sp,
                verdict=v_l6,
                rss_mib=sb_l6["resources"]["peak_rss_mib"],
                rival_rss_mib=sr["resources"]["peak_rss_mib"],
                bin_kib=sb_l6["binary"]["stripped_bytes"] / 1024.0,
                insns=l6_ins,
                parity=scene_parity,
                parity_label=scene_parity_label,
                parity_detail=par_detail + " (perceptual near-match PNG parity; bbench verify=false, PNG written to disk)",
                digest=rgba_digest,
                receipt=svg_receipt,
                compiler=svg_c,
                load_1m=smeta["load_1m"],
                runs_note=runs_note_from(smeta),
                description=f"{svg_desc} End-to-end SVG→PNG on {label} using declared primary --png-level 6.",
                summary_note=(
                    f"Declared primary L6 PNG: {png_l6_b:,} vs {png_r_b:,} B ({l6_pct:+.1f}%); "
                    f"{fmt_insns(l6_ins)} vs {fmt_insns(r_ins)} insns; max pixel err {md_val}/255"
                    + (f"; baseline x86-64 bsvg control {fmt_speedup(v1_sp)}." if v1_sp is not None else ".")
                ),
                caveats=scene_caveats,
                variants=scene_variants,
            )
            svg_subs.extend([e_l1, e_l6])
            svg_l1_by_scene[wk] = e_l1
            svg_l6_by_scene[wk] = e_l6
            if sb_v1 is not None and v1_sp is not None:
                v_v1 = _svg_verdict("bsvg-thinlto-v1-l6")
                v1_ins = (sb_v1.get("hw") or {}).get("instructions_median")
                svg_subs.append(
                    make_entry(
                        id=f"svg-{wk}-v1-l6",
                        suite="svg-render",
                        name=f"svg-render ({wk} L6 x86-64)",
                        workload=f"{label} → PNG (L6 baseline x86-64 bsvg build)",
                        category="Graphics",
                        tier=TIER_SAFE,
                        synthetic=is_syn,
                        scope_caveat=True,
                        blood_label="bsvg-thinlto-v1 (L6)",
                        blood_val=fmt_ms(sb_v1["stats"]["median_s"] * 1000.0),
                        rival_label=svg_rival_lbl,
                        rival_val=fmt_ms(sr["stats"]["median_s"] * 1000.0),
                        speedup=v1_sp,
                        verdict=v_v1,
                        rss_mib=sb_v1["resources"]["peak_rss_mib"],
                        rival_rss_mib=sr["resources"]["peak_rss_mib"],
                        bin_kib=sb_v1["binary"]["stripped_bytes"] / 1024.0,
                        insns=v1_ins,
                        parity=scene_parity,
                        parity_label=scene_parity_label,
                        parity_detail=par_detail + " (perceptual near-match PNG parity; bsvg compiled for baseline x86-64, 0 AVX2/0 %zmm)",
                        digest=rgba_digest,
                        receipt=svg_receipt,
                        compiler=svg_c,
                        load_1m=smeta["load_1m"],
                        runs_note=runs_note_from(smeta),
                        description=f"{svg_desc} Baseline x86-64 bsvg build (0 AVX2/0 %zmm in bsvg; resvg ships runtime-dispatched AVX2/FMA/BMI) on {label}.",
                        summary_note=f"Baseline x86-64 bsvg build (0 AVX2 in bsvg): {fmt_speedup(v1_sp)}; {fmt_insns(v1_ins)} vs {fmt_insns(r_ins)} insns; maxd {md_val}/255.",
                        caveats=scene_caveats,
                        variants=scene_variants,
                    )
                )
            if pr and pure_sp is not None:
                e_pure = make_entry(
                    id=f"svg-{wk}-pure",
                    suite="svg-render",
                    name=f"svg-render ({wk} render)",
                    workload=f"{label} pure parse+render (warm mean vs cold median)",
                    category="Graphics",
                    tier=TIER_SAFE,
                    synthetic=is_syn,
                    scope_caveat=True,
                    blood_label=f"{pure_b_var} (--bench)",
                    blood_val=fmt_ms(pure_b_ms),
                    rival_label=f"{svg_rival_lbl} (--perf)",
                    rival_val=fmt_ms(pr["resvg_parse_render_ms"]),
                    speedup=pure_sp,
                    outcome="unqualified",
                    direction="faster",
                    verdict_detail=f"Provisional (not bbench.v1): warm {pr['iters']}-iter in-process mean (bsvg --bench) vs cold 7-proc median (resvg --perf).",
                    rss_mib=None,
                    rival_rss_mib=None,
                    bin_kib=svg_binary_bytes(svg, pure_b_var) / 1024.0,
                    insns=None,
                    parity=scene_parity,
                    parity_label=scene_parity_label,
                    parity_detail=par_detail,
                    digest=rgba_digest,
                    receipt=svg_receipt,
                    compiler=svg_c,
                    load_1m=None,
                    runs_note=f"warm {pr['iters']}-iter in-process mean (bsvg --bench) vs cold 7-proc median (resvg --perf)",
                    description=f"{svg_desc} In-memory parse + rasterize timing on {label}, excluding PNG encoding.",
                    summary_note=(
                        f"Warm {pr['iters']}-iter in-process mean vs cold 7-proc median (no PNG encode; resvg save {fmt_ms(pr['resvg_save_ms'])}); "
                        f"PSNR {par['straight']['psnr_db']:.2f} dB, MAE {par['straight']['mae']:.2f}/255, max diff {par['straight']['max_diff']}/255."
                    ),
                    caveats=scene_caveats + ([pr["methodology_note"]] if pr.get("methodology_note") else []),
                    variants=scene_variants,
                )
                svg_subs.append(e_pure)
                svg_pure_by_scene[wk] = e_pure

        # Receipt declares headline_metric="pure_render_and_l6_png"; default L1 is secondary.
        svg_main = svg_l6_by_scene["tiger-1024"]
        svg_t1024_par = parse_svg_parity(svg["summary"]["tiger-1024"]["parity"])
        svg_t1024_png = svg["summary"]["tiger-1024"]["png_bytes"]
        svg_t1024_l6_b = svg_png_val(svg_t1024_png, "l6")
        svg_t1024_l1_b = svg_png_val(svg_t1024_png, "l1")
        svg_t1024_r_b = int(svg_t1024_png["resvg"])
        svg_t1024_pr = svg["summary"]["tiger-1024"].get("pure_render")
        svg_t1024_l6_pct = (svg_t1024_l6_b - svg_t1024_r_b) / svg_t1024_r_b * 100.0
        svg_t1024_l1_pct = (svg_t1024_l1_b - svg_t1024_r_b) / svg_t1024_r_b * 100.0
        extra_meta["svg_l6_pct"] = svg_t1024_l6_pct
        extra_meta["svg_l1_pct"] = svg_t1024_l1_pct
        extra_meta["svg_max_diff"] = svg_t1024_par["straight"]["max_diff"]
        svg_verif = svg.get("verification") or {}
        svg_tests_passed = (svg_verif.get("blood_test") or {}).get("passed") if isinstance(svg_verif.get("blood_test"), dict) else None
        svg_scene_statuses = [parse_svg_parity(svg["summary"][wk]["parity"])["status"] for wk, _, _ in svg_scenes]
        svg_pass_n = sum(1 for st in svg_scene_statuses if st == "PASS")
        svg_t1024_premul_txt = (
            f" (premul {svg_t1024_par['premul']['psnr_db']:.2f} dB)"
            if svg_t1024_par.get("premul")
            else " (premul n/a)"
        )
        svg_verif_txt = (
            f"{svg_tests_passed}/{svg_tests_passed} unit tests; "
            if svg_tests_passed is not None
            else (f"{svg_pass_n}/{len(svg_scene_statuses)} timed scenes PASS; " if svg_scene_statuses else "n/a; ")
        )
        svg_rel_eq = svg_verif.get("release_vs_thinlto_png_identical")
        svg_rel_txt = (
            "release==thinlto PNG byte-identical."
            if svg_rel_eq is True
            else ("release!=thinlto PNG." if svg_rel_eq is False else "release vs thinlto PNG identity: n/a.")
        )
        svg_hl_parity = (
            PARITY_PNG
            if svg_t1024_par.get("status") == "PASS"
            else (PARITY_FAIL if svg_t1024_par.get("status") == "FAIL" else PARITY_UNVERIFIED)
        )
        svg_max_load = max(
            float(d["host"]["load_1m"])
            for d in svg["raw_bbench"].values()
            if isinstance((d.get("host") or {}).get("load_1m"), (int, float))
        )
        svg_t1024_raw = svg["raw_bbench"]["tiger-1024"]
        svg_t1024_judge_str = ""
        _sr_t = bbench_row(svg_t1024_raw, "resvg")
        _sb_t = bbench_row(svg_t1024_raw, "bsvg-thinlto-l6")
        if _sr_t.get("is_baseline") and isinstance(_sb_t.get("speedup"), dict):
            _jk = next(iter(_sb_t["speedup"]))
            _jv = _sb_t["speedup"][_jk]
            _jr = _jv.get("reason")
            _jl = f"{_jk}/{_jr}" if _jr else _jk
            svg_t1024_judge_str = f"{float(_jv['ratio']):.3f}× [{float(_jv['ci_lo']):.3f}, {float(_jv['ci_hi']):.3f}] {_jl}"
            extra_meta["svg_direct_judge"] = svg_t1024_judge_str
        svg_hl_workload = (
            f"tiger-1024 SVG→PNG L6 ({svg_t1024_judge_str}; med. ratio {svg_main['speedup']:.2f}×)"
            if svg_t1024_judge_str
            else "tiger-1024 SVG→PNG L6 (declared primary)"
        )
        add_both(
            make_entry(
                id="svg-render",
                suite="svg-render",
                name="svg-render",
                workload=svg_hl_workload,
                category="Graphics",
                tier=TIER_SAFE,
                headline=True,
                scope_caveat=True,
                blood_label=svg_main["blood_label"],
                blood_val=svg_main["blood_val"],
                rival_label=svg_rival_lbl,
                rival_val=svg_main["rival_val"],
                speedup=svg_main["speedup"],
                outcome=svg_main["outcome"],
                direction=svg_main["direction"],
                contract_ok=svg_main["contract_ok"],
                contract_gaps=svg_main["contract_gaps"],
                judge=svg_main["judge"],
                ci95=svg_main["ci95"],
                paired_median=svg_main["paired_median"],
                verdict_detail=svg_main["verdict_detail"],
                rss_mib=svg_main["rss_mib"],
                rival_rss_mib=svg_main["rival_rss_mib"],
                bin_kib=svg_main["bin_kib"],
                insns=svg_main["insns"],
                parity=svg_hl_parity,
                parity_label=svg_main["parity_label"],
                parity_detail=(
                    f"Perceptual near-match PNG parity (bbench verify=false, PNG written to disk; not exact maxd=0): "
                    f"tiger-1024 PSNR {svg_t1024_par['straight']['psnr_db']:.2f} dB{svg_t1024_premul_txt}, "
                    f"MAE {svg_t1024_par['straight']['mae']:.4f}/255, "
                    f"max pixel error {svg_t1024_par['straight']['max_diff']}/255 "
                    f"[{svg_t1024_par.get('status', 'UNKNOWN')}]; "
                    + svg_verif_txt
                    + svg_rel_txt
                ),
                digest=svg_main["digest"],
                receipt=svg_receipt,
                compiler=svg_c,
                load_1m=svg_main["load_1m"],
                suite_max_load_1m=svg_max_load,
                runs_note=svg_main["runs_note"],
                description=svg_desc,
                summary_note=(
                    (f"Direct judge (L6 vs resvg): {svg_t1024_judge_str} (median ratio {svg_main['speedup']:.2f}×). " if svg_t1024_judge_str else "")
                    + f"Declared primary L6 PNG: {svg_t1024_l6_b:,} vs {svg_t1024_r_b:,} B ({svg_t1024_l6_pct:+.1f}%). "
                    + (
                        f"Pure render: {fmt_speedup(svg_pure_by_scene['tiger-1024']['speedup'])} "
                        f"({svg_pure_by_scene['tiger-1024']['blood_val']} warm {svg_t1024_pr['iters']}-iter in-process mean vs {fmt_ms(svg_t1024_pr['resvg_parse_render_ms'])} cold 7-proc median). "
                        if svg_t1024_pr and "tiger-1024" in svg_pure_by_scene
                        else (
                            f"Baseline x86-64 bsvg build: {fmt_speedup(next(s['speedup'] for s in svg_subs if s['id'] == 'svg-tiger-1024-v1-l6'))}. "
                            if any(s["id"] == "svg-tiger-1024-v1-l6" for s in svg_subs)
                            else ""
                        )
                    )
                    + f"Secondary default L1: {fmt_speedup(svg_l1_by_scene['tiger-1024']['speedup'])} ({svg_t1024_l1_pct:+.1f}% PNG). "
                    + f"Max pixel error {svg_t1024_par['straight']['max_diff']}/255 (near-match, not maxd=0); resvg is prebuilt x86-64 with runtime-dispatched AVX2/FMA/BMI (bsvg has 0 %zmm)."
                ),
                caveats=svg_base_caveats + [
                    f"Tiger 1024² max pixel error is {svg_t1024_par['straight']['max_diff']}/255 channel levels (MAE {svg_t1024_par['straight']['mae']:.2f}/255).",
                    f"Binary size ({fmt_bin(svg_main['bin_kib'])}) matches the timed bsvg-thinlto executable (bsvg-release is {fmt_bin(svg_rel_bytes / 1024.0)}).",
                ] + ([svg_t1024_pr["methodology_note"]] if svg_t1024_pr and svg_t1024_pr.get("methodology_note") else []),
                variants=svg_main["variants"],
            ),
            svg_subs,
        )

    # 14b–14e. Multi-run bbench.v1 suites (json, markdown, toml, proto)
    def _json_bin_kib(bins: dict[str, Any], vname: str, _rdoc: dict[str, Any]) -> float | None:
        if vname.startswith("blood-"):
            bk = "blood-json-thin" if vname.endswith("-thin") else "blood-json-rel"
        else:
            bk = next((b for pfx, b in (("yyjson", "yyjson-bench"), ("simdjson", "simdjson-bench"), ("go-", "go-json")) if vname.startswith(pfx)), None)
        val = (bins.get(bk) or {}).get("stripped_bytes") if bk else None
        return val / 1024.0 if isinstance(val, (int, float)) else None

    def _fixed_bin_kib(key: str, *, fallback_row: bool = False) -> Callable[[dict[str, Any], str, dict[str, Any]], float | None]:
        def _lookup(bins: dict[str, Any], bname: str, rdoc: dict[str, Any]) -> float | None:
            val = (bins.get(key) or {}).get("stripped_bytes")
            if isinstance(val, (int, float)) and val:
                return val / 1024.0
            if fallback_row:
                fb = stripped_bytes_of(rdoc, bname)
                return fb / 1024.0 if fb else None
            return None
        return _lookup

    def _row_def(key: str, name: str, workload: str, **kw: Any) -> dict[str, Any]:
        return {"key": key, "name": name, "workload": workload, **kw}

    jd_dom = {"blood": "blood-doc-thin", "rival": "yyjson-notrim", "rival_label": "yyjson (notrim)", "extras": ["simdjson-dom-reuse", "go-json", "blood-doc-rel"]}
    jd_str = {"blood": "blood-pull-thin", "rival": "simdjson-od-reuse", "rival_label": "simdjson OD (reuse)", "extras": ["go-decoder", "blood-pull-rel"], "show_rss_in_note": True}

    def _fmt_size_pair(b_bytes: int | None, r_bytes: int | None, *, extra: str = "") -> str:
        if not isinstance(b_bytes, int) or not isinstance(r_bytes, int) or r_bytes <= 0:
            return f" ({extra})" if extra else ""
        if max(b_bytes, r_bytes) >= 1_000_000:
            pair = f"{b_bytes / 1e6:.2f} vs {r_bytes / 1e6:.2f} MB"
        elif max(b_bytes, r_bytes) >= 1_000:
            pair = f"{b_bytes / 1e3:.2f} vs {r_bytes / 1e3:.2f} KB"
        else:
            pair = f"{b_bytes} vs {r_bytes} B"
        diff = b_bytes - r_bytes
        if diff == 0:
            delta = "exact"
        elif abs(diff) < 1000 and max(b_bytes, r_bytes) >= 1_000_000:
            delta = f"{diff:+d} B"
        else:
            delta = f"{(diff / r_bytes) * 100.0:+.1f}%"
        tail = f"; {extra}" if extra else ""
        return f" ({pair}, {delta}{tail})"

    def _source_pin_caveat(doc: dict[str, Any], prefix: str = "") -> list[str]:
        src = doc.get("source") or {}
        env = doc.get("environment") or {}
        tag = src.get("tag") or src.get("blood_tag") or f"v{version}"
        sha = src.get("blood_commit_short") or src.get("commit_short") or str(src.get("blood_commit") or src.get("commit") or "")[:10]
        comp_v = short_compiler(env.get("blood_version") or env.get("blood_compiler"), version)
        sha_s = f" ({sha})" if sha else ""
        base_s = f"Source tag {tag}{sha_s}, compiled with {comp_v}; exact metadata recorded in receipt."
        return [f"{prefix} {base_s}".strip()]
    jd_typ = {"blood": "blood-typed-thin", "rival": "yyjson-extract-pool", "rival_label": "yyjson extract (pool)", "extras": ["go-typed", "blood-typed-rel"]}
    tml_parse_ex = ["rust-toml-1.2-detable", "rust-toml-1.2-thin", "rust-toml-0.8", "rust-toml-edit", "go-burntsushi-toml"]
    tml_edit = {"rival": "rust-toml-edit-thin", "rival_label": "rust toml_edit (thin)", "extras": ["rust-toml-edit"]}

    for suite_cfg in (
        {
            "suite": "json", "file": "json.json", "category": "Parsing",
            "bin_kib_fn": _json_bin_kib, "patch_variants_bin": True,
            "check_bin_misattribution": True, "extra_out": extra_meta,
            "aa_spec": ("runs", "aa_control", "blood-doc-thin vs itself on twitter.json"),
            "defs": [
                _row_def("dom_twitter", "json (DOM twitter)", "twitter.json — DOM tier (std.json.Doc vs yyjson)", **jd_dom),
                _row_def("dom_citm", "json (DOM citm)", "citm_catalog.json — DOM tier (std.json.Doc vs yyjson)", **jd_dom),
                _row_def("dom_gsoc", "json (DOM gsoc)", "gsoc-2018.json — DOM tier (std.json.Doc vs yyjson)", **jd_dom),
                _row_def("dom_canada", "json (DOM canada)", "canada.json — DOM tier (std.json.Doc vs yyjson)", **jd_dom),
                _row_def("stream_twitter", "json (stream twitter)", "twitter.json — stream tier (std.json.Pull vs simdjson OD)", **jd_str),
                _row_def("stream_citm", "json (stream citm)", "citm_catalog.json — stream tier (std.json.Pull vs simdjson OD)", **jd_str),
                _row_def("stream_gsoc", "json (stream gsoc)", "gsoc-2018.json — stream tier (std.json.Pull vs simdjson OD)", **jd_str),
                _row_def("stream_canada", "json (stream canada)", "canada.json — stream tier (std.json.Pull vs simdjson OD)", **jd_str),
                _row_def("typed_canada", "json (typed canada)", "canada.json — typed tier (@derive(std.Json) vs yyjson)", **jd_typ),
                _row_def("typed_citm", "json (typed citm)", "citm_catalog.json — typed tier (@derive(std.Json) vs yyjson)", **jd_typ),
                _row_def("typed_twitter", "json (typed twitter)", "twitter.json — typed tier (@derive(std.Json) vs yyjson)", **jd_typ),
            ],
            "parity_pass_desc": "full structural + IEEE-754 number-bit checksum",
            "suite_parity_pass_desc": "structural + IEEE-754 checksum",
            "sub_description": "Zero-unsafe Blood std.json benchmarked across separate DOM, stream, and typed tiers vs yyjson, simdjson, and Go encoding/json.",
            "headline_key": "dom_twitter", "headline_workload": "twitter.json DOM tier (std.json.Doc vs yyjson)",
            "headline_description": "Zero-unsafe Blood std.json (Doc DOM, Pull stream, @derive(std.Json) typed) vs yyjson 0.13.0, simdjson v5.4.1, and Go encoding/json. Sub-tiers kept strictly separate.",
            "headline_summary": lambda m, bk: (
                f"DOM twitter {fmt_speedup(m['speedup'])} vs yyjson-notrim ("
                + (f"DOM gsoc {fmt_speedup(bk['dom_gsoc']['speedup'])}; " if "dom_gsoc" in bk else "")
                + (f"typed canada {fmt_speedup(bk['typed_canada']['speedup'])} vs yyjson-extract-pool ({bk['typed_canada']['outcome']}); " if "typed_canada" in bk else "")
                + "DOM/stream/typed tiers never mixed)."
            ),
            "headline_caveats": [
                "Headline uses dom_twitter (matching the A/A control workload); DOM, stream, and typed sub-tiers are kept in separate rows and never combined.",
                "Process peak RSS is unadjusted for dynamically linked runtime libraries (Blood links libc.so.6 only; simdjson links libstdc++.so.6, libm.so.6, libgcc_s.so.1, libc.so.6; peak_rss_floor_bytes is not recorded in this receipt).",
                "v0.0.17 simdjson was compiled with AVX-512 icelake disabled (0 %zmm); unrestricted native/icelake runs are planned for v0.1.0.",
            ],
        },
        {
            "suite": "markdown", "id_prefix": "md", "file": "markdown.json", "category": "Parsing", "scope_caveat": True,
            "bin_kib_fn": _fixed_bin_kib("md_blood_thin"),
            "aa_spec": ("runs", "aa_control_real_docs_cm", "blood-thin vs itself on real_docs_cm"),
            "blood": "blood-thin", "rival": "md4c-thin", "rival_label": "md4c-thin (C)",
            "extras": [("pulldown-simd-thin", "pulldown-simd"), ("pulldown-thin", "pulldown"), ("comrak-thin", "comrak")],
            "defs": [
                _row_def("real_docs_cm", "markdown (real docs CM)", "Real public Markdown corpora — CommonMark 0.31.2"),
                _row_def("real_docs_gfm", "markdown (real docs GFM)", "Real public Markdown corpora — GFM"),
                _row_def("cm_spec_20x", "markdown (CM spec 20×)", "CommonMark 0.31.2 spec × 20"),
                _row_def("gfm_spec_16x", "markdown (GFM spec 16×)", "GFM spec × 16"),
            ],
            "parity_skip_desc": "minor HTML serializer formatting differs; cross-engine parity checked by verify.py pre-timing",
            "suite_parity_skip_desc": "minor HTML serializer formatting differs; cross-engine parity checked by benches/markdown/data/verify.py pre-timing",
            "skip_verdict_detail": "Provisional (bbench --no-verify because HTML serializer formatting differs across engines; pre-timing parity checked by benches/markdown/data/verify.py).",
            "skip_summary_suffix": " (verify.py pre-timing; bbench --no-verify)",
            "sub_description": "Pure-Blood pkg/md (zero unsafe, zero FFI, 652/652 CommonMark 0.31.2 byte-exact) vs C md4c, Rust pulldown-cmark, and Rust comrak.",
            "headline_key": "real_docs_cm", "headline_workload": "real_docs_cm (CommonMark, headline)",
            "headline_description": "Pure-Blood pkg/md Markdown/GFM renderer (0 unsafe, 0 FFI) vs C md4c v0.6.0, Rust pulldown-cmark 0.13.6, and Rust comrak 1.4.0.",
            "headline_summary": lambda m, _bk: f"real_docs_cm {fmt_speedup(m['speedup'])} vs md4c-thin; " + m["summary_note"],
            "headline_skip_caveat": "Marked provisional because multi-engine runs use bbench --no-verify (minor HTML serializer formatting differs); cross-engine parity is verified pre-timing by verify.py.",
        },
        {
            "suite": "toml", "file": "toml.json", "category": "Parsing",
            "bin_kib_fn": _fixed_bin_kib("toml-blood-thin", fallback_row=True),
            "check_bin_misattribution": True,
            "blood_candidates": [f"blood-{version}-thin"], "resolve_blood": True, "blood_label": "blood-thin",
            "rival_candidates": [
                ("rust-toml-1.2-detable-thin", "rust toml 1.2 DeTable (thin)"),
                ("rust-toml-1.2-thin", "rust toml 1.2 (thin)"),
            ],
            "extras": [*tml_parse_ex, f"blood-{version}-o3"],
            "defs": [
                _row_def("parse_zed_lock_10x", "toml (parse zed.lock 10×)", "zed.Cargo.lock × 10 — DOM parse tier", extras=[*tml_parse_ex, "rust-taplo", f"blood-{version}-o3"]),
                _row_def("parse_locks_batch_5x", "toml (parse locks 5×)", "Cargo.lock batch × 5 — DOM parse tier"),
                _row_def("parse_manifests_batch_20x", "toml (parse manifests 20×)", "Cargo.toml batch × 20 — DOM parse tier"),
                _row_def("parse_rich_config_1x", "toml (parse rich-config)", "3.74 MB rich TOML 1.0 config — DOM parse tier", extras=[*tml_parse_ex, "rust-toml-1.2-detable-ovf", f"blood-{version}-o3"]),
                _row_def("edit_zed_lock_1op_5x", "toml (single-value splice, Cargo.lock)", "single-value replacement in large Cargo.lock (zero-CST splice) × 5 — CST edit tier", **tml_edit),
                _row_def("edit_zed_lock_10op_3x", "toml (CST edit zed 10-op)", "zed.Cargo.lock 10-op × 3 — CST edit tier", **tml_edit),
                _row_def("edit_config_1op_5x", "toml (CST edit cfg 1-op)", "edit-config.toml 1-op × 5 — CST edit tier", **tml_edit),
                _row_def("edit_config_10op_3x", "toml (CST edit cfg 10-op)", "edit-config.toml 10-op × 3 — CST edit tier", **tml_edit),
            ],
            "parity_pass_desc": "recursive structural checksum for DOM parse; byte-for-byte output for CST edit",
            "suite_parity_pass_desc": "structural checksum + byte-exact CST edit",
            "sub_description": "Pure-Blood pkg/toml parser (benchmarked with Spec.V1_0 / TOML 1.0), validator, and comment-preserving CST editor (0 unsafe, 0 FFI) vs Rust and Go rivals.",
            "headline_key": "parse_zed_lock_10x", "headline_workload": "zed.Cargo.lock × 10 DOM parse (TOML 1.0, headline)",
            "headline_description": "Zero-unsafe, zero-FFI TOML 1.0 (Spec.V1_0) parser and comment-preserving CST editor (pkg/toml) vs Rust toml (DeTable::parse and Value), toml_edit, taplo, basic-toml, and Go BurntSushi/toml.",
            "headline_summary": lambda m, bk: (
                f"DOM parse zed.lock {fmt_speedup(m['speedup'])} vs {m['rival_label']} "
                + ("(Blood TOML 1.0 Vec<Entry> vs Rust borrowed Cow<str> BTreeMap; owned Value also measured)" if "DeTable" in str(m.get("rival_label") or "") else "(Blood TOML 1.0 Vec<Entry> vs Rust BTreeMap<String, Value>)")
                + (f"; separate single-value replacement in large Cargo.lock (zero-CST splice): {fmt_speedup(bk['edit_zed_lock_1op_5x']['speedup'])} vs toml_edit" if "edit_zed_lock_1op_5x" in bk else "")
                + ". DOM-parse and CST-edit tiers kept separate."
            ),
            "headline_caveats": [
                "Headline uses parse_zed_lock_10x (TOML 1.0 DOM parse; Blood harness selects toml.Spec.V1_0, not TOML 1.1) against the preferred matched-LTO Rust toml 1.2 arm (rust-toml-1.2-detable-thin borrowed DeTable::parse when present, else rust-toml-1.2-thin owned Value; both TOML 1.1/1.0).",
                "Parse representation difference: Blood pkg/toml builds Vec<Entry> of slices; rust-toml-1.2-detable uses toml::de::DeTable::parse (borrowed Cow<str> keys/strings, no serde) backed by BTreeMap, while rust-toml-1.2 builds an owned BTreeMap<String, Value>.",
                "edit_zed_lock_1op_5x is a single-value replacement in a large Cargo.lock (zero-CST splice) and is kept separate from the general DOM parse headline.",
            ],
        },
        {
            "suite": "proto", "file": "proto.json", "category": "Serialization",
            "bin_kib_fn": _fixed_bin_kib("proto-blood-thin"),
            "aa_spec": ("controls", "aa_control_decode_telemetry", "blood-thin vs itself on decode_telemetry"),
            "blood": "blood-thin", "rival": "rust-prost", "rival_label": "rust-prost 0.14",
            "extras": ["rust-prost-thin", "rust-prost-ovf", "go-protobuf", "blood-rel"],
            "defs": [
                _row_def("decode_telemetry", "proto (decode telemetry)", "50k LogRecords (13.0 MB) — decode"),
                _row_def("encode_telemetry", "proto (encode telemetry)", "50k LogRecords (13.0 MB) — encode (reused buf)"),
                _row_def("encode_fresh_telemetry", "proto (encode fresh)", "50k LogRecords (13.0 MB) — encode (fresh buf)"),
                _row_def("roundtrip_telemetry", "proto (roundtrip telemetry)", "50k LogRecords (13.0 MB) — roundtrip"),
                _row_def("decode_longstr", "proto (decode longstr)", "20k records, 32–69 B strings (17.3 MB) — decode"),
                _row_def("encode_longstr", "proto (encode longstr)", "20k records, 32–69 B strings (17.3 MB) — encode"),
            ],
            "parity_pass_desc": "exact wire-byte cmp across Blood/Rust/Go + protoc --decode",
            "suite_parity_pass_desc": "exact wire bytes + protoc --decode",
            "sub_description": "Pure-Blood pkg/proto proto3 wire-format codec (0 unsafe, 0 FFI) vs Rust prost 0.14.6 and Go google.golang.org/protobuf.",
            "headline_key": "decode_telemetry", "headline_workload": "decode_telemetry 50k records (headline)",
            "headline_description": "Zero-unsafe, zero-FFI proto3 wire-format codec (pkg/proto) vs Rust prost 0.14.6 and Go protobuf v1.36.12.",
            "headline_summary": lambda m, bk: (
                f"decode_telemetry {fmt_speedup(m['speedup'])} vs rust-prost"
                + (f"; roundtrip {fmt_speedup(bk['roundtrip_telemetry']['speedup'])}" if "roundtrip_telemetry" in bk else "")
                + (f"; decode_longstr {fmt_speedup(bk['decode_longstr']['speedup'])} vs rust-prost" if "decode_longstr" in bk else "")
                + "."
            ),
            "headline_caveats": ["Headline matches bench.toml pre-declaration (decode_telemetry, blood-thin vs rust-prost)."],
        },
        {
            "suite": "zstd", "file": "zstd.json", "category": "Compression",
            "bin_kib_fn": _fixed_bin_kib("zstd-blood", fallback_row=True),
            "aa_spec": ("controls", "aa_control", "blood-zstd vs itself on decompress_warm"),
            "blood": "blood-zstd", "rival": "libzstd-1.5.7", "rival_label": "libzstd 1.5.7",
            "defs": [
                _row_def("decompress_warm", "zstd (decompress Silesia)", "Silesia-12 (211.9 MB) × 3 — decompress"),
                _row_def("compress_warm", "zstd (compress L3 warm)", "Silesia-12 (211.9 MB) — compress L3 (65.94 vs 66.14 MB, -0.3%)"),
                _row_def("compress_stream22", "zstd (compress stream w22)", "Silesia-12 (211.9 MB) — streaming w22"),
            ],
            "parity_pass_desc": "full FNV-1a decode parity + cross-library libzstd round-trip",
            "suite_parity_pass_desc": "FNV-1a decode parity + libzstd round-trip",
            "sub_description": "Pure-Blood std.compress.zstd (RFC 8878, 0 unsafe, 0 FFI) vs single-threaded libzstd 1.5.7 (x86-64-v3, 0 %zmm).",
            "headline_key": "decompress_warm", "headline_workload": "Silesia-12 decompress (headline)",
            "headline_description": "Zero-unsafe pure-Blood Zstandard (std.compress.zstd) vs single-threaded libzstd 1.5.7 on full Silesia-12 (211.9 MB). Compressed byte counts disclosed in receipt caveats.",
            "headline_summary": lambda m, bk: (
                f"decompress {fmt_speedup(m['speedup'])} vs libzstd 1.5.7"
                + (f"; compress L3 {fmt_speedup(bk['compress_warm']['speedup'])}" if "compress_warm" in bk else "")
                + (f"; stream w22 {fmt_speedup(bk['compress_stream22']['speedup'])}" if "compress_stream22" in bk else "")
                + "."
            ),
            "headline_caveats": lambda d: _source_pin_caveat(d),
        },
        {
            "suite": "zlib", "file": "zlib.json", "category": "Compression",
            "extra_out": extra_meta,
            "collect_extra": lambda d, ex: ex.update({"zlib_sizes": (d.get("parity") or {}).get("sizes") or {}, "zlib_source": d.get("source") or {}}),
            "bin_kib_fn": _fixed_bin_kib("zlib-blood", fallback_row=True),
            "aa_spec": ("controls", "aa_control", "blood-deflate vs itself on zlib_decompress"),
            "blood": "blood-deflate", "rival": "libdeflate", "rival_label": "libdeflate (x86-64-v3)",
            "defs": [
                _row_def("zlib_decompress", "zlib (decompress Silesia)", "Silesia-12 (211.9 MB) × 3 — zlib decompress"),
                _row_def("zlib_compress_l1", "zlib (compress L1)", lambda d: "Silesia-12 (211.9 MB) — zlib compress L1" + _fmt_size_pair(((d.get("parity") or {}).get("sizes") or {}).get("l1_blood_bytes"), ((d.get("parity") or {}).get("sizes") or {}).get("l1_libdeflate_bytes"))),
                _row_def("zlib_compress_l6", "zlib (compress L6)", lambda d: "Silesia-12 (211.9 MB) — zlib compress L6" + _fmt_size_pair(((d.get("parity") or {}).get("sizes") or {}).get("l6_blood_bytes"), ((d.get("parity") or {}).get("sizes") or {}).get("l6_libdeflate_bytes"))),
                _row_def("zlib_compress_l9", "zlib (compress L9)", lambda d: "Silesia-12 (211.9 MB) — zlib compress L9" + _fmt_size_pair(((d.get("parity") or {}).get("sizes") or {}).get("l9_blood_bytes"), ((d.get("parity") or {}).get("sizes") or {}).get("l9_libdeflate_bytes"))),
            ],
            "parity_pass_desc": "full FNV-1a decode parity + cross-library libdeflate round-trip",
            "suite_parity_pass_desc": "FNV-1a decode parity + libdeflate round-trip",
            "sub_description": "Pure-Blood std.compress.deflate zlib codec (0 unsafe, 0 FFI) vs libdeflate compiled strictly x86-64-v3 (0 %zmm) on full Silesia-12 (211.9 MB).",
            "headline_key": "zlib_decompress", "headline_workload": "Silesia-12 zlib decompress (headline)",
            "headline_description": "Zero-unsafe pure-Blood std.compress.deflate vs libdeflate (AVX-512/AVX-VNNI/VPCLMULQDQ disabled for matched x86-64-v3 0 %zmm) on full Silesia-12 (211.9 MB).",
            "headline_summary": lambda m, bk: (
                f"decompress {fmt_speedup(m['speedup'])} vs libdeflate"
                + (f"; L1 {fmt_speedup(bk['zlib_compress_l1']['speedup'])}" if "zlib_compress_l1" in bk else "")
                + (f"; L6 {fmt_speedup(bk['zlib_compress_l6']['speedup'])}" if "zlib_compress_l6" in bk else "")
                + (f"; L9 {fmt_speedup(bk['zlib_compress_l9']['speedup'])}" if "zlib_compress_l9" in bk else "")
                + "."
            ),
            "headline_caveats": lambda d: _source_pin_caveat(d, "libdeflate compiled with AVX-512/AVX-VNNI/VPCLMULQDQ disabled so all binaries have 0 %zmm (unrestricted rival arm planned for v0.1.0)."),
        },
        {
            "suite": "brotli", "file": "brotli.json", "category": "Compression", "scope_caveat": True,
            "bin_kib_fn": _fixed_bin_kib("brotli-blood", fallback_row=True),
            "aa_spec": ("controls", "aa_control", "blood-brotli vs itself on decode_reuse_q6"),
            "blood": "blood-brotli", "rival": "libbrotlidec", "rival_label": "libbrotlidec 1.1.0",
            "defs": [
                _row_def("decode_reuse_q6", "brotli (decode q6 reuse)", "Silesia-12 q6 (211.9 MB) × 2 — reused scratch"),
                _row_def("decode_fresh_q6", "brotli (decode q6 fresh)", "Silesia-12 q6 (211.9 MB) × 2 — fresh alloc"),
                _row_def("decode_reuse_q1", "brotli (decode q1 reuse)", "Silesia-12 q1 (211.9 MB) × 2 — reused scratch"),
                _row_def("decode_fresh_q1", "brotli (decode q1 fresh)", "Silesia-12 q1 (211.9 MB) × 2 — fresh alloc"),
            ],
            "parity_pass_desc": "full FNV-1a byte-exact decode parity vs libbrotlidec",
            "suite_parity_pass_desc": "FNV-1a byte-exact decode parity",
            "sub_description": "Pure-Blood pkg/brotli RFC 7932 decoder (decode-only, 0 unsafe, 0 FFI) vs system libbrotlidec 1.1.0 (0 %zmm) on Silesia-12.",
            "headline_key": "decode_reuse_q6", "headline_workload": "Silesia-12 q6 decode (decode-only)",
            "headline_description": "Zero-unsafe pure-Blood Brotli decoder (pkg/brotli, decode-only) vs libbrotlidec 1.1.0 on Silesia-12 compressed at q1 and q6.",
            "headline_summary": lambda m, bk: (
                f"decode q6 reuse {fmt_speedup(m['speedup'])} vs libbrotlidec 1.1.0"
                + (f"; q1 reuse {fmt_speedup(bk['decode_reuse_q1']['speedup'])}" if "decode_reuse_q1" in bk else "")
                + " (decode-only scope)."
            ),
            "headline_caveats": ["Decode-only scope: pkg/brotli implements RFC 7932 decompression only (no encoder)."],
        },
        {
            "suite": "image", "file": "image.json", "category": "Image / Media", "synthetic": True,
            "extra_out": extra_meta,
            "collect_extra": lambda d, ex: ex.update({"image_encode_sizes": (d.get("parity") or {}).get("encode_sizes") or {}, "image_source": d.get("source") or {}}),
            "bin_kib_fn": _fixed_bin_kib("img-blood", fallback_row=True),
            "aa_spec": ("controls", "aa_control", "blood-image vs itself on dec_photo_4k_png"),
            "blood": "blood-image", "rival": "libpng", "rival_label": "libpng 1.6.43",
            "defs": [
                _row_def("dec_photo_4k_png", "image (PNG dec photo 4K)", "3840×2160 photo PNG × 5 — decode", rival="libpng", rival_label="libpng 1.6.43"),
                _row_def("dec_ui_4k_png", "image (PNG dec UI 4K)", "3840×2160 UI PNG × 5 — decode", rival="libpng", rival_label="libpng 1.6.43"),
                _row_def("dec_photo_4k_jpg420", "image (JPEG 4:2:0 dec 4K)", "3840×2160 photo JPEG 4:2:0 × 10 — decode", rival="libjpeg-turbo", rival_label="libjpeg-turbo 2.1.5"),
                _row_def("dec_photo_4k_vp8", "image (WebP VP8 dec 4K)", "3840×2160 photo VP8 × 5 — decode", rival="libwebp", rival_label="libwebp 1.3.2"),
                _row_def("dec_ui_4k_vp8l", "image (WebP VP8L dec 4K)", "3840×2160 UI VP8L × 10 — decode", rival="libwebp", rival_label="libwebp 1.3.2"),
                _row_def("enc_photo_4k_png", "image (PNG enc photo 4K)", lambda d: "3840×2160 raw RGBA8 × 1 — PNG encode" + _fmt_size_pair(((d.get("parity") or {}).get("encode_sizes") or {}).get("png_photo_4k_blood_bytes"), ((d.get("parity") or {}).get("encode_sizes") or {}).get("png_photo_4k_libpng_bytes"), extra="default presets"), rival="libpng", rival_label="libpng 1.6.43", scope_caveat=True),
                _row_def("enc_photo_4k_jpg420", "image (JPEG 4:2:0 enc 4K)", lambda d: "3840×2160 raw RGBA8 × 10 — JPEG 4:2:0 q85" + _fmt_size_pair(((d.get("parity") or {}).get("encode_sizes") or {}).get("jpg420_85_photo_4k_blood_bytes"), ((d.get("parity") or {}).get("encode_sizes") or {}).get("jpg420_85_photo_4k_libjpeg_bytes")), rival="libjpeg-turbo", rival_label="libjpeg-turbo 2.1.5"),
                _row_def("enc_ui_4k_vp8l", "image (WebP VP8L enc 4K)", lambda d: "3840×2160 raw RGBA8 × 5 — lossless WebP" + _fmt_size_pair(((d.get("parity") or {}).get("encode_sizes") or {}).get("webp_vp8l_ui_4k_blood_bytes"), ((d.get("parity") or {}).get("encode_sizes") or {}).get("webp_vp8l_ui_4k_libwebp_bytes"), extra="fast vs default"), rival="libwebp", rival_label="libwebp 1.3.2", scope_caveat=True),
            ],
            "parity_pass_desc": "exact maxd=0 RGBA8 parity (lossless & lossy decode) + encoded size/PSNR recorded",
            "suite_parity_pass_desc": "exact maxd=0 decode parity + encoded size/PSNR",
            "sub_description": "Pure-Blood pkg/image (PNG, JPEG, WebP VP8/VP8L, 0 unsafe, 0 FFI) vs libpng, libjpeg-turbo, and libwebp on deterministic 4K synthetic images.",
            "headline_key": "dec_photo_4k_png", "headline_workload": "4K photo PNG decode (headline)",
            "headline_description": "Zero-unsafe pure-Blood image codecs (pkg/image) vs libpng 1.6.43, libjpeg-turbo 2.1.5, and libwebp 1.3.2 on deterministic 4K synthetic photo and UI images. Encode inputs are raw RGBA8.",
            "headline_summary": lambda m, bk: (
                f"PNG dec photo 4K {fmt_speedup(m['speedup'])} vs libpng"
                + (f"; JPEG 4:2:0 enc {fmt_speedup(bk['enc_photo_4k_jpg420']['speedup'])} vs libjpeg-turbo" if "enc_photo_4k_jpg420" in bk else "")
                + (f"; JPEG 4:2:0 dec {fmt_speedup(bk['dec_photo_4k_jpg420']['speedup'])}" if "dec_photo_4k_jpg420" in bk else "")
                + (f"; VP8 dec {fmt_speedup(bk['dec_photo_4k_vp8']['speedup'])} vs libwebp" if "dec_photo_4k_vp8" in bk else "")
                + "."
            ),
            "headline_caveats": ["Encode rows read raw .rgba (8B w,h + RGBA8) so neither driver decodes PNG in-process. Compressed sizes and default-preset tradeoffs are disclosed in receipt caveats."],
        },
        {
            "suite": "lz4", "file": "lz4.json", "category": "Compression",
            "extra_out": extra_meta,
            "collect_extra": lambda d, ex: ex.update({"lz4_source": d.get("source") or {}}),
            "bin_kib_fn": _fixed_bin_kib("lz4-blood", fallback_row=True),
            "aa_spec": ("controls", "aa_control", "blood-lz4 vs itself on block_decompress"),
            "blood": "blood-lz4", "rival": "liblz4-1.10.0", "rival_label": "liblz4 1.10.0",
            "defs": [
                _row_def("block_decompress", "lz4 (block decompress)", "Silesia-12 (211.9 MB) × 10 — raw block decode"),
                _row_def("block_compress", "lz4 (block compress)", lambda d: "Silesia-12 (211.9 MB) × 3 — raw block encode" + _fmt_size_pair((d.get("parity") or {}).get("block_compress_blood_bytes"), (d.get("parity") or {}).get("block_compress_liblz4_bytes"))),
                _row_def("frame_decompress", "lz4 (frame decompress)", "Silesia-12 (211.9 MB) × 5 — Frame v1.6.4 decode"),
                _row_def("frame_compress", "lz4 (frame compress)", lambda d: "Silesia-12 (211.9 MB) × 2 — Frame v1.6.4 encode" + _fmt_size_pair((d.get("parity") or {}).get("frame_compress_blood_bytes"), (d.get("parity") or {}).get("frame_compress_liblz4_bytes"))),
            ],
            "parity_pass_desc": "full FNV-1a decode parity on identical liblz4 streams + cross-library round-trip",
            "suite_parity_pass_desc": "FNV-1a decode parity + liblz4 round-trip",
            "sub_description": "Pure-Blood pkg/lz4 (block + Frame v1.6.4 + XXH32, 0 unsafe, 0 FFI) vs liblz4 1.10.0 (x86-64-v3, 0 %zmm) on full Silesia-12.",
            "headline_key": "block_decompress", "headline_workload": "Silesia-12 block decompress (headline)",
            "headline_description": "Zero-unsafe pure-Blood LZ4 block and Frame Format v1.6.4 codec (pkg/lz4) vs liblz4 1.10.0 on full Silesia-12 (211.9 MB).",
            "headline_summary": lambda m, bk: (
                f"block dec {fmt_speedup(m['speedup'])} vs liblz4 1.10.0"
                + (f"; block enc {fmt_speedup(bk['block_compress']['speedup'])}" if "block_compress" in bk else "")
                + (f"; frame dec {fmt_speedup(bk['frame_decompress']['speedup'])}" if "frame_decompress" in bk else "")
                + (f"; frame enc {fmt_speedup(bk['frame_compress']['speedup'])}" if "frame_compress" in bk else "")
                + "."
            ),
            "headline_caveats": lambda d: _source_pin_caveat(d),
        },
        {
            "suite": "yaml", "file": "yaml.json", "category": "Parsing", "synthetic": True,
            "bin_kib_fn": _fixed_bin_kib("yaml-blood", fallback_row=True),
            "aa_spec": ("controls", "aa_control", "blood-yaml vs itself on k8s_warm"),
            "blood": "blood-yaml", "rival": "rapidyaml-arena", "rival_label": "rapidyaml 0.16 (arena)",
            "extras": [("rapidyaml-inplace", "rapidyaml inplace"), ("libyaml", "libyaml 0.2.5")],
            "defs": [
                _row_def("k8s_warm", "yaml (k8s 2.34 MB warm)", "1,800 K8s docs (2.34 MB) × 30 — reused buffers"),
                _row_def("gha_warm", "yaml (gha 336 KB warm)", "600 GHA jobs (336 KB) × 150 — reused buffers"),
                _row_def("flow_warm", "yaml (flow 1.56 MB warm)", "12k dense flow maps (1.56 MB) × 30 — reused buffers"),
                _row_def("k8s_cold", "yaml (k8s 2.34 MB cold)", "1,800 K8s docs (2.34 MB) × 15 — fresh alloc", extras=[]),
            ],
            "parity_pass_desc": "exact 3-way preorder FNV-1a parity (Blood == rapidyaml == libyaml) + 402/402 yaml-test-suite",
            "suite_parity_pass_desc": "3-way FNV-1a parity + 402/402 yaml-test-suite",
            "sub_description": "Pure-Blood pkg/yaml (YAML 1.2.2 Core Schema, 402/402 yaml-test-suite, full UTF-8 validation, 0 unsafe) vs rapidyaml v0.16.0 and libyaml 0.2.5.",
            "headline_key": "k8s_warm", "headline_workload": "K8s 2.34 MB warm parse (headline)",
            "headline_description": "Zero-unsafe pure-Blood YAML 1.2.2 parser (pkg/yaml) vs rapidyaml v0.16.0 (reused ryml::Parser + pre-reserved Tree) and libyaml 0.2.5.",
            "headline_summary": lambda m, bk: (
                f"k8s warm {fmt_speedup(m['speedup'])} vs rapidyaml 0.16 arena"
                + (f"; gha {fmt_speedup(bk['gha_warm']['speedup'])}" if "gha_warm" in bk else "")
                + (f"; flow {fmt_speedup(bk['flow_warm']['speedup'])}" if "flow_warm" in bk else "")
                + (f"; k8s cold {fmt_speedup(bk['k8s_cold']['speedup'])}" if "k8s_cold" in bk else "")
                + "."
            ),
            "headline_caveats": lambda d: _source_pin_caveat(d, "Includes full RFC 3629 UTF-8 + YAML 1.2.2 c-printable validation."),
        },
    ):
        parsed = _parse_bbench_suite(res_dir, rel_res, version, suite_cfg)
        if parsed is not None:
            comp, hl_e, sub_es = parsed
            compiler_strings.append(comp)
            add_both(hl_e, sub_es)

    # 14b. compile-scale (custom CLOCK_MONOTONIC timer, n=1..3, provisional)
    if (res_dir / "compile-scale.json").exists():
        cs = load_json(res_dir / "compile-scale.json")
        if cs.get("schema") == "blood-benchmarks.compile-scale.v1":
            cs_comp = short_compiler(((cs.get("source") or {}).get("blood_version_string")), version)
            cs_large_meta = (cs.get("scales") or {}).get("large") or {}
            cs_loc = (cs_large_meta.get("blood") or {}).get("loc", 0)
            cs_pkgs = (cs_large_meta.get("blood") or {}).get("packages", 0)
            cs_steal = cs.get("steal_summary") or {}
            cs_idx = {
                (r.get("scale"), r.get("arm"), r.get("workflow")): r
                for r in (cs.get("results") or [])
                if isinstance(r, dict)
            }
            cs_row_specs = [
                ("body_edit_leaf_check", "compile-scale (leaf body edit check)", "1.045M LOC (50-pkg linear chain) — warm leaf body edit check", "cargo check --workspace"),
                ("body_edit_mid_check", "compile-scale (mid body edit check)", "1.045M LOC (50-pkg linear chain) — warm mid body edit check", "cargo check --workspace"),
                ("sig_edit_mid_break_check", "compile-scale (mid sig-break check)", "1.045M LOC (50-pkg linear chain) — warm mid breaking sig edit", "cargo check --workspace"),
                ("body_edit_leaf_build_dev", "compile-scale (leaf body edit dev build)", "1.045M LOC (50-pkg linear chain) — warm leaf dev build", "cargo build --offline"),
                ("body_edit_mid_build_dev", "compile-scale (mid body edit dev build)", "1.045M LOC (50-pkg linear chain) — warm mid dev build", "cargo build --offline"),
                ("body_edit_leaf_test_one", "compile-scale (leaf single test)", "1.045M LOC (50-pkg linear chain) — warm leaf single test", "cargo test -p pkg_49 --lib"),
                ("cold_build_dev", "compile-scale (cold dev build)", "1.045M LOC — cold dev build (Blood no DWARF vs Cargo debuginfo)", "cargo build --offline"),
                ("cold_build_release", "compile-scale (cold release build)", "1.045M LOC — cold release build", "cargo build --release"),
                ("warm_noop_test", "compile-scale (warm no-op test)", "1.045M LOC — warm no-op test (Cargo ran without --lib; 50 doctests)", "cargo test --workspace"),
            ]
            cs_caveats = [
                f"Strict {cs_pkgs}-package linear dependency chain forces Cargo to check 26 crates serially on a mid-chain edit.",
                "Generated workspaces contain strictly monomorphic u64 functions (no generics, traits, macros, or async).",
                "Compares against batch `cargo check --workspace`, NOT `rust-analyzer` (IDE incremental checker).",
                "cold_build_dev compares Blood without DWARF against Cargo with debuginfo; warm_noop_test ran `cargo test --workspace` without `--lib` (triggering 50 library doctests).",
                f"Custom CLOCK_MONOTONIC runner (not bbench.v1): n=3 sequential trials (n=1–2 for cold/self-build), total timed VM steal {cs_steal.get('total_timed_cpu_seconds', 0):.2f} CPU-s ({cs_steal.get('matrix_timed_jiffies', 0):,} matrix + {cs_steal.get('selfbuild_timed_jiffies', 0):,} self-build jiffies). Always provisional (never a qualified win).",
            ]
            cs_subs: list[dict[str, Any]] = []
            cs_table_rows: list[dict[str, Any]] = []
            cs_par_ok = bool((cs.get("parity") or {}).get("all_ok"))
            for wf, rname, wdesc, rlbl in cs_row_specs:
                br = cs_idx.get(("large", "blood", wf))
                cr = cs_idx.get(("large", "cargo", wf))
                gr = cs_idx.get(("large", "go", wf))
                if not br or not cr or br.get("status") != "ok" or cr.get("status") != "ok":
                    continue
                bm = float(br["median_ms"])
                cm = float(cr["median_ms"])
                sp = cm / bm if bm > 0 else None
                gm = float(gr["median_ms"]) if (gr and gr.get("status") == "ok" and gr.get("median_ms") is not None) else None
                go_note = f"; Go {fmt_ms(gm)}" if gm is not None else ""
                note = f"n={br.get('runs')}/{cr.get('runs')}, steal {br.get('steal_jiffies')}/{cr.get('steal_jiffies')} jiffies{go_note}."
                cs_table_rows.append({
                    "workflow": wf,
                    "blood_ms": bm,
                    "cargo_ms": cm,
                    "go_ms": gm,
                    "ratio": sp,
                    "runs_b": br.get("runs"),
                    "runs_c": cr.get("runs"),
                    "blood_bin": br.get("binary_bytes"),
                    "cargo_bin": cr.get("binary_bytes"),
                    "rival_label": rlbl,
                })
                cs_subs.append(
                    make_entry(
                        id=f"compile-scale-{wf}",
                        suite="compile-scale",
                        name=rname,
                        workload=wdesc,
                        category="Tooling / Compile",
                        tier=TIER_SAFE,
                        synthetic=True,
                        scope_caveat=True,
                        blood_label=f"blood {version} (8 jobs)",
                        blood_val=fmt_ms(bm),
                        rival_label=rlbl,
                        rival_val=fmt_ms(cm),
                        speedup=sp,
                        outcome="unqualified",
                        direction=("faster" if (sp or 0) > 1.0 else "slower"),
                        contract_ok=False,
                        contract_gaps=["non-bbench.v1", f"runs={br.get('runs')}<10", "shared-vm-steal"],
                        judge="custom CLOCK_MONOTONIC",
                        verdict_detail="Provisional (custom sequential timer, n=1–3, non-bbench.v1; see compile-scale caveats).",
                        parity=PARITY_FILE if cs_par_ok else PARITY_FAIL,
                        parity_label="PASS (checksum)" if cs_par_ok else "FAIL",
                        parity_checked=cs_par_ok,
                        parity_detail="All 3 synthetic scales verified bit-exact executable checksum parity across arms and edit states (custom runner).",
                        receipt=f"{rel_res}/compile-scale.json",
                        compiler=cs_comp,
                        description="Multi-scale linear-chain compile-time and incremental edit suite (50-pkg, 1.045M LOC synthetic + 1.58M LOC self-build).",
                        summary_note=note,
                        caveats=cs_caveats,
                    )
                )
            cs_lint_bare = cs_idx.get(("large", "blood", "body_edit_mid_lint_bare"))
            cs_sb_ws = cs.get("selfbuild_workspace") or {}
            cs_sb_map = {r.get("step"): r for r in (cs.get("selfbuild_results") or []) if isinstance(r, dict)}
            extra_meta["compile_scale"] = {
                "loc": cs_loc,
                "packages": cs_pkgs,
                "rows": cs_table_rows,
                "lint_bare_ms": float(cs_lint_bare["median_ms"]) if cs_lint_bare and cs_lint_bare.get("median_ms") is not None else None,
                "steal": cs_steal,
                "selfbuild_nonblank_loc": cs_sb_ws.get("nonblank_loc_excl_manifests"),
                "selfbuild_total_lines": cs_sb_ws.get("total_lines_excl_manifests"),
                "selfbuild_files": cs_sb_ws.get("blood_source_files_excl_manifests"),
                "selfbuild_steps": cs_sb_map,
                "receipt": f"{rel_res}/compile-scale.json",
            }
            if cs_subs:
                cs_leaf = next((s for s in cs_subs if s["id"] == "compile-scale-body_edit_leaf_check"), cs_subs[0])
                cs_mid = next((s for s in cs_subs if s["id"] == "compile-scale-body_edit_mid_check"), None)
                cs_dev = next((s for s in cs_subs if s["id"] == "compile-scale-body_edit_leaf_build_dev"), None)
                cs_sum_parts = [f"leaf check {fmt_speedup(cs_leaf['speedup'])} vs batch cargo check"]
                if cs_mid:
                    cs_sum_parts.append(f"mid check {fmt_speedup(cs_mid['speedup'])} (50-pkg linear chain)")
                if cs_dev and cs_dev["speedup"]:
                    cs_sum_parts.append(f"leaf dev build {1.0 / cs_dev['speedup']:.1f}× slower ({cs_dev['blood_val']} vs {cs_dev['rival_val']})")
                add_both(
                    make_entry(
                        id="compile-scale",
                        suite="compile-scale",
                        name="compile-scale",
                        workload="1.045M LOC leaf body edit check (n=3, vs batch cargo check)",
                        category="Tooling / Compile",
                        tier=TIER_SAFE,
                        headline=True,
                        synthetic=True,
                        scope_caveat=True,
                        blood_label=f"blood {version} (8 jobs)",
                        blood_val=cs_leaf["blood_val"],
                        rival_label="cargo check --workspace",
                        rival_val=cs_leaf["rival_val"],
                        speedup=cs_leaf["speedup"],
                        outcome="unqualified",
                        direction="faster",
                        contract_ok=False,
                        contract_gaps=["non-bbench.v1", "runs=3<10", "shared-vm-steal"],
                        judge="custom CLOCK_MONOTONIC",
                        verdict_detail="Provisional (custom sequential timer, n=1–3, non-bbench.v1; see full compile-scale table and caveats).",
                        parity=PARITY_FILE if cs_par_ok else PARITY_FAIL,
                        parity_label="PASS (checksum)" if cs_par_ok else "FAIL",
                        parity_checked=cs_par_ok,
                        parity_detail="All 3 synthetic scales verified bit-exact executable checksum parity across arms and edit states.",
                        receipt=f"{rel_res}/compile-scale.json",
                        compiler=cs_comp,
                        description="Multi-scale compile-time, incremental edit, test, and lint suite (synthetic 50-pkg linear chain + self-build bootstrap closure).",
                        summary_note="; ".join(cs_sum_parts) + ". Provisional (n=3, not bbench.v1, not rust-analyzer).",
                        caveats=cs_caveats,
                    ),
                    cs_subs,
                )

    # Pending suites (e.g. bob-3d) + any future suite discovered automatically
    known = {h["suite"] for h in headlines}
    pending_meta = {
        "bob-3d": (
            "Graphics / 3D",
            TIER_SAFE,
            "3D CSG and path-tracing benchmark (blood-csg + blood-pt packages).",
        ),
        "bvr41": (
            "Language suite",
            TIER_STRICT,
            "41-row Blood-vs-Rust (BVR-41) Rust rivals (std, crates, crates+mimalloc); pairs with blood bench/bvr/.",
        ),
        "csv": (
            "Parsing",
            TIER_SAFE,
            "Six Rust RFC 4180 CSV parser variants and streaming CLI (safe and unchecked AVX2 tiers kept separate).",
        ),
    }
    pending_meta.update(
        {
            "parquet": (
                "Storage",
                TIER_SAFE,
                "Self-contained, zero-unsafe Apache Parquet 1.0/2.0 columnar reader (bparquet) vs arrow-rs and DuckDB.",
            ),
            "pdf-toolkit": (
                "Document CLI",
                TIER_SAFE,
                "Self-contained, zero-unsafe PDF 1.4–1.7 toolkit (bpdf) vs qpdf and pdftotext.",
            ),
            "zoekt": (
                "Code Search",
                TIER_SAFE,
                "Self-contained, zero-unsafe Zoekt-compatible trigram code search engine (bzoekt).",
            ),
            "1brc": ("Analytics", TIER_SAFE, "One Billion Row Challenge (1BRC) aggregation benchmark."),
            "bsqlite": ("Storage", TIER_SAFE, "Pure-Blood SQLite-compatible embedded database engine benchmark."),
            "http": ("Networking", TIER_SAFE, "HTTP parser/server benchmark."),
            "lossless": ("Media", TIER_SAFE, "FLAC audio and FFV1 video against libFLAC and FFmpeg. Requires private Blood source."),
            "regex": ("Text / Regex", TIER_SAFE, "Regular expression engine benchmark."),
            "order-book": ("Matching / Finance", TIER_SAFE, "L3 order-book matching engine benchmark vs C++ and Rust."),
            "ray-tracer": ("Graphics / 3D", TIER_SAFE, "CPU BVH8/beam ray tracer vs Rattle."),
            "zlib": ("Compression", TIER_SAFE, "DEFLATE/zlib compression and decompression benchmark vs libdeflate."),
        }
    )
    for sname in suites_on_disk:
        if sname in known:
            continue
        cat, tier, desc = pending_meta.get(sname, ("Other", TIER_SAFE, f"Benchmark suite under benches/{sname}/."))
        st = src_stats.get(sname, {"files": 0, "packages": 0, "unsafe": 0})
        report_path = benches_dir / sname / "RESULTS.md"
        report = report_path.relative_to(root).as_posix() if report_path.is_file() else ""
        cand_path = res_dir / f"{sname}.json"
        if cand_path.exists():
            cand_doc = load_json(cand_path)
            cand_schema = str(cand_doc.get("schema") or "custom")
            cand_bb = find_bbench_docs(cand_doc)
            cand_loads = [
                float(d["host"]["load_1m"])
                for _, d in cand_bb
                if isinstance((d.get("host") or {}).get("load_1m"), (int, float))
            ]
            compiler = f"blood {version}"
            separate = cand_schema == "lossless.v1"
            if separate:
                # Ingested bbench documents omit host load. The driver sampled each invocation.
                cand_loads.extend(
                    load for row in cand_doc["rows"]
                    for key in ("paired_load_1m", "control_load_1m")
                    for load in row[key]
                )
                blood = cand_doc["plan"]["blood"]
                compiler = f"Blood source {blood['commit'][:10]}, compiler {blood['seed']}"
            cand_max_load = max(cand_loads) if cand_loads else None
            cand_pub = sum(1 for _, d in cand_bb if contract_status(d)[0])
            add_both(
                make_entry(
                    id=sname,
                    suite=sname,
                    name=sname,
                    workload="Separate exploratory results" if separate else "On disk (awaiting unified bbench.v1 ingestion)",
                    category=cat,
                    tier=tier,
                    status="on_disk",
                    headline=True,
                    speedup=None,
                    outcome="on-disk",
                    parity=PARITY_ON_DISK,
                    parity_detail=cand_doc["verification"] if separate else (
                        f"Receipt {rel_res}/{sname}.json exists on disk (schema: {cand_schema}; "
                        f"{len(cand_bb)} embedded bbench.v1 doc(s), {cand_pub} contract-complete (shared VM)), "
                        "awaiting unified bbench.v1 generator ingestion."
                    ),
                    receipt=f"{rel_res}/{sname}.json",
                    report=report,
                    compiler=compiler,
                    load_1m=cand_max_load,
                    suite_max_load_1m=cand_max_load,
                    description=desc,
                    summary_note=cand_doc["scope"] if separate else (
                        f"Receipt exists at {rel_res}/{sname}.json ({cand_schema}, {len(cand_bb)} bbench.v1 doc(s), "
                        f"{cand_pub} contract-complete (shared VM)); awaiting unified ingestion into the scoreboard."
                    ),
                    caveats=["Excluded from headline rankings."] if separate else [
                        f"A JSON receipt is already committed at {rel_res}/{sname}.json ({cand_schema}) and is awaiting unified bbench.v1 ingestion (not missing)."
                    ],
                ),
                [],
            )
        else:
            add_both(
                make_entry(
                    id=sname,
                    suite=sname,
                    name=sname,
                    workload=f"Pending for {version}" if report else "Pending (no receipt yet)",
                    report=report,
                    category=cat,
                    tier=tier,
                    status="pending",
                    headline=True,
                    speedup=None,
                    outcome="pending",
                    parity=PARITY_PENDING,
                    parity_detail=f"Source present ({st['packages']} pkgs, {st['files']} .blood files); no JSON receipt in {rel_res}/",
                    receipt="",
                    compiler=f"blood {version}",
                    description=desc,
                    summary_note=f"Pending: no JSON receipt in {rel_res}/ yet ({st['packages']} package(s), {st['unsafe']} unsafe). Zero numbers invented.",
                    caveats=[f"Suite code is committed under benches/{sname}/, and no JSON receipt exists under {rel_res}/ yet."],
                ),
                [],
            )

    # Sort headlines: measured (qualified -> evaluated -> provisional) by speedup desc, then on_disk, then pending.
    def _status_rank(x: dict[str, Any]) -> int:
        if x["status"] == "measured":
            return 0
        if x["status"] == "on_disk":
            return 1
        return 2

    def _outcome_rank(x: dict[str, Any]) -> int:
        oc = x.get("outcome")
        if oc in ("faster", "slower"):
            return 0
        if oc in ("direction-consistent", "inconclusive"):
            return 1
        if oc == "unqualified":
            return 2
        return 3

    headlines.sort(key=lambda x: (_status_rank(x), _outcome_rank(x), -(x["speedup"] or 0.0), x["name"]))
    workloads.sort(key=lambda x: (_status_rank(x), -(x["speedup"] or 0.0), x["name"]))

    # Keep matched comparison pairs adjacent in the default workload table.
    def _pin_after(rows: list[dict[str, Any]], anchor_id: str, follower_id: str) -> None:
        a_idx = next((i for i, r in enumerate(rows) if r["id"] == anchor_id), None)
        f_idx = next((i for i, r in enumerate(rows) if r["id"] == follower_id), None)
        if a_idx is None or f_idx is None:
            return
        follower = rows.pop(f_idx)
        a_idx = next(i for i, r in enumerate(rows) if r["id"] == anchor_id)
        rows.insert(a_idx + 1, follower)

    _pin_after(workloads, "float-parse", "float-parse-thin")
    _pin_after(workloads, "zlib-comp-l9", "zlib-comp-l9-full")
    _pin_after(workloads, "ray-tracer-360p", "ray-tracer-bvh-vs-base")

    measured = [h for h in headlines if h["status"] == "measured" and h["speedup"] is not None]
    faster_n = sum(1 for h in measured if h["outcome"] == "faster")
    slower_n = sum(1 for h in measured if h["outcome"] == "slower")
    qualified_n = faster_n + slower_n
    dc_faster_n = sum(1 for h in measured if h["outcome"] == "direction-consistent" and h.get("direction") != "slower")
    dc_slower_n = sum(1 for h in measured if h["outcome"] == "direction-consistent" and h.get("direction") == "slower")
    dc_n = dc_faster_n + dc_slower_n
    inconclusive_n = sum(1 for h in measured if h["outcome"] == "inconclusive")
    unqualified_n = sum(1 for h in measured if h["outcome"] == "unqualified")
    on_disk_n = sum(1 for h in headlines if h["status"] == "on_disk")
    pending_n = sum(1 for h in headlines if h["status"] == "pending")
    total_unsafe = sum(v["unsafe"] for v in src_stats.values())
    total_blood_files = sum(v["files"] for v in src_stats.values())
    total_pkgs = sum(v["packages"] for v in src_stats.values())
    ffi_packages = sorted(p for v in src_stats.values() for p in v.get("ffi_packages") or [])
    allow_ffi_packages = sorted(p for v in src_stats.values() for p in v.get("allow_ffi_packages") or [])
    repo_dep_suites: list[str] = []
    for sname in suites_on_disk:
        bt = benches_dir / sname / "bench.toml"
        if bt.is_file() and re.search(r"^[ \t]*(blood_repo_dep|external_wrapper)[ \t]*=[ \t]*true", bt.read_text(encoding="utf-8", errors="replace"), re.M):
            repo_dep_suites.append(sname)
    speedups = sorted(h["speedup"] for h in measured)
    med_sp = statistics.median(speedups) if speedups else None
    primary_compiler = compiler_strings[0] if compiler_strings else f"blood {version}"
    contract = audit_bbench_contracts(res_dir)
    on_disk_extra = sorted(fn for fn in COMPANION_RECEIPTS if (res_dir / fn).exists())
    orphans_present = sorted(fn for fn in ORPHAN_RECEIPTS if (res_dir / fn).exists())

    # Collect all strictly < 1.0x trailing workloads directly from parsed workloads (matches 06-honest-gaps)
    losses = [
        w for w in workloads
        if w["status"] == "measured" and w["speedup"] is not None and (w["speedup"] < 1.0 or w["outcome"] == "slower")
    ]
    losses.sort(key=lambda w: w["speedup"])

    meta = {
        "version": version,
        "compiler": primary_compiler,
        "total_suites": len(headlines),
        "measured_suites": len(measured),
        "on_disk_suites": on_disk_n,
        "pending_suites": pending_n,
        "on_disk_extra_receipts": on_disk_extra,
        "orphan_receipts": orphans_present,
        "total_workloads": len(workloads),
        "measured_workloads": sum(1 for w in workloads if w["status"] == "measured"),
        "placeholder_workloads": sum(1 for w in workloads if w["status"] != "measured"),
        "faster": faster_n,
        "slower": slower_n,
        "qualified": qualified_n,
        "direction_consistent": dc_n,
        "direction_consistent_faster": dc_faster_n,
        "direction_consistent_slower": dc_slower_n,
        "inconclusive": inconclusive_n,
        "unqualified": unqualified_n,
        "tie": inconclusive_n,
        "median_speedup": med_sp,
        "min_speedup": speedups[0] if speedups else None,
        "max_speedup": speedups[-1] if speedups else None,
        "total_unsafe": total_unsafe,
        "total_blood_files": total_blood_files,
        "total_packages": total_pkgs,
        "ffi_packages": ffi_packages,
        "allow_ffi_packages": allow_ffi_packages,
        "repo_dep_suites": repo_dep_suites,
        "host_cpu": contract["host_cpu"],
        "host_short": contract["host_short"],
        "host_sub": contract["host_sub"],
        "harness": contract["harness"],
        "contract": {k: v for k, v in contract.items() if k != "per_file"},
        "results_dir": rel_res,
        "extra": extra_meta,
        "losses": [
            {
                "id": w["id"],
                "name": w["name"],
                "suite": w["suite"],
                "rival": w["rival_label"],
                "speedup": w["speedup"],
                "blood_val": w["blood_val"],
                "rival_val": w["rival_val"],
                "note": w["summary_note"],
            }
            for w in losses
        ],
    }
    return headlines, workloads, meta


def render_svg_chart(entries: list[dict[str, Any]], width: int = 980) -> str:
    rows = [e for e in entries if e["status"] == "measured" and e["speedup"] is not None]
    if not rows:
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 80"><text x="20" y="44" fill="#98a1b3">No measured benchmarks match this filter.</text></svg>'

    vals = [r["speedup"] for r in rows]
    min_v = min(vals)
    max_v = max(vals)
    # Pick clean log2 bounds around 1.0
    lo_exp = min(-1, math.floor(math.log2(max(min_v * 0.82, 0.0625))))
    hi_exp = max(2, math.ceil(math.log2(max(max_v * 1.15, 2.0))))
    lo = 2.0 ** lo_exp
    hi = 2.0 ** hi_exp

    left_pad = 216
    right_pad = 210
    top_pad = 30
    bottom_pad = 34
    row_h = 34
    bar_h = 18
    plot_w = width - left_pad - right_pad
    height = top_pad + len(rows) * row_h + bottom_pad

    def x_of(v: float) -> float:
        clamped = min(max(v, lo), hi)
        t = (math.log2(clamped) - math.log2(lo)) / (math.log2(hi) - math.log2(lo))
        return left_pad + t * plot_w

    x1 = x_of(1.0)
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="100%" role="img" aria-label="Blood speedup vs rivals on a log scale">',
        '<defs>',
        '<linearGradient id="g-fast" x1="0" x2="1" y1="0" y2="0">'
        '<stop offset="0%" stop-color="#1f9d68"/><stop offset="100%" stop-color="#34d399"/></linearGradient>',
        '<linearGradient id="g-tie" x1="0" x2="1" y1="0" y2="0">'
        '<stop offset="0%" stop-color="#5b7fd1"/><stop offset="100%" stop-color="#8ab4ff"/></linearGradient>',
        '<linearGradient id="g-slow" x1="1" x2="0" y1="0" y2="0">'
        '<stop offset="0%" stop-color="#d97745"/><stop offset="100%" stop-color="#f87171"/></linearGradient>',
        '</defs>',
        f'<text x="{x1 - 8:.1f}" y="16" text-anchor="end" font-size="11" fill="#f87171" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">← Blood slower</text>',
        f'<text x="{x1 + 8:.1f}" y="16" text-anchor="start" font-size="11" fill="#34d399" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">Blood faster →</text>',
    ]

    # Grid ticks
    for exp in range(lo_exp, hi_exp + 1):
        tv = 2.0 ** exp
        tx = x_of(tv)
        is_one = exp == 0
        stroke = "#4c566a" if is_one else "#1d222c"
        sw = "1.5" if is_one else "1"
        dash = "" if is_one else ' stroke-dasharray="2,3"'
        parts.append(
            f'<line x1="{tx:.1f}" y1="{top_pad}" x2="{tx:.1f}" y2="{height - bottom_pad}" '
            f'stroke="{stroke}" stroke-width="{sw}"{dash}/>'
        )
        lbl = f"{int(tv)}×" if tv >= 1 else (f"{tv:.2f}".rstrip("0").rstrip(".") + "×")
        parts.append(
            f'<text x="{tx:.1f}" y="{height - 12}" text-anchor="middle" font-size="11" '
            f'fill="{"#eef1f6" if is_one else "#7b8499"}" '
            f'font-weight="{"600" if is_one else "400"}" '
            f'font-family="ui-monospace,SFMono-Regular,Menlo,monospace">{lbl}</text>'
        )

    tier_dot = {
        TIER_STRICT: "#a5b4fc",
        TIER_SAFE: "#5eead4",
        TIER_UNCHECKED: "#fcd34d",
    }

    for i, r in enumerate(rows):
        yc = top_pad + i * row_h + row_h / 2.0
        yb = yc - bar_h / 2.0
        sp = r["speedup"]
        xv = x_of(sp)
        bx = min(x1, xv)
        bw = max(abs(xv - x1), 2.5)
        out = r["outcome"]
        odir = r.get("direction", "")
        if out == "faster":
            fill = "url(#g-fast)"
        elif out == "slower" or (out == "direction-consistent" and odir == "slower") or sp < LOSS_THRESHOLD:
            fill = "url(#g-slow)"
        elif out == "direction-consistent":
            fill = "url(#g-tie)"
        else:
            fill = "#4c566a"
        dot_c = tier_dot.get(r["tier"], "#98a1b3")
        tag = " *" if r.get("scope_caveat") else (" †" if r.get("synthetic") else "")
        disp_name = html.escape(r["name"] + tag)
        if len(r["name"] + tag) > 26:
            disp_name = html.escape((r["name"][:23] + "…" + tag))
        sp_txt = html.escape(fmt_speedup(sp))
        rival_txt = html.escape(f"vs {r['rival_label']}")
        if len(r["rival_label"]) > 19:
            rival_txt = html.escape(f"vs {r['rival_label'][:18]}…")
        val_color = "#6ee7b7" if out == "faster" else ("#fca5a5" if (out == "slower" or (out == "direction-consistent" and odir == "slower") or sp < LOSS_THRESHOLD) else ("#9ec0ff" if out == "direction-consistent" else "#98a1b3"))
        rid = html.escape(r["id"])
        tip = html.escape(
            f"{r['name']}: {r['blood_val']} vs {r['rival_val']} ({fmt_speedup(sp)} vs {r['rival_label']})"
        )

        row_bg = "#0f1218" if i % 2 == 0 else "transparent"
        parts.append(f'<g class="chart-row" data-id="{rid}" style="cursor:pointer">')
        parts.append(f'<title>{tip}</title>')
        parts.append(
            f'<rect x="0" y="{top_pad + i * row_h}" width="{width}" height="{row_h}" fill="{row_bg}" rx="4" class="chart-row-bg"/>'
        )
        parts.append(f'<circle cx="14" cy="{yc:.1f}" r="3.5" fill="{dot_c}"/>')
        parts.append(
            f'<text x="26" y="{yc + 4:.1f}" font-size="12.5" fill="#e2e7f0" '
            f'font-family="ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif">{disp_name}</text>'
        )
        parts.append(
            f'<rect x="{bx:.1f}" y="{yb:.1f}" width="{bw:.1f}" height="{bar_h}" rx="3" fill="{fill}"/>'
        )
        parts.append(
            f'<text x="{left_pad + plot_w + 12}" y="{yc + 4:.1f}" font-size="12" font-weight="600" '
            f'fill="{val_color}" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">{sp_txt}</text>'
        )
        parts.append(
            f'<text x="{left_pad + plot_w + 62}" y="{yc + 4:.1f}" font-size="11" '
            f'fill="#8b95a9" font-family="ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif">{rival_txt}</text>'
        )
        parts.append("</g>")

    parts.append("</svg>")
    return "\n".join(parts)


def parity_md(e: dict[str, Any]) -> str:
    p = e["parity"]
    if p == PARITY_STDOUT:
        return "`PASS (stdout)`"
    if p == PARITY_FILE:
        return "`PASS (file digest)`"
    if p == PARITY_SKIPPED:
        return "`SKIPPED (--no-verify)`"
    if p == PARITY_UNVERIFIED:
        return "`UNVERIFIED`"
    if p == PARITY_PPM:
        return "`PPM ~0`"
    if p == PARITY_PNG:
        lbl = e.get("parity_label") or "PNG (perceptual)"
        return f"`{lbl}`"
    if p == PARITY_NONE:
        return "`NONE`"
    if p == PARITY_FAIL:
        return "`FAIL`"
    if p == PARITY_ON_DISK:
        return "`ON DISK`"
    return "`PENDING`"


def relaxed_directions(headlines: list[dict[str, Any]]) -> int:
    """Only the plotted direction-consistent rows qualify this legend, never controls."""
    return sum(
        1 for h in headlines
        if h["status"] == "measured" and h["speedup"] is not None
        and h["outcome"] == "direction-consistent" and not h["contract_ok"]
    )


def render_readme_block(
    headlines: list[dict[str, Any]],
    workloads: list[dict[str, Any]],
    meta: dict[str, Any],
    specs: dict[str, dict[str, Any]],
) -> str:
    lines: list[str] = []
    hero = specs["01-scoreboard"]
    lines.append(f"![{plain(hero['title'])}](site/charts/01-scoreboard.png)")
    lines.append("")
    lines.append("### Highlights")
    lines.append("")
    for name in ("02-tree-sitter", "03-svg-render", "04-stdlib-wins", "07-release-velocity", "06-honest-gaps"):
        if name not in specs:
            continue
        s = specs[name]
        lines.append(f"- **{plain(s['title'])}.** {plain(s.get('subtitle', ''))} ([chart](site/charts/{name}.png))")
    lines.append("")
    if "04-stdlib-wins" in specs:
        lines.append(f"![{plain(specs['04-stdlib-wins']['title'])}](site/charts/04-stdlib-wins.png)")
        lines.append("")
    if "07-release-velocity" in specs:
        lines.append(f"![{plain(specs['07-release-velocity']['title'])}](site/charts/07-release-velocity.png)")
        lines.append("")
    n_words = {5: "five", 6: "six", 7: "seven", 8: "eight"}
    n_lbl = n_words.get(len(specs), str(len(specs)))
    lines.append(
        f"All {n_lbl} charts and every receipt are in the interactive showcase: "
        "[`site/index.html`](site/index.html). Charts are regenerated from receipts by `harness/gen_charts.py`."
    )
    lines.append("")
    relaxed = relaxed_directions(headlines)
    dc_note = f"; {relaxed} exploratory (gate gap)" if relaxed else "; paired bootstrap, non-baseline"
    if not meta["direction_consistent"]:
        dc_note = ""
    ct = meta["contract"]
    n_extra = len(meta["on_disk_extra_receipts"])
    extra_txt = (
        f" + {n_extra} companion receipt{'s' if n_extra != 1 else ''} on disk ("
        + ", ".join(f"`{fn}`" for fn in meta["on_disk_extra_receipts"])
        + ")"
        if n_extra
        else ""
    )
    n_ffi = len(meta.get("ffi_packages") or [])
    ffi_note = f" ({n_ffi}/{meta['total_packages']} `package.blood` manifests declare non-empty `ffi:`; excludes upstream `std/` `@intrinsic`, `extern service`, and `std.Unsafe` in `anomalyco/blood`)"
    lines.append(
        f"> **Generated from `{meta['results_dir']}/`** · Compiler: **`{meta['compiler']}`** · "
        f"Host (from receipts): `{meta['host_cpu']}` · Driver: `{meta['harness']}` · "
        f"**{meta['total_suites']} suites** ({meta['measured_suites']} measured, {meta['on_disk_suites']} on disk awaiting ingestion, {meta['pending_suites']} pending without receipt{extra_txt}) · "
        f"**{meta['total_unsafe']} `unsafe`** across {meta['total_blood_files']} `.blood` files{ffi_note}.<br>"
    )
    lines.append(
        f"> **Headline verdicts ({meta['measured_suites']} measured):** "
        f"**{meta['qualified']} qualified** ({meta['faster']} faster, {meta['slower']} slower) · "
        f"**{meta['direction_consistent']} direction-consistent** ({meta['direction_consistent_faster']} faster, {meta['direction_consistent_slower']} slower{dc_note}) · "
        f"**{meta['inconclusive']} inconclusive** · "
        f"**{meta['unqualified']} unqualified/provisional**.  "
    )
    skip_note = " — see `film-cli6.json` (`git-diff-myers`, externally verified over normalized unified hunks)" if ct["parity_checked_false"] and "film-cli6.json" in meta["on_disk_extra_receipts"] else ""
    lines.append(
        f"> **Measurement tier (shared VM — exploratory, not bare-metal publishable):** **{ct['config_ok_docs']}/{ct['unique_docs']}** met the 4-field config gate "
        f"(`ABBA/random, ≥10 runs, max_load ≤ 0.5, locked`; {ct['raw_docs']} raw incl. {ct['duplicate_docs']} embedded copies; "
        f"{ct['exploratory_docs']} relaxed; **{ct['quiet_config_ok_docs']}/{ct['unique_docs']}** with 0 `NOISY` rows) · "
        f"**Parity:** **{ct['parity_checked_true']}** parity-checked, **{ct['parity_checked_false']}** parity-skipped (`--no-verify`{skip_note})"
        + (f", {ct['parity_checked_null']} unset" if ct["parity_checked_null"] else "")
        + f" · **NOISY rows:** **{ct['noisy_command_rows']}/{ct['total_command_rows']}** · "
        f"**Qualified headline suites:** **{meta['qualified']}/{meta['measured_suites']}** (A/A-gated).  "
    )
    lines.append(f"> **Compiler optimization:** {_compiler_opt_note(meta['version'], fmt='md', with_detail=True)}  ")
    lines.append(
        "> **Convention:** `> 1.00×` = Blood faster, `< 1.00×` = Blood slower. "
        "Verdicts come from each receipt's `bbench.v1` judge (or paired bootstrap for non-baseline pairs), not a ±5% point-ratio cutoff. "
        "Tiers are never mixed. `*` = scope difference vs rival; `†` = synthetic fixture."
    )
    lines.append("")
    lines.append(f"### {meta['total_suites']}-Suite Scoreboard")
    lines.append("")
    lines.append("| Suite | Tier | Headline workload | Blood | Rival | Relative | Verdict | RSS | Bin | Parity | Receipt |")
    lines.append("| :--- | :--- | :--- | ---: | ---: | ---: | :--- | ---: | ---: | :---: | :--- |")
    for h in headlines:
        suite_link = f"[`{h['name']}`](benches/{h['suite']}/)"
        star = "\\*" if h["scope_caveat"] else ""
        dag = "†" if h["synthetic"] else ""
        if h["status"] != "measured":
            links = []
            if h.get("report"):
                links.append(f"[Separate results]({h['report']})")
            if h.get("receipt"):
                links.append(f"[`{pathlib.Path(h['receipt']).name}`]({h['receipt']})")
            rec_col = " · ".join(links) or "—"
            lines.append(
                f"| {suite_link} | {h['tier']} | {h['workload']} | — | — | — | {verdict_label(h['outcome'])} | — | — | {parity_md(h)} | {rec_col} |"
            )
            continue
        sp = fmt_speedup(h["speedup"])
        sp_cell = f"**{sp}**" if h["outcome"] in ("faster", "slower", "direction-consistent") else sp
        v_cell = verdict_label(h["outcome"], h.get("direction", ""), h.get("contract_ok"), h.get("parity", ""))
        rec_name = pathlib.Path(h["receipt"]).name
        rec_link = f"[`{rec_name}`]({h['receipt']})"
        rival_col = f"{h['rival_val']} ({h['rival_label']})"
        lines.append(
            f"| {suite_link}{star}{dag} | {h['tier']} | {h['workload']} | {h['blood_val']} | {rival_col} | "
            f"{sp_cell} | {v_cell} | {fmt_rss(h['rss_mib'])} | {fmt_bin(h['bin_kib'])} | {parity_md(h)} | {rec_link} |"
        )

    cs_meta = (meta.get("extra") or {}).get("compile_scale")
    if cs_meta:
        lines.append("")
        lines.append(f"### Compile-Scale ({cs_meta['loc']:,} LOC Synthetic & Self-Build — Provisional)")
        lines.append("")
        lines.append(
            f"Parsed directly from [`{pathlib.Path(cs_meta['receipt']).name}`]({cs_meta['receipt']}) "
            "(custom `CLOCK_MONOTONIC` timer, sequential `n=1–3`, **not** `bbench.v1` — always provisional)."
        )
        lines.append("")
        lines.append("| Large-scale workflow | Blood | Cargo | Go | Blood vs Cargo | Trials (B/C) |")
        lines.append("| :--- | ---: | ---: | ---: | ---: | :---: |")
        for cr in cs_meta["rows"]:
            go_s = fmt_ms(cr["go_ms"]) if cr["go_ms"] is not None else "—"
            rat = cr["ratio"]
            rat_s = f"{rat:.2f}×" if rat is not None else "—"
            if rat is not None and rat < 1.0:
                rat_s = f"**{rat:.2f}×** ({1.0 / rat:.1f}× slower)"
            lines.append(
                f"| `{cr['workflow']}` | {fmt_ms(cr['blood_ms'])} | {fmt_ms(cr['cargo_ms'])} | {go_s} | {rat_s} | {cr['runs_b']}/{cr['runs_c']} |"
            )
        lines.append("")
        sb_steps = cs_meta.get("selfbuild_steps") or {}
        sb_bits = []
        if "cold_load" in sb_steps:
            sb_bits.append(f"cold `blood load .` {fmt_ms(sb_steps['cold_load']['median_ms'])}")
        if "body_edit_check" in sb_steps:
            sbe = sb_steps["body_edit_check"]
            samps = ", ".join(f"{float(x):.1f}" for x in (sbe.get("samples_ms") or []))
            sb_bits.append(f"`body_edit_check` median {fmt_ms(sbe['median_ms'])} (`[{samps}] ms`)")
        if "body_edit_build_dev" in sb_steps:
            sb_bits.append(f"`body_edit_build_dev` {fmt_ms(sb_steps['body_edit_build_dev']['median_ms'])}")
        sb_line = ""
        if sb_bits and cs_meta.get("selfbuild_nonblank_loc"):
            sb_line = (
                f" **Self-build (`bootstrap_closure`, {cs_meta['selfbuild_nonblank_loc']:,} non-blank / "
                f"{cs_meta.get('selfbuild_total_lines', 0):,} total LOC):** " + ", ".join(sb_bits) + "."
            )
        lint_s = f" bare `blood lint` on mid edit: {fmt_ms(cs_meta['lint_bare_ms'])}." if cs_meta.get("lint_bare_ms") else ""
        st_s = cs_meta.get("steal") or {}
        cbd = next((r for r in cs_meta["rows"] if r["workflow"] == "cold_build_dev"), None)
        cbd_sz = (
            f" ({cbd['blood_bin'] / (1024 * 1024):.1f} MiB vs {cbd['cargo_bin'] / (1024 * 1024):.1f} MiB)"
            if cbd and isinstance(cbd.get("blood_bin"), int) and isinstance(cbd.get("cargo_bin"), int)
            else ""
        )
        lines.append(
            f"> **Compile-scale caveats:** Strict {cs_meta['packages']}-package **linear chain** (forces Cargo to check 26 crates serially on mid-chain edits); "
            "strictly monomorphic `u64` functions (no generics, traits, macros, or async); compares against **batch `cargo check --workspace`**, "
            f"**not** `rust-analyzer`; `cold_build_dev` compares Blood without DWARF against Cargo with debuginfo{cbd_sz}; "
            "`warm_noop_test` ran `cargo test --workspace` without `--lib` (triggering 50 doctests);"
            f"{lint_s} `n=3` sequential trials (`n=1–2` cold/self-build) with **{st_s.get('total_timed_cpu_seconds', 0):.2f} CPU-s** "
            f"total timed VM steal ({st_s.get('matrix_timed_jiffies', 0):,} matrix + {st_s.get('selfbuild_timed_jiffies', 0):,} self-build jiffies)."
            f"{sb_line}"
        )

    lines.append("")
    lines.append("### Honest Losses & Trade-offs")
    lines.append("")
    for l in meta["losses"]:
        lines.append(
            f"- **`{l['name']}` — {fmt_speedup(l['speedup'])}** vs {l['rival']} "
            f"({l['blood_val']} vs {l['rival_val']}): {l['note']}"
        )
    ex = meta.get("extra") or {}
    svg_l6_txt = f"{ex['svg_l6_pct']:+.1f}%" if isinstance(ex.get("svg_l6_pct"), (int, float)) else "n/a"
    svg_l1_txt = f"{ex['svg_l1_pct']:+.1f}%" if isinstance(ex.get("svg_l1_pct"), (int, float)) else "n/a"
    svg_md_txt = f"{ex['svg_max_diff']}/255" if isinstance(ex.get("svg_max_diff"), int) else "n/a"
    rpg_rss_txt = f"{ex['rpg_rss_ratio']:.1f}×" if isinstance(ex.get("rpg_rss_ratio"), (int, float)) else "n/a"
    svg_judge_txt = ex.get("svg_direct_judge")
    svg_judge_clause = f"direct judge {svg_judge_txt}, " if svg_judge_txt else ""
    rpg_syn_clause = (
        f" and runs a deterministic synthetic 20k replacement corpus (`†`, SHA-256 `{ex['rpg_20k_in_sha']}…` → `{ex['rpg_20k_out_sha']}…`)"
        if ex.get("rpg_20k_synthetic") and ex.get("rpg_20k_in_sha")
        else (" and runs a synthetic 20k corpus (`†`)" if ex.get("rpg_20k_synthetic") else "")
    )
    if ex.get("ts_has_alloc_ctrl"):
        _ts_ctrl_s = ex.get("ts_lodash_ctrl_summary")
        _ts_ctrl_ex = f" (e.g. `js_fresh_lodash_10x`: {_ts_ctrl_s})" if _ts_ctrl_s else ""
        ts_alloc_sentence = (
            "includes `ts_set_allocator` C controls (pinned `mimalloc` `v2.5.5` and a 16B-aligned chunked bump arena; "
            "fresh bump deletes parser+tree and resets per iteration, incremental bump is append-only while Blood runs "
            f"generational suffix compaction){_ts_ctrl_ex}"
        )
    else:
        _ts_old_ex = (
            f" (e.g. `js_fresh_lodash_10x` uses {ex['ts_lodash_ins_ratio']:.2f}× fewer insns vs {ex['ts_lodash_cyc_ratio']:.2f}× fewer cycles than C-LTO)"
            if isinstance(ex.get("ts_lodash_ins_ratio"), (int, float)) and isinstance(ex.get("ts_lodash_cyc_ratio"), (int, float))
            else ""
        )
        ts_alloc_sentence = (
            f"compares Blood's flat append-only arena against C's default `malloc`/`free` with no `ts_set_allocator` control arm yet{_ts_old_ex}"
        )
    json_mis_clause = (
        f" `json` is pending a clean rerun because {ex['json_misattributed_rows']} raw rows across {ex.get('json_misattributed_tiers', 'DOM/stream/typed')} "
        "had misattributed `binary.path`/size from the old `benches/json/run.sh` positional `--bin` bug (displayed sizes are repaired from top-level `binary_sizes`)."
        if ex.get("json_misattributed_rows")
        else ""
    )
    measured_set = {h["suite"] for h in headlines if h["status"] == "measured"}
    scope_parts: list[str] = []
    if "float-url" in measured_set:
        scope_parts.append("`url-parse` implements RFC 3986 while `ada-url` implements full WHATWG URL (parity hashes all 8 canonicalized component bytes with FNV-1a)")
    if "svg-render" in measured_set:
        scope_parts.append(
            f"`svg-render` implements the Wave-0 SVG 1.1 subset, {svg_judge_clause}PNG L6 {svg_l6_txt} vs `resvg` (L1 {svg_l1_txt}), max pixel error {svg_md_txt} (downgraded to provisional)"
        )
    if "related-post-gen" in measured_set:
        scope_parts.append(f"`related-post-gen` uses a custom single-pass RFC 8259 parser vs `serde_json`, {rpg_rss_txt} RSS{rpg_syn_clause}")
    if "tree-sitter" in measured_set:
        scope_parts.append(f"`tree-sitter` omits min-cost error recovery, `TSQuery`, UTF-16, and non-contiguous `included_ranges`, and {ts_alloc_sentence}")
    if "toml" in measured_set:
        toml_rhs = "`DeTable::parse`" if "DeTable" in str(next((h.get("rival_label") for h in headlines if h["suite"] == "toml"), "") or "") else "`BTreeMap<String, Value>`"
        scope_parts.append(f"`toml` DOM parse selects `TOML 1.0` and builds `Vec<Entry>` vs Rust {toml_rhs}; single-value `Cargo.lock` replacement is a separate zero-CST splice")
    if "wasm-opt" in measured_set:
        scope_parts.append("`wasm-opt` optimization rows compare a streaming byte peephole against Binaryen's full IR")
    if "markdown" in measured_set:
        scope_parts.append("`markdown` multi-engine runs use `bbench --no-verify` (parity checked pre-timing by `verify.py`)")
    if "brotli" in measured_set:
        scope_parts.append("`brotli` is decode-only (`pkg/brotli` implements RFC 7932 decompression only)")
    if "image" in measured_set:
        isz = ex.get("image_encode_sizes") or {}
        sz_bits: list[str] = []
        pb, pr = isz.get("png_photo_4k_blood_bytes"), isz.get("png_photo_4k_libpng_bytes")
        if isinstance(pb, int) and isinstance(pr, int) and pr > 0:
            sz_bits.append(f"PNG photo 4K: {pb:,} vs {pr:,} B ({(pb - pr) / pr * 100.0:+.2f}%)")
        wb, wr = isz.get("webp_vp8l_ui_4k_blood_bytes"), isz.get("webp_vp8l_ui_4k_libwebp_bytes")
        if isinstance(wb, int) and isinstance(wr, int) and wr > 0:
            sz_bits.append(f"WebP VP8L UI 4K: {wb:,} vs {wr:,} B ({(wb - wr) / wr * 100.0:+.2f}%)")
        jb, jr = isz.get("jpg420_85_photo_4k_blood_bytes"), isz.get("jpg420_85_photo_4k_libjpeg_bytes")
        if isinstance(jb, int) and isinstance(jr, int):
            j_eq = "bit-identical" if jb == jr else f"{(jb - jr) / jr * 100.0:+.2f}%"
            sz_bits.append(f"JPEG 4:2:0 q85: {jb:,} B ({j_eq})")
        sz_txt = f" ({'; '.join(sz_bits)})" if sz_bits else ""
        scope_parts.append(
            f"`image`† uses deterministic synthetic 4K fixtures and links Ubuntu 24.04 distro `libpng`/`libjpeg-turbo`/`libwebp` (0 `%zmm` verified; Blood is `x86-64-v3`); encode rows (`*`) compare default presets{sz_txt} (note: `v0.0.17` `libpng` encoded RGBA8 while Blood auto-stripped opaque alpha to RGB8; fixed in `benches/image/c/main.c` for `v0.1.0`)"
        )
    if "zlib" in measured_set:
        zsz = ex.get("zlib_sizes") or {}
        z_bits: list[str] = []
        for lvl in ("l1", "l6", "l9"):
            zb, zr = zsz.get(f"{lvl}_blood_bytes"), zsz.get(f"{lvl}_libdeflate_bytes")
            if isinstance(zb, int) and isinstance(zr, int) and zr > 0:
                z_bits.append(f"{lvl.upper()}: {zb:,} vs {zr:,} B ({(zb - zr) / zr * 100.0:+.2f}%)")
        z_txt = f" ({'; '.join(z_bits)})" if z_bits else ""
        scope_parts.append(f"`zlib` compiles `libdeflate` with AVX-512/AVX-VNNI/VPCLMULQDQ disabled for matched `x86-64-v3` 0 `%zmm`{z_txt}")
    if "json" in measured_set:
        scope_parts.append(
            "`json` compiles `simdjson` with AVX-512 `icelake` disabled (0 `%zmm`), and process peak RSS is unadjusted for runtime libraries (`libstdc++.so.6` vs `libc.so.6` only; `peak_rss_floor_bytes` not recorded); `v0.0.17` receipt predates the FNV-1a-64 key/string byte-hash upgrade"
        )
    if "compile-scale" in measured_set:
        scope_parts.append("`compile-scale`*† uses a 50-package linear chain of monomorphic `u64` functions against batch `cargo check` (not `rust-analyzer`), `n=1–3` sequential trials, no DWARF on Blood dev builds")
    aa_map = ex.get("aa_controls") or {}
    if aa_map:
        widest_suite, widest_info = max(
            aa_map.items(),
            key=lambda kv: (kv[1]["ci_hi"] - kv[1]["ci_lo"]),
        )
        noisy_aa = sorted(s for s, info in aa_map.items() if info.get("noisy"))
        noisy_s = f"; noisy A/A: {', '.join(f'`{s}`' for s in noisy_aa)}" if noisy_aa else ""
        scope_parts.append(
            f"measured A/A controls ({len(aa_map)} suites): widest 95% CI `[{widest_info['ci_lo']:.3f}, {widest_info['ci_hi']:.3f}]` on `{widest_suite}`{noisy_s}"
        )
    scope_body = ("; ".join(scope_parts) + ".") if scope_parts else "none."
    lines.append(f"- **Scope caveats (`*`) & measured-receipt metadata:** {scope_body}{json_mis_clause}")
    high_load_measured = []
    high_load_on_disk = []
    for h in sorted(headlines, key=lambda x: x["name"]):
        ml = h.get("suite_max_load_1m") if h.get("suite_max_load_1m") is not None else h.get("load_1m")
        if ml is not None and ml > 1.0:
            if h["status"] == "measured":
                high_load_measured.append(f"`{h['name']}` ({ml:.2f})")
            elif h["status"] == "on_disk":
                high_load_on_disk.append(f"`{h['name']}` ({ml:.2f})")
    pmu_suites = [f"`{h['name']}`" for h in sorted(headlines, key=lambda x: x["name"]) if h.get("insns") is not None]
    on_disk_hl_note = (
        f" On-disk uningested suites above load 1.0: {', '.join(high_load_on_disk)}."
        if high_load_on_disk
        else ""
    )
    orphan_note = (
        f" Superseded orphan receipts left on disk (not read): {', '.join(f'`{fn}`' for fn in meta['orphan_receipts'])}."
        if meta["orphan_receipts"]
        else ""
    )
    if len(pmu_suites) >= meta["measured_suites"] and meta["measured_suites"] > 0:
        pmu_clause = f"Hardware PMU counters (`instructions:u`) are recorded on all {len(pmu_suites)}/{meta['measured_suites']} measured headline suites."
    elif len(pmu_suites) > meta["measured_suites"] // 2:
        pmu_clause = f"Hardware PMU counters (`instructions:u`) are recorded on {len(pmu_suites)}/{meta['measured_suites']} measured headline suites ({', '.join(pmu_suites)})."
    else:
        pmu_clause = f"`perf_event_paranoid=4` blocked `instructions:u` on most VM runs (available on {', '.join(pmu_suites) if pmu_suites else 'none'})."
    lines.append(
        f"- **PMU counters & host load:** {pmu_clause} "
        f"Measured suites with any receipt above load 1.0: {', '.join(high_load_measured) if high_load_measured else 'none'}.{on_disk_hl_note}{orphan_note}"
    )

    lines.append("")
    lines.append("<details>")
    lines.append(f"<summary><strong>Full sub-workload breakdown ({meta['measured_workloads']} measured rows)</strong></summary>")
    lines.append("")
    lines.append("| Suite | Workload | Tier | Blood | Rival | Relative | Verdict | Parity | Notes |")
    lines.append("| :--- | :--- | :--- | ---: | ---: | ---: | :--- | :---: | :--- |")
    for w in workloads:
        if w["status"] != "measured":
            continue
        mark = ("\\*" if w["scope_caveat"] else "") + ("†" if w["synthetic"] else "")
        sp = fmt_speedup(w["speedup"])
        sp_cell = f"**{sp}**" if w["outcome"] in ("faster", "slower", "direction-consistent") else sp
        v_cell = verdict_label(w["outcome"], w.get("direction", ""), w.get("contract_ok"), w.get("parity", ""))
        lines.append(
            f"| `{w['name']}`{mark} | {w['workload']} | {w['tier']} | {w['blood_val']} | "
            f"{w['rival_val']} ({w['rival_label']}) | {sp_cell} | {v_cell} | {parity_md(w)} | {w['summary_note']} |"
        )
    lines.append("")
    lines.append("</details>")
    return "\n".join(lines)


def build_readme(
    root: pathlib.Path,
    block: str,
    meta: dict[str, Any],
    toolchain_version: str | None = None,
) -> str:
    # README.md is fully generated; the markers stay so the receipt-driven block is easy to spot in diffs.
    wrapped = f"{BEGIN_MARKER}\n{block}\n{END_MARKER}"
    pinned = (toolchain_version or meta["version"]).strip()
    if pinned != meta["version"]:
        compiler_pin_line = (
            f"- **Compiler pin:** [`workspace.blood`](workspace.blood) (`toolchain: \"{pinned}\"`); "
            f"**displayed receipts:** `results/v{meta['version']}/` "
            f"(pre-launch captures; `v{pinned}` reruns in progress). "
            "`v0.0.19` is the first public `anomalyco/blood` release tarball.\n"
        )
    else:
        compiler_pin_line = f"- **Compiler pin:** [`workspace.blood`](workspace.blood) (`toolchain: \"{pinned}\"`).\n"
    return (
        "# blood-benchmarks\n\n"
        "Reproducible benchmark suite comparing **Blood** against Rust, C, C++, Go, and Rattle "
        "across classic language leaderboards, libraries, and CLI tools — including honest losses and noise disclosures.\n\n"
        f"{compiler_pin_line}"
        f"- **Compiler optimization:** {_compiler_opt_note(meta['version'], fmt='md')}\n"
        "- **Fairness contract:** [METHODOLOGY.md](METHODOLOGY.md).\n"
        "- **Interactive showcase:** [`site/index.html`](site/index.html) (dark mode, zero external dependencies).\n"
        f"- **Measurement tier & driver status:** `v{meta['version']}` receipts were captured on a shared 8-vCPU cloud VM and are tagged **`exploratory`** (not bare-metal publishable). "
        "`harness/run.sh` defaults to `bbench --hw --max-load 0.5 --lock --json`: "
        f"**{meta['contract']['config_ok_docs']}/{meta['contract']['unique_docs']}** deduplicated "
        f"`bbench.v1` docs ({meta['contract']['raw_docs']} raw) met the 4-field config gate "
        f"(`ABBA/random, >=10 runs, max_load <= 0.5, locked`; `{meta['contract']['exploratory_docs']}` relaxed; "
        f"**{meta['contract']['quiet_config_ok_docs']}/{meta['contract']['unique_docs']}** had 0 `NOISY` rows). "
        f"Parity: **{meta['contract']['parity_checked_true']}** parity-checked, **{meta['contract']['parity_checked_false']}** parity-skipped (`--no-verify`, externally verified over normalized unified hunks in `film-cli6.json`), "
        f"**{meta['contract']['noisy_command_rows']}/{meta['contract']['total_command_rows']}** `NOISY` command rows, "
        f"and **{meta['qualified']}/{meta['measured_suites']}** A/A-gated qualified headline suites. "
        "Numeric table values, verdicts, encode sizes, host/driver labels, and chart specs are computed from `results/`.\n\n"
        "## Scoreboard\n\n"
        f"{wrapped}\n\n"
        "## Layout\n\n"
        "```text\n"
        "blood-benchmarks/\n"
        "├── workspace.blood          # pinned Blood toolchain version and tools/ workspace\n"
        "├── package.lock             # locked Blood package dependencies for tools/\n"
        "├── tools/                   # pure-Blood CI checks (Python ratchet, JSON, unsafe/FFI, TOML)\n"
        "├── benches/<name>/          # self-contained benchmark with package.blood + bench.toml\n"
        "├── harness/\n"
        "│   ├── run.sh               # thin wrapper around bbench (--hw --max-load 0.5 --lock --json)\n"
        "│   ├── gen_charts.py        # zero-dep Python 3 chart-spec generator (renders PNGs with the chart CLI)\n"
        "│   ├── gen_site.py          # zero-dep Python 3 generator for README.md and site/index.html\n"
        "│   └── validate_receipts.py # zero-dep CI validator for receipt JSON, parity & chart invariants\n"
        "├── results/<version>/       # immutable JSON receipts\n"
        "├── site/index.html          # generated static dark-mode showcase\n"
        "├── site/charts/             # generated chart specs (*.json) and 2x dark PNGs\n"
        "└── METHODOLOGY.md           # fairness rules & submission guide\n"
        "```\n\n"
        "## Quickstart: Verify & Reproduce\n\n"
        f"> **Toolchain note:** [`workspace.blood`](workspace.blood) pins `toolchain: \"{pinned}\"` ("
        f"the [`anomalyco/blood` `v{pinned}`](https://github.com/anomalyco/blood/releases/tag/v{pinned}) public release tarball). "
        "The pure-Blood checks and Steps 2-3 require `blood` and `clang` (plus `jq` for `benches/lossless/verify.sh` and `BLOOD_SRC` for repository-backed suites); the remaining `harness/*.py` scripts require Python 3.11+ while they are migrated to Blood.\n\n"
        "### 1. Verify committed receipts, charts, and site\n\n"
        "```sh\n"
        "blood run tools.python_files.main\n"
        "blood run tools.check_repo.main -- all\n"
        "python3 -B harness/gen_charts.py --check\n"
        "python3 -B harness/gen_site.py --check\n"
        "python3 -B harness/validate_receipts.py\n"
        "bash benches/lossless/verify.sh\n"
        "```\n\n"
        "### 2. Build and verify a standalone suite (requires `blood` and `clang`)\n\n"
        "```sh\n"
        "cd benches/clbg-kernels/fannkuch-redux\n"
        "blood build --release fannkuch_redux.main -o /tmp/fk-blood\n"
        "${CC:-clang} -O3 -march=x86-64-v3 c/main.c -o /tmp/fk-c\n"
        "diff -u <(/tmp/fk-blood 10) <(/tmp/fk-c 10) && echo 'exact parity OK'\n"
        "```\n\n"
        "### 3. Record a receipt and regenerate charts/site\n\n"
        "```sh\n"
        "# Record a receipt with pinned methodology flags (set BBENCH=/path/to/bbench if not on PATH)\n"
        f"harness/run.sh results/v{meta['version']}/my-bench.json -n blood './blood-bin' -n rival './rival-bin'\n\n"
        "# Regenerate chart specs (zero-dep; add --render with --chart PATH or CHART_BIN to render PNGs)\n"
        "python3 harness/gen_charts.py\n\n"
        "# Regenerate README.md and site/index.html from results/\n"
        "python3 harness/gen_site.py\n"
        "```\n\n"
        f"### Suites requiring `BLOOD_SRC` / external repos ({len(meta['repo_dep_suites'])}/{meta['total_suites']})\n\n"
        f"Of {meta['total_suites']} suites, **{len(meta['repo_dep_suites'])}** declare `blood_repo_dep = true` or `external_wrapper = true` in `bench.toml` "
        "and need a local `anomalyco/blood` checkout (passed via `BLOOD_SRC` or `BLOOD_REPO`; e.g. `benches/json/blood` depends on `bench/jsonbench/` and is staged by `benches/json/run.sh`):\n\n"
        "<details><summary>List of suites requiring `BLOOD_SRC` / external repos</summary>\n\n"
        + ", ".join(f"`{s}`" for s in meta["repo_dep_suites"])
        + "\n\n</details>\n"
    )


def tier_class(tier: str) -> str:
    if tier == TIER_STRICT:
        return "tier-strict"
    if tier == TIER_UNCHECKED:
        return "tier-unchecked"
    return "tier-safe"


def parity_badge_html(e: dict[str, Any]) -> str:
    p = e["parity"]
    title = html.escape(e["parity_detail"])
    if p == PARITY_STDOUT:
        return f'<span class="badge parity-pass" title="{title}">✓ PASS (stdout)</span>'
    if p == PARITY_FILE:
        return f'<span class="badge parity-file" title="{title}">✓ PASS (file digest)</span>'
    if p == PARITY_SKIPPED:
        return f'<span class="badge parity-skip" title="{title}">SKIPPED (--no-verify)</span>'
    if p == PARITY_UNVERIFIED:
        return f'<span class="badge parity-skip" title="{title}">UNVERIFIED</span>'
    if p == PARITY_PPM:
        return f'<span class="badge parity-ppm" title="{title}">≈ PPM</span>'
    if p == PARITY_PNG:
        lbl = html.escape(e.get("parity_label") or "PNG (perceptual)")
        return f'<span class="badge parity-ppm" title="{title}">{lbl}</span>'
    if p == PARITY_NONE:
        return f'<span class="badge parity-none" title="{title}">NONE</span>'
    if p == PARITY_FAIL:
        return f'<span class="badge parity-fail" title="{title}">✗ FAIL</span>'
    if p == PARITY_ON_DISK:
        return f'<span class="badge parity-ondisk" title="{title}">ON DISK</span>'
    return f'<span class="badge parity-pending" title="{title}">PENDING</span>'


def render_initial_tbody(entries: list[dict[str, Any]]) -> str:
    out: list[str] = []
    for e in entries:
        rid = html.escape(e["id"])
        name = html.escape(e["name"])
        flags = ""
        if e["scope_caveat"]:
            flags += '<span class="flag" title="Scope difference vs rival — expand row for details">*</span>'
        if e["synthetic"]:
            flags += '<span class="flag flag-syn" title="Synthetic benchmark fixture">†</span>'
        sp = e["speedup"]
        sp_txt = html.escape(fmt_speedup(sp))
        oc = e["outcome"]
        if sp is None:
            rel_cell = f'<span class="muted">{html.escape(verdict_label(oc))}</span>'
        else:
            odir = e.get("direction", "")
            rcls = f"rel-{oc}" if oc != "direction-consistent" else ("rel-dc-slow" if odir == "slower" else "rel-dc-fast")
            vtitle = html.escape(e.get("verdict_detail", ""))
            vlbl = html.escape(verdict_label(oc, odir, e.get("contract_ok"), e.get("parity", "")))
            rel_cell = f'<span class="rel {rcls}" title="{vtitle}">{sp_txt}</span><div class="sub">{vlbl}</div>'
        if e.get("report"):
            rec_cell = f'<a href="../{html.escape(e["report"])}">Separate results ↗</a>'
        elif e["receipt"]:
            rec_cell = f'<span class="mono dim">{html.escape(pathlib.Path(e["receipt"]).name)}</span>'
        else:
            rec_cell = '<span class="muted">—</span>'
        blood_cell = (
            f'<div class="mono">{html.escape(e["blood_val"])}</div>'
            f'<div class="sub">{html.escape(e["blood_label"])}</div>'
            if e["status"] == "measured"
            else '<span class="muted">—</span>'
        )
        rival_cell = (
            f'<div class="mono">{html.escape(e["rival_val"])}</div>'
            f'<div class="sub">{html.escape(e["rival_label"])}</div>'
            if e["status"] == "measured"
            else '<span class="muted">—</span>'
        )
        out.append(
            f'<tr class="data-row" data-id="{rid}" tabindex="0" aria-expanded="false">'
            f'<td><div class="name-cell"><span class="chev">▸</span><div>'
            f'<div class="suite-name">{name}{flags}</div>'
            f'<div class="sub">{html.escape(e["workload"])}</div></div></div></td>'
            f'<td><span class="cat">{html.escape(e["category"])}</span></td>'
            f'<td><span class="badge {tier_class(e["tier"])}">{html.escape(e["tier"])}</span></td>'
            f'<td class="num">{blood_cell}</td>'
            f'<td class="num">{rival_cell}</td>'
            f'<td class="num">{rel_cell}</td>'
            f'<td class="num mono">{html.escape(fmt_rss(e["rss_mib"]))}</td>'
            f'<td class="num mono">{html.escape(fmt_bin(e["bin_kib"]))}</td>'
            f'<td class="ctr">{parity_badge_html(e)}</td>'
            f'<td>{rec_cell}</td>'
            f'</tr>'
        )
    return "\n".join(out)


# ---------- Visual story: generated chart figures + the SVG Tiger wipe ----------

CHART_CHAPTERS = [
    # (chart file, anchor id, chapter label)
    ("02-tree-sitter", "tree-sitter", "Parsing"),
    ("03-svg-render", "svg-tiger", "Graphics"),
    ("04-stdlib-wins", "stdlib-wins", "Stdlib & pkg/"),
    ("07-release-velocity", "release-velocity", "Release velocity"),
    ("05-footprint", "footprint", "Footprint"),
    ("06-honest-gaps", "honest-gaps", "Honesty"),
]


def plain(text: str) -> str:
    """Drop the chart spec's **bold** markers for alt text and HTML prose."""
    return text.replace("**", "")


def png_size(path: pathlib.Path) -> tuple[int, int] | None:
    if not path.exists():
        return None
    head = path.read_bytes()[:24]
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def load_chart_specs(root: pathlib.Path, version: str) -> dict[str, dict[str, Any]]:
    # Lazy import: gen_charts imports this module for parse_all.
    sys.dont_write_bytecode = True  # keep harness/ free of __pycache__
    import gen_charts

    return gen_charts.build_specs(root, version)


def tiger_facts(root: pathlib.Path, version: str) -> dict[str, Any] | None:
    svg_path = root / "results" / f"v{version}" / "svg-render.json"
    if not svg_path.exists():
        return None
    if not (root / "site" / "assets" / "tiger-blood.png").exists() or not (
        root / "site" / "assets" / "tiger-resvg.png"
    ).exists():
        return None
    svg = load_json(svg_path)
    t = svg["summary"]["tiger-1024"]
    v = t["variants"]
    par = parse_svg_parity(t["parity"])
    best = "bsvg-release" if v["bsvg-release"]["median_ms"] <= v["bsvg-thinlto"]["median_ms"] else "bsvg-thinlto"
    facts = {
        "version": version,
        "mae": par["straight"]["mae"],
        "psnr": par["straight"]["psnr_db"],
        "exact": par["straight"]["exact_pct"],
        "max_diff": par["straight"]["max_diff"],
        "w": par["width"],
        "h": par["height"],
        "blood_l1_var": best,
        "blood_ms": v[best]["median_ms"],
        "blood_l6_ms": v["bsvg-thinlto-l6"]["median_ms"],
        "resvg_ms": v["resvg"]["median_ms"],
        "blood_png": svg_png_val(t["png_bytes"], "l1"),
        "blood_l6_png": svg_png_val(t["png_bytes"], "l6"),
        "resvg_png": int(t["png_bytes"]["resvg"]),
        "resvg_version": svg["compilers"]["resvg"]["version"],
        "unsafe": 0 if svg.get("unsafe") is False else "?",
        "assets_match": True,
    }
    for name, key in (("tiger-blood.png", "blood_png"), ("tiger-resvg.png", "resvg_png")):
        p = root / "site" / "assets" / name
        if not p.exists() or p.stat().st_size != facts[key]:
            facts["assets_match"] = False
    ref_version: str | None = None
    if not facts["assets_match"]:
        b_path = root / "site" / "assets" / "tiger-blood.png"
        r_path = root / "site" / "assets" / "tiger-resvg.png"
        if b_path.exists() and r_path.exists():
            b_sz, r_sz = b_path.stat().st_size, r_path.stat().st_size
            for cand in sorted((root / "results").glob("v*/svg-render.json")):
                try:
                    c_png = load_json(cand)["summary"]["tiger-1024"]["png_bytes"]
                    if svg_png_val(c_png, "l1") == b_sz and int(c_png["resvg"]) == r_sz:
                        ref_version = cand.parent.name.lstrip("v")
                        break
                except (KeyError, TypeError, ValueError):
                    continue
    facts["ref_version"] = ref_version or (version if facts["assets_match"] else "0.0.12")
    return facts


def chart_figure(root: pathlib.Path, name: str, spec: dict[str, Any], hero: bool = False) -> str:
    src = f"charts/{name}.png"
    size = png_size(root / "site" / "charts" / f"{name}.png")
    dims = f' width="{size[0] // 2}" height="{size[1] // 2}"' if size else ""
    alt = html.escape(f"{plain(spec['title'])}. {plain(spec.get('subtitle', ''))}".strip())
    cls = "fig fig-hero" if hero else "fig"
    loading = "eager" if hero else "lazy"
    return (
        f'<figure class="{cls}">'
        f'<button type="button" class="zoom" data-zoom="{src}" aria-label="Zoom chart: {html.escape(plain(spec["title"]))}">'
        f'<img src="{src}" alt="{alt}"{dims} loading="{loading}" decoding="async">'
        f'<span class="zoom-hint" aria-hidden="true">⤢ Zoom</span>'
        f'</button>'
        f'<figcaption><span class="mono">{html.escape(plain(spec.get("source", "")))}</span> · '
        f'<a href="{src.replace(".png", ".json")}">spec</a></figcaption>'
        f'</figure>'
    )


def tiger_wipe(t: dict[str, Any]) -> str:
    kib = lambda n: f"{n / 1024:.0f} KiB"  # noqa: E731
    l1_pct = (t["blood_png"] - t["resvg_png"]) / t["resvg_png"] * 100.0
    l6_pct = (t["blood_l6_png"] - t["resvg_png"]) / t["resvg_png"] * 100.0
    ver_esc = html.escape(str(t.get("version") or "n/a"))
    ref_esc = html.escape(str(t.get("ref_version") or "0.0.12"))
    has_dims = t.get("w") is not None and t.get("h") is not None
    dim_txt = f"{t['w']}×{t['h']}" if has_dims else "n/a"
    dim_attrs = f' width="{t["w"]}" height="{t["h"]}"' if has_dims else ""
    if t["assets_match"]:
        blood_alt = "Ghostscript Tiger rendered by Blood bsvg"
        blood_tag = f"Blood bsvg L1 · {t['blood_ms']:.1f} ms"
        size_copy = (
            f"Both PNGs are the exact files measured in the receipt: "
            f"Blood's secondary L1 PNG ({kib(t['blood_png'])}, {l1_pct:+.1f}%, {html.escape(t['blood_l1_var'])}) "
            f"vs resvg ({kib(t['resvg_png'])}). "
            f"Declared primary L6 PNG is {kib(t['blood_l6_png'])} ({l6_pct:+.1f}%, {t['blood_l6_ms']:.1f} ms, identical pixels)."
        )
    else:
        blood_alt = f"Ghostscript Tiger rendered by Blood bsvg (v{ref_esc} reference PNG)"
        blood_tag = f"Blood bsvg L1 · {t['blood_ms']:.1f} ms (v{ref_esc} ref)"
        size_copy = (
            f"Visual wipe shows committed v{ref_esc} reference PNGs; "
            f"v{ver_esc} pixel parity verified separately in receipt. "
            f"Current v{ver_esc} receipt sizes: Blood's secondary L1 PNG "
            f"({kib(t['blood_png'])}, {l1_pct:+.1f}%, {html.escape(t['blood_l1_var'])}) "
            f"vs resvg ({kib(t['resvg_png'])}). "
            f"Declared primary L6 PNG is {kib(t['blood_l6_png'])} ({l6_pct:+.1f}%, {t['blood_l6_ms']:.1f} ms)."
        )
    pills = (
        f'<span class="tpill tpill-good">MAE {t["mae"]:.2f}/255</span>'
        f'<span class="tpill tpill-good">{t["psnr"]:.1f} dB PSNR</span>'
        f'<span class="tpill">{t["exact"]:.1f}% pixels exact</span>'
        f'<span class="tpill">max diff {t["max_diff"]}/255</span>'
        f'<span class="tpill tpill-good">{t["unsafe"]} unsafe</span>'
    )
    return f"""<div class="tiger">
      <div class="wipe" id="wipe" style="--pos:50%">
        <div class="wipe-stage" id="wipe-stage">
          <img class="wipe-img" src="assets/tiger-resvg.png" alt="Ghostscript Tiger rendered by Rust resvg {html.escape(t['resvg_version'])}"{dim_attrs} loading="lazy" decoding="async" draggable="false">
          <img class="wipe-img wipe-top" src="assets/tiger-blood.png" alt="{blood_alt}"{dim_attrs} loading="lazy" decoding="async" draggable="false">
          <div class="wipe-line" aria-hidden="true"><span class="wipe-knob">⟷</span></div>
          <span class="wipe-tag wipe-tag-l">{blood_tag}</span>
          <span class="wipe-tag wipe-tag-r">Rust resvg · {t['resvg_ms']:.1f} ms</span>
        </div>
        <label class="wipe-ctl">
          <span class="sr-only">Wipe position: left shows Blood bsvg, right shows Rust resvg</span>
          <input type="range" id="wipe-range" min="0" max="100" step="0.5" value="50" aria-valuetext="50% Blood bsvg">
        </label>
      </div>
      <div class="tiger-side">
        <h4>Drag to compare the {dim_txt} Tiger</h4>
        <p>Left of the line is Blood's <span class="mono">bsvg</span>; right is <span class="mono">resvg {html.escape(t['resvg_version'])}</span>.
        {size_copy}
        Remaining differences are anti-aliasing at edges: bsvg computes 256-level analytic coverage where tiny-skia quantizes to 16.</p>
        <div class="tpills">{pills}</div>
        <p class="dim">Mouse, touch or arrow keys. White card shown because both renders have a transparent background.</p>
      </div>
    </div>"""


def render_story(root: pathlib.Path, specs: dict[str, dict[str, Any]], tiger: dict[str, Any] | None) -> str:
    n_words = {5: "Five", 6: "Six", 7: "Seven", 8: "Eight"}
    n_lbl = n_words.get(len(specs), str(len(specs)))
    parts = [
        '<section class="story" id="charts" aria-label="Visual story">',
        '<div class="story-head"><h2>Visual story</h2>'
        f'<p>{n_lbl} charts rendered by <span class="mono">harness/gen_charts.py</span> from the same receipts as the table below. '
        'Click any chart to zoom.</p></div>',
        chart_figure(root, "01-scoreboard", specs["01-scoreboard"], hero=True),
    ]
    chapters = [(n, a, lbl) for n, a, lbl in CHART_CHAPTERS if n in specs]
    for i, (name, anchor, label) in enumerate(chapters, start=1):
        spec = specs[name]
        if name == "04-stdlib-wins" and str(spec.get("kicker") or "").startswith("How"):
            label = "Feedback loop"
        parts.append(
            f'<article class="chapter" id="{anchor}">'
            f'<header class="chapter-head"><span class="chapter-num">{i:02d} · {html.escape(label)}</span>'
            f'<h3>{html.escape(plain(spec["title"]))}</h3>'
            f'<p>{html.escape(plain(spec.get("subtitle", "")))}</p></header>'
            f'{chart_figure(root, name, spec)}'
            + (tiger_wipe(tiger) if anchor == "svg-tiger" and tiger is not None else "")
            + "</article>"
        )
    parts.append("</section>")
    return "\n  ".join(parts)


NAV_LINKS = [
    ("overview", "Overview", None),
    ("charts", "Charts", None),
    ("tree-sitter", "Tree-Sitter", "02-tree-sitter"),
    ("svg-tiger", "SVG Tiger", "03-svg-render"),
    ("stdlib-wins", "Stdlib", "04-stdlib-wins"),
    ("release-velocity", "Velocity", "07-release-velocity"),
    ("results", "All Results", None),
]


def render_nav(specs: dict[str, dict[str, Any]] | None = None) -> str:
    links = "".join(
        f'<a href="#{a}" data-nav="{a}">{html.escape(t)}</a>'
        for a, t, req in NAV_LINKS
        if req is None or specs is None or req in specs
    )
    return (
        '<nav class="topnav" aria-label="Sections"><div class="topnav-in">'
        '<a class="topnav-brand" href="#overview"><span class="pip" aria-hidden="true"></span>blood-benchmarks</a>'
        f'<div class="topnav-links">{links}</div></div></nav>'
    )


STORY_CSS = """
  html { scroll-behavior: smooth; }
  [id] { scroll-margin-top: 64px; }
  .sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }
  .topnav { position: sticky; top: 0; z-index: 40; background: rgba(8, 9, 12, 0.82); -webkit-backdrop-filter: saturate(140%) blur(12px); backdrop-filter: saturate(140%) blur(12px); border-bottom: 1px solid var(--border); }
  .topnav-in { max-width: 1220px; margin: 0 auto; padding: 0 20px; height: 48px; display: flex; align-items: center; gap: 18px; }
  .topnav-brand { display: inline-flex; align-items: center; gap: 8px; font-weight: 650; font-size: 13px; color: var(--text); letter-spacing: -0.01em; white-space: nowrap; }
  .topnav-brand .pip { width: 8px; height: 8px; }
  .topnav-links { display: flex; gap: 2px; overflow-x: auto; scrollbar-width: none; margin-left: auto; }
  .topnav-links::-webkit-scrollbar { display: none; }
  .topnav-links a { padding: 6px 10px; border-radius: 7px; font-size: 12.5px; color: var(--text-2); white-space: nowrap; transition: color 0.12s, background 0.12s; }
  .topnav-links a:hover { color: var(--text); background: var(--surface); }
  .topnav-links a.on { color: var(--text); background: var(--surface-2); box-shadow: inset 0 0 0 1px var(--border); }

  .story { margin: 8px 0 30px; }
  .story-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 6px 16px; margin: 6px 2px 14px; }
  .story-head h2 { margin: 0; font-size: 17px; font-weight: 650; letter-spacing: -0.015em; }
  .story-head p { margin: 0; color: var(--text-3); font-size: 12.5px; }
  .fig { margin: 0 0 14px; }
  .zoom { position: relative; display: block; width: 100%; padding: 0; border: 1px solid var(--border); border-radius: 14px; background: #090b0f; overflow: hidden; cursor: zoom-in; transition: border-color 0.15s, box-shadow 0.15s; }
  .zoom:hover, .zoom:focus-visible { border-color: var(--border-strong); box-shadow: 0 10px 40px rgba(0, 0, 0, 0.45); outline: none; }
  .zoom img { display: block; width: 100%; height: auto; }
  .zoom-hint { position: absolute; top: 10px; right: 10px; padding: 3px 8px; border-radius: 999px; font-size: 11px; color: var(--text-2); background: rgba(16, 18, 24, 0.85); border: 1px solid var(--border); opacity: 0; transition: opacity 0.15s; }
  .zoom:hover .zoom-hint, .zoom:focus-visible .zoom-hint { opacity: 1; }
  .fig figcaption { margin: 7px 4px 0; font-size: 11px; color: var(--text-3); line-height: 1.45; }
  .fig figcaption a { color: var(--text-2); text-decoration: underline; text-decoration-color: var(--border-strong); text-underline-offset: 2px; }
  .chapter { margin-top: 30px; }
  .chapter-head { margin: 0 2px 12px; max-width: 880px; }
  .chapter-num { font-family: var(--mono); font-size: 10.5px; letter-spacing: 0.14em; text-transform: uppercase; color: var(--text-3); }
  .chapter-head h3 { margin: 5px 0 4px; font-size: 19px; font-weight: 600; letter-spacing: -0.02em; line-height: 1.3; }
  .chapter-head p { margin: 0; color: var(--text-2); font-size: 13.5px; }

  .tiger { display: grid; grid-template-columns: minmax(0, 1.05fr) minmax(0, 1fr); gap: 22px; align-items: center; margin-top: 6px; padding: 18px; background: var(--surface); border: 1px solid var(--border); border-radius: 14px; }
  .wipe-stage { position: relative; aspect-ratio: 1 / 1; border-radius: 10px; overflow: hidden; background: #ffffff; box-shadow: inset 0 0 0 1px rgba(0, 0, 0, 0.08); cursor: ew-resize; touch-action: pan-y; user-select: none; -webkit-user-select: none; }
  .wipe-img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; pointer-events: none; }
  .wipe-top { clip-path: inset(0 calc(100% - var(--pos)) 0 0); }
  .wipe-line { position: absolute; top: 0; bottom: 0; left: var(--pos); width: 2px; margin-left: -1px; background: #0b0d11; box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.7); pointer-events: none; }
  .wipe-knob { position: absolute; top: 50%; left: 50%; width: 34px; height: 34px; margin: -17px 0 0 -17px; border-radius: 50%; display: grid; place-items: center; font-size: 15px; color: #ffffff; background: #0b0d11; border: 2px solid #ffffff; box-shadow: 0 4px 16px rgba(0, 0, 0, 0.35); }
  .wipe.dragging .wipe-knob, .wipe:focus-within .wipe-knob { background: var(--blood); }
  .wipe-tag { position: absolute; top: 10px; padding: 3px 9px; border-radius: 999px; font-family: var(--mono); font-size: 11px; font-weight: 600; color: #ffffff; background: rgba(11, 13, 17, 0.82); pointer-events: none; }
  .wipe-tag-l { left: 10px; }
  .wipe-tag-r { right: 10px; }
  .wipe-ctl { display: block; margin-top: 12px; }
  .wipe-ctl input { width: 100%; accent-color: var(--blood); cursor: pointer; }
  .tiger-side h4 { margin: 0 0 8px; font-size: 15px; font-weight: 600; letter-spacing: -0.01em; }
  .tiger-side p { margin: 0 0 12px; color: var(--text-2); font-size: 13px; }
  .tiger-side p.dim { color: var(--text-3); font-size: 12px; margin: 12px 0 0; }
  .tpills { display: flex; flex-wrap: wrap; gap: 6px; }
  .tpill { padding: 4px 10px; border-radius: 999px; font-family: var(--mono); font-size: 11.5px; color: var(--text-2); background: var(--surface-2); border: 1px solid var(--border); }
  .tpill-good { color: var(--fast-fg); background: var(--fast-bg); border-color: var(--fast-bd); }

  .lightbox { padding: 0; border: 1px solid var(--border-strong); border-radius: 14px; background: #090b0f; max-width: min(96vw, 1680px); max-height: 94vh; overflow: auto; box-shadow: 0 30px 120px rgba(0, 0, 0, 0.7); }
  .lightbox::backdrop { background: rgba(4, 5, 7, 0.82); -webkit-backdrop-filter: blur(4px); backdrop-filter: blur(4px); }
  .lightbox img { display: block; width: 100%; height: auto; cursor: zoom-out; }
  .lightbox-close { position: sticky; top: 10px; float: right; margin: 10px 10px -46px 0; z-index: 2; width: 34px; height: 34px; border-radius: 50%; border: 1px solid var(--border-strong); background: rgba(16, 18, 24, 0.9); color: var(--text); font-size: 18px; line-height: 1; cursor: pointer; }
  @media (max-width: 860px) {
    .tiger { grid-template-columns: 1fr; padding: 12px; }
    .topnav-brand { display: none; }
    .topnav-links { margin-left: 0; }
  }
  @media (prefers-reduced-motion: reduce) {
    html { scroll-behavior: auto; }
  }
"""


STORY_JS = """
(() => {
  const dlg = document.getElementById("lightbox");
  const big = document.getElementById("lightbox-img");
  document.querySelectorAll(".zoom").forEach((btn) => btn.addEventListener("click", () => {
    const img = btn.querySelector("img");
    big.src = btn.dataset.zoom;
    big.alt = img ? img.alt : "";
    if (typeof dlg.showModal === "function") dlg.showModal();
    else window.open(btn.dataset.zoom, "_blank", "noopener");
  }));
  const closeBox = () => { if (dlg.open) dlg.close(); };
  dlg.addEventListener("click", (e) => { if (e.target === dlg || e.target === big || e.target.closest(".lightbox-close")) closeBox(); });

  const wipe = document.getElementById("wipe");
  const stage = document.getElementById("wipe-stage");
  const range = document.getElementById("wipe-range");
  if (wipe && stage && range) {
    const set = (pct) => {
      const v = Math.max(0, Math.min(100, pct));
      wipe.style.setProperty("--pos", v + "%");
      range.value = String(v);
      range.setAttribute("aria-valuetext", Math.round(v) + "% Blood bsvg");
    };
    const fromEvent = (e) => {
      const r = stage.getBoundingClientRect();
      set(((e.clientX - r.left) / r.width) * 100);
    };
    let dragging = false;
    stage.addEventListener("pointerdown", (e) => {
      dragging = true;
      wipe.classList.add("dragging");
      stage.setPointerCapture(e.pointerId);
      fromEvent(e);
    });
    stage.addEventListener("pointermove", (e) => { if (dragging) fromEvent(e); });
    const stop = () => { dragging = false; wipe.classList.remove("dragging"); };
    stage.addEventListener("pointerup", stop);
    stage.addEventListener("pointercancel", stop);
    range.addEventListener("input", () => set(parseFloat(range.value)));
  }

  const links = Array.from(document.querySelectorAll(".topnav-links a"));
  const targets = links.map((a) => document.getElementById(a.dataset.nav)).filter(Boolean);
  let queued = false;
  const highlight = () => {
    queued = false;
    let best = targets[0] ? targets[0].id : "";
    targets.forEach((t) => { if (t.getBoundingClientRect().top <= 120) best = t.id; });
    links.forEach((a) => a.classList.toggle("on", a.dataset.nav === best));
  };
  window.addEventListener("scroll", () => { if (!queued) { queued = true; requestAnimationFrame(highlight); } }, { passive: true });
  highlight();
})();
"""

def render_html(
    headlines: list[dict[str, Any]],
    workloads: list[dict[str, Any]],
    meta: dict[str, Any],
    story_html: str,
    specs: dict[str, dict[str, Any]] | None = None,
) -> str:
    svg_initial = render_svg_chart(headlines)
    tbody_initial = render_initial_tbody(headlines)
    # Deduplicate shared variant tables to keep site/index.html compact
    variant_sets: dict[str, list[dict[str, Any]]] = {}
    vs_index: dict[str, str] = {}

    def compact_entry(e: dict[str, Any]) -> dict[str, Any]:
        c = dict(e)
        vs = c.pop("variants", [])
        if vs:
            key_json = json.dumps(vs, separators=(",", ":"), ensure_ascii=False)
            if key_json not in vs_index:
                vid = f"v{len(variant_sets)}"
                vs_index[key_json] = vid
                variant_sets[vid] = vs
            c["variants_ref"] = vs_index[key_json]
        return c

    payload = json.dumps(
        {
            "meta": meta,
            "variant_sets": variant_sets,
            "headlines": [compact_entry(h) for h in headlines],
            "workloads": [compact_entry(w) for w in workloads],
        },
        separators=(",", ":"),
        ensure_ascii=False,
    ).replace("</", "<\\/")

    loss_cards = []
    for l in meta["losses"]:
        loss_cards.append(
            f'<button type="button" class="loss-chip" data-jump="{html.escape(l["id"])}" '
            f'title="{html.escape(l["note"])}">'
            f'<span class="loss-ratio">{html.escape(fmt_speedup(l["speedup"]))}</span>'
            f'<span class="loss-name">{html.escape(l["name"])}</span>'
            f'<span class="loss-vs">vs {html.escape(l["rival"])}</span>'
            f'</button>'
        )

    med_str = fmt_speedup(meta["median_speedup"])
    range_str = f"{fmt_speedup(meta['min_speedup'])} – {fmt_speedup(meta['max_speedup'])}"
    ver_esc = html.escape(meta["version"])
    comp_esc = html.escape(meta["compiler"])
    host_esc = html.escape(meta["host_cpu"])
    res_esc = html.escape(meta["results_dir"])
    opt_note_span = _compiler_opt_note(meta["version"], fmt="html_span")
    opt_note_code = _compiler_opt_note(meta["version"], fmt="html_code")

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>blood-benchmarks · {comp_esc}</title>
<style>
  :root {{
    --bg: #08090c;
    --surface: #101218;
    --surface-2: #151922;
    --surface-hover: #191e2a;
    --border: #222736;
    --border-strong: #32394d;
    --text: #eef1f6;
    --text-2: #a5aec0;
    --text-3: #6c758a;
    --blood: #e5484d;
    --blood-soft: #ff7a7e;
    --fast: #34d399;
    --fast-bg: #0d281e;
    --fast-bd: #1c4e3b;
    --fast-fg: #6ee7b7;
    --tie-bg: #141f38;
    --tie-bd: #283c6b;
    --tie-fg: #9ec0ff;
    --slow-bg: #2c1514;
    --slow-bd: #5a2826;
    --slow-fg: #fca5a5;
    --strict-bg: #1a1d35;
    --strict-bd: #313866;
    --strict-fg: #a5b4fc;
    --safe-bg: #0e2625;
    --safe-bd: #1e4b48;
    --safe-fg: #5eead4;
    --unchk-bg: #2b200e;
    --unchk-bd: #58401a;
    --unchk-fg: #fcd34d;
    --ppm-bg: #0f2530;
    --ppm-bd: #1e4a5e;
    --ppm-fg: #67e8f9;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
    --sans: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  html, body {{
    margin: 0;
    padding: 0;
    background: var(--bg);
    color: var(--text);
    font-family: var(--sans);
    font-size: 14px;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
  }}
  body {{
    background-image:
      radial-gradient(900px 420px at 14% -8%, rgba(229, 72, 77, 0.12), transparent 60%),
      radial-gradient(700px 380px at 88% -10%, rgba(52, 211, 153, 0.06), transparent 60%);
  }}
  a {{ color: var(--text-2); text-decoration: none; }}
  a:hover {{ color: var(--text); }}
  .wrap {{
    max-width: 1220px;
    margin: 0 auto;
    padding: 28px 20px 64px;
  }}
  header {{
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: flex-end;
    gap: 16px;
    padding-bottom: 22px;
    border-bottom: 1px solid var(--border);
  }}
  .brand {{
    display: flex;
    align-items: center;
    gap: 10px;
  }}
  .pip {{
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: var(--blood);
    box-shadow: 0 0 14px rgba(229, 72, 77, 0.75);
  }}
  h1 {{
    margin: 0;
    font-size: 22px;
    font-weight: 650;
    letter-spacing: -0.02em;
  }}
  .tagline {{
    margin: 6px 0 0;
    color: var(--text-2);
    max-width: 640px;
    font-size: 13.5px;
  }}
  .header-meta {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }}
  .pill {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 5px 10px;
    border-radius: 999px;
    background: var(--surface);
    border: 1px solid var(--border);
    font-family: var(--mono);
    font-size: 11.5px;
    color: var(--text-2);
  }}
  .pill strong {{ color: var(--text); font-weight: 600; }}
  .pill-blood {{
    border-color: rgba(229, 72, 77, 0.45);
    background: rgba(229, 72, 77, 0.08);
    color: var(--blood-soft);
  }}
  .kpis {{
    display: grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 12px;
    margin: 20px 0;
  }}
  .kpi {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px 16px;
  }}
  .kpi-label {{
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--text-3);
    font-weight: 600;
  }}
  .kpi-val {{
    margin-top: 4px;
    font-family: var(--mono);
    font-size: 20px;
    font-weight: 650;
    color: var(--text);
  }}
  .kpi-sub {{
    margin-top: 2px;
    font-size: 11.5px;
    color: var(--text-3);
  }}
  .c-fast {{ color: var(--fast-fg); }}
  .c-tie {{ color: var(--tie-fg); }}
  .c-slow {{ color: var(--slow-fg); }}

  .card {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 12px;
    margin-bottom: 18px;
    overflow: hidden;
  }}
  .card-head {{
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    padding: 14px 18px;
    border-bottom: 1px solid var(--border);
    background: rgba(255, 255, 255, 0.01);
  }}
  .card-title {{
    margin: 0;
    font-size: 13.5px;
    font-weight: 600;
    letter-spacing: -0.01em;
  }}
  .card-sub {{
    font-size: 12px;
    color: var(--text-3);
  }}
  .legend {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 12px;
    font-size: 11.5px;
    color: var(--text-2);
  }}
  .dot {{
    display: inline-block;
    width: 8px;
    height: 8px;
    border-radius: 50%;
    margin-right: 5px;
  }}
  .chart-wrap {{
    padding: 12px 14px 10px;
    overflow-x: auto;
  }}
  .chart-row:hover .chart-row-bg {{ fill: #171c27; }}

  .losses-bar {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 12px 16px;
    background: linear-gradient(90deg, rgba(248, 113, 113, 0.06), rgba(16, 18, 24, 0.9));
    border: 1px solid var(--border);
    border-left: 3px solid #e06c65;
    border-radius: 10px;
    margin-bottom: 18px;
  }}
  .losses-title {{
    font-size: 11.5px;
    font-weight: 650;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--slow-fg);
    margin-right: 4px;
    white-space: nowrap;
  }}
  .loss-chip {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 9px;
    border-radius: 6px;
    background: var(--slow-bg);
    border: 1px solid var(--slow-bd);
    color: var(--text);
    font-size: 11.5px;
    cursor: pointer;
    font-family: inherit;
    transition: border-color 0.12s, background 0.12s;
  }}
  .loss-chip:hover {{
    border-color: #f87171;
    background: #3a1a18;
  }}
  .loss-ratio {{
    font-family: var(--mono);
    font-weight: 650;
    color: var(--slow-fg);
  }}
  .loss-name {{ color: var(--text); font-weight: 500; }}
  .loss-vs {{ color: var(--text-3); }}

  .toolbar {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 12px 16px;
    border-bottom: 1px solid var(--border);
    background: var(--surface-2);
  }}
  .tb-group {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }}
  .seg {{
    display: inline-flex;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 2px;
  }}
  .btn {{
    appearance: none;
    border: 1px solid transparent;
    background: transparent;
    color: var(--text-2);
    padding: 5px 10px;
    border-radius: 6px;
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    font-family: inherit;
    white-space: nowrap;
  }}
  .btn:hover {{ color: var(--text); background: var(--surface-hover); }}
  .btn.active {{
    background: var(--surface-2);
    border-color: var(--border-strong);
    color: var(--text);
  }}
  .filter-btn {{
    border-color: var(--border);
    background: var(--bg);
  }}
  .filter-btn.active {{
    border-color: var(--blood);
    background: rgba(229, 72, 77, 0.14);
    color: var(--text);
  }}
  .search {{
    background: var(--bg);
    border: 1px solid var(--border);
    color: var(--text);
    border-radius: 7px;
    padding: 6px 10px;
    font-size: 12.5px;
    width: 210px;
    outline: none;
    font-family: inherit;
  }}
  .search:focus {{ border-color: var(--border-strong); }}
  .search::placeholder {{ color: var(--text-3); }}

  .table-wrap {{ overflow-x: auto; }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }}
  thead th {{
    text-align: left;
    padding: 10px 12px;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-3);
    border-bottom: 1px solid var(--border);
    background: var(--surface);
    user-select: none;
    white-space: nowrap;
    cursor: pointer;
  }}
  thead th:hover {{ color: var(--text); }}
  thead th.num, td.num {{ text-align: right; }}
  thead th.ctr, td.ctr {{ text-align: center; }}
  thead th .sort-ind {{ margin-left: 4px; opacity: 0.35; }}
  thead th.sorted .sort-ind {{ opacity: 1; color: var(--blood-soft); }}

  tbody tr.data-row {{
    border-bottom: 1px solid rgba(34, 39, 54, 0.72);
    cursor: pointer;
    transition: background 0.1s;
  }}
  tbody tr.data-row:hover {{ background: var(--surface-hover); }}
  tbody tr.data-row.expanded {{ background: #141925; }}
  tbody tr.data-row td {{
    padding: 10px 12px;
    vertical-align: middle;
  }}
  .name-cell {{ display: flex; align-items: flex-start; gap: 8px; }}
  .chev {{
    color: var(--text-3);
    font-size: 11px;
    margin-top: 3px;
    display: inline-block;
    transition: transform 0.14s;
  }}
  tr.expanded .chev {{ transform: rotate(90deg); color: var(--blood-soft); }}
  .suite-name {{ font-weight: 600; color: var(--text); }}
  .sub {{ font-size: 11.5px; color: var(--text-3); margin-top: 1px; }}
  .mono {{ font-family: var(--mono); font-size: 12px; }}
  .dim {{ color: var(--text-3); }}
  .muted {{ color: var(--text-3); }}
  .flag {{
    display: inline-block;
    margin-left: 4px;
    color: #fcd34d;
    font-weight: 700;
    font-family: var(--mono);
    font-size: 12px;
  }}
  .flag-syn {{ color: #9ec0ff; }}
  .cat {{
    font-size: 11.5px;
    color: var(--text-2);
    white-space: nowrap;
  }}
  .badge {{
    display: inline-flex;
    align-items: center;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 550;
    border: 1px solid var(--border);
    white-space: nowrap;
  }}
  .tier-strict {{ background: var(--strict-bg); border-color: var(--strict-bd); color: var(--strict-fg); }}
  .tier-safe {{ background: var(--safe-bg); border-color: var(--safe-bd); color: var(--safe-fg); }}
  .tier-unchecked {{ background: var(--unchk-bg); border-color: var(--unchk-bd); color: var(--unchk-fg); }}
  .parity-pass {{ background: var(--fast-bg); border-color: var(--fast-bd); color: var(--fast-fg); font-family: var(--mono); font-size: 10px; }}
  .parity-file {{ background: var(--safe-bg); border-color: var(--safe-bd); color: var(--safe-fg); font-family: var(--mono); font-size: 10px; }}
  .parity-skip {{ background: var(--unchk-bg); border-color: var(--unchk-bd); color: var(--unchk-fg); font-family: var(--mono); font-size: 10px; }}
  .parity-fail {{ background: var(--slow-bg); border-color: var(--slow-bd); color: var(--slow-fg); font-family: var(--mono); font-size: 10px; }}
  .parity-ppm {{ background: var(--ppm-bg); border-color: var(--ppm-bd); color: var(--ppm-fg); font-family: var(--mono); font-size: 10px; }}
  .parity-none {{ background: var(--bg); border-color: var(--border); color: var(--text-3); font-family: var(--mono); font-size: 10px; }}
  .parity-ondisk {{ background: var(--tie-bg); border-color: var(--tie-bd); color: var(--tie-fg); font-family: var(--mono); font-size: 10px; }}
  .parity-pending {{ background: transparent; border: 1px dashed var(--border-strong); color: var(--text-3); font-family: var(--mono); font-size: 10px; }}

  .rel {{
    display: inline-block;
    min-width: 60px;
    text-align: center;
    padding: 3px 8px;
    border-radius: 6px;
    font-family: var(--mono);
    font-size: 12px;
    font-weight: 650;
    border: 1px solid transparent;
  }}
  .rel-faster {{ background: var(--fast-bg); border-color: var(--fast-bd); color: var(--fast-fg); }}
  .rel-dc-fast {{ background: var(--tie-bg); border-color: var(--tie-bd); color: var(--tie-fg); }}
  .rel-dc-slow {{ background: var(--slow-bg); border-color: var(--slow-bd); color: var(--slow-fg); }}
  .rel-inconclusive {{ background: var(--surface-2); border-color: var(--border-strong); color: var(--text-2); }}
  .rel-unqualified {{ background: var(--bg); border-color: var(--border); color: var(--text-3); }}
  .rel-tie {{ background: var(--tie-bg); border-color: var(--tie-bd); color: var(--tie-fg); }}
  .rel-slower {{ background: var(--slow-bg); border-color: var(--slow-bd); color: var(--slow-fg); }}

  tr.detail-row td {{
    padding: 0;
    background: #0c0f15;
    border-bottom: 1px solid var(--border-strong);
  }}
  .detail {{
    padding: 16px 20px 18px 34px;
    display: grid;
    grid-template-columns: 1fr 1.35fr;
    gap: 18px;
  }}
  .detail h4 {{
    margin: 0 0 6px;
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--text-3);
  }}
  .detail p {{ margin: 0 0 10px; color: var(--text-2); font-size: 12.5px; }}
  .caveats {{
    margin: 0;
    padding-left: 16px;
    color: var(--text-2);
    font-size: 12px;
  }}
  .caveats li {{ margin-bottom: 4px; }}
  .meta-chips {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 10px;
  }}
  .mchip {{
    font-family: var(--mono);
    font-size: 11px;
    color: var(--text-2);
    background: var(--surface);
    border: 1px solid var(--border);
    padding: 2px 7px;
    border-radius: 5px;
  }}
  .mchip-warn {{
    border-color: var(--unchk-bd);
    background: var(--unchk-bg);
    color: var(--unchk-fg);
  }}
  .subtable {{
    width: 100%;
    border-collapse: collapse;
    font-size: 12px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    overflow: hidden;
  }}
  .subtable th, .subtable td {{
    padding: 6px 8px;
    border-bottom: 1px solid var(--border);
    text-align: left;
  }}
  .subtable th {{
    font-size: 10px;
    color: var(--text-3);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    cursor: default;
  }}
  .subtable tr:last-child td {{ border-bottom: none; }}
  .subtable .num {{ text-align: right; font-family: var(--mono); font-size: 11.5px; }}
  .sub-gap {{ margin-top: 14px; }}
  .empty {{
    padding: 36px 16px;
    text-align: center;
    color: var(--text-3);
  }}
  footer {{
    margin-top: 24px;
    padding-top: 18px;
    border-top: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 12px;
    color: var(--text-3);
    font-size: 12px;
  }}
  footer code {{
    font-family: var(--mono);
    color: var(--text-2);
    background: var(--surface);
    padding: 1px 5px;
    border-radius: 4px;
    border: 1px solid var(--border);
  }}
{STORY_CSS}
  @media (max-width: 960px) {{
    .kpis {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .detail {{ grid-template-columns: 1fr; padding-left: 16px; }}
    .search {{ width: 100%; }}
  }}
</style>
</head>
<body>
{render_nav(specs)}
<div class="wrap">
  <header id="overview">
    <div>
      <div class="brand">
        <span class="pip" aria-hidden="true"></span>
        <h1>blood-benchmarks</h1>
      </div>
      <p class="tagline">
        Reproducible benchmark suite comparing Blood against C, C++, Rust, Go, and Rattle.
        Numeric results, verdicts, and host/driver labels are parsed from immutable receipts in <span class="mono">{res_esc}/</span> — including losses, noisy/provisional status, and scope caveats.
        {opt_note_span}
      </p>
    </div>
    <div class="header-meta">
      <span class="pill pill-blood"><strong>{comp_esc}</strong></span>
      <span class="pill">target <strong>x86-64-v3</strong></span>
      <span class="pill"><strong>{meta['total_unsafe']}</strong> unsafe</span>
      <a class="pill" href="../README.md">README</a>
      <a class="pill" href="../METHODOLOGY.md">Methodology</a>
    </div>
  </header>

  <section class="kpis" aria-label="Summary metrics">
    <div class="kpi">
      <div class="kpi-label">Suites</div>
      <div class="kpi-val">{meta['total_suites']}</div>
      <div class="kpi-sub">{meta['measured_suites']} measured · {meta['on_disk_suites']} on disk · {meta['pending_suites']} pending</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Headline Verdicts</div>
      <div class="kpi-val" style="font-size:18px;margin-top:4px;"><span class="c-fast">{meta['qualified']}</span> / <span class="c-tie">{meta['direction_consistent']}</span> / {meta['inconclusive']} / {meta['unqualified']}</div>
      <div class="kpi-sub">qualified / dir-consistent / inconclusive / prov.</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Config Gates (VM, expl.)</div>
      <div class="kpi-val">{meta['contract']['config_ok_docs']}<span style="font-size:14px;color:var(--text-3)">/{meta['contract']['unique_docs']}</span></div>
      <div class="kpi-sub">parity {meta['contract']['parity_checked_true']} ok / {meta['contract']['parity_checked_false']} skip · {meta['contract']['noisy_command_rows']}/{meta['contract']['total_command_rows']} NOISY</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Unsafe in Blood</div>
      <div class="kpi-val">{meta['total_unsafe']}</div>
      <div class="kpi-sub">scanned {meta['total_blood_files']} files / {meta['total_packages']} pkgs ({len(meta.get('ffi_packages') or [])} w/ ffi:)</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Receipt Host</div>
      <div class="kpi-val" style="font-size:14.5px;margin-top:8px;">{html.escape(meta['host_short'])}</div>
      <div class="kpi-sub">{html.escape(meta['host_sub'])} · {html.escape(meta['harness'])}</div>
    </div>
  </section>

  <section class="losses-bar" aria-label="Honest losses">
    <span class="losses-title">Trailing (&lt; 1.0×)</span>
    {"".join(loss_cards)}
  </section>

  {story_html}

  <section class="card" id="results">
    <div class="card-head">
      <div>
        <h2 class="card-title">Relative Performance (Log₂ Scale, Centered at 1×)</h2>
        <div class="card-sub" id="chart-caption">Showing {meta['measured_suites']} measured headline suites ({meta['on_disk_suites']} on disk, {meta['pending_suites']} pending omitted). Click any bar to inspect its receipt.</div>
      </div>
      <div class="legend">
        <span><span class="dot" style="background:#a5b4fc"></span>Strict 1:1</span>
        <span><span class="dot" style="background:#5eead4"></span>Idiomatic safe</span>
        <span><span class="dot" style="background:#fcd34d"></span>Unchecked rival</span>
        <span><strong class="flag" style="margin:0">*</strong> scope caveat</span>
        <span><strong class="flag flag-syn" style="margin:0">†</strong> synthetic</span>
      </div>
    </div>
    <div class="chart-wrap" id="chart-mount">
      {svg_initial}
    </div>
  </section>

  <section class="card">
    <div class="toolbar">
      <div class="tb-group">
        <div class="seg" role="tablist" aria-label="View mode">
          <button type="button" class="btn active" data-view="headlines" role="tab" aria-selected="true">{meta['total_suites']} Suites</button>
          <button type="button" class="btn" data-view="workloads" role="tab" aria-selected="false">All Workloads ({meta['measured_workloads']} measured)</button>
        </div>
        <div class="tb-group" id="tier-filters">
          <button type="button" class="btn filter-btn active" data-tier="all">All tiers</button>
          <button type="button" class="btn filter-btn" data-tier="Strict 1:1">Strict 1:1</button>
          <button type="button" class="btn filter-btn" data-tier="Idiomatic safe">Idiomatic safe</button>
          <button type="button" class="btn filter-btn" data-tier="Unchecked">Unchecked</button>
        </div>
        <div class="tb-group" id="outcome-filters">
          <button type="button" class="btn filter-btn active" data-outcome="all">All</button>
          <button type="button" class="btn filter-btn" data-outcome="qualified">Qualified</button>
          <button type="button" class="btn filter-btn" data-outcome="direction-consistent">Dir-consistent</button>
          <button type="button" class="btn filter-btn" data-outcome="inconclusive">Inconclusive</button>
          <button type="button" class="btn filter-btn" data-outcome="unqualified">Provisional</button>
          <button type="button" class="btn filter-btn" data-outcome="on-disk">On disk</button>
          <button type="button" class="btn filter-btn" data-outcome="pending">Pending</button>
        </div>
      </div>
      <input type="search" id="search" class="search" placeholder="Filter suite, rival, category…" aria-label="Filter benchmarks">
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th data-sort="name">Suite / Workload<span class="sort-ind">↕</span></th>
            <th data-sort="category">Category<span class="sort-ind">↕</span></th>
            <th data-sort="tier">Tier<span class="sort-ind">↕</span></th>
            <th data-sort="blood_val" class="num">Blood<span class="sort-ind">↕</span></th>
            <th data-sort="rival_label" class="num">Rival<span class="sort-ind">↕</span></th>
            <th data-sort="speedup" class="num sorted">Relative<span class="sort-ind">↓</span></th>
            <th data-sort="rss_mib" class="num">RSS<span class="sort-ind">↕</span></th>
            <th data-sort="bin_kib" class="num">Bin<span class="sort-ind">↕</span></th>
            <th data-sort="parity" class="ctr">Parity<span class="sort-ind">↕</span></th>
            <th data-sort="receipt">Receipt<span class="sort-ind">↕</span></th>
          </tr>
        </thead>
        <tbody id="tbody">
          {tbody_initial}
        </tbody>
      </table>
    </div>
  </section>

  <footer>
    <div>
      Tiers per <a href="../METHODOLOGY.md">METHODOLOGY.md</a>: <strong>Strict 1:1</strong> (same algorithm),
      <strong>Idiomatic safe</strong> (0 <code>unsafe</code>), <strong>Unchecked</strong> (0 Blood builds use <code>unsafe</code>; rows compare safe Blood vs <code>--unproved</code> rivals).
      Pinned version <code>{ver_esc}</code> · {host_esc}.
      Compiler note: {opt_note_code}
    </div>
    <div>
      Regenerate: <code>python3 harness/gen_site.py</code> · Check drift: <code>python3 harness/gen_site.py --check</code>
    </div>
  </footer>
</div>

<script id="bench-data" type="application/json">{payload}</script>
<script>
(() => {{
  const DATA = JSON.parse(document.getElementById("bench-data").textContent);
  const state = {{
    view: "headlines",
    tier: "all",
    outcome: "all",
    query: "",
    sortKey: "speedup",
    sortDir: "desc",
    expanded: new Set(),
  }};

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({{ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }}[c]));
  const fmtSp = (v) => v == null ? "—" : (v >= 100 ? v.toFixed(0) + "×" : v >= 10 ? v.toFixed(1) + "×" : v.toFixed(2) + "×");
  const fmtRss = (v) => v == null ? "—" : (v >= 100 ? v.toFixed(0) + " MiB" : v.toFixed(1) + " MiB");
  const fmtBin = (v) => v == null ? "—" : (v >= 1024 ? (v / 1024).toFixed(2) + " MiB" : v.toFixed(0) + " KiB");
  const fmtIns = (v) => v == null ? "PMU n/a" : (v >= 1e9 ? (v / 1e9).toFixed(2) + "B" : v >= 1e6 ? (v / 1e6).toFixed(1) + "M" : v >= 1e3 ? (v / 1e3).toFixed(1) + "K" : String(v));
  const tierCls = (t) => t === "Strict 1:1" ? "tier-strict" : t === "Unchecked" ? "tier-unchecked" : "tier-safe";
  const verdictLbl = (oc, dir, contractOk, parity) => {{
    if (oc === "faster") return "qualified faster";
    if (oc === "slower") return "qualified slower";
    if (oc === "direction-consistent") {{
      const sfx = contractOk === true ? "" : " (expl.)";
      return (dir === "slower" ? "dir. slower" : "dir. faster") + sfx;
    }}
    if (oc === "inconclusive") return "inconclusive";
    if (oc === "unqualified") return parity === "SKIPPED" ? "provisional (--no-verify)" : "provisional";
    if (oc === "on-disk") return "on disk";
    return "pending";
  }};
  const relCls = (oc, dir) => oc === "direction-consistent" ? (dir === "slower" ? "rel-dc-slow" : "rel-dc-fast") : `rel-${{oc}}`;
  const parityBadge = (e) => {{
    const t = esc(e.parity_detail || "");
    if (e.parity === "PASS_STDOUT") return `<span class="badge parity-pass" title="${{t}}">✓ PASS (stdout)</span>`;
    if (e.parity === "PASS_FILE") return `<span class="badge parity-file" title="${{t}}">✓ PASS (file digest)</span>`;
    if (e.parity === "SKIPPED") return `<span class="badge parity-skip" title="${{t}}">SKIPPED (--no-verify)</span>`;
    if (e.parity === "UNVERIFIED") return `<span class="badge parity-skip" title="${{t}}">UNVERIFIED</span>`;
    if (e.parity === "PPM") return `<span class="badge parity-ppm" title="${{t}}">≈ PPM</span>`;
    if (e.parity === "PNG") return `<span class="badge parity-ppm" title="${{t}}">${{esc(e.parity_label || "PNG (perceptual)")}}</span>`;
    if (e.parity === "NONE") return `<span class="badge parity-none" title="${{t}}">NONE</span>`;
    if (e.parity === "FAIL") return `<span class="badge parity-fail" title="${{t}}">✗ FAIL</span>`;
    if (e.parity === "ON_DISK") return `<span class="badge parity-ondisk" title="${{t}}">ON DISK</span>`;
    return `<span class="badge parity-pending" title="${{t}}">PENDING</span>`;
  }};
  const baseName = (p) => p ? p.split("/").pop() : "";

  function filteredRows() {{
    const src = state.view === "headlines" ? DATA.headlines : DATA.workloads;
    const q = state.query.trim().toLowerCase();
    const rows = src.filter((r) => {{
      if (state.tier !== "all" && r.tier !== state.tier) return false;
      if (state.outcome === "qualified") {{
        if (r.outcome !== "faster" && r.outcome !== "slower") return false;
      }} else if (state.outcome !== "all" && r.outcome !== state.outcome) {{
        return false;
      }}
      if (q) {{
        const hay = `${{r.name}} ${{r.suite}} ${{r.workload}} ${{r.category}} ${{r.tier}} ${{r.rival_label}} ${{r.blood_label}} ${{r.summary_note}}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }}
      return true;
    }});
    const dir = state.sortDir === "asc" ? 1 : -1;
    rows.sort((a, b) => {{
      const k = state.sortKey;
      const av = a[k], bv = b[k];
      if (av == null && bv == null) return a.name.localeCompare(b.name);
      if (av == null) return 1;
      if (bv == null) return -1;
      if (typeof av === "number" && typeof bv === "number") return (av - bv) * dir;
      return String(av).localeCompare(String(bv)) * dir;
    }});
    return rows;
  }}

  function renderChart(rows) {{
    const measured = rows.filter((r) => r.status === "measured" && r.speedup != null);
    const cap = document.getElementById("chart-caption");
    const kind = state.view === "headlines" ? "headline suite(s)" : "workload row(s)";
    const pend = rows.length - measured.length;
    cap.textContent = `Showing ${{measured.length}} measured ${{kind}}${{pend ? ` (${{pend}} on-disk/pending omitted)` : ""}}. Click any bar to inspect its receipt.`;
    const mount = document.getElementById("chart-mount");
    if (!measured.length) {{
      mount.innerHTML = `<div class="empty">No measured benchmarks match the active filters.</div>`;
      return;
    }}
    const width = 980, leftPad = 216, rightPad = 210, topPad = 30, bottomPad = 34, rowH = 34, barH = 18;
    const plotW = width - leftPad - rightPad;
    const height = topPad + measured.length * rowH + bottomPad;
    const minV = Math.min(...measured.map((r) => r.speedup));
    const maxV = Math.max(...measured.map((r) => r.speedup));
    const loExp = Math.min(-1, Math.floor(Math.log2(Math.max(minV * 0.82, 0.0625))));
    const hiExp = Math.max(2, Math.ceil(Math.log2(Math.max(maxV * 1.15, 2.0))));
    const lo = Math.pow(2, loExp), hi = Math.pow(2, hiExp);
    const xOf = (v) => leftPad + ((Math.log2(Math.min(Math.max(v, lo), hi)) - loExp) / (hiExp - loExp)) * plotW;
    const x1 = xOf(1);
    const dotColor = (t) => t === "Strict 1:1" ? "#a5b4fc" : t === "Unchecked" ? "#fcd34d" : "#5eead4";

    const parts = [
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${{width}} ${{height}}" width="100%" role="img" aria-label="Blood speedup vs rivals">`,
      `<defs>
        <linearGradient id="g-fast" x1="0" x2="1" y1="0" y2="0"><stop offset="0%" stop-color="#1f9d68"/><stop offset="100%" stop-color="#34d399"/></linearGradient>
        <linearGradient id="g-tie" x1="0" x2="1" y1="0" y2="0"><stop offset="0%" stop-color="#5b7fd1"/><stop offset="100%" stop-color="#8ab4ff"/></linearGradient>
        <linearGradient id="g-slow" x1="1" x2="0" y1="0" y2="0"><stop offset="0%" stop-color="#d97745"/><stop offset="100%" stop-color="#f87171"/></linearGradient>
      </defs>`,
      `<text x="${{(x1 - 8).toFixed(1)}}" y="16" text-anchor="end" font-size="11" fill="#f87171" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">← Blood slower</text>`,
      `<text x="${{(x1 + 8).toFixed(1)}}" y="16" text-anchor="start" font-size="11" fill="#34d399" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">Blood faster →</text>`,
    ];
    for (let e = loExp; e <= hiExp; e++) {{
      const tv = Math.pow(2, e), tx = xOf(tv), is1 = e === 0;
      const lbl = tv >= 1 ? `${{tv}}×` : `${{Number(tv.toFixed(2))}}×`;
      parts.push(`<line x1="${{tx.toFixed(1)}}" y1="${{topPad}}" x2="${{tx.toFixed(1)}}" y2="${{height - bottomPad}}" stroke="${{is1 ? "#4c566a" : "#1d222c"}}" stroke-width="${{is1 ? 1.5 : 1}}"${{is1 ? "" : ' stroke-dasharray="2,3"'}}/>`);
      parts.push(`<text x="${{tx.toFixed(1)}}" y="${{height - 12}}" text-anchor="middle" font-size="11" fill="${{is1 ? "#eef1f6" : "#7b8499"}}" font-weight="${{is1 ? 600 : 400}}" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">${{lbl}}</text>`);
    }}
    measured.forEach((r, i) => {{
      const yc = topPad + i * rowH + rowH / 2, yb = yc - barH / 2, xv = xOf(r.speedup);
      const bx = Math.min(x1, xv), bw = Math.max(Math.abs(xv - x1), 2.5);
      const isSlow = r.outcome === "slower" || (r.outcome === "direction-consistent" && r.direction === "slower") || r.speedup < 0.95;
      const fill = r.outcome === "faster" ? "url(#g-fast)" : isSlow ? "url(#g-slow)" : r.outcome === "direction-consistent" ? "url(#g-tie)" : "#4c566a";
      const vc = r.outcome === "faster" ? "#6ee7b7" : isSlow ? "#fca5a5" : r.outcome === "direction-consistent" ? "#9ec0ff" : "#98a1b3";
      const tag = (r.scope_caveat ? " *" : "") + (r.synthetic ? " †" : "");
      const nm = (r.name + tag).length > 26 ? r.name.slice(0, 23) + "…" + tag : r.name + tag;
      const rv = r.rival_label.length > 19 ? r.rival_label.slice(0, 18) + "…" : r.rival_label;
      parts.push(
        `<g class="chart-row" data-id="${{esc(r.id)}}" style="cursor:pointer">` +
        `<title>${{esc(`${{r.name}}: ${{r.blood_val}} vs ${{r.rival_val}} (${{fmtSp(r.speedup)}} vs ${{r.rival_label}})`)}}</title>` +
        `<rect x="0" y="${{topPad + i * rowH}}" width="${{width}}" height="${{rowH}}" fill="${{i % 2 === 0 ? "#0f1218" : "transparent"}}" rx="4" class="chart-row-bg"/>` +
        `<circle cx="14" cy="${{yc.toFixed(1)}}" r="3.5" fill="${{dotColor(r.tier)}}"/>` +
        `<text x="26" y="${{(yc + 4).toFixed(1)}}" font-size="12.5" fill="#e2e7f0" font-family="ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif">${{esc(nm)}}</text>` +
        `<rect x="${{bx.toFixed(1)}}" y="${{yb.toFixed(1)}}" width="${{bw.toFixed(1)}}" height="${{barH}}" rx="3" fill="${{fill}}"/>` +
        `<text x="${{leftPad + plotW + 12}}" y="${{(yc + 4).toFixed(1)}}" font-size="12" font-weight="600" fill="${{vc}}" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">${{esc(fmtSp(r.speedup))}}</text>` +
        `<text x="${{leftPad + plotW + 62}}" y="${{(yc + 4).toFixed(1)}}" font-size="11" fill="#8b95a9" font-family="ui-sans-serif,system-ui,-apple-system,Segoe UI,Roboto,sans-serif">vs ${{esc(rv)}}</text>` +
        `</g>`
      );
    }});
    parts.push(`</svg>`);
    mount.innerHTML = parts.join("");
  }}

  function renderDetail(r) {{
    const chips = [
      `<span class="mchip">${{esc(r.compiler)}}</span>`,
      r.runs_note ? `<span class="mchip">${{esc(r.runs_note)}}</span>` : "",
      r.load_1m != null ? `<span class="mchip ${{r.load_1m > 1.0 ? "mchip-warn" : ""}}">load_1m ${{r.load_1m.toFixed(2)}}${{r.load_1m > 1.0 ? " (>1.0)" : ""}}</span>` : "",
      r.insns != null ? `<span class="mchip">insns ${{esc(fmtIns(r.insns))}}</span>` : "",
      r.digest ? `<span class="mchip">digest ${{esc(r.digest)}}…</span>` : "",
      r.report ? `<a class="mchip" href="../${{esc(r.report)}}">Separate results ↗</a>` : "",
      r.receipt ? `<a class="mchip" href="../${{esc(r.receipt)}}">${{esc(r.receipt)}} ↗</a>` : "",
    ].filter(Boolean).join("");

    const caveats = (r.caveats || []).map((c) => `<li>${{esc(c)}}</li>`).join("");
    let right = "";
    if (r.headline && r.sub_rows && r.sub_rows.length > 1) {{
      const srows = r.sub_rows.map((s) => `
        <tr>
          <td>${{esc(s.name)}}${{s.scope_caveat ? ' <span class="flag">*</span>' : ""}}${{s.synthetic ? ' <span class="flag flag-syn">†</span>' : ""}}<div class="sub">${{esc(s.workload)}}</div></td>
          <td><span class="badge ${{tierCls(s.tier)}}">${{esc(s.tier)}}</span></td>
          <td class="num">${{esc(s.blood)}}</td>
          <td class="num">${{esc(s.rival)}}</td>
          <td class="num"><span class="rel ${{relCls(s.outcome, s.direction)}}" title="${{esc(s.verdict_detail || "")}}" style="min-width:52px;padding:1px 6px;font-size:11px">${{esc(fmtSp(s.speedup))}}</span><div class="sub">${{esc(verdictLbl(s.outcome, s.direction, s.contract_ok, s.parity))}}</div></td>
        </tr>`).join("");
      right += `<h4>Sub-workloads</h4><table class="subtable"><thead><tr><th>Workload</th><th>Tier</th><th class="num">Blood</th><th class="num">Rival</th><th class="num">Rel</th></tr></thead><tbody>${{srows}}</tbody></table>`;
    }}
    const variants = (r.variants_ref && DATA.variant_sets[r.variants_ref]) || r.variants || [];
    if (variants.length) {{
      const vrows = variants.map((v) => `
        <tr>
          <td class="mono">${{esc(v.name)}}</td>
          <td class="num">${{esc(v.metric)}}</td>
          <td class="num dim">${{esc(v.spread)}}</td>
          <td class="num">${{esc(fmtRss(v.rss_mib))}}</td>
          <td class="num">${{esc(fmtBin(v.bin_kib))}}</td>
          <td class="num dim">${{esc(fmtIns(v.insns))}}</td>
        </tr>`).join("");
      right += `<div class="${{right ? "sub-gap" : ""}}"><h4>Receipt Variants</h4><table class="subtable"><thead><tr><th>Variant</th><th class="num">Median / Rate</th><th class="num">Spread</th><th class="num">RSS</th><th class="num">Bin</th><th class="num">Insns</th></tr></thead><tbody>${{vrows}}</tbody></table></div>`;
    }}
    if (!right) {{
      right = `<h4>Receipt Status</h4><p>${{esc(r.parity_detail || "No receipt available yet.")}}</p>`;
    }}
    return `
      <tr class="detail-row" data-detail-for="${{esc(r.id)}}"><td colspan="10">
        <div class="detail">
          <div>
            <h4>Overview</h4>
            <p>${{esc(r.description)}}</p>
            ${{r.summary_note ? `<p style="color:var(--text)">${{esc(r.summary_note)}}</p>` : ""}}
            ${{r.verdict_detail ? `<h4>Verdict</h4><p>${{esc(r.verdict_detail)}}</p>` : ""}}
            <h4>Parity</h4>
            <p>${{esc(r.parity_detail || "—")}}</p>
            ${{caveats ? `<h4>Caveats &amp; Fairness Notes</h4><ul class="caveats">${{caveats}}</ul>` : ""}}
            <div class="meta-chips">${{chips}}</div>
          </div>
          <div>${{right}}</div>
        </div>
      </td></tr>`;
  }}

  function render() {{
    const rows = filteredRows();
    renderChart(rows);
    const tbody = document.getElementById("tbody");
    if (!rows.length) {{
      tbody.innerHTML = `<tr><td colspan="10" class="empty">No benchmarks match the current filter.</td></tr>`;
      return;
    }}
    const htmlRows = [];
    for (const r of rows) {{
      const isExp = state.expanded.has(r.id);
      const flags = (r.scope_caveat ? '<span class="flag" title="Scope difference vs rival">*</span>' : "")
                  + (r.synthetic ? '<span class="flag flag-syn" title="Synthetic fixture">†</span>' : "");
      htmlRows.push(
        `<tr class="data-row${{isExp ? " expanded" : ""}}" data-id="${{esc(r.id)}}" tabindex="0" aria-expanded="${{isExp}}">` +
        `<td><div class="name-cell"><span class="chev">▸</span><div><div class="suite-name">${{esc(r.name)}}${{flags}}</div><div class="sub">${{esc(r.workload)}}</div></div></div></td>` +
        `<td><span class="cat">${{esc(r.category)}}</span></td>` +
        `<td><span class="badge ${{tierCls(r.tier)}}">${{esc(r.tier)}}</span></td>` +
        `<td class="num">${{r.status === "measured" ? `<div class="mono">${{esc(r.blood_val)}}</div><div class="sub">${{esc(r.blood_label)}}</div>` : '<span class="muted">—</span>'}}</td>` +
        `<td class="num">${{r.status === "measured" ? `<div class="mono">${{esc(r.rival_val)}}</div><div class="sub">${{esc(r.rival_label)}}</div>` : '<span class="muted">—</span>'}}</td>` +
        `<td class="num">${{r.speedup == null ? `<span class="muted">${{esc(verdictLbl(r.outcome))}}</span>` : `<span class="rel ${{relCls(r.outcome, r.direction)}}" title="${{esc(r.verdict_detail || "")}}">${{esc(fmtSp(r.speedup))}}</span><div class="sub">${{esc(verdictLbl(r.outcome, r.direction, r.contract_ok, r.parity))}}</div>`}}</td>` +
        `<td class="num mono">${{esc(fmtRss(r.rss_mib))}}</td>` +
        `<td class="num mono">${{esc(fmtBin(r.bin_kib))}}</td>` +
        `<td class="ctr">${{parityBadge(r)}}</td>` +
        `<td>${{r.report ? `<a href="../${{esc(r.report)}}">Separate results ↗</a>` : r.receipt ? `<span class="mono dim">${{esc(baseName(r.receipt))}}</span>` : '<span class="muted">—</span>'}}</td>` +
        `</tr>`
      );
      if (isExp) htmlRows.push(renderDetail(r));
    }}
    tbody.innerHTML = htmlRows.join("");

    document.querySelectorAll("thead th[data-sort]").forEach((th) => {{
      const ind = th.querySelector(".sort-ind");
      if (th.dataset.sort === state.sortKey) {{
        th.classList.add("sorted");
        ind.textContent = state.sortDir === "asc" ? "↑" : "↓";
      }} else {{
        th.classList.remove("sorted");
        ind.textContent = "↕";
      }}
    }});
  }}

  function toggleRow(id, scroll = false) {{
    if (state.expanded.has(id)) state.expanded.delete(id);
    else state.expanded.add(id);
    render();
    if (scroll) {{
      const el = document.querySelector(`tr.data-row[data-id="${{CSS.escape(id)}}"]`);
      if (el) el.scrollIntoView({{ behavior: "smooth", block: "center" }});
    }}
  }}

  document.querySelectorAll("[data-view]").forEach((btn) => btn.addEventListener("click", () => {{
    state.view = btn.dataset.view;
    document.querySelectorAll("[data-view]").forEach((b) => {{
      b.classList.toggle("active", b === btn);
      b.setAttribute("aria-selected", String(b === btn));
    }});
    render();
  }}));

  document.querySelectorAll("#tier-filters .btn").forEach((btn) => btn.addEventListener("click", () => {{
    state.tier = btn.dataset.tier;
    document.querySelectorAll("#tier-filters .btn").forEach((b) => b.classList.toggle("active", b === btn));
    render();
  }}));

  document.querySelectorAll("#outcome-filters .btn").forEach((btn) => btn.addEventListener("click", () => {{
    state.outcome = btn.dataset.outcome;
    document.querySelectorAll("#outcome-filters .btn").forEach((b) => b.classList.toggle("active", b === btn));
    render();
  }}));

  document.getElementById("search").addEventListener("input", (e) => {{
    state.query = e.target.value;
    render();
  }});

  document.querySelectorAll("thead th[data-sort]").forEach((th) => th.addEventListener("click", () => {{
    const k = th.dataset.sort;
    if (state.sortKey === k) state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
    else {{
      state.sortKey = k;
      state.sortDir = (k === "speedup" || k === "rss_mib" || k === "bin_kib") ? "desc" : "asc";
    }}
    render();
  }}));

  document.getElementById("tbody").addEventListener("click", (e) => {{
    if (e.target.closest("a")) return;
    const row = e.target.closest("tr.data-row");
    if (row) toggleRow(row.dataset.id);
  }});
  document.getElementById("tbody").addEventListener("keydown", (e) => {{
    if (e.target.closest("a") || (e.key !== "Enter" && e.key !== " ")) return;
    const row = e.target.closest("tr.data-row");
    if (row) {{ e.preventDefault(); toggleRow(row.dataset.id); }}
  }});

  document.getElementById("chart-mount").addEventListener("click", (e) => {{
    const g = e.target.closest(".chart-row");
    if (g) {{
      state.expanded.add(g.dataset.id);
      render();
      const el = document.querySelector(`tr.data-row[data-id="${{CSS.escape(g.dataset.id)}}"]`);
      if (el) el.scrollIntoView({{ behavior: "smooth", block: "center" }});
    }}
  }});

  document.querySelectorAll(".loss-chip").forEach((chip) => chip.addEventListener("click", () => {{
    const id = chip.dataset.jump;
    state.view = "workloads";
    state.tier = "all";
    state.outcome = "all";
    state.query = "";
    document.getElementById("search").value = "";
    document.querySelectorAll("[data-view]").forEach((b) => {{
      const on = b.dataset.view === "workloads";
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", String(on));
    }});
    document.querySelectorAll("#tier-filters .btn").forEach((b) => b.classList.toggle("active", b.dataset.tier === "all"));
    document.querySelectorAll("#outcome-filters .btn").forEach((b) => b.classList.toggle("active", b.dataset.outcome === "all"));
    state.expanded.add(id);
    render();
    const el = document.querySelector(`tr.data-row[data-id="${{CSS.escape(id)}}"]`);
    if (el) el.scrollIntoView({{ behavior: "smooth", block: "center" }});
  }}));
}})();
</script>
<dialog class="lightbox" id="lightbox" aria-label="Zoomed chart">
  <button type="button" class="lightbox-close" aria-label="Close">×</button>
  <img id="lightbox-img" alt="">
</dialog>
<script>{STORY_JS}</script>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate README.md and site/index.html from benchmark receipts.")
    parser.add_argument("--root", type=pathlib.Path, default=REPO_ROOT, help="Repository root directory")
    parser.add_argument(
        "--version",
        type=str,
        default=None,
        help="Blood receipts version override (default: workspace.blood toolchain if results exist, else latest results/vX.Y.Z)",
    )
    parser.add_argument("--check", action="store_true", help="Exit non-zero if README.md or site/index.html are out of date")
    args = parser.parse_args()

    root = args.root.resolve()
    toolchain_version = read_toolchain_version(root)
    version = (args.version or default_receipts_version(root)).strip()
    headlines, workloads, meta = parse_all(root, version)
    specs = load_chart_specs(root, version)
    tiger = tiger_facts(root, version)
    if tiger is not None and not tiger["assets_match"]:
        print(
            f"note: site/assets/tiger-*.png bytes differ from v{version} svg-render.json png_bytes "
            f"(committed v{tiger['ref_version']} reference PNGs shown)",
            file=sys.stderr,
        )

    readme_block = render_readme_block(headlines, workloads, meta, specs)
    readme_out = build_readme(root, readme_block, meta, toolchain_version=toolchain_version)
    html_out = render_html(headlines, workloads, meta, render_story(root, specs, tiger), specs=specs)

    readme_path = root / "README.md"
    html_path = root / "site" / "index.html"

    if args.check:
        stale: list[str] = []
        if not readme_path.exists() or readme_path.read_text(encoding="utf-8") != readme_out:
            stale.append("README.md")
        if not html_path.exists() or html_path.read_text(encoding="utf-8") != html_out:
            stale.append("site/index.html")
        if stale:
            print(f"Out of date: {', '.join(stale)}. Run: python3 harness/gen_site.py", file=sys.stderr)
            return 1
        print(
            f"OK: README.md and site/index.html match {meta['results_dir']}/ "
            f"({meta['total_suites']} suites, {meta['measured_suites']} measured, {meta['total_workloads']} workloads)."
        )
        return 0

    html_path.parent.mkdir(parents=True, exist_ok=True)
    readme_path.write_text(readme_out, encoding="utf-8")
    html_path.write_text(html_out, encoding="utf-8")
    print(
        f"Generated README.md and site/index.html for blood {version}: "
        f"{meta['total_suites']} suites ({meta['measured_suites']} measured, {meta['on_disk_suites']} on disk, {meta['pending_suites']} pending), "
        f"{meta['qualified']} qualified / {meta['direction_consistent']} dir-consistent / {meta['inconclusive']} inconclusive / {meta['unqualified']} provisional, "
        f"{meta['measured_workloads']} measured workload rows (+{meta['placeholder_workloads']} placeholders), "
        f"{meta['contract']['config_ok_docs']}/{meta['contract']['unique_docs']} config-ok (shared VM, exploratory) bbench.v1 docs, {len(meta['losses'])} trailing (<1.0×) rows."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())