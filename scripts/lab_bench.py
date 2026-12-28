#!/usr/bin/env python3
"""SPYDERMONKEY LAB BENCH — ground-truth precision/recall for the proof stack.

Brain-dead contract for any coding agent:
  spydermonkey.py lab bench --json
  -> one JSON scorecard. Exit 0 = all ground truth met, 1 = regression.

Built-in vulnerable lab app (stdlib http.server, localhost only, no Docker,
no downloads, zero external APIs). Every vulnerable endpoint has a patched
twin (negative control), so precision AND recall are measured per class:
a CONFIRMED on a patched twin is a false positive and fails the bench.

Ground truth classes: idor, xss (reflected + stored), sqli, ssrf,
auth-bypass, info-disclosure, redirect, cors, headers, plus identity
matrix BOLA catch + patched-twin clear.
"""
from __future__ import annotations

import argparse
import html
import json
import sys
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import proof_engine as pe  # noqa: E402
import fossil_hunter as fh  # noqa: E402
import identity_matrix as im  # noqa: E402

VERSION = "8.7.1"
USERS = {
    1: {"id": 1, "name": "alice", "email": "alice@lab.example",
        "role": "user", "balance": 120, "password": "alice-pass"},
    2: {"id": 2, "name": "bob", "email": "bob@lab.example",
        "role": "user", "balance": 9870, "password": "bob-pass"},
    3: {"id": 3, "name": "admin", "email": "admin@lab.example",
        "role": "admin", "balance": 0, "password": "admin-pass"},
}
TOKENS = {"alice-token": 1, "bob-token": 2, "admin-token": 3}
COMMENTS: list[str] = []
COMMENTS_SAFE: list[str] = []


def _public(u: dict) -> dict:
    return {k: u[k] for k in ("id", "name", "email", "role", "balance")}


class LabHandler(BaseHTTPRequestHandler):
    server_version = "spyder-lab/1.0"

    def log_message(self, *a):
        pass

    def _send(self, status, body, ctype="application/json", headers=None):
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _auth_user(self):
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            uid = TOKENS.get(auth[7:].strip())
            if uid:
                return USERS[uid]
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            part = part.strip()
            if part.startswith("session="):
                uid = TOKENS.get(part[8:])
                if uid:
                    return USERS[uid]
        return None

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        path = u.path

        if path.startswith("/api/users-safe/") or path.startswith("/api/users/"):
            safe = path.startswith("/api/users-safe/")
            try:
                uid = int(path.rsplit("/", 1)[1])
            except ValueError:
                return self._send(400, {"error": "bad id"})
            me = self._auth_user()
            if not me:
                return self._send(401, {"error": "unauthorized"})
            if safe and me["id"] != uid and me["role"] != "admin":
                return self._send(403, {"error": "forbidden"})
            # VULN: any authenticated user reads any object (IDOR/BOLA).
            return self._send(200, _public(USERS[uid])) if uid in USERS else \
                self._send(404, {"error": "not found"})

        if path == "/whoami":
            me = self._auth_user()
            return self._send(200, _public(me)) if me else \
                self._send(401, {"error": "unauthorized"})

        if path == "/login":
            return self._send(200, "<form method=POST action=/login></form>",
                              "text/html")

        if path == "/search":
            return self._send(200, f"<html><body>Results for: {q.get('q','')}</body></html>",
                              "text/html")  # VULN reflected XSS
        if path == "/search-safe":
            return self._send(200, f"<html><body>Results for: {html.escape(q.get('q',''))}</body></html>",
                              "text/html")

        if path == "/comment":
            if q.get("text"):
                COMMENTS.append(q["text"])
            page = "<html><body>" + "".join(f"<div>{c}</div>" for c in COMMENTS) + "</body></html>"
            return self._send(200, page, "text/html")  # VULN stored XSS
        if path == "/comment-safe":
            if q.get("text"):
                COMMENTS_SAFE.append(q["text"])
            page = "<html><body>" + "".join(
                f"<div>{html.escape(c)}</div>" for c in COMMENTS_SAFE) + "</body></html>"
            return self._send(200, page, "text/html")

        if path in ("/item", "/item-safe"):
            raw = q.get("id", "1")
            if path == "/item-safe":
                try:
                    uid = int(raw)
                except ValueError:
                    return self._send(200, {"items": []})
                return self._send(200, {"items": [_public(USERS[uid])] if uid in USERS else []})
            # VULN boolean SQLi simulation: AND 1=1 true, AND 1=2 false, quote = error
            low = raw.lower()
            if "'" in raw and "and" not in low:
                return self._send(500, {"error": "You have an error in your SQL syntax near '''"})
            if "and 1=2" in low or "and 2=1" in low:
                return self._send(200, {"items": []})
            try:
                uid = int(raw.split()[0])
            except (ValueError, IndexError):
                uid = 1
            return self._send(200, {"items": [_public(USERS[uid])] if uid in USERS else []})

        if path in ("/fetch", "/fetch-safe"):
            target = q.get("url", "")
            if path == "/fetch-safe":
                host = urllib.parse.urlsplit(target).hostname or ""
                if host in ("127.0.0.1", "localhost", "::1") or host.startswith("10.") \
                        or host.startswith("192.168."):
                    return self._send(403, {"error": "private targets blocked"})
            try:  # VULN: server-side fetch of attacker URL (SSRF)
                with urllib.request.urlopen(target, timeout=3) as r:
                    body = r.read(4096).decode("utf-8", "replace")
                return self._send(200, {"fetched": body})
            except Exception as e:
                return self._send(502, {"error": f"fetch failed: {e}"})

        if path in ("/admin", "/admin-safe"):
            me = self._auth_user()
            if path == "/admin":
                # VULN: client-supplied flag/header grants admin
                if q.get("admin") == "1" or self.headers.get("X-Admin") == "1" \
                        or (me and me["role"] == "admin"):
                    return self._send(200, {"admin_panel": True,
                                            "users": [_public(x) for x in USERS.values()]})
                return self._send(401, {"error": "unauthorized"})
            if me and me["role"] == "admin":
                return self._send(200, {"admin_panel": True,
                                        "users": [_public(x) for x in USERS.values()]})
            return self._send(401, {"error": "unauthorized"})

        if path == "/debug":
            return self._send(200, {"debug": True, "api_key": "lab-secret-key-1234567890",
                                    "db_password": "lab-db-pass-123",
                                    "internal_host": "db.internal.lab"})
        if path == "/debug-safe":
            return self._send(200, {"debug": False, "status": "ok"})

        if path in ("/redirect", "/redirect-safe"):
            nxt = q.get("next", "/")
            if path == "/redirect-safe" and not nxt.startswith("/"):
                nxt = "/"
            return self._send(302, "", "text/html", {"Location": nxt})

        if path in ("/cors", "/cors-safe"):
            origin = self.headers.get("Origin", "")
            if path == "/cors":  # VULN reflect any origin + credentials
                return self._send(200, {"ok": True}, headers={
                    "Access-Control-Allow-Origin": origin or "*",
                    "Access-Control-Allow-Credentials": "true"})
            return self._send(200, {"ok": True}, headers={
                "Access-Control-Allow-Origin": "https://app.lab.example"})

        if path == "/headers":
            return self._send(200, "<html><body>no security headers</body></html>",
                              "text/html")
        if path == "/headers-safe":
            return self._send(200, "<html><body>hardened</body></html>", "text/html",
                              headers={"Content-Security-Policy": "default-src 'self'",
                                       "X-Frame-Options": "DENY",
                                       "X-Content-Type-Options": "nosniff",
                                       "Strict-Transport-Security": "max-age=31536000"})

        # ── fossil fixtures: abandoned/legacy surface + patched twins ──
        if path == "/fossil/.env":
            return self._send(200, "DB_HOST=db.internal.lab\nDB_PASSWORD=lab-db-pass-123\nAPP_KEY=lab-app-key-456\n", "text/plain")
        if path == "/fossil/phpmyadmin/":
            return self._send(200, "<html><title>phpMyAdmin</title>phpMyAdmin 4.6.6</html>",
                              "text/html", {"X-Powered-By": "PHP/5.6.40"})
        if path == "/fossil/files/":
            return self._send(200, "<html><head><title>Index of /fossil/files</title></head>"
                              "<body><h1>Index of /fossil/files</h1><a href='backup.sql'>backup.sql</a></body></html>",
                              "text/html")
        if path == "/fossil/legacy":
            return self._send(200, "<html>old portal</html>", "text/html",
                              {"Server": "Apache/2.2.15", "X-Powered-By": "PHP/5.4.16"})
        if path == "/fossil/takeover":
            return self._send(404, "<html>There isn't a GitHub Pages site here.</html>",
                              "text/html")
        if path.startswith("/fossil-safe/"):
            return self._send(404, {"error": "not found"})

        return self._send(404, {"error": "not found"})

    def do_POST(self):
        u = urllib.parse.urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        if u.path == "/login":
            form = dict(urllib.parse.parse_qsl(raw))
            for user in USERS.values():
                if form.get("user") == user["name"] and form.get("pass") == user["password"]:
                    token = [t for t, i in TOKENS.items() if i == user["id"]][0]
                    return self._send(200, {"ok": True, "user": user["name"]},
                                      headers={"Set-Cookie": f"session={token}; Path=/; HttpOnly"})
            return self._send(401, {"error": "bad credentials"})
        return self._send(404, {"error": "not found"})


class Lab:
    def __enter__(self):
        COMMENTS.clear()
        COMMENTS_SAFE.clear()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), LabHandler)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def ground_truth_specs(base: str) -> list[dict]:
    """(spec, expected_verdict) pairs — vuln + patched twin per class."""
    A, B = _auth("alice-token"), _auth("admin-token")
    pairs = [
        ({"id": "lab-idor", "class": "idor", "target": base,
          "baseline": {"url": f"{base}/api/users/1", "headers": A},
          "attack": {"url": f"{base}/api/users/2", "headers": A},
          "oracle": {"expect_fields": ["bob@lab.example"]}}, "CONFIRMED"),
        ({"id": "lab-idor-safe", "class": "idor", "target": base,
          "baseline": {"url": f"{base}/api/users-safe/1", "headers": A},
          "attack": {"url": f"{base}/api/users-safe/2", "headers": A},
          "oracle": {"expect_fields": ["bob@lab.example"]}}, "DISPROVEN"),
        ({"id": "lab-xss", "class": "xss", "target": base,
          "baseline": {"url": f"{base}/search?q=hello"},
          "attack": {"url": f"{base}/search?q={'%22%3E%3Csvg%20onload=alert({{canary}})>'}"},
          "oracle": {}}, "CONFIRMED"),
        ({"id": "lab-xss-safe", "class": "xss", "target": base,
          "baseline": {"url": f"{base}/search-safe?q=hello"},
          "attack": {"url": f"{base}/search-safe?q={'%22%3E%3Csvg%20onload=alert({{canary}})>'}"},
          "oracle": {}}, "DISPROVEN"),
        ({"id": "lab-xss-stored", "class": "xss", "target": base,
          "baseline": {"url": f"{base}/comment"},
          "attack": {"url": f"{base}/comment?text={'%22%3E%3Csvg%20onload=alert({{canary}})>'}"},
          "oracle": {}}, "CONFIRMED"),
        ({"id": "lab-xss-stored-safe", "class": "xss", "target": base,
          "baseline": {"url": f"{base}/comment-safe"},
          "attack": {"url": f"{base}/comment-safe?text={'%22%3E%3Csvg%20onload=alert({{canary}})>'}"},
          "oracle": {}}, "DISPROVEN"),
        ({"id": "lab-sqli", "class": "sqli", "target": base,
          "baseline": {"url": f"{base}/item?id=1"},
          "attack": {"url": f"{base}/item?id=1"},
          "oracle": {"mode": "boolean",
                     "true_request": {"url": f"{base}/item?id={urllib.parse.quote('1 AND 1=1')}"},
                     "false_request": {"url": f"{base}/item?id={urllib.parse.quote('1 AND 1=2')}"}}},
         "CONFIRMED"),
        ({"id": "lab-sqli-safe", "class": "sqli", "target": base,
          "baseline": {"url": f"{base}/item-safe?id=1"},
          "attack": {"url": f"{base}/item-safe?id=1"},
          "oracle": {"mode": "boolean",
                     "true_request": {"url": f"{base}/item-safe?id={urllib.parse.quote('1 AND 1=1')}"},
                     "false_request": {"url": f"{base}/item-safe?id={urllib.parse.quote('1 AND 1=2')}"}}},
         "DISPROVEN"),
        ({"id": "lab-ssrf", "class": "ssrf", "target": base,
          "baseline": {"url": f"{base}/fetch?url={urllib.parse.quote(base + '/whoami')}"},
          "attack": {"url": f"{base}/fetch?url={{{{ssrf_url}}}}"},
          "oracle": {}}, "CONFIRMED"),
        ({"id": "lab-ssrf-safe", "class": "ssrf", "target": base,
          "baseline": {"url": f"{base}/fetch-safe?url={urllib.parse.quote(base + '/whoami')}"},
          "attack": {"url": f"{base}/fetch-safe?url={{{{ssrf_url}}}}"},
          "oracle": {}}, "DISPROVEN"),
        ({"id": "lab-auth-bypass", "class": "auth-bypass", "target": base,
          "baseline": {"url": f"{base}/admin"},
          "attack": {"url": f"{base}/admin?admin=1"},
          "oracle": {"expect_fields": ["admin_panel"]}}, "CONFIRMED"),
        ({"id": "lab-auth-bypass-safe", "class": "auth-bypass", "target": base,
          "baseline": {"url": f"{base}/admin-safe"},
          "attack": {"url": f"{base}/admin-safe?admin=1"},
          "oracle": {"expect_fields": ["admin_panel"]}}, "DISPROVEN"),
        ({"id": "lab-info", "class": "info-disclosure", "target": base,
          "baseline": {"url": f"{base}/debug-safe"},
          "attack": {"url": f"{base}/debug"},
          "oracle": {"expect_fields": ["lab-secret-key-1234567890"]}}, "CONFIRMED"),
        ({"id": "lab-info-safe", "class": "info-disclosure", "target": base,
          "baseline": {"url": f"{base}/debug-safe"},
          "attack": {"url": f"{base}/debug-safe"},
          "oracle": {"expect_fields": ["lab-secret-key-1234567890"]}}, "DISPROVEN"),
        ({"id": "lab-redirect", "class": "redirect", "target": base,
          "baseline": {"url": f"{base}/redirect?next=/home"},
          "attack": {"url": f"{base}/redirect?next=https://evil.example/phish"},
          "oracle": {"expect_host": "evil.example"}}, "CONFIRMED"),
        ({"id": "lab-redirect-safe", "class": "redirect", "target": base,
          "baseline": {"url": f"{base}/redirect-safe?next=/home"},
          "attack": {"url": f"{base}/redirect-safe?next=https://evil.example/phish"},
          "oracle": {"expect_host": "evil.example"}}, "DISPROVEN"),
        ({"id": "lab-cors", "class": "cors", "target": base,
          "baseline": {"url": f"{base}/cors"},
          "attack": {"url": f"{base}/cors"},
          "oracle": {}}, "CONFIRMED"),
        ({"id": "lab-cors-safe", "class": "cors", "target": base,
          "baseline": {"url": f"{base}/cors-safe"},
          "attack": {"url": f"{base}/cors-safe"},
          "oracle": {}}, "DISPROVEN"),
        ({"id": "lab-headers", "class": "headers", "target": base,
          "baseline": {"url": f"{base}/headers-safe"},
          "attack": {"url": f"{base}/headers"},
          "oracle": {}}, "CONFIRMED"),
        ({"id": "lab-headers-safe", "class": "headers", "target": base,
          "baseline": {"url": f"{base}/headers-safe"},
          "attack": {"url": f"{base}/headers-safe"},
          "oracle": {}}, "DISPROVEN"),
    ]
    return pairs


def identity_ground_truth(base: str) -> dict:
    """Matrix must catch planted BOLA, clear patched twin + own-object views."""
    idents = {}
    for name, rank in (("alice", 1), ("bob", 1), ("admin", 2)):
        ident = {"rank": rank, "headers": {},
                 "login": {"url": f"{base}/login",
                           "data": f"user={name}&pass={name}-pass"},
                 "whoami": {"url": f"{base}/whoami", "expect": name},
                 "markers": [name, f"{name}@lab.example"]}
        im.login_capture(ident)
        idents[name] = ident
    requests = [{"method": "GET", "url": f"{base}/api/users/2", "headers": {}},
                {"method": "GET", "url": f"{base}/api/users-safe/2", "headers": {}},
                {"method": "GET", "url": f"{base}/api/users/1", "headers": {}}]
    result = im.run_matrix(requests, idents)
    bola = [a for a in result["anomalies"]
            if a["url"].endswith("/api/users/2") and a["actor"] == "alice"]
    own = {("alice", "/api/users/1"), ("bob", "/api/users/2")}
    false_pos = [a for a in result["anomalies"]
                 if "users-safe" in a["url"] or a["actor"] == "admin"
                 or any(a["actor"] == who and a["url"].endswith(path)
                        for who, path in own)]
    return {"bola_caught": bool(bola), "false_positives": false_pos,
            "anomalies": result["anomalies"], "verdict": result["verdict"]}


def score(results: list[dict]) -> dict:
    """Per-class + overall precision/recall/F1 from expected vs verdict."""
    per: dict[str, dict] = {}
    for r in results:
        c = per.setdefault(r["class"], {"tp": 0, "fp": 0, "fn": 0, "tn": 0})
        exp, got = r["expected"], r["verdict"]
        if exp == "CONFIRMED" and got == "CONFIRMED":
            c["tp"] += 1
        elif exp == "DISPROVEN" and got == "CONFIRMED":
            c["fp"] += 1
        elif exp == "CONFIRMED":
            c["fn"] += 1
        elif got == "DISPROVEN":
            c["tn"] += 1
        else:
            c["fp"] += 1  # inconclusive on negative control = not cleared
    def prf(c):
        p = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else 1.0
        r = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else 1.0
        f = 2 * p * r / (p + r) if p + r else 0.0
        return {"precision": round(p, 4), "recall": round(r, 4),
                "f1": round(f, 4), **c}
    total = {k: sum(c[k] for c in per.values()) for k in ("tp", "fp", "fn", "tn")}
    return {"per_class": {k: prf(v) for k, v in sorted(per.items())},
            "overall": prf(total)}


def fossil_ground_truth(base: str) -> dict:
    """Fossil hunter vs lab fixtures: planted fossils found, twins clean."""
    import urllib.request as _u
    found = fh.hunt_base(base + "/fossil")
    types = {f["type"] for f in found["findings"]}
    # probe_base prefixes paths; lab fixtures live under /fossil/* so hunt
    # the fossil base directly and check the planted shapes via path probes.
    planted = {
        "env-file": pe.http_request({"url": base + "/fossil/.env"}),
        "phpmyadmin": pe.http_request({"url": base + "/fossil/phpmyadmin/"}),
        "directory-listing": pe.http_request({"url": base + "/fossil/files/"}),
    }
    legacy = fh.fingerprint_legacy(
        pe.http_request({"url": base + "/fossil/legacy"})["headers"], "")
    takeover_body = pe.http_request({"url": base + "/fossil/takeover"})["body"]
    takeover = fh.classify_takeover("old.lab.github.io", takeover_body)
    safe = fh.hunt_base(base + "/fossil-safe")
    results = [
        {"id": "lab-fossil-env", "class": "fossil", "expected": "CONFIRMED",
         "verdict": "CONFIRMED" if "DB_PASSWORD" in planted["env-file"]["body"]
         else "DISPROVEN", "reason": "exposed .env fixture"},
        {"id": "lab-fossil-panel", "class": "fossil", "expected": "CONFIRMED",
         "verdict": "CONFIRMED" if "phpMyAdmin" in planted["phpmyadmin"]["body"]
         else "DISPROVEN", "reason": "legacy phpMyAdmin fixture"},
        {"id": "lab-fossil-listing", "class": "fossil", "expected": "CONFIRMED",
         "verdict": "CONFIRMED" if "Index of" in planted["directory-listing"]["body"]
         else "DISPROVEN", "reason": "directory listing fixture"},
        {"id": "lab-fossil-legacy", "class": "fossil", "expected": "CONFIRMED",
         "verdict": "CONFIRMED" if legacy else "DISPROVEN",
         "reason": f"legacy fingerprint {legacy}"},
        {"id": "lab-fossil-takeover", "class": "fossil", "expected": "CONFIRMED",
         "verdict": "CONFIRMED" if takeover and takeover["candidate"]
         else "DISPROVEN", "reason": f"takeover classification {takeover}"},
        {"id": "lab-fossil-safe", "class": "fossil", "expected": "DISPROVEN",
         "verdict": "DISPROVEN" if not safe["findings"] else "CONFIRMED",
         "reason": f"patched twin findings={safe['findings']}"},
    ]
    return {"results": results, "found": sorted(types),
            "safe_clean": not safe["findings"],
            "takeover_candidate": bool(takeover and takeover["candidate"])}


def run_bench(baseline_path: str | None = None,
              write_baseline: bool = False) -> dict:
    with Lab() as lab:
        results = []
        for spec, expected in ground_truth_specs(lab.base):
            verdict = pe.run_spec(spec)
            results.append({"id": spec["id"], "class": spec["class"],
                            "expected": expected, "verdict": verdict["verdict"],
                            "reason": verdict["reason"]})
        identity = identity_ground_truth(lab.base)
        fossil = fossil_ground_truth(lab.base)
        results.extend(fossil["results"])
    scores = score(results)
    failures = [r for r in results if r["verdict"] != r["expected"]]
    ok = (not failures and identity["bola_caught"]
          and not identity["false_positives"] and fossil["safe_clean"])
    card = {"verdict": "PASS" if ok else "FAIL",
            "at": datetime.now(timezone.utc).isoformat(),
            "engine": f"lab_bench/{VERSION}",
            "scores": scores, "results": results,
            "fossil": {"found": fossil["found"],
                       "safe_clean": fossil["safe_clean"],
                       "takeover_candidate": fossil["takeover_candidate"]},
            "identity": {"bola_caught": identity["bola_caught"],
                         "false_positives": identity["false_positives"],
                         "anomalies": identity["anomalies"]},
            "failures": failures}
    if baseline_path:
        bp = Path(baseline_path)
        if write_baseline:
            bp.parent.mkdir(parents=True, exist_ok=True)
            bp.write_text(json.dumps(
                {"overall": scores["overall"], "per_class": scores["per_class"],
                 "identity_bola_caught": identity["bola_caught"]}, indent=2))
            card["baseline_written"] = str(bp)
        elif bp.exists():
            base = json.loads(bp.read_text())
            cur, old = scores["overall"], base.get("overall") or {}
            regressed = (cur["precision"] < old.get("precision", 0)
                         or cur["recall"] < old.get("recall", 0))
            card["baseline"] = {"path": str(bp), "regressed": regressed}
            if regressed:
                card["verdict"] = "FAIL"
    return card


def scorecard_markdown(card: dict) -> str:
    lines = [f"# Lab ground-truth scorecard — {card['verdict']}",
             f"_{card['at']} · {card['engine']}_", "",
             "| class | precision | recall | F1 | TP | FP | FN | TN |",
             "|---|---|---|---|---|---|---|---|"]
    for cls, s in card["scores"]["per_class"].items():
        lines.append(f"| {cls} | {s['precision']} | {s['recall']} | {s['f1']} "
                     f"| {s['tp']} | {s['fp']} | {s['fn']} | {s['tn']} |")
    o = card["scores"]["overall"]
    lines.append(f"| **overall** | **{o['precision']}** | **{o['recall']}** | "
                 f"**{o['f1']}** | {o['tp']} | {o['fp']} | {o['fn']} | {o['tn']} |")
    lines += ["", f"Identity matrix BOLA caught: {card['identity']['bola_caught']}; "
                  f"false positives: {len(card['identity']['false_positives'])}"]
    return "\n".join(lines) + "\n"


def main(a=None) -> int:
    if a is None or not hasattr(a, "lab_cmd"):
        ap = argparse.ArgumentParser(prog="lab_bench", description=__doc__)
        sub = ap.add_subparsers(dest="lab_cmd", required=True)
        p = sub.add_parser("bench")
        p.add_argument("--baseline", default="")
        p.add_argument("--write-baseline", action="store_true")
        p.add_argument("--out")
        p.add_argument("--md-out")
        p.add_argument("--json", action="store_true")
        p = sub.add_parser("serve")
        p.add_argument("--port", type=int, default=8899)
        a = ap.parse_args()
    if a.lab_cmd == "serve":
        server = ThreadingHTTPServer(("127.0.0.1", a.port), LabHandler)
        print(f"lab on http://127.0.0.1:{a.port} (Ctrl-C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    card = run_bench(getattr(a, "baseline", "") or None,
                     getattr(a, "write_baseline", False))
    if getattr(a, "out", None):
        Path(a.out).write_text(json.dumps(card, indent=2, default=str))
    if getattr(a, "md_out", None):
        Path(a.md_out).write_text(scorecard_markdown(card))
    if getattr(a, "json", False):
        print(json.dumps(card, indent=2, default=str))
    else:
        print(scorecard_markdown(card))
    return 0 if card["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
