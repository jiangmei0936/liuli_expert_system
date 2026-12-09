"""反馈核实图片服务：缩略图派生、像素上限前置拦截、坏图拒绝（临时图，不碰正式资产）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image
from fastapi import HTTPException

from app.training import adjudication, feedback_media


class _Harness:
    """临时数据根 + 一张真实小图；input_path 只允许数据目录内的相对路径。"""

    def __init__(self, test: unittest.TestCase):
        self.tmp = tempfile.TemporaryDirectory(prefix="liuli-fbmedia-")
        test.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "scores").mkdir(parents=True)
        Image.new("RGB", (64, 48), (10, 20, 30)).save(root / "scores" / "pic.png")
        patcher = mock.patch.object(adjudication, "DATA_DIR", root)
        patcher.start()
        test.addCleanup(patcher.stop)
        self.feedback = {"input_relpath": "scores/pic.png"}


class FeedbackMediaTests(unittest.TestCase):
    def setUp(self):
        self.h = _Harness(self)

    def test_thumbnail_derives_jpeg(self):
        response = feedback_media.feedback_image(self.h.feedback, thumbnail=True)
        self.assertEqual(response.body[:2], b"\xff\xd8")  # JPEG SOI
        self.assertEqual(response.media_type, "image/jpeg")
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_original_passthrough_headers(self):
        response = feedback_media.feedback_image(self.h.feedback, thumbnail=False)
        self.assertEqual(response.media_type, "image/png")
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")

    def test_oversized_header_rejected_before_decode(self):
        fake = mock.Mock()
        fake.width, fake.height = 12000, 10000  # 120M 像素，超出 100M 上限
        with mock.patch.object(feedback_media.Image, "open", return_value=fake):
            with self.assertRaises(HTTPException) as ctx:
                feedback_media.feedback_image(self.h.feedback, thumbnail=True)
        self.assertEqual(ctx.exception.status_code, 413)
        fake.load.assert_not_called()  # 解码前已按头部尺寸拦截

    def test_undecodable_rejected_400(self):
        with mock.patch.object(
            feedback_media.Image, "open", side_effect=OSError("truncated file")
        ):
            with self.assertRaises(HTTPException) as ctx:
                feedback_media.feedback_image(self.h.feedback, thumbnail=False)
        self.assertEqual(ctx.exception.status_code, 400)

    def test_outside_allowed_dirs_rejected(self):
        with self.assertRaises(HTTPException) as ctx:
            feedback_media.feedback_image({"input_relpath": "private/x.png"}, True)
        self.assertEqual(ctx.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
