#!/usr/bin/env python3
"""
SPYDERMONKEY Scope Hook Installer — activates the claude_hook_scope.py gate
for Claude Code, OpenCode, and other agent hosts.

Usage:
  python3 scope_hook_install.py status     — show which agents have hooks
  python3 scope_hook_install.py install    — install hooks for all known agents
  python3 scope_hook_install.py uninstall  — remove all installed hooks
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path


HOOK_SCRIPT = Path(__file__).resolve()  # this file
HOOK_DIR = HOOK_SCRIPT.parent  # scripts/
CLAUDE_HOOK = HOOK_DIR / "claude_hook_scope.py"
ACTIVE_MARKER = ".spydermonkey-active"

AGENT_SITES = {
    "claude-code": Path.home() / ".claude",
    "opencode": Path.home() / ".opencode",
    "cline": Path.home() / ".cursorrules",  # Cline reads from VS Code workspace
}


def check_claude_code() -> dict:
    """Check if Claude Code has the scope hook wired."""
    result = {"agent": "claude-code", "status": "not-installed", "details": ""}
    
    # Check for Claude Code settings
    for settings_path in [
        Path.home() / ".claude" / "settings.json",
        Path.home() / ".claude" / "settings.local.json",
    ]:
        if settings_path.exists():
            try:
                settings = json.loads(settings_path.read_text())
                # Claude Code uses preToolUse hooks
                prehooks = settings.get("preToolUse", [])
                for ph in prehooks:
                    if isinstance(ph, str) and ("claude_hook_scope" in ph or "scope_hook" in ph):
                        result["status"] = "installed"
                        result["details"] = f"Found preToolUse hook in {settings_path}"
                        return result
                    elif isinstance(ph, dict):
                        script = ph.get("script", ph.get("command", ""))
                        if "claude_hook_scope" in script or "scope_hook" in script:
                            result["status"] = "installed"
                            result["details"] = f"Found preToolUse hook in {settings_path}"
                            return result
            except (json.JSONDecodeError, OSError):
                pass
    
    # Also check ~/.claude.json
    claude_json = Path.home() / ".claude.json"
    if claude_json.exists():
        try:
            settings = json.loads(claude_json.read_text())
            prehooks = settings.get("preToolUse", [])
            for ph in prehooks:
                if isinstance(ph, str) and "claude_hook_scope" in ph:
                    result["status"] = "installed"
                    result["details"] = f"Found preToolUse hook in {claude_json}"
                    return result
        except (json.JSONDecodeError, OSError):
            pass
    
    result["details"] = "No Claude Code settings.json with preToolUse hooks found"
    return result


def check_opencode() -> dict:
    """Check if OpenCode has the scope hook wired."""
    result = {"agent": "opencode", "status": "not-installed", "details": ""}
    
    # Check for opencode session config
    opencode_dir = Path.home() / ".opencode"
    if opencode_dir.exists():
        # Check for session prompt injection that includes the scope check
        for config_file in opencode_dir.rglob("*.json"):
            try:
                content = config_file.read_text()
                if "claude_hook_scope" in content or "scope_hook" in content or "out_of_scope" in content:
                    result["status"] = "installed"
                    result["details"] = f"Found scope hook in {config_file}"
                    return result
            except (OSError, UnicodeDecodeError):
                pass
    
    # Check for .opencode-agent-skills or similar
    skills_dir = Path.home() / ".opencode" / "skills"
    if skills_dir.exists():
        for skill in skills_dir.rglob("*.md"):
            try:
                content = skill.read_text()
                if "claude_hook_scope" in content or "scope_hook" in content:
                    result["status"] = "installed"
                    result["details"] = f"Found scope hook in skill {skill}"
                    return result
            except (OSError, UnicodeDecodeError):
                pass
    
    result["details"] = "No OpenCode scope hook found"
    return result


def status():
    """Check status of all known agents."""
    print("═══ SCOPE HOOK STATUS ═══")
    print(f"  Hook script: {HOOK_SCRIPT}")
    print(f"  Hook script exists: {HOOK_SCRIPT.exists()}")
    print(f"  claude_hook_scope.py: {CLAUDE_HOOK.exists()}\n")
    
    for check_fn in [check_claude_code, check_opencode]:
        r = check_fn()
        icon = "✓" if r["status"] == "installed" else "✗"
        print(f"  [{icon}] {r['agent']}: {r['status']}")
        print(f"       {r['details']}")
        print()


def _generate_claude_hook_script() -> str:
    """Generate a Claude Code preToolUse script that calls claude_hook_scope.py."""
    # The hook reads JSON on stdin, calls claude_hook_scope.py, exits 0 (allow) or 2 (block)
    return f'''#!/usr/bin/env python3
import json, sys, os
sys.path.insert(0, "{str(HOOK_DIR)}")
sys.path.insert(0, "{str(HOOK_DIR.parent)}")
# Use the main claude_hook_scope module
os.environ["SPYDERMONKEY_HOME"] = "{str(Path.home() / ".redteam")}"
exec(open("{str(CLAUDE_HOOK)}").read())
'''


def install_claude_code():
    """Install the scope hook for Claude Code."""
    settings_dir = Path.home() / ".claude"
    settings_dir.mkdir(parents=True, exist_ok=True)
    
    settings_path = settings_dir / "settings.json"
    settings = {}
    if settings_path.exists():
        try:
            settings = json.loads(settings_path.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    
    # Add preToolUse hook
    hook_script = str(HOOK_DIR / "claude_hook_scope_wrapper.sh")
    
    # Generate the wrapper script
    wrapper = f'''#!/bin/bash
# SpyderMonkey scope hook — preToolUse gate
# Called by Claude Code before every tool execution
SPYDERMONKEY_HOME="{Path.home() / ".redteam"}"
PYTHON3="{sys.executable}"

# Read stdin JSON (Claude Code tool use payload)
INPUT=$(cat)

# Run the scope checker
RESULT=$($PYTHON3 "{str(CLAUDE_HOOK)}" <<< "$INPUT" 2>/dev/null)
EXIT_CODE=$?

exit $EXIT_CODE
'''
    
    wrapper_path = Path.home() / ".redteam" / "scope_hook_wrapper.sh"
    wrapper_path.parent.mkdir(parents=True, exist_ok=True)
    wrapper_path.write_text(wrapper)
    os.chmod(str(wrapper_path), 0o755)
    
    # Update Claude Code settings
    if "preToolUse" not in settings:
        settings["preToolUse"] = []
    
    hook_entry = {
        "command": str(wrapper_path),
        "description": "SpyderMonkey scope gate — blocks out-of-estate targets",
        "enabled": True,
    }
    
    # Check if already installed
    for existing in settings["preToolUse"]:
        if isinstance(existing, dict) and existing.get("command") == str(wrapper_path):
            print("Claude Code scope hook already installed.")
            return
    
    settings["preToolUse"].append(hook_entry)
    
    with open(settings_path, 'w') as f:
        json.dump(settings, f, indent=2)
    
    print(f"Claude Code scope hook installed to {settings_path}")
    print(f"  Wrapper: {wrapper_path}")
    print(f"  Hook: {CLAUDE_HOOK}")


def install_all():
    """Install hooks for all known agents."""
    print("═══ SCOPE HOOK INSTALL ═══")
    install_claude_code()
    print()
    print("Note: OpenCode and Cline integration requires manual config update.")
    print("  OpenCode: Add to session prompt: 'spydermonkey scope check --target <t>'")
    print("  Cline: Add to .cursorrules: '# Scope: always check claude_hook_scope.py'")


def uninstall_all():
    """Remove all installed scope hooks."""
    print("═══ SCOPE HOOK UNINSTALL ═══")
    
    # Remove from Claude Code settings
    settings_path = Path.home() / ".claude" / "settings.json"
    if settings_path.exists():
        try:
            settings = json.loads(settings_path.read_text())
            if "preToolUse" in settings:
                before = len(settings["preToolUse"])
                settings["preToolUse"] = [
                    h for h in settings["preToolUse"]
                    if not (isinstance(h, dict) and "claude_hook" in h.get("command", ""))
                       and not (isinstance(h, str) and "claude_hook" in h)
                ]
                after = len(settings["preToolUse"])
                if before != after:
                    with open(settings_path, 'w') as f:
                        json.dump(settings, f, indent=2)
                    print(f"Claude Code: removed {before - after} hook(s)")
                else:
                    print("Claude Code: no hooks to remove")
        except (json.JSONDecodeError, OSError):
            print("Claude Code: could not parse settings.json")
    
    # Remove wrapper script
    wrapper = Path.home() / ".redteam" / "scope_hook_wrapper.sh"
    if wrapper.exists():
        wrapper.unlink()
        print("Removed wrapper script")
    
    print("Done.")


def main(_args=None):
    import sys
    if _args is not None:
        # Called from parent dispatcher — use pre-parsed args
        action = getattr(_args, "action", "status")
    else:
        # Standalone invocation
        import argparse
        parser = argparse.ArgumentParser(description="Scope Hook Installer")
        parser.add_argument("command", choices=["status", "install", "uninstall"])
        args = parser.parse_args()
        action = args.command
    
    if action == "status":
        status()
    elif action == "install":
        install_all()
    elif action == "uninstall":
        uninstall_all()


if __name__ == "__main__":
    main()
