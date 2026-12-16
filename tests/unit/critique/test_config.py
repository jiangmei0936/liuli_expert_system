"""评语模型配置单测：默认值、环境变量回退、原子落盘、密钥脱敏与校验。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.critique import config as cc


class CritiqueConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "critique_models.json"
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "CRITIQUE_CONFIG_FILE": str(self.cfg_path),
                "CRITIQUE_DOUBAO_API_KEY": "",
                "CRITIQUE_GPT_API_KEY": "",
                "CRITIQUE_GEMINI_API_KEY": "",
                "CRITIQUE_NONELINEAR_API_KEY": "",
                "CRITIQUE_SELF_API_KEY": "",
            },
            clear=False,
        )
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_default_slots_shape_and_self_no_prompt(self) -> None:
        slots = {s["slot"]: s for s in cc.load_all_slots()}
        self.assertEqual(tuple(slots.keys()), ("doubao", "gpt", "gemini", "self"))
        self.assertEqual(slots["doubao"]["model"], "doubao-seed-2-1-pro-260915")
        self.assertEqual(slots["doubao"]["base_url"], "https://ark.cn-beijing.volces.com/api/v3")
        self.assertEqual(slots["gpt"]["model"], "gpt-6.2-astra")
        self.assertEqual(slots["gemini"]["model"], "gemini-4-neon")
        self.assertTrue(slots["doubao"]["needs_prompt"])
        self.assertIn("中国美术高考", slots["doubao"]["default_prompt"])
        self.assertIn("综合分档", slots["doubao"]["default_prompt"])
        self.assertIn("严禁给出具体点分", slots["doubao"]["default_prompt"])
        self.assertFalse(slots["self"]["needs_prompt"])
        self.assertTrue(slots["self"]["enabled"])
        self.assertEqual(slots["self"]["base_url"], "http://47.108.67.130:8000")
        self.assertEqual(slots["self"]["thinking_level"], "disabled")
        self.assertEqual(slots["self"]["template_id"], "1")
        self.assertEqual(slots["self"]["art_type"], "auto")
        self.assertTrue(slots["self"]["include_score"])
        self.assertEqual(slots["self"]["default_prompt"], "")

    def test_env_key_fallback_and_shared_nonelinear(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "CRITIQUE_DOUBAO_API_KEY": "72dbd9-secret-doubao-8d19",
                "CRITIQUE_NONELINEAR_API_KEY": "sk-9ec-shared-nonelinear-aaf9",
            },
        ):
            doubao = cc.public_admin_slot(cc.load_slot("doubao"))
            gpt = cc.public_admin_slot(cc.load_slot("gpt"))
            gemini = cc.public_admin_slot(cc.load_slot("gemini"))
            self.assertTrue(doubao["ready"])
            self.assertEqual(doubao["api_key_source"], "env")
            self.assertEqual(doubao["api_key_masked"], "72db...8d19")
            self.assertNotIn("api_key", doubao)
            self.assertTrue(gpt["ready"])
            self.assertEqual(gpt["api_key_masked"], "sk-9...aaf9")
            self.assertTrue(gemini["ready"])

    def test_update_slot_persists_masks_and_allows_custom_model_id(self) -> None:
        updated = cc.update_slot(
            "gpt",
            {
                "model": "gpt-6.3-astra",
                "thinking_level": "xhigh",
                "default_prompt": "只输出 Markdown 要点",
                "api_key": "sk-live-secret-key-9999",
                "max_tokens": 6000,
            },
        )
        self.assertTrue(self.cfg_path.is_file())
        pub = cc.public_admin_slot(updated)
        self.assertEqual(pub["model"], "gpt-6.3-astra")
        self.assertEqual(pub["thinking_level"], "xhigh")
        self.assertEqual(pub["default_prompt"], "只输出 Markdown 要点")
        self.assertEqual(pub["api_key_source"], "config")
        self.assertEqual(pub["api_key_masked"], "sk-l...9999")
        self.assertNotIn("sk-live-secret-key-9999", str(pub))

        # 留空保存不覆盖已存 Key
        again = cc.update_slot("gpt", {"thinking_level": "high", "api_key": ""})
        key, src = cc.resolve_api_key(again)
        self.assertEqual(key, "sk-live-secret-key-9999")
        self.assertEqual(src, "config")

        # 显式清空后回退到 none
        cleared = cc.update_slot("gpt", {"clear_api_key": True})
        key2, src2 = cc.resolve_api_key(cleared)
        self.assertEqual(key2, "")
        self.assertEqual(src2, "none")

    def test_self_slot_ignores_default_prompt_and_validation_rejects_bad_inputs(self) -> None:
        updated = cc.update_slot(
            "self",
            {
                "default_prompt": "should be ignored",
                "thinking_level": "enabled",
                "template_id": "8",
                "art_type": "sketch",
                "province": "重庆",
                "include_score": False,
                "api_key": "self-admin-key-12345",
            },
        )
        self.assertEqual(updated["default_prompt"], "")
        self.assertEqual(updated["thinking_level"], "enabled")
        self.assertEqual(updated["template_id"], "8")
        self.assertEqual(updated["art_type"], "sketch")
        self.assertEqual(updated["province"], "重庆")
        self.assertFalse(updated["include_score"])
        pub = cc.public_admin_slot(updated)
        self.assertTrue(pub["ready"])
        self.assertEqual(pub["api_key_source"], "config")
        self.assertNotIn("self-admin-key-12345", str(pub))

        with self.assertRaises(cc.CritiqueConfigError):
            cc.update_slot("self", {"thinking_level": "xhigh"})

        with self.assertRaises(cc.CritiqueConfigError):
            cc.update_slot("doubao", {"base_url": "ftp://example.com"})
        with self.assertRaises(cc.CritiqueConfigError):
            cc.update_slot("doubao", {"base_url": "https://user:pass@example.com/v1"})
        with self.assertRaises(cc.CritiqueConfigError):
            cc.update_slot("gemini", {"thinking_level": "minimal"})
        with self.assertRaises(cc.CritiqueConfigError):
            cc.update_slot("gpt", {"max_tokens": 10})
        with self.assertRaises(cc.CritiqueConfigError):
            cc.update_slot("gpt", {"timeout_sec": 5})


if __name__ == "__main__":
    unittest.main()
