"""Incremental invalidation based on source hashes and algorithm versions."""

from __future__ import annotations

from dataclasses import dataclass

from .models import Manifest


@dataclass(frozen=True)
class IncrementalItem:
    path: str
    status: str
    previous_sha256: str | None = None
    current_sha256: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class IncrementalResult:
    items: tuple[IncrementalItem, ...]
    decisions_reusable: bool


def compare_manifests(
    previous: Manifest | None, current: Manifest, *,
    previous_parser_version: str | None = None, parser_version: str | None = None,
    previous_rule_version: str | None = None, rule_version: str | None = None,
    decisions_manifest_id: str | None = None,
) -> IncrementalResult:
    old = {item.relative_path: item for item in previous.source_files} if previous else {}
    new = {item.relative_path: item for item in current.source_files}
    items: list[IncrementalItem] = []
    for path in sorted(old.keys() | new.keys()):
        before, after = old.get(path), new.get(path)
        if before is None:
            items.append(IncrementalItem(path, "ADDED", current_sha256=after.sha256, reason="new input"))
        elif after is None:
            items.append(IncrementalItem(path, "REMOVED", previous_sha256=before.sha256, reason="input removed"))
        elif before.sha256 != after.sha256:
            items.append(IncrementalItem(path, "MODIFIED", before.sha256, after.sha256, "hash changed"))
        else:
            items.append(IncrementalItem(path, "UNCHANGED", before.sha256, after.sha256))
    versions_match = previous_parser_version == parser_version and previous_rule_version == rule_version
    reusable = bool(
        previous and decisions_manifest_id == previous.id and current.id == previous.id
        and versions_match and all(item.status == "UNCHANGED" for item in items)
    )
    if not versions_match:
        items = [item if item.status != "UNCHANGED" else IncrementalItem(
            item.path, "INVALIDATED", item.previous_sha256, item.current_sha256, "algorithm version changed",
        ) for item in items]
    return IncrementalResult(tuple(items), reusable)
