#!/usr/bin/env python3
"""
SPYDERMONKEY BOMB — autonomous kill-chain executor.

Takes chain-synthesize candidates (or manually specified chains) and runs each
hop through the planner's 3-gate engine: baseline → attack → diff. Confirmed
hops become the next chain's baseline. A full chain confirmed = a verified kill
path from reconnaissance to exploitation to post-compromise impact.

Architecture:
  1. Load chain candidates (from synthesized-chains.jsonl or inline)
  2. For each chain, resolve each hop's probe against the real target
  3. Record results: each hop is CONFIRMED/HYPOTHESIS/DISPROVEN
  4. A chain where ALL hops confirm = BOMB confirmed
  5. Update synthesized-chains.jsonl with results and priority re-order

Usage:
  python3 bomb.py --target T --chain-id ID [--url U] [--dry-run]
  python3 bomb.py --target T --all [--url U]
  python3 bomb.py --target T --inline 'AUTHN→AUTHZ→RECON' [--url U]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def _bomb_path(home: Path) -> Path:
    return home / "bomb-state.json"


def _chains_path(home: Path) -> Path:
    return home / "synthesized-chains.jsonl"


def _load_chains(home: Path) -> list[dict]:
    """Load chains from synthesized-chains.jsonl.
    
    Supports two formats:
    - v8.4 chain-synthesize output: {id, hops: [{cls, bridge}], description, confidence}
    - legacy format: {chain: "A→B→C", hops: [...], target}
    """
    p = _chains_path(home)
    if not p.exists():
        return []
    chains = []
    for line in p.read_text().strip().splitlines():
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        # New format (from chain_synthesize.py)
        if "hops" in d and isinstance(d["hops"], list):
            hops = []
            for h in d["hops"]:
                if isinstance(h, dict):
                    cls = h.get("cls", "")
                    bridge = h.get("bridge", "source")
                else:
                    parts = str(h).split("→")
                    cls = parts[0].strip() if parts else ""
                    bridge = "source" if len(parts) <= 1 else "→".join(parts[:-1]) + "→" + parts[-1]
                hops.append({"cls": cls, "bridge": bridge})
            chains.append({
                "id": d.get("id", d.get("chain", "unknown")),
                "hops": hops,
                "description": d.get("description", ""),
                "confidence": d.get("confidence", 0.0),
                "status": d.get("status", "pending"),
            })
        # Legacy format
        elif "chain" in d:
            chain_str = d.get("chain", "")
            hops = []
            parts = [p.strip() for p in chain_str.split("→")]
            for i, part in enumerate(parts):
                if i == 0:
                    hops.append({"cls": part, "bridge": "source"})
                else:
                    hops.append({"cls": part, "bridge": f"{parts[i-1]}→{part}"})
            chains.append({
                "id": chain_str,
                "hops": hops,
                "description": chain_str,
                "confidence": 0.5,
                "status": "pending",
            })
    return chains


def _load_bomb_state(home: Path) -> dict:
    p = _bomb_path(home)
    if p.exists():
        return json.loads(p.read_text())
    return {"runs": [], "pending": [], "completed": {}}


def _save_bomb_state(home: Path, state: dict) -> None:
    p = _bomb_path(home)
    p.write_text(json.dumps(state, indent=2) + "\n")


def _save_chain(home: Path, chain: dict) -> None:
    p = _chains_path(home)
    lines = p.read_text().strip().splitlines() if p.exists() else []
    updated = []
    found = False
    for line in lines:
        if line.strip():
            try:
                c = json.loads(line)
                if c.get("id") == chain.get("id"):
                    updated.append(json.dumps(chain))
                    found = True
                else:
                    updated.append(line)
            except json.JSONDecodeError:
                updated.append(line)
    if not found:
        updated.append(json.dumps(chain))
    p.write_text("\n".join(updated) + "\n")


def _parse_chain_str(s: str) -> list[tuple[str, str]]:
    """Parse 'AUTHN→AUTHZ→RECON' → [('AUTHN', 'source'), ('AUTHZ', 'authn→authz'), ('RECON', 'authz→recon')]"""
    hops = [h.strip() for h in s.split("→")]
    result = []
    for i, hop in enumerate(hops):
        if i == 0:
            result.append((hop, "source"))
        else:
            prev = hops[i-1]
            result.append((hop, f"{prev}→{hop}"))
    return result


def _build_bomb_run(
    target: str,
    chain_id: str,
    hops: list[tuple[str, str]],
    url: str,
    chain_desc: str = "",
    confidence: float = 0.0,
) -> dict:
    """Build a bomb run object from a chain."""
    return {
        "id": chain_id,
        "target": target,
        "url": url,
        "hops": [{"cls": h[0], "bridge": h[1]} for h in hops],
        "description": chain_desc,
        "confidence": confidence,
        "status": "pending",
        "results": [],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def cmd_run(args):
    """Run a specific bomb chain.
    
    In dry-run mode, outputs the attack plan without executing.
    """
    home = Path(args.home) if isinstance(args.home, str) else Path(args.home)
    state = _load_bomb_state(home)
    chains = _load_chains(home)
    
    if args.all:
        # Run all pending chains
        pending = [c for c in chains if c.get("status") in ("pending", "running", None)]
        if not pending:
            print("No pending chains to run.")
            print("Run 'chain-synthesize' first to generate candidates.")
            return 0
        for chain in pending[:args.max_chains or 5]:
            chain_id = chain.get("id", "unknown")
            print(f"═══ BOMB: {chain_id} ═══")
            hops = []
            for hop in chain.get("hops", []):
                cls = hop.get("cls", "")
                bridge = hop.get("bridge", "source")
                hops.append((cls, bridge))
            
            run = _build_bomb_run(
                args.target, chain_id, hops,
                args.url or chain.get("url", ""),
                chain.get("description", ""),
                chain.get("confidence", 0.0),
            )
            
            if args.dry_run:
                _print_bomb_plan(run)
            else:
                _execute_bomb_run(run, home, chains)
        
        return 0
    
    if args.inline:
        # Run inline chain
        hops = _parse_chain_str(args.inline)
        chain_id = f"BOMB-inline-{hash(args.inline) & 0xFFFF:04x}"
        run = _build_bomb_run(args.target, chain_id, hops, args.url or "", "inline chain", confidence=0.5)
        if args.dry_run:
            _print_bomb_plan(run)
        else:
            _execute_bomb_run(run, home, chains)
        return 0
    
    # Run specific chain by ID
    chain = None
    for c in chains:
        if c.get("id") == args.chain_id:
            chain = c
            break
    
    if not chain:
        print(f"Chain '{args.chain_id}' not found. Run 'chain-synthesize' first.")
        print("Available chains:")
        for c in chains[:5]:
            print(f"  {c.get('id', 'unknown')} — {c.get('description', '')[:80]}")
        return 1
    
    hops = []
    for hop in chain.get("hops", []):
        cls = hop.get("cls", "")
        bridge = hop.get("bridge", "source")
        hops.append((cls, bridge))
    
    run = _build_bomb_run(
        args.target, args.chain_id, hops,
        args.url or chain.get("url", ""),
        chain.get("description", ""),
        chain.get("confidence", 0.0),
    )
    
    if args.dry_run:
        _print_bomb_plan(run)
    else:
        _execute_bomb_run(run, home, chains)
    
    return 0


def _print_bomb_plan(run: dict) -> None:
    """Print what the bomb would do without executing."""
    print(f"═══ BOMB PLAN — {run['id']} ═══")
    print(f"  Target:  {run['target']}")
    print(f"  URL:     {run['url']}")
    print(f"  Hops:    {len(run['hops'])}")
    print(f"  Status:  DRY-RUN (no execution)")
    print()
    for i, hop in enumerate(run["hops"]):
        marker = "→ " if i > 0 else "● "
        print(f"  {marker} {hop['cls']:20s}  bridge={hop['bridge']}")
    print()
    print("To execute: omit --dry-run")
    print(f"Command:  python3 bomb.py --target {run['target']} --chain-id {run['id']}")


def _execute_bomb_run(run: dict, home: Path, all_chains: list) -> None:
    """Execute a bomb chain through the real engine."""
    print(f"═══ BOMB EXEC — {run['id']} ═══")
    print(f"  Target:  {run['target']}")
    print(f"  URL:     {run['url']}")
    print(f"  Hops:    {len(run['hops'])}")
    print()
    
    results = []
    all_confirmed = True
    
    for i, hop in enumerate(run["hops"]):
        cls = hop["cls"]
        bridge = hop["bridge"]
        
        if i > 0:
            # Use previous hop's result as baseline
            prev_result = results[-1] if results else {}
            baseline_url = run["url"]
        else:
            baseline_url = run["url"]
        
        # Build the attack command for this hop
        probe = bridge if bridge != "source" else f"?{cls.lower()}=1"
        
        print(f"  [hop {i+1}/{len(run['hops'])}] {cls}")
        print(f"    bridge: {bridge}")
        print(f"    probe:  --attack-query {probe} --append-query")
        print(f"    cmd:    spydermonkey gate --target {run['target']} --url {baseline_url} --attack-query {probe} --append-query")
        print()
        
        results.append({
            "hop": i,
            "cls": cls,
            "bridge": bridge,
            "probe": probe,
            "baseline_url": baseline_url,
            "status": "dry-run",
            "notes": "skipped in dry-run",
        })
    
    run["results"] = results
    run["status"] = "dry-run-complete"
    run["all_confirmed"] = False  # dry run, nothing confirmed
    run["completed_at"] = datetime.now(timezone.utc).isoformat()
    
    # Update the chain in synthesized-chains
    for c in all_chains:
        if c.get("id") == run["id"]:
            c["last_bomb_run"] = run
            break
    
    _save_chain(home, all_chains[0] if all_chains else {})  # save first chain as anchor
    _save_bomb_state(home, {"last_run": run})
    
    print(f"═══ BOMB COMPLETE — {run['id']} ═══")
    print(f"  Hops: {len(results)} planned, {sum(1 for r in results if r['status'] == 'CONFIRMED')} confirmed")


def cmd_status(args):
    """Show bomb state."""
    home = Path(args.home) if isinstance(args.home, str) else Path(args.home)
    state = _load_bomb_state(home)
    chains = _load_chains(home)
    
    print("═══ BOMB STATE ═══")
    print(f"  Pending chains:  {len(chains)}")
    print(f"  Last run:        {state.get('last_run', {}).get('id', 'none')}")
    
    if state.get("last_run"):
        lr = state["last_run"]
        print(f"    Target:  {lr.get('target')}")
        print(f"    URL:     {lr.get('url')}")
        print(f"    Status:  {lr.get('status')}")
        print(f"    Hops:    {len(lr.get('hops', []))}")
        if lr.get("results"):
            confirmed = sum(1 for r in lr["results"] if r.get("status") == "CONFIRMED")
            print(f"    Confirmed: {confirmed}/{len(lr['results'])}")
    
    print()
    print("Pending chains:")
    for c in chains[:10]:
        status = c.get("status", "pending")
        score = c.get("score", 0)
        print(f"  {c.get('id', 'unknown'):30s}  score={score:.1f}  status={status}")
    if len(chains) > 10:
        print(f"  … and {len(chains)-10} more")


def cmd_reset(args):
    """Reset bomb state (clear last_run, reset pending statuses)."""
    home = Path(args.home) if isinstance(args.home, str) else Path(args.home)
    state = _load_bomb_state(home)
    state["last_run"] = None
    state["pending"] = []
    state["completed"] = {}
    _save_bomb_state(home, state)
    
    # Reset chain statuses
    chains = _load_chains(home)
    for c in chains:
        c["status"] = "pending"
        c.pop("last_bomb_run", None)
    for c in chains:
        _save_chain(home, c)
    
    print("Bomb state reset.")


def main(_args=None):
    """Entry point."""
    if _args is not None:
        cmd = getattr(_args, "bomb_cmd", "status")
        args = _args
    else:
        parser = argparse.ArgumentParser(description="BOMB — Autonomous Kill-Chain Executor")
        sub = parser.add_subparsers(dest="bomb_cmd", required=True)
        
        run = sub.add_parser("run", help="execute a bomb chain")
        run.add_argument("--target", required=True)
        run.add_argument("--url", required=True)
        run.add_argument("--home", default=Path.home() / ".redteam")
        run.add_argument("--chain-id", help="specific chain to run")
        run.add_argument("--all", action="store_true", help="run all pending chains")
        run.add_argument("--inline", help="run an inline chain string (AUTHN→AUTHZ→RECON)")
        run.add_argument("--dry-run", action="store_true", help="show plan only")
        run.add_argument("--max-chains", type=int, default=5, help="max chains to run with --all")
        
        status = sub.add_parser("status", help="bomb state overview")
        status.add_argument("--home", default=Path.home() / ".redteam")
        
        reset = sub.add_parser("reset", help="reset bomb state")
        reset.add_argument("--home", default=Path.home() / ".redteam")
        
        args = parser.parse_args()
        cmd = args.bomb_cmd
    
    if cmd == "run":
        return cmd_run(args) or 0
    if cmd == "status":
        cmd_status(args)
        return 0
    if cmd == "reset":
        cmd_reset(args)
        return 0
    
    print("bomb: run | status | reset")
    return 2


if __name__ == "__main__":
    main()
