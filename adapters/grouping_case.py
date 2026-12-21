"""Read-only preflight of the result path within the same pinned case."""

import os
from typing import Iterable

from core.grouping_plan import MAX_CASE_PATH_UNITS, GroupingPlan, block_grouping_plan, build_grouping_plan
from core.windows_names import RESULT_DIRECTORY, utf16_units, windows_name_key

from .case_access import CaseDirectory, CaseEntry, UnsafeCasePath, open_case
from .vehicle_case import link_open_case, unavailable_linkage


_MAX_DIRECTORY_ENTRIES = 100_000


def _named_entries(entries: Iterable[CaseEntry], name: str):
    key = windows_name_key(name)
    for index, entry in enumerate(entries):
        if index >= _MAX_DIRECTORY_ENTRIES:
            raise OSError("Output path preflight exceeded the directory entry limit")
        if windows_name_key(entry.name) == key:
            yield entry


def _output_blocker(case: CaseDirectory, version_name: str) -> str | None:
    try:
        with case.entries() as entries:
            roots = list(_named_entries(entries, RESULT_DIRECTORY))
        if not roots:
            return None
        root = roots[0]
        if len(roots) != 1 or root.name != RESULT_DIRECTORY or not root.directory or root.reparse:
            return "OUTPUT_ROOT_UNSAFE"
        with case.entries(root.name, expected=root) as entries:
            if next(_named_entries(entries, version_name), None) is not None:
                return "OUTPUT_VERSION_EXISTS"
    except (OSError, UnsafeCasePath):
        return "OUTPUT_PATH_UNVERIFIED"
    return None


def plan_case(root: str | os.PathLike[str], case_id: str) -> GroupingPlan:
    if not case_id.strip():
        raise ValueError("A nonempty case ID is required")
    try:
        with open_case(root, list_entries=True) as case:
            linkage = link_open_case(case, case_id)
            budget = MAX_CASE_PATH_UNITS - utf16_units(os.fspath(root).rstrip("/\\")) - 1
            plan = build_grouping_plan(linkage, max_relative_units=budget)
            if plan.status == "BLOCKED":
                return plan
            version = plan.package_path.rsplit("/", 1)[-1]
            blocker = _output_blocker(case, version)
            return block_grouping_plan(plan, blocker) if blocker is not None else plan
    except (OSError, UnsafeCasePath, NotImplementedError):
        return build_grouping_plan(unavailable_linkage(case_id))
