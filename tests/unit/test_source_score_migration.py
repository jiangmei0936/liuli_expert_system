"""来源分数数据模型迁移测试：score_items.source/subject 列 + source_scores/source_score_conflicts 表。

每个用例都在独立临时库上跑 init_db()，绝不触碰真实 app.db。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app import db as dbm


class SourceScoreMigrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._orig = dbm.DB_PATH
        dbm.DB_PATH = Path(self._tmp.name) / "test.db"
        dbm.init_db()

    def tearDown(self):
        dbm.DB_PATH = self._orig

    def _tables(self):
        with dbm.db_session() as c:
            return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def _cols(self, table):
        with dbm.db_session() as c:
            return {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}

    def test_score_items_has_source_and_subject(self):
        cols = self._cols("score_items")
        self.assertIn("source", cols, "score_items 缺少 source 列")
        self.assertIn("subject", cols, "score_items 缺少 subject 列")

    def test_source_score_tables_exist(self):
        tables = self._tables()
        self.assertIn("source_scores", tables, "缺少 source_scores 表")
        self.assertIn("source_score_conflicts", tables, "缺少 source_score_conflicts 表")

    def test_source_scores_columns(self):
        cols = self._cols("source_scores")
        self.assertIn("image_id", cols)
        self.assertIn("scorer", cols)
        self.assertIn("score_band", cols)

    def test_source_scores_unique_key_enforced(self):
        # 同图同评分者只能一条：主键 (image_id, scorer) 生效
        with dbm.db_session() as c:
            c.execute(
                "INSERT INTO score_items "
                "(id,batch_date,relpath,original_name,status,created_at,updated_at) "
                "VALUES ('i1','2026-12-11','a.jpg','a.jpg','ready','t','t')"
            )
            c.execute(
                "INSERT INTO source_scores (image_id,scorer,score_band) "
                "VALUES ('i1','模拟联考','75-79')"
            )
        with dbm.db_session() as c:
            with self.assertRaises(Exception):
                c.execute(
                    "INSERT INTO source_scores (image_id,scorer,score_band) "
                    "VALUES ('i1','模拟联考','80-84')"
                )


if __name__ == "__main__":
    unittest.main()
