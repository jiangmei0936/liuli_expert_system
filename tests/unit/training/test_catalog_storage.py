"""基线导入端到端（临时数据根）：prepare+persist、catalog 读、修订、CLI 目录隔离。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from app import db
from app.training import catalog
from app.training.media import image_response, resolve_asset
from contracts.training import LABEL_TO_ID

_IMAGE_BYTES = {}


def _png(path: Path, color: tuple) -> bytes:
    Image.new("RGB", (64, 64), color).save(path, "PNG")
    return path.read_bytes()


def _fixture(root: Path) -> dict:
    """两条清单：一条已分类 expert 软标签，一条未分类 dir_other。"""
    inputs = root / "inputs"
    inputs.mkdir(parents=True)
    img_a, img_b = inputs / "a.png", inputs / "b.png"
    _IMAGE_BYTES["a"] = _png(img_a, (200, 40, 40))
    _IMAGE_BYTES["b"] = _png(img_b, (40, 40, 200))
    rows = [
        {
            "image": str(img_a), "md5": "m-a", "score": 72, "score_band_raw": "70-79",
            "category": "素描头像", "category_raw": "素描头像",
            "label": "70-74", "label_id": 4,
            "source_group": "expert", "src_id": 2, "split": "train",
            "soft": [0, 0, 0, 0.5, 0.5, 0, 0, 0], "weight": 0.7,
        },
        {
            "image": str(img_b), "md5": "m-b", "score": 62, "score_band_raw": "60-64",
            "category": "未分类", "category_raw": "石膏像",
            "label": "60-64", "label_id": 6,
            "source_group": "dir_other", "src_id": 1, "split": "test",
            "soft": [0, 0, 0, 0, 0, 0, 1, 0], "weight": 1.0,
        },
    ]
    manifest = inputs / "manifest.jsonl"
    manifest.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    summary = inputs / "summary.json"
    summary.write_text(json.dumps({
        "label2id": LABEL_TO_ID,
        "args": {"head": "ordinal", "num_heads": 3, "backbone_kind": "naflex"},
    }))
    checkpoint = inputs / "best.pt"
    checkpoint.write_bytes(b"fake-checkpoint-no-torch")
    backbone = inputs / "backbone"
    backbone.mkdir()
    (backbone / "config.json").write_text('{"model_type": "siglip2"}')
    (backbone / "preprocessor_config.json").write_text('{"do_rescale": true}')
    return {
        "manifest": manifest, "summary": summary,
        "checkpoint": checkpoint, "backbone": backbone,
    }


def _import(root: Path):
    from app.training.baseline.persist import persist
    from app.training.baseline.prepare import prepare

    fixture = _fixture(root / "seed")
    data_dir = root / "data"
    bundle = prepare(
        manifest=fixture["manifest"], checkpoint=fixture["checkpoint"],
        backbone=fixture["backbone"], summary=fixture["summary"], data_dir=data_dir,
    )
    result = persist(bundle, actor_id="test-bootstrap")
    return fixture, bundle, result, data_dir


class BaselineImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="liuli-train-store-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # 先改库路径再让 catalog 建表：绝不碰正式库
        self._old_db_path = db.DB_PATH
        db.DB_PATH = self.root / "data" / "app.db"
        self.addCleanup(setattr, db, "DB_PATH", self._old_db_path)
        self.fixture, self.bundle, self.result, self.data_dir = _import(self.root)

    def test_baseline_counts_and_assets(self):
        self.assertFalse(self.result["idempotent"])
        self.assertEqual(self.result["dataset_id"], "B0")
        summary = catalog.summary()
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["unique_images"], 2)
        self.assertEqual(summary["eligible"], 1)  # 未分类样本默认可训练资格为否
        self.assertEqual(summary["category_raw"], {"素描头像": 1, "石膏像": 1})
        # 两张原图按内容哈希复制且字节一致
        assets = {a["relpath"]: a for a in self.bundle["assets"]}
        self.assertEqual(len(assets), 2)
        for relpath, asset in assets.items():
            self.assertTrue(relpath.startswith("training/assets/"))
            copied = (self.data_dir / relpath).read_bytes()
            self.assertIn(copied, _IMAGE_BYTES.values())
        # 原始输入一个字节都不能动
        self.assertEqual((self.fixture["manifest"].parent / "a.png").read_bytes(), _IMAGE_BYTES["a"])
        self.assertEqual((self.fixture["manifest"].parent / "b.png").read_bytes(), _IMAGE_BYTES["b"])

    def test_eligible_filter(self):
        both = catalog.list_samples({}, limit=10)
        self.assertEqual(both["total"], 2)
        eligible = catalog.list_samples({"eligible": True}, limit=10)
        self.assertEqual(eligible["total"], 1)
        ineligible = catalog.list_samples({"eligible": False}, limit=10)
        self.assertEqual(ineligible["total"], 1)
        self.assertEqual(ineligible["items"][0]["category"], "未分类")

    def test_media_serving_and_confinement(self):
        sample_id = self.bundle["samples"][0]["id"]
        asset = catalog.get_asset(sample_id)
        self.assertTrue(asset["relpath"].startswith("training/assets/"))
        original = self.data_dir / asset["relpath"]
        with mock.patch("app.training.media.DATA_DIR", self.data_dir):
            path = resolve_asset(asset["relpath"])
            self.assertEqual(path, original.resolve())
            response = image_response(asset, thumbnail=False)
            self.assertEqual(response.path, original.resolve())
            thumb = image_response(asset, thumbnail=True)
            self.assertTrue(str(thumb.path).endswith(".jpg"))
            Path(thumb.path).stat()
            with self.assertRaises(Exception):  # 越界 relpath 一律拒绝（400）
                resolve_asset("../outside.png")

        # 路由层：唯一管理员 200，未登录 401
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.training import access, routes

        app = FastAPI()
        app.include_router(routes.router)
        client = TestClient(app, raise_server_exceptions=False)
        url = f"/api/admin/training/samples/{sample_id}/image"
        self.assertEqual(client.get(url).status_code, 401)
        with mock.patch("app.training.media.DATA_DIR", self.data_dir), \
             mock.patch.object(access, "require_admin", return_value={"id": 7, "username": "admin"}), \
             mock.patch.object(access, "admin_usernames", return_value={"admin"}):
            self.assertEqual(client.get(url).status_code, 200)
            thumb_response = client.get(url + "?thumbnail=true")
            self.assertEqual(thumb_response.status_code, 200)
            self.assertEqual(thumb_response.headers["content-type"], "image/jpeg")
            self.assertIn("no-store", thumb_response.headers.get("cache-control", ""))

    def test_revision_preserves_soft_and_member_link(self):
        sample = next(s for s in self.bundle["samples"] if s["source_group"] == "expert")
        old_annotation = sample["annotation_id"]
        revised = catalog.revise_sample(
            sample["id"], expected_annotation_id=old_annotation,
            category="色彩静物", label="70-74", point_score=None,
            quality_status="valid", reason="纠正类别", actor_id="7",
        )
        self.assertEqual(revised["revision"], 2)
        self.assertNotEqual(revised["annotation_id"], old_annotation)
        self.assertEqual(revised["category"], "色彩静物")
        self.assertEqual(revised["category_raw"], "素描头像")  # 原始类别保留追溯
        self.assertEqual(revised["soft"], [0, 0, 0, 0.5, 0.5, 0, 0, 0])  # 软目标不被硬编码
        self.assertEqual(revised["weight"], 0.7)
        # B0 成员仍引用修订 1 的冻结标注快照
        dataset = catalog.get_dataset("B0")
        member = next(m for m in dataset["members"] if m["sample_id"] == sample["id"])
        self.assertEqual(member["annotation_id"], old_annotation)
        # 历史里修订 1 原样保留
        self.assertEqual(revised["history"][-1]["revision"], 1)
        # 过期的 expected 标注 -> 409 语义
        with self.assertRaises(catalog.RevisionConflict):
            catalog.revise_sample(
                sample["id"], expected_annotation_id=old_annotation,
                category="色彩静物", label="70-74", point_score=None,
                quality_status="valid", reason="并发修订", actor_id="7",
            )


class MpoFormatTests(unittest.TestCase):
    """原始训练加载按首帧 JPEG 语义读取的 MPO 变体必须进入基线。"""

    def test_two_frame_mpo_imports_as_verbatim_jpeg(self):
        with tempfile.TemporaryDirectory(prefix="liuli-train-mpo-") as tmp:
            root = Path(tmp)
            fixture = _fixture(root / "seed")
            # 把第一条记录的图片换成两帧 MPO，源字节原样保留
            mpo_path = fixture["manifest"].parent / "a.png"
            first = Image.new("RGB", (64, 64), (10, 200, 10))
            first.save(mpo_path, "MPO", save_all=True,
                       append_images=[Image.new("RGB", (64, 64), (200, 10, 10))])
            with Image.open(mpo_path) as probe:
                self.assertEqual(probe.n_frames, 2)
            source_bytes = mpo_path.read_bytes()

            old_db_path = db.DB_PATH
            db.DB_PATH = root / "data" / "app.db"
            try:
                from app.training.baseline.prepare import prepare

                bundle = prepare(
                    manifest=fixture["manifest"], summary=fixture["summary"],
                    checkpoint=fixture["checkpoint"], backbone=fixture["backbone"],
                    data_dir=root / "data",
                )
            finally:
                db.DB_PATH = old_db_path

            mpo_asset = next(a for a in bundle["assets"] if a["relpath"].endswith(".jpg")
                             and a["media_type"] == "image/jpeg" and a["width"] == 64)
            self.assertTrue(mpo_asset["relpath"].endswith(".jpg"))
            self.assertEqual(mpo_asset["media_type"], "image/jpeg")
            copied = root / "data" / mpo_asset["relpath"]
            self.assertEqual(copied.read_bytes(), source_bytes)  # 字节级保留
            with Image.open(mpo_path) as a, Image.open(copied) as b:
                self.assertEqual(a.convert("RGB").tobytes(), b.convert("RGB").tobytes())
                self.assertEqual(a.size, b.size)  # 首帧尺寸即训练所见


class CliIsolationTests(unittest.TestCase):
    """--data-dir 指向临时根时，库文件和资产必须都落在那里，不能写配置库。"""

    def test_non_default_data_dir_writes_temp_db_only(self):
        from app.training import bootstrap

        with tempfile.TemporaryDirectory(prefix="liuli-train-cli-") as tmp:
            root = Path(tmp)
            configured_db = root / "configured" / "app.db"  # 模拟正式库路径，全程不应出现
            target_dir = root / "isolated-data"
            fixture = _fixture(root / "seed")
            old_db_path = db.DB_PATH
            db.DB_PATH = configured_db  # CLI 内部应再改写到 target_dir
            try:
                code = bootstrap.main([
                    "--manifest", str(fixture["manifest"]),
                    "--checkpoint", str(fixture["checkpoint"]),
                    "--backbone", str(fixture["backbone"]),
                    "--summary", str(fixture["summary"]),
                    "--data-dir", str(target_dir),
                    "--report", str(root / "report.json"),
                ])
            finally:
                db.DB_PATH = old_db_path
            self.assertEqual(code, 0)
            self.assertTrue((target_dir / "app.db").is_file())
            self.assertFalse(configured_db.exists())  # 正式库位置一个文件都没写
            report = json.loads((root / "report.json").read_text())
            self.assertTrue(report["ok"])
            self.assertEqual(report["summary"]["total"], 2)
            self.assertEqual(report["summary"]["eligible"], 1)


if __name__ == "__main__":
    unittest.main()
