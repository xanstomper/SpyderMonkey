#!/usr/bin/env python3
"""
SPYDERMONKEY Noise Budget — mechanical enforcement of the family's noise budget.

Prevents the planner from blasting a target with too many probes in too short a time.
Tracks: total requests, unique endpoints, and per-endpoint request counts.

Enforcement:
  - Per-engagement budget: default 1000 requests, configurable
  - Per-endpoint burst limit: default 50 requests per endpoint
  - Time-window burst limit: default 20 requests per 60 seconds
  - When budget is exceeded, the planner returns "budget-exhausted" instead
    of scheduling more probes

Usage:
  python3 noise_budget.py status --target <target>
  python3 noise_budget.py consume --target <target> --requests <n>
  python3 noise_budget.py check --target <target> --burst <n> --window-sec <sec>
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path


BUDGET_LIMITS = {
    "total_requests": 1000,
    "per_endpoint_burst": 50,
    "per_window_burst": 20,
    "window_seconds": 60,
}


def _budget_path(campaign_dir: Path) -> Path:
    return campaign_dir / "noise-budget.json"


def load_budget(campaign_dir: Path) -> dict:
    """Load current noise budget state."""
    path = _budget_path(campaign_dir)
    if path.exists():
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    
    state = {
        "total_requests": 0,
        "endpoints": {},  # endpoint → {requests, last_seen, first_seen}
        "request_timestamps": [],  # last 60s of timestamps for burst tracking
        "last_check": None,
        "budget_limits": BUDGET_LIMITS,
    }
    _save_budget(campaign_dir, state)
    return state


def _save_budget(campaign_dir: Path, state: dict):
    """Save noise budget state."""
    path = _budget_path(campaign_dir)
    try:
        path.write_text(json.dumps(state, indent=2) + "\n")
    except OSError:
        pass


def consume_requests(campaign_dir: Path, count: int, endpoint: str = "") -> bool:
    """Consume requests from the budget. Returns True if allowed, False if blocked."""
    state = load_budget(campaign_dir)
    now = datetime.now(timezone.utc).isoformat()
    
    # Check total budget
    if state["total_requests"] + count > state.get("budget_limits", BUDGET_LIMITS).get("total_requests", 1000):
        print(f"✗ Budget exhausted: {state['total_requests']}/{BUDGET_LIMITS['total_requests']} total requests used")
        _save_budget(campaign_dir, state)
        return False
    
    # Check per-endpoint burst
    if endpoint:
        ep = state["endpoints"].get(endpoint, {"requests": 0, "last_seen": None, "first_seen": None})
        if ep["requests"] + count > state.get("budget_limits", BUDGET_LIMITS).get("per_endpoint_burst", 50):
            print(f"✗ Endpoint burst limit: {endpoint} has {ep['requests']}/{BUDGET_LIMITS['per_endpoint_burst']} requests")
            _save_budget(campaign_dir, state)
            return False
    
    # Check window burst (last 60 seconds)
    window_sec = state.get("budget_limits", BUDGET_LIMITS).get("window_seconds", 60)
    now_dt = datetime.fromisoformat(now.replace("Z", "+00:00")) if "Z" in now else datetime.now(timezone.utc)
    window_start = now_dt.timestamp() - window_sec
    
    # Prune old timestamps
    state["request_timestamps"] = [
        ts for ts in state.get("request_timestamps", [])
        if datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() > window_start
    ]
    
    current_in_window = len(state["request_timestamps"])
    if current_in_window + count > state.get("budget_limits", BUDGET_LIMITS).get("per_window_burst", 20):
        print(f"✗ Window burst limit: {current_in_window}/{BUDGET_LIMITS['per_window_burst']} in last {window_sec}s")
        _save_budget(campaign_dir, state)
        return False
    
    # All checks passed — consume
    state["total_requests"] += count
    if endpoint:
        if endpoint not in state["endpoints"]:
            state["endpoints"][endpoint] = {"requests": 0, "last_seen": None, "first_seen": now}
        state["endpoints"][endpoint]["requests"] += count
        state["endpoints"][endpoint]["last_seen"] = now
    
    state["request_timestamps"].extend([now] * count)
    state["last_check"] = now
    
    _save_budget(campaign_dir, state)
    return True


def check_budget(campaign_dir: Path) -> dict:
    """Check current budget status. Returns status dict."""
    state = load_budget(campaign_dir)
    limits = state.get("budget_limits", BUDGET_LIMITS)
    
    total_pct = state["total_requests"] / max(limits["total_requests"], 1) * 100
    remaining = max(0, limits["total_requests"] - state["total_requests"])
    
    # Window burst check
    window_sec = limits["window_seconds"]
    now_dt = datetime.now(timezone.utc)
    window_start = now_dt.timestamp() - window_sec
    current_in_window = sum(
        1 for ts in state.get("request_timestamps", [])
        if datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp() > window_start
    )
    
    return {
        "total_requests": state["total_requests"],
        "total_limit": limits["total_requests"],
        "remaining": remaining,
        "total_pct": round(total_pct, 1),
        "in_window": current_in_window,
        "window_limit": limits["per_window_burst"],
        "window_sec": window_sec,
        "unique_endpoints": len(state.get("endpoints", {})),
        "status": "ok" if total_pct < 100 else "exhausted",
    }


def cmd_status(args):
    """Show current noise budget status."""
    campaign_dir = Path("/home/jewboy420/.redteam/campaigns") / args.target
    status = check_budget(campaign_dir)
    
    print(f"═══ NOISE BUDGET — {args.target} ═══")
    print(f"  Total requests: {status['total_requests']}/{status['total_limit']} ({status['total_pct']}%)")
    print(f"  Remaining: {status['remaining']}")
    print(f"  In window ({status['window_sec']}s): {status['in_window']}/{status['window_limit']}")
    print(f"  Unique endpoints: {status['unique_endpoints']}")
    print(f"  Status: {status['status'].upper()}")
    
    if status['status'] == 'exhausted':
        print("  ⚠ Budget EXHAUSTED — planner should halt further probes")


def cmd_consume(args):
    """Consume requests from the budget."""
    campaign_dir = Path("/home/jewboy420/.redteam/campaigns") / args.target
    allowed = consume_requests(campaign_dir, args.requests, args.endpoint or "")
    if allowed:
        print(f"Consumed {args.requests} requests (endpoint: {args.endpoint or 'none'})")
    else:
        print(f"✗ Request blocked — budget exceeded")
        sys.exit(1)


def cmd_check(args):
    """Check budget status in JSON format."""
    campaign_dir = Path("/home/jewboy420/.redteam/campaigns") / args.target
    status = check_budget(campaign_dir)
    json.dump(status, sys.stdout, indent=2)
    sys.stdout.write("\n")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Noise Budget Enforcer")
    sub = parser.add_subparsers(dest="cmd")
    
    status_p = sub.add_parser("status", help="Show budget status")
    status_p.add_argument("--target", required=True)
    
    consume_p = sub.add_parser("consume", help="Consume budget")
    consume_p.add_argument("--target", required=True)
    consume_p.add_argument("--requests", type=int, required=True)
    consume_p.add_argument("--endpoint", default="")
    
    check_p = sub.add_parser("check", help="Check status JSON")
    check_p.add_argument("--target", required=True)
    
    args = parser.parse_args()
    
    cmds = {"status": cmd_status, "consume": cmd_consume, "check": cmd_check}
    handler = cmds.get(args.cmd)
    if handler:
        handler(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
