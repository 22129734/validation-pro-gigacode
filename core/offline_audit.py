"""Static checks for forbidden network clients in runtime modules."""

from __future__ import annotations

from pathlib import Path
import re


_FORBIDDEN = ("requests", "httpx", "boto3", "urllib.request", "socket.create_connection")


def audit_runtime_tree(root: str | Path) -> tuple[str, ...]:
    root = Path(root)
    findings: list[str] = []
    for folder in ("app", "core", "adapters", "ui"):
        directory = root / folder
        if not directory.is_dir():
            continue
        for path in directory.rglob("*.py"):
            if path.name == "offline_audit.py":
                continue
            text = path.read_text(encoding="utf-8")
            for token in _FORBIDDEN:
                if re.search(rf"^\s*(?:from|import)\s+{re.escape(token)}(?:\s|$)", text, re.MULTILINE):
                    findings.append(f"{path.relative_to(root).as_posix()}:{token}")
    return tuple(sorted(findings))
