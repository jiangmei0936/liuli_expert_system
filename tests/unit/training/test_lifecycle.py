"""模型生命周期普通回归：冻结/守卫/试评/发布 CAS/删除，全部 mock controller 与就绪复核。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import db
from app.training import controller_client, lifecycle, publication
from app.training.storage import encode, init_schema, timestamp


MODEL_ID = "model_" + "a" * 32
MODEL_ID2 = "model_" + "e" * 32
CANDIDATE_ID = "candidate_" + "b" * 32
DEPLOYMENT_ID = "deployment_" + "c" * 32
VERSION = "sha256:" + "d" * 64


def _remote(state="ready", spec=None):
    spec = spec or {
        "candidate_id": CANDIDATE_ID, "model_id": MODEL_ID,
        "checkpoint_sha256": "c" * 64, "inference_version": VERSION,
    }
    return {
        "candidate_id": spec["candidate_id"], "state": state, "spec": spec,
        "service_url": "http://cand-x:8011", "model_id": spec["model_id"],
        "model_version": spec["inference_version"],
    }


class _Fixture:
    """临时 DB + 数据根 + 受管模型 + 活动部署；controller 全部 mock。"""

    def __init__(self, test, *, model_state="evaluated", synthetic=False):
        self.root = Path(tempfile.mkdtemp(prefix="lifecycle-"))
        patches = [
            mock.patch.object(db, "DB_PATH", self.root / "app.db"),
            mock.patch.object(lifecycle, "DATA_DIR", self.root),
            mock.patch.object(publication, "DATA_DIR", self.root),
        ]
        for patch in patches:
            patch.start()
            test.addCleanup(patch.stop)
        db.init_db()
        init_schema()
        (self.root / "training/control").mkdir(parents=True)
        self.backend = self.root / "training/control/scoring_backend.json"
        self.backend.write_text(json.dumps({
            "schema_version": 1, "service_url": "http://scorer:8011",
            "model_id": "art-score-clip", "model_version": "v1",
            "deployment_id": DEPLOYMENT_ID}))
        self._backend_patch = mock.patch.object(
            lifecycle.scoring_settings, "backend_file", lambda: self.backend)
        self._backend_patch.start()
        test.addCleanup(self._backend_patch.stop)
        metadata = {"inference_version": VERSION,
                    "synthetic_only": synthetic}
        with db.db_session() as conn:
            conn.execute(
                "INSERT INTO training_models "
                "(id,name,family,checkpoint_relpath,checkpoint_sha256,bundle_relpath,"
                "protected,state,metadata_json,created_at) "
                "VALUES ('baseline-siglip2','基线','siglip2_baseline','b/best.pt',"
                "'0000000000000000000000000000000000000000000000000000000000000000',"
                "'b',1,'active','{}',?)", (timestamp(),))
            conn.execute(
                "INSERT INTO training_models "
                "(id,name,family,checkpoint_relpath,checkpoint_sha256,bundle_relpath,"
                "protected,state,metadata_json,created_at) "
                "VALUES (?,?,?,?,?,?,0,?,?,?)",
                (MODEL_ID, "候选模型", "siglip2_ordinal8_multisource",
                 "training/runs/train_" + "a" * 32 + "/model/best.pt", "c" * 64,
                 "training/runs/train_" + "a" * 32 + "/model",
                 model_state, json.dumps(metadata), timestamp()))
            conn.execute(
                "INSERT INTO training_deployments "
                "(id,model_key,model_id,model_version,service_url,activated_at,"
                "state,provenance_json) VALUES (?,?,?,?,?,?,?,?)",
                (DEPLOYMENT_ID, None, "art-score-clip", "v1", "http://scorer:8011",
                 timestamp(), "active", "{}"))
        self.ready = {
            "ready": True,
            "synthetic_prepare_allowed": True,
            "active_backend_relpath": "training/control/scoring_backend.json",
            "active_backend_ok": True, "active_backend_error": "",
            "docker": True,
        }
        self._ready_patch = mock.patch.object(
            lifecycle, "_controller_ready", lambda: dict(self.ready))
        self._ready_patch.start()
        test.addCleanup(self._ready_patch.stop)
        self._identity_patch = mock.patch.object(lifecycle, "_service_identity")
        self._identity_patch.start()
        test.addCleanup(self._identity_patch.stop)
        self._payload_patch = mock.patch.object(
            lifecycle, "_ready_payload",
            return_value={"ready": True, "in_flight": 0,
                          "model": {"id": MODEL_ID, "version": VERSION}})
        self._payload_patch.start()
        test.addCleanup(self._payload_patch.stop)
        plan_patch = mock.patch.object(
            controller_client, "delete_plan",
            side_effect=lambda model_id: {
                "model_id": model_id, "plan_sha256": "0" * 64,
                "files": [], "logical_bytes": 0,
            })
        plan_patch.start()
        test.addCleanup(plan_patch.stop)

    def candidates(self):
        with db.db_session() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM training_candidates ORDER BY created_at")]

    def model_state(self, model_id=MODEL_ID):
        with db.db_session() as conn:
            row = conn.execute(
                "SELECT state,deleted_at FROM training_models WHERE id=?",
                (model_id,)).fetchone()
        return dict(row)

    def seed_candidate(self, state="ready"):
        spec = {"candidate_id": CANDIDATE_ID, "model_id": MODEL_ID,
                "checkpoint_sha256": "c" * 64, "inference_version": VERSION}
        with db.db_session() as conn:
            conn.execute(
                "INSERT INTO training_candidates "
                "(id,model_key,state,service_url,model_id,model_version,spec_json,"
                "created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (CANDIDATE_ID, MODEL_ID, state, "http://cand-x:8011", MODEL_ID,
                 VERSION, encode(spec), "admin", timestamp(), timestamp()))
        return spec

    def seed_trial(self, candidate_id=CANDIDATE_ID):
        with db.db_session() as conn:
            conn.execute(
                "INSERT INTO training_model_trials "
                "(id,candidate_id,model_key,input_sha256,result_json,created_by,"
                "created_at) VALUES (?,?,?,?,?,?,?)",
                ("trial_x", candidate_id, MODEL_ID, "0" * 64, "{}", "admin",
                 timestamp()))


class PrepareCase(unittest.TestCase):
    def setUp(self):
        self.fx = _Fixture(self)

    def test_prepare_freezes_spec_then_rpc(self):
        calls = []

        def fake_prepare(spec):
            calls.append(spec)
            return {"candidate_id": spec["candidate_id"], "state": "starting",
                    "spec": spec, "service_url": "http://c:8011",
                    "model_id": spec["model_id"], "model_version": VERSION}

        with mock.patch.object(controller_client, "prepare", fake_prepare), \
                mock.patch.object(controller_client, "candidate",
                                  side_effect=LookupError):
            row = lifecycle.prepare(MODEL_ID, "admin")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["model_id"], MODEL_ID)
        self.assertEqual(calls[0]["inference_version"], VERSION)
        self.assertTrue(calls[0]["candidate_id"].startswith("candidate_"))
        self.assertEqual(row["state"], "starting")
        self.assertEqual(len(self.fx.candidates()), 1)
        # 冻结 spec 先落库：即使 sync 也读得到同一规格
        stored = json.loads(self.fx.candidates()[0]["spec_json"])
        self.assertEqual(stored, calls[0])

    def test_prepare_reuses_active_row(self):
        spec = self.fx.seed_candidate(state="starting")
        with mock.patch.object(controller_client, "candidate",
                               return_value={"candidate_id": CANDIDATE_ID,
                                             "state": "ready", "spec": spec,
                                             "service_url": "http://cand-x:8011",
                                             "model_id": MODEL_ID,
                                             "model_version": VERSION}), \
                mock.patch.object(controller_client, "prepare") as rpc:
            row = lifecycle.prepare(MODEL_ID, "admin")
        rpc.assert_not_called()
        self.assertEqual(row["id"], CANDIDATE_ID)
        self.assertEqual(row["state"], "ready")
        self.assertEqual(len(self.fx.candidates()), 1)

    def test_prepare_rejects_unevaluated_and_unknown(self):
        with self.assertRaises(LookupError):
            lifecycle.prepare("model_" + "f" * 32, "admin")
        with db.db_session() as conn:
            conn.execute("UPDATE training_models SET state='registered' WHERE id=?",
                         (MODEL_ID,))
        with self.assertRaisesRegex(ValueError, "评估"):
            lifecycle.prepare(MODEL_ID, "admin")

    def test_prepare_synthetic_blocked_outside_qa_root(self):
        fixture = _Fixture(self, synthetic=True)
        # QA 标记缺失 → Web 侧直接拒，根本不问 controller
        with mock.patch.object(controller_client, "prepare") as rpc:
            with self.assertRaisesRegex(ValueError, "合成"):
                lifecycle.prepare(MODEL_ID, "admin")
        rpc.assert_not_called()
        # 合成根（有标记）允许候选，但永远不能发布
        (fixture.root / ".liuli-synthetic-only").write_text("qa")
        fixture.seed_candidate()
        with mock.patch.object(controller_client, "candidate",
                               return_value=_remote()):
            row = lifecycle.prepare(MODEL_ID, "admin")
        self.assertEqual(row["id"], CANDIDATE_ID)


class PublishCase(unittest.TestCase):
    def setUp(self):
        self.fx = _Fixture(self)

    def _remote_ready(self):
        return _remote()

    def test_publish_requires_trial(self):
        self.fx.seed_candidate()
        with mock.patch.object(controller_client, "candidate",
                               return_value=self._remote_ready()):
            with self.assertRaisesRegex(ValueError, "试评"):
                lifecycle.publish(CANDIDATE_ID, MODEL_ID, DEPLOYMENT_ID, "admin")

    def test_publish_synthetic_never(self):
        fixture = _Fixture(self, synthetic=True)
        (fixture.root / ".liuli-synthetic-only").write_text("qa")
        fixture.seed_candidate()
        fixture.seed_trial()
        with mock.patch.object(controller_client, "candidate",
                               return_value=self._remote_ready()):
            with self.assertRaisesRegex(ValueError, "合成"):
                lifecycle.publish(CANDIDATE_ID, MODEL_ID, DEPLOYMENT_ID, "admin")

    def test_publish_blocked_on_backend_mismatch(self):
        self.fx.seed_candidate()
        self.fx.seed_trial()
        self.fx.ready["active_backend_relpath"] = "config/scoring_backend.json"
        with self.assertRaisesRegex(ValueError, "不一致"):
            lifecycle.publish(CANDIDATE_ID, MODEL_ID, DEPLOYMENT_ID, "admin")
        self.fx.ready["active_backend_relpath"] = \
            "training/control/scoring_backend.json"
        self.fx.ready["active_backend_ok"] = False
        self.fx.ready["active_backend_error"] = "文件缺失"
        with self.assertRaisesRegex(ValueError, "缺失"):
            lifecycle.publish(CANDIDATE_ID, MODEL_ID, DEPLOYMENT_ID, "admin")

    def test_publish_happy_path_calls_activate(self):
        self.fx.seed_candidate()
        self.fx.seed_trial()
        captured = {}

        def fake_activate(**kwargs):
            captured.update(kwargs)
            return {"id": "deployment_new"}

        with mock.patch.object(controller_client, "candidate",
                               return_value=self._remote_ready()), \
                mock.patch.object(publication, "activate", fake_activate):
            result = lifecycle.publish(CANDIDATE_ID, MODEL_ID, DEPLOYMENT_ID,
                                       "admin")
        self.assertEqual(result["id"], "deployment_new")
        self.assertEqual(captured["service_url"], "http://cand-x:8011")
        self.assertEqual(captured["model_id"], MODEL_ID)
        self.assertEqual(captured["model_version"], VERSION)
        self.assertEqual(captured["model_key"], MODEL_ID)
        self.assertEqual(captured["expected_deployment_id"], DEPLOYMENT_ID)
        lifecycle._service_identity.assert_called_once_with(
            "http://cand-x:8011", MODEL_ID, VERSION)

    def test_publish_confirm_and_not_ready_refused(self):
        self.fx.seed_candidate()
        self.fx.seed_trial()
        with self.assertRaisesRegex(ValueError, "确认"):
            lifecycle.publish(CANDIDATE_ID, "model_" + "f" * 32,
                              DEPLOYMENT_ID, "admin")
        remote = {**self._remote_ready(), "state": "starting",
                  "spec": {"candidate_id": CANDIDATE_ID, "model_id": MODEL_ID,
                           "checkpoint_sha256": "c" * 64,
                           "inference_version": VERSION}}
        with mock.patch.object(controller_client, "candidate",
                               return_value=remote):
            with self.assertRaisesRegex(ValueError, "就绪复核"):
                lifecycle.publish(CANDIDATE_ID, MODEL_ID, DEPLOYMENT_ID, "admin")


class TrialCase(unittest.TestCase):
    def setUp(self):
        self.fx = _Fixture(self)
        self.fx.seed_candidate()

    def test_trial_requires_ready(self):
        with mock.patch.object(controller_client, "candidate",
                               return_value=_remote("starting")):
            with self.assertRaisesRegex(ValueError, "就绪"):
                lifecycle.trial(CANDIDATE_ID, b"img", "x.png", "admin")

    def _png(self) -> bytes:
        import io

        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGB", (4, 4)).save(buffer, format="PNG")
        return buffer.getvalue()

    def test_trial_persists_envelope_and_rejects_identity_mismatch(self):
        envelope = {"api_version": "1",
                    "model": {"id": MODEL_ID, "version": VERSION},
                    "result": {"success": True, "art_type_recognized": True,
                               "data": {
                                   "total_score": {"label": "85-89"},
                                   "score": {"total": None},
                                   "evaluation": {},
                                   "metadata": {
                                       "score_band_schema":
                                           "siglip2_8band_v1"}}}}

        class _Resp:
            status_code = 200

            def json(self):
                return envelope

        remote = _remote()
        with mock.patch.object(controller_client, "candidate",
                               return_value=remote), \
                mock.patch.object(lifecycle.requests, "post",
                                  return_value=_Resp()):
            row = lifecycle.trial(CANDIDATE_ID, self._png(), "x.png", "admin")
        self.assertTrue(row["id"].startswith("trial"))
        self.assertEqual(row["model_key"], MODEL_ID)
        self.assertEqual(row["result"]["data"]["total_score"]["label"], "85-89")
        with db.db_session() as conn:
            stored = conn.execute(
                "SELECT * FROM training_model_trials WHERE candidate_id=?",
                (CANDIDATE_ID,)).fetchone()
        self.assertIsNotNone(stored)
        # 身份不符：不写 trial 行
        envelope["model"]["id"] = "model_" + "9" * 32
        with mock.patch.object(controller_client, "candidate",
                               return_value=remote), \
                mock.patch.object(lifecycle.requests, "post",
                                  return_value=_Resp()):
            with self.assertRaisesRegex(ValueError, "身份不符"):
                lifecycle.trial(CANDIDATE_ID, self._png(), "x.png", "admin")
        with db.db_session() as conn:
            count = conn.execute(
                "SELECT COUNT(*) AS n FROM training_model_trials").fetchone()["n"]
        self.assertEqual(count, 1)


class StopDeleteCase(unittest.TestCase):
    def setUp(self):
        self.fx = _Fixture(self)

    def test_stop_calls_controller_and_audits(self):
        self.fx.seed_candidate(state="ready")
        with mock.patch.object(controller_client, "candidate",
                               return_value={"candidate_id": CANDIDATE_ID,
                                             "state": "ready"}), \
                mock.patch.object(controller_client, "stop",
                                  return_value=_remote("stopped")) as stop:
            row = lifecycle.stop_candidate(CANDIDATE_ID, "admin")
        args, kwargs = stop.call_args
        self.assertEqual(args[0], CANDIDATE_ID)
        self.assertEqual(kwargs["spec"]["candidate_id"], CANDIDATE_ID)
        self.assertEqual(row["state"], "stopped")

    def test_delete_blocked_by_active_candidate_and_job(self):
        self.fx.seed_candidate(state="ready")
        plan = {"plan_sha256": "0" * 64, "files": []}
        with mock.patch.object(controller_client, "delete_plan",
                               return_value=plan):
            with self.assertRaisesRegex(ValueError, "活动候选"):
                lifecycle.delete_model(MODEL_ID, MODEL_ID, "0" * 64, "admin")
        # 候选终态后，未结束任务仍阻止删除
        with db.db_session() as conn:
            conn.execute("UPDATE training_candidates SET state='stopped'")
            conn.execute(
                "INSERT INTO training_jobs "
                "(id,state,mode,dataset_id,initial_model_id,spec_json,"
                "cancel_requested,created_by,created_at,updated_at) "
                "VALUES ('train_x','running','train','ds',?,'{}',0,'a',?,?)",
                (MODEL_ID, timestamp(), timestamp()))
        with self.assertRaisesRegex(ValueError, "未结束任务"):
            lifecycle.delete_model(MODEL_ID, MODEL_ID, "0" * 64, "admin")

    def test_delete_blocked_when_active_or_rollback_target(self):
        with db.db_session() as conn:
            conn.execute(
                "UPDATE training_deployments SET model_key=? WHERE id=?",
                (MODEL_ID, DEPLOYMENT_ID))
            conn.execute(
                "INSERT INTO training_models "
                "(id,name,family,checkpoint_relpath,checkpoint_sha256,bundle_relpath,"
                "protected,state,metadata_json,created_at) "
                "VALUES (?,?,?,?,?,?,0,'evaluated','{}',?)",
                (MODEL_ID2, "旧模型", "siglip2_ordinal8_multisource",
                 "x/best.pt", "e" * 64, "x", timestamp()))
            # MODEL_ID2 是立即回滚目标
            conn.execute(
                "INSERT INTO training_deployments "
                "(id,model_key,model_id,model_version,service_url,activated_at,"
                "state,provenance_json) VALUES ('dep_old',?,?,?,?,?,?,'retired')",
                (MODEL_ID2, "m", "v", "http://old:8011", timestamp(), "{}"))
            conn.execute(
                "UPDATE training_deployments SET provenance_json=? WHERE id=?",
                (json.dumps({"previous_deployment_id": "dep_old"}), DEPLOYMENT_ID))
        with self.assertRaisesRegex(ValueError, "当前线上"):
            lifecycle.delete_model(MODEL_ID, MODEL_ID, "0" * 64, "admin")
        with self.assertRaisesRegex(ValueError, "回滚"):
            lifecycle.delete_model(MODEL_ID2, MODEL_ID2, "0" * 64, "admin")

    def test_delete_happy_path_and_retry(self):
        receipt = {"model_id": MODEL_ID, "state": "deleted",
                   "plan_sha256": "0" * 64}
        with mock.patch.object(controller_client, "delete",
                               return_value=receipt) as rpc:
            result = lifecycle.delete_model(MODEL_ID, MODEL_ID, "0" * 64, "admin")
        self.assertEqual(result["state"], "deleted")
        self.assertEqual(self.fx.model_state()["state"], "deleted")
        self.assertIsNotNone(self.fx.model_state()["deleted_at"])

    def test_delete_controller_rejection_keeps_retriable(self):
        with mock.patch.object(
                controller_client, "delete",
                side_effect=controller_client.ControllerRejected("忙")):
            with self.assertRaises(ValueError):
                lifecycle.delete_model(MODEL_ID, MODEL_ID, "0" * 64, "admin")
        self.assertEqual(self.fx.model_state()["state"], "deletion_failed")
        self.assertIsNone(self.fx.model_state()["deleted_at"])

    def test_delete_protected_and_unmanaged_refused(self):
        with db.db_session() as conn:
            conn.execute("UPDATE training_models SET protected=1 WHERE id=?",
                         (MODEL_ID,))
        with self.assertRaisesRegex(ValueError, "受保护"):
            lifecycle.delete_model(MODEL_ID, MODEL_ID, "0" * 64, "admin")
        with self.assertRaisesRegex(ValueError, "受保护"):
            lifecycle.delete_model("baseline-siglip2", "baseline-siglip2",
                                   "0" * 64, "admin")


class CreateToctouCase(unittest.TestCase):
    """jobs.create 的同事务重读：冻结后模型进入删除流程也不放行。"""

    def test_create_refuses_model_deleting_in_tx(self):
        _Fixture(self)
        from app.training import jobs

        with db.db_session() as conn:
            conn.execute(
                "INSERT INTO training_datasets "
                "(id,name,parent_id,state,manifest_relpath,manifest_sha256,"
                "selection_json,summary_json,created_at) "
                "VALUES ('ds1','D',NULL,'published','m',?,'[]','{}',?)",
                ("0" * 64, timestamp()))
            conn.execute("UPDATE training_models SET state='deleting'")
        # _initial_model 早检被绕过（模拟检查窗口后翻 deleting），事务内重读必须兜底
        with mock.patch.object(jobs, "_initial_model",
                               return_value={"id": MODEL_ID,
                                             "bundle_relpath": "x",
                                             "checkpoint_sha256": "c" * 64}):
            with self.assertRaises(LookupError):
                jobs.create("ds1", MODEL_ID, "train", {}, "admin")


class OverviewCase(unittest.TestCase):
    def test_overview_reports_consistency(self):
        fixture = _Fixture(self)
        fixture.seed_candidate()
        payload = lifecycle.overview()
        self.assertTrue(payload["controller"]["reachable"])
        self.assertTrue(payload["controller"]["backend_consistent"])
        self.assertEqual(payload["current"]["id"], DEPLOYMENT_ID)
        self.assertEqual(payload["candidates"][0]["id"], CANDIDATE_ID)
        fixture.ready["active_backend_relpath"] = "elsewhere/x.json"
        payload = lifecycle.overview()
        self.assertFalse(payload["controller"]["backend_consistent"])


if __name__ == "__main__":
    unittest.main()


class ReworkCase(unittest.TestCase):
    """P4 复审窄域：两阶段锁、墓碑、试评真实性、投影。"""

    def setUp(self):
        self.fx = _Fixture(self)

    def test_prepare_unreachable_keeps_preparing_then_same_id_retry(self):
        calls = []

        def flaky(spec):
            calls.append(spec["candidate_id"])
            if len(calls) == 1:
                raise controller_client.ControllerUnreachable("offline")
            return {"candidate_id": spec["candidate_id"], "state": "starting",
                    "spec": spec, "model_id": spec["model_id"],
                    "model_version": spec["inference_version"],
                    "service_url": "http://cand-x:8011"}

        with mock.patch.object(controller_client, "prepare", flaky), \
                mock.patch.object(controller_client, "candidate", side_effect=LookupError):
            with self.assertRaises(controller_client.ControllerUnreachable):
                lifecycle.prepare(MODEL_ID, "admin")
            row = lifecycle.prepare(MODEL_ID, "admin")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(row["state"], "starting")

    def test_late_prepare_response_never_overrides_stopping(self):
        def late(spec):
            with db.db_session() as conn:
                conn.execute(
                    "UPDATE training_candidates SET state='stopping' WHERE id=?",
                    (spec["candidate_id"],))
            return {"candidate_id": spec["candidate_id"], "state": "ready",
                    "spec": spec, "model_id": spec["model_id"],
                    "model_version": spec["inference_version"],
                    "service_url": "http://cand-x:8011"}

        with mock.patch.object(controller_client, "prepare", late):
            row = lifecycle.prepare(MODEL_ID, "admin")
        self.assertEqual(row["state"], "stopping")

    def test_stop_blocked_by_scoring_inflight_and_current(self):
        self.fx.seed_candidate(state="ready")
        with db.db_session() as conn:
            conn.execute(
                "INSERT INTO score_items (id,relpath,original_name,status,"
                "batch_date,created_at,updated_at) "
                "VALUES ('sc_1','p','n','scoring','b',?,?)",
                (timestamp(), timestamp()))
        with mock.patch.object(controller_client, "candidate",
                               return_value={"candidate_id": CANDIDATE_ID,
                                             "state": "ready"}):
            with self.assertRaisesRegex(ValueError, "在途"):
                lifecycle.stop_candidate(CANDIDATE_ID, "admin")
        with db.db_session() as conn:
            conn.execute("DELETE FROM score_items")
            conn.execute(
                "UPDATE training_deployments SET service_url='http://cand-x:8011'")
        with mock.patch.object(controller_client, "candidate",
                               return_value={"candidate_id": CANDIDATE_ID,
                                             "state": "ready"}):
            with self.assertRaisesRegex(ValueError, "线上"):
                lifecycle.stop_candidate(CANDIDATE_ID, "admin")

    def test_stop_remote_unknown_keeps_stopping_converges_later(self):
        self.fx.seed_candidate(state="ready")
        calls = []

        def flaky_stop(cid, spec=None):
            calls.append(cid)
            if len(calls) == 1:
                raise LookupError(cid)
            return _remote("stopped", spec)

        with mock.patch.object(controller_client, "candidate",
                               side_effect=LookupError("x")), \
                mock.patch.object(controller_client, "stop", flaky_stop):
            row = lifecycle.stop_candidate(CANDIDATE_ID, "admin")
            self.assertEqual(row["state"], "stopping")
            row = lifecycle.sync_candidate(CANDIDATE_ID)
        self.assertEqual(row["state"], "stopped")

    def test_trial_gated_or_failed_envelope_not_counted(self):
        self.fx.seed_candidate()
        remote = _remote()
        import io as _io
        from PIL import Image
        buf = _io.BytesIO()
        Image.new("RGB", (4, 4)).save(buf, format="PNG")
        png = buf.getvalue()
        for bad_result in (
                {"success": False, "message": "boom"},
                {"success": True, "art_type_recognized": False,
                 "data": {"brief_description": "not art"}},
                {"success": True, "art_type_recognized": True,
                 "data": {"total_score": {"label": "85-89"},
                          "score": {}, "metadata": {"score_band_schema":
                                                    "legacy_review_bands_v1"}}}):
            class _Resp:
                status_code = 200

                def json(self):
                    return {"api_version": "1",
                            "model": {"id": MODEL_ID, "version": VERSION},
                            "result": bad_result}
            with mock.patch.object(controller_client, "candidate",
                                   return_value=remote), \
                    mock.patch.object(lifecycle.requests, "post",
                                      return_value=_Resp()):
                with self.assertRaises(ValueError):
                    lifecycle.trial(CANDIDATE_ID, png, "x.png", "admin")
        with db.db_session() as conn:
            n = conn.execute("SELECT COUNT(*) c FROM training_model_trials"
                             ).fetchone()["c"]
        self.assertEqual(n, 0)

    def test_publish_rejects_deleting_and_stopping(self):
        self.fx.seed_candidate()
        self.fx.seed_trial()
        with db.db_session() as conn:
            conn.execute("UPDATE training_models SET state='deleting' WHERE id=?",
                         (MODEL_ID,))
        with self.assertRaisesRegex(ValueError, "删除"):
            lifecycle.publish(CANDIDATE_ID, MODEL_ID, DEPLOYMENT_ID, "admin")
        with db.db_session() as conn:
            conn.execute("UPDATE training_models SET state='evaluated' WHERE id=?",
                         (MODEL_ID,))
            conn.execute("UPDATE training_candidates SET state='stopping'")
        with self.assertRaisesRegex(ValueError, "停止"):
            lifecycle.publish(CANDIDATE_ID, MODEL_ID, DEPLOYMENT_ID, "admin")

    def test_rollback_rejects_synthetic_and_stopping_candidate(self):
        self.fx.seed_candidate()
        with db.db_session() as conn:
            conn.execute(
                "INSERT INTO training_deployments "
                "(id,model_key,model_id,model_version,service_url,activated_at,"
                "state,provenance_json) VALUES ('dep_old',?,?,?,?,?,'retired','{}')",
                (MODEL_ID, MODEL_ID, VERSION, "http://cand-x:8011",
                 timestamp()))
            conn.execute(
                "UPDATE training_models SET metadata_json=? WHERE id=?",
                (json.dumps({"inference_version": VERSION}), MODEL_ID))
        with self.assertRaisesRegex(ValueError, "非合成|合成"):
            lifecycle.rollback("dep_old", DEPLOYMENT_ID, MODEL_ID, "admin")
        with db.db_session() as conn:
            conn.execute(
                "UPDATE training_models SET metadata_json=? WHERE id=?",
                (json.dumps({"inference_version": VERSION,
                             "synthetic_only": False}), MODEL_ID))
        with db.db_session() as conn:
            conn.execute("UPDATE training_candidates SET state='stopping'")
        with self.assertRaisesRegex(ValueError, "候选已停止或失效"):
            lifecycle.rollback("dep_old", DEPLOYMENT_ID, MODEL_ID, "admin")

    def test_db_projection_carries_band_schema(self):
        with db.db_session() as conn:
            conn.execute(
                "INSERT INTO score_items (id,relpath,original_name,status,"
                "batch_date,ai_score_band_schema,created_at,updated_at) "
                "VALUES ('sc8','p','n','scored','b','siglip2_8band_v1',?,?)",
                (timestamp(), timestamp()))
            conn.execute(
                "INSERT INTO score_items (id,relpath,original_name,status,"
                "batch_date,created_at,updated_at) "
                "VALUES ('sc11','p','n','scored','b',?,?)",
                (timestamp(), timestamp()))
        rows = {r["id"]: r for r in db.list_score_items()}
        self.assertEqual(rows["sc8"]["ai_score_band_schema"],
                         "siglip2_8band_v1")
        self.assertEqual(rows["sc11"]["ai_score_band_schema"],
                         "legacy_review_bands_v1")
