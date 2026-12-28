#!/usr/bin/env python3
"""SpyderMonkey version audit — semver discipline.

Every version home must agree: the four engine VERSION constants, the SKILL.md
frontmatter, and the README badge. `--tag` additionally requires the current
git tag to equal the version (`v8.0.0`). rc=1 on any mismatch. Wired into
`verify` so drift fails the gate.
"""

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

HOMES = {
    "scripts/spydermonkey.py": r'^VERSION = "([^"]+)"',
    "scripts/arsenal.py": r'^VERSION = "([^"]+)"',
    "scripts/mcp_server.py": r'^VERSION = "([^"]+)"',
    "scripts/catalog_materialize.py": r'^VERSION = "([^"]+)"',
    "scripts/coverage_report.py": r'^VERSION = "([^"]+)"',
    "scripts/fossil_hunter.py": r'^VERSION = "([^"]+)"',
    "scripts/hunt_pipeline.py": r'^VERSION = "([^"]+)"',
    "scripts/identity_matrix.py": r'^VERSION = "([^"]+)"',
    "scripts/lab_bench.py": r'^VERSION = "([^"]+)"',
    "scripts/proof_engine.py": r'^VERSION = "([^"]+)"',
    "SKILL.md": r"^version: (.+)$",
    "README.md": r"version-([0-9.]+)-blueviolet",
}


def _install_status(version: str) -> list[tuple[str, str, str]]:
    """Audit the DEPLOYED copies, not just the repo's version homes.

    A repo can be perfectly consistent and still ship an operator a v8.2 skill
    while the repo is v8.7 (that exact drift was found on this machine). This
    checks the three real install targets; absent copies are reported, not
    failed, so CI on a bare runner stays green.
    """
    home = Path.home()
    mandate = (REPO / "references" / "mandate-session.md")
    mandate_text = mandate.read_text(encoding="utf-8").rstrip() if mandate.exists() else ""
    targets = [
        ("hermes skill", home / ".hermes" / "skills" / "security" / "spydermonkey"
         / "scripts" / "spydermonkey.py", "version"),
        ("claude command", home / ".claude" / "commands" / "spydermonkey.md", "mandate"),
        ("opencode agent", home / ".config" / "opencode" / "agents"
         / "spydermonkey.md", "mandate"),
    ]
    rows: list[tuple[str, str, str]] = []
    for name, path, kind in targets:
        if not path.exists():
            rows.append((name, "absent", str(path)))
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            rows.append((name, "unreadable", f"{path}: {e}"))
            continue
        if kind == "version":
            m = re.search(r'^VERSION = "([^"]+)"', text, re.M)
            got = m.group(1).strip() if m else "(no VERSION)"
            rows.append((name, "ok" if got == version else "STALE",
                         f"{path} ({got})"))
        else:
            ok = bool(mandate_text) and mandate_text in text
            rows.append((name, "ok" if ok else "STALE",
                         f"{path} (contract {'current' if ok else 'out of date'})"))
    return rows


def main() -> int:
    found = {}
    bad = []
    for rel, pat in HOMES.items():
        p = REPO / rel
        if not p.exists():
            bad.append(f"{rel}: MISSING")
            continue
        m = re.search(pat, p.read_text(encoding="utf-8"), re.M)
        if not m:
            bad.append(f"{rel}: version pattern not found")
            continue
        found[rel] = m.group(1).strip()
    if not found:
        print("✗ no version homes found", file=sys.stderr)
        return 1
    vals = set(found.values())
    if len(vals) != 1:
        bad.append(f"DISAGREE: {found}")
    version = found.get("scripts/spydermonkey.py", next(iter(found.values())))
    if "--tag" in sys.argv[1:]:
        tag = subprocess.run(["git", "-C", str(REPO), "describe", "--tags",
                              "--exact-match"], capture_output=True, text=True)
        cur = tag.stdout.strip() if tag.returncode == 0 else "(no tag)"
        if cur != f"v{version}":
            bad.append(f"tag mismatch: git={cur} version=v{version}")

    installs = _install_status(version)
    stale = [r for r in installs if r[1] == "STALE"]
    for name, status, detail in installs:
        print(f"  {'✓' if status == 'ok' else ('·' if status == 'absent' else '✗')} "
              f"{name:<15} {status:<7} {detail}")
    for name, status, detail in stale:
        bad.append(f"installed copy stale: {name} — {detail}")

    if bad:
        print(f"✗ VERSION AUDIT FAILED — v{version}")
        for b in bad:
            print(f"    {b}")
        return 1
    present = sum(1 for r in installs if r[1] != "absent")
    print(f"✓ VERSION AUDIT OK — v{version} in "
          f"{len(found)}/{len(HOMES)} homes"
          + (f" · {present} installed copy(ies) current" if present else "")
          + (" + tag" if "--tag" in sys.argv[1:] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())