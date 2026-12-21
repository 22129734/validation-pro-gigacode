"""Explicit asset profiles and honest coverage metadata."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AssetProfile:
    profile_id: str
    label: str
    fields: tuple[str, ...]
    coverage: str


_PROFILES = {
    "REAL_ESTATE": AssetProfile("REAL_ESTATE", "Недвижимость", ("cadastral_number", "address", "area", "purpose"), "SCHEMA_ONLY"),
    "LAND": AssetProfile("LAND", "Земельный участок", ("cadastral_number", "address", "area", "category", "permitted_use"), "SCHEMA_ONLY"),
    "EQUIPMENT": AssetProfile("EQUIPMENT", "Оборудование", ("inventory_number", "serial_number", "manufacturer", "model", "year"), "SCHEMA_ONLY"),
    "SPECIAL_VEHICLE": AssetProfile("SPECIAL_VEHICLE", "Спецтехника", ("vin", "factory_number", "engine_number", "registration_number", "model"), "SCHEMA_ONLY"),
}


def get_profile(profile_id: str) -> AssetProfile:
    try:
        return _PROFILES[profile_id.upper()]
    except KeyError as error:
        raise ValueError("Unknown asset profile") from error


def profile_coverage() -> tuple[dict[str, str], ...]:
    return tuple({"profile_id": item.profile_id, "label": item.label, "coverage": item.coverage} for item in _PROFILES.values())
