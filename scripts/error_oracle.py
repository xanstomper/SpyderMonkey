#!/usr/bin/env python3
"""
SPYDERMONKEY Error-Differential Oracle Engine — automated detection of HTTP 
error-based information leakage.

Detects these patterns automatically:
  1. 500-before-auth: endpoint returns HTTP 500 (or code:1001) before auth gate
     → business logic reachable, validation schema leaked
  2. Field-validation leakage: different error messages for different missing fields
     → full request schema can be reverse-engineered
  3. Error-code differentiation: different error codes map to different backends
     → target architecture fingerprinting via error codes alone
  4. Pre-auth existence oracle: unauth endpoint returns code-dependent responses
     → not a flat "401 to everyone" endpoint — can probe existence without credentials

Usage:
  python3 error_oracle.py scan --url URL --methods GET,POST --baseline BASELINE.json --attack ATTACK.json
  python3 error_oracle.py analyze --results results.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path


# Error code → backend stage mapping (domain knowledge)
# When a target returns different codes for different inputs, each code 
# represents a different processing stage BEFORE authentication.
CODE_STAGES = {
    4001: "validation_error",        # "must not be null", "Request 400 error"
    400:  "http_bad_request",        # HTTP 400 status
    403:  "forbidden",               # HTTP 403
    404:  "not_found",               # "Oops, coco is gone!" / 1901
    500:  "server_error",            # HTTP 500 / code:1001
    1001: "service_error",           # code:1001 "Service error"
    1901: "endpoint_absent",         # code:1901 "Oops, coco is gone!"
    6001: "auth_required",           # "Authentication required"
    6002: "user_expired",            # "User information expired, please log in again"
    6005: "geo_restricted",          # "No service in your area"
}


def normalize_error(msg: str) -> str:
    """Normalize error messages for comparison — strip variable parts."""
    msg = re.sub(r'\b\d{10,}\b', 'NUM', msg)  # IDs, timestamps
    msg = re.sub(r'[a-f0-9]{8,}', 'HEX', msg)  # UUIDs, hashes
    msg = re.sub(r':\s*"', ': "', msg)  # normalize spacing
    msg = re.sub(r'\s+', ' ', msg).strip()
    return msg


class ErrorOracle:
    """Track HTTP response variations across inputs without authentication."""
    
    def __init__(self):
        self.baseline: dict | None = None
        self.responses: list[dict] = []
        self.findings: list[dict] = []
    
    def record_response(self, endpoint: str, method: str, input_desc: str,
                        status: int, body: dict | None, is_unauth: bool = True):
        """Record a response for oracle detection."""
        entry = {
            "endpoint": endpoint,
            "method": method,
            "input": input_desc,
            "status": status,
            "body": body,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "unauth": is_unauth,
        }
        self.responses.append(entry)
        
        # Check for 500-before-auth pattern
        if is_unauth and status == 500 and self.baseline is None:
            self._detect_500_before_auth(endpoint, method, body, entry)
        
        if self.baseline:
            self._check_differential(endpoint, method, entry)
        else:
            self.baseline = entry
    
    def _detect_500_before_auth(self, endpoint: str, method: str, body: dict, entry: dict):
        """Detect when an endpoint returns HTTP 500 BEFORE any auth check."""
        code_val = None
        msg_val = None
        if body:
            code_val = body.get("code")
            msg_val = normalize_error(str(body.get("msg", "")))
        
        finding = {
            "type": "500-before-auth",
            "endpoint": endpoint,
            "method": method,
            "severity": "medium",
            "confidence": 0.75,
            "code": code_val,
            "message": msg_val,
            "description": f"Endpoint returns HTTP 500 on unauth request — business logic reached before auth gate. Response code={code_val} msg='{msg_val}'. Validation schema leaked.",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self.findings.append(finding)
    
    def _check_differential(self, endpoint: str, method: str, new_entry: dict):
        """Check if new response differs from baseline — indicates oracle."""
        if not self.baseline:
            return
        if new_entry["status"] == self.baseline["status"] and new_entry["body"] == self.baseline["body"]:
            return  # identical — no oracle
        
        # Different response = oracle signal
        old_code = self.baseline["body"].get("code") if self.baseline["body"] else None
        new_code = new_entry["body"].get("code") if new_entry["body"] else None
        old_msg = normalize_error(str(self.baseline["body"].get("msg", ""))) if self.baseline["body"] else ""
        new_msg = normalize_error(str(new_entry["body"].get("msg", ""))) if new_entry["body"] else ""
        
        if old_code == new_code and old_msg == new_msg:
            return  # same code/message, just different structure
        
        if old_msg and new_msg and old_msg != new_msg:
            stage_old = CODE_STAGES.get(old_code, "unknown")
            stage_new = CODE_STAGES.get(new_code, "unknown")
            
            finding = {
                "type": "field-validation-leakage",
                "endpoint": endpoint,
                "method": method,
                "severity": "medium",
                "confidence": 0.8,
                "old_code": old_code,
                "new_code": new_code,
                "old_stage": stage_old,
                "new_stage": stage_new,
                "old_message": old_msg,
                "new_message": new_msg,
                "description": f"Field validation leakage: endpoint returns different error codes/messages for different inputs without auth. stage({stage_old}) → stage({stage_new}). Full request schema can be reverse-engineered.",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self.findings.append(finding)
        
        elif old_code is not None and new_code is not None and old_code != new_code:
            finding = {
                "type": "error-code-differentiation",
                "endpoint": endpoint,
                "method": method,
                "severity": "low",
                "confidence": 0.6,
                "old_code": old_code,
                "new_code": new_code,
                "old_stage": CODE_STAGES.get(old_code, "unknown"),
                "new_stage": CODE_STAGES.get(new_code, "unknown"),
                "description": f"Error-code differentiation: different codes ({old_code}→{new_code}) indicate separate backend processing stages reachable without authentication.",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self.findings.append(finding)
    
    def get_findings(self) -> list[dict]:
        """Return all detected oracle findings."""
        return self.findings
    
    def to_json(self) -> str:
        return json.dumps({
            "findings": self.findings,
            "total_responses": len(self.responses),
            "total_findings": len(self.findings),
        }, indent=2)


def cmd_scan(args):
    """Scan an endpoint for error-oracle patterns."""
    oracle = ErrorOracle()
    
    # Load baseline
    if args.baseline:
        base_data = json.loads(Path(args.baseline).read_text())
        oracle.baseline = base_data
    
    # Process attack responses
    if args.attack:
        attack_data = json.loads(Path(args.attack).read_text())
        for entry in attack_data:
            oracle.record_response(
                endpoint=entry.get("endpoint", args.url),
                method=entry.get("method", "POST"),
                input_desc=entry.get("input", ""),
                status=entry.get("status", 200),
                body=entry.get("body"),
            )
    else:
        print("Provide --baseline and --attack, or use --interactive.", file=sys.stderr)
        return 1
    
    findings = oracle.get_findings()
    if findings:
        if args.json:
            print(oracle.to_json())
        else:
            print(f"═══ ERROR-DIFFERENTIAL ORACLE — {len(findings)} finding(s) ═══")
            for f in findings:
                print(f"\n  TYPE: {f['type']}")
                print(f"  ENDPOINT: {f['endpoint']}")
                print(f"  SEVERITY: {f['severity']}  CONFIDENCE: {f['confidence']}")
                print(f"  DESC: {f['description']}")
    else:
        print("No oracle patterns detected.")
    
    return 0 if findings else 0


def cmd_analyze(args):
    """Analyze existing results."""
    if not args.results:
        print("Provide --results path.", file=sys.stderr)
        return 1
    
    data = json.loads(Path(args.results).read_text())
    oracle = ErrorOracle()
    
    for entry in data.get("responses", []):
        if entry.get("is_baseline"):
            oracle.baseline = entry
        else:
            oracle.record_response(**entry)
    
    findings = oracle.get_findings()
    print(json.dumps({"findings": findings, "total": len(findings)}, indent=2))
    return 0


def main(_args=None):
    """Entry point — standalone or called from parent dispatcher."""
    if _args is not None:
        # Called from parent dispatcher — use pre-parsed args
        cmd = getattr(_args, "eor_cmd", "")
        args = _args
    else:
        # Standalone invocation
        parser = argparse.ArgumentParser(description="Error-Differential Oracle Engine")
        sub = parser.add_subparsers(dest="cmd")
        
        scan = sub.add_parser("scan", help="Scan for oracle patterns")
        scan.add_argument("--url", required=True)
        scan.add_argument("--baseline", help="Baseline response JSON")
        scan.add_argument("--attack", help="Attack response JSON")
        scan.add_argument("--json", action="store_true")
        
        analyze = sub.add_parser("analyze", help="Analyze existing results")
        analyze.add_argument("--results", required=True)
        
        args = parser.parse_args()
        cmd = args.cmd
    
    if cmd == "scan":
        sys.exit(cmd_scan(args) or 0)
    elif cmd == "analyze":
        sys.exit(cmd_analyze(args) or 0)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
