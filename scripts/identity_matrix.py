#!/usr/bin/env python3
"""SPYDERMONKEY IDENTITY MATRIX — authenticated authorization tester.

Brain-dead contract for any coding agent:
  spydermonkey.py identity add --name alice --rank 1 \
      --login-url https://in-scope/login --login-data 'user=alice&pass=...' \
      --whoami-url https://in-scope/whoami --whoami-expect alice --json
  spydermonkey.py identity run --requests capture.har --json
  -> one JSON report. Exit 0 = anomalies found, 1 = clean, 2 = error/refused.

Every request is replayed as every identity AND unauthenticated. A lower
identity (or nobody) seeing a higher identity's object/data is flagged as
an authorization anomaly with the exact request + evidence hashes.

Identities live in $SPYDERMONKEY_HOME/identities.json (chmod 600), never
in the repo. Scope gate: declared estate or localhost/lab only.
Stdlib only, zero external APIs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from proof_engine import http_request, scope_ok, sensitive_hits, sha, curl_command  # noqa: E402

VERSION = "8.7.1"
STATIC_EXT = (".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico",
              ".woff", ".woff2", ".ttf", ".map", ".mp4", ".webp")
FIELD_RE = re.compile(r'"([A-Za-z0-9_]*(?:email|owner|user|account|balance|ssn|'
                      r'password|secret|token|api[_-]?key|role|admin|private)'
                      r'[A-Za-z0-9_]*)"\s*:\s*("[^"]*"|[0-9.]+|true|false)',
                      re.IGNORECASE)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def store_path() -> Path:
    home = Path(os.environ.get("SPYDERMONKEY_HOME") or Path.home() / ".redteam")
    return home / "identities.json"


def load_store(path: Path | None = None) -> dict:
    p = path or store_path()
    if p.exists():
        return json.loads(p.read_text())
    return {"identities": {}}


def save_store(store: dict, path: Path | None = None) -> Path:
    p = path or store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(store, indent=2))
    os.chmod(p, 0o600)
    return p


def login_capture(ident: dict, timeout: float = 10.0) -> dict:
    """Form POST login -> capture Set-Cookie into identity headers."""
    login = ident.get("login") or {}
    if not login.get("url"):
        return ident
    req = {"method": login.get("method", "POST"), "url": login["url"],
           "headers": {"Content-Type": login.get(
               "content_type", "application/x-www-form-urlencoded")},
           "body": login.get("data", "")}
    resp = http_request(req, timeout)
    cookie = resp["headers"].get("set-cookie", "")
    if cookie:
        jar = "; ".join(part.split(";")[0].strip()
                        for part in cookie.split(",") if "=" in part.split(";")[0])
        ident.setdefault("headers", {})["Cookie"] = jar
        ident["login_at"] = now_iso()
        ident["login_status"] = resp["status"]
    return ident


def check_identity(name: str, ident: dict, timeout: float = 10.0) -> dict:
    """Session health: whoami endpoint must answer as this identity."""
    who = ident.get("whoami") or {}
    if not who.get("url"):
        return {"name": name, "ok": None, "reason": "no whoami configured"}
    resp = http_request({"method": "GET", "url": who["url"],
                         "headers": ident.get("headers") or {}}, timeout)
    expect = who.get("expect", "")
    ok = resp["status"] == 200 and (not expect or expect in resp["body"])
    if not ok and ident.get("login"):
        login_capture(ident, timeout)  # token refresh hook: re-login once
        resp = http_request({"method": "GET", "url": who["url"],
                             "headers": ident.get("headers") or {}}, timeout)
        ok = resp["status"] == 200 and (not expect or expect in resp["body"])
    return {"name": name, "ok": ok, "status": resp["status"],
            "reason": "session live" if ok else
                      f"whoami status={resp['status']} expect={expect!r} not matched"}


def parse_har(text: str) -> list[dict]:
    """HAR -> replayable request list (auth headers stripped, statics skipped)."""
    har = json.loads(text)
    out, seen = [], set()
    for entry in (har.get("log") or {}).get("entries") or []:
        req = entry.get("request") or {}
        url = req.get("url", "")
        if not url or urllib.parse.urlsplit(url).path.lower().endswith(STATIC_EXT):
            continue
        headers = {h["name"]: h["value"] for h in req.get("headers") or []
                   if h["name"].lower() not in ("cookie", "authorization", "host",
                                                 "content-length")}
        body = (req.get("postData") or {}).get("text")
        key = (req.get("method", "GET"), url, body or "")
        if key in seen:
            continue
        seen.add(key)
        out.append({"method": req.get("method", "GET"), "url": url,
                    "headers": headers, "body": body})
    return out


def load_requests(path: str) -> list[dict]:
    text = Path(path).read_text()
    if path.endswith(".har"):
        return parse_har(text)
    data = json.loads(text)
    if isinstance(data, dict) and "log" in data:
        return parse_har(text)
    if isinstance(data, dict):
        data = data.get("requests") or []
    return [{"method": r.get("method", "GET"), "url": r["url"],
             "headers": r.get("headers") or {}, "body": r.get("body")}
            for r in data]


def sensitive_fields(body: str) -> dict:
    return {m.group(1).lower(): m.group(2).strip('"') for m in FIELD_RE.finditer(body)}


def run_matrix(requests: list[dict], identities: dict,
               timeout: float = 10.0) -> dict:
    """Replay requests x (identities + unauth). Flag authorization anomalies."""
    for req in requests:
        ok, reason = scope_ok(req["url"])
        if not ok:
            return {"verdict": "REFUSED", "reason": f"LIVE-FIRE REFUSED — {req['url']}: {reason}",
                    "anomalies": [], "matrix": []}
    actors = [("unauthenticated", -1, {}, [])]
    for name, ident in sorted(identities.items(),
                              key=lambda kv: kv[1].get("rank", 0)):
        actors.append((name, int(ident.get("rank", 0)), ident.get("headers") or {},
                       ident.get("markers") or [name]))
    matrix, anomalies = [], []
    for req in requests:
        cells = {}
        for name, rank, headers, _markers in actors:
            r = dict(req)
            r["headers"] = {**(req.get("headers") or {}), **headers}
            if name == "unauthenticated":
                r["headers"] = {k: v for k, v in r["headers"].items()
                                if k.lower() not in ("cookie", "authorization")}
            resp = http_request(r, timeout)
            cells[name] = {"rank": rank, "status": resp["status"],
                           "body_sha256": sha(resp["body"]),
                           "fields": sensitive_fields(resp["body"]),
                           "sensitive": sensitive_hits(resp["body"])}
        matrix.append({"request": {"method": req.get("method", "GET"),
                                   "url": req["url"], "curl": curl_command(req)},
                       "cells": cells})
        # Anomaly: a lower actor gets 200 + sensitive fields that only a
        # higher actor should see (fields present in some higher cell,
        # or any sensitive field for unauthenticated).
        for name, rank, _, markers in actors:
            cell = cells[name]
            if cell["status"] != 200 or not cell["fields"]:
                continue
            higher_fields = set()
            for other, orank, _, _m in actors:
                if orank > rank:
                    higher_fields |= set(cells[other]["fields"].items())
            leaked = {k: v for k, v in cell["fields"].items()
                      if (k, v) in higher_fields}
            if name == "unauthenticated" and cell["fields"]:
                anomalies.append({
                    "type": "unauthenticated-data-exposure", "severity": "high",
                    "actor": name, "url": req["url"], "fields": cell["fields"],
                    "evidence_sha256": cell["body_sha256"]})
            elif leaked and rank < max(r for _, r, _, _ in actors) and not any(
                    m and any(m in str(v) for v in leaked.values()) for m in markers):
                # Only flag when the object belongs to someone else: leaked
                # field values identical to a higher actor's view AND the
                # lower actor's own identity fields differ (owner mismatch)
                # or the lower actor should not reach it at all.
                owner_vals = [v for k, v in leaked.items()
                              if any(t in k for t in ("owner", "email", "user", "account"))]
                anomalies.append({
                    "type": "bola/idor-cross-identity", "severity": "high",
                    "actor": name, "url": req["url"], "leaked_fields": leaked,
                    "owner_values": owner_vals,
                    "evidence_sha256": cell["body_sha256"]})
    return {"verdict": "ANOMALIES" if anomalies else "CLEAN",
            "at": now_iso(), "engine": f"identity_matrix/{VERSION}",
            "actors": [a[0] for a in actors],
            "requests": len(requests), "anomalies": anomalies, "matrix": matrix}


def _emit(obj: dict, as_json: bool, rc: int) -> int:
    print(json.dumps(obj, indent=2, default=str) if as_json else
          f"{obj.get('verdict', obj.get('ok'))} {obj.get('reason', '')}".strip())
    return rc


def main(a=None) -> int:
    if a is None or not hasattr(a, "identity_cmd"):
        ap = argparse.ArgumentParser(prog="identity_matrix", description=__doc__)
        sub = ap.add_subparsers(dest="identity_cmd", required=True)
        p = sub.add_parser("add")
        p.add_argument("--name", required=True)
        p.add_argument("--rank", type=int, default=0,
                       help="privilege rank: higher = more privileged")
        p.add_argument("--header", action="append", default=[],
                       help="'Name: value' auth header (repeatable)")
        p.add_argument("--cookie", default="")
        p.add_argument("--login-url", default="")
        p.add_argument("--login-data", default="")
        p.add_argument("--whoami-url", default="")
        p.add_argument("--whoami-expect", default="")
        p.add_argument("--json", action="store_true")
        for name in ("list", "check"):
            p = sub.add_parser(name)
            p.add_argument("--json", action="store_true")
        p = sub.add_parser("import-har")
        p.add_argument("--har", required=True)
        p.add_argument("--out")
        p.add_argument("--json", action="store_true")
        p = sub.add_parser("run")
        p.add_argument("--requests", required=True, help=".har or requests .json")
        p.add_argument("--identities", default="",
                       help="comma list; default all stored")
        p.add_argument("--out")
        p.add_argument("--json", action="store_true")
        a = ap.parse_args()
    as_json = getattr(a, "json", False)
    store = load_store()
    idents = store.setdefault("identities", {})

    if a.identity_cmd == "add":
        headers = {}
        for h in getattr(a, "header", []) or []:
            k, _, v = h.partition(":")
            headers[k.strip()] = v.strip()
        if getattr(a, "cookie", ""):
            headers["Cookie"] = a.cookie
        ident = {"rank": a.rank, "headers": headers,
                 "markers": [a.name] + ([a.whoami_expect] if getattr(a, "whoami_expect", "") else [])}
        if getattr(a, "login_url", ""):
            ident["login"] = {"url": a.login_url, "data": a.login_data}
            ok, reason = scope_ok(a.login_url)
            if not ok:
                return _emit({"verdict": "REFUSED", "reason": reason}, as_json, 2)
            login_capture(ident)
        if getattr(a, "whoami_url", ""):
            ident["whoami"] = {"url": a.whoami_url, "expect": a.whoami_expect}
        idents[a.name] = ident
        path = save_store(store)
        health = check_identity(a.name, ident)
        save_store(store)
        return _emit({"ok": True, "name": a.name, "rank": a.rank,
                      "store": str(path), "health": health}, as_json, 0)
    if a.identity_cmd == "list":
        obj = {"identities": [{"name": n, "rank": i.get("rank", 0),
                               "has_login": bool(i.get("login")),
                               "has_whoami": bool(i.get("whoami"))}
                              for n, i in sorted(idents.items())]}
        return _emit(obj, as_json, 0)
    if a.identity_cmd == "check":
        results = [check_identity(n, i) for n, i in sorted(idents.items())]
        save_store(store)
        bad = [r for r in results if r["ok"] is False]
        return _emit({"ok": not bad, "identities": results}, as_json,
                     0 if not bad else 1)
    if a.identity_cmd == "import-har":
        reqs = parse_har(Path(a.har).read_text())
        if getattr(a, "out", None):
            Path(a.out).write_text(json.dumps({"requests": reqs}, indent=2))
        return _emit({"ok": True, "requests": len(reqs),
                      "urls": [r["url"] for r in reqs]}, as_json, 0)
    if a.identity_cmd == "run":
        wanted = [s.strip() for s in (getattr(a, "identities", "") or "").split(",") if s.strip()]
        chosen = {n: i for n, i in idents.items() if not wanted or n in wanted}
        if not chosen:
            return _emit({"verdict": "ERROR",
                          "reason": "no identities stored; run identity add first"},
                         as_json, 2)
        for n, i in chosen.items():
            check_identity(n, i)
        save_store(store)
        result = run_matrix(load_requests(a.requests), chosen)
        if getattr(a, "out", None):
            Path(a.out).write_text(json.dumps(result, indent=2, default=str))
        rc = {"ANOMALIES": 0, "CLEAN": 1}.get(result["verdict"], 2)
        return _emit(result, as_json, rc)
    return 2


if __name__ == "__main__":
    sys.exit(main())
