#!/usr/bin/env python3
"""
SPYDERMONKEY SHIKI — autonomous command and control.

The 8th mandate (The Command) conducts the entire family as one coordinated
assault. It reads campaign state, identifies gaps, sequences mandates in
optimal order, and dispatches each mandate in turn — absorbing results,
adapting to failures, and escalating when confirmed findings open new lanes.

Architecture:
  Phase 0: barbican (shield/posture) — always first
  Phase 1: holyshit (finder/recon) — maps the estate
  Phase 2: undercroft (descent) — live auto-engagement
  Phase 3: 3am (performer) — universal sweep
  Phase 4: kairo (synthesizer) — findings → attacks → chains
  Phase 5: kaisha (ladder) — depth below foothold
  Phase 6: shukaku (harvester) — catalog/price/disclose
  Phase 7: shiki (command) — orchestrates above, runs detection rules

Usage:
  python3 shiki.py --target T --url U --domain D [--parallel] [--close]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


MANDATE_SEQUENCE = [
    "barbican",
    "holyshit",
    "undercroft",
    "3am",
    "kairo",
    "kaisha",
    "shukaku",
    "shiki",
]

# What command each mandate runs
MANDATE_COMMANDS = {
    "barbican":   "barbican posture --target {{target}}",
    "holyshit":   "holyshit recon --domain {{domain}} && holyshit dossier --target {{target}}",
    "undercroft": "undercroft run --target {{target}} --url {{url}} --domain {{domain}}",
    "3am":        "3AM sweep --target {{target}}",
    "kairo":      "kairo forge --target {{target}} && kairo chain --target {{target}} --write",
    "kaisha":     "kaisha ladder --target {{target}} --host {{target}}",
    "shukaku":    "shukaku harvest --target {{target}}",
    "shiki":      "shiki guard --target {{target}}",
}

# Which phases each mandate completes
MANDATE_PHASES = {
    "barbican":   "scope_analysis",
    "holyshit":   "passive_recon",
    "undercroft": "active_recon",
    "3am":        "authentication_testing",
    "kairo":      "api_security",
    "kaisha":     "infrastructure",
    "shukaku":    "post_compromise",
    "shiki":      "detection",
}


def _shiki_path(home: Path) -> Path:
    return home / "shiki-state.json"


def _load_shiki_state(home: Path) -> dict:
    p = _shiki_path(home)
    if p.exists():
        return json.loads(p.read_text())
    return {
        "assaults": [],
        "last_assault": None,
        "auto_mode": False,
    }


def _save_shiki_state(home: Path, state: dict) -> None:
    p = _shiki_path(home)
    p.write_text(json.dumps(state, indent=2) + "\n")


def cmd_run(args):
    """Execute a full shiki assault."""
    home = Path(args.home) if isinstance(args.home, str) else Path(args.home)
    state = _load_shiki_state(home)
    
    target = args.target
    url = args.url or ""
    domain = args.domain or url.rsplit("/", 1)[0].split(":")[-1] if url else target
    
    # Build assault record
    assault = {
        "id": f"ASSAULT-{len(state.get('assaults', [])) + 1:03d}",
        "target": target,
        "url": url,
        "domain": domain,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "phases": [],
        "status": "running",
        "parallel": args.parallel,
    }
    
    print("═══════════════════════════════════════════════════")
    print("  SHIKI — THE COMMAND")
    print("  Coordinated family assault")
    print("═══════════════════════════════════════════════════")
    print()
    print(f"  Target: {target}")
    print(f"  URL:    {url or '(not set — planner decides)'}")
    print(f"  Domain: {domain or '(from url or target)'}")
    print(f"  Mandates: {' → '.join(MANDATE_SEQUENCE)}")
    print(f"  Mode:   {'parallel' if args.parallel else 'sequential'}")
    print()
    
    completed = []
    failed = []
    
    for mandate in MANDATE_SEQUENCE:
        cmd = MANDATE_COMMANDS.get(mandate, f"{mandate} --target {{target}}")
        full_cmd = cmd.replace("{{target}}", target)
        full_cmd = full_cmd.replace("{{url}}", url)
        full_cmd = full_cmd.replace("{{domain}}", domain)
        
        # Skip mandates that need url but we don't have one
        if "{{url}}" in full_cmd and not url:
            print(f"  ⊘ {mandate:12s} — skipped (no url)")
            completed.append({"mandate": mandate, "status": "skipped_no_url"})
            continue
        
        if "{{domain}}" in full_cmd and not domain:
            # domain is usually target, try with target
            full_cmd = full_cmd.replace("{{domain}}", target)
        
        print(f"  ▸ {mandate:12s} — {MANDATE_PHASES[mandate]}")
        print(f"    cmd:  {full_cmd}")
        
        if args.dry_run:
            print(f"    status: DRY-RUN")
            completed.append({"mandate": mandate, "status": "dry-run", "cmd": full_cmd})
            time.sleep(0.1)  # brief pause between mandates
            continue
        
        # Execute via subprocess (or ideally via spydermonkey internal dispatch)
        try:
            proc = subprocess.run(
                ["python3", "/home/jewboy420/spydermonkey/scripts/spydermonkey.py"] + full_cmd.split(),
                capture_output=True,
                text=True,
                timeout=args.timeout or 120,
            )
            status = "confirmed" if proc.returncode == 0 else "failed"
            output = (proc.stdout or "")[:200]
            print(f"    status: {status} (exit={proc.returncode})")
            if output:
                print(f"    out:    {output[:100]}")
            completed.append({
                "mandate": mandate,
                "status": status,
                "cmd": full_cmd,
                "exit": proc.returncode,
                "output_preview": output[:200],
            })
        except subprocess.TimeoutExpired:
            print(f"    status: TIMEOUT ({args.timeout}s)")
            completed.append({"mandate": mandate, "status": "timeout", "timeout": args.timeout})
            failed.append(mandate)
        except Exception as ex:
            print(f"    status: ERROR — {ex}")
            completed.append({"mandate": mandate, "status": "error", "error": str(ex)})
            failed.append(mandate)
        
        if args.parallel:
            time.sleep(0.5)  # brief stagger for parallel safety
    
    assault["phases"] = completed
    assault["completed_at"] = datetime.now(timezone.utc).isoformat()
    assault["status"] = "complete"
    assault["failed"] = failed
    
    # Save state
    if "assaults" not in state:
        state["assaults"] = []
    state["assaults"].append(assault)
    state["last_assault"] = assault
    _save_shiki_state(home, state)
    
    # Print summary
    print()
    print("═══════════════════════════════════════════════════")
    print("  ASSAULT SUMMARY")
    print("═══════════════════════════════════════════════════")
    for c in completed:
        icon = "✓" if c["status"] == "confirmed" else ("⊘" if c["status"] == "skipped_no_url" else "✗")
        print(f"  {icon} {c['mandate']:12s} — {c['status']}")
    
    if failed:
        print()
        print(f"  ⚠ Failed: {', '.join(failed)}")
        print(f"  Next: fix scope/url issues, then run again")
    
    print(f"  State saved to: {_shiki_path(home)}")


def cmd_status(args):
    """Show shiki assault history."""
    home = Path(args.home) if isinstance(args.home, str) else Path(args.home)
    state = _load_shiki_state(home)
    
    print("═══ SHIKI STATE ═══")
    print(f"  Total assaults: {len(state.get('assaults', []))}")
    print(f"  Auto mode: {state.get('auto_mode', False)}")
    
    if state.get("last_assault"):
        la = state["last_assault"]
        print(f"\n  Last assault: {la.get('id', 'unknown')}")
        print(f"    Target:  {la.get('target')}")
        print(f"    Started: {la.get('started_at')}")
        print(f"    Status:  {la.get('status')}")
        
        for p in la.get("phases", []):
            icon = "✓" if p.get("status") == "confirmed" else ("⊘" if p.get("status") == "skipped_no_url" else "✗")
            print(f"    {icon} {p.get('mandate', '?'):12s} — {p.get('status', '?')}")
    
    print(f"\n  State file: {_shiki_path(home)}")


def cmd_auto(args):
    """Enable/disable auto-assault mode."""
    home = Path(args.home) if isinstance(args.home, str) else Path(args.home)
    state = _load_shiki_state(home)
    
    if args.action == "on":
        state["auto_mode"] = True
        print("Auto mode ON — shiki will auto-run assaults when new campaigns are detected")
    else:
        state["auto_mode"] = False
        print("Auto mode OFF")
    
    state["auto_last_run"] = datetime.now(timezone.utc).isoformat()
    _save_shiki_state(home, state)


def main(_args=None):
    """Entry point."""
    if _args is not None:
        cmd = getattr(_args, "shiki_cmd", "status")
        args = _args
    else:
        parser = argparse.ArgumentParser(description="SHIKI — The Command (Mandate 8)")
        sub = parser.add_subparsers(dest="shiki_cmd", required=True)
        
        run = sub.add_parser("run", help="execute a full coordinated assault")
        run.add_argument("--target", required=True)
        run.add_argument("--url", default="")
        run.add_argument("--domain", default="")
        run.add_argument("--home", default=Path.home() / ".redteam")
        run.add_argument("--parallel", action="store_true")
        run.add_argument("--dry-run", action="store_true")
        run.add_argument("--timeout", type=int, default=120)
        
        status = sub.add_parser("status", help="assault history")
        status.add_argument("--home", default=Path.home() / ".redteam")
        
        auto = sub.add_parser("auto", help="toggle auto-assault mode")
        auto.add_argument("action", choices=["on", "off"])
        auto.add_argument("--home", default=Path.home() / ".redteam")
        
        args = parser.parse_args()
        cmd = args.shiki_cmd
    
    if cmd == "run":
        cmd_run(args)
        return 0
    if cmd == "status":
        cmd_status(args)
        return 0
    if cmd == "auto":
        cmd_auto(args)
        return 0
    
    return 2


if __name__ == "__main__":
    main()
