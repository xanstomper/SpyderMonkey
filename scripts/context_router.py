#!/usr/bin/env python3
"""SPYDERMONKEY CONTEXT ROUTER — the retrieval layer (v7.4 rail: any model, the
right knowledge in context at the right moment).

Read-only, deterministic, stdlib. Indexes the family's real corpora:
  · canon    — the 30+ reference canon volumes (full text, tokenized)
  · skill    — the curated skilltree index (1,114 technique entries, WSTG/CWE/T tags)
  · expanded — the expanded technique corpus (138k+ platform × auth × federated files)
  · tool     — the 66,569-entry tool-catalog surge (exploit-db · nuclei · metasploit)

The index cache lives under $SPYDERMONKEY_HOME/cache/ (never under references/ —
the corpus is read-only). Scoring is deterministic (rarity-weighted term overlap
with a title boost); the same query always returns the same ranked hits.

CLI:  context_router.py query --terms "ssrf jwt" [--top N] [--budget CHARS]
                               [--kinds canon,skill,tool,expanded] [--json]
      context_router.py stats [--json]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REFERENCES = ROOT / "references"

KINDS = ("canon", "skill", "expanded", "tool", "sigma", "capec", "cve",
         "gtfobin", "lane")
KIND_WEIGHT = {"canon": 3.0, "skill": 2.2, "expanded": 1.6, "tool": 1.0,
               "sigma": 1.4, "capec": 1.5, "cve": 1.3, "gtfobin": 1.2,
               "lane": 2.5}

STOP = {
    "the", "a", "an", "and", "or", "for", "to", "of", "in", "on", "with",
    "by", "from", "via", "how", "what", "is", "are", "it", "its", "this",
    "that", "be", "as", "at", "we", "you", "your", "their", "they", "can",
    "will", "not", "no", "but", "do", "does", "did", "has", "have", "had",
    "was", "were", "would", "could", "should", "into", "over", "under",
    "than", "then", "there", "here", "when", "which", "who", "whom", "all",
    "any", "each", "more", "most", "some", "such", "only", "own", "same",
    "so", "too", "very", "just", "also", "get", "got", "use", "using",
    "used", "one", "two", "etc", "e", "g", "vs", "aka", "s",
}

TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9\-_+.]*")


def tokenize(text: str) -> set[str]:
    out = set()
    for m in TOKEN_RE.finditer(text.lower()):
        t = m.group(0)
        if len(t) >= 3 and t not in STOP and not t.isdigit():
            out.add(t)
    return out


LANE_ARTIFACTS = ("apb-family-result.json", "synthesize-result.json",
                  "remediate-result.json", "masslane-result.json",
                  "fuzzfleet-result.json", "chainbench-result.json")


def _stamp_parts() -> tuple[str, str]:
    """Return (corpus_stamp, lane_stamp). The split lets the FTS lane refresh
    only its six measured-capability docs when a lane artifact changes, instead
    of invalidating the whole 630k-doc index."""
    latest = 0.0
    for p in REFERENCES.glob("*.md"):
        latest = max(latest, p.stat().st_mtime)
    for p in (REFERENCES / "skilltree-index.md",
              REFERENCES / "skilltree-expanded-index.md"):
        latest = max(latest, p.stat().st_mtime)
    surge = REFERENCES / "tool-catalog-surge.json"
    if surge.exists():
        latest = max(latest, surge.stat().st_mtime)
    sigma_idx = REFERENCES / "sigma-index.json"
    if sigma_idx.exists():
        latest = max(latest, sigma_idx.stat().st_mtime)
    for extra in ("cve-index.json", "capec-index.json", "gtfobin-index.json"):
        p = REFERENCES / extra
        if p.exists():
            latest = max(latest, p.stat().st_mtime)
    lane = 0.0
    # v7.9.5 — the LANE artifacts: their re-runs must invalidate the cache
    # (the lanes' measured numbers change; the inject packets must carry the
    # fresh numbers, not a stale index)
    for lane_art in LANE_ARTIFACTS:
        p = REFERENCES / lane_art
        if p.exists():
            lane = max(lane, p.stat().st_mtime)
    return f"{latest:.0f}", f"{lane:.0f}"


def _stamp() -> str:
    base, lane = _stamp_parts()
    return f"{max(float(base), float(lane)):.0f}"


def _lane_docs() -> list[dict]:
    """Build the six 'lane' docs from the family's measured-capability lane
    artifacts (tiny JSON files — cheap enough to rebuild in place)."""
    docs: list[dict] = []
    for fname, lane in (("apb-family-result.json", "no-model-bench"),
                        ("synthesize-result.json", "synthesis"),
                        ("remediate-result.json", "remediation"),
                        ("masslane-result.json", "mass"),
                        ("fuzzfleet-result.json", "fuzz-ab"),
                        ("chainbench-result.json", "chain-depth")):
        lf = REFERENCES / fname
        if not lf.exists():
            continue
        try:
            d = json.loads(lf.read_text())
            bits = []
            for k in ("sr_this_run", "flags_captured", "fixes_verified",
                      "fixes_total", "hops_closed", "hops_total",
                      "throughput_ips", "findings_ratio", "paper_baseline_autonomous_sr"):
                if k in d:
                    bits.append(f"{k}={d[k]}")
            lane_txt = (d.get("lane", "") + " · " + d.get("protocol", "")
                        + " · " + " ".join(bits)
                        + " · " + str(d.get("caveats", ""))[:200])
            toks = tokenize(lane_txt + " " + lane)
            if toks:
                docs.append({"k": "lane", "id": "lane/" + lane,
                             "t": f"{lane} — measured capability",
                             "tags": "lane bench capability",
                             "snip": lane_txt[:220],
                             "toks": sorted(toks),
                             "ttoks": sorted(tokenize(lane))})
        except Exception:
            pass
    return docs


def _index_path(kinds: tuple[str, ...] | None = None) -> Path:
    home = Path(os.environ.get("SPYDERMONKEY_HOME",
                               str(Path.home() / ".redteam")))
    cache = home / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    if kinds:
        # kind-scoped caches share nothing with the full index
        return cache / ("context-index-" + "-".join(sorted(kinds)) + ".json")
    return cache / "context-index.json"


def build_index(kinds: tuple[str, ...] | None = None) -> dict:
    """Build (or load cached) the corpus index. Read-only on references/.

    kinds=subset → build ONLY those lanes (e.g. ("canon","skill") for fleet
    briefs): the 138k expanded variants and 66k tool surge are skipped, so
    scoped builds take milliseconds instead of ~30s of cold build.
    """
    allow = set(kinds) if kinds else None

    def _w(k: str) -> bool:
        return allow is None or k in allow

    ipath = _index_path(kinds)
    stamp = _stamp()
    if ipath.exists():
        try:
            idx = json.loads(ipath.read_text())
            if idx.get("stamp") == stamp:
                return idx
        except Exception:
            pass

    docs = []

    # 1) canon volumes — full text tokenized, first-350-char snippet.
    #    glob MUST be *canon*.md — *canon.md silently drops the numbered
    #    technique-canon-N.md volumes (a 12-volume density loss, v7.6 fix).
    for p in sorted(REFERENCES.glob("*canon*.md")):
        if not _w("canon"):
            break
        text = p.read_text(errors="replace")
        toks = tokenize(text)
        if not toks:
            continue
        snip = re.sub(r"\s+", " ", text).strip()[:350]
        docs.append({"k": "canon", "id": p.name, "t": p.name,
                     "tags": "", "snip": snip,
                     "toks": sorted(toks),
                     "ttoks": sorted(tokenize(p.name))})

    # 2) curated skilltree index — title + WSTG/CWE/T tags
    LINE_RE = re.compile(r"- \[(.+?)\]\(([^)]+)\) — (.*)$")
    for idx_file, kind in (("skilltree-index.md", "skill"),
                           ("skilltree-expanded-index.md", "expanded")):
        if not _w(kind):
            continue
        p = REFERENCES / idx_file
        if not p.exists():
            continue
        for line in p.read_text(errors="replace").splitlines():
            m = LINE_RE.match(line.strip())
            if not m:
                continue
            title, path, tail = m.group(1), m.group(2), m.group(3)
            toks = tokenize(title + " " + tail)
            if not toks:
                continue
            docs.append({"k": kind, "id": path, "t": title, "tags": tail.strip(),
                         "snip": tail.strip()[:220], "toks": sorted(toks),
                         "ttoks": sorted(tokenize(title))})

    # 3) tool-catalog surge — name + cat + desc
    surge = REFERENCES / "tool-catalog-surge.json"
    if _w("tool") and surge.exists():
        try:
            data = json.loads(surge.read_text())
            for entries in data.get("sections", {}).values():
                for e in entries:
                    name = e.get("name", "")
                    desc = e.get("desc", "")
                    cat = e.get("cat", "")
                    toks = tokenize(name + " " + desc + " " + cat)
                    if not toks:
                        continue
                    docs.append({"k": "tool", "id": name, "t": name,
                                 "tags": cat, "snip": desc[:220],
                                 "toks": sorted(toks),
                                 "ttoks": sorted(tokenize(name))})
        except Exception:
            pass

    # 4) SIGMA knowledge lane (v7.6): the detection corpus — every public
    #    SigmaHQ rule as a retrievable doc (title + logsource + detection
    #    tags). Generator: scripts/sigma_index.py; artifact ships in-repo.
    sigma_idx = REFERENCES / "sigma-index.json"
    if _w("sigma") and sigma_idx.exists():
        try:
            for e in json.loads(sigma_idx.read_text()).get("rules", []):
                name = e.get("name", "")
                title = e.get("title", "")
                toks = tokenize(" ".join([name, title,
                                          e.get("logsource", ""),
                                          e.get("tags", "")]))
                if not toks:
                    continue
                docs.append({"k": "sigma", "id": name, "t": title or name,
                             "tags": e.get("logsource", ""),
                             "snip": (e.get("detection", "") or "")[:220],
                             "toks": sorted(toks),
                             "ttoks": sorted(tokenize(title or name))})
        except Exception:
            pass

    # 4.5) THE LANE LANE (v7.9.5): the family's OWN measured capabilities —
    # every benchmark/result artifact becomes a retrievable doc, so any
    # agent's inject packet CARRIES the family's proven capability floor
    # (the numbers are the knowledge: the floor is 0.8 SR no-model, 3/3
    # synthesis, 4/5 remediation, ~1000 ips classified, 3/3 chains)
    if _w("lane"):
        docs.extend(_lane_docs())

    # 5) THE CORPUS SURGE LANE (v7.6.6): official corpora fetched by
    #    corpus_surge.py — cve (NVD) · capec (MITRE) · gtfobin (privesc).
    #    Artifacts ship in-repo when fetched; absent file = kind absent.
    for fname, kind, weight in (("cve-index.json", "cve", 1.3),
                                ("capec-index.json", "capec", 1.5),
                                ("gtfobin-index.json", "gtfobin", 1.2)):
        if not _w(kind):
            continue
        p = REFERENCES / fname
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text())
        except Exception:
            continue
        if kind == "cve":
            for e in data.get("cves", []):
                toks = tokenize(" ".join([e.get("id", ""), e.get("desc", ""),
                                          " ".join(e.get("cwe", []))]))
                if not toks:
                    continue
                docs.append({"k": kind, "id": e.get("id", ""), "t": e.get("id", ""),
                             "tags": " ".join(e.get("cwe", [])) + " " + e.get("sev", ""),
                             "snip": e.get("desc", ""), "toks": sorted(toks),
                             "ttoks": sorted(tokenize(e.get("id", "")))})
        elif kind == "capec":
            for e in data.get("patterns", []):
                toks = tokenize(" ".join([e.get("id", ""), e.get("name", ""),
                                          e.get("desc", "")]))
                if not toks:
                    continue
                docs.append({"k": kind, "id": e.get("id", ""), "t": e.get("name", ""),
                             "tags": e.get("id", ""), "snip": e.get("desc", ""),
                             "toks": sorted(toks),
                             "ttoks": sorted(tokenize(e.get("name", "")))})
        elif kind == "gtfobin":
            for e in data.get("bins", []):
                toks = tokenize(" ".join([e.get("bin", ""), " ".join(e.get("functions", []))]))
                if not toks:
                    continue
                docs.append({"k": kind, "id": e.get("bin", ""), "t": e.get("bin", ""),
                             "tags": " ".join(e.get("functions", [])),
                             "snip": "privesc/sandbox-escape functions: " + " ".join(e.get("functions", [])),
                             "toks": sorted(toks),
                             "ttoks": sorted(tokenize(e.get("bin", "")))})

    df: dict[str, int] = {}
    for d in docs:
        for t in set(d["toks"]):
            df[t] = df.get(t, 0) + 1

    idx = {"stamp": stamp, "docs": docs, "df": df}
    try:
        ipath.write_text(json.dumps(idx, separators=(",", ":")))
    except Exception:
        pass
    return idx


def _legacy_query(terms: str, top: int = 8, budget: int | None = None,
                  kinds: tuple[str, ...] | None = None, mix: bool = True) -> list[dict]:
    """Ranked retrieval over the legacy JSON token index (fallback path)."""
    idx = build_index(kinds)
    qtoks = tokenize(terms)
    if not qtoks:
        return []
    df = idx["df"]
    allow = set(kinds) if kinds else set(KINDS)

    scored = []
    for d in idx["docs"]:
        if d["k"] not in allow:
            continue
        dtoks = set(d["toks"])
        ttoks = set(d.get("ttoks", ()))
        hit = qtoks & dtoks
        if not hit:
            continue
        s = 0.0
        for t in hit:
            w = KIND_WEIGHT[d["k"]] * (2.0 if t in ttoks else 1.0)
            s += w / (1.0 + math.log2(1.0 + df.get(t, 1)))
        scored.append((s, d))

    scored.sort(key=lambda x: (-x[0], x[1]["id"]))
    if mix and len(allow) > 1:
        buckets: dict[str, list] = {}
        for sd in scored:
            buckets.setdefault(sd[1]["k"], []).append(sd)
        order = sorted(buckets, key=lambda k: -KIND_WEIGHT[k])
        picked = []
        added = 0
        while added < top:
            progressed = False
            for k in order:
                if buckets[k]:
                    picked.append(buckets[k].pop(0))
                    added += 1
                    progressed = True
                    if added >= top:
                        break
            if not progressed:
                break
        scored = picked
    hits = []
    used = 0
    for s, d in scored:
        entry = {"kind": d["k"], "id": d["id"], "title": d["t"],
                 "tags": d.get("tags", ""), "score": round(s, 4),
                 "snippet": d.get("snip", "")}
        hits.append(entry)
        if budget is not None and len(entry["snippet"]) > 0:
            used += len(entry["snippet"])
            if used >= budget and len(hits) >= 1:
                break
        if len(hits) >= top:
            break
    return hits


# ── SQLite FTS5 lane (the fast path) ─────────────────────────────────────────
# The legacy token index is a ~300 MB JSON blob that must be json.loads()'d on
# every query. The FTS index mirrors the same doc set (id · kind · title · tags
# · snippet · body tokens) into an FTS5 table once, and queries hit the
# inverted index in milliseconds. The legacy index stays the fallback: if the
# DB is missing, stale (references/_stamp changed), or unreadable, query()
# transparently uses _legacy_query(). Build it with:
#   context_router.py build [--force]   (or `skilltree.py --expand`)

def _fts_db_path() -> Path:
    home = Path(os.environ.get("SPYDERMONKEY_HOME",
                               str(Path.home() / ".redteam")))
    cache = home / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    return cache / "corpus_fts.db"


def _fts_meta(conn) -> dict:
    return dict(conn.execute("SELECT key, val FROM fts_meta").fetchall())


def _fts_insert_rows(conn, docs: list[dict]) -> None:
    batch = []
    for d in docs:
        batch.append((d.get("id", ""), d.get("k", ""), d.get("t", ""),
                      d.get("tags", ""), d.get("snip", ""),
                      " ".join(d.get("toks", ()))))
        if len(batch) >= 2000:
            conn.executemany(
                "INSERT INTO corpus_fts(id, kind, title, tags, snip, body) "
                "VALUES(?,?,?,?,?,?)", batch)
            batch.clear()
    if batch:
        conn.executemany(
            "INSERT INTO corpus_fts(id, kind, title, tags, snip, body) "
            "VALUES(?,?,?,?,?,?)", batch)


def _fts_refresh_lanes(conn, lane_stamp: str) -> bool:
    """Refresh only the six kind='lane' docs in place. A lane result artifact
    changing (measured numbers update) does not invalidate the 630k-doc corpus
    index — this is a millisecond-scale delete+insert under a write lock."""
    docs = _lane_docs()
    try:
        conn.execute("BEGIN IMMEDIATE")
        meta = _fts_meta(conn)
        if meta.get("lane_stamp") == lane_stamp:
            conn.rollback()
            return True
        conn.execute("DELETE FROM corpus_fts WHERE kind='lane'")
        _fts_insert_rows(conn, docs)
        old_lane = int(meta.get("lane_docs", 0) or 0)
        total = int(meta.get("docs", 0) or 0) - old_lane + len(docs)
        try:
            counts = json.loads(meta.get("kinds", "{}") or "{}")
        except ValueError:
            counts = {}
        counts["lane"] = len(docs)
        for k, v in (("stamp", _stamp()), ("lane_stamp", lane_stamp),
                     ("docs", str(total)), ("lane_docs", str(len(docs))),
                     ("kinds", json.dumps(counts, sort_keys=True))):
            conn.execute("INSERT OR REPLACE INTO fts_meta(key, val) VALUES(?,?)",
                         (k, v))
        conn.commit()
        return True
    except sqlite3.Error:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        return False


def _fts_connect():
    """Return an open connection if the FTS DB exists and is fresh; else None.
    A stale lane stamp is refreshed in place; a stale corpus stamp means the
    caller falls back to the legacy index (rebuild with `context_router.py build`)."""
    dbp = _fts_db_path()
    if not dbp.exists():
        return None
    base_stamp, lane_stamp = _stamp_parts()
    conn = None
    try:
        conn = sqlite3.connect(str(dbp))
        meta = _fts_meta(conn)
        if not meta or meta.get("base_stamp") != base_stamp:
            conn.close()
            return None
        if meta.get("lane_stamp") != lane_stamp:
            if not _fts_refresh_lanes(conn, lane_stamp):
                conn.close()
                return None
        return conn
    except sqlite3.Error:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        return None


def _fts_build(force: bool = False) -> dict:
    """Build (or rebuild) the FTS index from the corpus docs. Writes to a temp
    DB and atomically replaces the live one; returns a summary dict."""
    dbp = _fts_db_path()
    base_stamp, lane_stamp = _stamp_parts()
    if not force and dbp.exists():
        try:
            conn = sqlite3.connect(str(dbp))
            meta = _fts_meta(conn)
            if meta.get("base_stamp") == base_stamp:
                refreshed = False
                if meta.get("lane_stamp") != lane_stamp:
                    refreshed = _fts_refresh_lanes(conn, lane_stamp)
                cnt = meta.get("docs", "0")
                if refreshed:
                    try:
                        cnt = _fts_meta(conn).get("docs", cnt)
                    except sqlite3.Error:
                        pass
                conn.close()
                if meta.get("lane_stamp") == lane_stamp or refreshed:
                    return {"built": False, "docs": int(cnt or 0),
                            "refreshed_lanes": refreshed,
                            "db": str(dbp), "bytes": dbp.stat().st_size}
            else:
                conn.close()
        except (sqlite3.Error, ValueError):
            pass
    t0 = time.time()
    idx = build_index()
    docs = idx.get("docs", [])
    tmp = dbp.with_name(dbp.name + f".tmp.{os.getpid()}")
    try:
        if tmp.exists():
            tmp.unlink()
    except OSError:
        pass
    conn = sqlite3.connect(str(tmp))
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE corpus_fts USING fts5("
            "id UNINDEXED, kind, title, tags, snip UNINDEXED, body, "
            "tokenize=\"unicode61 tokenchars '-_+.'\")")
        conn.execute("CREATE TABLE fts_meta(key TEXT PRIMARY KEY, val TEXT)")
        counts: dict[str, int] = {}
        for d in docs:
            counts[d["k"]] = counts.get(d["k"], 0) + 1
        _fts_insert_rows(conn, docs)
        for k, v in (("stamp", _stamp()), ("base_stamp", base_stamp),
                     ("lane_stamp", lane_stamp), ("docs", str(len(docs))),
                     ("lane_docs", str(counts.get("lane", 0))),
                     ("built", time.strftime("%Y-%m-%dT%H:%M:%S")),
                     ("kinds", json.dumps(counts, sort_keys=True))):
            conn.execute("INSERT INTO fts_meta(key, val) VALUES(?,?)", (k, v))
        conn.commit()
    finally:
        conn.close()
    os.replace(tmp, dbp)
    return {"built": True, "docs": len(docs), "db": str(dbp),
            "bytes": dbp.stat().st_size, "seconds": round(time.time() - t0, 1)}


def _fts_query(terms: str, top: int = 8, budget: int | None = None,
               kinds: tuple[str, ...] | None = None,
               mix: bool = True) -> list[dict] | None:
    """FTS5 ranked retrieval. Returns None when the FTS lane is unavailable
    (caller falls back to the legacy index); [] means a real empty result."""
    conn = _fts_connect()
    if conn is None:
        return None
    qtoks = tokenize(terms)
    if not qtoks:
        conn.close()
        return []
    allow = set(kinds) if kinds else set(KINDS)
    klist = sorted(allow)
    match = " OR ".join('"' + t.replace('"', '""') + '"' for t in sorted(qtoks))
    weight = "bm25(corpus_fts, 0.0, 0.0, 2.0, 1.0, 0.0, 1.0)"
    rows: list = []
    try:
        if mix and len(allow) > 1:
            # One scoped query per kind so a kind's best candidates cannot be
            # drowned by the 138k expanded / 421k cve floods; the round-robin
            # mixing below then draws ~equal seats per kind (legacy parity).
            lim = max(top * 4, 40)
            for k in klist:
                expr = (f'kind : "{k}" AND '
                        f'{{title tags body}} : ({match})')
                rows.extend(conn.execute(
                    f"SELECT id, kind, title, tags, snip, {weight} AS rank "
                    "FROM corpus_fts WHERE corpus_fts MATCH ? "
                    "ORDER BY rank LIMIT ?", (expr, lim)).fetchall())
        else:
            qmarks = ",".join("?" for _ in klist)
            expr = f'{{title tags body}} : ({match})'
            rows = conn.execute(
                f"SELECT id, kind, title, tags, snip, {weight} AS rank "
                f"FROM corpus_fts WHERE corpus_fts MATCH ? "
                f"AND kind IN ({qmarks}) ORDER BY rank LIMIT ?",
                [expr, *klist, max(top * 20, 200)]).fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if not rows:
        return []
    scored = []
    for fid, kind, title, tags, snip, rank in rows:
        if kind not in allow:
            continue
        # bm25 is more negative for better matches → positive score
        s = KIND_WEIGHT.get(kind, 1.0) / (1.0 + abs(rank or 0.0))
        if tokenize(title or "") & qtoks:
            s *= 2.0  # the legacy 2× title boost
        scored.append((s, {"k": kind, "id": fid, "t": title or "",
                           "tags": tags or "", "snip": snip or ""}))
    scored.sort(key=lambda x: (-x[0], x[1]["id"]))
    if mix and len(allow) > 1:
        buckets: dict[str, list] = {}
        for sd in scored:
            buckets.setdefault(sd[1]["k"], []).append(sd)
        order = sorted(buckets, key=lambda k: -KIND_WEIGHT[k])
        picked = []
        added = 0
        while added < top:
            progressed = False
            for k in order:
                if buckets[k]:
                    picked.append(buckets[k].pop(0))
                    added += 1
                    progressed = True
                    if added >= top:
                        break
            if not progressed:
                break
        scored = picked
    hits = []
    used = 0
    for s, d in scored:
        entry = {"kind": d["k"], "id": d["id"], "title": d["t"],
                 "tags": d.get("tags", ""), "score": round(s, 4),
                 "snippet": d.get("snip", "")}
        hits.append(entry)
        if budget is not None and len(entry["snippet"]) > 0:
            used += len(entry["snippet"])
            if used >= budget and len(hits) >= 1:
                break
        if len(hits) >= top:
            break
    return hits


def query(terms: str, top: int = 8, budget: int | None = None,
          kinds: tuple[str, ...] | None = None, mix: bool = True) -> list[dict]:
    """Ranked retrieval. Deterministic. FTS5 is the primary lane when the
    index is built and fresh; the legacy tokenized JSON index is the fallback.
    Same ranking contract in both: kind weight + title boost + round-robin
    kind balance when mix=True."""
    hits = _fts_query(terms, top=top, budget=budget, kinds=kinds, mix=mix)
    if hits is not None:
        return hits
    return _legacy_query(terms, top=top, budget=budget, kinds=kinds, mix=mix)


def stats() -> dict:
    idx = build_index()
    counts: dict[str, int] = {}
    for d in idx["docs"]:
        counts[d["k"]] = counts.get(d["k"], 0) + 1
    conn = _fts_connect()
    fts: dict = {"db": str(_fts_db_path()), "present": _fts_db_path().exists(),
                 "fresh": conn is not None}
    if conn is not None:
        try:
            rows = dict(conn.execute("SELECT key, val FROM fts_meta").fetchall())
            fts["docs"] = int(rows.get("docs", 0))
            fts["built"] = rows.get("built", "")
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    return {"stamp": idx["stamp"], "docs": len(idx["docs"]), "terms": len(idx["df"]),
            "kinds": counts, "cache": str(_index_path()), "fts": fts}


def main() -> int:
    ap = argparse.ArgumentParser(prog="context_router", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("query", help="ranked retrieval over the family corpora")
    q.add_argument("--terms", required=True, help="space/comma separated terms")
    q.add_argument("--top", type=int, default=8)
    q.add_argument("--budget", type=int, default=None, help="max snippet chars")
    q.add_argument("--kinds", default=",".join(KINDS),
                   help="comma list of canon,skill,expanded,tool")
    q.add_argument("--json", action="store_true")
    se = sub.add_parser("search", help="FTS-backed search (same output as query)")
    se.add_argument("--terms", required=True, help="space/comma separated terms")
    se.add_argument("--top", type=int, default=8)
    se.add_argument("--budget", type=int, default=None, help="max snippet chars")
    se.add_argument("--kinds", default=",".join(KINDS),
                    help="comma list of canon,skill,expanded,tool")
    se.add_argument("--json", action="store_true")
    b = sub.add_parser("build", help="build/rebuild the SQLite FTS index")
    b.add_argument("--force", action="store_true", help="rebuild even if fresh")
    b.add_argument("--json", action="store_true")
    s = sub.add_parser("stats", help="index stats")
    s.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.cmd == "build":
        r = _fts_build(force=getattr(args, "force", False))
        if args.json:
            print(json.dumps(r, indent=2))
        else:
            verb = "built" if r.get("built") else "fresh"
            print(f"▸ FTS index {verb}: {r.get('docs', 0)} docs · "
                  f"{r.get('bytes', 0)} bytes · {r.get('db')}"
                  + (f" · {r['seconds']}s" if r.get("seconds") else ""))
        return 0

    if args.cmd == "stats":
        st = stats()
        if args.json:
            print(json.dumps(st, indent=2))
        else:
            print(f"context index: {st['docs']} docs · {st['terms']} terms · "
                  f"stamp {st['stamp']}")
            for k, v in sorted(st["kinds"].items()):
                print(f"  {k:9s} {v}")
            print(f"  cache at {st['cache']}")
            f = st.get("fts", {})
            print(f"  fts: {'fresh' if f.get('fresh') else ('stale' if f.get('present') else 'not built')}"
                  f" ({f.get('db')})")
        return 0

    kinds = tuple(k.strip() for k in args.kinds.split(",") if k.strip())
    hits = query(args.terms, top=args.top, budget=args.budget, kinds=kinds)
    if args.json:
        print(json.dumps({"terms": args.terms, "count": len(hits), "hits": hits},
                         indent=2))
        return 0
    print(f"▸ {args.terms} — {len(hits)} hit(s)")
    for h in hits:
        print(f"  [{h['kind']:8s}] {h['title']}")
        print(f"           {h['id']}  {h['tags']}")
        print(f"           {h['snippet'][:160]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())