"""Conservative inspection and rollback of owned publication staging."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from .windows_names import RESULT_DIRECTORY


@dataclass(frozen=True)
class StagingRecord:
    name: str
    plan_id: str | None
    status: str


def inspect_staging(root: str | Path) -> tuple[StagingRecord, ...]:
    result_root = Path(root) / RESULT_DIRECTORY
    if not result_root.is_dir() or result_root.is_symlink():
        return ()
    records = []
    for path in result_root.iterdir():
        if not path.name.startswith(".staging_") or not path.is_dir() or path.is_symlink():
            continue
        manifest = path / "manifest.json"
        plan_id = None
        status = "UNREADABLE"
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            plan_id = data.get("id") if isinstance(data.get("id"), str) else None
            status = "OWNED" if plan_id else "UNREADABLE"
        except (OSError, ValueError, UnicodeError):
            pass
        records.append(StagingRecord(path.name, plan_id, status))
    return tuple(sorted(records, key=lambda item: item.name))


def rollback_staging(root: str | Path, staging_name: str, *, plan_id: str) -> bool:
    """Remove only a named staging directory whose manifest belongs to plan_id."""
    if not staging_name.startswith(".staging_") or "/" in staging_name or "\\" in staging_name:
        return False
    result_root = Path(root) / RESULT_DIRECTORY
    target = result_root / staging_name
    if target.parent != result_root or not target.is_dir() or target.is_symlink():
        return False
    try:
        data = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return False
    if data.get("id") != plan_id:
        return False
    shutil.rmtree(target)
    return True
