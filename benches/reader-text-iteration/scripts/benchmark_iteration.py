#!/usr/bin/env python3
"""Compare a clean Rust test loop with Blood's test loop on one small Reader slice."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import tempfile
import time


BASE = Path(__file__).resolve().parents[1]
RUST_MANIFEST = BASE / "rust" / "Cargo.toml"
RUST_SOURCE = BASE / "rust" / "src" / "lib.rs"
BLOOD_SOURCE = BASE / "blood" / "lib.blood"
BLOOD_PROJECT = BASE / "blood"
BLOOD_BIN = Path(os.environ.get("BLOOD_BIN", str(BASE / "toolchain" / "blood")))
RUNS = 7
BLOOD_TEST_COUNT = 13


def set_limit(path: Path, value: int, pattern: str, replacement: str) -> None:
    source = path.read_text(encoding="utf-8")
    changed, count = re.subn(pattern, replacement.format(value=value), source, count=1)
    if count != 1:
        raise RuntimeError(f"expected one policy limit in {path}, found {count}")
    path.write_text(changed, encoding="utf-8")


def rust_limit(value: int) -> None:
    set_limit(
        RUST_SOURCE,
        value,
        r"const HEAD_WORD_LIMIT: usize = \d+",
        "const HEAD_WORD_LIMIT: usize = {value}",
    )


def blood_limit(value: int) -> None:
    set_limit(
        BLOOD_SOURCE,
        value,
        r"priv const HEAD_WORD_LIMIT: u64 = \d+",
        "priv const HEAD_WORD_LIMIT: u64 = {value}",
    )


def run(command: list[str], cwd: Path, env: dict[str, str]) -> tuple[float, str]:
    started = time.perf_counter()
    result = subprocess.run(
        command,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    elapsed = time.perf_counter() - started
    if result.returncode != 0:
        raise RuntimeError(
            f"command failed ({result.returncode}): {' '.join(command)}\n{result.stdout}"
        )
    return elapsed, result.stdout


def rust_command(target: Path) -> tuple[list[str], dict[str, str]]:
    env = os.environ.copy()
    env["CARGO_TARGET_DIR"] = str(target)
    return (
        [
            "cargo",
            "test",
            "--locked",
            "--manifest-path",
            str(RUST_MANIFEST),
        ],
        env,
    )


def blood_command(database: Path, no_cache: bool = False) -> tuple[list[str], dict[str, str]]:
    env = os.environ.copy()
    if no_cache:
        env["BLOOD_NO_VERDICT_CACHE"] = "1"
    return ([str(BLOOD_BIN), "--db", str(database), "test"], env)


def measure_once(command: tuple[list[str], dict[str, str]], cwd: Path) -> float:
    elapsed, _ = run(command[0], cwd, command[1])
    return elapsed


def summary(samples: list[float]) -> dict[str, float]:
    deciles = statistics.quantiles(samples, n=10, method="inclusive")
    return {
        "median_seconds": statistics.median(samples),
        "p90_seconds": deciles[8],
        "min_seconds": min(samples),
        "max_seconds": max(samples),
    }


def main() -> None:
    if not BLOOD_BIN.is_file():
        raise SystemExit(f"Blood CLI missing: {BLOOD_BIN}")

    rust_limit(2)
    blood_limit(2)
    measurements: dict[str, object] = {
        "machine": "Debian x86_64, AMD Ryzen 5 PRO 2400G",
        "rust": subprocess.run(
            ["rustc", "--version"], capture_output=True, text=True, check=True
        ).stdout.strip(),
        "cargo": subprocess.run(
            ["cargo", "--version"], capture_output=True, text=True, check=True
        ).stdout.strip(),
        "blood": subprocess.run(
            [str(BLOOD_BIN), "--version"], capture_output=True, text=True, check=True
        ).stdout.strip(),
        "load_average_at_start": list(os.getloadavg()),
        "runs_per_warm_phase": RUNS,
        "policy_edit": "set HEAD_WORD_LIMIT to a new value from 3 through 9; write source then run tests",
        "phases": {},
    }

    with tempfile.TemporaryDirectory(prefix="blood-reader-cold-", dir=BASE) as cold:
        cold_dir = Path(cold)
        rust_cold = rust_command(cold_dir / "cargo-target")
        blood_cold = blood_command(cold_dir / "blood-db")
        measurements["phases"]["cold_rust_seconds"] = measure_once(
            rust_cold, BASE.parent
        )
        cold_blood_seconds, cold_blood_output = run(
            blood_cold[0], BLOOD_PROJECT, blood_cold[1]
        )
        cold_executed = re.search(r"executed=(\d+)", cold_blood_output)
        cold_cached = re.search(r"cached=(\d+)", cold_blood_output)
        if not cold_executed or int(cold_executed.group(1)) != BLOOD_TEST_COUNT:
            raise RuntimeError(f"cold Blood run did not execute all tests:\n{cold_blood_output}")
        measurements["phases"]["cold_blood_seconds"] = cold_blood_seconds
        measurements["phases"]["cold_blood_tests"] = {
            "executed": int(cold_executed.group(1)),
            "cached": int(cold_cached.group(1)) if cold_cached else 0,
        }

    warm_dir = BASE / ".benchmark-cache"
    if warm_dir.exists():
        raise SystemExit(f"Refusing to overwrite existing cache: {warm_dir}")
    warm_dir.mkdir()
    try:
        rust_target = warm_dir / "cargo-target"
        blood_db = warm_dir / "blood-db"
        rust_cmd = rust_command(rust_target)
        blood_cmd = blood_command(blood_db)

        # One build/warm-up run per compiler is excluded from steady-state samples.
        rust_warmup = measure_once(rust_cmd, BASE.parent)
        blood_warmup, blood_warmup_output = run(
            blood_cmd[0], BLOOD_PROJECT, blood_cmd[1]
        )
        warm_executed = re.search(r"executed=(\d+)", blood_warmup_output)
        warm_cached = re.search(r"cached=(\d+)", blood_warmup_output)
        if not warm_executed or int(warm_executed.group(1)) != BLOOD_TEST_COUNT:
            raise RuntimeError(f"Blood warm-up did not execute all tests:\n{blood_warmup_output}")

        no_op: dict[str, list[float]] = {"rust": [], "blood": []}
        blood_cached_counts: list[dict[str, int]] = []
        blood_uncached_no_op: list[float] = []
        blood_uncached_cmd = blood_command(blood_db, no_cache=True)
        for index in range(RUNS):
            order = [
                ("rust", rust_cmd, BASE.parent),
                ("blood", blood_cmd, BLOOD_PROJECT),
                ("blood_uncached", blood_uncached_cmd, BLOOD_PROJECT),
            ]
            if index % 2:
                order.reverse()
            for name, command, cwd in order:
                if name == "blood_uncached":
                    elapsed, output = run(command[0], cwd, command[1])
                    match = re.search(r"executed=(\d+)", output)
                    if not match or int(match.group(1)) != BLOOD_TEST_COUNT:
                        raise RuntimeError(f"uncached Blood run did not execute all tests:\n{output}")
                    blood_uncached_no_op.append(elapsed)
                elif name == "blood":
                    elapsed, output = run(command[0], cwd, command[1])
                    match = re.search(r"executed=(\d+).*cached=(\d+)", output)
                    if not match or int(match.group(1)) != 0 or int(match.group(2)) != BLOOD_TEST_COUNT:
                        raise RuntimeError(f"Blood no-op run was not a full cache hit:\n{output}")
                    no_op[name].append(elapsed)
                    blood_cached_counts.append(
                        {"executed": int(match.group(1)), "cached": int(match.group(2))}
                    )
                else:
                    no_op[name].append(measure_once(command, cwd))

        edited: dict[str, list[float]] = {"rust": [], "blood": []}
        blood_edit_executed: list[int] = []
        blood_edit_cached: list[int] = []
        measurements["load_average_before_edit_samples"] = list(os.getloadavg())
        for index in range(RUNS):
            target = 3 + index
            order = ["rust", "blood"] if index % 2 == 0 else ["blood", "rust"]
            for name in order:
                started = time.perf_counter()
                if name == "rust":
                    rust_limit(target)
                    command, cwd = rust_cmd, BASE.parent
                else:
                    blood_limit(target)
                    command, cwd = blood_cmd, BLOOD_PROJECT
                _, output = run(command[0], cwd, command[1])
                if name == "blood":
                    match = re.search(r"executed=(\d+)", output)
                    if not match or int(match.group(1)) < 1:
                        raise RuntimeError(f"edited Blood source did not execute any tests:\n{output}")
                    blood_edit_executed.append(int(match.group(1)))
                    cached = re.search(r"cached=(\d+)", output)
                    blood_edit_cached.append(int(cached.group(1)) if cached else 0)
                edited[name].append(time.perf_counter() - started)

        measurements["load_average_after_edit_samples"] = list(os.getloadavg())
        measurements["phases"].update(
            {
                "warmup_seconds": {"rust": rust_warmup, "blood": blood_warmup},
                "blood_warmup_tests": {
                    "executed": int(warm_executed.group(1)),
                    "cached": int(warm_cached.group(1)) if warm_cached else 0,
                },
                "warm_no_op": {
                    name: {"samples": samples, **summary(samples)}
                    for name, samples in no_op.items()
                },
                "blood_cached_no_op_tests": blood_cached_counts,
                "warm_blood_uncached_no_op": {
                    "samples": blood_uncached_no_op,
                    **summary(blood_uncached_no_op),
                    "executed_tests_per_run": [BLOOD_TEST_COUNT] * RUNS,
                },
                "warm_edit_and_test": {
                    name: {"samples": samples, **summary(samples)}
                    for name, samples in edited.items()
                },
                "blood_edited_tests_executed": blood_edit_executed,
                "blood_edited_tests_cached": blood_edit_cached,
            }
        )
    finally:
        rust_limit(2)
        blood_limit(2)
        shutil.rmtree(warm_dir, ignore_errors=True)

    result_json = json.dumps(measurements, indent=2) + "\n"
    (BASE / "pilot-results.json").write_text(result_json, encoding="utf-8")
    print(result_json, end="")


if __name__ == "__main__":
    main()
