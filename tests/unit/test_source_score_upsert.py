"""来源分写入测试：create_score_item 写 source/subject + upsert_source_score 去重/冲突。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app import db as dbm


class SourceScoreUpsertTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._orig = dbm.DB_PATH
        dbm.DB_PATH = Path(self._tmp.name) / "test.db"
        dbm.init_db()
        self.item = dbm.create_score_item(
            batch_date="2026-12-11",
            relpath="a.jpg",
            original_name="a.jpg",
            uploader_user_id="admin",
            source="作业",
            subject="素描",
        )

    def tearDown(self):
        dbm.DB_PATH = self._orig

    def test_create_score_item_writes_source_and_subject(self):
        with dbm.db_session() as c:
            row = c.execute(
                "SELECT source, subject FROM score_items WHERE id=?", (self.item["id"],)
            ).fetchone()
        self.assertEqual(row["source"], "作业")
        self.assertEqual(row["subject"], "素描")

    def test_upsert_insert_then_skip_then_conflict(self):
        self.assertEqual(dbm.upsert_source_score(self.item["id"], "模拟联考", "75-79"), "inserted")
        self.assertEqual(dbm.upsert_source_score(self.item["id"], "模拟联考", "75-79"), "skipped")
        self.assertEqual(dbm.upsert_source_score(self.item["id"], "模拟联考", "80-84"), "conflict")

    def test_different_scorer_is_separate_row(self):
        dbm.upsert_source_score(self.item["id"], "模拟联考", "75-79")
        self.assertEqual(dbm.upsert_source_score(self.item["id"], "徐澜", "80-84"), "inserted")

    def test_conflict_keeps_old_band_and_logs(self):
        dbm.upsert_source_score(self.item["id"], "模拟联考", "75-79")
        dbm.upsert_source_score(self.item["id"], "模拟联考", "80-84")
        with dbm.db_session() as c:
            kept = c.execute(
                "SELECT score_band FROM source_scores WHERE image_id=? AND scorer=?",
                (self.item["id"], "模拟联考"),
            ).fetchone()
            conf = c.execute(
                "SELECT old_band, new_band FROM source_score_conflicts WHERE image_id=?",
                (self.item["id"],),
            ).fetchone()
        self.assertEqual(kept["score_band"], "75-79")  # 旧分先到先得
        self.assertEqual((conf["old_band"], conf["new_band"]), ("75-79", "80-84"))


if __name__ == "__main__":
    unittest.main()
