import json
import unittest
from dataclasses import replace

from core.models import (
    Asset,
    Check,
    CheckStatus,
    Document,
    Evidence,
    EvidenceStatus,
    Exception as CaseException,
    Manifest,
    PageRef,
    Region,
    SourceFile,
    SourceLocation,
)


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.source = SourceFile("case-test", r"Папка\реестр.pdf", "a" * 64, "application/pdf")
        self.copy = replace(self.source, relative_path="копия.pdf")
        self.document = Document(
            (self.source.id,), "SYNTHETIC", "classifier-1",
            (PageRef(self.source.id, 3), PageRef(self.source.id, 1)),
        )
        self.evidence = Evidence(
            self.document.id, "inventory_number",
            SourceLocation(self.source.id, page=3, region=Region(0, 5, 25, 10)),
            "OCR", "extractor-1", original=" 00042 ", normalized="00042",
            alternatives=("00047",), status=EvidenceStatus.EXTRACTED,
        )
        self.asset = Asset(
            "case-test", "asset-1", "VEHICLE",
            document_ids=(self.document.id,), evidence_ids=(self.evidence.id,),
        )
        self.check = Check(
            "case-test", "demo-rule", "1", self.asset.id, evidence_ids=(self.evidence.id,),
        )
        self.issue = CaseException(
            "case-test", "REVIEW", "issue-1", "Synthetic issue",
            source_ids=(self.source.id,), check_ids=(self.check.id,),
        )
        self.manifest = Manifest(
            "case-test", "pipeline-1", (self.source, self.copy), (self.document,),
            (self.evidence,), (self.asset,), (self.check,), (self.issue,),
        )

    def test_roundtrip_preserves_page_order_provenance_and_text_identifiers(self):
        text = self.manifest.to_json()
        self.assertIn("Папка/реестр.pdf", text)
        decoded = Manifest.from_json(text)
        self.assertEqual(decoded, self.manifest)
        self.assertEqual(decoded.to_json(), text)
        self.assertEqual([page.page for page in decoded.documents[0].pages], [3, 1])
        self.assertEqual(decoded.evidence[0].original, " 00042 ")
        self.assertEqual(decoded.evidence[0].normalized, "00042")
        self.assertEqual(decoded.evidence[0].location.region, Region(0, 5, 25, 10))
        self.assertIs(decoded.evidence[0].status, EvidenceStatus.EXTRACTED)
        self.assertIs(decoded.checks[0].status, CheckStatus.UNKNOWN)

    def test_source_identity_uses_case_path_and_sha256(self):
        same = replace(self.source, relative_path="Папка/реестр.pdf", sha256="A" * 64)
        self.assertEqual(same, self.source)
        self.assertNotEqual(self.source.id, self.copy.id)
        self.assertNotEqual(self.source.id, replace(self.source, sha256="b" * 64).id)
        self.assertNotEqual(self.source.id, replace(self.source, case_id="other-case").id)

    def test_manifest_identity_is_order_independent_and_tracks_snapshot_changes(self):
        same = replace(self.manifest, source_files=self.manifest.source_files[::-1])
        self.assertEqual(same.id, self.manifest.id)
        self.assertEqual(same.to_json(), self.manifest.to_json())
        edited = replace(self.evidence, status=EvidenceStatus.CONFIRMED)
        self.assertEqual(edited.id, self.evidence.id)
        self.assertNotEqual(replace(self.manifest, evidence=(edited,)).id, self.manifest.id)
        other_order = replace(self.document, pages=self.document.pages[::-1])
        self.assertNotEqual(other_order.id, self.document.id)

    def test_rejects_unscoped_or_missing_links(self):
        foreign = replace(self.copy, case_id="other")
        with self.assertRaisesRegex(ValueError, "another case"):
            replace(self.manifest, source_files=(*self.manifest.source_files, foreign))
        with self.assertRaisesRegex(ValueError, "Document"):
            replace(self.manifest, source_files=(self.copy,))
        with self.assertRaisesRegex(ValueError, "Evidence page"):
            evidence = replace(self.evidence, location=SourceLocation(self.source.id, page=2))
            replace(self.manifest, evidence=(evidence,))
        with self.assertRaisesRegex(ValueError, "Asset evidence documents"):
            replace(self.manifest, assets=(replace(self.asset, document_ids=()),))
        with self.assertRaisesRegex(ValueError, "Duplicate record ID"):
            replace(self.manifest, source_files=(self.source, self.source))

    def test_source_metadata_validation(self):
        for path in (r"D:\real.pdf", r"\\server\share\real.pdf", "../other.txt", "a/.. /other.txt", ""):
            with self.subTest(path=path), self.assertRaises(ValueError):
                replace(self.source, relative_path=path)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            replace(self.source, sha256="not a hash")
        with self.assertRaisesRegex(ValueError, "sheet"):
            SourceLocation(self.source.id, cell="A1")

    def test_rejects_edited_ids_and_invalid_schema(self):
        for field, value, message in (
            ("schema_version", 2, "schema version"),
            ("schema_version", True, "schema version"),
            ("id", "forged", "does not match"),
            ("documents", {}, "must be an array"),
            ("unknown_key", "ignored", "unexpected or missing fields"),
        ):
            with self.subTest(field=field, value=value):
                encoded = json.loads(self.manifest.to_json())
                encoded[field] = value
                with self.assertRaisesRegex(ValueError, message):
                    Manifest.from_json(json.dumps(encoded))
        encoded = json.loads(self.manifest.to_json())
        encoded["source_files"][0]["id"] = "forged"
        with self.assertRaisesRegex(ValueError, "source_files.*id does not match"):
            Manifest.from_json(json.dumps(encoded))
        encoded = json.loads(self.manifest.to_json())
        encoded["evidence"][0]["normalized"] = "00043"
        with self.assertRaisesRegex(ValueError, "manifest.id does not match"):
            Manifest.from_json(json.dumps(encoded))
        with self.assertRaisesRegex(ValueError, "Duplicate key"):
            Manifest.from_json('{"schema_version": 1, "schema_version": 1}')

    def test_rejects_invalid_nested_status_and_type(self):
        encoded = json.loads(self.manifest.to_json())
        encoded["checks"][0]["status"] = "SUCCESS"
        with self.assertRaisesRegex(ValueError, "unknown status"):
            Manifest.from_json(json.dumps(encoded))
        encoded = json.loads(self.manifest.to_json())
        encoded["documents"][0]["pages"][0]["page"] = True
        with self.assertRaisesRegex(ValueError, "page has an unexpected type"):
            Manifest.from_json(json.dumps(encoded))
