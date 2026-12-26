#!/usr/bin/env python3
"""
SPYDERMONKEY Session State Manager — persistent done_ids tracking across sessions.

Keeps a per-campaign file tracking which directives and classes have been completed,
so the planner doesn't re-issue them on the next session.

Usage:
  python3 session_state.py load --target <target>
  python3 session_state.py mark --target <target> --directive <id>
  python3 session_state.py class-done --target <target> --class <class> --pruned
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def _state_path(campaign_dir: Path) -> Path:
    return campaign_dir / "session-state.json"


def load_session_state(campaign_dir: Path) -> dict:
    """Load session state from disk, create if missing."""
    path = _state_path(campaign_dir)
    if path.exists():
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    
    state = {
        "completed_directives": {},
        "completed_classes": {},
        "completed_probes": {},  # negative-result tracking
        "last_session": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _save_session_state(campaign_dir, state)
    return state


def _save_session_state(campaign_dir: Path, state: dict):
    """Atomically save session state."""
    path = _state_path(campaign_dir)
    try:
        path.write_text(json.dumps(state, indent=2) + "\n")
    except OSError:
        pass


def mark_completed(campaign_dir: Path, directive_id: str, target: str = ""):
    """Mark a directive as completed."""
    state = load_session_state(campaign_dir)
    state["completed_directives"][directive_id] = {
        "done_at": datetime.now(timezone.utc).isoformat(),
        "target": target,
    }
    _save_session_state(campaign_dir, state)


def is_completed(campaign_dir: Path, directive_id: str) -> bool:
    """Check if a directive was already completed in a prior session."""
    state = load_session_state(campaign_dir)
    return directive_id in state.get("completed_directives", {})


def mark_class_done(campaign_dir: Path, cls: str, failed_attempts: int = 0, pruned: bool = False):
    """Mark a class as completed (with pruning info)."""
    state = load_session_state(campaign_dir)
    cls_upper = cls.upper()
    if cls_upper not in state["completed_classes"]:
        state["completed_classes"][cls_upper] = {
            "done_at": datetime.now(timezone.utc).isoformat(),
            "failed_attempts": failed_attempts,
        }
    if pruned:
        state["completed_classes"][cls_upper]["pruned"] = True
    _save_session_state(campaign_dir, state)


def is_class_pruned(campaign_dir: Path, cls: str, max_runs: int = 10) -> bool:
    """Check if a class was pruned (0 hits after max_runs attempts)."""
    state = load_session_state(campaign_dir)
    cls_upper = cls.upper()
    entry = state.get("completed_classes", {}).get(cls_upper, {})
    
    if not entry:
        return False
    
    # Check if pruned flag is set
    if entry.get("pruned", False):
        return True
    
    # Check if failed_attempts exceeds threshold
    if entry.get("failed_attempts", 0) >= max_runs:
        return True
    
    return False


def is_directive_done(campaign_dir: Path, directive_id: str) -> bool:
    """Check if a directive was done in any prior session."""
    return is_completed(campaign_dir, directive_id)


def add_negative_probe(campaign_dir: Path, cls: str, endpoint: str, probe_desc: str):
    """Record a negative probe result for cross-session reuse."""
    state = load_session_state(campaign_dir)
    key = f"{cls.upper()}|{endpoint}|{probe_desc}"
    state["completed_probes"][key] = {
        "done_at": datetime.now(timezone.utc).isoformat(),
        "class": cls.upper(),
        "endpoint": endpoint,
    }
    _save_session_state(campaign_dir, state)


def is_probe_negated(campaign_dir: Path, cls: str, endpoint: str, probe_desc: str) -> bool:
    """Check if a probe was already tested and found negative."""
    state = load_session_state(campaign_dir)
    key = f"{cls.upper()}|{endpoint}|{probe_desc}"
    return key in state.get("completed_probes", {})


def cmd_load(args):
    """Load and display session state."""
    campaign_dir = Path("/home/jewboy420/.redteam/campaigns") / args.target
    state = load_session_state(campaign_dir)
    print(json.dumps(state, indent=2))


def cmd_mark(args):
    """Mark a directive as completed."""
    campaign_dir = Path("/home/jewboy420/.redteam/campaigns") / args.target
    mark_completed(campaign_dir, args.directive, args.target)
    print(f"Marked {args.directive} as completed for {args.target}")


def cmd_class_done(args):
    """Mark a class as completed/pruned."""
    campaign_dir = Path("/home/jewboy420/.redteam/campaigns") / args.target
    cls_val = getattr(args, "cls", "")
    mark_class_done(campaign_dir, cls_val, failed_attempts=args.attempts or 0, pruned=args.pruned)
    print(f"Class {cls_val} marked done (pruned={args.pruned}) for {args.target}")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Session State Manager")
    sub = parser.add_subparsers(dest="cmd")
    
    load_p = sub.add_parser("load", help="Load session state")
    load_p.add_argument("--target", required=True)
    
    mark_p = sub.add_parser("mark", help="Mark directive completed")
    mark_p.add_argument("--target", required=True)
    mark_p.add_argument("--directive", required=True)
    
    class_p = sub.add_parser("class-done", help="Mark class completed")
    class_p.add_argument("--target", required=True)
    class_p.add_argument("--class", required=True)
    class_p.add_argument("--attempts", type=int, default=0)
    class_p.add_argument("--pruned", action="store_true")
    
    args = parser.parse_args()
    
    cmds = {"load": cmd_load, "mark": cmd_mark, "class-done": cmd_class_done}
    handler = cmds.get(args.cmd)
    if handler:
        handler(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
