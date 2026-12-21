import unittest
from unittest.mock import patch

from adapters.ocr import recognize_tesseract, tesseract_availability


class OcrTests(unittest.TestCase):
    @patch("adapters.ocr.shutil.which", return_value=None)
    def test_reports_unavailable_without_starting_a_process(self, which):
        result = tesseract_availability()
        self.assertEqual((result.engine, result.status), ("tesseract", "UNAVAILABLE"))

    @patch("adapters.ocr.shutil.which", return_value="tesseract")
    @patch("adapters.ocr.subprocess.run")
    def test_availability_reads_local_version(self, run, which):
        run.return_value.returncode = 0
        run.return_value.stdout = "tesseract 5.3.0\n"
        result = tesseract_availability()
        self.assertEqual((result.status, result.version), ("AVAILABLE", "tesseract 5.3.0"))
        run.assert_called_once()

    @patch("adapters.ocr.shutil.which", return_value="tesseract")
    @patch("adapters.ocr.subprocess.run")
    def test_recognizes_from_stdin_and_never_uses_a_document_path(self, run, which):
        run.return_value.returncode = 0
        run.return_value.stdout = b"VIN: synthetic\n"
        result = recognize_tesseract(b"synthetic-image")
        self.assertEqual(result, "VIN: synthetic\n")
        args = run.call_args.args[0]
        self.assertEqual(args[:2], ["tesseract", "stdin"])
        self.assertEqual(run.call_args.kwargs["input"], b"synthetic-image")

    def test_rejects_invalid_input_parameters(self):
        with self.assertRaises(ValueError):
            recognize_tesseract(b"x", language="rus;rm")
        with self.assertRaises(ValueError):
            recognize_tesseract(b"x", timeout=301)


if __name__ == "__main__":
    unittest.main()
