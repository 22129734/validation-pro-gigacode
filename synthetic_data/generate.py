"""Generate development-only vehicle cases and their independent ground truth."""

import argparse
import csv
import hashlib
import io
import json
import os
import stat
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZIP_STORED, ZipFile, ZipInfo


CASE_SIZES = (1, 10, 100)
MARKER = "СИНТЕТИЧЕСКИЕ ДАННЫЕ"
_PTS = "ПАСПОРТ ТРАНСПОРТНОГО СРЕДСТВА (ПТС)"
_STS = "СВИДЕТЕЛЬСТВО О РЕГИСТРАЦИИ ТРАНСПОРТНОГО СРЕДСТВА (СТС)"
_CONTRACT = "ДОГОВОР КУПЛИ-ПРОДАЖИ ТРАНСПОРТНЫХ СРЕДСТВ (ДКП)"


def _vin(count, code):
    # Keep these generated VIN-shaped values in a fixed synthetic namespace.
    return f"000SYNTH{count * 1_000 + code:09d}"


def _vehicles(count):
    return [
        {
            "id": f"SYN-TC-{count:03d}-{index:03d}",
            "vin": _vin(count, index),
            "model": f"Учебная модель {index:03d}",
            "year": str(2018 + index % 8),
        }
        for index in range(1, count + 1)
    ]


def _info(field, value, **position):
    return {"field": field, "value": value, "position": position}


def _text(title, rows):
    lines = [MARKER, title]
    fields = []
    for field, label, value in rows:
        lines.append(f"{label}: {value}")
        if field:
            fields.append(_info(field, value, line=len(lines)))
    return ("\n".join(lines) + "\n").encode("utf-8"), fields


def _registry(vehicles):
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\n")
    writer.writerow([MARKER, "Код ТС", "VIN", "Модель", "Год"])
    fields = []
    for row, vehicle in enumerate(vehicles, 2):
        names = ("id", "vin", "model", "year")
        writer.writerow(["Учебная запись", *(vehicle[name] for name in names)])
        for column, field in enumerate(names, 2):
            fields.append(_info(field, vehicle[field], row=row, column=column))
    return output.getvalue().encode("utf-8"), fields


def _registration(vehicle):
    node = ElementTree.Element("synthetic-document")
    ElementTree.SubElement(node, "marker").text = MARKER
    ElementTree.SubElement(node, "category").text = _STS
    fields = []
    for field in ("vin", "model", "year"):
        value = vehicle[field]
        ElementTree.SubElement(node, field).text = value
        fields.append(_info(field, value, xml_path=["synthetic-document[1]", f"{field}[1]"]))
    data = ElementTree.tostring(node, encoding="utf-8", xml_declaration=True)
    return data, fields


def _archive():
    buffer = io.BytesIO()
    member = ZipInfo("notes/archive-note.txt", date_time=(2000, 1, 1, 0, 0, 0))
    member.create_system = 3
    member.external_attr = (stat.S_IFREG | 0o600) << 16
    data = f"{MARKER}\nУчебная запись внутри архива.\n".encode("utf-8")
    with ZipFile(buffer, "w", compression=ZIP_STORED) as archive:
        archive.writestr(member, data)
    return buffer.getvalue(), {"path": member.filename, "sha256": hashlib.sha256(data).hexdigest()}


class _Case:
    def __init__(self, count):
        self.case_id = f"synthetic-vehicles-{count:03d}"
        self.vehicles = _vehicles(count)
        self.sources: dict[str, bytes] = {}
        self.labels: dict[str, dict] = {}

    def add(
        self, path, data, kind, media, *, asset_ids=(), link="NONE", fields=(),
        expected_parse="PARSED", **details,
    ):
        if path in self.sources:
            raise ValueError("Duplicate fixture path")
        self.sources[path] = data
        self.labels[path] = {
            "path": path,
            "sha256": hashlib.sha256(data).hexdigest(),
            "document_type": kind,
            "media_type": media,
            "asset_ids": list(asset_ids),
            "link_expectation": link,
            "observations": list(fields),
            "expected_parse": expected_parse,
            **details,
        }

    def serialize_truth(self):
        return {
            "schema_version": 1,
            "synthetic": True,
            "case_id": self.case_id,
            "asset_count": len(self.vehicles),
            "vehicles": self.vehicles,
            "documents": [self.labels[path] for path in sorted(self.labels)],
        }


def _individual_documents(case):
    for index, vehicle in enumerate(case.vehicles, 1):
        base = f"Документы/ТС-{index:03d}"
        rows = [("vin", "VIN", vehicle["vin"]), ("model", "Модель", vehicle["model"]),
                ("year", "Год выпуска", vehicle["year"])]
        primary, fields = _text(_PTS, rows)
        original = f"{base}/лист-a.txt"
        ids = (vehicle["id"],)
        case.add(original, primary, "PTS", "text/plain", asset_ids=ids, link="INDIVIDUAL", fields=fields)
        registration, registration_fields = _registration(vehicle)
        case.add(
            f"{base}/лист-b.xml", registration, "STS", "application/xml",
            asset_ids=ids, link="INDIVIDUAL", fields=registration_fields,
        )
        if index == 1:
            case.add(
                "Материалы/копия.txt", primary, "PTS", "text/plain",
                asset_ids=ids, link="INDIVIDUAL", fields=fields, duplicate_of=original,
            )
            revised, revised_fields = _text(_PTS, [*rows, (None, "Редакция", "2")])
            case.add(
                "Материалы/редакция.txt", revised, "PTS", "text/plain",
                asset_ids=ids, link="INDIVIDUAL", fields=revised_fields, version_of=original,
            )


def _shared_documents(case):
    ids = tuple(vehicle["id"] for vehicle in case.vehicles)
    contract, fields = _text(_CONTRACT, [
        ("vin", f"VIN позиции {index}", vehicle["vin"])
        for index, vehicle in enumerate(case.vehicles, 1)
    ])
    case.add(
        "Общие/соглашение.txt", contract, "CONTRACT", "text/plain",
        asset_ids=ids, link="SHARED", fields=fields,
    )
    registry, fields = _registry(case.vehicles)
    case.add(
        "Общие/список.csv", registry, "REGISTRY", "text/csv", asset_ids=ids, link="SHARED", fields=fields,
    )


def _exceptions(case):
    first = case.vehicles[0]
    other_vin = _vin(len(case.vehicles), 2)
    conflict, fields = _text(_PTS, [("vin", "VIN", first["vin"]), ("vin", "VIN", other_vin)])
    case.add(
        "Материалы/проверка-a.txt", conflict, "PTS", "text/plain", asset_ids=(first["id"],),
        link="REVIEW", fields=fields, review_reasons=["VIN_CONFLICT"],
    )
    missing, fields = _text(_PTS, [("model", "Модель", first["model"])])
    case.add(
        "Материалы/проверка-b.txt", missing, "PTS", "text/plain", asset_ids=(first["id"],),
        link="REVIEW", fields=fields, review_reasons=["VIN_MISSING"],
    )
    note, _ = _text("ПАМЯТКА УЧЕБНОГО НАБОРА", [(None, "Темы", "ПТС, СТС, ДКП, реестр, VIN")])
    case.add("Материалы/ДКП.txt", note, "UNKNOWN", "text/plain")
    broken = f'<?xml version="1.0"?><synthetic-document>{MARKER}'.encode("utf-8")
    case.add(
        "Материалы/фрагмент.xml", broken, "UNKNOWN", "application/xml",
        expected_parse="UNREADABLE", expected_parse_issue="PARSE_ERROR",
    )
    complete, archive_member = _archive()
    case.add(
        "Архивы/пакет.zip", complete, "ARCHIVE", "application/zip",
        expected_parse="UNSUPPORTED", expected_parse_issue="FORMAT_UNSUPPORTED",
        archive_members=[archive_member],
    )
    case.add(
        "Архивы/фрагмент.zip", complete[:-10], "ARCHIVE", "application/zip",
        expected_parse="UNSUPPORTED", expected_parse_issue="FORMAT_UNSUPPORTED",
        expected_inventory_issue="ZIP_REJECTED",
    )


def _write_new(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as file:
        file.write(data)


def _new_output(output: Path) -> Path:
    output = Path(os.path.abspath(output))
    if output.anchor.startswith("\\\\"):
        raise ValueError("A local output directory is required")
    for directory in reversed(output.parents):
        info = directory.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("Output must be inside an ordinary local directory")
    output.mkdir()
    return output


def generate(output: Path) -> tuple[tuple[str, int, int], ...]:
    """Write all three cases into a new directory and return their counts."""
    root = _new_output(output)
    summary = []
    for size in CASE_SIZES:
        case = _Case(size)
        _individual_documents(case)
        _shared_documents(case)
        _exceptions(case)
        bundle = root / case.case_id
        for relative, payload in case.sources.items():
            _write_new(bundle / "case" / relative, payload)
        truth = json.dumps(case.serialize_truth(), ensure_ascii=False, indent=2)
        _write_new(bundle / "truth.json", (truth + "\n").encode("utf-8"))
        summary.append((case.case_id, size, len(case.sources)))
    return tuple(summary)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate three synthetic vehicle cases")
    parser.add_argument("--output", required=True, type=Path, help="New directory in a local test area")
    args = parser.parse_args(argv)
    try:
        for case_id, vehicles, sources in generate(args.output):
            print(f"{case_id}  vehicles={vehicles}  files={sources}")
    except (OSError, ValueError) as error:
        parser.exit(1, f"Could not generate fixtures: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
