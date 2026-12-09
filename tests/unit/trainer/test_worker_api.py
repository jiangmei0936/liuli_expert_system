"""普通 worker API/生命周期测试：不触碰数值路径，不启动真实 runner。

覆盖：强制 Bearer（含 ready）、提交幂等、排队取消无子进程、
启动恢复 interrupted、符号链接拒绝、日志字节上限脱敏、单实例锁、
process_entry 固定参数与父进程校验。
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("TRAINER_DATA_DIR", tempfile.mkdtemp(prefix="trainer-worker-test-"))

from services.trainer import api, settings, worker  # noqa: E402

# setUp 会把 _ensure_dispatcher patch 成 no-op；需要真实调度线程的用例直接
# 赋回这个引用（比 patcher.stop/start 更不易受测试顺序污染）。
_REAL_ENSURE_DISPATCHER = worker._ensure_dispatcher


def _spec(job_id: str, **overrides) -> dict:
    spec = {
        "id": job_id,
        "mode": "evaluate",
        "dataset": {
            "id": "ds_test",
            "manifest_relpath": "training/versions/ds_test/manifest.json",
            "manifest_sha256": "0" * 64,
        },
        "initial_model": {
            "id": "baseline-siglip2",
            "bundle_relpath": "training/models/baseline-siglip2",
            "checkpoint_sha256": "0" * 64,
        },
        "recipe": {},
    }
    spec.update(overrides)
    return spec


def _job_id(n: int) -> str:
    return "train_" + f"{n:032x}"


class WorkerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="trainer-unit-"))
        self._data = mock.patch.object(settings, "DATA_DIR", self.tmp)
        self._data.start()
        self.token_file = self.tmp / "token.txt"
        self.token_file.write_text("unit-token-abc\n")
        self._token = mock.patch.object(settings, "TOKEN_FILE", str(self.token_file))
        self._token.start()
        worker._shutdown = False
        # 阻止调度线程真正起子进程：本套件只测控制面
        self._dispatch = mock.patch.object(worker, "_ensure_dispatcher", lambda: None)
        self._dispatch.start()

    def tearDown(self):
        self._dispatch.stop()
        self._token.stop()
        self._data.stop()

    def client(self):
        from fastapi.testclient import TestClient
        return TestClient(api.app)

    def auth(self):
        return {"Authorization": "Bearer unit-token-abc"}

    def test_bearer_mandatory_everywhere(self):
        c = self.client()
        self.assertEqual(c.get("/v1/ready").status_code, 401)
        self.assertEqual(c.get("/v1/jobs").status_code, 401)
        self.assertEqual(c.post("/v1/jobs", json=_spec(_job_id(1))).status_code, 401)
        bad = c.get("/v1/ready", headers={"Authorization": "Bearer wrong"})
        self.assertEqual(bad.status_code, 401)
        ok = c.get("/v1/ready", headers=self.auth())
        self.assertEqual(ok.status_code, 200)

    def test_startup_fails_without_token(self):
        with mock.patch.object(settings, "TOKEN_FILE", str(self.tmp / "missing")):
            with self.assertRaises(RuntimeError):
                api.startup()

    def test_submit_idempotent_and_conflict(self):
        c = self.client()
        job_id = _job_id(2)
        first = c.post("/v1/jobs", json=_spec(job_id), headers=self.auth())
        self.assertEqual(first.status_code, 200, first.text)
        second = c.post("/v1/jobs", json=_spec(job_id), headers=self.auth())
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["job"]["id"], job_id)
        changed = _spec(job_id, mode="train")
        conflict = c.post("/v1/jobs", json=changed, headers=self.auth())
        self.assertEqual(conflict.status_code, 409)
        # 无效 spec（非法 id）→ 422
        bad = c.post("/v1/jobs", json=_spec("train_not_hex"), headers=self.auth())
        self.assertEqual(bad.status_code, 422)

    def test_malformed_id_rejected(self):
        c = self.client()
        r = c.get("/v1/jobs/train_" + "0" * 31, headers=self.auth())  # 31 位 hex
        self.assertEqual(r.status_code, 400)
        r = c.get("/v1/jobs/nothex_" + "0" * 32, headers=self.auth())
        self.assertEqual(r.status_code, 400)

    def test_symlink_escape_denied(self):
        job_id = _job_id(3)
        outside = self.tmp / "outside"
        outside.mkdir()
        link = settings.jobs_root() / job_id
        settings.jobs_root().mkdir(parents=True, exist_ok=True)
        link.symlink_to(outside)
        with self.assertRaises(ValueError):
            settings.job_dir(job_id)

    def test_queued_cancel_never_spawns_process(self):
        c = self.client()
        job_id = _job_id(4)
        with mock.patch.object(worker.subprocess, "Popen") as popen:
            r = c.post("/v1/jobs", json=_spec(job_id), headers=self.auth())
            self.assertEqual(r.status_code, 200)
            r = c.post(f"/v1/jobs/{job_id}/cancel", headers=self.auth())
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["job"]["state"], "cancelled")
            self.assertTrue((settings.run_dir(job_id) / "cancel.requested").exists())
            popen.assert_not_called()
            self.assertIsNone(worker._process)

    def test_terminal_cancel_idempotent(self):
        c = self.client()
        job_id = _job_id(5)
        c.post("/v1/jobs", json=_spec(job_id), headers=self.auth())
        c.post(f"/v1/jobs/{job_id}/cancel", headers=self.auth())
        marker = settings.run_dir(job_id) / "cancel.requested"
        marker.unlink()
        again = c.post(f"/v1/jobs/{job_id}/cancel", headers=self.auth())
        self.assertEqual(again.status_code, 200)
        self.assertFalse(marker.exists(), "终态取消不应再写标记")

    def test_recover_marks_interrupted_never_restarts(self):
        for index, state in ((10, "queued"), (11, "running")):
            job_id = _job_id(index)
            directory = settings.job_dir(job_id)
            directory.mkdir(parents=True)
            (directory / "job.json").write_text(json.dumps({
                "id": job_id, "state": state, "spec": _spec(job_id),
                "created_at": "2026-01-01", "updated_at": "2026-01-01"}))
        with mock.patch.object(worker.subprocess, "Popen") as popen:
            interrupted = worker.recover()
            self.assertEqual(sorted(interrupted), [_job_id(10), _job_id(11)])
            states = {j["id"]: j["state"] for j in worker.list_jobs()}
            self.assertEqual(states[_job_id(10)], "interrupted")
            self.assertEqual(states[_job_id(11)], "interrupted")
            popen.assert_not_called()

    def test_log_byte_cap_and_scrub(self):
        job_id = _job_id(6)
        directory = settings.job_dir(job_id)
        directory.mkdir(parents=True)
        (directory / "job.json").write_text(json.dumps(
            {"id": job_id, "state": "failed", "spec": _spec(job_id),
             "created_at": "2026-01-01", "updated_at": "2026-01-01"}))
        secret_tail = "x" * (settings.LOG_CAP_BYTES) + "Bearer secrettoken123456\n"
        (directory / "runner.log").write_text(secret_tail + "normal line\n")
        payload = worker.log(job_id)
        chunk = payload["chunks"][-1]
        self.assertEqual(chunk["source"], "runner.log")
        self.assertLessEqual(len(chunk["text"].encode("utf-8")), settings.LOG_CAP_BYTES)
        self.assertNotIn("secrettoken123456", chunk["text"])
        self.assertIn("***", chunk["text"])

    def test_instance_lock_single_holder(self):
        worker.acquire_instance_lock()
        try:
            with self.assertRaises(RuntimeError):
                worker.acquire_instance_lock()
        finally:
            import fcntl as _fcntl
            _fcntl.flock(worker._instance_lock_fd, _fcntl.LOCK_UN)
            os.close(worker._instance_lock_fd)
            worker._instance_lock_fd = None

    def test_cancel_tombstone_pre_submit(self):
        """受理前的取消固化墓碑：同 id 同 spec 提交幂等回 cancelled，异 spec 409。"""
        c = self.client()
        job_id = _job_id(20)
        spec = _spec(job_id)
        with mock.patch.object(worker.subprocess, "Popen") as popen:
            r = c.post(f"/v1/jobs/{job_id}/cancel", json=spec, headers=self.auth())
            self.assertEqual(r.status_code, 200, r.text)
            tomb = r.json()["job"]
            self.assertEqual(tomb["state"], "cancelled")
            self.assertTrue(tomb["cancel_requested"])
            self.assertTrue(
                (settings.run_dir(job_id) / "cancel.requested").exists())
            self.assertTrue(
                (settings.job_dir(job_id) / "request.json").exists())
            # 迟到受理：同 spec 提交幂等返回 cancelled，绝不排队
            late = c.post("/v1/jobs", json=spec, headers=self.auth())
            self.assertEqual(late.status_code, 200)
            self.assertEqual(late.json()["job"]["state"], "cancelled")
            # 异 spec 同 id → 409
            conflict = c.post("/v1/jobs", json=_spec(job_id, mode="train"),
                              headers=self.auth())
            self.assertEqual(conflict.status_code, 409)
            popen.assert_not_called()
            # 重启恢复不复活墓碑
            worker.recover()
            self.assertEqual(worker.load_job(job_id)["state"], "cancelled")
        # 无记录且无 spec → 404
        self.assertEqual(c.post(f"/v1/jobs/{_job_id(21)}/cancel",
                                headers=self.auth()).status_code, 404)
        # spec 内 id 与路径 id 不一致 → 409
        self.assertEqual(c.post(f"/v1/jobs/{_job_id(22)}/cancel",
                                json=_spec(_job_id(23)),
                                headers=self.auth()).status_code, 409)
        # 已有记录带异 spec 取消 → 409
        c.post("/v1/jobs", json=_spec(_job_id(24)), headers=self.auth())
        self.assertEqual(c.post(f"/v1/jobs/{_job_id(24)}/cancel",
                                json=_spec(_job_id(24), mode="train"),
                                headers=self.auth()).status_code, 409)

    def test_concurrent_submit_same_id_one_process(self):
        """同 id 并发提交：真实 dispatcher + 受控假子进程，恰好一次启动。"""
        worker._ensure_dispatcher = _REAL_ENSURE_DISPATCHER  # 真实调度线程
        c = self.client()
        job_id = _job_id(30)
        entered, release = threading.Event(), threading.Event()
        calls = []

        def fake_run(record):
            calls.append(record["id"])
            entered.set()
            release.wait(10)

        worker._shutdown = False
        try:
            with mock.patch.object(worker, "_run_subprocess", side_effect=fake_run):
                worker._ensure_dispatcher()
                barrier = threading.Barrier(3)
                results = []

                def post():
                    barrier.wait()
                    results.append(
                        c.post("/v1/jobs", json=_spec(job_id),
                               headers=self.auth()).status_code)

                threads = [threading.Thread(target=post) for _ in range(2)]
                for t in threads:
                    t.start()
                barrier.wait()
                for t in threads:
                    t.join(10)
                self.assertTrue(entered.wait(10), "真实 dispatcher 未启动任务")
                release.set()
                deadline = time.time() + 10
                while time.time() < deadline and worker._current_job is not None:
                    time.sleep(0.02)
        finally:
            worker._shutdown = True
            worker._dispatch_event.set()
            if worker._dispatcher is not None:
                worker._dispatcher.join(10)
            worker._shutdown = False
            worker._dispatcher = None
        self.assertEqual(sorted(results), [200, 200])
        self.assertEqual(calls, [job_id], "同 id 双提交必须只产生一次启动")
        jobs = [j for j in worker.list_jobs() if j["id"] == job_id]
        self.assertEqual(len(jobs), 1)

    def test_run_subprocess_refuses_after_shutdown(self):
        """shutdown 已提交：选中记录直接 interrupted，绝不产生子进程。"""
        job_id = _job_id(31)
        directory = settings.job_dir(job_id)
        directory.mkdir(parents=True)
        record = {"id": job_id, "state": "queued", "spec": _spec(job_id),
                  "cancel_requested": False,
                  "created_at": "x", "updated_at": "x"}
        (directory / "job.json").write_text(json.dumps(record))
        worker._shutdown = True
        try:
            with mock.patch.object(worker.subprocess, "Popen") as popen:
                worker._run_subprocess(record)
                popen.assert_not_called()
        finally:
            worker._shutdown = False
        self.assertEqual(worker.load_job(job_id)["state"], "interrupted")

    def test_shutdown_during_spawn_kills_own_child(self):
        """Popen 发布后 shutdown：宽限超时→只对自己进程组 SIGTERM。

        FakeProc 的 wait(timeout=None) 必须等 killpg 触发 dead 才返回，
        否则真超时——这才能证明 shutdown 确实推进了终止流程；
        pid 用绝不存在的值，os.killpg 全程被替身记录，绝不发真信号。
        """
        worker._ensure_dispatcher = _REAL_ENSURE_DISPATCHER  # 真实调度线程
        c = self.client()
        job_id = _job_id(32)
        entered, release = threading.Event(), threading.Event()
        spawned, kills = [], []
        fake_pid = 1_000_000_000  # 绝不存在的 pid：真 killpg 会立刻暴露

        class FakeProc:
            def __init__(self):
                self.pid = fake_pid
                self.dead = threading.Event()

            def poll(self):
                return 0 if self.dead.is_set() else None

            def wait(self, timeout=None):
                if self.dead.wait(timeout if timeout is not None else 30):
                    return 0
                raise subprocess.TimeoutExpired(cmd="fake-runner",
                                                timeout=timeout)

        def fake_popen(*args, **kwargs):
            proc = FakeProc()
            spawned.append(proc)
            entered.set()
            release.wait(10)
            return proc

        def fake_killpg(pid, sig):
            kills.append((pid, sig))
            for proc in spawned:
                if proc.pid == pid:
                    proc.dead.set()

        grace = settings.CANCEL_GRACE_SECONDS
        settings.CANCEL_GRACE_SECONDS = 0.01
        worker._shutdown = False
        try:
            with mock.patch.object(worker.subprocess, "Popen",
                                   side_effect=fake_popen), \
                 mock.patch.object(worker.os, "killpg",
                                   side_effect=fake_killpg):
                c.post("/v1/jobs", json=_spec(job_id), headers=self.auth())
                worker._ensure_dispatcher()
                self.assertTrue(entered.wait(10),
                                "调度线程应正在锁内执行 Popen")
                thread = threading.Thread(target=worker.shutdown)
                thread.start()
                release.set()
                thread.join(20)
            self.assertFalse(thread.is_alive())
        finally:
            settings.CANCEL_GRACE_SECONDS = grace
            worker._shutdown = False
            worker._dispatcher = None
            worker._process = None
            worker._current_job = None
        self.assertEqual(len(spawned), 1)
        self.assertEqual(kills, [(fake_pid, signal.SIGTERM)],
                         "shutdown 只能对自己的进程组发 SIGTERM，不得波及其它 pid")
        self.assertTrue(spawned[0].dead.is_set(),
                        "被发布的子进程必须被终止信号终结")

    def test_blocked_cancel_does_not_starve_event_loop(self):
        """worker.cancel 长时间阻塞时，同一 ASGI 事件循环上的 /v1/ready
        必须照常返回——cancel 经 run_in_threadpool 离开事件循环。
        用真实 ASGI transport + asyncio 任务编排；外部 Timer 只作
        防死锁兜底，断言 ready 在 cancel 放行之前完成。"""
        import httpx

        job_id = _job_id(50)
        spec = _spec(job_id)
        gate, entered = threading.Event(), threading.Event()
        watchdog = threading.Timer(20, gate.set)  # 兜底防死锁，非时序依据
        watchdog.daemon = True
        watchdog.start()

        def blocking_cancel(jid, spec_payload=None):
            entered.set()
            gate.wait(30)
            return {"id": jid, "state": "cancelled", "spec": spec_payload,
                    "cancel_requested": True, "created_at": "x",
                    "updated_at": "x"}

        async def run():
            transport = httpx.ASGITransport(app=api.app)
            async with httpx.AsyncClient(
                    transport=transport, base_url="http://test") as client:
                cancel_task = asyncio.ensure_future(
                    client.post(f"/v1/jobs/{job_id}/cancel",
                                json=spec, headers=self.auth()))
                self.assertTrue(await asyncio.to_thread(entered.wait, 10),
                                "worker.cancel 未在放行前进入阻塞")
                ready = await client.get("/v1/ready", headers=self.auth())
                self.assertEqual(ready.status_code, 200)
                self.assertFalse(
                    gate.is_set(),
                    "ready 必须在 cancel 放行之前完成（否则事件循环被阻塞）")
                gate.set()
                response = await asyncio.wait_for(cancel_task, 10)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["job"]["state"], "cancelled")

        try:
            with mock.patch.object(worker, "cancel",
                                   side_effect=blocking_cancel):
                asyncio.run(run())
        finally:
            gate.set()
            watchdog.cancel()

    def test_log_cap_unicode_boundary_clean(self):
        """字节截断落在 UTF-8 序列中间时：残缺字符被丢弃，不产生替代符。"""
        job_id = _job_id(40)
        directory = settings.job_dir(job_id)
        directory.mkdir(parents=True)
        (directory / "job.json").write_text(json.dumps(
            {"id": job_id, "state": "failed", "spec": _spec(job_id),
             "created_at": "2026-01-01", "updated_at": "2026-01-01"}))
        (directory / "runner.log").write_text(
            "中" * settings.LOG_CAP_BYTES, encoding="utf-8")  # 3 字节/字
        chunk = worker.log(job_id)["chunks"][-1]
        self.assertLessEqual(len(chunk["text"].encode("utf-8")),
                             settings.LOG_CAP_BYTES)
        self.assertNotIn("\ufffd", chunk["text"])
        self.assertTrue(chunk["text"].endswith("中"))

    def test_process_entry_prctl_failure_never_runs_runner(self):
        """prctl/libc 不可用 → fail-closed：SystemExit 且不执行 runner。"""
        from services.trainer import process_entry
        calls = []
        argv = ["process_entry", "--parent-pid", str(os.getppid()),
                "--request", "r", "--data-dir", "d"]
        with mock.patch.object(process_entry.sys, "argv", argv), \
             mock.patch.object(process_entry.ctypes, "CDLL",
                               side_effect=OSError("no libc")), \
             mock.patch.object(process_entry.runpy, "run_module",
                               side_effect=lambda *a, **k: calls.append(a)):
            with self.assertRaises(SystemExit):
                process_entry.main()
        with mock.patch.object(process_entry.sys, "argv", argv), \
             mock.patch.object(process_entry.sys, "platform", "darwin"), \
             mock.patch.object(process_entry.runpy, "run_module",
                               side_effect=lambda *a, **k: calls.append(a)):
            with self.assertRaises(SystemExit):
                process_entry.main()
        self.assertEqual(calls, [], "守护失败时绝不执行 runner")

    def test_parent_death_kills_owned_fake_child(self):
        """真实子进程：临时包内的假 runner + 复制的 process_entry 源码；
        父进程退出后子进程经 PR_SET_PDEATHSIG 自行退出，不留孤儿。
        不使用真实 runner/数值模型。"""
        tmp = Path(tempfile.mkdtemp(prefix="pdeath-"))
        pkg = tmp / "services" / "trainer"
        pkg.mkdir(parents=True)
        (tmp / "services" / "__init__.py").write_text("")
        (pkg / "__init__.py").write_text("")
        # 复制生产 process_entry 源码——测的是同一份实现，不是替身
        source = (settings.REPO_ROOT / "services" / "trainer" /
                  "process_entry.py").read_text()
        (pkg / "process_entry.py").write_text(source)
        started = tmp / "runner_started"
        marker = tmp / "runner_finished"
        (pkg / "runner.py").write_text(
            "import time, pathlib\n"
            f"pathlib.Path({str(started)!r}).write_text('go')\n"
            "time.sleep(30)\n"
            f"pathlib.Path({str(marker)!r}).write_text('done')\n")
        (tmp / "request.json").write_text("{}")
        # 中间父进程：spawn child → 记录 pid → 等 child 真正进入 runner →
        # 退出模拟 worker 死亡；这样测的是“armed 之后被 SIGTERM”而非启动竞态
        parent_script = (
            "import subprocess, sys, os, pathlib, time\n"
            f"env = dict(os.environ); env['PYTHONPATH'] = {str(tmp)!r}\n"
            "child = subprocess.Popen([sys.executable, '-m',\n"
            "    'services.trainer.process_entry', '--parent-pid', str(os.getpid()),\n"
            f"    '--request', {str(tmp / 'request.json')!r},\n"
            f"    '--data-dir', {str(tmp)!r}], env=env, cwd={str(tmp)!r})\n"
            f"pathlib.Path({str(tmp / 'child.pid')!r}).write_text(str(child.pid))\n"
            "deadline = time.time() + 20\n"
            f"while not pathlib.Path({str(started)!r}).exists() \\\n"
            "    and time.time() < deadline:\n"
            "    time.sleep(0.05)\n"
        )
        subprocess.run([sys.executable, "-c", parent_script], timeout=40)
        pid = int((tmp / "child.pid").read_text())
        deadline = time.time() + 15
        alive = True
        while time.time() < deadline:
            try:
                os.kill(pid, 0)
            except (ProcessLookupError, PermissionError):
                alive = False
                break
            time.sleep(0.1)
        self.assertFalse(alive, "父亡守护失效：子进程成为孤儿")
        self.assertTrue(started.exists(),
                        "子进程应先进入 runner 再被终止（否则测试无效）")
        self.assertFalse(marker.exists(), "runner 不应跑完 30s 睡眠")

    def test_process_entry_args_and_parent(self):
        from services.trainer import process_entry
        with self.assertRaises(SystemExit):
            process_entry._parse(["--request", "x"])
        args = process_entry._parse([
            "--parent-pid", "123", "--request", "r", "--data-dir", "d"])
        self.assertEqual(args["--parent-pid"], "123")
        # 父进程不匹配（传一个不是当前父进程的 pid）→ SystemExit，不执行 runner
        with mock.patch.object(process_entry.sys, "argv", [
                "process_entry", "--parent-pid", "999999",
                "--request", "r", "--data-dir", "d"]):
            with self.assertRaises(SystemExit):
                process_entry.main()
        # 父进程匹配 → 固定 argv 转发 runpy 到 runner 模块
        seen = {}
        def fake_run(module, run_name=None):
            seen["module"] = module
            seen["argv"] = list(process_entry.sys.argv)
        with mock.patch.object(process_entry.sys, "argv", [
                "process_entry", "--parent-pid", str(os.getppid()),
                "--request", "req.json", "--data-dir", "/tmp/d"]):
            with mock.patch.object(process_entry.runpy, "run_module", fake_run):
                process_entry.main()
        self.assertEqual(seen["module"], "services.trainer.runner")
        self.assertEqual(seen["argv"], [
            "services.trainer.runner", "--request", "req.json", "--data-dir", "/tmp/d"])


if __name__ == "__main__":
    unittest.main()
