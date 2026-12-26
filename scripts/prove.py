#!/usr/bin/env python3
"""
SPYDERMONKEY PROVE — automated capability prover.

Runs the family's capability checks (bench, selftest, dojo verify) and
compares the measured numbers against a stored baseline. Reports PASS /
REGRESSION / IMPROVEMENT. A regression below the baseline threshold is a
fail: the capability floor must not drop.

Checks (each measured, never assumed):
  1. bench   — offline route accuracy (json payload)
  2. selftest— meta self-check (json payload)
  3. dojo verify — the Range's self-verification (80 classes must pass)

Usage:
  python3 prove.py run    — run all checks, compare to baseline
  python3 prove.py check  — compare current state to baseline (no run)
  python3 prove.py baseline — write the baseline from the current run
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def _root() -> Path:
    return Path(__file__).resolve().parent.parent


def _baseline_path() -> Path:
    return Path.home() / ".redteam" / "memory" / "prove-baseline.json"


def _dojo_path() -> Path:
    return Path.home() / ".hermes" / "skills" / "security" / "dojo" / "scripts" / "dojo.py"


def run_check(name: str) -> dict:
    """Run one capability check; return {name, ok, detail, metric?}."""
    if name == "bench":
        try:
            out = subprocess.run(
                [sys.executable, str(_root() / "scripts" / "spydermonkey.py"),
                 "bench", "--json"],
                capture_output=True, text=True, timeout=120)
            if out.returncode != 0:
                return {"name": name, "ok": False,
                        "detail": f"bench rc={out.returncode}"}
            payload = json.loads(out.stdout)
            acc = payload.get("accuracy", 0.0)
            return {"name": name, "ok": payload.get("ok", False),
                    "detail": f"accuracy={acc:.1f}% ({payload.get('passed')}/{payload.get('total')})",
                    "metric": acc}
        except Exception as ex:
            return {"name": name, "ok": False, "detail": str(ex)}
    
    if name == "selftest":
        try:
            out = subprocess.run(
                [sys.executable, str(_root() / "scripts" / "spydermonkey.py"),
                 "selftest", "--json"],
                capture_output=True, text=True, timeout=120)
            if out.returncode != 0:
                return {"name": name, "ok": False,
                        "detail": f"selftest rc={out.returncode}"}
            payload = json.loads(out.stdout)
            return {"name": name, "ok": payload.get("ok", False),
                    "detail": f"{payload.get('passed')}/{payload.get('total')} checks passed",
                    "metric": payload.get("percent", 0.0)}
        except Exception as ex:
            return {"name": name, "ok": False, "detail": str(ex)}
    
    if name == "dojo":
        try:
            out = subprocess.run([sys.executable, str(_dojo_path()), "verify"],
                                  capture_output=True, text=True, timeout=600)
            ok = out.returncode == 0
            tail = (out.stdout or "").strip().splitlines()[-1:] or [""]
            return {"name": name, "ok": ok, "detail": " · ".join(tail)[:160]}
        except Exception as ex:
            return {"name": name, "ok": False, "detail": str(ex)}
    
    return {"name": name, "ok": False, "detail": "unknown check"}


CHECKS = ["bench", "selftest", "dojo"]


def run_all() -> dict:
    """Run every check and return {check: result}."""
    return {c: run_check(c) for c in CHECKS}


def compare_to_baseline(results: dict, baseline: dict) -> dict:
    """Compare current results against baseline.
    
    Returns {verdict, details, regressions: [...]}
    """
    if not baseline:
        return {"verdict": "NO_BASELINE", "details": [], "regressions": []}
    
    regressions = []
    details = []
    for name, res in results.items():
        if not res["ok"]:
            regressions.append({"check": name, "reason": res["detail"]})
            details.append(f"✗ {name}: {res['detail']}")
            continue
        base = baseline.get(name)
        if base is None:
            details.append(f"? {name}: {res['detail']} (no baseline)")
            continue
        metric = res.get("metric")
        base_metric = base.get("metric", 0.0)
        if metric is None:
            details.append(f"✓ {name}: {res['detail']}")
            continue
        if metric < base_metric - 1e-9:
            regressions.append({"check": name,
                                 "reason": f"metric {metric:.1f} < baseline {base_metric:.1f}"})
            details.append(f"✗ {name}: {metric:.1f}% < baseline {base_metric:.1f}%")
        else:
            details.append(f"✓ {name}: {metric:.1f}% (baseline {base_metric:.1f}%)")
    
    if regressions:
        verdict = "REGRESSION"
    else:
        verdict = "PASS"
    return {"verdict": verdict, "details": details, "regressions": regressions}


def write_baseline(results: dict) -> None:
    """Write the baseline from a successful run."""
    baseline = {}
    for name, res in results.items():
        if res["ok"]:
            baseline[name] = {"metric": res.get("metric", 0.0),
                               "detail": res["detail"]}
    _baseline_path().parent.mkdir(parents=True, exist_ok=True)
    _baseline_path().write_text(json.dumps(baseline, indent=2) + "\n")
    print(f"Baseline written to {_baseline_path()}")


def cmd_prove(args) -> int:
    """Run all checks and compare to baseline."""
    results = run_all()
    
    print("═══ SPYDERMONKEY PROVE ═══")
    print("Running capability checks...")
    print()
    
    baseline = None
    if not args.no_baseline:
        if _baseline_path().exists():
            baseline = json.loads(_baseline_path().read_text())
        else:
            print("No baseline found — run 'prove baseline' first.")
    
    compare = compare_to_baseline(results, baseline)
    
    for d in compare["details"]:
        print(d)
    
    print()
    if compare["verdict"] == "REGRESSION":
        print("═══ REGRESSION DETECTED ═══")
        for r in compare["regressions"]:
            print(f"  ✗ {r['check']}: {r['reason']}")
        print("  The capability floor dropped. Fix before proceeding.")
        return 1
    if compare["verdict"] == "PASS":
        print("═══ PASS — no regressions ═══")
        return 0
    if compare["verdict"] == "NO_BASELINE":
        print("═══ NO BASELINE — record one with 'prove baseline' ═══")
        return 2
    return 0


def cmd_baseline(args) -> int:
    """Write the baseline from a successful run."""
    results = run_all()
    baseline = {}
    for name, res in results.items():
        if res["ok"]:
            baseline[name] = {"metric": res.get("metric", 0.0),
                               "detail": res["detail"]}
    _baseline_path().parent.mkdir(parents=True, exist_ok=True)
    _baseline_path().write_text(json.dumps(baseline, indent=2) + "\n")
    print(f"Baseline written: {len(baseline)} check(s) at {_baseline_path()}")
    for name in results:
        if name not in baseline:
            print(f"  ⚠ {name} failed — not recorded")


def main(_args=None):
    if _args is not None:
        cmd = getattr(_args, "prove_cmd", "run")
        args = _args
    else:
        parser = argparse.ArgumentParser(description="PROVE — automated capability prover")
        sub = parser.add_subparsers(dest="prove_cmd", required=True)
        
        p = sub.add_parser("run", help="run checks and compare to baseline")
        p.add_argument("--no-baseline", action="store_true")
        b = sub.add_parser("baseline", help="write the baseline")
        
        args = parser.parse_args()
        cmd = args.prove_cmd
    
    if cmd == "run":
        return cmd_prove(args) or 0
    if cmd == "baseline":
        cmd_baseline(args)
        return 0
    
    return 2


if __name__ == "__main__":
    main()
