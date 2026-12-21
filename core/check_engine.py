"""Deterministic demonstration checks with explicit applicability and status."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .models import CheckStatus, Manifest


@dataclass(frozen=True)
class Rule:
    rule_id: str
    version: str
    applies: Callable[[Manifest], bool]
    evaluate: Callable[[Manifest], CheckStatus]


def run_checks(manifest: Manifest, rules: tuple[Rule, ...]) -> tuple[dict, ...]:
    results = []
    for rule in rules:
        try:
            applicable = bool(rule.applies(manifest))
            status = CheckStatus(rule.evaluate(manifest)) if applicable else CheckStatus.NOT_APPLICABLE
        except Exception:
            applicable = True
            status = CheckStatus.UNKNOWN
        results.append({
            "rule_id": rule.rule_id, "rule_version": rule.version,
            "applicable": applicable, "status": status.value,
        })
    return tuple(results)


def demonstration_rules() -> tuple[Rule, ...]:
    return (
        Rule("source-files-present", "1", lambda manifest: True,
             lambda manifest: CheckStatus.PASS if manifest.source_files else CheckStatus.FAIL),
        Rule("exceptions-reviewed", "1", lambda manifest: True,
             lambda manifest: CheckStatus.REVIEW if manifest.exceptions else CheckStatus.PASS),
        Rule("assets-known", "1", lambda manifest: bool(manifest.assets),
             lambda manifest: CheckStatus.PASS),
    )
