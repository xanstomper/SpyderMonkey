#!/usr/bin/env python3
"""SPYDERMONKEY COVERAGE MAP + DISCLOSURE REPORT.

"Find any bug" is not a claim. This makes it measurable: classes tested x
endpoints tested x identities used, percent covered, explicit untested
list — then a disclosure-grade report from CONFIRMED proof bundles only
(hypotheses go in a separate internal appendix, never the client report).

Brain-dead contract:
  spydermonkey.py disclose build --state hunt-state.json \
      --out report.md --json-out report.json --json
Exit 0 = report built with confirmed findings, 1 = built, none confirmed,
2 = error. Stdlib only, zero external APIs.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

VERSION = "8.7.1"
ALL_CLASSES = ["idor", "bola", "xss", "sqli", "ssrf", "auth-bypass",
               "info-disclosure", "redirect", "cors", "headers", "fossil"]

# CVSS-ish base severity per class (vector-lite, honest ranges in report).
SEVERITY = {
    "idor": ("High", 7.5), "bola": ("High", 7.5),
    "auth-bypass": ("Critical", 9.1), "sqli": ("Critical", 9.8),
    "ssrf": ("High", 8.6), "xss": ("Medium", 6.1),
    "info-disclosure": ("High", 7.5), "redirect": ("Low", 3.7),
    "cors": ("Medium", 6.5), "headers": ("Low", 3.7),
    "fossil": ("High", 7.5),
}
REMEDIATION = {
    "idor": "Enforce per-object authorization on every request: verify the authenticated principal owns (or is granted) the requested object ID server-side; never trust client-supplied IDs.",
    "bola": "Enforce per-object authorization on every request: verify the authenticated principal owns (or is granted) the requested object ID server-side; never trust client-supplied IDs.",
    "auth-bypass": "Remove client-controlled auth flags/headers; authenticate and authorize server-side on every protected route; deny by default.",
    "sqli": "Use parameterized queries/prepared statements everywhere; never concatenate input into SQL; least-privilege DB account.",
    "ssrf": "Allowlist outbound destinations; block private/link-local/metadata ranges; resolve and pin IPs; disable redirects to internal hosts.",
    "xss": "Contextually output-encode all reflected/stored data; deploy a strict Content-Security-Policy as defense in depth.",
    "info-disclosure": "Remove secrets/debug endpoints from production; rotate every exposed credential; add secret scanning to CI.",
    "redirect": "Allowlist redirect targets or restrict to relative paths; never reflect user input into Location.",
    "cors": "Reflect only allowlisted origins; never combine credentialed CORS with arbitrary origin reflection.",
    "headers": "Set Content-Security-Policy, X-Frame-Options/frame-ancestors, X-Content-Type-Options, Strict-Transport-Security on all responses.",
    "fossil": "Decommission or patch abandoned hosts/panels; remove exposed files; delete stale DNS records pointing at unclaimed services; inventory every subdomain owner.",
}


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def coverage_map(state: dict) -> dict:
    """Classes x endpoints x identities accounting from a hunt state."""
    bundles = state.get("proof_bundles") or []
    endpoints = state.get("endpoints") or []
    identities = state.get("identities") or []
    tested_classes = sorted({b.get("class") for b in bundles if b.get("class")})
    tested_endpoints = sorted({(b.get("spec") or {}).get("attack", {}).get("url", "")
                               for b in bundles} - {""})
    matrix = state.get("identity_matrix") or {}
    matrix_endpoints = sorted({c["request"]["url"] for c in matrix.get("matrix") or []})
    all_tested = sorted(set(tested_endpoints) | set(matrix_endpoints))
    untested_endpoints = [e for e in endpoints if e not in all_tested]
    untested_classes = [c for c in ALL_CLASSES if c not in tested_classes]
    denom = max(len(endpoints), len(all_tested), 1)
    class_denom = len(ALL_CLASSES)
    return {
        "classes_tested": tested_classes,
        "classes_untested": untested_classes,
        "class_coverage_pct": round(100 * len(tested_classes) / class_denom, 1),
        "endpoints_known": len(endpoints),
        "endpoints_tested": len(all_tested),
        "endpoints_untested": untested_endpoints,
        "endpoint_coverage_pct": round(100 * len(all_tested) / denom, 1)
        if endpoints else 0.0,
        "identities_used": identities,
        "proof_attempts": len(bundles),
        "verdicts": dict(Counter(b.get("verdict") for b in bundles)),
    }


def build_report(state: dict) -> dict:
    bundles = state.get("proof_bundles") or []
    confirmed = [b for b in bundles if b.get("verdict") == "CONFIRMED"]
    appendix = [b for b in bundles if b.get("verdict") != "CONFIRMED"]
    fossil = (state.get("fossil") or {}).get("findings") or []
    anomalies = (state.get("identity_matrix") or {}).get("anomalies") or []
    findings = []
    for b in confirmed:
        sev, score = SEVERITY.get(b.get("class"), ("Medium", 5.0))
        replay = (b.get("replays") or [{}])[0]
        findings.append({
            "id": b.get("id"), "class": b.get("class"),
            "severity": sev, "cvss_ish": score,
            "target": b.get("target"), "reason": b.get("reason"),
            "replay_curl": (replay.get("attack") or {}).get("request", {}).get("curl", ""),
            "evidence_sha256": (replay.get("attack") or {}).get("body_sha256", ""),
            "bundle_sha256": b.get("bundle_sha256", ""),
            "remediation": REMEDIATION.get(b.get("class"), "Fix and re-test."),
        })
    findings.sort(key=lambda f: -f["cvss_ish"])
    cov = coverage_map(state)
    return {
        "title": "SpyderMonkey security assessment",
        "generated_at": now_iso(), "engine": f"coverage_report/{VERSION}",
        "target": state.get("target", ""),
        "executive_summary": (
            f"{len(findings)} confirmed finding(s) proven by replayable "
            f"evidence; {len(anomalies)} identity-matrix authorization "
            f"anomaly(ies); {len(fossil)} fossil/legacy surface item(s). "
            f"Coverage: {cov['class_coverage_pct']}% of classes, "
            f"{cov['endpoint_coverage_pct']}% of known endpoints. "
            "Only CONFIRMED findings are in this report; unproven "
            "hypotheses are listed separately in the internal appendix."),
        "findings": findings,
        "identity_anomalies": anomalies,
        "fossil_findings": fossil,
        "coverage": cov,
        "methodology": (
            "Scope-gated to the declared estate. Surface mapped, fossil/"
            "legacy surface hunted, authenticated identity matrix replayed, "
            "hypotheses proven or disproven by per-class differential "
            "oracles requiring 2 unanimous replays. Oracles are measured "
            "against a built-in lab ground-truth bench (vulnerable + patched "
            "twin per class); see lab scorecard for precision/recall."),
        "internal_appendix_unproven": [
            {"id": b.get("id"), "class": b.get("class"),
             "verdict": b.get("verdict"), "reason": b.get("reason")}
            for b in appendix],
    }


def report_markdown(report: dict) -> str:
    cov = report["coverage"]
    lines = [f"# {report['title']}", "",
             f"**Target:** {report['target']}  ",
             f"**Generated:** {report['generated_at']}  ",
             f"**Engine:** {report['engine']}", "",
             "## Executive summary", "", report["executive_summary"], "",
             "## Confirmed findings", ""]
    if not report["findings"]:
        lines.append("No confirmed findings in the tested coverage below.")
    for f in report["findings"]:
        lines += [f"### [{f['severity']} {f['cvss_ish']}] {f['id']} — {f['class']}",
                  "", f"- **Why it is real:** {f['reason']}",
                  f"- **Replay:** `{f['replay_curl']}`",
                  f"- **Evidence SHA-256:** `{f['evidence_sha256']}`",
                  f"- **Bundle SHA-256:** `{f['bundle_sha256']}`",
                  f"- **Remediation:** {f['remediation']}", ""]
    if report["identity_anomalies"]:
        lines += ["## Authorization anomalies (identity matrix)", ""]
        for a in report["identity_anomalies"]:
            lines.append(f"- [{a.get('severity')}] {a.get('type')} as "
                         f"`{a.get('actor')}` on {a.get('url')} "
                         f"(evidence `{a.get('evidence_sha256', '')[:16]}…`)")
        lines.append("")
    if report["fossil_findings"]:
        lines += ["## Fossil / legacy surface", ""]
        for f in report["fossil_findings"]:
            lines.append(f"- [{f.get('severity')}] {f.get('type')} — "
                         f"{f.get('url') or f.get('host')}")
        lines.append("")
    lines += ["## Coverage map — what was and was not checked", "",
              f"- Classes tested ({cov['class_coverage_pct']}%): "
              f"{', '.join(cov['classes_tested']) or 'none'}",
              f"- Classes NOT tested: {', '.join(cov['classes_untested']) or 'none'}",
              f"- Endpoints tested: {cov['endpoints_tested']}/"
              f"{cov['endpoints_known']} ({cov['endpoint_coverage_pct']}%)",
              f"- Identities used: {', '.join(cov['identities_used']) or 'none'}",
              f"- Proof attempts: {cov['proof_attempts']} "
              f"(verdicts: {cov['verdicts']})", ""]
    if cov["endpoints_untested"]:
        lines += ["Untested endpoints:", ""]
        lines += [f"- {e}" for e in cov["endpoints_untested"][:100]]
        lines.append("")
    lines += ["## Methodology", "", report["methodology"], "",
              "## Internal appendix — unproven (not client findings)", ""]
    if report["internal_appendix_unproven"]:
        for b in report["internal_appendix_unproven"]:
            lines.append(f"- {b['id']} [{b['class']}] {b['verdict']}: {b['reason']}")
    else:
        lines.append("None.")
    return "\n".join(lines) + "\n"


def main(a=None) -> int:
    if a is None or not hasattr(a, "disclose_cmd"):
        ap = argparse.ArgumentParser(prog="coverage_report", description=__doc__)
        sub = ap.add_subparsers(dest="disclose_cmd", required=True)
        p = sub.add_parser("build")
        p.add_argument("--state", required=True, help="hunt state JSON")
        p.add_argument("--out", default="")
        p.add_argument("--json-out", default="")
        p.add_argument("--json", action="store_true")
        p = sub.add_parser("coverage")
        p.add_argument("--state", required=True)
        p.add_argument("--json", action="store_true")
        a = ap.parse_args()
    state = json.loads(Path(a.state).read_text())
    if a.disclose_cmd == "coverage":
        cov = coverage_map(state)
        print(json.dumps(cov, indent=2) if getattr(a, "json", False) else
              f"classes {cov['class_coverage_pct']}% endpoints "
              f"{cov['endpoint_coverage_pct']}% untested classes: "
              f"{', '.join(cov['classes_untested'])}")
        return 0
    report = build_report(state)
    md = report_markdown(report)
    if getattr(a, "out", ""):
        Path(a.out).write_text(md)
    if getattr(a, "json_out", ""):
        Path(a.json_out).write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps(report, indent=2, default=str)
          if getattr(a, "json", False) else md)
    return 0 if report["findings"] else 1


if __name__ == "__main__":
    sys.exit(main())
