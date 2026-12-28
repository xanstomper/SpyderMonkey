#!/usr/bin/env python3
"""SPYDERMONKEY HUNT — one-command autonomous pipeline, zero judgment calls.

Brain-dead contract for any coding agent:
  spydermonkey.py hunt run --target https://IN-SCOPE --json
  -> checkpointed JSON state + disclosure report. Exit 0 = confirmed
     findings, 1 = clean within coverage, 2 = refused/error.

Stages (each stage's output feeds the next, state file = resume point):
  surface   crawl same-host links + robots, seed URLs, endpoint inventory
  fossil    abandoned/legacy surface hunt on the target base
  identity  identity-matrix replay (only if identities are stored)
  hypothesize  deterministic spec generation from surface shape
               (numeric-id -> idor, reflected param -> xss, next/url
               param -> redirect/ssrf, plus cors/headers/info probes)
  proof     proof-engine verdict per spec (2 unanimous replays)
  report    coverage map + disclosure report (CONFIRMED only)

Resume: rerun with the same --state file; finished stages are skipped
unless --force. Scope-gated to declared estate or localhost/lab.
Stdlib only, zero external APIs.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import coverage_report as cr  # noqa: E402
import fossil_hunter as fh  # noqa: E402
import identity_matrix as im  # noqa: E402
import proof_engine as pe  # noqa: E402

VERSION = "8.7.1"
STAGES = ["surface", "fossil", "identity", "hypothesize", "proof", "report"]


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def crawl_surface(base: str, seeds: list[str], timeout=6.0) -> list[str]:
    host = urllib.parse.urlsplit(base).netloc
    seen, queue = set(), [base + "/", base + "/robots.txt"] + seeds
    endpoints = []
    while queue and len(endpoints) < 200:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        resp = pe.http_request({"url": url}, timeout)
        if not resp["status"]:
            continue
        endpoints.append(url)
        for href in re.findall(r'href=["\']([^"\']+)["\']', resp["body"]):
            full = urllib.parse.urljoin(url, href).split("#")[0]
            if urllib.parse.urlsplit(full).netloc == host and full not in seen:
                queue.append(full)
        if url.endswith("/robots.txt"):
            for line in resp["body"].splitlines():
                m = re.match(r"(?i)(?:dis)?allow:\s*(\S+)", line.strip())
                if m and m.group(1) != "/":
                    queue.append(urllib.parse.urljoin(base, m.group(1)))
    return sorted(set(endpoints))


def hypothesize(base: str, endpoints: list[str], auth_headers: dict) -> list[dict]:
    specs, n = [], [0]

    def add(cls, baseline, attack, oracle=None):
        n[0] += 1
        specs.append({"id": f"HUNT-{n[0]:03d}-{cls}", "class": cls,
                      "target": base, "baseline": baseline,
                      "attack": attack, "oracle": oracle or {}})

    for url in endpoints:
        parts = urllib.parse.urlsplit(url)
        path, query = parts.path, dict(urllib.parse.parse_qsl(parts.query))
        m = re.search(r"/(\d+)(/|$)", path)
        if m:  # numeric object id -> IDOR hypothesis (neighbor id)
            other = str(int(m.group(1)) + 1)
            attack_path = path[:m.start(1)] + other + path[m.end(1):]
            add("idor", {"url": url, "headers": auth_headers},
                {"url": urllib.parse.urlunsplit(parts._replace(path=attack_path)),
                 "headers": auth_headers})
        for param in query:
            low = param.lower()
            def with_param(value):
                # Keep {{token}} templates literal for proof substitution:
                # encode everything else, then restore the token braces.
                q = dict(query)
                q[param] = value
                pairs = []
                for k, v in q.items():
                    if "%" in v or "{{" in v:  # pre-encoded / template: pass raw
                        pairs.append(f"{urllib.parse.quote(k)}={v}")
                    else:
                        pairs.append(f"{urllib.parse.quote(k)}={urllib.parse.quote(v)}")
                return urllib.parse.urlunsplit(
                    parts._replace(query="&".join(pairs)))
            if low in ("q", "search", "query", "name", "text", "comment", "input"):
                add("xss", {"url": url, "headers": auth_headers},
                    {"url": with_param('%22%3E%3Csvg%20onload=alert({{canary}})>'),
                     "headers": auth_headers})
            if low in ("next", "redirect", "return", "url", "continue", "dest"):
                add("redirect", {"url": url, "headers": auth_headers},
                    {"url": with_param("https://evil.example/phish"),
                     "headers": auth_headers},
                    {"expect_host": "evil.example"})
            if low in ("url", "fetch", "proxy", "target", "host", "callback"):
                add("ssrf", {"url": url, "headers": auth_headers},
                    {"url": with_param("{{ssrf_url}}"), "headers": auth_headers})
            if low in ("id", "item", "product", "page", "cat"):
                add("sqli", {"url": url, "headers": auth_headers},
                    {"url": url, "headers": auth_headers},
                    {"mode": "boolean",
                     "true_request": {"url": with_param(query[param] + " AND 1=1"),
                                      "headers": auth_headers},
                     "false_request": {"url": with_param(query[param] + " AND 1=2"),
                                       "headers": auth_headers}})
    # Always-on surface probes
    add("cors", {"url": base + "/"}, {"url": base + "/"})
    add("headers", {"url": base + "/"}, {"url": base + "/"})
    add("info-disclosure", {"url": base + "/definitely-not-here-spyder"},
        {"url": base + "/debug"})
    add("auth-bypass", {"url": base + "/admin"},
        {"url": base + "/admin?admin=1"}, {"expect_fields": ["admin"]})
    return specs


def run_hunt(target: str, state_path: str, seeds=None, identity_name="",
             force=False, timeout=6.0) -> dict:
    base = target.rstrip("/")
    ok, reason = pe.scope_ok(base)
    if not ok:
        return {"verdict": "REFUSED",
                "reason": f"LIVE-FIRE REFUSED — {base}: {reason}"}
    sp = Path(state_path)
    state = json.loads(sp.read_text()) if sp.exists() and not force else {}
    state.setdefault("target", base)
    state.setdefault("stages", {})
    state["engine"] = f"hunt_pipeline/{VERSION}"

    def checkpoint(stage):
        state["stages"][stage] = {"done_at": now_iso()}
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text(json.dumps(state, indent=2, default=str))

    def done(stage):
        return stage in state["stages"] and not force

    if not done("surface"):
        state["endpoints"] = crawl_surface(base, seeds or [], timeout)
        checkpoint("surface")
    if not done("fossil"):
        state["fossil"] = fh.hunt_base(base, timeout)
        checkpoint("fossil")
    store = im.load_store()
    idents = store.get("identities") or {}
    state["identities"] = sorted(idents)
    auth_headers = {}
    if identity_name and identity_name in idents:
        im.check_identity(identity_name, idents[identity_name])
        auth_headers = idents[identity_name].get("headers") or {}
    elif idents:
        first = sorted(idents)[0]
        im.check_identity(first, idents[first])
        auth_headers = idents[first].get("headers") or {}
    if not done("identity"):
        if idents:
            requests = [{"method": "GET", "url": u, "headers": {}}
                        for u in state["endpoints"]
                        if re.search(r"/\d+(/|$)", urllib.parse.urlsplit(u).path)]
            state["identity_matrix"] = im.run_matrix(requests, idents, timeout) \
                if requests else {"verdict": "CLEAN", "anomalies": [], "matrix": []}
        else:
            state["identity_matrix"] = {"verdict": "SKIPPED",
                                        "reason": "no identities stored",
                                        "anomalies": [], "matrix": []}
        checkpoint("identity")
    if not done("hypothesize"):
        state["specs"] = hypothesize(base, state["endpoints"], auth_headers)
        checkpoint("hypothesize")
    if not done("proof"):
        state["proof_bundles"] = [pe.run_spec(s, timeout=timeout)
                                  for s in state["specs"]]
        checkpoint("proof")
    report = cr.build_report(state)
    state["report"] = report
    checkpoint("report")
    confirmed = [f for f in report["findings"]]
    return {"verdict": "CONFIRMED" if confirmed else "CLEAN",
            "target": base, "state": str(sp),
            "stages": list(state["stages"]),
            "endpoints": len(state.get("endpoints") or []),
            "specs": len(state.get("specs") or []),
            "confirmed": len(confirmed),
            "coverage": report["coverage"],
            "report": report}


def main(a=None) -> int:
    if a is None or not hasattr(a, "hunt_cmd"):
        ap = argparse.ArgumentParser(prog="hunt_pipeline", description=__doc__)
        sub = ap.add_subparsers(dest="hunt_cmd", required=True)
        p = sub.add_parser("run")
        p.add_argument("--target", required=True)
        p.add_argument("--state", default="hunt-state.json")
        p.add_argument("--seed", action="append", default=[])
        p.add_argument("--identity", default="")
        p.add_argument("--force", action="store_true")
        p.add_argument("--report-out", default="")
        p.add_argument("--json", action="store_true")
        a = ap.parse_args()
    result = run_hunt(a.target, a.state, seeds=getattr(a, "seed", []),
                      identity_name=getattr(a, "identity", ""),
                      force=getattr(a, "force", False))
    if getattr(a, "report_out", "") and result.get("report"):
        Path(a.report_out).write_text(cr.report_markdown(result["report"]))
    print(json.dumps(result, indent=2, default=str)
          if getattr(a, "json", False) else
          f"{result['verdict']} confirmed={result.get('confirmed', 0)} "
          f"coverage classes={result.get('coverage', {}).get('class_coverage_pct')}% "
          f"endpoints={result.get('coverage', {}).get('endpoint_coverage_pct')}%")
    return {"CONFIRMED": 0, "CLEAN": 1}.get(result["verdict"], 2)


if __name__ == "__main__":
    sys.exit(main())
