"""Confirmed, no-overwrite publication of a grouping plan inside one case."""

import hashlib
import os
import shutil
import uuid
from pathlib import Path

from core.grouping_plan import GroupingPlan
from core.publication import PublicationResult, PublishEntry, rejected_confirmation
from core.windows_names import RESULT_DIRECTORY, valid_output_component, windows_name_key

from .case_access import CaseDirectory, CaseEntry, UnsafeCasePath, open_case
from .grouping_case import plan_case


_STAGING_PREFIX = ".staging_"
_MANIFEST_NAME = "manifest.json"


def _reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _ensure_component(name: str):
    if not valid_output_component(name):
        raise UnsafeCasePath("Unsafe publication component")


def _mkdir_new(path: Path):
    if path.exists():
        if _reparse(path) or not path.is_dir():
            raise UnsafeCasePath("Publication path is not a regular directory")
        return
    parent = path.parent
    _mkdir_new(parent)
    path.mkdir()


def _copy_verified(case: CaseDirectory, source_path: str, destination: Path, expected_sha: str):
    if destination.exists() or _reparse(destination):
        raise FileExistsError(str(destination))
    _mkdir_new(destination.parent)
    digest = hashlib.sha256()
    with case.open_file(source_path) as source, destination.open("xb") as target:
        while True:
            block = source.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
            target.write(block)
    actual = digest.hexdigest()
    if actual != expected_sha:
        try:
            destination.unlink()
        except OSError:
            pass
        raise OSError("Source changed during publication")


def _safe_relative_destination(package: Path, destination: str) -> Path:
    parts = destination.split("/")
    if len(parts) != 4 or any(not part for part in parts):
        raise UnsafeCasePath("Invalid publication destination")
    for part in parts:
        _ensure_component(part)
    result = package.joinpath(*parts[2:])
    if result.parent.parent != package:
        raise UnsafeCasePath("Publication destination escaped the package")
    return result


def publish_plan(
    root: str | os.PathLike[str], case_id: str, plan: GroupingPlan, *,
    confirmation: str, remove_staging_on_error: bool = True,
) -> PublicationResult:
    """Rebuild the plan and publish only when the explicit plan ID still matches."""
    if confirmation != plan.id:
        return rejected_confirmation(plan, "PLAN_CONFIRMATION_MISMATCH")
    current = plan_case(root, case_id)
    if current.id != plan.id:
        return rejected_confirmation(plan, "PLAN_CHANGED")
    if current.status != "READY":
        return rejected_confirmation(current, "PLAN_NOT_READY")

    stage_name = f"{_STAGING_PREFIX}{uuid.uuid4().hex}"
    stage = Path(root) / RESULT_DIRECTORY / stage_name
    package = Path(root) / current.package_path.replace("/", os.sep)
    entries: list[PublishEntry] = []
    try:
        with open_case(root, list_entries=True) as case:
            _mkdir_new(stage)
            for item in current.entries:
                if item.action != "COPY":
                    continue
                destination = _safe_relative_destination(stage, item.destination)
                _copy_verified(case, item.source_path, destination, item.sha256)
                entries.append(PublishEntry(item.source_id, item.destination, item.sha256, "COPIED"))
            manifest = stage / _MANIFEST_NAME
            with manifest.open("x", encoding="utf-8", newline="") as output:
                output.write(current.to_json())
            if package.exists() or _reparse(package):
                raise FileExistsError(str(package))
            package.parent.mkdir(exist_ok=True)
            stage.replace(package)
    except (OSError, UnsafeCasePath) as error:
        if remove_staging_on_error:
            shutil.rmtree(stage, ignore_errors=True)
        return PublicationResult(
            current.id, case_id, "INCOMPLETE", current.package_path, tuple(entries),
            blockers=("PUBLICATION_FAILED", str(error)),
        )
    return PublicationResult(current.id, case_id, "PUBLISHED", current.package_path, tuple(entries))
