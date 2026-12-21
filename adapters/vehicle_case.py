"""Case-wide vehicle linking over a single pinned Windows folder."""

import os
from dataclasses import replace
from time import monotonic

from core.models import Exception as CaseException
from core.models import Manifest
from core.vehicle_extraction import extract_parsed
from core.vehicle_linking import CaseLinkage, link_vehicles

from .case_access import CaseDirectory, UnsafeCasePath, open_case
from .document_parse import parse_open_case_file
from .inventory import scan_open_case


_MAX_OBSERVATIONS = 100_000
_MAX_VALUE_CHARS = 16 * 1024**2
_CASE_SECONDS = 900


def link_case(root: str | os.PathLike[str], case_id: str) -> CaseLinkage:
    if not case_id.strip():
        raise ValueError("A nonempty case ID is required")
    try:
        with open_case(root, list_entries=True) as case:
            return link_open_case(case, case_id)
    except (OSError, UnsafeCasePath, NotImplementedError):
        return unavailable_linkage(case_id)


def link_open_case(case: CaseDirectory, case_id: str) -> CaseLinkage:
    deadline = monotonic() + _CASE_SECONDS
    inventory = scan_open_case(case, case_id)
    rejected = {key for issue in inventory.exceptions if issue.code == "ZIP_REJECTED"
                for key in issue.source_ids}
    extractions = {}
    observations, characters = 0, 0
    for source in inventory.source_files:
        if source.id in rejected:
            continue
        if monotonic() >= deadline:
            inventory = _limit_reached(inventory)
            break
        parsed = parse_open_case_file(case, source.relative_path, case_id, expected_sha256=source.sha256)
        extraction = extract_parsed(parsed)
        observations += len(extraction.observations)
        characters += sum(len(item.original) for item in extraction.observations)
        if observations > _MAX_OBSERVATIONS or characters > _MAX_VALUE_CHARS or monotonic() >= deadline:
            inventory = _limit_reached(inventory)
            break
        extractions[source.id] = extraction
    return link_vehicles(inventory, extractions)


def unavailable_linkage(case_id: str) -> CaseLinkage:
    error = CaseException(case_id, "ROOT_UNAVAILABLE", ".", "Could not read the selected case directory")
    return link_vehicles(Manifest(case_id, "vehicle-linking-input/1", exceptions=(error,)), {})


def _limit_reached(inventory: Manifest) -> Manifest:
    issue = CaseException(inventory.case_id, "LINK_LIMIT", ".", "Case linking exceeded its processing limits")
    return replace(inventory, exceptions=(*inventory.exceptions, issue))
