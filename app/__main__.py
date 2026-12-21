import json
import sys
from argparse import ArgumentParser
from dataclasses import asdict

from adapters.case_access import UnsafeCasePath, open_case
from adapters.document_parse import parse_case_file
from adapters.grouping_case import plan_case
from adapters.publish_case import publish_plan
from adapters.inventory import UNKNOWN_FORMAT, scan_case
from adapters.vehicle_case import link_case
from adapters.zip_access import ZipRejected, inspect_zip
from core.classification import classify_parsed
from core.vehicle_extraction import extract_parsed
from ui.grouping_report import render_grouping_plan
from ui.exception_report import render_exception_queue, review_template
from core.models import Manifest
from core.review import ReviewSet
from core.export import cards_html, registry_csv, registry_json
from core.reconciliation import reconcile_field

from .diagnostics import collect_diagnostics, render_html


def _zip_inspect(root: str, relative: str) -> int:
    try:
        with open_case(root) as case, case.open_file(relative) as source:
            members = inspect_zip(source)
    except ZipRejected as error:
        result = {"status": "REJECTED", "reason": str(error)}
    except (OSError, UnsafeCasePath, NotImplementedError):
        result = {"status": "UNREADABLE", "reason": "Could not read the selected archive"}
    else:
        result = {"status": "VERIFIED", "members": [asdict(member) for member in members]}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result["status"] != "VERIFIED")


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(prog="python -m app", description="Validation Pro")
    commands = parser.add_subparsers(dest="command", required=True)
    diagnose = commands.add_parser("diagnose", help="Inspect the local Python environment")
    diagnose.add_argument(
        "--format", choices=("text", "html"), default="text",
        help="Output format (default: text)",
    )
    scan = commands.add_parser("scan", help="Inventory one Windows case directory")
    scan.add_argument("root", help="Absolute case directory path")
    scan.add_argument("--case-id", required=True, help="Stable case ID for repeated scans")
    link = commands.add_parser("link", help="Link one case's documents to vehicles by exact VIN")
    link.add_argument("root", help="Absolute case directory path")
    link.add_argument("--case-id", required=True, help="Stable case ID for repeated scans")
    plan = commands.add_parser("plan", help="Preview a grouped result package without writing to the case")
    plan.add_argument("root", help="Absolute case directory path")
    plan.add_argument("--case-id", required=True, help="Stable case ID for repeated scans")
    plan.add_argument("--format", choices=("json", "html"), default="json", help="Preview format")
    publish = commands.add_parser("publish", help="Publish a confirmed ready grouping plan")
    publish.add_argument("root", help="Absolute case directory path")
    publish.add_argument("--case-id", required=True, help="Stable case ID")
    publish.add_argument("--plan-id", required=True, help="Explicit plan ID confirmation")
    review = commands.add_parser("review", help="Render or validate a manual exception review")
    review.add_argument("manifest", help="Path to a manifest JSON file")
    review.add_argument("--format", choices=("json", "html"), default="html")
    review.add_argument("--decisions", help="Path to an imported review decision JSON")
    export = commands.add_parser("export", help="Export manifest cards or registry")
    export.add_argument("manifest", help="Path to a manifest JSON file")
    export.add_argument("--format", choices=("csv", "json", "html"), default="json")
    reconcile = commands.add_parser("reconcile", help="Reconcile one field across manifest evidence")
    reconcile.add_argument("manifest", help="Path to a manifest JSON file")
    reconcile.add_argument("--field", required=True, help="Evidence field name")
    reconcile.add_argument("--draft", action="store_true", help="Print a manager request draft")
    archive = commands.add_parser("zip-inspect", help="Verify and list members of a ZIP in a case")
    archive.add_argument("root", help="Absolute case directory path")
    archive.add_argument("archive", help="Relative ZIP path in the case")
    document = commands.add_parser("parse", help="Parse one case file and report source locations")
    classify = commands.add_parser("classify", help="Classify one case file by its content")
    extract = commands.add_parser("extract", help="Extract labelled vehicle fields from one case file")
    document_commands = {"parse": document, "classify": classify, "extract": extract}
    for command in document_commands.values():
        command.add_argument("root", help="Absolute case directory path")
        command.add_argument("file", help="Relative path in the case")
        command.add_argument("--case-id", required=True, help="Stable case ID")
    args = parser.parse_args(argv)
    if args.command == "scan":
        if not args.case_id.strip():
            scan.error("--case-id requires a nonempty value")
        manifest = scan_case(args.root, args.case_id)
        print(manifest.to_json())
        return int(any(issue.code != UNKNOWN_FORMAT for issue in manifest.exceptions))
    if args.command == "zip-inspect":
        return _zip_inspect(args.root, args.archive)
    if args.command == "link":
        if not args.case_id.strip():
            link.error("--case-id requires a nonempty value")
        result = link_case(args.root, args.case_id)
        print(result.to_json())
        return int(result.status != "LINKED")
    if args.command == "plan":
        if not args.case_id.strip():
            plan.error("--case-id requires a nonempty value")
        result = plan_case(args.root, args.case_id)
        print(render_grouping_plan(result) if args.format == "html" else result.to_json())
        return int(result.status != "READY")
    if args.command == "publish":
        if not args.case_id.strip():
            publish.error("--case-id requires a nonempty value")
        current = plan_case(args.root, args.case_id)
        result = publish_plan(
            args.root, args.case_id, current, confirmation=args.plan_id,
        )
        print(result.to_json())
        return int(result.status != "PUBLISHED")
    if args.command == "review":
        try:
            manifest = Manifest.from_json(open(args.manifest, encoding="utf-8").read())
            if args.decisions:
                decisions = ReviewSet.from_json(open(args.decisions, encoding="utf-8").read(), manifest)
                print(decisions.to_json())
            elif args.format == "json":
                print(review_template(manifest))
            else:
                print(render_exception_queue(manifest))
            return 0
        except (OSError, ValueError, UnicodeError) as error:
            print(json.dumps({"status": "REJECTED", "reason": str(error)}, ensure_ascii=False))
            return 1
    if args.command == "export":
        try:
            manifest = Manifest.from_json(open(args.manifest, encoding="utf-8").read())
            if args.format == "csv":
                print(registry_csv(manifest), end="")
            elif args.format == "html":
                print(cards_html(manifest))
            else:
                print(registry_json(manifest))
            return 0
        except (OSError, ValueError, UnicodeError) as error:
            print(json.dumps({"status": "REJECTED", "reason": str(error)}, ensure_ascii=False))
            return 1
    if args.command == "reconcile":
        try:
            manifest = Manifest.from_json(open(args.manifest, encoding="utf-8").read())
            result = reconcile_field(manifest, args.field)
            print(result.manager_draft() if args.draft else json.dumps(result.__dict__, ensure_ascii=False, indent=2))
            return int(result.status != "PASS")
        except (OSError, ValueError, UnicodeError) as error:
            print(json.dumps({"status": "REJECTED", "reason": str(error)}, ensure_ascii=False))
            return 1
    if args.command in document_commands:
        if not args.case_id.strip():
            document_commands[args.command].error("--case-id requires a nonempty value")
        parsed = parse_case_file(args.root, args.file, args.case_id)
        if args.command == "classify":
            result = classify_parsed(parsed)
            print(result.to_json())
            return int(result.status != "CLASSIFIED")
        if args.command == "extract":
            result = extract_parsed(parsed)
            print(result.to_json())
            return int(result.status != "EXTRACTED")
        print(parsed.to_json())
        return int(parsed.status not in {"PARSED", "EMPTY"})

    rows = collect_diagnostics()
    if args.format == "html":
        print(render_html(rows))
    else:
        print("Validation Pro diagnostics")
        for label, value in rows:
            print(f"{label}: {value}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
