#!/usr/bin/env python3
"""Interleaved A/B benchmark harness for fast-anything-blood.

Runs balanced AB/BA pairs of baseline and candidate commands, verifies exit code
and stdout SHA-256 parity, measures wall time and peak RSS (via os.wait4),
checks every-run hard caps, and computes a paired bootstrap 95% confidence
interval for speedup and memory ratios.

Exit codes:
  0  verified (parity ok, all caps pass, gain met, 95% CI > 1.0, no regression)
  2  inconclusive (CI crosses 1.0) or rejected (cap/gain/regression failure)
  3  mismatch (exit code or stdout SHA-256 differs between base and cand)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Interleaved A/B benchmark with parity checks, RSS tracking, and bootstrap CI."
    )
    parser.add_argument("--base", required=True, help="Baseline command string.")
    parser.add_argument("--cand", required=True, help="Candidate command string.")
    parser.add_argument(
        "--shell",
        action="store_true",
        help="Execute commands via the system shell instead of shlex.split.",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=10,
        help="Even number of measured runs per side (>= 6, default: 10).",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=1,
        help="Number of warmup pairs before timing (default: 1).",
    )
    parser.add_argument(
        "--goal",
        choices=("speed", "memory", "balanced"),
        default="speed",
        help="Primary optimization goal (default: speed).",
    )
    parser.add_argument(
        "--min-gain",
        type=float,
        default=0.03,
        help="Minimum fractional gain required on primary goal (default: 0.03 = 3%%).",
    )
    parser.add_argument(
        "--max-slowdown",
        type=float,
        default=0.05,
        help="Maximum allowed fractional regression on secondary metric (default: 0.05 = 5%%).",
    )
    parser.add_argument(
        "--max-time-ms",
        type=float,
        default=None,
        help="Hard every-run wall-time cap in milliseconds for candidate.",
    )
    parser.add_argument(
        "--max-memory-mib",
        type=float,
        default=None,
        help="Hard every-run peak RSS cap in MiB for candidate.",
    )
    parser.add_argument(
        "--no-checksum",
        action="store_true",
        help="Skip stdout SHA-256 parity comparison (only for legitimately non-deterministic output).",
    )
    parser.add_argument(
        "--resamples",
        type=int,
        default=2000,
        help="Bootstrap resample count (default: 2000).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON report only.",
    )
    args = parser.parse_args()
    if args.runs < 6 or args.runs % 2 != 0:
        parser.error("--runs must be an even integer >= 6")
    if args.warmup < 0:
        parser.error("--warmup must be >= 0")
    if args.min_gain < 0:
        parser.error("--min-gain must be >= 0")
    if args.max_slowdown < 0:
        parser.error("--max-slowdown must be >= 0")
    if args.resamples < 200:
        parser.error("--resamples must be >= 200")
    return args


def _maxrss_to_mib(ru_maxrss: int) -> float:
    # macOS reports ru_maxrss in bytes; Linux reports KiB.
    if sys.platform == "darwin":
        return ru_maxrss / (1024.0 * 1024.0)
    return ru_maxrss / 1024.0


def _sha256_file(fh: Any) -> str:
    fh.seek(0)
    h = hashlib.sha256()
    while True:
        chunk = fh.read(65536)
        if not chunk:
            break
        h.update(chunk)
    return h.hexdigest()


def run_once(cmd: str, use_shell: bool) -> dict[str, Any]:
    argv: Any = cmd if use_shell else shlex.split(cmd)
    with tempfile.TemporaryFile() as out_f, tempfile.TemporaryFile() as err_f:
        t0 = time.perf_counter_ns()
        proc = subprocess.Popen(
            argv,
            shell=use_shell,
            stdout=out_f,
            stderr=err_f,
        )
        _, status, rusage = os.wait4(proc.pid, 0)
        t1 = time.perf_counter_ns()
        returncode = os.waitstatus_to_exitcode(status)
        proc.returncode = returncode
        stdout_sha = _sha256_file(out_f)
        err_f.seek(0)
        stderr_bytes = err_f.read(512)
        return {
            "time_ms": (t1 - t0) / 1_000_000.0,
            "peak_rss_mib": _maxrss_to_mib(rusage.ru_maxrss),
            "returncode": returncode,
            "stdout_sha256": stdout_sha,
            "stderr_preview": stderr_bytes.decode("utf-8", "replace").strip(),
        }


def _safe_ratio(numer: float, denom: float) -> float:
    if denom <= 0.0:
        return math.inf if numer > 0.0 else 1.0
    return numer / denom


def paired_bootstrap_ci(
    pairs: list[tuple[float, float]], resamples: int, seed: int = 20260401
) -> tuple[float, float]:
    rng = random.Random(seed)
    n = len(pairs)
    ratios: list[float] = []
    for _ in range(resamples):
        sample = rng.choices(pairs, k=n)
        med_base = statistics.median(b for b, _ in sample)
        med_cand = statistics.median(c for _, c in sample)
        ratios.append(_safe_ratio(med_base, med_cand))
    ratios.sort()
    lo_idx = int(0.025 * (resamples - 1))
    hi_idx = int(0.975 * (resamples - 1))
    return ratios[lo_idx], ratios[hi_idx]


def evaluate(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    for _ in range(args.warmup):
        run_once(args.base, args.shell)
        run_once(args.cand, args.shell)

    base_samples: list[dict[str, Any]] = []
    cand_samples: list[dict[str, Any]] = []

    for i in range(args.runs):
        # Alternate AB / BA order per pair to cancel linear machine drift.
        if i % 2 == 0:
            base_samples.append(run_once(args.base, args.shell))
            cand_samples.append(run_once(args.cand, args.shell))
        else:
            cand_samples.append(run_once(args.cand, args.shell))
            base_samples.append(run_once(args.base, args.shell))

    base_codes = sorted({s["returncode"] for s in base_samples})
    cand_codes = sorted({s["returncode"] for s in cand_samples})
    exit_match = base_codes == cand_codes and len(base_codes) == 1

    base_hashes = sorted({s["stdout_sha256"] for s in base_samples})
    cand_hashes = sorted({s["stdout_sha256"] for s in cand_samples})
    stdout_match = (
        True
        if args.no_checksum
        else (base_hashes == cand_hashes and len(base_hashes) == 1)
    )

    base_times = [s["time_ms"] for s in base_samples]
    cand_times = [s["time_ms"] for s in cand_samples]
    base_rss = [s["peak_rss_mib"] for s in base_samples]
    cand_rss = [s["peak_rss_mib"] for s in cand_samples]

    base_med_ms = statistics.median(base_times)
    cand_med_ms = statistics.median(cand_times)
    base_med_mib = statistics.median(base_rss)
    cand_med_mib = statistics.median(cand_rss)

    speedup = _safe_ratio(base_med_ms, cand_med_ms)
    mem_ratio = _safe_ratio(base_med_mib, cand_med_mib)
    speedup_lo, speedup_hi = paired_bootstrap_ci(
        list(zip(base_times, cand_times)), args.resamples
    )
    mem_lo, mem_hi = paired_bootstrap_ci(
        list(zip(base_rss, cand_rss)), args.resamples
    )

    limits: dict[str, Any] = {}
    cap_failed = False

    if args.max_time_ms is not None:
        observed_max = max(cand_times)
        above = sum(1 for t in cand_times if t > args.max_time_ms)
        passed = above == 0
        if not passed:
            cap_failed = True
        limits["max_time_ms"] = {
            "limit": args.max_time_ms,
            "observed_max": round(observed_max, 4),
            "above": above,
            "runs": args.runs,
            "pass": passed,
        }

    if args.max_memory_mib is not None:
        observed_max = max(cand_rss)
        above = sum(1 for m in cand_rss if m > args.max_memory_mib)
        passed = above == 0
        if not passed:
            cap_failed = True
        limits["max_memory_mib"] = {
            "limit": args.max_memory_mib,
            "observed_max": round(observed_max, 4),
            "above": above,
            "runs": args.runs,
            "pass": passed,
        }

    reasons: list[str] = []
    if not exit_match:
        reasons.append(f"exit code mismatch: base={base_codes} cand={cand_codes}")
    if not stdout_match:
        reasons.append(
            f"stdout SHA-256 mismatch: base={base_hashes} cand={cand_hashes}"
        )

    if not exit_match or not stdout_match:
        status = "mismatch"
        exit_code = 3
    elif cap_failed:
        status = "rejected"
        exit_code = 2
        for name, info in limits.items():
            if not info["pass"]:
                reasons.append(
                    f"cap {name} exceeded on {info['above']}/{info['runs']} runs "
                    f"(max={info['observed_max']} > limit={info['limit']})"
                )
    else:
        min_ratio = 1.0 + args.min_gain
        max_reg_ratio = 1.0 / (1.0 + args.max_slowdown)
        speed_ok = speedup >= min_ratio and speedup_lo > 1.0
        mem_ok = mem_ratio >= min_ratio and mem_lo > 1.0
        speed_no_reg = speedup >= max_reg_ratio
        mem_no_reg = mem_ratio >= max_reg_ratio

        if args.goal == "speed":
            if not mem_no_reg:
                status, exit_code = "rejected", 2
                reasons.append(
                    f"memory regressed beyond {args.max_slowdown:.1%} (ratio={mem_ratio:.4f})"
                )
            elif speed_ok:
                status, exit_code = "verified", 0
                reasons.append("speedup meets min_gain with 95% CI > 1.0 and caps pass")
            elif speedup >= min_ratio and speedup_lo <= 1.0:
                status, exit_code = "inconclusive", 2
                reasons.append(
                    f"speedup 95% CI crosses 1.0 ({speedup_lo:.4f}..{speedup_hi:.4f})"
                )
            else:
                status, exit_code = "rejected", 2
                reasons.append(
                    f"speedup {speedup:.4f}x below required {min_ratio:.4f}x"
                )
        elif args.goal == "memory":
            if not speed_no_reg:
                status, exit_code = "rejected", 2
                reasons.append(
                    f"elapsed time regressed beyond {args.max_slowdown:.1%} (speedup={speedup:.4f}x)"
                )
            elif mem_ok:
                status, exit_code = "verified", 0
                reasons.append("memory reduction meets min_gain with 95% CI > 1.0 and caps pass")
            elif mem_ratio >= min_ratio and mem_lo <= 1.0:
                status, exit_code = "inconclusive", 2
                reasons.append(
                    f"memory ratio 95% CI crosses 1.0 ({mem_lo:.4f}..{mem_hi:.4f})"
                )
            else:
                status, exit_code = "rejected", 2
                reasons.append(
                    f"memory ratio {mem_ratio:.4f}x below required {min_ratio:.4f}x"
                )
        else:  # balanced
            if not speed_no_reg or not mem_no_reg:
                status, exit_code = "rejected", 2
                reasons.append(
                    f"metric regressed beyond {args.max_slowdown:.1%} "
                    f"(speedup={speedup:.4f}x, mem_ratio={mem_ratio:.4f}x)"
                )
            elif speed_ok or mem_ok:
                status, exit_code = "verified", 0
                reasons.append("balanced goal improved primary metric with no regression")
            elif (speedup >= min_ratio and speedup_lo <= 1.0) or (
                mem_ratio >= min_ratio and mem_lo <= 1.0
            ):
                status, exit_code = "inconclusive", 2
                reasons.append("candidate improvement CI crosses 1.0")
            else:
                status, exit_code = "rejected", 2
                reasons.append(
                    f"neither speed ({speedup:.4f}x) nor memory ({mem_ratio:.4f}x) "
                    f"met required {min_ratio:.4f}x"
                )

    report: dict[str, Any] = {
        "status": status,
        "goal": args.goal,
        "reasons": reasons,
        "runs_per_side": args.runs,
        "warmup_pairs": args.warmup,
        "exit_match": exit_match,
        "stdout_match": stdout_match,
        "checksum_checked": not args.no_checksum,
        "base": {
            "median_time_ms": round(base_med_ms, 4),
            "min_time_ms": round(min(base_times), 4),
            "max_time_ms": round(max(base_times), 4),
            "median_rss_mib": round(base_med_mib, 4),
            "max_rss_mib": round(max(base_rss), 4),
            "exit_codes": base_codes,
            "stdout_sha256": base_hashes[0] if len(base_hashes) == 1 else base_hashes,
        },
        "cand": {
            "median_time_ms": round(cand_med_ms, 4),
            "min_time_ms": round(min(cand_times), 4),
            "max_time_ms": round(max(cand_times), 4),
            "median_rss_mib": round(cand_med_mib, 4),
            "max_rss_mib": round(max(cand_rss), 4),
            "exit_codes": cand_codes,
            "stdout_sha256": cand_hashes[0] if len(cand_hashes) == 1 else cand_hashes,
        },
        "speedup": round(speedup, 4),
        "speedup_ci95": [round(speedup_lo, 4), round(speedup_hi, 4)],
        "memory_ratio": round(mem_ratio, 4),
        "memory_ratio_ci95": [round(mem_lo, 4), round(mem_hi, 4)],
        "limits": limits,
        "thresholds": {
            "min_gain": args.min_gain,
            "max_slowdown": args.max_slowdown,
        },
        "samples": {
            "base_time_ms": [round(t, 4) for t in base_times],
            "cand_time_ms": [round(t, 4) for t in cand_times],
            "base_rss_mib": [round(m, 4) for m in base_rss],
            "cand_rss_mib": [round(m, 4) for m in cand_rss],
        },
    }
    return report, exit_code


def main() -> int:
    args = parse_args()
    report, exit_code = evaluate(args)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"status: {report['status']} (goal={report['goal']}, runs={report['runs_per_side']}/side)")
        print(f"parity: exit_match={report['exit_match']} stdout_match={report['stdout_match']}")
        print(
            f"time:   base={report['base']['median_time_ms']} ms -> "
            f"cand={report['cand']['median_time_ms']} ms "
            f"({report['speedup']}x, 95% CI {report['speedup_ci95']})"
        )
        print(
            f"rss:    base={report['base']['median_rss_mib']} MiB -> "
            f"cand={report['cand']['median_rss_mib']} MiB "
            f"({report['memory_ratio']}x, 95% CI {report['memory_ratio_ci95']})"
        )
        if report["reasons"]:
            for r in report["reasons"]:
                print(f"note:   {r}")
        print(json.dumps(report, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
