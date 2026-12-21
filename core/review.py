"""Validated manual decisions for case exceptions."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

from .models import Manifest


_ACTIONS = {"ACCEPT", "REJECT", "DEFER"}


@dataclass(frozen=True)
class ReviewDecision:
    exception_id: str
    action: str
    selected_value: str | None = None
    note: str | None = None

    def __post_init__(self):
        if not self.exception_id or self.action not in _ACTIONS:
            raise ValueError("Invalid review decision")
        if self.selected_value is not None and len(self.selected_value) > 2000:
            raise ValueError("Selected value is too long")
        if self.note is not None and len(self.note) > 4000:
            raise ValueError("Review note is too long")


@dataclass(frozen=True)
class ReviewSet:
    manifest_id: str
    decisions: tuple[ReviewDecision, ...]
    schema_version: int = 1

    def __post_init__(self):
        if not self.manifest_id or len({item.exception_id for item in self.decisions}) != len(self.decisions):
            raise ValueError("Review decisions must have unique exception IDs")

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True, indent=2)

    @classmethod
    def from_json(cls, text: str, manifest: Manifest) -> "ReviewSet":
        try:
            data = json.loads(text)
            if data.get("schema_version") != 1 or data.get("manifest_id") != manifest.id:
                raise ValueError("Review set does not match the manifest")
            decisions = tuple(ReviewDecision(**item) for item in data.get("decisions", ()))
        except (AttributeError, TypeError, KeyError, json.JSONDecodeError) as error:
            raise ValueError("Invalid review set") from error
        known = {item.id for item in manifest.exceptions}
        if any(item.exception_id not in known for item in decisions):
            raise ValueError("Review set references an unknown exception")
        return cls(manifest.id, decisions)
