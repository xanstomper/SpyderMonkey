#!/usr/bin/env python3
"""
SPYDERMONKEY Chain Synthesizer — autonomous chain generation from cross-campaign data.

Reads the MNEMOSYNE memory database (237 campaigns × 555 findings), extracts
cooccurrence patterns and logical enablement chains, scores them, and outputs
candidate chains for operator validation.

Usage:
  python3 chain_synthesize.py [--home ~/.redteam] [--top N] [--append] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


# Logical enablement rules: if class A is found, class B becomes plausible.
# These are domain-knowledge edges in the vulnerability graph.
ENABLEMENT_RULES = [
    ("AUTHN", "AUTHZ", "credential → privilege escalation"),
    ("AUTHN", "SESSION", "credential → session replay"),
    ("AUTHN", "BREACH_CORRELATION", "credential → cross-user access"),
    ("SESSION", "IDOR", "session token → cross-user access"),
    ("SESSION", "BIZLOGIC", "session replay → logic abuse"),
    ("IDOR", "BREACH_CORRELATION", "cross-user access → data exposure"),
    ("IDOR", "FINANCIAL_EXPLOIT", "cross-user access → fund manipulation"),
    ("SSRF", "AUTHN", "internal request → auth backend access"),
    ("SSRF", "BIZLOGIC", "internal request → service discovery"),
    ("SSRF", "SUPPLY_CHAIN", "internal request → config/secret access"),
    ("REDIRECT", "AUTHN", "open redirect → OAuth credential interception"),
    ("REDIRECT", "AUTHZ", "open redirect → privilege escalation flow"),
    ("XSS", "SESSION", "XSS → cookie/session theft"),
    ("XSS", "INJECTION", "XSS → code execution via stored payload"),
    ("INFORMATION_DISCLOSURE", "AUTHZ", "info leak → boundary understanding"),
    ("INFORMATION_DISCLOSURE", "SUPPLY_CHAIN", "info leak → third-party mapping"),
    ("CORS", "AUTHN", "CORS misconfig → credential exposure"),
    ("CORS", "SESSION", "CORS misconfig → session hijack"),
    ("JWt", "AUTHN", "JWT manipulation → auth bypass"),
    ("JWT", "AUTHZ", "JWT manipulation → privilege escalation"),
    ("BREACH_CORRELATION", "FINANCIAL_EXPLOIT", "correlated breach → fund attack"),
    ("BIZLOGIC", "FINANCIAL_EXPLOIT", "logic abuse → fund manipulation"),
    ("MISCONFIGURATION", "SUPPLY_CHAIN", "misconfig → third-party compromise"),
]


def _db_path(home: Path) -> Path:
    return home / "mnemosyne" / "memory.db"


def _load_chains(home: Path) -> list[dict]:
    p = home / "synthesized-chains.jsonl"
    if not p.exists():
        return []
    chains = []
    for line in p.read_text().splitlines():
        line = line.strip()
        if line:
            try:
                chains.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return chains


def _synth_path(home: Path) -> Path:
    return home / "synthesized-chains.jsonl"


def load_cooccurrence(db: sqlite3.Connection) -> dict[tuple[str, str], int]:
    """Load cooccurrence pairs: (class_a, class_b) → count."""
    cursor = db.cursor()
    cursor.execute("SELECT cls1, cls2, cnt FROM cooccurrence ORDER BY cnt DESC")
    result = {}
    for row in cursor.fetchall():
        key = (row[0].upper(), row[1].upper())
        result[key] = row[2]
    return result


def load_class_stats(db: sqlite3.Connection) -> dict[str, dict]:
    """Load class_stats: class → {confirmed, total, ...}."""
    cursor = db.cursor()
    cursor.execute("SELECT class, total_runs, total_hits FROM class_stats")
    result = {}
    for row in cursor.fetchall():
        result[row[0].upper()] = {
            "confirmed": row[2],
            "total": row[1],
        }
    return result


def load_campaign_meta(db: sqlite3.Connection) -> list[dict]:
    """Load campaign metadata for archetype info."""
    cursor = db.cursor()
    cursor.execute("SELECT campaign_id, archetypes FROM campaign_meta WHERE archetypes IS NOT NULL AND archetypes != '[]'")
    result = []
    for row in cursor.fetchall():
        try:
            archetypes = json.loads(row[1])
        except (json.JSONDecodeError, TypeError):
            archetypes = []
        result.append({"id": row[0], "archetypes": archetypes})
    return result


def build_candidate_chains(cooccurrence: dict, class_stats: dict, enablement: list) -> list[dict]:
    """Build candidate chains from cooccurrence pairs + enablement rules.
    
    Strategy:
    1. For each cooccurrence pair (A, B) with count > threshold,
       check if A→B is a logical enablement.
    2. Score by: cooccurrence_count * min(evidence_strength, hit_rate)
    3. Extend 2-hop chains if B→C also has strong cooccurrence.
    4. Score 3-hop chains similarly.
    """
    chains = []
    
    # Normalize enablement to a set
    enabled_pairs = set()
    for a, b, desc in enablement:
        enabled_pairs.add((a.upper(), b.upper()))
    
    # Phase 1: 2-hop chains
    for (cls_a, cls_b), count in cooccurrence.items():
        if count < 10:  # minimum cooccurrence threshold
            continue
        is_enabled = (cls_a, cls_b) in enabled_pairs
        # If not an explicit enablement rule, still flag as correlated
        strength = 1.0 if is_enabled else 0.5
        
        # Get hit rates for each class
        hit_a = class_stats.get(cls_a, {}).get("confirmed", 0) / max(class_stats.get(cls_a, {}).get("total", 1), 1)
        hit_b = class_stats.get(cls_b, {}).get("confirmed", 0) / max(class_stats.get(cls_b, {}).get("total", 1), 1)
        avg_hit = (hit_a + hit_b) / 2
        
        score = count * strength * max(avg_hit, 0.1)
        
        desc_text = next((d for a2, b2, d in enablement if a2.upper() == cls_a and b2.upper() == cls_b), "")
        
        chains.append({
            "chain": f"{cls_a}→{cls_b}:{cls_a.lower()}→{cls_b.lower()}",
            "hops": [cls_a, cls_b],
            "cooccurrence_count": count,
            "evidence_strength": strength,
            "avg_hit_rate": round(avg_hit, 2),
            "score": round(score, 2),
            "description": f"{cls_a}+{cls_b} cooccur {count}x ({desc_text})" if desc_text else f"{cls_a}+{cls_b} cooccur {count}x (correlated)",
            "confidence": min(0.9, round(0.3 + score / 100, 2)),
            "hops_detail": [
                {"class": cls_a, "description": f"Source class (confirmed in {class_stats.get(cls_a, {}).get('confirmed', 0)} campaigns)"},
                {"class": cls_b, "description": f"Target class (enabled via {cls_a} in {count} campaigns)"},
            ],
        })
    
    # Phase 2: 3-hop chains — find A→B→C where (A,B) and (B,C) are both strong
    pair_scores = {}
    for ch in chains:
        pair_scores[(ch["hops"][0], ch["hops"][1])] = ch
    
    for (cls_a, cls_b), ch_ab in pair_scores.items():
        if ch_ab["cooccurrence_count"] < 15:
            continue
        for (cls_x, cls_y), ch_bc in pair_scores.items():
            if cls_x == cls_b:  # B→C
                if ch_bc["cooccurrence_count"] < 10:
                    continue
                # Check C is not A (no loops)
                if cls_y == cls_a:
                    continue
                score = (ch_ab["cooccurrence_count"] * ch_bc["cooccurrence_count"]) / 3
                chains.append({
                    "chain": f"{cls_a}→{cls_b}→{cls_y}:{cls_a.lower()}→{cls_b.lower()}→{cls_y.lower()}",
                    "hops": [cls_a, cls_b, cls_y],
                    "cooccurrence_count": min(ch_ab["cooccurrence_count"], ch_bc["cooccurrence_count"]),
                    "evidence_strength": min(ch_ab["evidence_strength"], ch_bc["evidence_strength"]),
                    "avg_hit_rate": round((ch_ab["avg_hit_rate"] + ch_bc["avg_hit_rate"]) / 2, 2),
                    "score": round(score, 2),
                    "description": f"3-hop: {cls_a}→{cls_b} (×{ch_ab['cooccurrence_count']}) → {cls_y} (×{ch_bc['cooccurrence_count']})",
                    "confidence": min(0.85, round(0.25 + score / 200, 2)),
                    "hops_detail": [
                        {"class": cls_a, "description": "Source — established class"},
                        {"class": cls_b, "description": f"Bridge — {cls_a}→{cls_b} (×{ch_ab['cooccurrence_count']})"},
                        {"class": cls_y, "description": f"End — {cls_b}→{cls_y} (×{ch_bc['cooccurrence_count']})"},
                    ],
                })
    
    # Sort by score descending, deduplicate by chain name
    chains.sort(key=lambda c: c["score"], reverse=True)
    seen = set()
    unique = []
    for ch in chains:
        if ch["chain"] not in seen:
            seen.add(ch["chain"])
            unique.append(ch)
    
    return unique[:20]  # top 20


def cmd_synthesize(args):
    """Build and output candidate chains."""
    home = Path(args.home) if isinstance(args.home, str) else args.home
    db_path = _db_path(home)
    
    if not db_path.exists():
        print(f"✗ Memory DB not found at {db_path}. Run memory_engine.py build first.", file=sys.stderr)
        return 1
    
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    
    cooccurrence = load_cooccurrence(conn)
    class_stats = load_class_stats(conn)
    
    conn.close()
    
    candidates = build_candidate_chains(cooccurrence, class_stats, ENABLEMENT_RULES)
    
    if not candidates:
        print("No candidate chains found (need cooccurrence count ≥ 10).")
        return 0
    
    # Check existing chains to avoid duplicates
    existing = _load_chains(home)
    existing_names = {c.get("chain", "") for c in existing}
    
    output = []
    for ch in candidates:
        ch["generated_at"] = datetime.now(timezone.utc).isoformat()
        ch["generated_by"] = "chain_synthesize.py v8.4"
        output.append(ch)
        
        # Append to synthesized-chains.jsonl if requested
        if args.append and ch["chain"] not in existing_names:
            synth_file = _synth_path(home)
            synth_file.parent.mkdir(parents=True, exist_ok=True)
            with open(synth_file, "a") as f:
                f.write(json.dumps(ch) + "\n")
    
    if args.json:
        json.dump(output, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(f"═══ CHAIN SYNTHESIS — {len(output)} candidate(s) ═══")
        for ch in output[:args.top]:
            print(f"\n  CHAIN: {ch['chain']}")
            print(f"  SCORE: {ch['score']}  CONFIDENCE: {ch['confidence']}  CO-OCCUR: {ch['cooccurrence_count']}")
            print(f"  DESC:  {ch['description']}")
            for hop in ch.get("hops_detail", []):
                print(f"    ─→ {hop['class']}: {hop['description']}")
    
    return 0


def main():
    parser = argparse.ArgumentParser(description="Chain Synthesizer")
    parser.add_argument("--home", default=Path.home() / ".redteam", type=Path)
    parser.add_argument("--top", type=int, default=10, help="Max chains to show")
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument("--append", action="store_true", help="Append to synthesized-chains.jsonl")
    parser.add_argument("--dry-run", action="store_true", help="Don't write")
    args = parser.parse_args()
    
    sys.exit(cmd_synthesize(args) or 0)


if __name__ == "__main__":
    main()
