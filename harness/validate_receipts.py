#!/usr/bin/env python3
"""Validate committed benchmark receipts, generated charts, and parity/inventory invariants.

Zero external dependencies (Python 3 stdlib only). Fails (exit 1) on broken JSON,
non-finite constants (NaN/Infinity), chart invariants, parity-labeling invariants, or
unaccounted suite receipts. Prints a summary table of contract-complete (shared VM) vs relaxed
deduplicated bbench.v1 receipts and warns cleanly on exploratory receipts so existing
captures do not block CI.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import gen_site  # noqa: E402

REPO_ROOT = HERE.parent
REQUIRED_ON_DISK_SUITES = ("parquet", "pdf-toolkit", "zoekt")
# Optional allowlist of public-scoreboard suites backed by a pinned private repo
# (their private repository owner slug remains forbidden dynamically).
PUBLIC_SCOREBOARD_PRIVATE_WRAPPERS: frozenset[str] = frozenset()
PRIVATE_STANDALONE_SUITES: tuple[str, ...] = ()
PUBLIC_REPO_OWNERS = frozenset({"anomalyco"})
BLOOD_LANGUAGE_REPOS = frozenset(
    {
        "",
        "anomalyco/blood",
        "https://github.com/anomalyco/blood",
    }
)


def _github_owner(repo_lower: str) -> str:
    m = re.match(r"^(?:https?://github\.com/|git@github\.com:)?([^/:]+)/[^/]+$", repo_lower)
    return m.group(1) if m else ""


def _is_private_visibility(value: Any) -> bool:
    vis = str(value or "").strip().lower()
    return vis == "private" or vis.startswith("private ") or vis.startswith("private(")


def _normalize_repo(value: Any) -> str:
    repo = str(value or "").strip().rstrip("/")
    if repo.endswith(".git"):
        repo = repo[:-4]
    return repo


def collect_private_standalone_tokens(
    root: pathlib.Path, receipt_files: list[pathlib.Path]
) -> dict[str, str]:
    """Return forbidden standalone-private identifiers -> reason mapping.

    Excludes `anomalyco/blood` language-repo wrappers and explicitly listed public-scoreboard
    wrappers in `PUBLIC_SCOREBOARD_PRIVATE_WRAPPERS`, while blocking all standalone `source.visibility == "private"` receipts
    (suite stem, repository URL, and non-public repository owner slug) not in the allowlist.
    """
    forbidden: dict[str, str] = {}
    for name in PRIVATE_STANDALONE_SUITES:
        forbidden[name] = "standalone private repository receipt"

    for path in receipt_files:
        doc = load_strict(path)
        if not isinstance(doc, dict):
            continue
        source = doc.get("source")
        if not isinstance(source, dict):
            continue
        repo = _normalize_repo(source.get("repo"))
        repo_lower = repo.lower()
        is_blood_repo = repo_lower in BLOOD_LANGUAGE_REPOS
        is_private = _is_private_visibility(source.get("visibility"))
        if not is_private or is_blood_repo:
            continue
        owner = _github_owner(repo_lower)
        if owner and owner not in PUBLIC_REPO_OWNERS:
            forbidden.setdefault(owner, "private standalone repository owner")
        stem = path.stem
        if stem in PUBLIC_SCOREBOARD_PRIVATE_WRAPPERS:
            continue
        rel = path.relative_to(root).as_posix()
        reason = f"private standalone receipt {rel} ({repo or 'source.visibility=private'})"
        forbidden.setdefault(stem, reason)
        if repo:
            forbidden.setdefault(repo, reason)
    return forbidden


def _reject_constant(token: str) -> Any:
    raise ValueError(f"disallowed JSON constant: {token!r}")


CHART_BY_RECEIPT = {
    "tree-sitter": "02-tree-sitter",
    "svg-render": "03-svg-render",
}


def load_strict(path: pathlib.Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)


def _iter_inconclusive_rows(inc: Any) -> list[dict[str, Any]]:
    if isinstance(inc, list):
        return [r for r in inc if isinstance(r, dict)]
    if isinstance(inc, dict):
        rows: list[dict[str, Any]] = []
        for val in inc.values():
            if isinstance(val, list):
                rows.extend(r for r in val if isinstance(r, dict))
            elif isinstance(val, dict):
                rows.append(val)
        return rows
    return []


def _title_speedup_tokens(title: str) -> list[str]:
    tokens: list[str] = []
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:[–-]\s*(\d+(?:\.\d+)?)\s*)?[x×]", title):
        tokens.append(m.group(1))
        if m.group(2):
            tokens.append(m.group(2))
    return tokens


def check_inconclusive_title(title: str, headline: dict[str, Any], *, label: str) -> list[str]:
    """Verify title does not quote any ratio in headline['inconclusive_rows'] (version-independent)."""
    rows = _iter_inconclusive_rows(headline.get("inconclusive_rows"))
    if not rows:
        return []
    tokens = _title_speedup_tokens(title)
    if not tokens:
        return []
    errs: list[str] = []
    for tok in tokens:
        prec = len(tok.split(".")[1]) if "." in tok else 0
        val = float(tok)
        tol = 0.5 * (10.0 ** -prec) + 1e-12 if prec >= 1 else 0.0
        for row in rows:
            ratio = row.get("ratio")
            if not isinstance(ratio, (int, float)):
                continue
            r_val = float(ratio)
            if (prec >= 1 and abs(r_val - val) <= tol) or (prec == 0 and r_val == val):
                who = "/".join(str(x) for x in (row.get("suite"), row.get("name")) if x) or "row"
                reason = row.get("reason") or "Inconclusive"
                errs.append(
                    f"{label} title {title!r} quotes inconclusive speedup {tok}× "
                    f"({who}, ratio={ratio}, reason={reason})."
                )
    return errs


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate receipts, charts, parity, and CI coverage.")
    ap.add_argument("--root", type=pathlib.Path, default=REPO_ROOT, help="Repository root directory")
    ap.add_argument(
        "--version",
        default=None,
        help="Blood receipts version override (default: workspace.blood toolchain if results exist, else latest results/vX.Y.Z)",
    )
    args = ap.parse_args()

    root = args.root.resolve()
    ver_file = root / "workspace.blood"
    pinned_version = gen_site.read_toolchain_version(root) if ver_file.exists() else (args.version or "").strip()
    default_version = gen_site.default_receipts_version(root) if ver_file.exists() else pinned_version
    version = (args.version or default_version).strip()
    res_root = root / "results"
    res_dir = res_root / f"v{version}"
    charts_dir = root / "site" / "charts"

    errors: list[str] = []
    warnings: list[str] = []

    # 1. Strict JSON parse (no NaN / Infinity) for every file under results/ and site/charts/.
    receipt_files = sorted(res_root.rglob("*.json"))
    if not receipt_files:
        errors.append("No JSON receipts found under results/.")
    for path in receipt_files:
        try:
            load_strict(path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"Invalid JSON in {path.relative_to(root)}: {exc}")

    chart_files = sorted(charts_dir.glob("*.json")) if charts_dir.exists() else []
    for path in chart_files:
        try:
            load_strict(path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"Invalid chart JSON in {path.relative_to(root)}: {exc}")

    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    # Load chart specs from disk when pinned to `version`; otherwise build in memory so
    # `--version <older>` validates that release's specs without altering committed files.
    charts_on_disk_match = version == default_version
    if not charts_on_disk_match and (charts_dir / "01-scoreboard.json").exists():
        sb_disk = load_strict(charts_dir / "01-scoreboard.json")
        if f"blood {version}" in str(sb_disk.get("kicker") or "").lower():
            charts_on_disk_match = True
    if charts_on_disk_match:
        specs: dict[str, dict[str, Any]] = {p.stem: load_strict(p) for p in chart_files}
        chart_label = lambda name: f"site/charts/{name}.json"  # noqa: E731
    else:
        import gen_charts  # noqa: E402

        specs = gen_charts.build_specs(root, version)
        chart_label = lambda name: f"in-memory chart {name}.json (v{version})"  # noqa: E731
        print(f"Note: committed site/charts/ is pinned to v{default_version}; validating in-memory specs for v{version}.")

    # 2. Chart 06 invariant: zero rows with value >= 1.0.
    gaps = specs.get("06-honest-gaps")
    if gaps is None:
        errors.append(f"Missing {chart_label('06-honest-gaps')}.")
    else:
        bad_rows = [r for r in gaps.get("data", []) if not isinstance(r.get("value"), (int, float)) or r["value"] >= 1.0]
        if bad_rows:
            errors.append(
                f"{chart_label('06-honest-gaps')} contains {len(bad_rows)} row(s) with ratio >= 1.0: "
                + ", ".join(f"{r.get('label')}={r.get('value')}" for r in bad_rows)
            )

    # 3. Chart 02 & version-independent inconclusive-title invariants.
    ts_chart = specs.get("02-tree-sitter")
    ts_rec_path = res_dir / "tree-sitter.json"
    if ts_chart is not None and ts_rec_path.exists():
        ts_rec = load_strict(ts_rec_path)
        ts_hl = ts_rec.get("headline") or {}
        ts_title = str(ts_chart.get("title") or "")
        plotted_vals = [
            float(row["value"])
            for row in (ts_chart.get("panels") or [[{}]])[0][0].get("data", [])
            if isinstance(row.get("value"), (int, float))
        ]
        if ts_hl.get("conclusive_only") and plotted_vals:
            lo, hi = min(plotted_vals), max(plotted_vals)
            plotted_range = f"{lo:.2f}–{hi:.2f}×" if f"{lo:.2f}" != f"{hi:.2f}" else f"{lo:.2f}×"
            if plotted_range not in ts_title:
                errors.append(
                    f"{chart_label('02-tree-sitter')} title {ts_title!r} does not match plotted conclusive range {plotted_range!r}."
                )

    # Whenever any receipt headline has `inconclusive_rows` (regardless of version or conclusive_only),
    # verify no matching chart headline title quotes those inconclusive speedups.
    for rec_path in sorted(res_dir.glob("*.json")) if res_dir.exists() else []:
        rec = load_strict(rec_path)
        hl = rec.get("headline") if isinstance(rec, dict) else None
        if not isinstance(hl, dict) or not hl.get("inconclusive_rows"):
            continue
        matched_charts: set[str] = set()
        mapped = CHART_BY_RECEIPT.get(rec_path.stem)
        if mapped and mapped in specs:
            matched_charts.add(mapped)
        stem_pat = re.compile(rf"\b{re.escape(rec_path.stem)}\b")
        for cname, cspec in specs.items():
            if stem_pat.search(str(cspec.get("source") or "")):
                matched_charts.add(cname)
        for cname in sorted(matched_charts):
            errors.extend(
                check_inconclusive_title(str(specs[cname].get("title") or ""), hl, label=chart_label(cname))
            )

    # 4. Parse site model and check parity & inventory invariants.
    headlines, workloads, meta = gen_site.parse_all(root, version)
    by_suite = {h["suite"]: h for h in headlines}

    lossless = res_dir / "lossless.json"
    if lossless.exists():
        data = load_strict(lossless)
        if data.get("schema") == "lossless.v1":
            entry = by_suite.get("lossless", {})
            if entry.get("status") != "on_disk" or entry.get("speedup") is not None:
                errors.append("Exploratory codec trials must stay outside the release rankings.")
            loads = [max(row["paired_load_1m"] + row["control_load_1m"]) for row in data["rows"]]
            if not loads or entry.get("suite_max_load_1m") != max(loads):
                errors.append("Lossless result is missing the peak load over comparisons and controls.")
            if entry.get("report") != "benches/lossless/RESULTS.md":
                errors.append("Lossless result must link to its separate report.")

    # Check 01-scoreboard KPI reports measured_workloads, not total_workloads (including placeholders).
    sb_chart = specs.get("01-scoreboard")
    if sb_chart is not None:
        if not gen_site.relaxed_directions(headlines):
            labels = [item["label"] for item in sb_chart["panels"][0]["legend"]]
            if any(label.startswith("Dir-consistent (") for label in labels):
                errors.append("Unplotted receipts changed the direction-consistent legend.")
        kpi0 = (sb_chart.get("kpis") or [{}])[0]
        detail0 = str(kpi0.get("detail") or "")
        if f"{meta['total_workloads']} workloads" in detail0:
            errors.append(
                f"{chart_label('01-scoreboard')} KPI conflates placeholders with measured workloads: {detail0!r}"
            )
        if f"{meta['measured_workloads']} measured" not in detail0:
            errors.append(
                f"{chart_label('01-scoreboard')} KPI detail missing '{meta['measured_workloads']} measured': {detail0!r}"
            )

    # Check no entry backed by parity_checked == False is labeled PASS_STDOUT.
    for entry in [*headlines, *workloads]:
        if entry.get("parity_checked") is False and entry.get("parity") == gen_site.PARITY_STDOUT:
            errors.append(
                f"Entry {entry['id']!r} has parity_checked=false but parity={entry['parity']!r}."
            )
        # Also verify against raw receipt for every single-doc bbench.v1 entry.
        rec = entry.get("receipt") or ""
        if rec and entry.get("parity") == gen_site.PARITY_STDOUT:
            rec_path = root / rec
            if rec_path.exists():
                doc = load_strict(rec_path)
                if doc.get("schema") == "bbench.v1" and doc.get("parity_checked") is False:
                    errors.append(
                        f"Entry {entry['id']!r} maps {rec} (parity_checked=false) to PASS_STDOUT."
                    )

    # Check README.md has no row with a parity_checked=false standalone receipt printed as PASS (stdout).
    readme_path = root / "README.md"
    readme_lines: list[str] | None = None
    readme_label = "README.md"
    if charts_on_disk_match and readme_path.exists():
        readme_lines = readme_path.read_text(encoding="utf-8").splitlines()
    elif not charts_on_disk_match:
        readme_lines = gen_site.render_readme_block(headlines, workloads, meta, specs).splitlines()
        readme_label = f"in-memory README (v{version})"
    if readme_lines is not None:
        false_standalone: set[str] = set()
        for p in sorted(res_dir.glob("*.json")):
            d = load_strict(p)
            if d.get("schema") == "bbench.v1" and d.get("parity_checked") is False:
                false_standalone.add(p.name)
        for lineno, line in enumerate(readme_lines, 1):
            if "`PASS (stdout)`" in line:
                for fn in false_standalone:
                    if fn in line:
                        errors.append(
                            f"{readme_label}:{lineno} prints `PASS (stdout)` for {fn} (parity_checked=false)."
                        )

    # Check parquet / pdf-toolkit / zoekt and clbg-binary-trees-arena.json are accounted for.
    for sname in REQUIRED_ON_DISK_SUITES:
        if sname not in by_suite:
            errors.append(f"Suite {sname!r} missing from gen_site.parse_all headlines.")
            continue
        h = by_suite[sname]
        if (res_dir / f"{sname}.json").exists() and h["status"] == "pending":
            errors.append(f"Suite {sname!r} has a receipt on disk but is labeled 'pending'.")
        if (res_dir / f"{sname}.json").exists() and "no receipt exists" in str(h.get("summary_note", "")).lower():
            errors.append(f"Suite {sname!r} summary_note claims no receipt exists.")
    if (res_dir / "clbg-binary-trees-arena.json").exists():
        if "clbg-binary-trees-arena.json" not in meta.get("on_disk_extra_receipts", []):
            errors.append("clbg-binary-trees-arena.json exists on disk but is not recorded in meta.on_disk_extra_receipts.")

    # Check CI path filters cover all benches/<suite>/ directories (if ci.yml present).
    ci_path = root / ".github" / "workflows" / "ci.yml"
    if ci_path.exists():
        ci_text = ci_path.read_text(encoding="utf-8")
        if "'benches/**'" not in ci_text and '"benches/**"' not in ci_text:
            for sdir in sorted(p.name for p in (root / "benches").iterdir() if p.is_dir()):
                if f"'benches/{sdir}/**'" not in ci_text and f'"benches/{sdir}/**"' not in ci_text:
                    warnings.append(f"CI paths-filter omits benches/{sdir}/**")

    # Check gen_site.py has zero hardcoded `parity="PASS"` literals.
    gs_text = (HERE / "gen_site.py").read_text(encoding="utf-8")
    for lineno, line in enumerate(gs_text.splitlines(), 1):
        if re.search(r'\bparity\s*=\s*["\']PASS["\']', line):
            errors.append(f"harness/gen_site.py:{lineno} contains hardcoded parity=\"PASS\" literal.")

    # Check zero non-comment unsafe in benches/**/*.blood (stripping nested /* */ and // comments)
    # and report non-empty package.blood ffi: declarations against the allowlist.
    allowed_ffi_suites = frozenset({"order-book", "scheduler"})
    src_stats = gen_site.scan_blood_sources(root / "benches")
    for sname, st in sorted(src_stats.items()):
        if st["unsafe"] > 0:
            errors.append(f"benches/{sname} contains {st['unsafe']} non-comment unsafe token(s).")
        if st["ffi_packages"] and sname not in allowed_ffi_suites:
            errors.append(f"benches/{sname} declares unexpected non-empty ffi: in {st['ffi_packages']}.")

    # Flag any active-version receipt labeled measurement_tier="publishable" on a virtualized/noisy host or with non-bbench capture.
    if res_dir.exists() and version in (pinned_version, default_version):
        for p in sorted(res_dir.glob("*.json")):
            doc = load_strict(p)
            if not isinstance(doc, dict) or doc.get("measurement_tier") != "publishable":
                continue
            bb = gen_site.find_bbench_docs(doc)
            has_noisy = any(
                any("noisy" in str(w).lower() for w in (crow.get("warnings") or ()))
                for _, d in bb
                for crow in (d.get("results") or ())
            )
            env = doc.get("environment") or {}
            host = doc.get("host") or {}
            is_vm = bool(host.get("virtualized")) or "vcpus" in env or "vcpu" in str(env.get("host_cpu") or "").lower()
            if not bb or has_noisy or is_vm:
                errors.append(
                    f"{p.relative_to(root)} sets measurement_tier=\"publishable\" despite "
                    "virtualized/noisy/non-bbench capture (use \"exploratory\")."
                )

    # Check private standalone receipts never leak into README.md or site/index.html.
    forbidden_private = collect_private_standalone_tokens(root, receipt_files)
    public_surfaces: list[tuple[str, str]] = []
    if readme_path.exists():
        public_surfaces.append(("README.md", readme_path.read_text(encoding="utf-8")))
    site_index_path = root / "site" / "index.html"
    if site_index_path.exists():
        public_surfaces.append(("site/index.html", site_index_path.read_text(encoding="utf-8")))
    if not charts_on_disk_match and readme_lines is not None:
        public_surfaces.append((readme_label, "\n".join(readme_lines)))
    for surface_label, surface_text in public_surfaces:
        for token, reason in sorted(forbidden_private.items()):
            pat = re.compile(rf"\b{re.escape(token)}\b", re.IGNORECASE) if token.isalnum() else re.compile(re.escape(token), re.IGNORECASE)
            if pat.search(surface_text):
                errors.append(
                    f"Private-receipt leak: {surface_label} references {token!r} ({reason})."
                )

    # 5. Print contract audit summary table.
    audit = gen_site.audit_bbench_contracts(res_dir)
    print(f"Validated {len(receipt_files)} receipt JSON file(s) and {len(chart_files)} chart spec(s) (0 NaN/Infinity).")
    print(
        f"bbench.v1 receipts (v{version}): {audit['unique_docs']} deduplicated "
        f"({audit['raw_docs']} raw, {audit['duplicate_docs']} duplicate copies)"
    )
    print(
        f"  Config-gate-ok (shared VM, exploratory; ABBA/rand + >=10 + load<=0.5 + locked): {audit['config_ok_docs']}"
    )
    print(
        f"  Quiet & config-gate-ok (0 NOISY rows in doc):                                  {audit['quiet_config_ok_docs']}"
    )
    print(f"  Relaxed (exploratory contract gates):                                          {audit['exploratory_docs']}")
    print(
        f"  Gate breakdown (dedup): max_load>0.5={audit['max_load_gt_05']}, "
        f"unlocked={audit['unlocked_docs']}, runs<10={audit['runs_lt_10']}"
    )
    print(
        f"  Parity breakdown (dedup): checked=true={audit['parity_checked_true']}, "
        f"checked=false={audit['parity_checked_false']}, absent/null={audit['parity_checked_null']}"
    )
    print(
        f"  Noise breakdown (dedup): NOISY rows={audit['noisy_command_rows']}/{audit['total_command_rows']} "
        f"({audit['noisy_docs']}/{audit['unique_docs']} docs have >=1 NOISY row)"
    )
    print("")
    print(f"{'Receipt file':34s} {'Total':>5s} {'CfgOK':>5s} {'Relax':>5s} {'Noisy':>5s}")
    print(f"{'-' * 34} {'-' * 5} {'-' * 5} {'-' * 5} {'-' * 5}")
    for rel, counts in sorted(audit["per_file"].items()):
        print(f"{rel:34s} {counts['total']:5d} {counts['config_ok']:5d} {counts['exploratory']:5d} {counts['noisy_docs']:5d}")

    if audit["exploratory_docs"] > 0:
        warnings.append(
            f"{audit['exploratory_docs']}/{audit['unique_docs']} deduplicated bbench.v1 receipts are exploratory "
            "(do not meet full ABBA + >=10 runs + max_load <= 0.5 + locked contract)."
        )

    if warnings:
        print("")
        for w in warnings:
            print(f"WARN: {w}")

    if errors:
        print("", file=sys.stderr)
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        return 1

    print("")
    print("OK: all receipt, chart, parity, and inventory invariants passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())