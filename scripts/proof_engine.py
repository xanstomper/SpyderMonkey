#!/usr/bin/env python3
"""SPYDERMONKEY PROOF ENGINE — hypothesis -> CONFIRMED / DISPROVEN / INCONCLUSIVE.

Brain-dead contract for any coding agent:
  spydermonkey.py proof run --spec finding.json --json
  -> one JSON verdict. Exit 0 = CONFIRMED, 1 = DISPROVEN, 2 = INCONCLUSIVE/error.

A finding is CONFIRMED only when its class oracle trips on 2 consecutive
replays. DISPROVEN only when clean twice. Anything else is INCONCLUSIVE
with a reason — never a guess dressed as a verdict.

Spec format (all the agent must write):
  {
    "id": "SPY-001", "class": "idor",
    "target": "https://in-scope.example",
    "baseline": {"method": "GET", "url": ".../api/users/1",
                 "headers": {"Authorization": "Bearer <alice>"}},
    "attack":   {"method": "GET", "url": ".../api/users/2",
                 "headers": {"Authorization": "Bearer <alice>"}},
    "oracle":   {"expect_fields": ["bob@example.com"]}
  }

Template tokens substituted per replay: {{canary}} (unique marker),
{{ssrf_url}} (localhost canary listener URL, ssrf class).
Classes: idor, bola, xss, sqli, ssrf, auth-bypass, info-disclosure,
         redirect, cors, headers.
Scope: every URL must pass scope_authority (declared estate) or be
localhost/lab. Out-of-scope = refused, no request sent. Stdlib only,
zero external APIs.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import secrets
import shlex
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "8.7.1"
CLASSES = ["idor", "bola", "xss", "sqli", "ssrf", "auth-bypass",
           "info-disclosure", "redirect", "cors", "headers"]

SENSITIVE_PATTERNS = [
    (r"(?i)(api[_-]?key|secret|password|passwd|private[_-]?key)\s*[:=]\s*[\"']?[A-Za-z0-9_\-./+]{8,}", "credential-assignment"),
    (r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----", "private-key"),
    (r"AKIA[0-9A-Z]{16}", "aws-access-key"),
    (r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}", "jwt"),
    (r"(?i)(ssn|social[_ ]security)\s*[:=]\s*[\"']?\d{3}-\d{2}-\d{4}", "ssn"),
    (r"(?i)(internal|debug|stack[_ ]?trace|traceback)\s*[:=]", "debug-leak"),
]
SQL_ERRORS = [r"(?i)sql syntax", r"(?i)mysql_fetch", r"(?i)ORA-\d{5}",
              r"(?i)PostgreSQL.*ERROR", r"(?i)sqlite3\.OperationalError",
              r"(?i)unclosed quotation mark", r"(?i)syntax error at or near"]
SECURITY_HEADERS = ["content-security-policy", "x-frame-options",
                    "x-content-type-options", "strict-transport-security"]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def scope_ok(url: str) -> tuple[bool, str]:
    """Declared-estate gate. Localhost/lab always legal (scope_authority rule)."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import scope_authority as sa
        ok, reason, _ = sa.check(url, strict=True, audit=True, allow_lab=True)
        return ok, reason
    except Exception:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if host in ("localhost", "127.0.0.1", "::1"):
            return True, "lab target (localhost)"
        return False, "no scope authority available; non-lab target refused"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def http_request(req: dict, timeout: float = 10.0) -> dict:
    """One HTTP request, redirects NOT followed (redirect class needs them raw)."""
    method = str(req.get("method", "GET")).upper()
    url = str(req["url"])
    headers = {str(k): str(v) for k, v in (req.get("headers") or {}).items()}
    body = req.get("body")
    data = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            headers.setdefault("Content-Type", "application/json")
        else:
            data = str(body).encode()
    r = urllib.request.Request(url, data=data, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect)
    t0 = time.time()
    try:
        with opener.open(r, timeout=timeout) as resp:
            raw = resp.read(1_000_000)
            status, hdrs = resp.status, dict(resp.headers.items())
    except urllib.error.HTTPError as e:
        raw = e.read(1_000_000)
        status, hdrs = e.code, dict(e.headers.items()) if e.headers else {}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "status": 0,
                "headers": {}, "body": "", "elapsed": round(time.time() - t0, 3)}
    text = raw.decode("utf-8", "replace")
    return {"ok": True, "status": status,
            "headers": {k.lower(): v for k, v in hdrs.items()},
            "body": text, "elapsed": round(time.time() - t0, 3)}


def curl_command(req: dict) -> str:
    parts = ["curl", "-sS", "-i", "-X", str(req.get("method", "GET")).upper()]
    for k, v in (req.get("headers") or {}).items():
        if k.lower() in ("authorization", "cookie"):
            v = "<redacted>"
        parts += ["-H", f"{k}: {v}"]
    if req.get("body") is not None:
        b = req["body"] if isinstance(req["body"], str) else json.dumps(req["body"])
        parts += ["--data", b]
    parts.append(str(req["url"]))
    return " ".join(shlex.quote(p) for p in parts)


def substitute(obj, tokens: dict):
    if isinstance(obj, str):
        for k, v in tokens.items():
            obj = obj.replace("{{" + k + "}}", v)
        return obj
    if isinstance(obj, dict):
        return {k: substitute(v, tokens) for k, v in obj.items()}
    if isinstance(obj, list):
        return [substitute(v, tokens) for v in obj]
    return obj


class CanaryListener:
    """Localhost listener proving SSRF: server fetched us = trip."""

    def __init__(self):
        self.hits: list[str] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.hits.append(self.path)
                body = b"spyder-canary"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            do_POST = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.server.server_close()

    def url(self, token: str) -> str:
        return f"http://127.0.0.1:{self.port}/canary/{token}"


# ── oracles: (spec, baseline_resp, attack_resp, ctx) -> (tripped|None, reason, details)
def _fields_present(body: str, fields: list) -> list:
    return [f for f in fields if str(f) in body]


def oracle_idor(spec, base, atk, ctx):
    expect = (spec.get("oracle") or {}).get("expect_fields") or []
    if atk["status"] != 200:
        return False, f"attack status {atk['status']} (foreign object not served)", {}
    found = _fields_present(atk["body"], expect)
    foreign = [f for f in found if str(f) not in base["body"]]
    if expect and foreign:
        return True, f"foreign object fields served to wrong identity: {foreign}", {"fields": foreign}
    if expect and not found:
        return False, "expected foreign fields absent from attack response", {}
    # No expect_fields: differential — attack body differs from baseline and
    # carries sensitive-looking fields the baseline lacks.
    import re as _re
    def _owner_vals(body):
        return set(_re.findall(r'"(?:email|owner|username|account)"\s*:\s*"([^"]+)"', body, _re.I))
    foreign_owner = _owner_vals(atk["body"]) - _owner_vals(base["body"])
    if foreign_owner:
        return True, f"foreign owner identity served: {sorted(foreign_owner)}", \
               {"fields": sorted(foreign_owner)}
    sens = sensitive_hits(atk["body"])
    base_sens = sensitive_hits(base["body"])
    extra = [s for s in sens if s not in base_sens]
    if extra and sha(atk["body"]) != sha(base["body"]):
        return True, f"attack response carries sensitive fields baseline lacks: {extra}", {"fields": extra}
    return None, "no expect_fields and no differential signal; add oracle.expect_fields", {}


def oracle_xss(spec, base, atk, ctx):
    payload = ctx["payload"]
    if payload and payload in atk["body"]:
        return True, "canary payload reflected unescaped (executable context)", {"payload": payload}
    if payload and html.escape(payload) in atk["body"]:
        return False, "payload reflected HTML-escaped only", {}
    if ctx["canary"] in atk["body"]:
        return None, "canary reflected but payload mangled; inspect context manually", {}
    return False, "canary not reflected", {}


def oracle_sqli(spec, base, atk, ctx):
    mode = (spec.get("oracle") or {}).get("mode", "boolean")
    if mode == "error":
        hits = [p for p in SQL_ERRORS if re.search(p, atk["body"]) and not re.search(p, base["body"])]
        return (True, f"SQL error differential: {hits}", {"patterns": hits}) if hits else \
               (False, "no SQL error differential", {})
    if mode == "time":
        thresh = float((spec.get("oracle") or {}).get("delay_seconds", 2.0))
        if atk["elapsed"] >= thresh and base["elapsed"] < thresh / 2:
            return True, f"time differential attack={atk['elapsed']}s baseline={base['elapsed']}s", {}
        return False, f"no time differential attack={atk['elapsed']}s baseline={base['elapsed']}s", {}
    # boolean: ctx carries true/false responses
    t, f = ctx.get("true_resp"), ctx.get("false_resp")
    if not t or not f:
        return None, "boolean mode needs oracle.true_request and oracle.false_request", {}
    if sha(t["body"]) == sha(base["body"]) and sha(f["body"]) != sha(base["body"]):
        return True, "boolean differential: TRUE==baseline, FALSE differs", {}
    if sha(t["body"]) == sha(f["body"]):
        return False, "TRUE and FALSE responses identical (parameterized/safe)", {}
    return None, "boolean responses differ from baseline in both arms", {}


def oracle_ssrf(spec, base, atk, ctx):
    if ctx.get("canary_hits"):
        return True, f"server fetched localhost canary: {ctx['canary_hits']}", {"hits": ctx["canary_hits"]}
    expect = (spec.get("oracle") or {}).get("expect_fields") or []
    found = _fields_present(atk["body"], expect)
    if expect and found and not _fields_present(base["body"], expect):
        return True, f"internal content in attack response: {found}", {"fields": found}
    if atk["status"] == 200 and "spyder-canary" in atk["body"]:
        return True, "canary body returned through target", {}
    return False, "canary never hit, no internal content differential", {}


def oracle_auth_bypass(spec, base, atk, ctx):
    markers = (spec.get("oracle") or {}).get("expect_fields") or []
    if base["status"] in (401, 403) or 300 <= base["status"] < 400:
        if atk["status"] == 200:
            found = _fields_present(atk["body"], markers)
            if not markers or found:
                return True, f"baseline denied ({base['status']}), bypass served 200 {found}", {"fields": found}
            return None, "bypass returned 200 but markers absent", {}
        return False, f"bypass denied too (status {atk['status']})", {}
    return None, f"baseline was not denied (status {base['status']}); spec is wrong", {}


def sensitive_hits(body: str) -> list:
    return [name for pat, name in SENSITIVE_PATTERNS if re.search(pat, body)]


def oracle_info(spec, base, atk, ctx):
    expect = (spec.get("oracle") or {}).get("expect_fields") or []
    found = [f for f in _fields_present(atk["body"], expect) if str(f) not in base["body"]]
    hits = [h for h in sensitive_hits(atk["body"]) if h not in sensitive_hits(base["body"])]
    if found or hits:
        return True, f"sensitive disclosure differential fields={found} patterns={hits}", \
               {"fields": found, "patterns": hits}
    return False, "no sensitive differential", {}


def oracle_redirect(spec, base, atk, ctx):
    loc = atk["headers"].get("location", "")
    expect_host = (spec.get("oracle") or {}).get("expect_host", "")
    if 300 <= atk["status"] < 400 and loc:
        host = urllib.parse.urlsplit(loc).hostname or ""
        target_host = urllib.parse.urlsplit(str(spec.get("target", ""))).hostname or ""
        if expect_host and host == expect_host:
            return True, f"redirects to attacker host {host}", {"location": loc}
        if host and host != target_host:
            return True, f"redirects off-site to {host}", {"location": loc}
        return False, f"redirect stays on-site ({loc})", {"location": loc}
    return False, f"no redirect (status {atk['status']})", {}


def oracle_cors(spec, base, atk, ctx):
    acao = atk["headers"].get("access-control-allow-origin", "")
    acac = atk["headers"].get("access-control-allow-credentials", "").lower()
    evil = ctx.get("evil_origin", "https://evil.example")
    if acao == evil and acac == "true":
        return True, f"origin reflected with credentials: {acao}", {}
    if acao == "*" and acac == "true":
        return True, "wildcard origin with credentials", {}
    if acao == evil:
        return None, "origin reflected but no credentials flag (lower severity)", {}
    return False, f"no dangerous CORS (acao={acao or 'absent'} acac={acac or 'absent'})", {}


def oracle_headers(spec, base, atk, ctx):
    missing = [h for h in SECURITY_HEADERS if h not in atk["headers"]]
    want = (spec.get("oracle") or {}).get("missing") or SECURITY_HEADERS
    bad = [h for h in want if h in missing]
    if bad:
        return True, f"missing security headers: {bad}", {"missing": bad}
    return False, "all checked security headers present", {}


ORACLES = {"idor": oracle_idor, "bola": oracle_idor, "xss": oracle_xss,
           "sqli": oracle_sqli, "ssrf": oracle_ssrf,
           "auth-bypass": oracle_auth_bypass, "info-disclosure": oracle_info,
           "redirect": oracle_redirect, "cors": oracle_cors,
           "headers": oracle_headers}


def _evidence(req: dict, resp: dict) -> dict:
    return {"request": {"method": req.get("method", "GET"), "url": req["url"],
                        "curl": curl_command(req)},
            "status": resp["status"], "elapsed": resp["elapsed"],
            "body_sha256": sha(resp["body"]), "body_len": len(resp["body"]),
            "headers": resp["headers"]}


def run_once(spec: dict, timeout: float = 10.0) -> dict:
    """One replay: baseline + attack (+ class extras), oracle verdict."""
    cls = str(spec.get("class", "")).lower()
    canary = "spy" + secrets.token_hex(6)
    payload = f'"><svg onload=alert({canary})>'
    ctx = {"canary": canary, "payload": payload,
           "evil_origin": (spec.get("oracle") or {}).get("evil_origin", "https://evil.example")}
    listener = CanaryListener() if cls == "ssrf" else None
    try:
        if listener:
            listener.__enter__()
        tokens = {"canary": canary, "payload": payload,
                  "ssrf_url": listener.url(canary) if listener else ""}
        base_req = substitute(spec.get("baseline") or {}, tokens)
        atk_req = substitute(spec.get("attack") or {}, tokens)
        if cls == "cors":
            atk_req.setdefault("headers", {})["Origin"] = ctx["evil_origin"]
        base = http_request(base_req, timeout) if base_req.get("url") else \
            {"ok": True, "status": 0, "headers": {}, "body": "", "elapsed": 0}
        atk = http_request(atk_req, timeout)
        if cls == "sqli" and (spec.get("oracle") or {}).get("mode", "boolean") == "boolean":
            o = spec.get("oracle") or {}
            if o.get("true_request"):
                ctx["true_resp"] = http_request(substitute(o["true_request"], tokens), timeout)
            if o.get("false_request"):
                ctx["false_resp"] = http_request(substitute(o["false_request"], tokens), timeout)
        if listener:
            time.sleep(0.3)
            ctx["canary_hits"] = list(listener.hits)
    finally:
        if listener:
            listener.__exit__()
    if not atk.get("ok"):
        return {"tripped": None, "reason": f"attack request failed: {atk.get('error')}",
                "baseline": _evidence(base_req, base), "attack": _evidence(atk_req, atk)}
    tripped, reason, details = ORACLES[cls](spec, base, atk, ctx)
    return {"tripped": tripped, "reason": reason, "details": details,
            "baseline": _evidence(base_req, base), "attack": _evidence(atk_req, atk)}


def run_spec(spec: dict, replays: int = 2, timeout: float = 10.0) -> dict:
    """Full verdict. CONFIRMED/DISPROVEN only on unanimous replays."""
    cls = str(spec.get("class", "")).lower()
    out = {"id": spec.get("id", "finding"), "class": cls,
           "target": spec.get("target", ""), "at": now_iso(),
           "engine": f"proof_engine/{VERSION}"}
    if cls not in ORACLES:
        return {**out, "verdict": "INCONCLUSIVE",
                "reason": f"unknown class {cls!r}; known: {CLASSES}", "replays": []}
    urls = [spec.get("target", "")]
    for key in ("baseline", "attack"):
        if (spec.get(key) or {}).get("url"):
            urls.append(spec[key]["url"])
    for key in ("true_request", "false_request"):
        r = (spec.get("oracle") or {}).get(key) or {}
        if r.get("url"):
            urls.append(r["url"])
    for url in urls:
        if not url:
            continue
        # ssrf_url token points at our own listener; the target URL itself is gated.
        ok, reason = scope_ok(str(url).replace("{{ssrf_url}}", "http://127.0.0.1/"))
        if not ok:
            return {**out, "verdict": "REFUSED",
                    "reason": f"LIVE-FIRE REFUSED — {url}: {reason}", "replays": []}
    results = [run_once(spec, timeout) for _ in range(max(2, replays))]
    trips = [r["tripped"] for r in results]
    if all(t is True for t in trips):
        verdict = "CONFIRMED"
    elif all(t is False for t in trips):
        verdict = "DISPROVEN"
    else:
        verdict = "INCONCLUSIVE"
    return {**out, "verdict": verdict,
            "reason": "; ".join(r["reason"] for r in results),
            "replays": results, "spec": redact_spec(spec),
            "bundle_sha256": sha(json.dumps(
                [{k: r[k] for k in ("tripped", "reason")} for r in results],
                sort_keys=True))}


def redact_spec(spec: dict) -> dict:
    """Bundle-safe spec copy: auth material never lands in evidence."""
    import copy
    spec = copy.deepcopy(spec)
    def walk(obj):
        if isinstance(obj, dict):
            return {k: ("<redacted>" if k.lower() in ("authorization", "cookie")
                        else walk(v)) for k, v in obj.items()}
        if isinstance(obj, list):
            return [walk(v) for v in obj]
        return obj
    return walk(spec)


def verify_bundle(bundle: dict) -> dict:
    """Offline integrity check of a stored evidence bundle."""
    replays = bundle.get("replays") or []
    expect = sha(json.dumps(
        [{k: r.get(k) for k in ("tripped", "reason")} for r in replays],
        sort_keys=True))
    ok = expect == bundle.get("bundle_sha256")
    return {"ok": ok, "verdict": bundle.get("verdict"),
            "reason": "bundle hash matches" if ok else "bundle hash MISMATCH (tampered or truncated)"}


def _emit(obj: dict, as_json: bool) -> int:
    verdict = obj.get("verdict", "")
    rc = {"CONFIRMED": 0, "DISPROVEN": 1}.get(verdict, 2)
    if as_json:
        print(json.dumps(obj, indent=2, default=str))
    else:
        print(f"{verdict} {obj.get('id')} [{obj.get('class')}] {obj.get('reason')}")
    return rc


def main(a=None) -> int:
    if a is None or not hasattr(a, "proof_cmd"):
        ap = argparse.ArgumentParser(prog="proof_engine", description=__doc__)
        sub = ap.add_subparsers(dest="proof_cmd", required=True)
        for name in ("run", "replay"):
            p = sub.add_parser(name)
            p.add_argument("--spec" if name == "run" else "--bundle", required=True)
            p.add_argument("--out")
            p.add_argument("--json", action="store_true")
        p = sub.add_parser("verify")
        p.add_argument("--bundle", required=True)
        p.add_argument("--json", action="store_true")
        p = sub.add_parser("classes")
        p.add_argument("--json", action="store_true")
        a = ap.parse_args()
    as_json = getattr(a, "json", False)
    if a.proof_cmd == "classes":
        obj = {"classes": CLASSES, "verdicts": ["CONFIRMED", "DISPROVEN", "INCONCLUSIVE", "REFUSED"],
               "exit_codes": {"0": "CONFIRMED", "1": "DISPROVEN", "2": "INCONCLUSIVE/error"}}
        print(json.dumps(obj, indent=2) if as_json else "\n".join(CLASSES))
        return 0
    if a.proof_cmd == "verify":
        bundle = json.loads(Path(a.bundle).read_text())
        res = verify_bundle(bundle)
        print(json.dumps(res, indent=2) if as_json else res["reason"])
        return 0 if res["ok"] else 2
    if a.proof_cmd == "replay":
        bundle = json.loads(Path(a.bundle).read_text())
        spec = bundle.get("spec") or {}
    else:
        spec = json.loads(Path(a.spec).read_text())
    result = run_spec(spec)
    if getattr(a, "out", None):
        Path(a.out).write_text(json.dumps(result, indent=2, default=str))
    return _emit(result, as_json)


if __name__ == "__main__":
    sys.exit(main())
