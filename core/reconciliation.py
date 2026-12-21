"""Cross-document evidence reconciliation with source-linked conclusions."""

from __future__ import annotations

from dataclasses import dataclass

from .models import EvidenceStatus, Manifest


@dataclass(frozen=True)
class Reconciliation:
    case_id: str
    field_name: str
    status: str
    value: str | None
    alternatives: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    message: str

    def manager_draft(self) -> str:
        sources = ", ".join(self.evidence_ids) or "нет источников"
        values = ", ".join(self.alternatives) or "значение отсутствует"
        return (
            f"Заявка {self.case_id}: требуется сверка поля {self.field_name}.\n"
            f"Статус: {self.status}. Варианты: {values}.\n"
            f"Источники доказательств: {sources}.\n"
            "Просьба подтвердить корректное значение или запросить замену документа."
        )


def reconcile_field(manifest: Manifest, field_name: str) -> Reconciliation:
    if not field_name.strip():
        raise ValueError("Field name is required")
    observations = tuple(item for item in manifest.evidence if item.field_name == field_name)
    evidence_ids = tuple(item.id for item in observations)
    values = tuple(dict.fromkeys(
        str(item.normalized if item.normalized is not None else item.original)
        for item in observations
        if item.normalized is not None or item.original is not None
    ))
    if not observations or not values:
        return Reconciliation(manifest.case_id, field_name, "UNKNOWN", None, values, evidence_ids, "Нет подтверждённого значения")
    if len(values) > 1 or any(item.status in (EvidenceStatus.CONFLICT, EvidenceStatus.UNKNOWN, EvidenceStatus.UNREADABLE) for item in observations):
        return Reconciliation(manifest.case_id, field_name, "CONFLICT", None, values, evidence_ids, "Источники содержат противоречивые или неподтверждённые значения")
    return Reconciliation(manifest.case_id, field_name, "PASS", values[0], values, evidence_ids, "Значение совпадает во всех доступных источниках")
