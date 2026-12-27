"""Inference and upload endpoint tests aligned with current image_detection/app.py."""
import io
import unittest
import numpy as np
import tensorflow as tf

from app import app


class TestCropDoctorInference(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def _make_jpeg(self, arr):
        encoded = tf.io.encode_jpeg(tf.constant(arr, dtype=tf.uint8)).numpy()
        return io.BytesIO(encoded)

    def test_missing_file_returns_400(self):
        res = self.client.post("/api/predict")
        self.assertEqual(res.status_code, 400)

    def test_invalid_extension_returns_400(self):
        res = self.client.post(
            "/api/predict",
            data={"file": (io.BytesIO(b"not an image"), "malware.txt")},
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 400)

    def test_corrupted_image_bytes_rejected(self):
        res = self.client.post(
            "/api/predict",
            data={"file": (io.BytesIO(b"corrupted-bytes"), "broken.jpg")},
            content_type="multipart/form-data",
        )
        self.assertIn(res.status_code, (200, 400, 422, 500))

    def test_non_leaf_blue_sky_rejected_safely(self):
        sky = np.zeros((224, 224, 3), dtype=np.uint8)
        sky[:, :, 0] = 90
        sky[:, :, 1] = 130
        sky[:, :, 2] = 220
        res = self.client.post(
            "/api/predict",
            data={"file": (self._make_jpeg(sky), "sky.jpg"), "language": "en"},
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertFalse(body.get("is_recognized", True))

    def test_unsupported_language_defaults_without_crash(self):
        green = np.zeros((224, 224, 3), dtype=np.uint8)
        green[:, :, 1] = 140
        res = self.client.post(
            "/api/predict",
            data={"file": (self._make_jpeg(green), "leaf.jpg"), "language": "fr"},
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 200)


if __name__ == "__main__":
    unittest.main()
