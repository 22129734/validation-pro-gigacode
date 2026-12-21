import io
import unittest
from unittest.mock import patch

from adapters.ocr_regions import OcrRegion, repeat_ocr_regions


def _image():
    from PIL import Image

    image = Image.new("RGB", (40, 20), "white")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class OcrRegionTests(unittest.TestCase):
    @patch("adapters.ocr_regions.recognize_tesseract", side_effect=["VIN A", "VIN Б"])
    def test_keeps_multiple_unconfirmed_candidates_per_region(self, recognize):
        result = repeat_ocr_regions(
            _image(), (OcrRegion("vin", 0, 0, 20, 20),), languages=("eng", "rus"),
        )
        self.assertEqual(result.status, "REVIEW")
        self.assertEqual([(item.language, item.text) for item in result.candidates], [("eng", "VIN A"), ("rus", "VIN Б")])
        self.assertEqual(recognize.call_count, 2)
        self.assertEqual(recognize.call_args.kwargs["language"], "rus")

    @patch("adapters.ocr_regions.recognize_tesseract", side_effect=RuntimeError("engine unavailable"))
    def test_out_of_bounds_region_and_engine_failure_remain_review(self, recognize):
        result = repeat_ocr_regions(
            _image(), (OcrRegion("bad", 30, 0, 20, 20), OcrRegion("ok", 0, 0, 10, 10)),
        )
        self.assertEqual(result.status, "REVIEW")
        self.assertEqual({issue[0] for issue in result.issues}, {"REGION_OUT_OF_BOUNDS", "OCR_FAILED"})

    def test_rejects_missing_image_and_excessive_regions(self):
        result = repeat_ocr_regions(b"", (OcrRegion("x", 0, 0, 1, 1),))
        self.assertEqual(result.status, "UNREADABLE")
        result = repeat_ocr_regions(_image(), tuple(OcrRegion(str(i), 0, 0, 1, 1) for i in range(33)))
        self.assertEqual(result.issues[0][0], "REGION_LIMIT")


if __name__ == "__main__":
    unittest.main()
