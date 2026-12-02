import unittest
from unittest.mock import patch
from io import BytesIO

from PIL import Image

from app.showdown_ocr import read_quest_board


class ShowdownOCRTests(unittest.TestCase):
    def test_extracts_review_only_point_candidates_from_screenshot(self):
        image = Image.new("RGB", (320, 180), "white")
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        with patch("app.showdown_ocr.pytesseract.image_to_string",
                   return_value="Daily quest\nCollect resources 400 points\nAnother quest 1,200"):
            result = read_quest_board(buffer.getvalue())

        self.assertEqual(result["source"], "android_screenshot_ocr")
        self.assertEqual(len(result["quest_line_candidates"]), 2)
        self.assertEqual(result["quest_line_candidates"][0]["point_candidates"], [400])
        self.assertEqual(result["quest_line_candidates"][1]["point_candidates"], [1200])
        self.assertTrue(result["quest_line_candidates"][0]["review_required"])
        self.assertFalse(result["automatic_offer_creation"])
        self.assertIn("Confirm quest names", result["warning"])


if __name__ == "__main__":
    unittest.main()
