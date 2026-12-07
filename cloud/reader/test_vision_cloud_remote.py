import base64
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import requests
import vision_cloud_remote as bridge


class BridgeTests(unittest.TestCase):
    def test_ocr_retains_geometry_and_hash(self):
        raw = {"responses": [{"fullTextAnnotation": {"text": "食品", "pages": [
            {"width": 100, "height": 80, "blocks": [{"paragraphs": [{"words": [
                {"symbols": [{"text": "食"}, {"text": "品"}],
                 "boundingBox": {"vertices": [{"x": 2, "y": 3}]}}]}]}]}]}}]}
        result = bridge.extract_ocr(raw, "digest")
        self.assertEqual(result["image_sha256"], "digest")
        self.assertEqual(result["words"][0]["vertices"], [{"x": 2, "y": 3}])
        self.assertEqual(result["text"], "食品")

    def test_provider_error_is_not_empty_label(self):
        with self.assertRaises(RuntimeError):
            bridge.extract_ocr({"responses": [{"error": {"code": 403}}]}, "digest")

    def test_unauthorized_does_not_call_google(self):
        with patch.object(bridge, "SECRET", "test"), patch.object(bridge, "vision") as vision:
            response = TestClient(bridge.app).post("/read", json={"label_images": ["eA=="]})
            self.assertEqual(response.status_code, 401)
            vision.assert_not_called()

    def test_broken_tunnel_does_not_call_google(self):
        with patch.object(bridge, "SECRET", "test"), patch.object(bridge, "vision") as vision, \
                patch.object(bridge.requests, "get", side_effect=requests.ConnectionError):
            response = TestClient(bridge.app).post("/read", headers={"X-API-Key": "test"},
                json={"label_images": ["eA=="]})
            self.assertEqual(response.status_code, 502)
            vision.assert_not_called()

    def test_successful_cache_avoids_second_paid_call(self):
        response = Mock()
        response.json.return_value = {"responses": [{"fullTextAnnotation": {"text": "食品"}}]}
        with tempfile.TemporaryDirectory() as directory, patch.object(bridge, "CACHE", Path(directory)), \
                patch.object(bridge, "credentials", return_value="test"), \
                patch.object(bridge.requests, "post", return_value=response) as post:
            encoded = base64.b64encode(b"test-image").decode()
            first, first_hit = bridge.vision(encoded)
            second, second_hit = bridge.vision(encoded)
            self.assertFalse(first_hit)
            self.assertTrue(second_hit)
            self.assertEqual(first, second)
            self.assertEqual(post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
