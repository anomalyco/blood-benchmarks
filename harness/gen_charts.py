#!/usr/bin/env python3
"""Generate publication-grade chart specs (and optionally PNGs) from committed receipts.

Zero external dependencies (Python 3 stdlib only). Every plotted number is read from
`results/v<version>/*.json` (and optionally `results/v<version>-main-std/post-merge-verify.json`
when present, plus `results/v0.0.12/` for the cross-release velocity chart); the scoreboard
reuses `gen_site.parse_all` so the hero chart and the site table can never disagree.
Nothing here is hand-typed.

    python3 harness/gen_charts.py                 # write site/charts/*.json specs only
    python3 harness/gen_charts.py --render        # also render PNGs with `chart` on PATH
    python3 harness/gen_charts.py --chart PATH    # render with an explicit chart binary
    CHART_BIN=PATH python3 harness/gen_charts.py  # same, via the environment
    python3 harness/gen_charts.py --check         # exit 1 if a committed spec is stale

PNGs are rendered at `--theme dark --preset instrument --scale 2 --width 1280`.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True  # keep harness/ free of __pycache__
sys.path.insert(0, str(HERE))
import gen_site  # noqa: E402  (shared receipt parser: one source of truth for the scoreboard)

REPO_ROOT = HERE.parent
WIDTH = 1280
RENDER_FLAGS = ["--theme", "dark", "--preset", "instrument", "--scale", "2", "--width", str(WIDTH)]
NEAR_PARITY = gen_site.LOSS_THRESHOLD  # aligned with gen_site.py (0.95): below 0.95 draws amber ("warn")
MAX_GAPS = 16  # cap 06-honest-gaps only above 16 rows, with explicit "Showing N of M" disclosure

CHART_FILES = [
    "01-scoreboard",
    "02-tree-sitter",
    "03-svg-render",
    "04-stdlib-wins",
    "05-footprint",
    "06-honest-gaps",
    "07-release-velocity",
]


# ---------- formatting ----------


def fx(v: float, d: int = 2) -> str:
    return f"{v:.{d}f}×"


def ms(v: float) -> str:
    if v >= 100:
        return f"{v:.0f}"
    if v >= 10:
        return f"{v:.1f}"
    return f"{v:.2f}"


def kib(n_bytes: float) -> float:
    return round(n_bytes / 1024.0, 1)


def mib(v: float) -> float:
    return round(v, 2)


def big(n: float) -> str:
    if n >= 1e9:
        return f"{n / 1e9:.2f}B"
    if n >= 1e6:
        return f"{n / 1e6:.0f}M"
    return f"{n / 1e3:.0f}K"


def r4(v: float) -> float:
    return round(v, 4)


def base(title: str, kicker: str, subtitle: str, source: str) -> dict[str, Any]:
    return {
        "theme": "dark",
        "preset": "instrument",
        "width": WIDTH,
        "kicker": kicker,
        "title": title,
        "subtitle": subtitle,
        "source": source,
    }


# ---------- receipt access ----------


class Receipts:
    def __init__(self, root: pathlib.Path, version: str) -> None:
        self.root = root
        self.version = version
        self.dir = root / "results" / f"v{version}"
        self.post_path = root / "results" / f"v{version}-main-std" / "post-merge-verify.json"

    def exists(self, name: str) -> bool:
        return (self.dir / name).exists()

    def load(self, name: str) -> Any:
        return gen_site.load_json(self.dir / name)

    def post(self) -> Any | None:
        if not self.post_path.exists():
            return None
        return gen_site.load_json(self.post_path)


def bb_ms(doc: dict[str, Any], name: str) -> float:
    return gen_site.bbench_ms(doc, name)


def bb_rss(doc: dict[str, Any], name: str) -> float:
    return gen_site.bbench_row(doc, name)["resources"]["peak_rss_mib"]


def fastest(doc: dict[str, Any], names: list[str]) -> str:
    return min(names, key=lambda n: bb_ms(doc, n))


def prs_in(text: str) -> list[str]:
    return sorted(set(re.findall(r"PR #(\d+)", text)), key=int)


def ts_binary_bytes(ts: dict[str, Any], key: str) -> int:
    bins = (ts.get("environment") or {}).get("binary_sizes") or {}
    if key in bins and isinstance(bins[key].get("stripped_bytes"), (int, float)):
        return int(bins[key]["stripped_bytes"])
    suite_map = {
        "bsitter-thin": ("json_fresh_1mb_10x", "blood-bsitter-thin"),
        "bsitter-rel": ("json_fresh_1mb_10x", "blood-bsitter-rel"),
        "ts_json": ("json_fresh_1mb_10x", "c-libtree-sitter"),
        "ts_c": ("c_fresh_cluster_10x", "c-libtree-sitter"),
        "ts_js": ("js_fresh_lodash_10x", "c-libtree-sitter"),
    }
    if key in suite_map:
        sk, vname = suite_map[key]
        val = gen_site.stripped_bytes_of(ts["suites"][sk], vname)
        if val is not None:
            return val
    raise KeyError(f"tree-sitter receipt missing stripped_bytes for {key!r}")


# ---------- 01 scoreboard ----------


def tone_for(h: dict[str, Any]) -> str:
    sp = h["speedup"]
    oc = h["outcome"]
    odir = h.get("direction", "")
    if oc == "faster":
        return "violet" if h["scope_caveat"] else "good"
    if oc == "slower" or (oc == "direction-consistent" and odir == "slower") or sp < NEAR_PARITY:
        return "warn"
    if oc == "direction-consistent":
        return "violet" if h["scope_caveat"] else "accent"
    return "neutral"


def score_note(h: dict[str, Any], n_sub: int) -> str:
    rival = h["rival_label"]
    oc = h["outcome"]
    if h["suite"] == "ray-tracer":
        return f"vs {rival} · cross-session chained · provisional"
    if h["metric_kind"] == "geomean" and ("(" in h["blood_val"] or not re.search(r"\d\s*(ms|/s)", h["blood_val"])):
        base_note = f"vs {rival} · geomean of {n_sub} workloads"
    else:
        b = re.sub(r"\s*\(.*\)$", "", h["blood_val"])
        r = re.sub(r"\s*\(.*\)$", "", h["rival_val"])
        base_note = f"vs {rival} · {b} vs {r}"
    if oc == "unqualified":
        return f"{base_note} · provisional"
    if oc == "inconclusive":
        return f"{base_note} · inconclusive"
    if oc == "direction-consistent":
        return f"{base_note} · dir-cons." if h.get("contract_ok") is True else f"{base_note} · expl."
    return base_note


def chart_scoreboard(headlines: list[dict[str, Any]], workloads: list[dict[str, Any]], meta: dict[str, Any]) -> dict[str, Any]:
    measured = [h for h in headlines if h["status"] == "measured" and h["speedup"] is not None]
    measured.sort(key=lambda h: -h["speedup"])
    ct = meta["contract"]
    relaxed = gen_site.relaxed_directions(measured)
    rows = [
        {"label": h["name"], "value": r4(h["speedup"]), "valueLabel": fx(h["speedup"]), "tone": tone_for(h), "note": score_note(h, sum(1 for w in workloads if w["suite"] == h["suite"] and w["status"] == "measured"))}
        for h in measured
    ]
    spec = base(
        title=f"{meta['measured_suites']} measured suites: {meta['qualified']} qualified, {meta['direction_consistent']} dir-consistent, {meta['inconclusive']} inconclusive, {meta['unqualified']} provisional",
        kicker=f"blood-benchmarks · blood {meta['version']} receipts",
        subtitle=(
            f"Rival median ÷ Blood median per suite headline (> **1.0×** faster; shared-VM exploratory). "
            f"**{ct['config_ok_docs']}/{ct['unique_docs']}** config gates met · "
            f"{ct['parity_checked_true']} parity-checked / {ct['parity_checked_false']} skipped · "
            f"{ct['noisy_command_rows']}/{ct['total_command_rows']} NOISY · "
            f"{meta['qualified']}/{meta['measured_suites']} A/A-gated qualified."
        ),
        source=f"Source: {meta['results_dir']}/*.json · {meta['host_cpu']} · {meta['harness']}",
    )
    spec["kpis"] = [
        {
            "label": "Measured suites",
            "value": str(meta["measured_suites"]),
            "detail": f"{meta['measured_workloads']} measured · {meta['on_disk_suites']} on disk · {meta['pending_suites']} pending",
        },
        {
            "label": "Qualified / Dir-cons.",
            "value": f"{meta['qualified']} / {meta['direction_consistent']}",
            "tone": "accent",
            "detail": f"{meta['direction_consistent_faster']}↑ {meta['direction_consistent_slower']}↓ dir-cons. · {meta['inconclusive']} incl. · {meta['unqualified']} prov.",
        },
        {
            "label": "Config gates (VM)",
            "value": f"{ct['config_ok_docs']}/{ct['unique_docs']}",
            "tone": "neutral",
            "detail": f"{ct['quiet_config_ok_docs']} quiet · {ct['noisy_command_rows']} noisy rows",
        },
        {
            "label": "Unsafe blocks",
            "value": str(meta["total_unsafe"]),
            "detail": f"across {meta['total_blood_files']} .blood files",
        },
    ]
    dc_sfx = "" if not relaxed else (" (expl.)" if relaxed == meta["direction_consistent"] else " (mixed)")
    spec["panels"] = [
        {
            "type": "hbar",
            "title": "Headline speedup by suite",
            "legend": [
                {"label": "Qualified faster", "tone": "good"},
                {"label": f"Dir-consistent{dc_sfx}", "tone": "accent"},
                {"label": f"Dir-consistent{dc_sfx}, scope*", "tone": "violet"},
                {"label": "Inconclusive / prov.", "tone": "neutral"},
                {"label": "Slower / <0.95×", "tone": "warn"},
            ],
            "data": rows,
            "thresholds": [{"value": 1, "label": "parity 1.0×", "tone": "neutral"}],
        }
    ]
    return spec


# ---------- 02 tree-sitter ----------


def chart_tree_sitter(rc: Receipts) -> dict[str, Any] | None:
    if not rc.exists("tree-sitter.json"):
        return None
    ts = rc.load("tree-sitter.json")
    suites = ts["suites"]
    par = ts.get("parity") or {}
    blood_cands = ["blood-bsitter-rel", "blood-bsitter-o3", "blood-bsitter-thin"]
    c_cands = [
        "c-libtree-sitter",
        "c-libtree-sitter-lto",
        "c-libtree-sitter-lto-mimalloc",
        "c-libtree-sitter-lto-bump",
    ]

    def _avail(doc: dict[str, Any], cands: list[str]) -> list[str]:
        names = {r["name"] for r in doc["results"]}
        return [n for n in cands if n in names]

    has_alloc_ctrl = any(
        n in {r["name"] for r in sdoc["results"]}
        for sdoc in suites.values()
        for n in ("c-libtree-sitter-lto-mimalloc", "c-libtree-sitter-lto-bump")
    )

    def _b_tag(name: str) -> str:
        if name.endswith("-thin"):
            return "thin"
        if name.endswith("-o3"):
            return "o3"
        return "rel"

    def _c_tag(name: str) -> str:
        if name.endswith("-bump"):
            return "bump"
        if name.endswith("-mimalloc"):
            return "mimalloc"
        if name.endswith("-lto"):
            return "lto"
        return "glibc"

    def mb(n: int) -> str:
        return f"{n / 1e6:.2f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"

    hl = ts.get("headline") or {}
    conclusive_only = bool(hl.get("conclusive_only", True))
    raw_hl_range = hl.get("fresh_faster_range")
    hl_range = str(raw_hl_range).replace("-", "–").replace("x", "×") if raw_hl_range else "n/a"

    def _is_faster_verdict(doc: dict[str, Any], name: str) -> bool:
        sp = gen_site.bbench_row(doc, name).get("speedup")
        return isinstance(sp, dict) and "Faster" in sp

    js_b = (par.get("javascript") or {}).get("concat_corpus_bytes") if isinstance(par.get("javascript"), dict) else None
    json_b = (par.get("json") or {}).get("bench_1mb_bytes") if isinstance(par.get("json"), dict) else None
    c_b = (par.get("c") or {}).get("concat_corpus_bytes") if isinstance(par.get("c"), dict) else None
    fresh_defs = [
        ("js_fresh_corpus_5x", f"JS corpus · {mb(js_b)}" if js_b else "JS corpus"),
        ("js_fresh_lodash_10x", "JS lodash.js"),
        ("json_fresh_1mb_10x", f"JSON · {json_b / 1048576:.1f} MiB" if json_b else "JSON fresh"),
        ("c_fresh_cluster_10x", "C cluster.c"),
        ("c_fresh_corpus_10x", f"C corpus · {mb(c_b)}" if c_b else "C corpus"),
    ]
    fresh = []
    provisional = []
    prov_keys = []
    rel_concl = 0
    o3_concl = 0
    for key, label in fresh_defs:
        doc = suites[key]
        blood = _avail(doc, blood_cands)
        c = _avail(doc, c_cands)
        conclusive_blood = [n for n in blood if _is_faster_verdict(doc, n)]
        c_name = fastest(doc, c)
        r = bb_ms(doc, c_name)
        c_tag = _c_tag(c_name)
        if conclusive_only and not conclusive_blood:
            b_name = fastest(doc, blood)
            b = bb_ms(doc, b_name)
            b_tag = _b_tag(b_name)
            reasons = sorted({
                str(gen_site.bbench_row(doc, n)["speedup"]["Inconclusive"].get("reason") or "inconclusive").lower()
                for n in blood
                if isinstance(gen_site.bbench_row(doc, n).get("speedup"), dict)
                and "Inconclusive" in gen_site.bbench_row(doc, n)["speedup"]
            })
            r_txt = "/".join(reasons) or "inconclusive"
            vs_txt = f"{b_tag} vs {c_tag}" if has_alloc_ctrl else b_tag
            provisional.append(
                {
                    "label": label,
                    "value": r4(r / b),
                    "valueLabel": fx(r / b),
                    "tone": "neutral",
                    "note": f"{ms(b)} vs {ms(r)} ms · {vs_txt} · {r_txt}",
                }
            )
            prov_keys.append(key)
            continue
        pick_pool = conclusive_blood if conclusive_blood else blood
        b_name = fastest(doc, pick_pool)
        b = bb_ms(doc, b_name)
        b_tag = _b_tag(b_name)
        if b_tag == "rel":
            rel_concl += 1
        elif b_tag == "o3":
            o3_concl += 1
        vs_txt = f"{b_tag} vs {c_tag}" if has_alloc_ctrl else b_tag
        ratio_val = r / b
        bar_tone = "good" if ratio_val >= 1.0 else "warn"
        fresh.append({"label": label, "value": r4(ratio_val), "valueLabel": fx(ratio_val), "tone": bar_tone, "note": f"{ms(b)} vs {ms(r)} ms · {vs_txt}"})
    fresh.sort(key=lambda d: -d["value"])
    provisional.sort(key=lambda d: -d["value"])

    per_edit = ts.get("amortized_us_per_edit")
    inc_defs = [
        ("json_us_per_edit", "json_inc_1byte_20000x", "JSON · 20k edits"),
        ("c_us_per_edit", "c_inc_1byte_10000x", "C · 10k edits"),
        ("js_us_per_edit", "js_inc_1byte_10000x", "JS · 10k edits"),
    ]
    inc = []
    if isinstance(per_edit, dict) and all(k in per_edit for k, _, _ in inc_defs):
        for k, suite_key, label in inc_defs:
            if suite_key not in suites:
                raise KeyError(f"tree-sitter receipt lacks suite {suite_key}")
            v = per_edit[k]
            c_best = min(float(v[ck]) for ck in ("c", "c_lto", "c_lto_mimalloc", "c_lto_bump") if ck in v)
            b_best = min(float(v[bk]) for bk in ("b_rel", "b_o3", "b_thin") if bk in v)
            inc.append({"label": label, "values": [c_best, b_best]})
        inc_title = "Incremental edit latency"
        inc_sub = "Amortized µs per 1-byte edit. Lower is better."
        inc_unit = "µs"
    else:
        for _, suite_key, label in inc_defs:
            doc = suites[suite_key]
            c_best = round(bb_ms(doc, fastest(doc, _avail(doc, c_cands))), 1)
            b_best = round(bb_ms(doc, fastest(doc, _avail(doc, blood_cands))), 1)
            inc.append({"label": label, "values": [c_best, b_best]})
        inc_title = "Incremental edit batch wall time"
        inc_sub = "End-to-end median ms (incl. initial parse). Lower is better."
        inc_unit = "ms"

    def ratio(lang: str) -> str | None:
        blk = par.get(lang)
        raw = blk.get("corpus") if isinstance(blk, dict) else None
        if not raw:
            return None
        m = re.match(r"(\d+/\d+)", str(raw))
        return m.group(1) if m else None

    r_json, r_re, r_c, r_js = ratio("json"), ratio("regex"), ratio("c"), ratio("javascript")
    if all((r_json, r_re, r_c, r_js)):
        parity_txt = f"Byte-identical trees: JSON {r_json}, regex {r_re}, C {r_c}, JS {r_js} corpus tests."
    else:
        pass_n = sum(1 for d in suites.values() if gen_site.derive_bbench_parity(d) == gen_site.PARITY_STDOUT)
        sexp_note = par.get("sexp_parity_5_inputs")
        if par.get("all_timed_suites_blake3_ok") is True and pass_n == len(suites):
            p_parts = [f"{pass_n}/{len(suites)} timed suites BLAKE3-verified"]
            if sexp_note:
                p_parts.append(f"5-input S-expr: {sexp_note}")
            parity_txt = "Parity: " + "; ".join(p_parts) + "."
        elif pass_n > 0:
            parity_txt = f"Parity: {pass_n}/{len(suites)} timed suites stdout-verified (corpus details: n/a)."
        else:
            parity_txt = "Parity details: n/a."

    locked_n = sum(1 for d in suites.values() if (d.get("config") or {}).get("locked") is True)
    locked_str = str(hl.get("locked_suites") or f"{locked_n}/{len(suites)}")
    if fresh:
        p_lo = min(d["value"] for d in fresh)
        p_hi = max(d["value"] for d in fresh)
        plotted_range = f"{p_lo:.2f}–{p_hi:.2f}×" if f"{p_lo:.2f}" != f"{p_hi:.2f}" else f"{p_lo:.2f}×"
    else:
        plotted_range = "n/a"
    thin_bytes = ts_binary_bytes(ts, "bsitter-thin")
    rel_bytes = ts_binary_bytes(ts, "bsitter-rel")
    prov_src = f"; {', '.join(prov_keys)} shown separately" if prov_keys else ""
    if has_alloc_ctrl:
        thin_concl = len(fresh) - rel_concl - o3_concl
        o3_bytes = gen_site.stripped_bytes_of(suites["json_fresh_1mb_10x"], "blood-bsitter-o3") if "blood-bsitter-o3" in {r["name"] for r in suites["json_fresh_1mb_10x"]["results"]} else None
        o3_sz_txt = f", o3 **{o3_bytes:,} B**" if o3_bytes is not None else ""
        spec = base(
            title=f"Incremental GLR parser (bsitter) in safe Blood: {plotted_range} vs fastest C",
            kicker=f"tree-sitter · bsitter vs fastest C ({len(fresh)} fresh {'row' if len(fresh) == 1 else 'rows'}; conclusive vs C base; incl. mimalloc & bump)",
            subtitle=(
                f"ThinLTO **{thin_bytes:,} B**{o3_sz_txt}, rel **{rel_bytes:,} B** ({thin_concl} thin, {o3_concl} o3, {rel_concl} rel; 0 unsafe). "
                "Includes C ts_set_allocator controls (mimalloc v2.5.5 + 16B bump arena)."
            ),
            source=(
                f"Source: {rc.dir.relative_to(rc.root)}/tree-sitter.json · {parity_txt} "
                f"Plotted {plotted_range} vs fastest C (incl. mimalloc & bump via ts_set_allocator); "
                f"receipt non-LTO C baseline: {hl_range} ({hl.get('fresh_faster_rows', '?')}/{hl.get('fresh_blood_rows', 10)} fresh rows); "
                f"omits error recovery, TSQuery, UTF-16, non-contiguous included_ranges; {locked_str} suites locked{prov_src}"
            ),
        )
        fresh_sub = "Fastest C (glibc/LTO/mimalloc/bump) ÷ conclusive Blood median. Higher is better."
        c_series_name = "Fastest C"
    else:
        spec = base(
            title=f"Incremental GLR parser (bsitter) in safe Blood: {plotted_range} vs C-LTO",
            kicker=f"tree-sitter · bsitter vs C libtree-sitter-lto ({len(fresh)} fresh {'row' if len(fresh) == 1 else 'rows'}; conclusive vs non-LTO C)",
            subtitle=(
                f"ThinLTO **{thin_bytes:,} B** vs release **{rel_bytes:,} B** ({rel_concl}/{len(fresh)} conclusive {'row uses' if len(fresh) == 1 else 'rows use'} release; 0 unsafe). "
                "Blood flat arena vs C malloc/free (no ts_set_allocator control)."
            ),
            source=(
                f"Source: {rc.dir.relative_to(rc.root)}/tree-sitter.json · {parity_txt} "
                f"Plotted {plotted_range} vs fastest C (C-LTO); receipt non-LTO C baseline: {hl_range} "
                f"({hl.get('fresh_faster_rows', '?')}/{hl.get('fresh_blood_rows', 10)} fresh rows); "
                f"omits error recovery, TSQuery, UTF-16, non-contiguous included_ranges; {locked_str} suites locked{prov_src}"
            ),
        )
        fresh_sub = "Fastest C (C-LTO) ÷ conclusive Blood median (arena vs malloc). Higher is better."
        c_series_name = "C"
    panels: list[Any] = [
        [
            {
                "type": "hbar",
                "title": "Fresh parse speedup (conclusive vs C base)" if has_alloc_ctrl else "Fresh parse speedup (conclusive)",
                "subtitle": fresh_sub,
                "data": fresh,
                "thresholds": [{"value": 1, "label": "1.0×", "tone": "neutral"}],
            },
            {
                "type": "hbar",
                "mode": "dumbbell",
                "title": inc_title,
                "subtitle": inc_sub,
                "series": [{"name": c_series_name, "tone": "neutral"}, {"name": "Blood", "tone": "good"}],
                "unit": inc_unit,
                "better": "lower",
                "delta": "pct",
                "data": inc,
            },
        ]
    ]
    if provisional:
        panels.append(
            {
                "type": "hbar",
                "title": "Non-conclusive vs C baseline (excluded from headline)",
                "subtitle": f"{'All' if has_alloc_ctrl else 'Both'} Blood builds marked Inconclusive vs command-0 C baseline in bbench.",
                "data": provisional,
                "thresholds": [{"value": 1, "label": "1.0×", "tone": "neutral"}],
            }
        )
    spec["panels"] = panels
    return spec


# ---------- 03 svg-render ----------

SVG_SCENES = [
    ("tiger-1024", "Tiger 1024²"),
    ("tiger-2048", "Tiger 2048²"),
    ("icons-grid", "400 icons"),
    ("curves-stress", "5,000 curves"),
]


def chart_svg(rc: Receipts) -> dict[str, Any] | None:
    if not rc.exists("svg-render.json"):
        return None
    sv = rc.load("svg-render.json")
    has_pure = all("pure_render" in sv["summary"][k] for k, _ in SVG_SCENES)
    has_v1 = all("bsvg-thinlto-v1-l6" in sv["summary"][k]["variants"] for k, _ in SVG_SCENES)
    e2e, right = [], []
    bin_key = "bsvg-thinlto"
    for key, label in SVG_SCENES:
        s = sv["summary"][key]
        v = s["variants"]
        png = s["png_bytes"]
        r = v["resvg"]["median_ms"]
        b_l6 = v["bsvg-thinlto-l6"]["median_ms"]
        l6_sp = r / b_l6
        l6_pct = (gen_site.svg_png_val(png, "l6") - int(png["resvg"])) / int(png["resvg"]) * 100.0
        b_l1 = v["bsvg-thinlto"]["median_ms"]
        l1_sp = r / b_l1
        sc_md = int(gen_site.parse_svg_parity(s["parity"])["straight"]["max_diff"])
        e2e.append({"label": label, "value": r4(l6_sp), "valueLabel": fx(l6_sp), "tone": "neutral" if sc_md > 0 else "violet", "note": f"{ms(b_l6)} vs {ms(r)} ms · {l6_pct:+.1f}% B · maxd {sc_md}"})
        if has_pure:
            p = s["pure_render"]
            pb = p["bsvg_thinlto_ms"]
            pr = p["resvg_parse_render_ms"]
            right.append({"label": label, "value": r4(pr / pb), "valueLabel": fx(pr / pb), "tone": "violet", "note": f"{ms(pb)} vs {ms(pr)} ms · L1 {fx(l1_sp)}"})
        elif has_v1:
            b_v1 = v["bsvg-thinlto-v1-l6"]["median_ms"]
            v1_sp = r / b_v1
            right.append({"label": label, "value": r4(v1_sp), "valueLabel": fx(v1_sp), "tone": "violet", "note": f"{ms(b_v1)} vs {ms(r)} ms (v3 L1 {fx(l1_sp)})"})
        else:
            l1_pct = (gen_site.svg_png_val(png, "l1") - int(png["resvg"])) / int(png["resvg"]) * 100.0
            right.append({"label": label, "value": r4(l1_sp), "valueLabel": fx(l1_sp), "tone": "violet", "note": f"{ms(b_l1)} vs {ms(r)} ms · {l1_pct:+.1f}% B"})

    t1024 = sv["summary"]["tiger-1024"]
    t_par = gen_site.parse_svg_parity(t1024["parity"])["straight"]
    t_png = t1024["png_bytes"]
    t_l6_pct = (gen_site.svg_png_val(t_png, "l6") - int(t_png["resvg"])) / int(t_png["resvg"]) * 100.0
    t_l1_pct = (gen_site.svg_png_val(t_png, "l1") - int(t_png["resvg"])) / int(t_png["resvg"]) * 100.0
    t_l6_sp = e2e[0]["value"]
    t_right_sp = right[0]["value"]
    b_kib = gen_site.svg_binary_bytes(sv, bin_key) / 1024.0
    b_rel_kib = gen_site.svg_binary_bytes(sv, "bsvg-release") / 1024.0
    r_mib = gen_site.svg_binary_bytes(sv, "resvg") / 1048576.0
    t_raw = (sv.get("raw_bbench") or {}).get("tiger-1024")
    direct_judge_txt = ""
    if t_raw is not None:
        _sr = gen_site.bbench_row(t_raw, "resvg")
        _sb = gen_site.bbench_row(t_raw, "bsvg-thinlto-l6")
        if _sr.get("is_baseline") and isinstance(_sb.get("speedup"), dict):
            _jk = next(iter(_sb["speedup"]))
            _jv = _sb["speedup"][_jk]
            _jr = _jv.get("reason")
            _jl = f"{_jk}/{_jr}" if _jr else _jk
            direct_judge_txt = f"{float(_jv['ratio']):.3f}× [{float(_jv['ci_lo']):.3f}, {float(_jv['ci_hi']):.3f}] {_jl}"

    if has_pure:
        t_iters = t1024["pure_render"]["iters"]
        title_suffix = f"pure render {t_right_sp:.2f}×"
        right_title = "Parse + rasterize only"
        right_sub = f"Warm in-process mean ({t_iters} iters Tiger 1024², 8–12 others) vs cold 7-proc median."
        isa_src = "resvg is prebuilt x86-64 with runtime-dispatched AVX2/FMA/BMI (not 0 AVX2); bsvg targets x86-64-v3 (0 %zmm)."
    elif has_v1:
        title_suffix = f"x86-64 bsvg {t_right_sp:.2f}×"
        right_title = "SVG → PNG (L6, baseline x86-64 bsvg)"
        right_sub = "bsvg-thinlto-v1 (0 AVX2 in bsvg) vs prebuilt resvg (runtime-dispatched AVX2/FMA/BMI)."
        isa_src = "resvg is prebuilt x86-64 with runtime-dispatched AVX2/FMA/BMI (ymm=3428, fma=116, bmi1/2=13 (+493 baseline-safe tzcnt / rep bsf), 0 zmm on SHA-256 fa6d8b1f...); bsvg has 0 %zmm."
    else:
        title_suffix = f"L1 {t_right_sp:.2f}×"
        right_title = "SVG → PNG (L1, secondary default)"
        right_sub = "bsvg-thinlto default Sub + deflate L1 vs resvg."
        isa_src = "resvg is prebuilt x86-64 with runtime-dispatched AVX2/FMA/BMI (not 0 AVX2); bsvg targets x86-64-v3 (0 %zmm)."

    if direct_judge_txt:
        chart_title = f"bsvg Tiger 1024² L6 PNG: {direct_judge_txt}"
    else:
        chart_title = f"bsvg Tiger 1024² L6 PNG: {t_l6_sp:.2f}× median ratio ({title_suffix}, provisional)"
    parity_kind = "Exact maxd=0" if t_par["max_diff"] == 0 else f"Near-match maxd {t_par['max_diff']}/255 (not maxd=0)"
    spec = base(
        title=chart_title,
        kicker=f"svg-render · Blood bsvg vs Rust resvg {sv['compilers']['resvg']['version']} (primary metrics)",
        subtitle=(
            f"Tiger 1024² L6 median ratio {t_l6_sp:.2f}× ({title_suffix}). "
            f"{parity_kind}, {t_par['psnr_db']:.1f} dB PSNR, MAE {t_par['mae']:.2f}/255; "
            f"PNG **{t_l6_pct:+.1f}%** larger at L6 (**{t_l1_pct:+.1f}%** at L1). **{b_kib:.0f} KiB** ({bin_key}) vs {r_mib:.2f} MiB."
        ),
        source=(
            f"Wave-0 SVG 1.1 subset (no text/filters/masks/clipPath/radial gradients). Timing & binary size both use {bin_key} ({b_kib:.0f} KiB; bsvg-release is {b_rel_kib:.0f} KiB). "
            f"{isa_src}"
        ),
    )
    spec["panels"] = [
        [
            {
                "type": "hbar",
                "title": "SVG → PNG (L6, declared primary)",
                "subtitle": "bsvg-thinlto --png-level 6 vs resvg default. % = PNG size delta.",
                "data": e2e,
                "thresholds": [{"value": 1, "label": "1.0×", "tone": "neutral"}],
            },
            {
                "type": "hbar",
                "title": right_title,
                "subtitle": right_sub,
                "data": right,
                "thresholds": [{"value": 1, "label": "1.0×", "tone": "neutral"}],
            },
        ]
    ]
    return spec


# ---------- 04 stdlib wins ----------


def chart_stdlib(rc: Receipts, post: dict[str, Any] | None, workloads: list[dict[str, Any]]) -> dict[str, Any] | None:
    if post is not None:
        b = post["benchmarks"]
        wg = b["wireguard"]["workload_1420"]["key_comparisons"]["main_rel_vs_012_rel"]
        tm = b["temporal_mini"]["workload_seq3_in_mem_50k"]["key_comparisons"]["stdcrc_main_rel_vs_012_rel"]
        fu = b["float_url"]["workload"]["key_comparisons"]["parse_view_read_text_main_rel_vs_012_rel"]
        rows = [
            ("WireGuard 1,420 B", wg, prs_in(b["wireguard"]["summary"]), ""),
            ("CRC-32 WAL frames", tm, prs_in(b["temporal_mini"]["summary"]), ""),
            ("URL parse 500k", fu, prs_in(b["float_url"]["summary"]), f" · RSS {fu['peak_rss_mib']['pct_change']:.0f}%"),
        ]
        rows.sort(key=lambda r: -r[1]["wall_median_ms"]["ratio_before_over_after"])
        dumb = [{"label": lbl, "values": [round(k["wall_median_ms"]["before"], 1), round(k["wall_median_ms"]["after"], 1)]} for lbl, k, _, _ in rows]
        insn = []
        for lbl, k, prs, extra in rows:
            i = k["instructions_u"]
            insn.append(
                {
                    "label": lbl,
                    "value": r4(i["ratio_before_over_after"]),
                    "valueLabel": fx(i["ratio_before_over_after"]),
                    "tone": "good",
                    "note": f"{big(i['before'])} → {big(i['after'])}{extra}",
                }
            )
        std_prs = [p for p in post["std_revisions"]["candidate"]["tracked_prs"] if p.get("scope") == "std"]
        best = max(k["wall_median_ms"]["ratio_before_over_after"] for _, k, _, _ in rows)
        pr_line = " · ".join(f"{lbl} " + " ".join(f"#{p}" for p in prs) for lbl, _, prs, _ in rows)
        spec = base(
            title=f"Benchmark findings became std/ fixes, up to {best:.2f}× faster",
            kicker="How the benchmarks made Blood faster",
            subtitle=f"Same blood {rc.version} compiler binary; only std/ changes, from the bundled store to main.",
            source=f"Source: {rc.post_path.relative_to(rc.root)} · --release medians · PRs: {pr_line}",
        )
        spec["meta"] = [
            {"text": f"**{len(std_prs)}** std/ PRs verified", "tone": "accent"},
            "PMU instructions:u recorded" if post["environment"].get("pmu_available") else "wall time only",
            {"text": "**byte-identical** stdout", "tone": "good"} if post["verification"].get("all_bbench_stdout_blake3_parity") else "parity not recorded",
        ]
        spec["panels"] = [
            [
                {
                    "type": "hbar",
                    "mode": "dumbbell",
                    "title": "Wall time, before → after",
                    "subtitle": f"{rc.version} bundled std vs main std/. Lower is better.",
                    "series": [{"name": f"{rc.version} std", "tone": "neutral"}, {"name": "main std/", "tone": "good"}],
                    "unit": "ms",
                    "better": "lower",
                    "delta": "pct",
                    "data": dumb,
                },
                {
                    "type": "hbar",
                    "title": "Fewer instructions retired",
                    "subtitle": "instructions:u, before ÷ after.",
                    "data": insn,
                    "thresholds": [{"value": 1, "label": "1.0×", "tone": "neutral"}],
                },
            ]
        ]
        return spec

    # No post-merge-verify.json for this release: chart the real v<version> stdlib & pkg/ receipts directly.
    by_id = {w["id"]: w for w in workloads}

    def _row(wid: str, label: str, short_rival: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        w = by_id.get(wid)
        if not w or w.get("speedup") is None:
            return None
        sp = w["speedup"]
        oc = w["outcome"]
        odir = w.get("direction", "")
        if oc == "faster":
            tone = "violet" if w["scope_caveat"] else "good"
        elif oc == "slower" or (oc == "direction-consistent" and odir == "slower") or sp < NEAR_PARITY:
            tone = "warn"
        elif oc == "direction-consistent":
            tone = "violet" if w["scope_caveat"] else "accent"
        else:
            tone = "neutral"
        b_v = re.sub(r"\s*\(.*\)$", "", w["blood_val"])
        r_v = re.sub(r"\s*\(.*\)$", "", w["rival_val"])
        if oc == "unqualified":
            tag = " · prov."
        elif oc == "inconclusive":
            tag = " · incl."
        elif oc == "direction-consistent":
            tag = " · dir-cons." if w.get("contract_ok") is True else " · expl."
        elif oc == "slower":
            tag = " · slower"
        else:
            tag = " · qual." if oc == "faster" else ""
        return (
            {"label": label, "value": r4(sp), "valueLabel": fx(sp), "tone": tone, "note": f"vs {short_rival} · {b_v} vs {r_v}{tag}"},
            w,
        )

    toml_uses_detable = "DeTable" in str((by_id.get("toml-parse_zed_lock_10x") or {}).get("rival_label") or "")
    toml_rival_short = "toml 1.2 DeTable" if toml_uses_detable else "toml 1.2"
    left_defs = [
        ("toml-edit_zed_lock_1op_5x", "TOML 1-val splice*", "toml_edit"),
        ("toml-parse_manifests_batch_20x", "TOML manifests", toml_rival_short),
        ("toml-parse_locks_batch_5x", "TOML locks batch", toml_rival_short),
        ("toml-parse_zed_lock_10x", "TOML zed.lock", toml_rival_short),
        ("toml-edit_config_1op_5x", "TOML edit cfg 1-op", "toml_edit"),
        ("toml-parse_rich_config_1x", "TOML rich-config", toml_rival_short),
        ("md-real_docs_cm", "Markdown CM*", "md4c"),
        ("md-real_docs_gfm", "Markdown GFM*", "md4c"),
    ]
    right_defs = [
        ("proto-decode_telemetry", "Proto decode", "prost"),
        ("proto-roundtrip_telemetry", "Proto roundtrip", "prost"),
        ("json-typed_canada", "JSON typed canada", "yyjson"),
        ("url-parse", "URL 500k*", "ada-url"),
        ("json-typed_citm", "JSON typed citm", "yyjson"),
        ("json-dom_gsoc", "JSON DOM gsoc", "yyjson"),
        ("proto-encode_telemetry", "Proto encode", "prost"),
        ("float-parse-thin", "Float 2M (thin)", "fast_float"),
        ("proto-decode_longstr", "Proto longstr", "prost"),
        ("json-typed_twitter", "JSON typed twitter", "yyjson"),
        ("json-dom_citm", "JSON DOM citm", "yyjson"),
        ("json-dom_twitter", "JSON DOM twitter", "yyjson"),
        ("json-stream_citm", "JSON stream citm", "simdjson OD"),
        ("json-stream_gsoc", "JSON stream gsoc", "simdjson OD"),
        ("json-dom_canada", "JSON DOM canada", "yyjson"),
        ("json-stream_canada", "JSON stream canada", "simdjson OD"),
        ("json-stream_twitter", "JSON stream twitter", "simdjson OD"),
    ]
    left_pairs = [r for args in left_defs if (r := _row(*args)) is not None]
    right_pairs = [r for args in right_defs if (r := _row(*args)) is not None]
    if not left_pairs and not right_pairs:
        return None
    left_pairs.sort(key=lambda pair: -pair[0]["value"])
    right_pairs.sort(key=lambda pair: -pair[0]["value"])
    left = [pair[0] for pair in left_pairs]
    right = [pair[0] for pair in right_pairs]
    plotted = left_pairs + right_pairs

    splice_ids = {"toml-edit_zed_lock_1op_5x"}
    q_faster = [w["speedup"] for _, w in plotted if w["id"] not in splice_ids and w.get("outcome") == "faster"]
    dc_faster = [
        w["speedup"]
        for _, w in plotted
        if w["id"] not in splice_ids
        and w.get("outcome") == "direction-consistent"
        and w.get("direction") != "slower"
        and w["speedup"] > 1.0
    ]
    splice_w = by_id.get("toml-edit_zed_lock_1op_5x")
    splice_clause = (
        f" Single-value Cargo.lock splice (zero-CST): {splice_w['speedup']:.2f}× (excluded)."
        if splice_w and splice_w.get("speedup") is not None
        else ""
    )
    splice_src = (
        f" · TOML 1-val splice* = single-value replacement in large Cargo.lock (zero-CST splice, {splice_w['speedup']:.2f}×)"
        if splice_w and splice_w.get("speedup") is not None
        else ""
    )
    plotted_ids = {w["id"] for _, w in plotted}
    has_toml = any(wid.startswith("toml-") for wid in plotted_ids)
    has_md = any(wid.startswith("md-") for wid in plotted_ids)
    has_proto = any(wid.startswith("proto-") for wid in plotted_ids)
    has_json = any(wid.startswith("json-") for wid in plotted_ids)
    has_float = any(wid.startswith("float-") for wid in plotted_ids)
    has_url = any(wid.startswith("url-") for wid in plotted_ids)
    langs: list[str] = []
    if has_md or has_json:
        langs.append("C")
    if has_json or has_float or has_url:
        langs.append("C++")
    if has_toml or has_proto:
        langs.append("Rust")
    vs_langs = "/".join(langs) if langs else "rivals"
    only_json = has_json and not (has_toml or has_md or has_proto or has_float or has_url)
    subject = "JSON (std.json)" if only_json else "Stdlib & pkg/"

    q_max = max(q_faster) if q_faster else None
    dc_max = max(dc_faster) if dc_faster else None
    if q_max is not None and dc_max is not None and dc_max > q_max:
        title = f"{subject} in Blood {rc.version}: up to {q_max:.2f}× qualified ({dc_max:.2f}× dir-consistent)"
    elif q_max is not None:
        title = f"{subject} in Blood {rc.version}: up to {q_max:.2f}× qualified vs {vs_langs}"
    elif dc_max is not None:
        title = f"{subject} in Blood {rc.version}: up to {dc_max:.2f}× dir-consistent vs {vs_langs}"
    else:
        title = f"{subject} in Blood {rc.version} vs {vs_langs}"

    all_pub = all(w.get("contract_ok") is True for _, w in plotted)
    all_dc_pub = all(w.get("contract_ok") is True for _, w in plotted if w.get("outcome") == "direction-consistent")
    below = sorted(((d["label"], d["value"]) for d, _ in plotted if d["value"] < 1.0), key=lambda x: (x[1], x[0]))
    if below:
        grouped: dict[str, list[str]] = {}
        for lbl, _ in below:
            parts = lbl.split(" ")
            grp = " ".join(parts[:2]) if len(parts) >= 3 else parts[0]
            rest = " ".join(parts[len(grp.split(" ")) :])
            grouped.setdefault(grp, []).append(rest or lbl)
        loss_items = [f"{g} {'/'.join(rs)}" if rs != [g] else g for g, rs in grouped.items()]
        loss_word = "loss" if len(below) == 1 else "losses"
        loss_clause = f" Includes {len(below)} {loss_word}."
        loss_src = f" · losses: {', '.join(loss_items)}"
    else:
        loss_clause = ""
        loss_src = ""
    star_clause = " `*` = scope/no-verify/splice." if any("*" in d["label"] for d, _ in plotted) else ""
    present = [
        s for s, flag in (
            ("toml", has_toml), ("markdown", has_md), ("proto", has_proto),
            ("json", has_json), ("float-parse", has_float), ("url-parse", has_url),
        ) if flag and rc.exists(f"{s}.json")
    ]
    src_files = f"{present[0]}.json" if len(present) == 1 else f"{{{','.join(present)}}}.json"
    toml_src = (
        f" · TOML 1.0 (Spec.V1_0; {'Vec<Entry> vs DeTable Cow<str>/BTreeMap' if toml_uses_detable else 'Vec<Entry> vs BTreeMap<String, Value>'})"
        if has_toml else ""
    )
    json_src = " · shared-VM exploratory; simdjson icelake disabled" if only_json else ""
    spec = base(
        title=title,
        kicker=f"{'std.json' if only_json else 'stdlib & pkg/'} · blood {rc.version} {'config-ok (shared VM, expl.) ' if all_pub else ''}receipts",
        subtitle=f"--lto=thin (LLVM -O3); > **1.0×** faster.{loss_clause}{splice_clause}{star_clause}",
        source=f"Source: {rc.dir.relative_to(rc.root)}/{src_files}{toml_src}{json_src}{splice_src}{loss_src}",
    )
    legend = [
        {"label": "Qualified faster", "tone": "good"},
        {"label": "Dir-consistent" + ("" if all_dc_pub else " (expl.)"), "tone": "accent"},
        {"label": "Dir-consistent, scope*", "tone": "violet"},
        {"label": "Inconclusive / prov.", "tone": "neutral"},
        {"label": "Slower / <0.95×", "tone": "warn"},
    ]
    panels_row = []
    if left:
        left_sub_bits = []
        if has_toml:
            left_sub_bits.append("TOML 1.0 DOM parse / CST edit vs Rust")
        if has_md:
            left_sub_bits.append("Markdown vs C md4c")
        panels_row.append(
            {
                "type": "hbar",
                "title": "Document & config formats (" + ", ".join(x for x, f in (("pkg/toml", has_toml), ("pkg/md", has_md)) if f) + ")",
                "subtitle": "; ".join(left_sub_bits) + ".",
                "legend": legend,
                "data": left,
                "thresholds": [{"value": 1, "label": "1.0×", "tone": "neutral"}],
            }
        )
    if right:
        right_sub_bits = []
        if has_proto:
            right_sub_bits.append("Proto3 vs Rust prost")
        if has_json:
            right_sub_bits.append("JSON vs yyjson (C) / simdjson OD (C++)")
        if has_url or has_float:
            right_sub_bits.append("/".join(x for x, f in (("URL", has_url), ("float", has_float)) if f) + " vs C++")
        right_title = "JSON parsing (std.json)" if only_json else "Wire, JSON & scalar parsing (std/*, pkg/proto)"
        panels_row.append(
            {
                "type": "hbar",
                "title": right_title,
                "subtitle": "; ".join(right_sub_bits) + ".",
                **({} if panels_row else {"legend": legend}),
                "data": right,
                "thresholds": [{"value": 1, "label": "1.0×", "tone": "neutral"}],
            }
        )
    spec["panels"] = panels_row
    return spec


# ---------- 05 footprint ----------


def chart_footprint(rc: Receipts, post: dict[str, Any] | None) -> dict[str, Any] | None:
    bin_rows: list[tuple[str, float, float]] = []
    rss_rows: list[tuple[str, list[float]]] = []
    src_files: list[str] = []

    if rc.exists("svg-render.json"):
        sv = rc.load("svg-render.json")
        src_files.append("svg-render")
        bin_rows.append(("SVG renderer", gen_site.svg_binary_bytes(sv, "resvg"), gen_site.svg_binary_bytes(sv, "bsvg-thinlto")))

        def svg_rss(key: str) -> list[float]:
            v = sv["summary"][key]["variants"]
            return [mib(v["resvg"]["peak_rss_mib"]), mib(v["bsvg-thinlto-l6"]["peak_rss_mib"])]

        rss_rows.append(("5,000 curves", svg_rss("curves-stress")))
        rss_rows.append(("Tiger 1024²", svg_rss("tiger-1024")))

    bstb_sub = ""
    if rc.exists("tree-sitter.json"):
        ts = rc.load("tree-sitter.json")
        src_files.append("tree-sitter")
        bsitter = ts_binary_bytes(ts, "bsitter-thin")
        bin_rows.append(("tree-sitter C", ts_binary_bytes(ts, "ts_c"), bsitter))
        bin_rows.append(("tree-sitter JS", ts_binary_bytes(ts, "ts_js"), bsitter))
        bin_rows.append(("tree-sitter JSON", ts_binary_bytes(ts, "ts_json"), bsitter))
        blood_c = ["blood-bsitter-rel", "blood-bsitter-o3", "blood-bsitter-thin"]
        c_c = ["c-libtree-sitter", "c-libtree-sitter-lto", "c-libtree-sitter-lto-mimalloc", "c-libtree-sitter-lto-bump"]

        def ts_rss(key: str) -> list[float]:
            doc = ts["suites"][key]
            names = {r["name"] for r in doc["results"]}
            ca = [n for n in c_c if n in names]
            ba = [n for n in blood_c if n in names]
            return [mib(bb_rss(doc, fastest(doc, ca))), mib(bb_rss(doc, fastest(doc, ba)))]

        rss_rows.insert(0, ("JSON inc · 20k", ts_rss("json_inc_1byte_20000x")))
        rss_rows.append(("JS inc · 10k", ts_rss("js_inc_1byte_10000x")))
        rss_rows.append(("JSON fresh", ts_rss("json_fresh_1mb_10x")))
        rss_rows.append(("JS fresh corpus", ts_rss("js_fresh_corpus_5x")))
        bstb = ts["upstream"]
        bstb_sub = (
            f"bsitter is one binary for every grammar and loads compact .bstb tables at startup "
            f"(C {bstb['tree-sitter-c']['bstb_bytes'] / 1024:.0f} KiB, JS {bstb['tree-sitter-javascript']['bstb_bytes'] / 1024:.0f} KiB); "
            "libtree-sitter compiles one grammar in."
        )

    if rc.exists("ninja.json"):
        nj = rc.load("ninja.json")
        src_files.append("ninja")
        n50 = nj["runs"]["50k_targets_all"]
        bin_rows.append(("ninja", gen_site.bbench_row(n50, "ninja")["binary"]["stripped_bytes"], gen_site.bbench_row(n50, "bninja-thin")["binary"]["stripped_bytes"]))

    if rc.exists("toml.json"):
        tb = (rc.load("toml.json").get("binary_sizes") or {})
        toml_bin_key = "rtoml12-detable-thin" if "rtoml12-detable-thin" in tb else "rtoml12-thin"
        if toml_bin_key in tb and "toml-blood-thin" in tb:
            src_files.append("toml")
            bin_rows.append(("TOML parser", tb[toml_bin_key]["stripped_bytes"], tb["toml-blood-thin"]["stripped_bytes"]))

    if rc.exists("proto.json"):
        pb = (rc.load("proto.json").get("binary_sizes") or {})
        if "proto-rust" in pb and "proto-blood-thin" in pb:
            src_files.append("proto")
            bin_rows.append(("Protobuf codec", pb["proto-rust"]["stripped_bytes"], pb["proto-blood-thin"]["stripped_bytes"]))

    if rc.exists("temporal-mini.json"):
        tm = rc.load("temporal-mini.json")
        src_files.append("temporal-mini")
        tmv = tm["summary"]["seq3-in-mem-50k"]["variants"]
        tm_best = min(["blood-release", "blood-release-thin"], key=lambda n: tmv[n]["median_ms"])
        rss_rows.append(("Temporal WAL", [mib(tmv["go"]["peak_rss_mib"]), mib(tmv[tm_best]["peak_rss_mib"])]))

    wg_src = ""
    if post is not None:
        wg = post["benchmarks"]["wireguard"]["workload_1420"]["key_comparisons"]["main_rel_vs_c_openssl"]["peak_rss_mib"]
        rss_rows.append(("WireGuard", [mib(wg["before"]), mib(wg["after"])]))
        wg_src = f", {rc.post_path.relative_to(rc.root)} (WireGuard, main std/ vs OpenSSL)"
    elif rc.exists("wireguard.json"):
        wgd = rc.load("wireguard.json")
        wb_name = gen_site.bbench_row_name(wgd, [f"blood-{rc.version}-thin-lto", f"blood-{rc.version}-release"])
        rss_rows.append(("WireGuard", [mib(bb_rss(wgd, "c-clang18-openssl3")), mib(bb_rss(wgd, wb_name))]))
        src_files.append("wireguard")

    if not bin_rows and not rss_rows:
        return None
    bins = [{"label": lbl, "values": [kib(r), kib(b)]} for lbl, r, b in bin_rows]
    rss = [{"label": lbl, "values": v} for lbl, v in rss_rows]
    spec = base(
        title="Small static footprint; fresh tree-sitter parses still use more memory",
        kicker="Binary size & peak memory",
        subtitle=bstb_sub or f"Stripped binary size and peak RSS across Blood {rc.version} and primary rivals.",
        source=(
            f"Source: {rc.dir.relative_to(rc.root)}/{{{','.join(src_files)}}}.json{wg_src} "
            "· stripped bytes, peak RSS (bsvg-thinlto L6 for SVG)"
        ),
    )
    spec["panels"] = [
        [
            {
                "type": "hbar",
                "title": "Stripped binary size",
                "subtitle": "Lower is better.",
                "series": [{"name": "Rival", "tone": "neutral"}, {"name": "Blood", "tone": "accent"}],
                "format": {"suffix": " KiB", "decimals": 0},
                "better": "lower",
                "delta": "pct",
                "deltaLabel": "Blood vs rival",
                "data": bins,
            },
            {
                "type": "hbar",
                "title": "Peak RSS",
                "subtitle": "Rivals: C, Rust, Go, OpenSSL. Lower is better.",
                "series": [{"name": "Rival", "tone": "neutral"}, {"name": "Blood", "tone": "accent"}],
                "format": {"suffix": " MiB", "decimals": 1},
                "better": "lower",
                "delta": "pct",
                "deltaLabel": "Blood vs rival",
                "data": rss,
            },
        ]
    ]
    return spec


# ---------- 06 honest gaps ----------


def chart_gaps(
    rc: Receipts,
    workloads: list[dict[str, Any]],
    _headlines: list[dict[str, Any]] | None = None,
    _post: dict[str, Any] | None = None,
) -> dict[str, Any]:
    seen_ids: set[str] = set()
    seen_labels: set[str] = set()
    rows: list[tuple[float, str, str, str]] = []
    for w in workloads:
        if w.get("status") != "measured":
            continue
        sp = w.get("speedup")
        if sp is None or sp >= 1.0:
            continue
        wid = str(w.get("id") or "")
        if wid and wid in seen_ids:
            continue
        if wid:
            seen_ids.add(wid)
        oc = str(w.get("outcome") or "")
        odir = str(w.get("direction") or "")
        if oc == "slower" or (oc == "direction-consistent" and odir == "slower") or sp < NEAR_PARITY:
            tone = "warn"
        elif oc in ("inconclusive", "unqualified"):
            tone = "neutral"
        else:
            tone = "accent"
        lbl = str(w.get("name") or wid or "n/a").strip()
        if lbl in seen_labels and wid:
            lbl = f"{lbl} [{wid}]"
        seen_labels.add(lbl)
        rival = str(w.get("rival_label") or "").strip() or "n/a"
        b_v = re.sub(r"\s*\(.*\)$", "", str(w.get("blood_val") or "")).strip()
        r_v = re.sub(r"\s*\(.*\)$", "", str(w.get("rival_val") or "")).strip()
        b_v = b_v if b_v and b_v != "—" else "n/a"
        r_v = r_v if r_v and r_v != "—" else "n/a"
        if oc == "slower":
            oc_tag = " · slower"
        elif oc == "direction-consistent":
            oc_tag = " · dir-cons." if w.get("contract_ok") is True else " · expl."
        elif oc == "inconclusive":
            oc_tag = " · incl."
        elif oc == "unqualified":
            oc_tag = " · prov."
        else:
            oc_tag = ""
        note = f"vs {rival} · {b_v} vs {r_v}{oc_tag}"
        rows.append((float(sp), lbl, tone, note))

    # Sort worst-first (ascending speedup); cap only above MAX_GAPS with explicit N-of-M disclosure.
    rows.sort(key=lambda r: (r[0], r[1]))
    n_ingested = sum(1 for w in workloads if w.get("status") == "measured")
    total = len(rows)
    shown = rows[:MAX_GAPS] if total > MAX_GAPS else rows
    if total > MAX_GAPS:
        coverage = f"Showing {len(shown)} of {total} strictly < 1.0× ingested rows (of {n_ingested} measured; other on-disk receipts may also have < 1.0× pairs)"
    else:
        coverage = f"{total} of {n_ingested} ingested Blood {rc.version} rows < 1.0× (other on-disk receipts may also have < 1.0× pairs)"
    data = [{"label": lbl, "value": r4(v), "valueLabel": fx(v), "tone": tone, "note": note} for v, lbl, tone, note in shown]
    spec = base(
        title="Where Blood still trails (strictly < 1.0×)",
        kicker="Honest gaps",
        subtitle=f"Rival median ÷ Blood median, sorted worst-first. {coverage}.",
        source=f"Source: {rc.dir.relative_to(rc.root)}/*.json (ingested rows) · {coverage}",
    )
    spec.update(
        {
            "type": "hbar",
            "max": 1.0,
            "track": True,
            "thresholds": [{"value": 1.0, "label": "1.0× parity", "tone": "neutral"}],
            "data": data,
        }
    )
    return spec


# ---------- 07 release velocity (0.0.12 -> current) ----------


def chart_velocity(rc: Receipts) -> dict[str, Any] | None:
    base_ver = "0.0.12"
    if rc.version == base_ver:
        return None
    base_dir = rc.root / "results" / f"v{base_ver}"
    if not base_dir.exists():
        return None

    def _get(d: pathlib.Path, fn: str, path: tuple[str, ...]) -> dict[str, Any] | None:
        p = d / fn
        if not p.exists():
            return None
        obj = gen_site.load_json(p)
        for k in path:
            if not isinstance(obj, dict) or k not in obj:
                return None
            obj = obj[k]
        return obj if isinstance(obj, dict) else None

    # Left panel: raw wall-clock ms (v0.0.12 -> v<version>) on matched Blood variants.
    wall_defs = [
        ("WireGuard (thin-lto)", "wireguard.json", (), f"blood-{base_ver}-thin-lto", f"blood-{rc.version}-thin-lto"),
        ("WireGuard (release)", "wireguard.json", (), f"blood-{base_ver}-release", f"blood-{rc.version}-release"),
        ("Temporal seq10 (thin)", "temporal-mini.json", ("workloads", "seq10-in-mem-50k"), "blood-release-thin", "blood-release-thin"),
        ("Temporal replay (thin)", "temporal-mini.json", ("workloads", "seq3-replay-50k"), "blood-release-thin", "blood-release-thin"),
        ("Temporal WAL (thin)", "temporal-mini.json", ("workloads", "seq3-in-mem-50k"), "blood-release-thin", "blood-release-thin"),
        ("rapidhash 256 B (thin)", "smhasher3-hash-256b.json", (), "blood-thinlto", "blood-thinlto"),
    ]
    matched_contracts: dict[tuple[str, tuple[str, ...]], tuple[bool, bool]] = {}

    def _contract_tag(fn: str, path: tuple[str, ...], d12: dict[str, Any], dc: dict[str, Any]) -> str:
        ok12, _ = gen_site.contract_status(d12)
        okc, _ = gen_site.contract_status(dc)
        matched_contracts[(fn, path)] = (ok12, okc)
        t12 = "cfg" if ok12 else "expl"
        tc = "cfg" if okc else "expl"
        return f"[{t12}]" if okc else f"[{t12}→{tc}]"

    wall_data = []
    wall_ratios = []
    for lbl, fn, path, k12, kcur in wall_defs:
        d12 = _get(base_dir, fn, path)
        dc = _get(rc.dir, fn, path)
        if not d12 or not dc:
            continue
        try:
            m12 = bb_ms(d12, k12)
            mc = bb_ms(dc, kcur)
        except KeyError:
            continue
        tag = _contract_tag(fn, path, d12, dc)
        wall_data.append({"label": f"{lbl} {tag}", "values": [round(m12, 1), round(mc, 1)]})
        wall_ratios.append((lbl, m12, mc, m12 / mc))

    # Right panel: strictly same-session speedup vs rival (rival ÷ Blood) in each release (normalizes VM host drift).
    rel_defs = [
        ("WireGuard vs OpenSSL", "wireguard.json", (), f"blood-{base_ver}-thin-lto", f"blood-{rc.version}-thin-lto", "c-clang18-openssl3"),
        ("WireGuard vs Go", "wireguard.json", (), f"blood-{base_ver}-thin-lto", f"blood-{rc.version}-thin-lto", "go-1.27-xcrypto"),
        ("Temporal seq10 vs Go", "temporal-mini.json", ("workloads", "seq10-in-mem-50k"), "blood-release-thin", "blood-release-thin", "go"),
        ("Temporal WAL vs Go", "temporal-mini.json", ("workloads", "seq3-in-mem-50k"), "blood-release-thin", "blood-release-thin", "go"),
        ("rapidhash 256 B vs C", "smhasher3-hash-256b.json", (), "blood-thinlto", "blood-thinlto", "c-O3"),
        ("rapidhash 64 MiB vs C", "smhasher3-hash-64mib.json", (), "blood-thinlto", "blood-thinlto", "c-O3"),
        ("svg Tiger L6 vs resvg", "svg-render.json", ("raw_bbench", "tiger-1024"), "bsvg-thinlto-l6", "bsvg-thinlto-l6", "resvg"),
        ("wasm-opt XL vs tools", "wasm-opt.json", ("suites", "validate_xl"), "bwasmopt-thinlto", "bwasmopt-thinlto", "wasm-tools-mt"),
        ("float vs fast_float", "float-parse.json", (), f"blood-{base_ver} (release+thin)", f"blood-{rc.version} (release+thin)", "fast_float v9.0.1 (stream)"),
    ]
    rel_data = []
    rel_ratios = []
    for lbl, fn, path, k12, kcur, rkey in rel_defs:
        d12 = _get(base_dir, fn, path)
        dc = _get(rc.dir, fn, path)
        if not d12 or not dc:
            continue
        try:
            sp12 = bb_ms(d12, rkey) / bb_ms(d12, k12)
            spc = bb_ms(dc, rkey) / bb_ms(dc, kcur)
        except KeyError:
            continue
        tag = _contract_tag(fn, path, d12, dc)
        rel_data.append({"label": f"{lbl} {tag}", "values": [round(sp12, 2), round(spc, 2)]})
        rel_ratios.append((lbl, sp12, spc, spc / sp12))

    if not wall_data or not rel_data:
        return None
    n_matched = len(matched_contracts)
    base_pub = sum(1 for ok12, _ in matched_contracts.values() if ok12)
    base_expl = n_matched - base_pub
    cur_pub = sum(1 for _, okc in matched_contracts.values() if okc)
    cur_expl = n_matched - cur_pub
    top_lbl, top_12, top_c, raw_max = max(wall_ratios, key=lambda x: x[3])
    rel_top_lbl, rel_12, rel_c, rel_max = max(rel_ratios, key=lambda x: x[3])
    rel_min = min(x[3] for x in rel_ratios)
    tag_legend = f"Tags: v{base_ver} contract." if cur_expl == 0 else f"Tags: v{base_ver}→v{rc.version} contract."
    spec = base(
        title=f"Release velocity ({base_ver} → {rc.version}): up to {rel_max:.2f}× same-session ratio gain ({raw_max:.2f}× cross-session raw ms)",
        kicker=f"cross-release delta · v{base_ver} ({base_pub}/{n_matched} cfg) → v{rc.version} ({cur_pub}/{n_matched} cfg)",
        subtitle=(
            f"Ratio change **{rel_min:.2f}–{rel_max:.2f}×**; raw ms max {top_lbl} **{top_12:.0f}→{top_c:.0f} ms** ({raw_max:.2f}×). "
            f"Matched: v{base_ver} {base_pub}/{n_matched} contract-complete ({base_expl} relaxed), "
            f"v{rc.version} {cur_pub}/{n_matched} contract-complete ({cur_expl} relaxed, shared VM). {tag_legend}"
        ),
        source=(
            f"Source: results/v{base_ver}/ ({base_pub}/{n_matched} cfg, {base_expl} expl) vs "
            f"{rc.dir.relative_to(rc.root)}/ ({cur_pub}/{n_matched} cfg, {cur_expl} expl) · "
            f"max ratio gain: {rel_top_lbl} {rel_12:.2f}× → {rel_c:.2f}×; right panel uses thin-LTO Blood builds · [cfg]/[expl] = 4-field config gates"
        ),
    )
    spec["panels"] = [
        [
            {
                "type": "hbar",
                "mode": "dumbbell",
                "title": f"Wall time: v{base_ver} → v{rc.version}",
                "subtitle": "Matched Blood variants (cross-session ms). Lower is better.",
                "series": [
                    {"name": f"v{base_ver} ({base_pub}/{n_matched} cfg)", "tone": "neutral"},
                    {"name": f"v{rc.version} ({cur_pub}/{n_matched} cfg)", "tone": "good"},
                ],
                "unit": "ms",
                "better": "lower",
                "delta": "pct",
                "data": wall_data,
            },
            {
                "type": "hbar",
                "mode": "dumbbell",
                "title": f"Same-session ratio vs rival: v{base_ver} → v{rc.version}",
                "subtitle": "Rival ÷ Blood within each session (cancels host drift). Higher is better.",
                "series": [
                    {"name": f"v{base_ver} ({base_pub}/{n_matched} cfg)", "tone": "neutral"},
                    {"name": f"v{rc.version} ({cur_pub}/{n_matched} cfg)", "tone": "accent"},
                ],
                "format": {"suffix": "×", "decimals": 2},
                "better": "higher",
                "delta": "pct",
                "data": rel_data,
            },
        ]
    ]
    return spec


# ---------- driver ----------


def build_specs(root: pathlib.Path, version: str) -> dict[str, dict[str, Any]]:
    rc = Receipts(root, version)
    post = rc.post()
    headlines, workloads, meta = gen_site.parse_all(root, version)
    raw: dict[str, dict[str, Any] | None] = {
        "01-scoreboard": chart_scoreboard(headlines, workloads, meta),
        "02-tree-sitter": chart_tree_sitter(rc),
        "03-svg-render": chart_svg(rc),
        "04-stdlib-wins": chart_stdlib(rc, post, workloads),
        "05-footprint": chart_footprint(rc, post),
        "06-honest-gaps": chart_gaps(rc, workloads, headlines, post),
        "07-release-velocity": chart_velocity(rc),
    }
    return {k: v for k, v in raw.items() if v is not None}


def dump(spec: dict[str, Any]) -> str:
    return json.dumps(spec, indent=2, ensure_ascii=False) + "\n"


def find_chart(explicit: str | None) -> str | None:
    cand = explicit or os.environ.get("CHART_BIN") or "chart"
    resolved = shutil.which(cand)
    if resolved:
        return resolved
    p = pathlib.Path(cand).expanduser()
    if p.is_file() and os.access(p, os.X_OK):
        return str(p)
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate site/charts/*.json specs (and PNGs) from benchmark receipts.")
    ap.add_argument("--root", type=pathlib.Path, default=REPO_ROOT, help="Repository root directory")
    ap.add_argument(
        "--version",
        default=None,
        help="Blood receipts version override (default: workspace.blood toolchain if results exist, else latest results/vX.Y.Z)",
    )
    ap.add_argument("--chart", default=None, help="Path to the `chart` CLI (else $CHART_BIN, else `chart` on PATH)")
    ap.add_argument("--render", action="store_true", help="Render PNGs (implied by --chart or $CHART_BIN)")
    ap.add_argument("--check", action="store_true", help="Exit non-zero if committed specs are out of date")
    args = ap.parse_args()

    root = args.root.resolve()
    version = (args.version or gen_site.default_receipts_version(root)).strip()
    out_dir = root / "site" / "charts"
    specs = build_specs(root, version)

    if args.check:
        stale = [n for n, s in specs.items() if not (out_dir / f"{n}.json").exists() or (out_dir / f"{n}.json").read_text(encoding="utf-8") != dump(s)]
        missing_png = [n for n in specs if not (out_dir / f"{n}.png").exists()]
        if stale or missing_png:
            if stale:
                print(f"Out of date specs: {', '.join(stale)}. Run: python3 harness/gen_charts.py --render", file=sys.stderr)
            if missing_png:
                print(f"Missing PNGs: {', '.join(missing_png)}. Run: python3 harness/gen_charts.py --render", file=sys.stderr)
            return 1
        print(f"OK: {len(specs)} chart specs match receipts.")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    for name, spec in specs.items():
        (out_dir / f"{name}.json").write_text(dump(spec), encoding="utf-8")
    print(f"Wrote {len(specs)} specs to {out_dir.relative_to(root)}/")

    chart = find_chart(args.chart)
    render = args.render or args.chart is not None or bool(os.environ.get("CHART_BIN"))
    if not render:
        return 0
    if not chart:
        print(
            "No executable `chart` CLI found (pass --chart PATH, set CHART_BIN, or put `chart` on PATH). "
            "JSON chart specs were already written above; PNG rendering is optional.",
            file=sys.stderr,
        )
        return 2
    failures = 0
    warnings = 0
    for name in specs:
        spec_path = out_dir / f"{name}.json"
        png_path = out_dir / f"{name}.png"
        proc = subprocess.run(
            [chart, "render", str(spec_path), "-o", str(png_path), *RENDER_FLAGS],
            capture_output=True,
            text=True,
        )
        # chart always ends with a reminder to look at the PNG; that is advice, not a spec warning.
        err = "\n".join(ln for ln in proc.stderr.splitlines() if ln.strip() and ln.strip() != "Look at the PNG before sharing it.")
        if proc.returncode != 0:
            failures += 1
            print(f"FAIL {name}: exit {proc.returncode}\n{err}", file=sys.stderr)
            continue
        if err:
            warnings += len(err.splitlines())
            print(f"WARN {name}:\n{err}", file=sys.stderr)
        else:
            print(f"rendered {png_path.relative_to(root)}")
    if failures:
        return 1
    print(f"{len(specs)} charts rendered, {warnings} warning line(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())