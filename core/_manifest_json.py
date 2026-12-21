import json
from dataclasses import fields, is_dataclass
from enum import Enum
from functools import cache
from types import UnionType
from typing import get_args, get_origin, get_type_hints


def _unique_mapping(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key in manifest JSON")
        result[key] = value
    return result


def _invalid_constant(_constant):
    raise ValueError("Non-finite number in manifest JSON")


def load_json(text: str) -> dict:
    record = json.loads(text, object_pairs_hook=_unique_mapping, parse_constant=_invalid_constant)
    if not isinstance(record, dict):
        raise ValueError("Manifest JSON must be an object")
    return record


@cache
def _record_fields(record_type):
    annotations = get_type_hints(record_type)
    return tuple((item, annotations[item.name]) for item in fields(record_type))


def decode_record(record_type, data, path: str):
    layout = _record_fields(record_type)
    if not isinstance(data, dict) or data.keys() != {item.name for item, _ in layout}:
        raise ValueError(f"{path} has unexpected or missing fields")
    values = {
        item.name: _decode_value(annotation, data[item.name], f"{path}.{item.name}")
        for item, annotation in layout
    }
    record = record_type(**{item.name: values[item.name] for item, _ in layout if item.init})
    for item, _ in layout:
        if not item.init and values[item.name] != getattr(record, item.name):
            raise ValueError(f"{path}.{item.name} does not match the record")
    return record


def _decode_value(annotation, value, path: str):
    origin = get_origin(annotation)
    if origin is UnionType:
        for choice in get_args(annotation):
            if type(value) is choice:
                return value
            if isinstance(value, dict) and is_dataclass(choice):
                return decode_record(choice, value, path)
    elif origin is tuple:
        if not isinstance(value, list):
            raise ValueError(f"{path} must be an array")
        item_type, _ = get_args(annotation)
        return tuple(
            _decode_value(item_type, item, f"{path}[{index}]")
            for index, item in enumerate(value)
        )
    elif issubclass(annotation, Enum):
        try:
            return annotation(value)
        except ValueError:
            raise ValueError(f"{path} contains an unknown status") from None
    elif is_dataclass(annotation):
        return decode_record(annotation, value, path)
    elif type(value) is annotation:
        return value
    raise ValueError(f"{path} has an unexpected type")
