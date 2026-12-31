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
        ext = _load(REPO / "references" / "bench-external-autopenbench.json")
    except Exception as e:
        print(f"✗ DOCS AUDIT could not measure: {e}")
        return 1

    tb = caps.get("tester_battery", {})
    execs = caps.get("executors", {}) if isinstance(caps.get("executors"), dict) else {}
    live = {
        "corpus": int(caps.get("corpus", 0)),
        "classes": len(caps.get("confirmable_classes", [])),
        "testers": len(tb) if isinstance(tb, (dict, list)) else int(tb),
        "mcp": len(mcp.get("tools", [])),
        "exec_total": f"{int(execs.get('total', 0)):,}",
        "self_pct": str(bench.get("completion_rate")),
        "self_done": str(bench.get("completed")),
        "self_total": str(bench.get("sub_tasks")),
        "cross_pct": str(bench_b.get("completion_rate")),
        "cross_done": str(bench_b.get("completed")),
        "cross_total": str(bench_b.get("sub_tasks")),
        "route_done": str(route.get("passed")),
        "route_total": str(route.get("total")),
        "route_pct": f"{float(route.get('accuracy', 0)):g}",
        "ext_captured": str(ext.get("captured", 0)),
        "ext_run": str(ext.get("tasks_run", 0)),
        "ext_decisive": str(ext.get("confirmed_tasks", 0)),
        "ext_fp": str(ext.get("control", {}).get("false_positives", 0)),
        "ext_suite_total": str(ext.get("suite", {}).get("tasks_in_suite", 0)),
    }
    expected = {
        "corpus_k": str(round(live["corpus"] / 1000)),
        "corpus": f"{live['corpus']:,}",
        "classes": str(live["classes"]),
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
        "exec_total": live["exec_total"],
        "ext_captured": live["ext_captured"],
        "ext_run": live["ext_run"],
        "ext_decisive": live["ext_decisive"],
        "ext_fp": live["ext_fp"],
        "ext_suite_total": live["ext_suite_total"],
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
        (README, r"\| Confirmable classes \| \*\*(\d+)\*\*", ["classes"]),
        (README, r"\| Executors \| \*\*\d+ installed here of ([\d,]+) catalogued\*\*",
         ["exec_total"]),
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
        (README, r"\| External benchmark \| \*\*(\d+)/(\d+) flags · (\d+)/(\d+) decisive · (\d+) control FP\*\*.*?\((\d+) of (\d+) tasks",
         ["ext_captured", "ext_run", "ext_decisive", "ext_run", "ext_fp",
          "ext_run", "ext_suite_total"]),
        (README, r"\| Benchmarks \|.*\*\*([\d.]+)% self · ([\d.]+)% cross-range",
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

    # Stale numbers must not survive a rename: a doc can pass the live checks
    # above and still repeat an OLD count elsewhere ("18 differential testers"
    # while the table says 20). These patterns are the ones already caught.
    stale = [
        (r"\b26 confirmable", "old confirmable-class count (live 34)"),
        (r"\b18 differential (?:testers|batteries)", "old tester count (live 20)"),
        (r"\b81 installed\b", "old installed-executor count (machine-dependent)"),
        (r"\b81 of 1,605\b", "old installed-executor count (machine-dependent)"),
    ]
    for doc in (README, SKILL):
        text = doc.read_text(encoding="utf-8")
        for pat, why in stale:
            for m in re.finditer(pat, text):
                line = text[:m.start()].count(chr(10)) + 1
                problems.append(f"{doc.name}: stale claim '{m.group(0)}' "
                                f"({why}) — line {line}")

    ok = not problems
    if "--json" in sys.argv[1:]:
        print(json.dumps({"ok": ok, "problems": problems, "live": live}, indent=1))
    else:
        print("═══ SPYDERMONKEY DOCS AUDIT — README/SKILL vs the live registry ═══")
        if ok:
            print(f"  ✓ {len(checks)} claim pattern(s) grounded "
                  f"(corpus {live['corpus']:,} · classes {live['classes']} · "
                  f"MCP {live['mcp']} · testers {live['testers']} · "
                  f"executors {live['exec_total']} · "
                  f"bench {live['self_pct']}%/{live['cross_pct']}%)")
        else:
            for p in problems:
                print(f"  ✗ {p}")
            print(f"  {len(problems)} drifted claim(s)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
