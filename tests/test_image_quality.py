import io
import unittest

from core.image_quality import ImageRenderError, render_image


class ImageQualityTests(unittest.TestCase):
    @staticmethod
    def _image_bytes():
        from PIL import Image

        image = Image.new("L", (20, 10), 80)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()

    def test_renders_only_a_derived_copy_and_reports_operations(self):
        source = self._image_bytes()
        rendered = render_image(source, rotate=90, contrast=1.4, deskew=2.0)
        self.assertEqual(rendered.media_type, "image/png")
        self.assertGreaterEqual(rendered.quality.width, 10)
        self.assertGreaterEqual(rendered.quality.height, 20)
        self.assertEqual(rendered.operations, ("rotate:90", "deskew:2", "contrast:1.4"))
        self.assertEqual(source, self._image_bytes())
        self.assertNotEqual(rendered.data, source)

    def test_rejects_unbounded_requests_and_invalid_data(self):
        for kwargs in ({"rotate": 45}, {"contrast": 3.0}, {"deskew": 16.0}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ImageRenderError):
                    render_image(self._image_bytes(), **kwargs)
        with self.assertRaises(ImageRenderError):
            render_image(b"not an image")


if __name__ == "__main__":
    unittest.main()
