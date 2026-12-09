"""app.common.redact.scrub：诊断文本脱敏。"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app.common.redact import scrub


class ScrubTests(unittest.TestCase):
    def test_env_secret_value_redacted(self):
        sentinel = "SENTINEL-unit-redact-0123"
        with mock.patch.dict(os.environ, {"UNIT_TEST_API_KEY": sentinel}):
            out = scrub(f"upstream auth failed: {sentinel} retry")
        self.assertNotIn(sentinel, out)
        self.assertIn("***", out)
        self.assertIn("retry", out)

    def test_short_env_value_not_redacted(self):
        # 短于 4 字符的疑似密钥值不脱敏，避免误伤普通文本
        with mock.patch.dict(os.environ, {"UNIT_TEST_API_KEY": "ab"}):
            self.assertEqual(scrub("value is ab cd"), "value is ab cd")

    def test_bearer_and_url_credentials(self):
        out = scrub("Authorization: Bearer abcdef123456")
        self.assertNotIn("abcdef123456", out)
        out = scrub("dial https://user:passw0rd@db.example/db")
        self.assertNotIn("passw0rd", out)
        self.assertIn("https://***@", out)

    def test_query_secret_params(self):
        out = scrub("GET /x?api_key=k3yvalue99&access_token=tok12345&ok=1")
        self.assertNotIn("k3yvalue99", out)
        self.assertNotIn("tok12345", out)
        self.assertIn("ok=1", out)

    def test_empty_and_none(self):
        self.assertEqual(scrub(""), "")
        self.assertEqual(scrub(None), "")


if __name__ == "__main__":
    unittest.main()
