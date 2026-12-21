"""Prepare and verify a pilot environment without publishing or modifying a case."""

from __future__ import annotations

import json
import os
import platform
import sys
from pathlib import Path

from core.offline_audit import audit_runtime_tree


def prepare_pilot(root: str | Path, *, synthetic: bool = True) -> dict:
    """Return a readiness report. This function never writes to the case root."""
    case_root = Path(root)
    findings = []
    if not case_root.is_absolute():
        findings.append("CASE_ROOT_NOT_ABSOLUTE")
    if not case_root.is_dir():
        findings.append("CASE_ROOT_UNAVAILABLE")
    if not synthetic:
        findings.append("SYNTHETIC_FLAG_REQUIRED")
    runtime_root = Path(__file__).resolve().parents[1]
    findings.extend(audit_runtime_tree(runtime_root))
    return {
        "status": "READY" if not findings else "BLOCKED",
        "synthetic_required": True,
        "case_root": str(case_root) if case_root.is_absolute() else None,
        "python": platform.python_version(),
        "platform": sys.platform,
        "offline_audit": "PASS" if not audit_runtime_tree(runtime_root) else "FAIL",
        "findings": tuple(findings),
        "publish": "MANUAL_CONFIRMATION_REQUIRED",
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Prepare a Validation Pro pilot check")
    parser.add_argument("case_root")
    parser.add_argument("--allow-nonsynthetic", action="store_true", help="Report blocked status for a non-synthetic pilot")
    args = parser.parse_args()
    print(json.dumps(prepare_pilot(args.case_root, synthetic=not args.allow_nonsynthetic), ensure_ascii=False, indent=2))
