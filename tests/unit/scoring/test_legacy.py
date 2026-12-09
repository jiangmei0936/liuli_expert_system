"""app.scoring.legacy.parse_band_from_text：历史档位兜底解析。"""

from __future__ import annotations

import unittest

from app.scoring.legacy import REC_MARKER, parse_band_from_text


class ParseBandTests(unittest.TestCase):
    def test_bold_band_line(self):
        self.assertEqual(
            parse_band_from_text("总评：**85-89分（优秀档）** 继续保持"),
            ("85-89", "优秀"),
        )

    def test_band_line_missing_closing_bold(self):
        # 线上偶发漏掉闭合 **，仍应解析
        self.assertEqual(
            parse_band_from_text("总评：**80-84分（良好档）"),
            ("80-84", "良好"),
        )

    def test_json_label(self):
        self.assertEqual(
            parse_band_from_text('{"score_band": "85-89"}'),
            ("85-89", ""),
        )

    def test_irrelevant_text_returns_none(self):
        self.assertIsNone(parse_band_from_text("这幅画很不错，继续努力。"))
        self.assertIsNone(parse_band_from_text(""))

    def test_rec_marker_unchanged(self):
        self.assertEqual(REC_MARKER, "<<<REC_RESULT_RAW_JSON>>>")


if __name__ == "__main__":
    unittest.main()
