#!/usr/bin/env python3
"""
SPYDERMONKEY Corpus Index — BM25 semantic search over the 139k skill files.

Replaces the blind concat-inject approach with targeted retrieval: only the
top-5 most relevant skill files are read into the context packet.

Usage:
  python3 corpus_index.py build [--home ~/.redteam] [--corpora dir1 dir2 ...]
  python3 corpus_index.py query --goal "find SSRF bypasses in casino games" [--top 5]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path


# Tokenizer — consistent across index build and query
def tokenize(text: str) -> list[str]:
    """Lowercase, strip punctuation, split on whitespace."""
    text = text.lower()
    text = re.sub(r'[^\w\s]', ' ', text)
    return [t for t in text.split() if len(t) > 1]


def tf(tokens: list[str], term: str) -> float:
    """Term frequency with sub-linear scaling."""
    count = tokens.count(term)
    if count == 0:
        return 0.0
    return 1 + math.log(count)


def idf(doc_count: int, df: int) -> float:
    """Inverse document frequency with smoothing."""
    if df == 0:
        return 0.0
    return math.log(1 + (doc_count / (df + 0.5)))


def bm25_score(query_terms: list[str], doc_terms: list[str], doc_len: int,
               avg_doc_len: float, k1: float = 1.5, b: float = 0.75) -> float:
    """BM25 scoring function (simplified for stdlib)."""
    if not query_terms:
        return 0.0
    score = 0.0
    for q in set(query_terms):
        tf_val = tf(doc_terms, q)
        score += idf(len(doc_terms), sum(1 for d in [doc_terms] for _ in [1 if q in _ else 0])) * tf_val * (k1 + 1) / (
            tf_val + k1 * (1 - b + b * doc_len / avg_doc_len)
        )
    return score


def extract_abstract(content: str, max_chars: int = 2000) -> tuple[str, str]:
    """Extract title and abstract from a Markdown file."""
    title = ""
    abstract = content[:max_chars]
    
    # Extract first H1
    h1 = re.search(r'^#\s+(.+)$', content, re.MULTILINE)
    if h1:
        title = h1.group(1).strip()
    
    # If no H1, take first line
    if not title:
        first_line = content.split('\n')[0].strip()
        if first_line:
            title = first_line[:100]
    
    return title, abstract


class CorpusIndex:
    """BM25 index over Markdown skill files."""
    
    def __init__(self, index_path: Path):
        self.index_path = index_path
        self.documents: dict[str, dict] = {}  # doc_id → {title, abstract, content, tokens}
        self.term_index: dict[str, set] = {}  # term → set of doc_ids
        self.doc_lengths: dict[str, int] = {}
        self.total_docs = 0
        self.avg_doc_len = 0.0
    
    def build(self, paths: list[str], corpus_dirs: list[str] | None = None):
        """Index all Markdown files from the given paths."""
        all_files = []
        
        # Resolve corpus directories
        if corpus_dirs:
            for d in corpus_dirs:
                dp = Path(d)
                if dp.exists():
                    for md in dp.rglob("*.md"):
                        all_files.append(str(md))
        
        # Always include the spydermonkey skills
        sm_ref = Path.home() / ".redteam"
        for extra_dir in [
            sm_ref / "references",
            Path.home() / ".hermes/skills",
            Path.home() / ".gemini/config/skills",
            Path.home() / ".claude/skills",
        ]:
            if extra_dir.exists():
                for md in extra_dir.rglob("*.md"):
                    all_files.append(str(md))
        
        print(f"Found {len(all_files)} Markdown files to index.")
        
        for fpath in all_files:
            try:
                content = Path(fpath).read_text(errors='replace')
                title, abstract = extract_abstract(content)
                tokens = tokenize(abstract)
                if not tokens:
                    continue
                
                doc_id = fpath
                self.documents[doc_id] = {
                    "title": title or fpath,
                    "path": fpath,
                    "abstract": abstract,
                    "tokens": tokens,
                    "content": content[:5000],  # limit stored content
                }
                self.doc_lengths[doc_id] = len(tokens)
                
                # Build term index
                for token in set(tokens):
                    if token not in self.term_index:
                        self.term_index[token] = set()
                    self.term_index[token].add(doc_id)
            except (OSError, UnicodeDecodeError):
                pass
        
        self.total_docs = len(self.documents)
        self.avg_doc_len = (sum(self.doc_lengths.values()) / max(self.total_docs, 1))
        
        # Persist index
        index_data = {
            "total_docs": self.total_docs,
            "avg_doc_len": round(self.avg_doc_len, 2),
            "documents": {k: {"title": v["title"], "path": v["path"]} for k, v in self.documents.items()},
            "term_index_size": len(self.term_index),
        }
        
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.index_path, 'w') as f:
            json.dump(index_data, f)
        
        # Also store full content for retrieval (separate file for size)
        content_path = self.index_path.with_suffix('.content.json')
        with open(content_path, 'w') as f:
            json.dump({
                k: {"title": v["title"], "abstract": v["abstract"][:2000]}
                for k, v in self.documents.items()
            }, f)
        
        print(f"Indexed {self.total_docs} documents ({len(self.term_index)} unique terms).")
        return self.total_docs
    
    def query(self, goal: str, top: int = 5) -> list[dict]:
        """Search for the top-N most relevant documents."""
        if not self.documents:
            # Reload from disk
            if self.index_path.exists():
                index_data = json.loads(self.index_path.read_text())
                # Rebuild from stored data
                content_path = self.index_path.with_suffix('.content.json')
                if content_path.exists():
                    stored = json.loads(content_path.read_text())
                    for doc_id, meta in stored.items():
                        self.documents[doc_id] = {
                            "title": meta["title"],
                            "path": meta["path"],
                            "abstract": meta["abstract"],
                            "tokens": tokenize(meta["abstract"]),
                            "content": meta["abstract"],
                        }
                        self.doc_lengths[doc_id] = len(self.documents[doc_id]["tokens"])
                    self.total_docs = len(self.documents)
                    self.avg_doc_len = (sum(self.doc_lengths.values()) / max(self.total_docs, 1))
        
        query_terms = tokenize(goal)
        if not query_terms:
            return []
        
        # Score all documents
        scores = {}
        for doc_id, doc in self.documents.items():
            score = 0.0
            for q in set(query_terms):
                if q in doc["tokens"]:
                    doc_tf = 1 + math.log(doc["tokens"].count(q))
                    df = len(self.term_index.get(q, set()))
                    doc_idf = math.log(1 + (self.total_docs / (df + 0.5)))
                    doc_len = len(doc["tokens"])
                    denom = doc_tf + 1.5 * (1 - 0.75 + 0.75 * doc_len / self.avg_doc_len)
                    score += doc_idf * doc_tf * (1.5 + 1) / denom
            if score > 0:
                scores[doc_id] = score
        
        # Sort and return top-N
        ranked = sorted(scores.items(), key=lambda x: -x[1])[:top]
        
        results = []
        for doc_id, score in ranked:
            doc = self.documents[doc_id]
            results.append({
                "title": doc["title"],
                "score": round(score, 4),
                "snippet": doc["abstract"][:300],
                "path": doc["path"],
            })
        
        return results


def cmd_build(args):
    """Build the corpus index."""
    home = Path(args.home) if isinstance(args.home, str) else args.home
    index_path = home / "corpus-index.json"
    corpus_dirs = [Path(p) for p in (list(args.corpora) if args.corpora else [])]
    
    idx = CorpusIndex(index_path)
    total = idx.build(["/home/jewboy420/spydermonkey"], corpus_dirs)
    print(f"Index written to {index_path}")
    return 0


def cmd_query(args):
    """Query the corpus index."""
    home = Path(args.home) if isinstance(args.home, str) else args.home
    index_path = home / "corpus-index.json"
    
    if not index_path.exists():
        print(f"Index not found at {index_path}. Run 'build' first.", file=sys.stderr)
        return 1
    
    idx = CorpusIndex(index_path)
    results = idx.query(args.goal, top=args.top)
    
    if not results:
        print("No results found.")
        return 0
    
    if args.json:
        json.dump(results, sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(f"═══ CORPUS SEARCH — {args.goal} ═══")
        for i, r in enumerate(results, 1):
            print(f"\n  [{i}] {r['title']}")
            print(f"      score={r['score']}  path={r['path']}")
            print(f"      {r['snippet'][:200]}...")
    
    return 0


def main():
    parser = argparse.ArgumentParser(description="Corpus Index (BM25 search)")
    sub = parser.add_subparsers(dest="cmd")
    
    build_p = sub.add_parser("build", help="Build the corpus index")
    build_p.add_argument("--home", default=Path.home() / ".redteam", type=Path)
    build_p.add_argument("--corpora", nargs="*", help="Additional corpus directories")
    
    query_p = sub.add_parser("query", help="Search the corpus")
    query_p.add_argument("--home", default=Path.home() / ".redteam", type=Path)
    query_p.add_argument("--goal", required=True, help="Search query")
    query_p.add_argument("--top", type=int, default=5, help="Max results")
    query_p.add_argument("--json", action="store_true")
    
    args = parser.parse_args()
    
    if args.cmd == "build":
        sys.exit(cmd_build(args) or 0)
    elif args.cmd == "query":
        sys.exit(cmd_query(args) or 0)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
