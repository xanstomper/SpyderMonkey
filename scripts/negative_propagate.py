#!/usr/bin/env python3
"""
SPYDERMONKEY Negative Result Propagator — cross-campaign negative result sharing.

After ONE campaign proves a probe is disproven/false-positive, all future
campaigns automatically skip it.

Usage:
  python3 negative_propagate.py build [--home ~/.redteam]
  python3 negative_propagate.py check --class CLASS --probe FINGERPRINT --endpoint URL [--home ~/.redteam]
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


def _neg_path(home: Path) -> Path:
    return home / "memory" / "proven-negatives.json"


def normalize_probe(probe: str) -> str:
    """Normalize a probe URL/endpoint for cross-campaign matching.
    
    Strips UUIDs, timestamps, random query params, and specific values
    to create a reusable fingerprint.
    """
    # Strip UUIDs
    result = re.sub(r'[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}', 'UUID', probe)
    # Strip hex strings (>8 chars)
    result = re.sub(r'[a-f0-9]{9,}', 'HEX', result)
    # Strip long base64url strings
    result = re.sub(r'[A-Za-z0-9_-]{40,}', 'B64', result)
    # Strip specific numbers that look like IDs/timestamps
    result = re.sub(r'userId=\d+', 'userId=NUM', result)
    result = re.sub(r'uid=\d+', 'uid=NUM', result)
    result = re.sub(r'path=[^&]+', 'path=PROBE', result)
    result = re.sub(r'code=[^&]+', 'code=PROBE', result)
    return result.strip()


def build_negatives(home: Path) -> dict:
    """Build proven-negatives.json from the MNEMOSYNE memory DB."""
    db_path = home / "mnemosyne" / "memory.db"
    if not db_path.exists():
        print(f"✗ Memory DB not found at {db_path}", file=sys.stderr)
        return {}
    
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()
    
    # Load negative results
    cursor.execute("SELECT cls, method, asset, reason, campaign_hash, created FROM negative_result")
    negatives = {}
    
    for row in cursor.fetchall():
        cls = row[0].upper()
        method = row[1] or ""
        asset = row[2] or ""
        reason = row[3] or ""
        campaign = row[4] or "unknown"
        created = row[5] or datetime.now(timezone.utc).isoformat()
        
        # Key: CLASS|normalized_asset|normalized_method
        key = f"{cls}|{normalize_probe(asset)}|{normalize_probe(method)}"
        
        if key not in negatives:
            negatives[key] = {
                "disproven_at": created,
                "by_campaign": campaign,
                "note": reason,
                "class": cls,
                "normalized_probe": normalize_probe(method),
                "normalized_endpoint": normalize_probe(asset),
            }
    
    conn.close()
    
    # Write to disk
    neg_path = _neg_path(home)
    neg_path.parent.mkdir(parents=True, exist_ok=True)
    with open(neg_path, 'w') as f:
        json.dump(negatives, f, indent=2)
    
    print(f"Proven negatives: {len(negatives)} keys written to {neg_path}")
    return negatives


def add_negative_probe(home: Path, cls: str, endpoint: str, probe: str, note: str = "", campaign: str = "") -> None:
    """Add a single negative finding to the proven-negatives index.
    
    Called from cmd_absorb when a FALSE_POSITIVE or DISPROVEN finding is registered.
    """
    neg_path = _neg_path(home)
    if not neg_path.exists():
        negatives = {}
    else:
        try:
            negatives = json.loads(neg_path.read_text())
        except (json.JSONDecodeError, OSError):
            negatives = {}
    
    cls = cls.upper()
    norm_endpoint = normalize_probe(endpoint)
    norm_probe = normalize_probe(probe)
    
    key = f"{cls}|{norm_endpoint}|{norm_probe}"
    
    if key not in negatives:
        negatives[key] = {
            "disproven_at": datetime.now(timezone.utc).isoformat(),
            "by_campaign": campaign or "unknown",
            "note": note or "absorbed as FALSE_POSITIVE/DISPROVEN",
            "class": cls,
            "normalized_probe": norm_probe,
            "normalized_endpoint": norm_endpoint,
        }
        with open(neg_path, 'w') as f:
            json.dump(negatives, f, indent=2)
        print(f"  [negative] {key} recorded for cross-campaign propagation")


def is_negative(home: Path, cls: str, probe: str = "", endpoint: str = "") -> bool | None:
    """Check if a probe has been proven negative in any campaign.
    
    Returns:
        True if proven negative (skip this probe)
        False if no negative exists (safe to probe)
        None if index not found (pass through — fail-open)
    """
    neg_path = _neg_path(home)
    if not neg_path.exists():
        return None  # no index yet, pass through
    
    try:
        negatives = json.loads(neg_path.read_text())
    except (json.JSONDecodeError, OSError):
        return None  # corrupt index, pass through
    
    cls_upper = cls.upper()
    norm_endpoint = normalize_probe(endpoint)
    norm_probe = normalize_probe(probe)
    
    # Exact match
    key = f"{cls_upper}|{norm_endpoint}|{norm_probe}"
    if key in negatives:
        return True
    
    # Partial match: CLASS|endpoint
    if norm_endpoint:
        partial_key = f"{cls_upper}|{norm_endpoint}|"
        for k in negatives:
            if k.startswith(partial_key):
                return True
    
    # Class-level match (broad)
    broad_key = f"{cls_upper}||"
    for k in negatives:
        if k.startswith(broad_key):
            return True
    
    return False


def cmd_build(args):
    """Build the proven-negatives index from memory DB."""
    home = Path(args.home) if isinstance(args.home, str) else args.home
    negatives = build_negatives(home)
    print(f"Built {len(negatives)} proven-negative entries.")
    return 0


def cmd_check(args):
    """Check if a probe is in the proven-negatives index."""
    home = Path(args.home) if isinstance(args.home, str) else args.home
    result = is_negative(
        home,
        cls=getattr(args, "cls", "") or "",
        probe=args.probe or "",
        endpoint=args.endpoint or "",
    )
    
    if result is True:
        # Load and show the negative details
        neg_path = _neg_path(home)
        if neg_path.exists():
            negatives = json.loads(neg_path.read_text())
            cls_upper = getattr(args, "cls", "") or ""
            norm_endpoint = normalize_probe(args.endpoint or "")
            norm_probe = normalize_probe(args.probe or "")
            
            key = f"{cls_upper}|{norm_endpoint}|{norm_probe}"
            if key in negatives:
                n = negatives[key]
                print(f"PROVEN NEGATIVE: {getattr(args, 'cls', '')}/{args.probe or args.endpoint}")
                print(f"  Disproven: {n['disproven_at']}")
                print(f"  By campaign: {n['by_campaign']}")
                print(f"  Note: {n['note'][:200]}")
                sys.exit(0)  # signal skip
    
    elif result is False:
        print("CLEAR: no proven negative for this probe.")
    else:
        print("UNKNOWN: no proven-negatives index found. Pass through.")
    
    sys.exit(1 if result is True else 0)


def cmd_propagate(args):
    """Propagate a new negative finding into the index.
    
    Called from cmd_absorb when a FALSE_POSITIVE or DISPROVEN finding is registered.
    """
    home = Path(args.home) if isinstance(args.home, str) else args.home
    cls = (getattr(args, "cls", "") or "").upper()
    endpoint = args.endpoint or ""
    probe = args.probe or ""
    note = args.note or ""
    campaign = args.campaign or "unknown"
    
    neg_path = _neg_path(home)
    negatives: dict = {}
    if neg_path.exists():
        try:
            negatives = json.loads(neg_path.read_text())
        except json.JSONDecodeError:
            pass
    
    key = f"{cls}|{normalize_probe(endpoint)}|{normalize_probe(probe)}" if (endpoint or probe) else cls
    
    if key in negatives:
        print(f"Already exists: {key}")
        return 0
    
    negatives[key] = {
        "disproven_at": datetime.now(timezone.utc).isoformat(),
        "by_campaign": campaign,
        "note": note,
        "class": cls,
        "normalized_probe": normalize_probe(probe),
        "normalized_endpoint": normalize_probe(endpoint),
    }
    
    neg_path.parent.mkdir(parents=True, exist_ok=True)
    with open(neg_path, 'w') as f:
        json.dump(negatives, f, indent=2)
    
    print(f"Added negative: {key}")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Negative Result Propagator")
    sub = parser.add_subparsers(dest="cmd")
    
    build_p = sub.add_parser("build", help="Build proven-negatives from DB")
    build_p.add_argument("--home", default=Path.home() / ".redteam", type=Path)
    
    check_p = sub.add_parser("check", help="Check if probe is proven negative")
    check_p.add_argument("--class", required=True)
    check_p.add_argument("--probe", default="")
    check_p.add_argument("--endpoint", default="")
    check_p.add_argument("--home", default=Path.home() / ".redteam", type=Path)
    
    prop_p = sub.add_parser("propagate", help="Add a new negative result")
    prop_p.add_argument("--class", required=True)
    prop_p.add_argument("--probe", default="")
    prop_p.add_argument("--endpoint", default="")
    prop_p.add_argument("--note", default="")
    prop_p.add_argument("--campaign", default="unknown")
    prop_p.add_argument("--home", default=Path.home() / ".redteam", type=Path)
    
    args = parser.parse_args()
    
    cmd_map = {
        "build": cmd_build,
        "check": cmd_check,
        "propagate": cmd_propagate,
    }
    
    handler = cmd_map.get(args.cmd)
    if handler:
        sys.exit(handler(args) or 0)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
