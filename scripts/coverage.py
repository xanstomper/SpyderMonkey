#!/usr/bin/env python3
"""
SPYDERMONKEY COVERAGE — gap analysis and lane completeness checker.

Scans the target's confirmed classes against the full taxonomy, identifies
uncovered attack surfaces, and generates prioritized coverage plans.

Usage:
  python3 coverage.py --target T [--url U] [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def _coverage_path(home: Path) -> Path:
    return home / "coverage.json"


def _get_class_taxonomy() -> dict:
    """Return the full class taxonomy with categories."""
    return {
        # Injection
        "INJECTION": {"cat": "injection", "desc": "SQLi, NoSQLi, command, template, LDAP, XML"},
        "EVALBREAK": {"cat": "injection", "desc": "Code eval / expression injection"},
        "CRLF": {"cat": "injection", "desc": "CRLF injection / header smuggling"},
        "XSS": {"cat": "injection", "desc": "Cross-site scripting"},
        "FILEATTACK": {"cat": "injection", "desc": "File path traversal / inclusion"},
        "FILEUPLOAD": {"cat": "injection", "desc": "Unrestricted file upload"},
        # Auth
        "AUTHN": {"cat": "authentication", "desc": "Authentication bypass"},
        "AUTHZ": {"cat": "authorization", "desc": "Authorization bypass"},
        "IDOR": {"cat": "authorization", "desc": "Insecure direct object references"},
        "MASSASSIGN": {"cat": "authorization", "desc": "Mass assignment / privilege escalation"},
        "SESSION": {"cat": "authentication", "desc": "Session fixation / hijack / replay"},
        "JWT": {"cat": "authentication", "desc": "JWT manipulation"},
        "AUTH_SCHEME_LEAK": {"cat": "authentication", "desc": "Auth scheme information leakage"},
        "CORS": {"cat": "authentication", "desc": "CORS misconfiguration"},
        "REDIRECT": {"cat": "authentication", "desc": "Open redirect / OAuth flow hijack"},
        # Business Logic
        "BIZLOGIC": {"cat": "business_logic", "desc": "Business logic abuse"},
        "FINANCIAL_EXPLOIT": {"cat": "business_logic", "desc": "Financial logic abuse"},
        # Information Disclosure
        "INFOLEAK": {"cat": "info_disclosure", "desc": "Information leakage"},
        "INFO_DISCLOSURE": {"cat": "info_disclosure", "desc": "Information disclosure"},
        "BREACH": {"cat": "info_disclosure", "desc": "Data breach patterns"},
        "BREACH_CORRELATION": {"cat": "info_disclosure", "desc": "Cross-campaign breach correlation"},
        "CREDS": {"cat": "info_disclosure", "desc": "Credentials leakage"},
        # SSRF / Network
        "SSRF": {"cat": "ssrf_network", "desc": "Server-side request forgery"},
        "PROTOCOL": {"cat": "ssrf_network", "desc": "Protocol-level abuse"},
        "NETWORK": {"cat": "ssrf_network", "desc": "Network-level issues"},
        # Supply Chain
        "SUPPLY_CHAIN": {"cat": "supply_chain", "desc": "Supply chain vulnerabilities"},
        "PF_INTEGRITY": {"cat": "supply_chain", "desc": "Platform integrity"},
        # Infrastructure
        "INFRASTRUCTURE": {"cat": "infrastructure", "desc": "Infrastructure misconfiguration"},
        "MISCONFIGURATION": {"cat": "infrastructure", "desc": "General misconfiguration"},
        # Crypto
        "CRYPTO": {"cat": "cryptography", "desc": "Cryptographic weaknesses"},
        "CRYPTO-API": {"cat": "cryptography", "desc": "API crypto issues"},
        "CRYPTO-CLOUD": {"cat": "cryptography", "desc": "Cloud crypto issues"},
        "CRYPTO-DEVICE": {"cat": "cryptography", "desc": "Device crypto issues"},
        "CRYPTO-MQTT": {"cat": "cryptography", "desc": "MQTT crypto issues"},
        # General
        "GENERAL": {"cat": "general", "desc": "General findings"},
        "SURFACE": {"cat": "general", "desc": "Attack surface issues"},
        "HARVEST": {"cat": "general", "desc": "Data harvesting"},
        "DIRECTORY": {"cat": "general", "desc": "Directory enumeration"},
        # Dojo/Training
        "TRAINING": {"cat": "training", "desc": "Training/test findings"},
    }


def cmd_coverage(args):
    """Run coverage analysis."""
    camp = Path(args.home) / "campaigns" / args.target
    ledger = []
    _lp = camp / "ledger.jsonl"
    if _lp.exists():
        try:
            for _line in _lp.read_text().strip().splitlines():
                if _line.strip():
                    ledger.append(json.loads(_line))
        except (json.JSONDecodeError, OSError):
            pass
    
    taxonomy = _get_class_taxonomy()
    confirmed = [r for r in ledger if (r.get("status") or "").upper() in ("CONFIRMED", "HARDENED")]
    
    # Classes covered by confirmed findings
    covered = set()
    for r in confirmed:
        covered.add((r.get("cls") or "GENERAL").upper())
    
    # Classes attempted (any ledger entry)
    attempted = set()
    for r in ledger:
        attempted.add((r.get("cls") or "GENERAL").upper())
    
    # Calculate coverage
    total = len(taxonomy)
    covered_count = len(covered)
    attempted_count = len(attempted)
    gap = total - covered_count
    coverage_pct = (covered_count / total * 100) if total > 0 else 0
    
    print(f"═══ COVERAGE ANALYSIS — {args.target} ═══")
    print(f"  Ledger entries:  {len(ledger)}")
    print(f"  Confirmed:       {len(confirmed)}")
    print(f"  Taxonomy size:   {total}")
    print(f"  Covered:         {covered_count}/{total} ({coverage_pct:.0f}%)")
    print(f"  Attempted:       {attempted_count}/{total}")
    print(f"  Gaps:            {gap}")
    print()
    
    # Per-category breakdown
    categories = {}
    for cls_name, info in taxonomy.items():
        cat = info["cat"]
        if cat not in categories:
            categories[cat] = {"total": 0, "covered": 0, "attempted": 0, "classes": []}
        categories[cat]["total"] += 1
        categories[cat]["classes"].append(cls_name)
        if cls_name in covered:
            categories[cat]["covered"] += 1
        if cls_name in attempted:
            categories[cat]["attempted"] += 1
    
    print("  ── CATEGORY BREAKDOWN ──")
    for cat in sorted(categories.keys()):
        info = categories[cat]
        bar = "█" * int(info["covered"] / max(info["total"], 1) * 10)
        bar += "░" * (10 - int(info["covered"] / max(info["total"], 1) * 10))
        print(f"  {cat:20s} {bar} {info['covered']:2d}/{info['total']:2d}  attempted={info['attempted']}")
    
    # Gap analysis — uncovered classes with suggested probes
    print()
    print("  ── COVERAGE GAPS (prioritized) ──")
    gaps = []
    for cls_name, info in taxonomy.items():
        if cls_name not in covered:
            # Priority: higher if attempted but failed (negative prior)
            priority = "high" if cls_name in attempted else "medium"
            # Boost priority if class has co-occurrence with confirmed findings
            gaps.append((cls_name, info, priority))
    
    # Sort: high priority first, then by alpha
    gaps.sort(key=lambda x: (0 if x[2] == "high" else 1, x[0]))
    
    for cls_name, info, priority in gaps:
        probe = _get_suggested_probe(cls_name)
        print(f"  [{priority:6s}] {cls_name:25s} {info['desc'][:50]:50s}")
        print(f"           probe: {probe}")
    
    if not gaps:
        print("  ✓ Full taxonomy coverage achieved!")
    
    # Save coverage report
    report = {
        "target": args.target,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "total_classes": total,
        "covered": list(covered),
        "attempted": list(attempted),
        "gaps": [{"class": g[0], "category": g[1]["cat"], "priority": g[2]} for g in gaps],
        "coverage_pct": round(coverage_pct, 1),
        "categories": {cat: {
            "total": info["total"],
            "covered": info["covered"],
            "attempted": info["attempted"],
        } for cat, info in categories.items()},
    }
    
    # Write to coverage state
    cov_path = _coverage_path(Path(args.home))
    cov_path.parent.mkdir(parents=True, exist_ok=True)
    cov_path.write_text(json.dumps(report, indent=2) + "\n")
    print(f"\n  Saved to: {cov_path}")
    
    return 0


def _get_suggested_probe(cls: str) -> str:
    """Return a suggested probe for a coverage gap class."""
    probes = {
        "INJECTION": "?id=1' OR '1'='1",
        "EVALBREAK": "?eval=import(os).system('id')",
        "CRLF": "?next=https://x%0d%0aSet-Cookie:hack=1",
        "XSS": "?q=<script>alert(1)</script>",
        "FILEATTACK": "?file=../../../../etc/passwd",
        "FILEUPLOAD": "/upload (POST multipart/form-data)",
        "AUTHN": "?username=admin'--&password=x",
        "AUTHZ": "/api/resource/foreign-id",
        "IDOR": "?id=foreign-id",
        "MASSASSIGN": "POST {\"role\": \"admin\"}",
        "SESSION": "replay valid session token",
        "JWT": "HS256 alg:none / key disclosure",
        "AUTH_SCHEME_LEAK": "check response headers for auth scheme hints",
        "CORS": "Origin: https://evil.com",
        "REDIRECT": "?redirect=https://evil.com",
        "BIZLOGIC": "amount=-1 / negative quantity / price manipulation",
        "FINANCIAL_EXPLOIT": "rounding / overflow / race condition on payment",
        "INFOLEAK": "check error responses for stack traces / internal data",
        "INFO_DISCLOSURE": "check /robots.txt /sitemap.xml /.git/config",
        "BREACH": "check for credential reuse patterns",
        "BREACH_CORRELATION": "cross-reference with other campaigns",
        "CREDS": "check responses for email/phone/token leakage",
        "SSRF": "url=http://169.254.169.254/latest/meta-data/",
        "PROTOCOL": "check for protocol downgrade / switching",
        "NETWORK": "check for open ports / services",
        "SUPPLY_CHAIN": "check dependencies for known CVEs",
        "PF_INTEGRITY": "check platform framework versions",
        "INFRASTRUCTURE": "check for exposed services / default configs",
        "MISCONFIGURATION": "check for default credentials / open APIs",
        "CRYPTO": "check for weak algorithms / hardcoded keys",
        "CRYPTO-API": "check for weak crypto in API responses",
        "CRYPTO-CLOUD": "check cloud storage permissions",
        "CRYPTO-DEVICE": "check device certificate validation",
        "CRYPTO-MQTT": "check MQTT broker authentication",
        "GENERAL": "?test=general",
        "SURFACE": "enumerate all endpoints",
        "HARVEST": "check for data harvesting endpoints",
        "DIRECTORY": "/admin/ /backup/ /config/",
    }
    return probes.get(cls, f"?{cls.lower()}=test")


def cmd_gap(args):
    """Show just the gap list with probes."""
    camp = Path(args.home) / "campaigns" / args.target
    ledger = []
    _lp = camp / "ledger.jsonl"
    if _lp.exists():
        try:
            for _line in _lp.read_text().strip().splitlines():
                if _line.strip():
                    ledger.append(json.loads(_line))
        except (json.JSONDecodeError, OSError):
            pass
    
    taxonomy = _get_class_taxonomy()
    covered = set()
    for r in ledger:
        if (r.get("status") or "").upper() == "CONFIRMED":
            covered.add((r.get("cls") or "GENERAL").upper())
    
    gaps = []
    for cls_name in taxonomy:
        if cls_name not in covered:
            gaps.append((cls_name, _get_suggested_probe(cls_name)))
    
    print(f"══─ COVERAGE GAPS — {args.target} ═══")
    print(f"  {len(gaps)} uncovered classes")
    print()
    for cls, probe in gaps:
        print(f"  {cls:25s} → {probe}")


def main(_args=None):
    if _args is not None:
        cmd = getattr(_args, "gaps_cmd", None) or getattr(_args, "cov_cmd", "analyze")
        args = _args
    else:
        parser = argparse.ArgumentParser(description="COVERAGE — Gap analysis and lane completeness")
        sub = parser.add_subparsers(dest="cov_cmd", required=True)
        
        c = sub.add_parser("coverage", help="full coverage analysis")
        c.add_argument("--target", required=True)
        c.add_argument("--home", default=Path.home() / ".redteam")
        
        g = sub.add_parser("gap", help="show gap list with probes")
        g.add_argument("--target", required=True)
        g.add_argument("--home", default=Path.home() / ".redteam")
        
        args = parser.parse_args()
        cmd = args.cov_cmd
    
    if cmd == "coverage" or cmd == "analyze":
        return cmd_coverage(args) or 0
    if cmd == "gap":
        cmd_gap(args)
        return 0
    
    return 2


if __name__ == "__main__":
    main()
