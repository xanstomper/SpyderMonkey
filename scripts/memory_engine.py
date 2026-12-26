#!/usr/bin/env python3
"""
SPYDERMONKEY MNEMOSYNE — cross-campaign memory and learning engine.

Turns the family's 1000+ campaign files and 778 prior runs into actionable
intelligence: "targets with Django+DRF+API have 73% IDOR on /api/v2/*".

Design: stdlib-only, SQLite-backed, zero external deps. The engine:
  1. INDEXES every campaign's confirmed findings by class × target archetypes
  2. TRACKS technique decay — classes confirmed on date X, re-test probability
  3. PRESERVES negative results — "we checked SSRF via Gopher and found nothing"
  4. RANKS hypothesis cards by cross-campaign hit rate for the target class
  5. EXTRACTS target archetypes — mono-repo, microservices, serverless, etc.
  6. PROVIDES per-engagement "memory boost" — what the family already knows

Usage:
  memory_engine.py build    --builds the index from campaign files
  memory_engine.py query    --queries the index for a target profile
  memory_engine.py report   --generates a memory report for a campaign
  memory_engine.py decay    --shows technique decay by class
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

VERSION = "1.0.0"

# ── target archetype heuristics ────────────────────────────────────────────────
# Extracted from context.json patterns across campaigns. A target can match
# multiple archetypes simultaneously.

ARCHETYPE_SIGNATURES = [
    ("serverless", [
        r"/lambda/", r"/functions/", r"Serverless", r"cloud_function",
        r"Serverless-Service", r"aws-lambda", r"cloudflare-worker",
    ]),
    ("microservices", [
        r"/api/v\d+/", r"service-discovery", r"consul", r"eureka",
        r"istio", r"service-mesh", r"gRPC", r"grpc-",
    ]),
    ("graphql", [
        r"/graphql", r"/gql", r"__schema", r"graphql-config",
        r"apollo", r"hasura",
    ]),
    ("monolith", [
        r"/admin", r"/dashboard", r"/login",  # generic but combined with
                                                # absence of API-version patterns
    ]),
    ("ecommerce", [
        r"/cart", r"/checkout", r"/order", r"/payment", r"/billing",
        r"stripe", r"paypal", r"shopify",
    ]),
    ("saas", [
        r"/workspace", r"/tenant", r"/org", r"/project", r"/team",
    ]),
    ("iot-edge", [
        r"/api/telemetry", r"/api/device", r"mqtt", r"coap",
        r"lorawan", r"nbiot",
    ]),
    ("mobile-api", [
        r"/api/mobile", r"/api/app", r"app_id", r"device_id",
        r"push_token",
    ]),
    ("admin-panel", [
        r"/admin", r"/console", r"/manager", r"/cpanel",
    ]),
    ("ci-cd", [
        r"/pipeline", r"/jenkins", r"/gitlab", r"actions",
        r"workflows",
    ]),
    ("database-admin", [
        r"/phpmyadmin", r"/adminer", r"/pgadmin", r"/mongo-express",
    ]),
    ("cloud-storage", [
        r"/s3", r"/bucket", r"/share", r"/download", r"/upload",
        r"dropbox", r"box",
    ]),
    ("auth-service", [
        r"/oauth", r"/sso", r"/oidc", r"/auth", r"/login",
        r"/token", r"/refresh",
    ]),
]

# ── archetype detection ────────────────────────────────────────────────────────
def detect_archetypes(context: dict) -> list[str]:
    """Extract target archetypes from a campaign's context.json data."""
    archetypes = set()
    endpoints = context.get("endpoints", [])
    functions = context.get("functions", [])
    all_text = json.dumps(context).lower()
    for name, patterns in ARCHETYPE_SIGNATURES:
        if any(re.search(p, all_text, re.I) for p in patterns):
            archetypes.add(name)
    # If no patterns matched but there are many endpoints, mark as api-heavy
    if not archetypes and len(endpoints) > 10:
        archetypes.add("api-heavy")
    return sorted(archetypes)


# ── SQLite schema ─────────────────────────────────────────────────────────────
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS campaign_meta (
    campaign_hash TEXT PRIMARY KEY,
    target TEXT NOT NULL,
    url TEXT,
    domain TEXT,
    objective TEXT,
    created TEXT,
    updated TEXT,
    archetypes TEXT,  -- JSON array
    endpoint_count INTEGER DEFAULT 0,
    function_count INTEGER DEFAULT 0,
    role_count INTEGER DEFAULT 0,
    credential_count INTEGER DEFAULT 0,
    confirmed_count INTEGER DEFAULT 0,
    hypothesis_count INTEGER DEFAULT 0,
    version TEXT
);

CREATE TABLE IF NOT EXISTS finding (
    id TEXT PRIMARY KEY,
    campaign_hash TEXT NOT NULL,
    title TEXT NOT NULL,
    cls TEXT NOT NULL,
    asset TEXT,
    evidence_type TEXT DEFAULT 'baseline|attack|diff',  -- the 3-gate
    status TEXT,  -- CONFIRMED, CLEARED, HYPOTHESIS
    confidence REAL,
    created TEXT,
    cvss TEXT,
    FOREIGN KEY (campaign_hash) REFERENCES campaign_meta(campaign_hash)
);

CREATE TABLE IF NOT EXISTS class_stats (
    class TEXT PRIMARY KEY,
    total_runs INTEGER DEFAULT 0,
    total_hits INTEGER DEFAULT 0,
    campaigns INTEGER DEFAULT 0,
    first_seen TEXT,
    last_seen TEXT,
    decay_weight REAL DEFAULT 1.0,
    -- cross-class: how often is this class found alongside others
    co_occurrence TEXT  -- JSON: {other_class: count}
);

CREATE TABLE IF NOT EXISTS archetype_stats (
    archetype TEXT PRIMARY KEY,
    target_count INTEGER DEFAULT 0,
    class_hit_rates TEXT  -- JSON: {"IDOR": 0.73, "SSRF": 0.45, ...}
);

CREATE TABLE IF NOT EXISTS negative_result (
    id TEXT PRIMARY KEY,
    campaign_hash TEXT NOT NULL,
    cls TEXT NOT NULL,
    method TEXT,  -- e.g. "Gopher SSRF", "JWT alg:none"
    asset TEXT,
    reason TEXT,
    created TEXT,
    FOREIGN KEY (campaign_hash) REFERENCES campaign_meta(campaign_hash)
);

CREATE INDEX IF NOT EXISTS idx_finding_class ON finding(cls);
CREATE INDEX IF NOT EXISTS idx_finding_status ON finding(status);
CREATE INDEX IF NOT EXISTS idx_finding_campaign ON finding(campaign_hash);
CREATE INDEX IF NOT EXISTS idx_neg_class ON negative_result(cls);
"""


def _db_path(home: Path) -> Path:
    return home / "mnemosyne" / "memory.db"


def _init_db(db: Path) -> sqlite3.Connection:
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA_SQL)
    return conn


# ── campaign indexing ──────────────────────────────────────────────────────────
def _load_json(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return default


def _load_event_rows(path: Path) -> list[dict]:
    """events.jsonl is newline-delimited JSON — parse line by line."""
    if not path.exists():
        return []
    out = []
    try:
        for line in path.read_text(errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                out.append(row)
    except OSError:
        return []
    return out


def _load_ledger(home: Path, target: str) -> list[dict]:
    camp = home / "campaigns" / target
    ledger_json = camp / "ledger.json"
    ledger_jsonl = camp / "ledger.jsonl"
    # Try ledger.json first (structured), then ledger.jsonl (one per line)
    data = _load_json(ledger_json, None)
    if data is not None and isinstance(data, list):
        return data
    # Try JSONL format
    if ledger_jsonl.exists():
        try:
            lines = ledger_jsonl.read_text().strip().split("\n")
            results = []
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    results.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            return results
        except OSError:
            pass
    return []


def _load_context(home: Path, target: str) -> dict:
    camp = home / "campaigns" / target
    ctx = camp / "context.json"
    return _load_json(ctx, {"endpoints": [], "roles": [], "credentials": [], "functions": []})


def _campaign_hash(home: Path, target: str) -> str:
    camp = home / "campaigns" / target
    mtime = camp.joinpath("manifest.json").stat().st_mtime if camp.joinpath("manifest.json").exists() else 0
    return hashlib.sha256(f"{target}:{mtime}".encode()).hexdigest()[:16]


def index_campaigns(home: Path, dry_run: bool = False) -> dict:
    """Build/update the memory index from campaign files under the redteam home."""
    db_path = _db_path(home)
    conn = _init_db(db_path)
    campaigns_dir = home / "campaigns"
    if not campaigns_dir.exists():
        return {"indexed": 0, "message": "no campaigns directory"}

    campaigns = sorted(d.name for d in campaigns_dir.iterdir() if d.is_dir())
    indexed = 0
    findings_inserted = 0
    negatives_inserted = 0

    for target in campaigns:
        camp = campaigns_dir / target
        manifest = _load_json(camp / "manifest.json", {})
        if not manifest:
            continue
        ctx = _load_context(home, target)
        ledger = _load_ledger(home, target)
        events = _load_event_rows(camp / "events.jsonl")
        archetypes = detect_archetypes(ctx)

        ch = _campaign_hash(home, target)
        created = manifest.get("created", _now())
        confirmed = [f for f in ledger if f.get("status") == "CONFIRMED"]
        hypotheses = [f for f in ledger if f.get("status") == "HYPOTHESIS"]

        if not dry_run:
            conn.execute("""
                INSERT OR REPLACE INTO campaign_meta
                (campaign_hash, target, url, domain, objective, created, updated,
                 archetypes, endpoint_count, function_count, role_count,
                 credential_count, confirmed_count, hypothesis_count, version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                ch, target,
                manifest.get("url", ""),
                manifest.get("domain", ""),
                manifest.get("objective", ""),
                created,
                manifest.get("updated", _now()),
                json.dumps(archetypes),
                len(ctx.get("endpoints", [])),
                len(ctx.get("functions", [])),
                len(ctx.get("roles", [])),
                len(ctx.get("credentials", [])),
                len(confirmed),
                len(hypotheses),
                manifest.get("version", "unknown"),
            ))

            for f in confirmed:
                fid = hashlib.sha256(
                    f"{target}:{f.get('id', '')}:{f.get('title', '')}".encode()
                ).hexdigest()[:16]
                evidence_val = f.get("evidence", "")
                if isinstance(evidence_val, list):
                    evidence_val = "|".join(str(e) for e in evidence_val)
                elif evidence_val:
                    evidence_val = evidence_val.split("|")[0]
                else:
                    evidence_val = "unknown"
                conn.execute("""
                    INSERT OR REPLACE INTO finding
                    (id, campaign_hash, title, cls, asset, evidence_type,
                     status, confidence, created, cvss)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    fid, ch,
                    f.get("title", ""),
                    f.get("cls", "").upper(),
                    f.get("asset", ""),
                    evidence_val,
                    "CONFIRMED",
                    f.get("confidence", 0.9),
                    f.get("created", created),
                    f.get("cvss", ""),
                ))
                findings_inserted += 1

            # Collect negative results from events and ledger
            for evt in (events or []):
                kind = str(evt.get("kind", "")).lower()
                if "cleared" not in kind and "negative" not in kind \
                        and "disproven" not in kind:
                    continue
                nid = hashlib.sha256(
                    f"{target}:{evt.get('at', '')}:{evt.get('detail', '')}".encode()
                ).hexdigest()[:16]
                conn.execute("""
                    INSERT OR REPLACE INTO negative_result
                    (id, campaign_hash, cls, method, asset, reason, created)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (
                    nid, ch,
                    str(evt.get("cls") or "").upper(),
                    evt.get("method", ""),
                    evt.get("asset", ""),
                    evt.get("detail", "") or evt.get("reason", ""),
                    evt.get("at", _now()),
                ))
                negatives_inserted += 1

            # Also index cleared / false-positive findings as negative results
            for f in ledger:
                if f.get("status") in ("CLEARED", "FALSE_POSITIVE", "DISPROVEN"):
                    nid = hashlib.sha256(
                        f"{target}:{f.get('id', '')}:{f.get('title', '')}:{f.get('status')}".encode()
                    ).hexdigest()[:16]
                    conn.execute("""
                        INSERT OR IGNORE INTO negative_result
                        (id, campaign_hash, cls, method, asset, reason, created)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (
                        nid, ch,
                        f.get("cls", "").upper(),
                        f.get("status", "").lower(),
                        f.get("asset", ""),
                        f.get("title", ""),
                        f.get("created", created),
                    ))
                    negatives_inserted += 1

        indexed += 1

    # ── recompute class_stats from indexed findings ────────────────────────────
    if not dry_run:
        # Reset and recompute
        conn.execute("DELETE FROM class_stats")
        # Co-occurrence: pairs of classes found in the same campaign
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS campaign_classes AS "
                     "SELECT campaign_hash, cls FROM finding WHERE status='CONFIRMED' GROUP BY 1,2")

        # Per-class stats
        conn.execute("""
            INSERT INTO class_stats (class, total_runs, total_hits, campaigns,
                                     first_seen, last_seen, decay_weight)
            SELECT
                f.cls,
                COUNT(DISTINCT f.campaign_hash) as total_runs,
                COUNT(*) as total_hits,
                COUNT(DISTINCT f.campaign_hash) as campaigns,
                MIN(f.created),
                MAX(f.created),
                1.0 as decay_weight
            FROM campaign_meta cm
            JOIN finding f ON f.campaign_hash = cm.campaign_hash
            WHERE f.status = 'CONFIRMED'
            GROUP BY f.cls
        """)

        # Incorporate priors from ~/.redteam/memory/spydermonkey-priors.json
        priors_path = home / "memory" / "spydermonkey-priors.json"
        if priors_path.exists():
            priors = _load_json(priors_path, {})
            for cls_name, data in priors.items():
                cls_upper = cls_name.upper()
                runs = data.get("runs", 0)
                hits = data.get("hits", 0)
                conn.execute("""
                    INSERT OR IGNORE INTO class_stats (class, total_runs, total_hits)
                    VALUES (?, ?, ?)
                """, (cls_upper, runs, hits))
                # Update last_seen if prior has it
                if data.get("last"):
                    conn.execute("""
                        UPDATE class_stats SET last_seen = ? WHERE class = ? AND (last_seen IS NULL OR last_seen < ?)
                    """, (data["last"], cls_upper, data["last"]))

        # Update decay weights: classes with recent activity decay slower
        conn.execute("""
            UPDATE class_stats SET decay_weight = 1.0
            WHERE class IN (
                SELECT class FROM class_stats
                WHERE last_seen > datetime('now', '-90 days')
            )
        """)
        conn.execute("""
            UPDATE class_stats SET decay_weight = 0.7
            WHERE class IN (
                SELECT class FROM class_stats
                WHERE last_seen > datetime('now', '-365 days')
                AND last_seen <= datetime('now', '-90 days')
            )
        """)
        conn.execute("""
            UPDATE class_stats SET decay_weight = 0.4
            WHERE class IN (
                SELECT class FROM class_stats
                WHERE last_seen <= datetime('now', '-365 days')
            )
        """)

        # Co-occurrence matrix (top pairs)
        conn.execute("""
            INSERT OR IGNORE INTO class_stats (class)
            SELECT DISTINCT cls FROM finding WHERE status='CONFIRMED'
        """)
        conn.execute("""
            CREATE TEMP TABLE coocc AS
            SELECT f1.cls as cls1, f2.cls as cls2, COUNT(*) as cnt
            FROM finding f1
            JOIN finding f2 ON f1.campaign_hash = f2.campaign_hash
                AND f1.cls < f2.cls AND f1.status='CONFIRMED' AND f2.status='CONFIRMED'
            GROUP BY f1.cls, f2.cls
            HAVING cnt >= 2
        """)
        # Aggregate co-occurrence as JSON for each class
        for row in conn.execute("SELECT cls1, cls2, cnt FROM coocc ORDER BY cnt DESC LIMIT 500"):
            cls1, cls2, cnt = row
            conn.execute("""
                UPDATE class_stats SET co_occurrence = COALESCE(co_occurrence, '{}')
                WHERE class = ?
            """, (cls1,))
            # We'll fix co-occurrence properly with a trigger below
            # For now, just store top pairs in a separate table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cooccurrence (
                cls1 TEXT NOT NULL, cls2 TEXT NOT NULL, cnt INTEGER DEFAULT 1,
                PRIMARY KEY (cls1, cls2)
            )
        """)
        conn.execute("DELETE FROM cooccurrence")
        conn.execute("""
            INSERT INTO cooccurrence (cls1, cls2, cnt)
            SELECT cls1, cls2, cnt FROM coocc
        """)

        # Archetype stats
        conn.execute("DELETE FROM archetype_stats")
        arch_classes = conn.execute("""
            SELECT cm.archetypes, f.cls
            FROM campaign_meta cm
            JOIN finding f ON f.campaign_hash = cm.campaign_hash
            WHERE f.status = 'CONFIRMED' AND cm.archetypes IS NOT NULL
        """).fetchall()
        arch_hit_map: dict[str, dict[str, int]] = {}
        for archs_json, cls in arch_classes:
            for arch in json.loads(archs_json or "[]"):
                arch_hit_map.setdefault(arch, {})
                arch_hit_map[arch][cls] = arch_hit_map[arch].get(cls, 0) + 1
        for arch, hits in arch_hit_map.items():
            total = sum(hits.values())
            rates = {k: round(v / max(total, 1), 3) for k, v in hits.items()}
            target_count = len(set(
                cid for (cid,) in conn.execute(
                    "SELECT campaign_hash FROM campaign_meta WHERE archetypes LIKE ?",
                    (f'%"{arch}"%',)
                ).fetchall()
            ))
            conn.execute("""
                INSERT OR REPLACE INTO archetype_stats (archetype, target_count, class_hit_rates)
                VALUES (?, ?, ?)
            """, (arch, target_count, json.dumps(rates)))

    conn.commit()
    conn.close()
    return {
        "indexed": indexed,
        "findings_inserted": findings_inserted,
        "negatives_inserted": negatives_inserted,
    }


def _archetype_rates(conn, archetypes: list[str]) -> dict[str, float]:
    """Merge per-archetype class hit rates (max over matching archetypes)."""
    rates: dict[str, float] = {}
    for arch in archetypes or ():
        row = conn.execute(
            "SELECT class_hit_rates FROM archetype_stats WHERE archetype = ?",
            (arch,)).fetchone()
        if not row:
            continue
        try:
            data = json.loads(row[0] or "{}")
        except (TypeError, ValueError):
            continue
        for cls, val in (data or {}).items():
            try:
                cls_u = str(cls).upper()
                rates[cls_u] = max(rates.get(cls_u, 0.0), float(val))
            except (TypeError, ValueError):
                continue
    return rates


def _recent_negatives(conn, archetypes: list[str], limit: int = 20) -> list[dict]:
    """Recent cleared/disproven probes, matching-archetype rows first."""
    rows = conn.execute("""
        SELECT nr.cls, nr.method, nr.asset, nr.reason, nr.created,
               cm.target, cm.archetypes
        FROM negative_result nr
        JOIN campaign_meta cm ON cm.campaign_hash = nr.campaign_hash
        ORDER BY nr.created DESC LIMIT 200
    """).fetchall()
    matched, other = [], []
    markers = [f'"{a}"' for a in (archetypes or ())]
    for r in rows:
        d = dict(r)
        archs = d.pop("archetypes", "") or ""
        d["archetype_match"] = any(m in archs for m in markers)
        (matched if d["archetype_match"] else other).append(d)
    return (matched + other)[:limit]


def query_memory(home: Path, archetypes: list[str],
                 classes: list[str] | None = None,
                 min_confidence: float = 0.0) -> dict:
    """Query the memory index for actionable intelligence."""
    db_path = _db_path(home)
    if not db_path.exists():
        return {"error": "memory index not found. Run 'build' first."}
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    result: dict = {
        "archetypes": archetypes,
        "top_classes_by_hit_rate": [],
        "co_occurrence": [],
        "negative_results": [],
        "memory_boost": [],
    }

    # Top classes by hit rate across matching archetypes
    if archetypes:
        rows = conn.execute(f"""
            SELECT cm.target, cm.archetypes, f.cls, f.title, f.confidence, f.created
            FROM campaign_meta cm
            JOIN finding f ON f.campaign_hash = cm.campaign_hash
            WHERE f.status = 'CONFIRMED'
            AND ({' OR '.join([f'cm.archetypes LIKE ?' for _ in archetypes])})
            ORDER BY f.confidence DESC
        """, [f'%"{a}"%' for a in archetypes]).fetchall()
        result["top_classes_by_hit_rate"] = [dict(r) for r in rows[:50]]

    # Co-occurrence matrix
    cooc = conn.execute("""
        SELECT cls1, cls2, cnt FROM cooccurrence
        ORDER BY cnt DESC LIMIT 30
    """).fetchall()
    result["co_occurrence"] = [dict(r) for r in cooc]

    # Negative results: requested classes, or the archetype's recent negatives
    if classes:
        negs = conn.execute("""
            SELECT nr.cls, nr.method, nr.asset, nr.reason, nr.created, cm.target
            FROM negative_result nr
            JOIN campaign_meta cm ON cm.campaign_hash = nr.campaign_hash
            WHERE nr.cls IN ({})
            ORDER BY nr.created DESC
        """.format(",".join("?" for _ in classes)), classes).fetchall()
        result["negative_results"] = [dict(r) for r in negs[:20]]
    else:
        result["negative_results"] = _recent_negatives(conn, archetypes, 20)

    # Memory boost: classes NOT yet tested in this engagement that have high
    # historical hit rates for matching archetypes (archetype rate amplifies).
    tested = {str(c).upper() for c in (classes or [])}
    arch_rates = _archetype_rates(conn, archetypes)
    all_classes = conn.execute("""
        SELECT class, total_hits, campaigns, decay_weight FROM class_stats
        ORDER BY total_hits DESC
    """).fetchall()
    boost = []
    for row in all_classes:
        cls = str(row["class"] or "").upper()
        if cls in tested:
            continue
        ar = arch_rates.get(cls, 0.0)
        score = float(row["total_hits"] or 0) * float(row["decay_weight"] or 0) * (1.0 + ar)
        boost.append({
            "class": cls,
            "historical_hits": row["total_hits"],
            "campaigns": row["campaigns"],
            "decay_weight": row["decay_weight"],
            "archetype_rate": round(ar, 3),
            "score": round(score, 2),
        })
    result["memory_boost"] = sorted(boost, key=lambda x: (-x["score"], x["class"]))[:20]

    conn.close()
    return result


def target_memory(home: Path, context: dict | None = None,
                  tested_classes: list[str] | None = None,
                  confirmed_classes: list[str] | None = None,
                  limit: int = 25) -> dict:
    """PURE auto-boost profile for one target/engagement.

    Detects target archetypes from context.json, combines them with the
    cross-campaign class stats (decay-weighted + archetype-amplified), and
    returns the recent negative-result priors (same asset+class demotion).
    v8.3 Phase 3: given `confirmed_classes` from the live engagement, the
    co-occurrence matrix (A found → B follows N times) produces
    `cooccurrence_boost` — next-class hints grounded in campaign history.
    Read-only and fails open: no index DB or any SQLite error returns an empty
    profile so planning/ranking never breaks because memory is absent."""
    archetypes = detect_archetypes(context or {})
    empty = {"archetypes": archetypes, "memory_boost": [],
             "cooccurrence_boost": [], "negative_results": [],
             "co_occurrence": []}
    db_path = _db_path(home)
    if not db_path.exists():
        return empty
    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        arch_rates = _archetype_rates(conn, archetypes)
        tested = {str(c).upper() for c in (tested_classes or [])}
        confirmed = {str(c).upper() for c in (confirmed_classes or [])}
        rows = conn.execute("""
            SELECT class, total_hits, campaigns, decay_weight
            FROM class_stats ORDER BY total_hits DESC
        """).fetchall()
        boost = []
        for row in rows:
            cls = str(row["class"] or "").upper()
            if not cls or cls in tested:
                continue
            ar = arch_rates.get(cls, 0.0)
            score = (float(row["total_hits"] or 0)
                     * float(row["decay_weight"] or 0) * (1.0 + ar))
            if score <= 0:
                continue
            boost.append({
                "class": cls,
                "historical_hits": row["total_hits"],
                "campaigns": row["campaigns"],
                "decay_weight": row["decay_weight"],
                "archetype_rate": round(ar, 3),
                "score": round(score, 2),
            })
        boost.sort(key=lambda x: (-x["score"], x["class"]))
        cooc = conn.execute("""
            SELECT cls1, cls2, cnt FROM cooccurrence
            ORDER BY cnt DESC LIMIT 12
        """).fetchall()
        co_boost = []
        if confirmed:
            pairs = conn.execute("""
                SELECT cls1, cls2, cnt FROM cooccurrence
                ORDER BY cnt DESC
            """).fetchall()
            agg: dict[str, dict] = {}
            for row in pairs:
                a = str(row["cls1"] or "").upper()
                b = str(row["cls2"] or "").upper()
                try:
                    cnt = int(row["cnt"] or 0)
                except (TypeError, ValueError):
                    continue
                if not a or not b or a == b or cnt <= 0:
                    continue
                hint, via = None, None
                if a in confirmed and b not in confirmed and b not in tested:
                    hint, via = b, a
                elif b in confirmed and a not in confirmed and a not in tested:
                    hint, via = a, b
                if not hint:
                    continue
                rec = agg.setdefault(hint, {"class": hint, "count": 0,
                                            "via": []})
                rec["count"] += cnt
                if via not in rec["via"]:
                    rec["via"].append(via)
            co_boost = sorted(agg.values(),
                              key=lambda x: (-x["count"], x["class"]))[:limit]
        result = dict(empty)
        result["memory_boost"] = boost[:limit]
        result["cooccurrence_boost"] = co_boost
        result["negative_results"] = _recent_negatives(conn, archetypes, 30)
        result["co_occurrence"] = [dict(r) for r in cooc]
        conn.close()
        return result
    except sqlite3.Error:
        return empty


def decay_report(home: Path) -> dict:
    """Report technique decay — classes that have gone cold and may need
    re-testing with updated techniques."""
    db_path = _db_path(home)
    if not db_path.exists():
        return {"error": "index not found"}
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row

    rows = conn.execute("""
        SELECT class, total_hits, campaigns, first_seen, last_seen, decay_weight
        FROM class_stats ORDER BY decay_weight ASC
    """).fetchall()

    return {
        "technique_decay": [dict(r) for r in rows],
        "cold_classes": [dict(r) for r in rows if r["decay_weight"] <= 0.5],
        "recently_active": [dict(r) for r in rows
                           if r["last_seen"]
                           and datetime.fromisoformat(
                               str(r["last_seen"]).replace("Z", "+00:00")).astimezone(timezone.utc)
                           > datetime.now(timezone.utc) - __import__("datetime").timedelta(days=90)],
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── CLI ────────────────────────────────────────────────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser(description="MNEMOSYNE — cross-campaign memory engine")
    sub = ap.add_subparsers(dest="action", required=True)

    build = sub.add_parser("build", help="index all campaigns into memory DB")
    build.add_argument("--dry-run", action="store_true")

    query = sub.add_parser("query", help="query memory for target profile")
    query.add_argument("--archetypes", required=True,
                       help="comma-separated target archetypes (serverless,microservices,graphql)")
    query.add_argument("--classes", help="comma-separated classes to filter")
    query.add_argument("--min-confidence", type=float, default=0.0)

    report = sub.add_parser("report", help="per-engagement memory boost report")
    report.add_argument("--target", required=True)

    decay = sub.add_parser("decay", help="technique decay report")

    for p in (build, query, report, decay):
        p.add_argument("--home", help="$SPYDERMONKEY_HOME or ~/.redteam")

    args = ap.parse_args()
    home = Path(args.home) if args.home else Path.home() / ".redteam"

    if args.action == "build":
        r = index_campaigns(home, dry_run=args.dry_run)
        print(json.dumps(r, indent=2))
        return 0
    if args.action == "query":
        archetypes = [a.strip() for a in args.archetypes.split(",") if a.strip()]
        classes = [c.strip() for c in args.classes.split(",") if c.strip()] if args.classes else None
        r = query_memory(home, archetypes, classes, args.min_confidence)
        print(json.dumps(r, indent=2))
        return 0
    if args.action == "report":
        ctx = _load_context(home, args.target)
        archetypes = detect_archetypes(ctx)
        r = query_memory(home, archetypes)
        print(json.dumps(r, indent=2))
        return 0
    if args.action == "decay":
        r = decay_report(home)
        print(json.dumps(r, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
