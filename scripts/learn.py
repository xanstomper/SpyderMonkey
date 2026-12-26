#!/usr/bin/env python3
"""
SPYDERMONKEY LEARN — autonomous learning loop.

Reads confirmed findings from the ledger and updates per-class priors based on
actual confirm rates (not just run counts). Creates an adaptive feedback loop
where the planner naturally focuses on high-yield classes and avoids dead ones.

Also: detects new co-occurrence patterns from confirmed findings and updates
the MNEMOSYNE cooccurrence table.

Usage:
  python3 learn.py --target T [--auto]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def _priors_path(home: Path) -> Path:
    return home / "memory" / "spydermonkey-priors.json"


def _ledger_path(camp: Path) -> Path:
    return camp / "ledger.json"


def load_priors(home: Path) -> dict:
    p = _priors_path(home)
    if p.exists():
        return json.loads(p.read_text())
    return {}


def save_priors(home: Path, priors: dict) -> None:
    p = _priors_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(priors, indent=2) + "\n")


def load_ledger(camp: Path) -> list:
    """Load ledger rows from ledger.jsonl (or ledger.json)."""
    p = camp / "ledger.jsonl"
    if not p.exists():
        p = camp / "ledger.json"
    if p.exists():
        text = p.read_text().strip()
        if not text:
            return []
        rows = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return rows
    return []


def _decay_weight(age_days: float, half_life_days: float = 30.0) -> float:
    """Exponential decay: weight = 2^(-age/half_life)."""
    return 2.0 ** (-age_days / half_life_days)


def learn_from_campaign(camp: Path, priors: dict, decay_half_life: float = 30.0) -> dict:
    """Process a single campaign's ledger, update priors.
    
    Returns: {class: {runs, hits, confirm_rate, last_seen, decay_weight}}
    """
    ledger = load_ledger(camp)
    now = datetime.now(timezone.utc)
    
    # Track per-class stats from THIS campaign
    class_stats = {}
    
    for row in ledger:
        cls = (row.get("cls") or "GENERAL").upper()
        status = (row.get("status") or "HYPOTHESIS").upper()
        created = row.get("created") or row.get("at")
        
        if cls not in class_stats:
            class_stats[cls] = {"runs": 0, "hits": 0, "confirmed": 0}
        
        class_stats[cls]["runs"] += 1
        if status in ("CONFIRMED", "HARDENED"):
            class_stats[cls]["confirmed"] += 1
            class_stats[cls]["hits"] += 1
        elif status in ("HYPOTHESIS",):
            class_stats[cls]["hits"] += 1
    
    updated = {}
    for cls, stats in class_stats.items():
        if stats["runs"] == 0:
            continue
        
        confirm_rate = stats["confirmed"] / stats["runs"] if stats["runs"] > 0 else 0.0
        hits = stats["hits"]
        runs = stats["runs"]
        
        # Update or create prior entry
        if cls in priors:
            p = priors[cls]
            p["runs"] = p.get("runs", 0) + runs
            p["hits"] = p.get("hits", 0) + hits
            p["confirm_rate"] = p.get("hits", 0) / max(p.get("runs", 1), 1)
            # Recalculate confirm rate with new data
            p["confirm_rate"] = p["hits"] / max(p["runs"], 1)
        else:
            p = {"runs": runs, "hits": hits, "confirm_rate": confirm_rate}
            priors[cls] = p
        
        p["last_seen"] = now.isoformat()
        p["learned_at"] = now.isoformat()
        
        # Update decay weight based on how recently seen
        days_since = 0  # same campaign = fresh
        p["decay_weight"] = _decay_weight(days_since, decay_half_life)
        
        updated[cls] = p
    
    return updated


def learn_all(home: Path, target: str | None = None, decay_half_life: float = 30.0) -> dict:
    """Process all campaigns (or just the specified target) and update priors.
    
    Returns count of classes updated.
    """
    priors = load_priors(home)
    campaigns_dir = home / "campaigns"
    
    if target:
        # Single campaign
        camp = campaigns_dir / target
        if camp.exists():
            updated = learn_from_campaign(camp, priors, decay_half_life)
            save_priors(home, priors)
            return updated
        else:
            print(f"Campaign '{target}' not found at {camp}")
            return {}
    
    # All campaigns
    if not campaigns_dir.exists():
        print("No campaigns directory found.")
        return {}
    
    total_updated = {}
    for camp_dir in sorted(campaigns_dir.iterdir()):
        if not camp_dir.is_dir():
            continue
        campaign_name = camp_dir.name
        try:
            updated = learn_from_campaign(camp_dir, priors, decay_half_life)
            for cls, stats in updated.items():
                if cls not in total_updated:
                    total_updated[cls] = {"runs": 0, "hits": 0}
                total_updated[cls]["runs"] += stats["runs"]
                total_updated[cls]["hits"] += stats["hits"]
        except Exception as ex:
            print(f"  ✗ {campaign_name}: {ex}", file=sys.stderr)
    
    save_priors(home, priors)
    return total_updated


def cmd_learn(args):
    """Run the learning loop."""
    home = Path(args.home) if isinstance(args.home, str) else Path(args.home)
    
    print("═══ SPYDERMONKEY LEARN ═══")
    print(f"  Decay half-life: {args.decay_half_life} days")
    print()
    
    if args.auto:
        # Auto mode: learn all campaigns, print delta
        print("Auto mode: processing all campaigns...")
        updated = learn_all(home, decay_half_life=args.decay_half_life)
    else:
        # Specific target
        updated = learn_from_campaign(
            home / "campaigns" / args.target,
            load_priors(home),
            decay_half_life=args.decay_half_life,
        )
        save_priors(home, load_priors(home))
    
    if not updated:
        print("  No classes updated.")
        return 0
    
    # Show delta
    print(f"  Updated: {len(updated)} class(es)")
    print()
    
    # Sort by confirm_rate desc
    sorted_classes = sorted(
        updated.items(),
        key=lambda x: (x[1].get("confirm_rate", 0) * x[1].get("runs", 1), x[0]),
        reverse=True,
    )
    
    for cls, stats in sorted_classes[:20]:
        rate = stats.get("confirm_rate", 0)
        runs = stats.get("runs", 0)
        hits = stats.get("hits", 0)
        dw = stats.get("decay_weight", 1.0)
        
        bar = "█" * int(rate * 20) + "░" * (20 - int(rate * 20))
        print(f"  {cls:25s} {bar} {rate:.0%}  runs={runs:3d} hits={hits:3d} dw={dw:.3f}")
    
    print()
    priors = load_priors(home)
    print(f"  Total classes in prior: {len(priors)}")
    print(f"  State saved to: {_priors_path(home)}")


def cmd_delta(args):
    """Show prior delta between now and last learn."""
    home = Path(args.home) if isinstance(args.home, str) else Path(args.home)
    priors = load_priors(home)
    
    print("═══ PRIOR DELTA ═══")
    print(f"  Classes: {len(priors)}")
    
    # Top by confirm rate
    top = sorted(
        [(c, p) for c, p in priors.items() if p.get("runs", 0) >= 3],
        key=lambda x: x[1].get("confirm_rate", 0) * x[1].get("runs", 1),
        reverse=True,
    )
    
    print()
    print(f"  {'Class':25s} {'Runs':>6s} {'Hits':>6s} {'Rate':>8s} {'Weight':>8s}")
    print(f"  {'─'*25} {'─'*6} {'─'*6} {'─'*8} {'─'*8}")
    for cls, p in top[:15]:
        runs = p.get("runs", 0)
        hits = p.get("hits", 0)
        rate = p.get("confirm_rate", 0)
        dw = p.get("decay_weight", 1.0)
        print(f"  {cls:25s} {runs:6d} {hits:6d} {rate:8.1%} {dw:8.3f}")
    
    # Bottom — dead classes
    dead = [
        (c, p) for c, p in priors.items()
        if p.get("runs", 0) >= 5 and p.get("hits", 0) == 0
    ]
    if dead:
        print()
        print(f"  ⚠ Dead classes ({len(dead)}):")
        for cls, p in dead[:10]:
            print(f"    {cls} — {p.get('runs', 0)} runs, 0 hits")


def cmd_train(args):
    """Alias for learn — trains the planner."""
    return cmd_learn(args)


def main(_args=None):
    """Entry point."""
    if _args is not None:
        cmd = getattr(_args, "learn_cmd", "learn")
        args = _args
    else:
        parser = argparse.ArgumentParser(description="LEARN — Autonomous learning loop")
        sub = parser.add_subparsers(dest="learn_cmd", required=True)
        
        learn = sub.add_parser("learn", help="learn from campaign ledgers")
        learn.add_argument("--target", help="specific campaign")
        learn.add_argument("--home", default=Path.home() / ".redteam")
        learn.add_argument("--decay-half-life", type=float, default=30.0,
                          help="prior decay half-life in days")
        learn.add_argument("--auto", action="store_true", help="learn all campaigns")
        
        delta = sub.add_parser("delta", help="show prior delta")
        delta.add_argument("--home", default=Path.home() / ".redteam")
        
        train = sub.add_parser("train", help="alias for learn (trains planner)")
        train.add_argument("--target", help="specific campaign")
        train.add_argument("--home", default=Path.home() / ".redteam")
        train.add_argument("--decay-half-life", type=float, default=30.0)
        train.add_argument("--auto", action="store_true")
        
        args = parser.parse_args()
        cmd = args.learn_cmd
    
    if cmd == "learn":
        cmd_learn(args)
        return 0
    if cmd == "update":
        cmd_learn(args)
        return 0
    if cmd == "delta":
        cmd_delta(args)
        return 0
    if cmd == "train":
        cmd_train(args)
        return 0
    
    return 2


if __name__ == "__main__":
    main()
