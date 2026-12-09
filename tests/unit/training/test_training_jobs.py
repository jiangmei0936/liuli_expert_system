"""普通训练任务生命周期测试：全部经 mock 的 trainer_client，不触碰数值路径。

覆盖：创建先落库后提交、DB 失败不发 RPC、提交未知保持同 id、
spec 校验、终态不降级、取消意图持久化后补刀、网络不在 DB 锁内、
validate_completed 只调一次、报告篡改拒绝、SingleAdmin 门槛。
"""

from __future__ import annotations

import inspect
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import db
from app.training import job_routes, jobs, trainer_client
from app.training.access import SingleAdmin
from app.training.storage import init_schema, timestamp
from contracts.training_recipe import MODEL_FAMILY


class _Fixture:
    """临时 DB + 数据根；seed 一条已发布数据集与一个基线模型。"""

    def __init__(self, test):
        self.root = Path(tempfile.mkdtemp(prefix="training-jobs-"))
        self._db_patch = mock.patch.object(db, "DB_PATH", self.root / "app.db")
        self._db_patch.start()
        test.addCleanup(self._db_patch.stop)
        self._data_patch = mock.patch.object(jobs, "DATA_DIR", self.root)
        self._data_patch.start()
        test.addCleanup(self._data_patch.stop)
        init_schema()
        with db.db_session() as conn:
            conn.execute(
                "INSERT INTO training_datasets "
                "(id,name,parent_id,state,manifest_relpath,manifest_sha256,"
                "selection_json,summary_json,created_at) "
                "VALUES ('ds1','D1',NULL,'published','training/versions/ds1/manifest.json',"
                "?,?,?,?)", ("0" * 64, "[]", "{}", timestamp()))
            conn.execute(
                "INSERT INTO training_models "
                "(id,name,family,checkpoint_relpath,checkpoint_sha256,bundle_relpath,"
                "protected,state,metadata_json,created_at) "
                "VALUES ('baseline-siglip2','基线','siglip2_baseline',"
                "'training/models/baseline-siglip2/best.pt',?,"
                "'training/models/baseline-siglip2',1,'active',?,?)",
                ("0" * 64, "{}", timestamp()))
            conn.execute(
                "INSERT INTO training_models "
                "(id,name,family,checkpoint_relpath,checkpoint_sha256,bundle_relpath,"
                "protected,state,metadata_json,created_at) "
                "VALUES ('cand1','候选',?,?,?,?,0,'evaluated',?,?)",
                (MODEL_FAMILY, "training/models/cand1/best.pt", "1" * 64,
                 "training/models/cand1", "{}", timestamp()))


    def row(self, job_id):
        with db.db_session() as conn:
            return conn.execute(
                "SELECT * FROM training_jobs WHERE id=?", (job_id,)).fetchone()


def _remote(job_id, spec, state="queued", result=None, **kw):
    job = {"id": job_id, "state": state, "spec": spec, "progress": None, "result": result}
    job.update(kw)
    return {"job": job}


class JobsCase(unittest.TestCase):
    def setUp(self):
        self.fx = _Fixture(self)

    def create(self):
        return jobs.create("ds1", "baseline-siglip2", "evaluate", {}, "admin-1")

    def test_create_persists_before_submit(self):
        seen = {}

        def fake_submit(spec):
            with db.db_session() as conn:
                row = conn.execute(
                    "SELECT state FROM training_jobs WHERE id=?", (spec["id"],)).fetchone()
            seen["state_at_submit"] = row["state"] if row else None
            return _remote(spec["id"], spec, "queued")

        with mock.patch.object(trainer_client, "submit", side_effect=fake_submit):
            out = self.create()
        self.assertEqual(seen["state_at_submit"], "submitting")
        self.assertEqual(out["job"]["state"], "queued")
        self.assertIsNotNone(out["job"]["id"])

    def test_db_failure_never_calls_rpc(self):
        with mock.patch.object(jobs, "_connection", side_effect=OSError("db down")), \
                mock.patch.object(trainer_client, "submit") as submit:
            with self.assertRaises(OSError):
                self.create()
            submit.assert_not_called()

    def test_submission_unknown_confirms_same_id(self):
        spec_holder = {}

        def fake_submit(spec):
            spec_holder["id"] = spec["id"]
            raise trainer_client.SubmissionUnknown("timeout")

        with mock.patch.object(trainer_client, "submit", side_effect=fake_submit), \
                mock.patch.object(
                    trainer_client, "job",
                    return_value=_remote(None, None, "queued")) as get_job:
            # remote 返回的 spec 必须与冻结一致；这里直接返回相同 spec
            def remote(job_id):
                row = self.fx.row(job_id)
                spec = json.loads(row["spec_json"])
                return _remote(job_id, spec, "queued")
            get_job.side_effect = remote
            out = self.create()
        job_id = out["job"]["id"]
        self.assertEqual(job_id, spec_holder["id"], "提交未知时不得更换任务 ID")
        self.assertEqual(out["job"]["state"], "queued")

    def test_worker_rejected_marks_submission_failed(self):
        with mock.patch.object(
                trainer_client, "submit",
                side_effect=trainer_client.WorkerRejected("spec invalid")):
            out = self.create()
        self.assertEqual(out["job"]["state"], "submission_failed")
        self.assertIn("spec invalid", out["job"]["error"])

    def test_sync_worker_404_graceful(self):
        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")):
            out = self.create()
        job_id = out["job"]["id"]
        with mock.patch.object(trainer_client, "job",
                               side_effect=LookupError("worker 上没有该任务")):
            detail = jobs.sync(job_id)
        self.assertEqual(detail["state"], "submission_unknown")

    def test_remote_spec_mismatch_not_adopted(self):
        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")):
            out = self.create()
        job_id = out["job"]["id"]
        evil_spec = json.loads(self.fx.row(job_id)["spec_json"])
        evil_spec["mode"] = "train"
        with mock.patch.object(
                trainer_client, "job",
                return_value=_remote(job_id, evil_spec, "running")):
            detail = jobs.sync(job_id)
        self.assertEqual(detail["state"], "submission_unknown")
        self.assertIn("不一致", detail["error"])

    def test_terminal_never_downgrades(self):
        def remote_cancel(jid, spec_payload=None):
            row = self.fx.row(jid)
            return _remote(jid, json.loads(row["spec_json"]), "cancelled")

        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")), \
                mock.patch.object(trainer_client, "cancel",
                                  side_effect=remote_cancel):
            out = self.create()
            job_id = out["job"]["id"]
            jobs.cancel(job_id, "admin-1")
        with mock.patch.object(trainer_client, "job",
                               return_value=_remote(job_id, {}, "running")) as remote:
            detail = jobs.sync(job_id)
        remote.assert_not_called()  # 终态不再问 worker
        self.assertEqual(detail["state"], "cancelled")

    def test_cancel_intent_persists_then_remote_cancel(self):
        def fake_submit(spec):
            raise trainer_client.SubmissionUnknown("net down")

        with mock.patch.object(trainer_client, "submit", side_effect=fake_submit), \
                mock.patch.object(trainer_client, "job",
                                  side_effect=trainer_client.TrainerUnreachable("down")):
            out = self.create()
        job_id = out["job"]["id"]
        with mock.patch.object(trainer_client, "cancel",
                               side_effect=trainer_client.TrainerUnreachable("down")):
            detail = jobs.cancel(job_id, "admin-1")
        self.assertTrue(detail["cancel_requested"], "取消意图必须先落库")
        self.assertEqual(detail["state"], "cancelling",
                         "worker 不可达只能保持 cancelling，不能假装取消完")
        # 远端稍后“出现”且 running → sync 立刻带冻结 spec 同 id 补刀
        spec = json.loads(self.fx.row(job_id)["spec_json"])
        calls = []

        def remote_cancel(jid, spec_payload=None):
            calls.append((jid, spec_payload))
            return _remote(jid, spec, "cancelled")

        with mock.patch.object(trainer_client, "job",
                               return_value=_remote(job_id, spec, "running")), \
                mock.patch.object(trainer_client, "cancel", side_effect=remote_cancel):
            detail = jobs.sync(job_id)
        self.assertEqual(calls, [(job_id, spec)],
                         "补刀必须携带完整冻结 spec 供 worker 核对")
        self.assertEqual(detail["state"], "cancelled")

    def test_no_db_lock_during_remote_call(self):
        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")):
            out = self.create()
        job_id = out["job"]["id"]

        def remote_while_holding(jid):
            # 若 sync 在持写锁状态下打网络，这里另开的连接写会立刻报 locked
            probe = sqlite3.connect(str(db.DB_PATH), timeout=0.5)
            try:
                probe.execute(
                    "INSERT INTO training_audit "
                    "(id,action,subject_id,actor_id,payload_json,created_at) "
                    "VALUES ('probe-' || ?, 'probe', ?, 't', '{}', ?)",
                    (jid, jid, timestamp()))
                probe.commit()
            finally:
                probe.close()
            row = self.fx.row(jid)
            return _remote(jid, json.loads(row["spec_json"]), "running")

        with mock.patch.object(trainer_client, "job", side_effect=remote_while_holding):
            detail = jobs.sync(job_id)  # 内部写失败会抛 OperationalError
        self.assertEqual(detail["state"], "running")

    def test_success_validates_once_and_registers(self):
        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")):
            out = self.create()
        job_id = out["job"]["id"]
        spec = json.loads(self.fx.row(job_id)["spec_json"])
        result = {"state": "succeeded", "job_id": job_id, "report_relpath": "x"}
        fields = {
            "id": "model_x", "family": MODEL_FAMILY,
            "checkpoint_relpath": "training/runs/x/model/best.pt",
            "checkpoint_sha256": "a" * 64,
            "bundle_relpath": "training/runs/x/model",
            "metadata": {"dataset_id": "ds1", "job_id": job_id},
        }
        with mock.patch.object(trainer_client, "job",
                               return_value=_remote(job_id, spec, "succeeded", result)), \
                mock.patch.object(jobs, "validate_completed",
                                  return_value=fields) as validate:
            detail = jobs.sync(job_id)
            self.assertEqual(detail["state"], "succeeded")
            self.assertEqual(detail["model_id"], "model_x")
            self.assertEqual(validate.call_count, 1)
            again = jobs.sync(job_id)  # 终态短路：不再校验
            self.assertEqual(validate.call_count, 1)
            self.assertEqual(again["state"], "succeeded")
        with db.db_session() as conn:
            model = conn.execute(
                "SELECT state, protected FROM training_models WHERE id='model_x'").fetchone()
        self.assertEqual((model["state"], model["protected"]), ("evaluated", 0))

    def test_report_requires_verified_receipt(self):
        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")):
            out = self.create()
        job_id = out["job"]["id"]
        with self.assertRaises(LookupError):
            jobs.report(job_id)  # 未成功：无报告
        spec = json.loads(self.fx.row(job_id)["spec_json"])
        result = {"state": "succeeded", "job_id": job_id}
        fields = {"id": "model_x", "family": MODEL_FAMILY,
                  "checkpoint_relpath": "r", "checkpoint_sha256": "a" * 64,
                  "bundle_relpath": "b", "metadata": {"job_id": job_id}}
        with mock.patch.object(trainer_client, "job",
                               return_value=_remote(job_id, spec, "succeeded", result)), \
                mock.patch.object(jobs, "validate_completed", return_value=fields):
            jobs.sync(job_id)
        # 篡改检测：read_saved_report 抛 ValueError → 透出（路由层映 409）
        with mock.patch.object(jobs, "read_saved_report",
                               side_effect=ValueError("保存的报告已变化")):
            with self.assertRaises(ValueError):
                jobs.report(job_id)

    def test_cancel_during_blocked_submit_stays_cancelled(self):
        """create 远端 POST 阻塞期间取消：先落墓碑；POST 放行返回 queued
        也绝不把本地从 cancelled 降回去。"""
        import threading
        entered, release = threading.Event(), threading.Event()
        holder = {}

        def fake_submit(spec):
            holder["spec"] = spec
            entered.set()
            self.assertTrue(release.wait(10), "测试编排错误：cancel 未及时放行")
            return _remote(spec["id"], spec, "queued")

        def fake_cancel(jid, spec_payload=None):
            row = self.fx.row(jid)
            return _remote(jid, json.loads(row["spec_json"]), "cancelled")

        with mock.patch.object(trainer_client, "submit", side_effect=fake_submit), \
                mock.patch.object(trainer_client, "cancel", side_effect=fake_cancel):
            out = {}
            thread = threading.Thread(
                target=lambda: out.setdefault("r", self.create()))
            thread.start()
            self.assertTrue(entered.wait(10))
            job_id = holder["spec"]["id"]
            detail = jobs.cancel(job_id, "admin-1")
            self.assertEqual(detail["state"], "cancelled",
                             "受理前的取消必须直接落墓碑终态")
            release.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.fx.row(job_id)["state"], "cancelled",
                         "晚到的 queued 回执不得覆盖本地终态")

    def test_offline_cancel_cancelling_then_tombstone_converges(self):
        """worker 离线时取消保持 cancelling；恢复后 GET 404 → 带 spec
        建墓碑 → 收到匹配 cancelled 才落终态。"""
        with mock.patch.object(
                trainer_client, "submit",
                side_effect=trainer_client.SubmissionUnknown("t")), \
             mock.patch.object(
                 trainer_client, "job",
                 side_effect=trainer_client.TrainerUnreachable("down")):
            out = self.create()
        job_id = out["job"]["id"]
        with mock.patch.object(
                trainer_client, "cancel",
                side_effect=trainer_client.TrainerUnreachable("down")):
            detail = jobs.cancel(job_id, "admin-1")
        self.assertEqual(detail["state"], "cancelling")
        spec = json.loads(self.fx.row(job_id)["spec_json"])
        calls = []

        def tombstone(jid, spec_payload=None):
            calls.append(spec_payload)
            return _remote(jid, spec_payload, "cancelled")

        with mock.patch.object(trainer_client, "job",
                               side_effect=LookupError("none")), \
                mock.patch.object(trainer_client, "cancel", side_effect=tombstone):
            detail = jobs.sync(job_id)
        self.assertEqual(detail["state"], "cancelled")
        self.assertEqual(calls, [spec], "墓碑必须携带本地冻结 spec")

    def test_cancel_short_succeeded_pulls_full_receipt(self):
        """cancel 返回短 succeeded（无 result）：补拉完整回执→校验→登记，
        不留 succeeded-without-model 的死锁。"""
        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")):
            out = self.create()
        job_id = out["job"]["id"]
        spec = json.loads(self.fx.row(job_id)["spec_json"])
        result = {"state": "succeeded", "job_id": job_id, "report_relpath": "r"}
        fields = {"id": "model_x", "family": MODEL_FAMILY,
                  "checkpoint_relpath": "r", "checkpoint_sha256": "a" * 64,
                  "bundle_relpath": "b", "metadata": {"job_id": job_id}}
        # worker cancel 应答是短记录：succeeded 但无 result
        short = {"job": {"id": job_id, "state": "succeeded", "spec": spec}}
        with mock.patch.object(trainer_client, "cancel", return_value=short), \
                mock.patch.object(trainer_client, "job",
                                  return_value=_remote(job_id, spec, "succeeded", result)), \
                mock.patch.object(jobs, "validate_completed",
                                  return_value=fields) as validate:
            detail = jobs.cancel(job_id, "admin-1")
        self.assertEqual(detail["state"], "succeeded")
        self.assertEqual(detail["model_id"], "model_x")
        self.assertEqual(validate.call_count, 1)
        with mock.patch.object(jobs, "read_saved_report",
                               return_value={"ok": True, "synthetic_only": False}):
            self.assertEqual(jobs.report(job_id), {"ok": True, "synthetic_only": False})

    def test_succeeded_short_receipt_keeps_active_not_stuck(self):
        """短 succeeded 且补拉失败：保持活动态（不落成功、不留无模型终态）。"""
        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")):
            out = self.create()
        job_id = out["job"]["id"]
        spec = json.loads(self.fx.row(job_id)["spec_json"])
        short = {"job": {"id": job_id, "state": "succeeded", "spec": spec}}
        with mock.patch.object(trainer_client, "cancel", return_value=short), \
                mock.patch.object(
                    trainer_client, "job",
                    side_effect=trainer_client.TrainerUnreachable("down")):
            detail = jobs.cancel(job_id, "admin-1")
        self.assertNotEqual(detail["state"], "succeeded",
                            "缺回执的 succeeded 不得先落库")
        self.assertIsNone(self.fx.row(job_id)["model_id"])
        # 下一轮同步成功补全
        result = {"state": "succeeded", "job_id": job_id, "report_relpath": "r"}
        fields = {"id": "model_x", "family": MODEL_FAMILY,
                  "checkpoint_relpath": "r", "checkpoint_sha256": "a" * 64,
                  "bundle_relpath": "b", "metadata": {"job_id": job_id}}
        with mock.patch.object(trainer_client, "job",
                               return_value=_remote(job_id, spec, "succeeded", result)), \
                mock.patch.object(jobs, "validate_completed", return_value=fields):
            detail = jobs.sync(job_id)
        self.assertEqual((detail["state"], detail["model_id"]),
                         ("succeeded", "model_x"))

    def test_submit_short_succeeded_stays_active_until_receipt(self):
        """POST 应答短 succeeded（无 result）：不落成功、不留无模型终态；
        补拉到完整回执后才校验登记。"""
        calls = {"n": 0}
        result = {"state": "succeeded", "report_relpath": "r"}
        fields = {"id": "model_x", "family": MODEL_FAMILY,
                  "checkpoint_relpath": "r", "checkpoint_sha256": "a" * 64,
                  "bundle_relpath": "b", "metadata": {}}

        def fake_submit(spec):
            # worker 受理应答可以是短记录：succeeded 但没有 result
            return {"job": {"id": spec["id"], "state": "succeeded",
                            "spec": spec}}

        def fake_job(jid):
            calls["n"] += 1
            if calls["n"] == 1:
                raise trainer_client.TrainerUnreachable("down")
            spec = json.loads(self.fx.row(jid)["spec_json"])
            return _remote(jid, spec, "succeeded",
                           {**result, "job_id": jid})

        with mock.patch.object(trainer_client, "submit",
                               side_effect=fake_submit), \
                mock.patch.object(trainer_client, "job",
                                  side_effect=fake_job):
            out = self.create()
            job_id = out["job"]["id"]
            self.assertIn(out["job"]["state"], jobs.ACTIVE_STATES,
                          "短 succeeded 不得提前落终态")
            self.assertIsNone(out["job"]["model_id"])
            self.assertIsNone(self.fx.row(job_id)["result_json"])
            with mock.patch.object(jobs, "validate_completed",
                                   return_value=fields) as validate:
                detail = jobs.sync(job_id)
            self.assertEqual((detail["state"], detail["model_id"]),
                             ("succeeded", "model_x"))
            self.assertEqual(validate.call_count, 1)

    def test_legacy_succeeded_without_model_resumes_sync(self):
        """历史遗留 state=succeeded 且 model_id 为空：sync 不得当终态短路；
        远端不可达时恢复为活动态继续轮询，而不是停在假终态。"""
        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")):
            out = self.create()
        job_id = out["job"]["id"]
        with db.db_session() as conn:
            conn.execute(
                "UPDATE training_jobs SET state='succeeded', model_id=NULL "
                "WHERE id=?", (job_id,))
        with mock.patch.object(
                trainer_client, "job",
                side_effect=trainer_client.TrainerUnreachable("down")) as remote:
            detail = jobs.sync(job_id)
        remote.assert_called_once_with(job_id)
        self.assertIn(detail["state"], jobs.ACTIVE_STATES,
                      "缺模型的 succeeded 必须恢复活动态继续补产物")
        self.assertIsNone(detail["model_id"])

    def test_cancel_rpc_lookup_error_keeps_cancelling(self):
        """cancel RPC 返回 404（LookupError）：不 500，保持 cancelling
        且取消意图已持久化——由后续同步尝试建墓碑。"""
        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")):
            out = self.create()
        job_id = out["job"]["id"]
        with mock.patch.object(trainer_client, "cancel",
                               side_effect=LookupError("worker 上没有该任务")):
            detail = jobs.cancel(job_id, "admin-1")
        self.assertEqual(detail["state"], "cancelling")
        self.assertTrue(detail["cancel_requested"])
        self.assertTrue(self.fx.row(job_id)["cancel_requested"])

    def test_terminal_wins_over_late_success_receipt(self):
        """产物校验期间另一连接把本地置 cancelled：晚到的成功回执不得
        覆盖终态、不得登记模型、不得写入回执；_note 同样不污染终态。"""
        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")):
            out = self.create()
        job_id = out["job"]["id"]
        spec = json.loads(self.fx.row(job_id)["spec_json"])
        result = {"state": "succeeded", "job_id": job_id, "report_relpath": "r"}
        fields = {"id": "model_x", "family": MODEL_FAMILY,
                  "checkpoint_relpath": "r", "checkpoint_sha256": "a" * 64,
                  "bundle_relpath": "b", "metadata": {"job_id": job_id}}

        def validate_then_cancel(root, s, r):
            # 校验（含哈希）期间本地被终态化：最终短事务必须重读、不得回写
            with db.db_session() as conn:
                conn.execute(
                    "UPDATE training_jobs SET state='cancelled' WHERE id=?",
                    (job_id,))
            return fields

        with mock.patch.object(trainer_client, "job",
                               return_value=_remote(job_id, spec, "succeeded",
                                                    result)), \
                mock.patch.object(jobs, "validate_completed",
                                  side_effect=validate_then_cancel):
            detail = jobs.sync(job_id)
        row = self.fx.row(job_id)
        self.assertEqual((detail["state"], row["state"]),
                         ("cancelled", "cancelled"),
                         "晚到 succeeded 回执不得覆盖已终态行")
        self.assertIsNone(row["model_id"])
        self.assertIsNone(row["result_json"])
        with db.db_session() as conn:
            self.assertIsNone(conn.execute(
                "SELECT id FROM training_models WHERE id='model_x'").fetchone())
        # 单独的晚到 _note 合并也不得污染终态行
        late = jobs._note(job_id, state="succeeded", result=result,
                          remote=_remote(job_id, spec, "succeeded",
                                         result)["job"])
        row = self.fx.row(job_id)
        self.assertEqual(late["state"], "cancelled")
        self.assertIsNone(row["result_json"])

    def test_validate_hash_outside_db_lock(self):
        """validate_completed（含文件哈希）期间另开连接写库必须成功。"""
        import sqlite3
        with mock.patch.object(trainer_client, "submit",
                               side_effect=lambda s: _remote(s["id"], s, "queued")):
            out = self.create()
        job_id = out["job"]["id"]
        spec = json.loads(self.fx.row(job_id)["spec_json"])
        result = {"state": "succeeded", "job_id": job_id, "report_relpath": "r"}
        fields = {"id": "model_x", "family": MODEL_FAMILY,
                  "checkpoint_relpath": "r", "checkpoint_sha256": "a" * 64,
                  "bundle_relpath": "b", "metadata": {"job_id": job_id}}

        def probe_validate(root, s, r):
            probe = sqlite3.connect(str(db.DB_PATH), timeout=0.5)
            try:
                probe.execute(
                    "INSERT INTO training_audit "
                    "(id,action,subject_id,actor_id,payload_json,created_at) "
                    "VALUES ('probe-hash', 'probe', ?, 't', '{}', ?)",
                    (job_id, timestamp()))
                probe.commit()
            finally:
                probe.close()
            return fields

        with mock.patch.object(trainer_client, "job",
                               return_value=_remote(job_id, spec, "succeeded", result)), \
                mock.patch.object(jobs, "validate_completed",
                                  side_effect=probe_validate):
            detail = jobs.sync(job_id)  # 持锁校验会让 probe 立刻 OperationalError
        self.assertEqual(detail["state"], "succeeded")

    def test_job_routes_real_request_auth_gate(self):
        """真实 ASGI 请求：匿名与评审专家都被拒（不只签名检查）。"""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.training import access
        app = FastAPI()
        app.include_router(job_routes.router)
        client = TestClient(app, raise_server_exceptions=False)
        self.assertEqual(client.get("/api/admin/training/jobs").status_code, 401)
        self.assertEqual(client.get("/api/admin/training/trainer").status_code, 401)
        self.assertEqual(
            client.post("/api/admin/training/jobs", json={}).status_code, 401)
        self.assertEqual(
            client.post("/api/admin/training/jobs/train_" + "0" * 32 + "/cancel")
            .status_code, 401)
        with mock.patch.object(access, "require_admin",
                               return_value={"id": 9, "username": "expert"}), \
             mock.patch.object(access, "admin_usernames", return_value={"admin"}):
            self.assertEqual(
                client.get("/api/admin/training/jobs").status_code, 403)

    def test_admin_gate_on_all_routes(self):
        for name in ("recipe_schema", "trainer_status", "list_jobs", "create_job",
                     "job_detail", "cancel_job", "job_log", "job_report"):
            params = inspect.signature(getattr(job_routes, name)).parameters
            self.assertIn("admin", params, name)
            # from __future__ import annotations 下注解是字符串形态
            self.assertIn(params["admin"].annotation,
                          (SingleAdmin, "SingleAdmin"), name)


if __name__ == "__main__":
    unittest.main()
