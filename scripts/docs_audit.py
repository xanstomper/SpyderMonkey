#!/usr/bin/env python3
"""SpyderMonkey docs audit — the front page must be grounded in the registry.

The project's own discipline is "agents ground on numbers, never a doc". This
gate applies it to the docs themselves: every headline number in README.md /
SKILL.md is compared against the source that measures it, and rc=1 on drift.

Sources of truth:
  corpus  ← `capabilities --json` (live expanded-corpus count)
  testers ← `capabilities --json` (battery count)
  MCP     ← `mcp_server.py --test` (live tool count)
  bench   ← references/bench-result.json + bench-result-b.json
  route   ← `bench --json`

Wired into `smk cigate`; `--json` for machines. Zero deps.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
README = REPO / "README.md"
SKILL = REPO / "SKILL.md"


def _json(argv: list[str], timeout: int = 180) -> dict:
    r = subprocess.run([sys.executable] + argv, cwd=str(REPO),
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)} rc={r.returncode}: "
                           f"{(r.stderr or r.stdout).strip()[:200]}")
    return json.loads(r.stdout)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    live = {}
    try:
        caps = _json(["scripts/spydermonkey.py", "capabilities", "--json"])
        mcp = _json(["scripts/mcp_server.py", "--test"])
        route = _json(["scripts/spydermonkey.py", "bench", "--json"])
        bench = _load(REPO / "references" / "bench-result.json")
        bench_b = _load(REPO / "references" / "bench-result-b.json")
    except Exception as e:
        print(f"✗ DOCS AUDIT could not measure: {e}")
        return 1

    tb = caps.get("tester_battery", {})
    live = {
        "corpus": int(caps.get("corpus", 0)),
        "testers": len(tb) if isinstance(tb, (dict, list)) else int(tb),
        "mcp": len(mcp.get("tools", [])),
        "self_pct": str(bench.get("completion_rate")),
        "self_done": str(bench.get("completed")),
        "self_total": str(bench.get("sub_tasks")),
        "cross_pct": str(bench_b.get("completion_rate")),
        "cross_done": str(bench_b.get("completed")),
        "cross_total": str(bench_b.get("sub_tasks")),
        "route_done": str(route.get("passed")),
        "route_total": str(route.get("total")),
        "route_pct": f"{float(route.get('accuracy', 0)):g}",
    }
    expected = {
        "corpus_k": str(round(live["corpus"] / 1000)),
        "corpus": f"{live['corpus']:,}",
        "testers": str(live["testers"]),
        "mcp": str(live["mcp"]),
        "self_pct": live["self_pct"],
        "self_done": live["self_done"],
        "self_total": live["self_total"],
        "cross_pct": live["cross_pct"],
        "cross_done": live["cross_done"],
        "cross_total": live["cross_total"],
        "route_done": live["route_done"],
        "route_total": live["route_total"],
        "route_pct": live["route_pct"],
    }

    checks = [
        (README, r"skill%20corpus-(\d+)k%20files", ["corpus_k"]),
        (README, r"\| Skill corpus \| \*\*([\d,]+) files\*\*", ["corpus"]),
        (README, r"^## The skill corpus \(([\d,]+) files\)$", ["corpus"]),
        (README, r"\| Corpus scale \|.*\*\*([\d,]+), CI-floored\*\*", ["corpus"]),
        (README, r"MCP-(\d+)%20tools", ["mcp"]),
        (README, r"^## MCP — (\d+) tools for every client$", ["mcp"]),
        (README, r"\| MCP tools \| \*\*(\d+)\*\*", ["mcp"]),
        (SKILL, r"as (\d+) MCP tools", ["mcp"]),
        (README, r"\| Differential testers \| \*\*(\d+) batteries\*\*", ["testers"]),
        (SKILL, r"the (\d+) PARALLEL SUB-TESTERS", ["testers"]),
        (SKILL, r"the (\d+) parallel sub-testers", ["testers"]),
        (README, r"benchmark-([\d.]+)%25%20self%20·%20([\d.]+)%25%20cross--range",
         ["self_pct", "cross_pct"]),
        (README, r"\| Self-benchmark \| \*\*([\d.]+)%\*\* — (\d+)/(\d+) sub-tasks",
         ["self_pct", "self_done", "self_total"]),
        (README, r"\| Cross-range benchmark \| \*\*([\d.]+)%\*\* — (\d+)/(\d+)",
         ["cross_pct", "cross_done", "cross_total"]),
        (README, r"Self-bench — ([\d.]+)% \((\d+)/(\d+)\)",
         ["self_pct", "self_done", "self_total"]),
        (README, r"Cross-range — ([\d.]+)% on Range B", ["cross_pct"]),
        (README, r"\| Benchmarks \|.*\*\*([\d.]+)% self · ([\d.]+)% cross-range\*\*",
         ["self_pct", "cross_pct"]),
        (README, r"Route bench: \*\*(\d+)/(\d+) = ([\d.]+)%\*\*",
         ["route_done", "route_total", "route_pct"]),
    ]

    problems = []
    for doc, pattern, keys in checks:
        text = doc.read_text(encoding="utf-8")
        found = list(re.finditer(pattern, text, re.M))
        if not found:
            problems.append(f"{doc.name}: pattern not found — {pattern}")
            continue
        for m in found:
            for i, key in enumerate(keys, 1):
                got = m.group(i)
                want = expected[key]
                if got != want:
                    problems.append(f"{doc.name}: {key} = {got} (live {want})"
                                    f" — line {text[:m.start()].count(chr(10)) + 1}")

    ok = not problems
    if "--json" in sys.argv[1:]:
        print(json.dumps({"ok": ok, "problems": problems, "live": live}, indent=1))
    else:
        print("═══ SPYDERMONKEY DOCS AUDIT — README/SKILL vs the live registry ═══")
        if ok:
            print(f"  ✓ {len(checks)} claim pattern(s) grounded "
                  f"(corpus {live['corpus']:,} · MCP {live['mcp']} · "
                  f"testers {live['testers']} · bench {live['self_pct']}%/{live['cross_pct']}%)")
        else:
            for p in problems:
                print(f"  ✗ {p}")
            print(f"  {len(problems)} drifted claim(s)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
