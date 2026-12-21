import hashlib
import io
import unittest
from unittest.mock import patch

from adapters.pdf_split import split_pdf_pages
from adapters._parse_common import ParseFailure


def _pdf(page_count=2):
    from pypdf import PdfWriter

    output = io.BytesIO()
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=200, height=200)
    writer.write(output)
    return output.getvalue()


class PdfSplitTests(unittest.TestCase):
    @patch("adapters.pdf_split.pdf_version", return_value="7.4.0")
    def test_splits_pages_and_keeps_source_hash_and_page_map(self, version):
        source = _pdf()
        result = split_pdf_pages(source)
        self.assertEqual(result.status, "SPLIT")
        self.assertEqual(result.source_sha256, hashlib.sha256(source).hexdigest())
        self.assertEqual([(item.output_index, item.source_page) for item in result.page_map], [(1, 1), (2, 2)])
        self.assertEqual([item.source_page for item in result.pages], [1, 2])
        self.assertTrue(all(item.data.startswith(b"%PDF-") for item in result.pages))
        self.assertEqual(hashlib.sha256(source).hexdigest(), result.source_sha256)

    def test_rejects_changed_input_and_invalid_pdf(self):
        result = split_pdf_pages(b"bad", expected_sha256="0" * 64)
        self.assertEqual(result.issues[0][0], "ENTRY_CHANGED")
        with patch("adapters.pdf_split.pdf_version", return_value="7.4.0"):
            malformed = split_pdf_pages(b"%PDF-not-valid")
        self.assertEqual(malformed.status, "UNREADABLE")

    @patch("adapters.pdf_split.pdf_version", side_effect=ParseFailure("ADAPTER_UNAVAILABLE", "missing"))
    def test_reports_unavailable_adapter(self, version):
        result = split_pdf_pages(b"%PDF-1.7")
        self.assertEqual(result.status, "UNSUPPORTED")
        self.assertEqual(result.issues[0][0], "ADAPTER_UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
