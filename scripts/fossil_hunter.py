#!/usr/bin/env python3
"""SPYDERMONKEY FOSSIL HUNTER — abandoned/legacy surface on an in-scope estate.

Ben's proven pattern: the forgotten Turkish funnel, legacy PHP/MariaDB,
dead subdomains, abandoned panels. This hunts that shape locally:
  - subdomain brute from a bundled wordlist (local DNS resolver only)
  - vhost probing, legacy stack fingerprinting (EOL PHP/Java/WordPress,
    old Apache/nginx banners)
  - dead-but-live panels + exposed files (phpMyAdmin, VestaCP, Adminer,
    .git/HEAD, .env, backups, phpinfo, directory listing)
  - stale-DNS takeover candidates (CNAME -> unclaimed service, detection
    only, never claims anything)
  - dev/staging hosts

Brain-dead contract:
  spydermonkey.py fossil hunt --domain in-scope.example --json
  spydermonkey.py fossil hunt --base-url http://127.0.0.1:PORT --json  (lab)
Exit 0 = fossils found, 1 = clean, 2 = refused/error. Scope-gated to the
declared estate or localhost. Stdlib only, zero external APIs (no cert
transparency, no third-party DNS services — system resolver only).
Findings carry proof-engine-ready specs where an oracle applies.
"""
from __future__ import annotations

import argparse
import json
import re
import socket
import struct
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from proof_engine import http_request, scope_ok  # noqa: E402

VERSION = "8.7.2"

SUBDOMAIN_WORDLIST = """www mail ftp smtp pop imap webmail admin panel cp cpanel whm
plesk vestacp phpmyadmin adminer db database mysql postgres redis mongo elastic
dev staging stage test testing qa uat beta alpha demo sandbox playground
old legacy archive backup bak v1 v2 api api-dev api-staging internal intranet
vpn remote gateway portal dashboard console manage management support helpdesk
blog shop store wordpress wp joomla drupal magento laravel php java tomcat
jenkins gitlab git ci cd build deploy monitor grafana kibana prometheus
tr ru de fr es it nl uk us eu asia cn jp kr br in id vn th ph my sg hk tw
m mobile app apps static assets cdn media files upload uploads download
secure login auth sso oauth account accounts billing pay payment checkout
crm erp hr finance sales marketing analytics tracking ads affiliate partner
forum community chat xmpp jabber irc teams slack wiki docs help kb faq
ns1 ns2 dns mx relay proxy cache origin direct server host node cluster
k8s docker swarm rancher consul vault consul nomad etcd zookeeper kafka
solr sphinx memcached varnish haproxy nginx apache iis tomcat jboss weblogic
oracle sap sharepoint exchange owa autodiscover lync skype citrix vmware
backup01 db01 web01 app01 srv01 host01 test01 dev01 stage01 old01 legacy01
fossil forgotten abandoned temp tmp misc other extra new2 site2 web2
""".split()

EXPOSED_PATHS = [
    ("/.env", "env-file", r"(?i)(DB_|APP_KEY|SECRET|PASSWORD)\s*="),
    ("/.git/HEAD", "git-exposed", r"ref:\s*refs/"),
    ("/.git/config", "git-config", r"\[core\]"),
    ("/phpinfo.php", "phpinfo", r"(?i)phpinfo\(\)|PHP Version"),
    ("/info.php", "phpinfo", r"(?i)phpinfo\(\)|PHP Version"),
    ("/backup.zip", "backup-archive", r"PK\x03\x04"),
    ("/backup.sql", "backup-sql", r"(?i)CREATE TABLE|INSERT INTO"),
    ("/dump.sql", "backup-sql", r"(?i)CREATE TABLE|INSERT INTO"),
    ("/.DS_Store", "ds-store", r"Bud1"),
    ("/server-status", "apache-status", r"(?i)Apache Server Status"),
    ("/actuator/env", "spring-actuator", r'"propertySources"'),
    ("/actuator/heapdump", "spring-heapdump", r"JAVA PROFILE"),
    ("/wp-config.php.bak", "wp-config-backup", r"DB_PASSWORD"),
    ("/config.php.bak", "config-backup", r"(?i)password"),
    ("/.svn/entries", "svn-exposed", r"dir\s*$"),
    ("/.aws/credentials", "aws-creds", r"aws_access_key_id"),
]

PANEL_PATHS = [
    ("/phpmyadmin/", "phpmyadmin", r"(?i)phpMyAdmin"),
    ("/pma/", "phpmyadmin", r"(?i)phpMyAdmin"),
    ("/adminer.php", "adminer", r"(?i)Adminer"),
    ("/vestacp/", "vestacp", r"(?i)Vesta"),
    ("/cpanel", "cpanel", r"(?i)cPanel"),
    ("/wp-admin/", "wordpress-admin", r"(?i)WordPress|wp-login"),
    ("/administrator/", "joomla-admin", r"(?i)Joomla"),
    ("/manager/html", "tomcat-manager", r"(?i)Tomcat"),
    ("/jenkins/", "jenkins", r"(?i)Jenkins"),
    ("/grafana/", "grafana", r"(?i)Grafana"),
]

LEGACY_PATTERNS = [
    (r"PHP/([0-7]\.\d+\.\d+)", "php", (8, 0), "EOL PHP"),
    (r"Apache/([12]\.[0-3]\.\d+)", "apache", None, "legacy Apache"),
    (r"nginx/1\.([0-9]|1[0-7])\.", "nginx", None, "legacy nginx"),
    (r"WordPress ([0-5]\.\d+)", "wordpress", None, "legacy WordPress"),
    (r"generator\" content=\"WordPress ([0-5]\.\d+)", "wordpress", None, "legacy WordPress"),
    (r"Microsoft-IIS/([0-7]\.\d+)", "iis", None, "legacy IIS"),
    (r"Apache Tomcat/([0-8]\.\d+)", "tomcat", None, "legacy Tomcat"),
    (r"OpenSSL/1\.0\.", "openssl", None, "EOL OpenSSL 1.0"),
    (r"MariaDB/5\.", "mariadb", None, "EOL MariaDB 5"),
    (r"MySQL/5\.[0-6]\.", "mysql", None, "EOL MySQL"),
]

TAKEOVER_SERVICES = [
    ("github.io", "GitHub Pages", r"There isn't a GitHub Pages site here"),
    ("herokuapp.com", "Heroku", r"No such app"),
    ("herokudns.com", "Heroku", r"No such app"),
    ("s3.amazonaws.com", "AWS S3", r"NoSuchBucket"),
    ("azurewebsites.net", "Azure", r"404 Web Site not found"),
    ("cloudfront.net", "CloudFront", r"ERROR: The request could not be satisfied"),
    ("fastly.net", "Fastly", r"Fastly error: unknown domain"),
    ("ghost.io", "Ghost", r"The thing you were looking for is no longer here"),
    ("surge.sh", "Surge", r"project not found"),
    ("bitbucket.io", "Bitbucket", r"Repository not found"),
    ("netlify.app", "Netlify", r"Not Found - Request ID"),
    ("vercel.app", "Vercel", r"DEPLOYMENT_NOT_FOUND"),
]


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def resolve(host: str) -> list[str]:
    try:
        return sorted({ai[4][0] for ai in socket.getaddrinfo(host, None)})
    except Exception:
        return []


def dns_cname(host: str, resolver: str | None = None, timeout=3.0) -> str | None:
    """Minimal DNS wire query for CNAME (system resolver, no external API)."""
    if resolver is None:
        try:
            for line in Path("/etc/resolv.conf").read_text().splitlines():
                if line.startswith("nameserver"):
                    resolver = line.split()[1]
                    break
        except Exception:
            pass
    if not resolver:
        return None
    tid = 0x5350
    qname = b"".join(struct.pack("B", len(p)) + p.encode()
                     for p in host.rstrip(".").split(".")) + b"\x00"
    packet = struct.pack(">HHHHHH", tid, 0x0100, 1, 0, 0, 0) + qname \
        + struct.pack(">HH", 5, 1)  # CNAME, IN
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(timeout)
        sock.sendto(packet, (resolver, 53))
        data, _ = sock.recvfrom(4096)
        sock.close()
    except Exception:
        return None
    try:
        if len(data) < 12 or struct.unpack(">H", data[:2])[0] != tid:
            return None
        qd, an = struct.unpack(">HH", data[4:8])
        off = 12
        def skip_name(off):
            while data[off] != 0:
                if data[off] & 0xC0 == 0xC0:
                    return off + 2
                off += data[off] + 1
            return off + 1
        def read_name(off):
            labels, jumped, end = [], False, off
            while True:
                ln = data[off]
                if ln == 0:
                    end = off + 1 if not jumped else end
                    break
                if ln & 0xC0 == 0xC0:
                    ptr = struct.unpack(">H", data[off:off + 2])[0] & 0x3FFF
                    if not jumped:
                        end = off + 2
                    jumped, off = True, ptr
                    continue
                labels.append(data[off + 1:off + 1 + ln].decode("utf-8", "replace"))
                off += ln + 1
            return ".".join(labels), end
        for _ in range(qd):
            off = skip_name(off) + 4
        for _ in range(an):
            off = skip_name(off)
            rtype, _cls, _ttl, rdlen = struct.unpack(">HHIH", data[off:off + 10])
            off += 10
            if rtype == 5:
                name, _ = read_name(off)
                return name
            off += rdlen
    except Exception:
        return None
    return None


def classify_takeover(cname: str | None, body: str) -> dict | None:
    if not cname:
        return None
    for suffix, service, fingerprint in TAKEOVER_SERVICES:
        if cname.lower().endswith(suffix):
            claimed = not re.search(fingerprint, body or "")
            return {"service": service, "cname": cname,
                    "unclaimed_fingerprint": bool(re.search(fingerprint, body or "")),
                    "candidate": not claimed}
    return None


def fingerprint_legacy(headers: dict, body: str) -> list[dict]:
    hay = " ".join(f"{k}: {v}" for k, v in headers.items()) + "\n" + body[:20000]
    out = []
    for pattern, tech, _min, label in LEGACY_PATTERNS:
        m = re.search(pattern, hay)
        if m:
            out.append({"tech": tech, "version": m.group(1) if m.groups() else "",
                        "label": label})
    return out


def probe_base(base: str, timeout: float = 6.0) -> list[dict]:
    """Exposed-file + panel + directory-listing + legacy probes on one base URL."""
    findings = []
    root = http_request({"url": base + "/"}, timeout)
    legacy = fingerprint_legacy(root["headers"], root["body"])
    for item in legacy:
        findings.append({"type": "legacy-stack", "severity": "medium",
                         "url": base + "/", **item})
    for path, kind, pattern in EXPOSED_PATHS + PANEL_PATHS:
        resp = http_request({"url": base + path}, timeout)
        if resp["status"] == 200 and re.search(pattern, resp["body"]):
            findings.append({
                "type": kind, "severity": "high" if kind not in
                ("wordpress-admin",) else "medium",
                "url": base + path, "status": resp["status"],
                "proof_spec": {
                    "id": f"fossil-{kind}", "class": "info-disclosure",
                    "target": base,
                    "baseline": {"url": base + "/definitely-not-here-spyder"},
                    "attack": {"url": base + path},
                    "oracle": {"expect_fields": []}}})
    for path in ("/files/", "/uploads/", "/backup/", "/backups/", "/old/", "/archive/"):
        resp = http_request({"url": base + path}, timeout)
        if resp["status"] == 200 and re.search(r"(?i)Index of /|Directory listing",
                                               resp["body"]):
            findings.append({"type": "directory-listing", "severity": "medium",
                             "url": base + path, "status": resp["status"]})
    return findings


def hunt_domain(domain: str, wordlist: list[str] | None = None,
                timeout: float = 6.0, probe_hosts: bool = True) -> dict:
    ok, reason = scope_ok(f"https://{domain}")
    if not ok:
        return {"verdict": "REFUSED", "reason": f"LIVE-FIRE REFUSED — {domain}: {reason}",
                "findings": [], "hosts": []}
    words = wordlist or SUBDOMAIN_WORDLIST
    hosts, findings = [], []
    wildcard = resolve(f"spyder-nonexistent-{domain.split('.')[0]}.{domain}")
    for word in words:
        host = f"{word}.{domain}"
        ips = resolve(host)
        if not ips or (wildcard and ips == wildcard):
            continue
        cname = dns_cname(host)
        entry = {"host": host, "ips": ips, "cname": cname}
        hosts.append(entry)
        if word in ("dev", "staging", "stage", "test", "qa", "uat", "beta",
                    "old", "legacy", "backup", "internal", "admin", "panel"):
            findings.append({"type": "exposed-nonprod-host", "severity": "medium",
                             "host": host, "ips": ips})
        if probe_hosts:
            for scheme in ("https", "http"):
                base = f"{scheme}://{host}"
                resp = http_request({"url": base + "/"}, timeout)
                if resp["status"]:
                    take = classify_takeover(cname, resp["body"])
                    if take and take["candidate"]:
                        findings.append({"type": "takeover-candidate",
                                         "severity": "high", "host": host, **take})
                    findings.extend({**f, "host": host}
                                    for f in probe_base(base, timeout))
                    break
    return {"verdict": "FOSSILS" if findings else "CLEAN", "at": now_iso(),
            "engine": f"fossil_hunter/{VERSION}", "domain": domain,
            "hosts": hosts, "findings": findings}


def hunt_base(base: str, timeout: float = 6.0) -> dict:
    ok, reason = scope_ok(base)
    if not ok:
        return {"verdict": "REFUSED", "reason": f"LIVE-FIRE REFUSED — {base}: {reason}",
                "findings": []}
    findings = probe_base(base.rstrip("/"), timeout)
    return {"verdict": "FOSSILS" if findings else "CLEAN", "at": now_iso(),
            "engine": f"fossil_hunter/{VERSION}", "base": base,
            "findings": findings}


def main(a=None) -> int:
    if a is None or not hasattr(a, "fossil_cmd"):
        ap = argparse.ArgumentParser(prog="fossil_hunter", description=__doc__)
        sub = ap.add_subparsers(dest="fossil_cmd", required=True)
        p = sub.add_parser("hunt")
        p.add_argument("--domain", default="")
        p.add_argument("--base-url", default="")
        p.add_argument("--no-probe", action="store_true",
                       help="DNS enumeration only, no HTTP probing")
        p.add_argument("--out")
        p.add_argument("--json", action="store_true")
        a = ap.parse_args()
    if getattr(a, "base_url", ""):
        result = hunt_base(a.base_url)
    elif getattr(a, "domain", ""):
        result = hunt_domain(a.domain, probe_hosts=not getattr(a, "no_probe", False))
    else:
        print("fossil hunt needs --domain or --base-url", file=sys.stderr)
        return 2
    if getattr(a, "out", None):
        Path(a.out).write_text(json.dumps(result, indent=2, default=str))
    if getattr(a, "json", False):
        print(json.dumps(result, indent=2, default=str))
    else:
        print(f"{result['verdict']} findings={len(result.get('findings') or [])}")
        for f in result.get("findings") or []:
            print(f"  [{f.get('severity')}] {f.get('type')} {f.get('url') or f.get('host')}")
    return {"FOSSILS": 0, "CLEAN": 1}.get(result["verdict"], 2)


if __name__ == "__main__":
    sys.exit(main())
