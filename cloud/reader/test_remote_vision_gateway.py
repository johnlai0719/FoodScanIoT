"""Run in AIStack's existing .venv-transformers, without loading model weights."""
import base64
import io
import hashlib
import threading
import unittest
from unittest.mock import Mock

from PIL import Image
from pydantic import ValidationError
from remote_vision_gateway import NutritionLabel, Reader, normalize_list_label


class GatewayTests(unittest.TestCase):
    def test_list_only_keeps_compound_items_and_empty_raw_unknown(self):
        items = ["乳化劑(脂肪酸甘油酯、卵磷脂)", "鹽"]
        label = normalize_list_label({"is_food_label": True, "ingredients_list": items})
        self.assertEqual(label["ingredients_list"], items)
        self.assertEqual(label["ingredients_raw"], "、".join(items))
        empty = normalize_list_label({"is_food_label": False, "ingredients_list": []})
        self.assertIsNone(empty["ingredients_raw"])

    def test_list_only_rejects_missing_list_and_duplicate_raw_generation(self):
        for value in ({"is_food_label": True}, {"is_food_label": True,
                "ingredients_list": ["鹽"], "ingredients_raw": "鹽"}):
            with self.assertRaises(ValidationError):
                normalize_list_label(value)

    def test_list_only_marks_compatibility_text_as_reconstructed(self):
        reader = Reader.__new__(Reader)
        reader.parallel, reader.device, reader.text_prompt = True, "cpu", "test"
        reader.ingredients_mode = "list_only"
        reader.model_name = lambda: "test"
        reader.generate = lambda *args: ({"is_food_label": True, "ingredients_list": ["鹽", "糖"]}, {})
        reader.read_nutrition = lambda *args: (NutritionLabel(), {}, 1, 0.1)
        result = reader.read(self.sample_request())
        self.assertEqual(result["ingredients_raw"], "鹽、糖")
        self.assertTrue(result["_meta"]["ingredients_raw_is_reconstructed"])
        self.assertEqual(result["_meta"]["ingredients_mode"], "list_only")

    def sample_request(self):
        buffer = io.BytesIO()
        Image.new("RGB", (20, 20)).save(buffer, format="PNG")
        raw = buffer.getvalue()
        return {"label_images": [base64.b64encode(raw).decode()], "ocr_results": [
            {"image_sha256": hashlib.sha256(raw).hexdigest(), "text": "食品"}]}

    def test_branches_overlap_and_keep_complete_nutrition(self):
        reader = Reader.__new__(Reader)
        reader.parallel, reader.device, reader.text_prompt = True, "cpu", "test"
        reader.ingredients_mode = "raw_and_list"
        reader.model_name = lambda: "test"
        started = threading.Event()
        def nutrition(decoded):
            started.set()
            return NutritionLabel.model_validate({"nutrition": {"protein": 0}}), {}, 1, 0.1
        def generate(content, limit):
            self.assertTrue(started.wait(1), "Nutrition branch must start before text completes")
            return {"is_food_label": True}, {}
        reader.generate, reader.read_nutrition = generate, nutrition
        result = reader.read(self.sample_request())
        self.assertEqual(result["nutrition"]["protein"], 0)
        self.assertIsNone(result["nutrition"]["fiber"])

    def test_non_food_discards_speculative_nutrition_failure(self):
        reader = Reader.__new__(Reader)
        reader.parallel, reader.device, reader.text_prompt = True, "cpu", "test"
        reader.ingredients_mode = "raw_and_list"
        reader.model_name = lambda: "test"
        reader.generate = lambda *args: ({"is_food_label": False}, {})
        reader.read_nutrition = Mock(side_effect=RuntimeError("not a nutrition table"))
        result = reader.read(self.sample_request())
        self.assertFalse(result["is_food_label"])
        self.assertIsNone(result["nutrition"]["protein"])

    def test_nutrition_keeps_zero_and_missing_distinct(self):
        result = NutritionLabel.model_validate({"nutrition": {"protein": 0}}).model_dump()
        self.assertEqual(result["nutrition"]["protein"], 0)
        self.assertIsNone(result["nutrition"]["fiber"])
        with self.assertRaises(ValidationError):
            NutritionLabel.model_validate({"nutrition": {"sodium": -1}})

    def test_food_nutrition_failure_is_not_success(self):
        reader = Reader.__new__(Reader)
        reader.parallel, reader.device, reader.text_prompt = True, "cpu", "test"
        reader.ingredients_mode = "raw_and_list"
        reader.model_name = lambda: "test"
        reader.generate = lambda *args: ({"is_food_label": True}, {})
        reader.read_nutrition = Mock(side_effect=RuntimeError("inference failed"))
        with self.assertRaisesRegex(RuntimeError, "inference failed"):
            reader.read(self.sample_request())

    def test_mismatched_ocr_rejected_before_model_call(self):
        buffer = io.BytesIO()
        Image.new("RGB", (20, 20)).save(buffer, format="PNG")
        reader = Reader.__new__(Reader)
        reader.generate = Mock()
        with self.assertRaisesRegex(ValueError, "association"):
            reader.read({"label_images": [base64.b64encode(buffer.getvalue()).decode()],
                         "ocr_results": [{"image_sha256": "wrong", "text": "食品"}]})
        reader.generate.assert_not_called()

    def test_bad_request_rejected_before_model_call(self):
        reader = Reader.__new__(Reader)
        for value in ([], {}, {"label_images": [], "ocr_results": []}):
            with self.assertRaises(ValueError):
                reader.read(value)


if __name__ == "__main__":
    unittest.main()
