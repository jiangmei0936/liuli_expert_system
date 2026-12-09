"""受控部署执行器普通回归：认证/路径/规格/指针/删除，全部假 Docker，不触守护进程。"""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("MODEL_CONTROL_DATA_DIR",
                      tempfile.mkdtemp(prefix="model-control-import-"))

from services.model_control import controller, settings


def _sha(value: str) -> str:
    return value * 64 if len(value) == 1 else value


class _Container:
    def __init__(self, labels, status="running"):
        self.labels, self.status = labels, status
        self.name = ""
        self.id = "ctr-" + (labels.get(settings.CANDIDATE_LABEL) or "x")[-8:]
        self.stopped = self.removed = False

    def reload(self):
        if self.removed:
            from docker.errors import NotFound
            raise NotFound("gone")

    def stop(self, timeout=10):
        self.stopped, self.status = True, "exited"

    def remove(self):
        self.removed = True


class _Docker:
    def __init__(self):
        self.containers_created = []
        self.containers = []
        self.images = mock.Mock()
        self.created_event = threading.Event()

    def containers_list(self, all=False, filters=None):
        wanted = [c for c in self.containers if not c.removed]
        wanted = [c for c in wanted if all or c.status == "running"]
        for label in (filters or {}).get("label") or []:
            key, _, value = label.partition("=")
            wanted = [c for c in wanted if (c.labels or {}).get(key) == value]
        return wanted


class _ContainerApi:
    def __init__(self, docker):
        self._docker = docker

    def list(self, all=False, filters=None):
        return self._docker.containers_list(all, filters)

    def run(self, image, **kwargs):
        container = _Container(kwargs["labels"])
        container.name = kwargs.get("name") or ""
        container.run_kwargs = {"image": image, **kwargs}
        self._docker.containers.append(container)
        self._docker.containers_created.append(container)
        self._docker.created_event.set()
        return container



def _await_persisted_container(fx, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        record = controller.load_candidate(fx.candidate_id)
        if record and record.get("container_id"):
            return record
        time.sleep(0.01)
    raise AssertionError("container_id 未持久化")

class Fixture:
    """临时数据根 + 合法 run 产物 + 假 Docker 客户端。"""

    def __init__(self, test, *, synthetic=False):
        self.root = Path(tempfile.mkdtemp(prefix="model-control-"))
        self.model_id = "model_" + "a" * 32
        self.job_id = "train_" + "a" * 32
        self.candidate_id = "candidate_" + "b" * 32
        self.checksum = "c" * 64
        self.version = "sha256:" + "d" * 64
        self.run = self.root / "training/runs" / self.job_id
        (self.run / "model/backbone").mkdir(parents=True)
        (self.run / "model/backbone/config.json").write_bytes(b"cfg")
        (self.run / "model/backbone/preprocessor_config.json").write_bytes(b"pre")
        (self.run / "model/best.pt").write_bytes(b"weights")
        (self.run / "last_state.pt").write_bytes(b"state")
        # 协议级固定产物：真实 TrainingJobSpec + 真实 sha256 + 三处指纹一致
        import hashlib

        from contracts.training_artifacts import file_sha256, inference_version
        ck_sha = file_sha256(self.run / "model/best.pt")
        self.checksum = ck_sha
        dataset = {"id": "ds1", "manifest_relpath": "d/m.json",
                   "manifest_sha256": "f" * 64}
        initial = {"id": "base", "bundle_relpath": "b",
                   "checkpoint_sha256": "0" * 64}
        recipe = {}
        runtime = {"torch": "2.8.0+cpu", "transformers": "4.57.6"}
        self.version = inference_version(self.run / "model", runtime, ck_sha)
        request = {"schema_version": 1, "id": self.job_id, "mode": "train",
                   "dataset": dataset, "initial_model": initial,
                   "recipe": recipe}
        bundle = {"family": "siglip2_ordinal8_multisource",
                  "job_id": self.job_id, "dataset_id": "ds1",
                  "initial_model_id": "base", "runtime": runtime,
                  "checkpoint_sha256": ck_sha, "inference_version": self.version,
                  "synthetic_only": synthetic, "deployment_ready": not synthetic}
        (self.run / "model/bundle.json").write_text(json.dumps(bundle))
        from contracts.training_recipe import TrainingJobSpec
        frozen = TrainingJobSpec.model_validate(request)
        report = {"dataset": frozen.dataset.model_dump(),
                  "initial_model": frozen.initial_model.model_dump(),
                  "recipe": frozen.recipe.model_dump(), "mode": "train",
                  "runtime": runtime, "synthetic_only": synthetic,
                  "test_cohort_sha256": "9" * 64,
                  "inference_version": self.version}
        (self.run / "report.json").write_text(json.dumps(report))
        (self.run / "request.json").write_text(json.dumps(request))
        result = {"job_id": self.job_id, "state": "succeeded",
                  "model_key": self.model_id, "dataset_id": "ds1",
                  "bundle_relpath": f"training/runs/{self.job_id}/model",
                  "checkpoint_relpath": f"training/runs/{self.job_id}/model/best.pt",
                  "report_relpath": f"training/runs/{self.job_id}/report.json",
                  "checkpoint_sha256": ck_sha,
                  "report_sha256": file_sha256(self.run / "report.json"),
                  "synthetic_only": synthetic,
                  "inference_version": self.version}
        (self.run / "result.json").write_text(json.dumps(result))
        self.token = self.root / "scorer.token"
        self.token.write_text("tok\n")
        self.docker = _Docker()
        patches = [
            mock.patch.object(settings, "DATA_DIR", self.root),
            mock.patch.object(settings, "HOST_DATA_DIR", self.root),
            mock.patch.object(settings, "DOCKER_NETWORK", "liuli-net"),
            mock.patch.object(settings, "SCORER_TOKEN_FILE", str(self.token)),
            mock.patch.object(settings, "SCORER_IMAGE", "liuli-scorer:test"),
            mock.patch.object(settings, "ALLOW_SYNTHETIC", synthetic),
            mock.patch.object(controller, "_docker", _Client(self.docker)),
            mock.patch.object(controller, "_docker_image_id", "img123"),
            mock.patch.object(controller, "_instance_lock_fd", None),
            mock.patch.object(controller, "_shutdown_flag", False),
            mock.patch.object(controller.requests, "get",
                              side_effect=controller.requests.ConnectionError("offline")),
        ]
        for patch in patches:
            patch.start()
            test.addCleanup(patch.stop)
        (self.root / "training/control").mkdir(parents=True, exist_ok=True)
        self.write_pointer()

    def write_pointer(self, model_id="art-score-clip", url="http://scorer:8011"):
        path = self.root / "training/control/scoring_backend.json"
        path.write_text(json.dumps({
            "schema_version": 1, "service_url": url,
            "model_id": model_id, "model_version": "v1"}))

    def owned_container(self, candidate_id=None, status="running"):
        cid = candidate_id or self.candidate_id
        container = _Container({settings.MANAGED_LABEL: "true",
                                settings.OWNER_LABEL: settings.OWNER_ID,
                                settings.CANDIDATE_LABEL: cid,
                                settings.MODEL_LABEL: self.model_id}, status)
        container.name = controller.candidate_container_name(cid)
        self.docker.containers.append(container)
        return container

    def spec(self, **overrides):
        values = {"candidate_id": self.candidate_id, "model_id": self.model_id,
                  "checkpoint_sha256": self.checksum, "inference_version": self.version}
        values.update(overrides)
        return values


class _Client:
    """最小 docker 客户端替身：containers.list/run + images.get。"""

    def __init__(self, docker):
        self.containers = _ContainerApi(docker)
        self.images = mock.Mock()


class ControllerCase(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture(self)

    def tearDown(self):
        self._wait_started()

    def _wait_started(self):
        """异步容器启动线程确定性收尾，断言/run_kwargs 前必须等它。"""
        for _ in range(50):
            threads = [t for t in threading.enumerate()
                       if t.name.startswith("candidate-")]
            if not threads:
                return
            for thread in threads:
                thread.join(timeout=0.5)

    def test_prepare_persists_and_starts_owned_container(self):
        record = controller.prepare(self.fx.spec())
        self._wait_started()
        self.assertEqual(record["state"], "starting")
        self.assertEqual(record["service_url"],
                         f"http://liuli-cand-{'b' * 32}:8011")
        self.assertTrue(controller.load_candidate(self.fx.candidate_id))
        created = self.fx.docker.containers_created
        self.assertEqual(len(created), 1)
        kwargs = created[0].run_kwargs
        self.assertEqual(kwargs["image"], "img123")  # 钉住的 image ID
        self.assertTrue(kwargs["read_only"])
        self.assertEqual(kwargs["nano_cpus"], 2_000_000_000)
        self.assertEqual(kwargs["mem_limit"], "12g")
        self.assertNotIn("ports", kwargs)  # 无宿主端口
        labels = kwargs["labels"]
        self.assertEqual(labels[settings.MANAGED_LABEL], "true")
        self.assertEqual(labels[settings.CANDIDATE_LABEL], self.fx.candidate_id)
        mounts = {(dict(m)["Target"], dict(m)["ReadOnly"])
                  for m in kwargs["mounts"]}
        self.assertEqual(mounts, {("/model", True), ("/secrets/scorer.token", True)})
        env = kwargs["environment"]
        self.assertEqual(env["SCORER_MODEL_KIND"], "siglip2_ordinal8")
        self.assertEqual(env["SCORER_MODEL_ID"], self.fx.model_id)
        self.assertNotIn("SCORER_ALLOW_SYNTHETIC", env)  # 非合成环境不下发

    def test_prepare_idempotent_and_conflict(self):
        first = controller.prepare(self.fx.spec())
        self._wait_started()
        again = controller.prepare(self.fx.spec())
        self.assertEqual(first["candidate_id"], again["candidate_id"])
        self.assertEqual(len(self.fx.docker.containers_created), 1)
        with self.assertRaises(FileExistsError):
            controller.prepare(self.fx.spec(checkpoint_sha256="e" * 64))

    def test_prepare_rejects_unmatched_receipt(self):
        (self.fx.run / "result.json").write_text(json.dumps({
            "job_id": self.fx.job_id, "state": "succeeded",
            "model_key": self.fx.model_id, "checkpoint_sha256": "f" * 64,
            "inference_version": self.fx.version}))
        with self.assertRaises(ValueError):
            controller.prepare(self.fx.spec())
        self.assertEqual(len(self.fx.docker.containers_created), 0)

    def test_prepare_rejects_synthetic_without_gate(self):
        # 全套产物 synthetic_only 一致，但环境无 flag+marker → 门拒
        self.fx2 = Fixture(self, synthetic=True)
        with self.assertRaisesRegex(ValueError, "合成"):
            controller.prepare(self.fx2.spec())

    def test_prepare_synthetic_allowed_with_marker_and_flag(self):
        fx = Fixture(self, synthetic=True)
        (fx.root / ".liuli-synthetic-only").write_text("synthetic qa")
        record = controller.prepare(fx.spec())
        self._wait_started()
        self.assertTrue(record["synthetic_only"])
        env = fx.docker.containers_created[0].run_kwargs["environment"]
        self.assertEqual(env["SCORER_ALLOW_SYNTHETIC"], "1")

    def test_max_active_candidates(self):
        for index in range(settings.MAX_MANAGED_ACTIVE):
            self.fx.owned_container(f"candidate_{'0' * 30}{index:02x}")
        # 外部 owner 的容器不占本执行器名额
        foreign = _Container({settings.MANAGED_LABEL: "true",
                              settings.OWNER_LABEL: "f" * 16,
                              settings.CANDIDATE_LABEL: "candidate_" + "8" * 32})
        foreign.name = "other-owner-cand"
        self.fx.docker.containers.append(foreign)
        with self.assertRaisesRegex(ValueError, "最多"):
            controller.prepare(self.fx.spec())

    def test_stop_refuses_live_pointer(self):
        record = controller.prepare(self.fx.spec())
        self.fx.write_pointer(model_id=self.fx.model_id, url=record["service_url"])
        with self.assertRaisesRegex(ValueError, "当前线上"):
            controller.stop(self.fx.candidate_id)

    def test_stop_terminates_own_container(self):
        controller.prepare(self.fx.spec())
        self._wait_started()
        record = controller.stop(self.fx.candidate_id)
        self.assertEqual(record["state"], "stopped")
        container = self.fx.docker.containers_created[0]
        self.assertTrue(container.stopped and container.removed)

    def test_stop_unknown_returns_none(self):
        self.assertIsNone(controller.stop("candidate_" + "9" * 32))

    def test_ready_reports_backend_consistency(self):
        payload = controller.readiness()
        self.assertTrue(payload["ready"])
        self.assertEqual(payload["active_backend_relpath"],
                         "training/control/scoring_backend.json")
        self.assertTrue(payload["active_backend_ok"])
        (self.fx.root / "training/control/scoring_backend.json").write_text("{bad")
        payload = controller.readiness()
        self.assertFalse(payload["active_backend_ok"])
        self.assertTrue(payload["active_backend_error"])

    def test_delete_plan_lists_only_two_weights(self):
        plan = controller.delete_plan(self.fx.model_id)
        relpaths = {item["relpath"] for item in plan["files"]}
        self.assertEqual(
            relpaths,
            {f"training/runs/{self.fx.job_id}/model/best.pt",
             f"training/runs/{self.fx.job_id}/last_state.pt"})

    def test_delete_cas_idempotent_and_preserves_artifacts(self):
        plan = controller.delete_plan(self.fx.model_id)
        with self.assertRaises(ValueError):
            controller.delete_model(self.fx.model_id, "model_other",
                                    plan["plan_sha256"])
        receipt = controller.delete_model(
            self.fx.model_id, self.fx.model_id, plan["plan_sha256"])
        self.assertEqual(receipt["state"], "deleted")
        self.assertFalse((self.fx.run / "model/best.pt").exists())
        self.assertFalse((self.fx.run / "last_state.pt").exists())
        # 只删两个权重：报告/bundle/request 一律保留
        self.assertTrue((self.fx.run / "report.json").exists())
        self.assertTrue((self.fx.run / "model/bundle.json").exists())
        self.assertTrue((self.fx.run / "request.json").exists())
        again = controller.delete_model(
            self.fx.model_id, self.fx.model_id, plan["plan_sha256"])
        self.assertEqual(again["plan_sha256"], plan["plan_sha256"])
        with self.assertRaises(FileExistsError):
            controller.delete_model(self.fx.model_id, self.fx.model_id, "0" * 64)

    def test_delete_refuses_live_and_running_mount(self):
        self.fx.write_pointer(model_id=self.fx.model_id)
        plan = controller.delete_plan(self.fx.model_id)
        with self.assertRaisesRegex(ValueError, "当前线上"):
            controller.delete_model(self.fx.model_id, self.fx.model_id,
                                    plan["plan_sha256"])
        self.fx.write_pointer()  # 恢复默认指针
        container = self.fx.owned_container()
        # 合法持久候选记录绑定该 running 容器（label 本身不算自有）
        controller._save_candidate({
            "candidate_id": self.fx.candidate_id, "spec": {},
            "state": "ready", "service_url": "http://x",
            "model_id": self.fx.model_id,
            "model_version": self.fx.version, "synthetic_only": False,
            "container_id": container.id, "error": None,
            "created_at": "t", "updated_at": "t"})
        with self.assertRaisesRegex(ValueError, "运行中"):
            controller.delete_model(self.fx.model_id, self.fx.model_id,
                                    plan["plan_sha256"])
        self.assertTrue((self.fx.run / "model/best.pt").exists())

    def test_delete_rejects_baseline_id(self):
        with self.assertRaises(ValueError):
            controller.delete_plan("baseline-siglip2")

    def test_recover_marks_orphaned_starting_failed(self):
        record = controller.prepare(self.fx.spec())
        self._wait_started()
        self.fx.docker.containers.clear()  # 容器消失
        stale = dict(record, state="starting")
        controller._save_candidate(stale)
        controller.recover()
        self.assertEqual(controller.load_candidate(
            self.fx.candidate_id)["state"], "failed")


class ApiAuthCase(unittest.TestCase):
    """HTTP 面：全部 /v1 含 ready 都要 Bearer；令牌文件缺失空白拒绝。"""

    def test_tokens_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            missing = Path(temp) / "missing.token"
            with mock.patch.object(settings, "TOKEN_FILE", str(missing)):
                self.assertEqual(settings.tokens(), set())
            empty = Path(temp) / "empty.token"
            empty.write_text("\n# comment\n")
            with mock.patch.object(settings, "TOKEN_FILE", str(empty)):
                self.assertEqual(settings.tokens(), set())
            good = Path(temp) / "good.token"
            good.write_text("alpha\nbeta\n")
            with mock.patch.object(settings, "TOKEN_FILE", str(good)):
                self.assertEqual(settings.tokens(), {"alpha", "beta"})


if __name__ == "__main__":
    unittest.main()


class ReworkCase(unittest.TestCase):
    """P4 复审修正窄域回归：Mount/Owner/墓碑/指针/续删。"""

    def setUp(self):
        self.fx = Fixture(self)

    def _mounts(self):
        for container in self.fx.docker.containers_created:
            return container.run_kwargs["mounts"]
        return None

    def test_mounts_are_sdk_mount_objects(self):
        from docker.types import Mount
        controller.prepare(self.fx.spec())
        self.assertTrue(self.fx.docker.created_event.wait(5))
        mounts = self._mounts()
        self.assertIsNotNone(mounts)
        for mount in mounts:
            self.assertIsInstance(mount, Mount)
            serialized = dict(mount)
            self.assertEqual(serialized["Type"], "bind")
            self.assertTrue(serialized["ReadOnly"])
            self.assertIn(serialized["Target"], ("/model", "/secrets/scorer.token"))
        model_mount = next(m for m in mounts if m["Target"] == "/model")
        self.assertTrue(model_mount["Source"].startswith(str(self.fx.root)))

    def test_status_persists_starting_to_ready(self):
        controller.prepare(self.fx.spec())
        self.assertTrue(self.fx.docker.created_event.wait(5))
        fx = self.fx

        class _Resp:
            status_code = 200

            def json(self):
                return {"ready": True, "model": {
                    "id": fx.model_id, "version": fx.version}}

        with mock.patch.object(controller.requests, "get",
                               return_value=_Resp()):
            record = controller.status(self.fx.candidate_id)
        self.assertEqual(record["state"], "ready")
        persisted = controller.load_candidate(self.fx.candidate_id)
        self.assertEqual(persisted["state"], "ready")

    def test_probe_ready_sends_bearer_and_pins_identity(self):
        record = {"candidate_id": self.fx.candidate_id, "state": "starting",
                  "service_url": "http://cand-x:8011", "spec": self.fx.spec(),
                  "model_id": self.fx.model_id,
                  "starting_since": __import__("time").time()}
        captured = {}

        fx = self.fx

        class _Resp:
            status_code = 200

            def json(self):
                return {"ready": True, "model": {
                    "id": fx.model_id,
                    "version": fx.version}}

        def fake_get(url, **kwargs):
            captured.update(kwargs)
            return _Resp()

        with mock.patch.object(controller.requests, "get", fake_get):
            self.assertEqual(controller._probe_ready(record), "ready")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer tok")
        self.assertFalse(captured["allow_redirects"])

    def test_probe_ready_times_out_after_300s(self):
        record = {"candidate_id": self.fx.candidate_id, "state": "starting",
                  "service_url": "http://cand-x:8011", "spec": self.fx.spec(),
                  "model_id": self.fx.model_id,
                  "starting_since": 0}
        self.assertEqual(controller._probe_ready(record), "failed")

    def test_stop_preaccept_tombstone_blocks_late_prepare(self):
        unknown = "candidate_" + "7" * 32
        spec = self.fx.spec(candidate_id=unknown)
        record = controller.stop(unknown, spec)
        self.assertEqual(record["state"], "stopped")
        self.assertTrue(record["stop_before_start"])
        late = controller.prepare(spec)
        self.assertEqual(late["state"], "stopped")
        self.assertFalse(self.fx.docker.containers_created)
        with self.assertRaises(FileExistsError):
            controller.stop(unknown, self.fx.spec(candidate_id=unknown,
                                                  model_id="model_" + "9" * 32))

    def test_stop_sdk_failure_keeps_stopping_retryable(self):
        controller.prepare(self.fx.spec())
        self.assertTrue(self.fx.docker.created_event.wait(5))
        container = self.fx.docker.containers_created[0]

        def bad_stop(timeout=10):
            raise RuntimeError("daemon down")

        container.stop = bad_stop
        record = controller.stop(self.fx.candidate_id)
        self.assertEqual(record["state"], "stopping")
        self.assertIn("停止失败", record["error"])
        container.stop = _Container.stop.__get__(container)
        fx = self.fx

        class _Idle:
            status_code = 200

            def json(self):
                return {"ready": True, "in_flight": 0, "model": {
                    "id": fx.model_id, "version": fx.version}}

        with mock.patch.object(controller.requests, "get",
                               return_value=_Idle()):
            retry = controller.stop(self.fx.candidate_id)
        self.assertEqual(retry["state"], "stopped")

    def test_incomplete_pointer_fails_closed(self):
        (self.fx.root / "training/control/scoring_backend.json").write_text(
            json.dumps({"schema_version": 1}))
        ready = controller.readiness()
        self.assertFalse(ready["active_backend_ok"])
        with self.assertRaisesRegex(ValueError, "不完整"):
            controller.backend_pointer()

    def test_missing_pointer_blocks_stop_and_delete(self):
        (self.fx.root / "training/control/scoring_backend.json").unlink()
        controller._save_candidate({
            "candidate_id": self.fx.candidate_id, "spec": self.fx.spec(),
            "state": "ready", "service_url": "http://cand-x:8011",
            "model_id": self.fx.model_id, "container_id": None,
            "error": None, "created_at": "t", "updated_at": "t"})
        with self.assertRaisesRegex(ValueError, "缺失"):
            controller.stop(self.fx.candidate_id, self.fx.spec())
        from contracts.model_control import model_files_plan
        real_plan = model_files_plan(self.fx.root, self.fx.model_id)
        with self.assertRaisesRegex(ValueError, "缺失"):
            controller.delete_model(self.fx.model_id, self.fx.model_id,
                                    real_plan["plan_sha256"])

    def test_foreign_owner_container_untouched(self):
        foreign = _Container({settings.MANAGED_LABEL: "true",
                              settings.OWNER_LABEL: "ffffffffffffffff",
                              settings.CANDIDATE_LABEL: self.fx.candidate_id,
                              settings.MODEL_LABEL: self.fx.model_id})
        foreign.name = "liuli-cand-" + "b" * 32
        self.fx.docker.containers.append(foreign)
        self.assertIsNone(controller._container_for(self.fx.candidate_id))
        record = controller.stop(self.fx.candidate_id, self.fx.spec())
        self.assertEqual(record["state"], "stopped")
        self.assertFalse(foreign.stopped)
        self.assertFalse(foreign.removed)

    def test_delete_resume_uses_original_plan(self):
        from contracts.model_control import model_files_plan
        plan = model_files_plan(self.fx.root, self.fx.model_id)
        # 真实崩溃点：第一个权重已 unlink，意图含原始冻结计划
        first = plan["files"][0]
        settings.data_path(first["relpath"]).unlink()
        receipt = {"model_id": self.fx.model_id,
                   "plan_sha256": plan["plan_sha256"], "state": "deletion_failed",
                   "plan": plan, "deleted": [first["relpath"]],
                   "errors": ["x"], "updated_at": "t"}
        controller._atomic_write(
            controller._receipt_path(self.fx.model_id), receipt)
        resumed = controller.delete_plan(self.fx.model_id)
        self.assertEqual(resumed["plan_sha256"], plan["plan_sha256"])
        self.assertEqual(resumed["progress"]["deleted"], [first["relpath"]])
        out = controller.delete_model(self.fx.model_id, self.fx.model_id,
                                      plan["plan_sha256"])
        self.assertEqual(out["state"], "deleted")
        # 两个权重都没了，但报告/回执/请求/bundle 全部保留
        self.assertFalse(self.fx.run.joinpath("model/best.pt").exists())
        self.assertFalse(self.fx.run.joinpath("last_state.pt").exists())
        self.assertTrue(self.fx.run.joinpath("report.json").exists())
        self.assertTrue(self.fx.run.joinpath("request.json").exists())
        self.assertTrue(self.fx.run.joinpath("model/bundle.json").exists())

    def test_delete_reappeared_file_is_conflict_not_success(self):
        from contracts.model_control import model_files_plan
        plan = model_files_plan(self.fx.root, self.fx.model_id)
        first = plan["files"][0]
        # 声称已删但文件仍在 → 重新出现即冲突，绝不删除/报成功
        receipt = {"model_id": self.fx.model_id,
                   "plan_sha256": plan["plan_sha256"], "state": "deletion_failed",
                   "plan": plan, "deleted": [first["relpath"]],
                   "errors": [], "updated_at": "t"}
        controller._atomic_write(
            controller._receipt_path(self.fx.model_id), receipt)
        out = controller.delete_model(self.fx.model_id, self.fx.model_id,
                                      plan["plan_sha256"])
        self.assertEqual(out["state"], "deletion_failed")
        self.assertTrue(settings.data_path(first["relpath"]).exists())

    def test_delete_changed_weight_is_conflict(self):
        from contracts.model_control import model_files_plan
        plan = model_files_plan(self.fx.root, self.fx.model_id)
        # 意图冻结后权重被换 → 与计划不符，不删
        receipt = {"model_id": self.fx.model_id,
                   "plan_sha256": plan["plan_sha256"], "state": "deletion_failed",
                   "plan": plan, "deleted": [], "errors": [], "updated_at": "t"}
        controller._atomic_write(
            controller._receipt_path(self.fx.model_id), receipt)
        (self.fx.run / "last_state.pt").write_bytes(b"different weights")
        out = controller.delete_model(self.fx.model_id, self.fx.model_id,
                                      plan["plan_sha256"])
        self.assertEqual(out["state"], "deletion_failed")
        self.assertTrue(self.fx.run.joinpath("last_state.pt").exists())

    def test_delete_retry_rechecks_current_pointer(self):
        from contracts.model_control import model_files_plan
        plan = model_files_plan(self.fx.root, self.fx.model_id)
        receipt = {"model_id": self.fx.model_id,
                   "plan_sha256": plan["plan_sha256"], "state": "deletion_failed",
                   "plan": plan, "deleted": [], "errors": [], "updated_at": "t"}
        controller._atomic_write(
            controller._receipt_path(self.fx.model_id), receipt)
        # 重试时目标模型已上线 → 拒绝
        self.fx.write_pointer(model_id=self.fx.model_id)
        with self.assertRaisesRegex(ValueError, "当前线上"):
            controller.delete_model(self.fx.model_id, self.fx.model_id,
                                    plan["plan_sha256"])
        self.assertTrue(self.fx.run.joinpath("model/best.pt").exists())

    def test_delete_holds_mutation_lock_during_unlink(self):
        import fcntl
        from contracts.model_control import model_files_plan
        plan = model_files_plan(self.fx.root, self.fx.model_id)
        entered = threading.Event()
        release = threading.Event()
        original_unlink = pathlib.Path.unlink

        def slow_unlink(path_obj, *a, **k):
            entered.set()
            release.wait(5)
            return original_unlink(path_obj, *a, **k)

        probe_result = []

        def try_lock():
            fd = os.open(str(self.fx.root / "training/control/lifecycle.lock"),
                         os.O_RDWR | os.O_CREAT)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    probe_result.append("acquired")
                except BlockingIOError:
                    probe_result.append("blocked")
            finally:
                os.close(fd)

        with mock.patch.object(pathlib.Path, "unlink", slow_unlink):
            thread = threading.Thread(
                target=controller.delete_model,
                args=(self.fx.model_id, self.fx.model_id, plan["plan_sha256"]))
            thread.start()
            self.assertTrue(entered.wait(5))
            try_lock()  # unlink 进行中共享锁必须仍被持有
            release.set()
            thread.join(10)
        self.assertEqual(probe_result, ["blocked"])
        self.assertFalse(self.fx.run.joinpath("model/best.pt").exists())

    def test_in_flight_busy_keeps_stopping_no_sdk_calls(self):
        controller.prepare(self.fx.spec())
        self.assertTrue(self.fx.docker.created_event.wait(5))
        container = self.fx.docker.containers_created[0]

        fx = self.fx

        class _Resp:
            status_code = 200

            def json(self):
                return {"ready": True, "in_flight": 3, "model": {
                    "id": fx.model_id, "version": fx.version}}

        with mock.patch.object(controller.requests, "get",
                               return_value=_Resp()):
            record = controller.stop(self.fx.candidate_id)
        self.assertEqual(record["state"], "stopping")
        self.assertIn("在途", record["error"])
        self.assertFalse(container.stopped)
        self.assertFalse(container.removed)

    def test_starting_server_503_can_be_cancelled(self):
        controller.prepare(self.fx.spec())
        self.assertTrue(self.fx.docker.created_event.wait(5))
        record = controller.load_candidate(self.fx.candidate_id)
        self.assertEqual(record["state"], "starting")
        container = self.fx.docker.containers_created[0]
        fx = self.fx

        class _Resp:
            status_code = 503

            def json(self):
                # 失败加载的精确回执：ready:false+身份吻合+严格 int 0
                return {"ready": False, "in_flight": 0, "model": {
                    "id": fx.model_id, "version": "unloaded"}}

        with mock.patch.object(controller.requests, "get",
                               return_value=_Resp()):
            record = controller.stop(self.fx.candidate_id)
        self.assertEqual(record["state"], "stopped")
        self.assertTrue(container.removed)

    def test_starting_503_without_idle_payload_not_stopped(self):
        # starting 非 200 不再盲目当闲置：空 body / in_flight>0 都阻断
        for payload in ("empty", 1):
            self.setUp()
            controller.prepare(self.fx.spec())
            self.assertTrue(self.fx.docker.created_event.wait(5))
            self.fx.docker.containers_created[0].status = "running"
            fx = self.fx

            class _Resp:
                status_code = 503

                def json(self):
                    if payload == "empty":
                        raise ValueError("empty body")
                    return {"ready": False, "in_flight": payload, "model": {
                        "id": fx.model_id, "version": "unloaded"}}

            with mock.patch.object(controller.requests, "get",
                                   return_value=_Resp()):
                record = controller.stop(self.fx.candidate_id)
            self.assertEqual(record["state"], "stopping", payload)
            self.assertFalse(self.fx.docker.containers_created[0].stopped)
            self.tearDown()

    def test_delete_blocked_by_mismatched_persisted_container_id(self):
        from contracts.model_control import model_files_plan
        plan = model_files_plan(self.fx.root, self.fx.model_id)
        # owner+model+name 全对，但持久记录绑定的 container_id 不符 → 阻断不删
        cid = "candidate_" + "7" * 32
        container = self.fx.owned_container(cid, status="exited")
        container.id = "ctr-AAAA"
        controller._save_candidate({
            "candidate_id": cid, "spec": {}, "state": "stopped",
            "service_url": None, "model_id": self.fx.model_id,
            "model_version": self.fx.version, "synthetic_only": False,
            "container_id": "ctr-OTHER", "error": None,
            "created_at": "t", "updated_at": "t"})
        with self.assertRaisesRegex(ValueError, "无法核实"):
            controller.delete_model(self.fx.model_id, self.fx.model_id,
                                    plan["plan_sha256"])
        self.assertFalse(container.removed)

    def test_reload_transport_error_is_not_gone(self):
        controller.prepare(self.fx.spec())
        self.assertTrue(self.fx.docker.created_event.wait(5))
        container = self.fx.docker.containers_created[0]

        def bad_reload():
            raise RuntimeError("daemon unreachable")

        def fake_remove():
            container.removed = True

        container.reload = bad_reload
        container.remove = fake_remove
        record = controller.stop(self.fx.candidate_id)
        self.assertEqual(record["state"], "stopping")
        self.assertIn("确认失败", record["error"])

    def test_persisted_container_id_mismatch_untouched(self):
        controller._save_candidate({
            "candidate_id": self.fx.candidate_id, "spec": self.fx.spec(),
            "state": "ready", "service_url": "http://cand-x:8011",
            "model_id": self.fx.model_id, "container_id": "ctr-AAAA",
            "error": None, "created_at": "t", "updated_at": "t"})
        other = self.fx.owned_container()
        other.id = "ctr-BBBB"
        record = controller.stop(self.fx.candidate_id)
        # 持久化 ID 不符的未核实容器：不碰它，且绝不报已停
        self.assertFalse(other.stopped)
        self.assertFalse(other.removed)
        self.assertEqual(record["state"], "stopping")
        self.assertIn("未核实", record["error"])

    def test_failed_load_503_with_idle_payload_allows_cleanup(self):
        controller.prepare(self.fx.spec())
        self.assertTrue(self.fx.docker.created_event.wait(5))
        self.fx.docker.containers_created[0].status = "running"
        # 加载失败常驻：记录置 stopping，容器仍在跑
        record = _await_persisted_container(self.fx)
        record["state"] = "stopping"
        fx = self.fx
        (self.fx.root / "training/control/candidates"
         / (self.fx.candidate_id + ".json")).write_text(json.dumps(record))

        class _Resp:
            status_code = 503

            def json(self):
                # 精确 payload：ready:false+身份 id 吻合+version unloaded+严格 int 0
                return {"ready": False, "in_flight": 0, "model": {
                    "id": fx.model_id, "version": "unloaded"}}

        with mock.patch.object(controller.requests, "get",
                               return_value=_Resp()):
            record = controller.stop(self.fx.candidate_id)
        self.assertEqual(record["state"], "stopped")
        self.assertTrue(self.fx.docker.containers[0].stopped)

    def test_503_with_in_flight_busy_still_blocks(self):
        controller.prepare(self.fx.spec())
        self.assertTrue(self.fx.docker.created_event.wait(5))
        self.fx.docker.containers_created[0].status = "running"
        record = _await_persisted_container(self.fx)
        record["state"] = "stopping"
        fx = self.fx
        (self.fx.root / "training/control/candidates"
         / (self.fx.candidate_id + ".json")).write_text(json.dumps(record))

        class _Resp:
            status_code = 503

            def json(self):
                return {"ready": False, "in_flight": 1, "model": {
                    "id": fx.model_id, "version": "unloaded"}}

        with mock.patch.object(controller.requests, "get",
                               return_value=_Resp()):
            record = controller.stop(self.fx.candidate_id)
        self.assertEqual(record["state"], "stopping")
        self.assertFalse(self.fx.docker.containers[0].stopped)

    def test_503_empty_body_not_idle(self):
        controller.prepare(self.fx.spec())
        self.assertTrue(self.fx.docker.created_event.wait(5))
        self.fx.docker.containers_created[0].status = "running"
        record = _await_persisted_container(self.fx)
        record["state"] = "stopping"
        fx = self.fx
        (self.fx.root / "training/control/candidates"
         / (self.fx.candidate_id + ".json")).write_text(json.dumps(record))

        class _Resp:
            status_code = 503

            def json(self):
                raise ValueError("empty body")

        with mock.patch.object(controller.requests, "get",
                               return_value=_Resp()):
            record = controller.stop(self.fx.candidate_id)
        self.assertEqual(record["state"], "stopping")
        self.assertFalse(self.fx.docker.containers[0].stopped)

    def test_ready_record_503_ready_false_not_auto_idle(self):
        # ready 记录不适用失败加载豁免：身份/活动量必须按就绪路径核实
        controller.prepare(self.fx.spec())
        self.assertTrue(self.fx.docker.created_event.wait(5))
        self.fx.docker.containers_created[0].status = "running"
        record = _await_persisted_container(self.fx)
        record["state"] = "ready"
        fx = self.fx
        (self.fx.root / "training/control/candidates"
         / (self.fx.candidate_id + ".json")).write_text(json.dumps(record))

        class _Resp:
            status_code = 503

            def json(self):
                return {"ready": False, "in_flight": 0, "model": {
                    "id": fx.model_id, "version": "unloaded"}}

        with mock.patch.object(controller.requests, "get",
                               return_value=_Resp()):
            record = controller.stop(self.fx.candidate_id)
        self.assertEqual(record["state"], "stopping")
        self.assertFalse(self.fx.docker.containers[0].stopped)

    def test_stopped_record_with_stray_claimed_stays_converging(self):
        tomb = controller.stop("candidate_" + "5" * 32,
                               self.fx.spec(candidate_id="candidate_" + "5" * 32))
        self.assertEqual(tomb["state"], "stopped")
        # 已 stopped 但出现挂本候选标签的异端容器：不得提前返回
        stray = _Container({settings.CANDIDATE_LABEL: "candidate_" + "5" * 32})
        self.fx.docker.containers.append(stray)
        record = controller.stop("candidate_" + "5" * 32)
        self.assertEqual(record["state"], "stopping")
        self.assertFalse(stray.removed)

    def test_delete_blocked_by_unverified_owned_model_container(self):
        from contracts.model_control import model_files_plan
        plan = model_files_plan(self.fx.root, self.fx.model_id)
        # 本 owner+model label 但名字不匹配的容器：阻断删除而非移除
        weird = _Container({settings.MANAGED_LABEL: "true",
                            settings.OWNER_LABEL: settings.OWNER_ID,
                            settings.CANDIDATE_LABEL: "candidate_" + "4" * 32,
                            settings.MODEL_LABEL: self.fx.model_id})
        weird.name = "not-the-expected-name"
        self.fx.docker.containers.append(weird)
        with self.assertRaisesRegex(ValueError, "无法核实"):
            controller.delete_model(self.fx.model_id, self.fx.model_id,
                                    plan["plan_sha256"])
        self.assertFalse(weird.removed)

    def test_ready_record_vanished_marks_failed_on_status(self):
        controller._save_candidate({
            "candidate_id": self.fx.candidate_id, "spec": self.fx.spec(),
            "state": "ready", "service_url": "http://cand-x:8011",
            "model_id": self.fx.model_id, "container_id": None,
            "error": None, "created_at": "t", "updated_at": "t"})
        record = controller.status(self.fx.candidate_id)
        self.assertEqual(record["state"], "failed")

    def test_shutdown_prevents_late_starter(self):
        controller._shutdown_flag = True
        spec = self.fx.spec()
        with self.assertRaises(RuntimeError):
            controller.prepare(spec)
        record = {"candidate_id": self.fx.candidate_id, "state": "starting",
                  "spec": spec}
        controller._start_container(record, __import__(
            "contracts.model_control", fromlist=["x"]).CandidateSpec(**spec))
        self.assertFalse(self.fx.docker.containers_created)

    def test_recover_keeps_stopping_while_container_runs(self):
        rec = {"candidate_id": self.fx.candidate_id, "spec": self.fx.spec(),
               "state": "stopping", "service_url": "http://cand-x:8011",
               "model_id": self.fx.model_id,
               "container_id": None, "error": None,
               "created_at": "t", "updated_at": "t"}
        controller._save_candidate(rec)
        owned = _Container({settings.MANAGED_LABEL: "true",
                            settings.OWNER_LABEL: settings.OWNER_ID,
                            settings.CANDIDATE_LABEL: self.fx.candidate_id,
                            settings.MODEL_LABEL: self.fx.model_id})
        owned.name = controller.candidate_container_name(self.fx.candidate_id)
        self.fx.docker.containers.append(owned)
        controller.recover()
        self.assertEqual(
            controller.load_candidate(self.fx.candidate_id)["state"], "stopping")
        owned.status = "exited"
        self.fx.docker.containers.remove(owned)
        controller.recover()
        self.assertEqual(
            controller.load_candidate(self.fx.candidate_id)["state"], "stopped")
