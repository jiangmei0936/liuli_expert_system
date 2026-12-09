"""trainer_client 响应校验：畸形/重定向/未知状态一律不信任。

覆盖：3xx 不算成功、JSON 非 dict/ok!=true/job 形状缺失/任务 id 不一致/
状态枚举未知、POST 与 GET 的错误类型区分（SubmissionUnknown vs
TrainerUnreachable vs WorkerRejected vs LookupError）、redirects 关闭、
cancel 携带冻结 spec。
"""

from __future__ import annotations

import unittest
from unittest import mock

import requests

from app.training import trainer_client

JID = "train_" + "0" * 32


class _Resp:
    def __init__(self, status: int, payload=None, json_error: bool = False):
        self.status_code = status
        self._payload = payload
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError("not json")
        return self._payload


def _job(job_id=JID, state="queued", spec=None):
    return {"ok": True, "job": {"id": job_id, "state": state, "spec": spec or {}}}


class ClientCase(unittest.TestCase):
    def test_redirect_not_followed_not_success(self):
        seen = {}

        def fake_get(url, **kw):
            seen.update(kw)
            return _Resp(302, {"ok": True})

        with mock.patch.object(trainer_client.requests, "get",
                               side_effect=fake_get):
            with self.assertRaises(trainer_client.TrainerUnreachable):
                trainer_client.job(JID)
        self.assertFalse(seen.get("allow_redirects"),
                         "必须显式 allow_redirects=False")

    def test_get_shape_validation(self):
        cases = [
            (_Resp(200, {"ok": False}), "ok!=true 必须拒绝"),
            (_Resp(200, ["not", "dict"]), "非 dict 必须拒绝"),
            (_Resp(200, {"ok": True}), "缺 job 必须拒绝"),
            (_Resp(200, _job("train_" + "f" * 32)), "id 不一致必须拒绝"),
            (_Resp(200, _job(state="bogus_state")), "未知状态必须拒绝"),
            (_Resp(200, None, json_error=True), "非 JSON 必须拒绝"),
        ]
        for response, message in cases:
            with self.subTest(message=message):
                with mock.patch.object(trainer_client.requests, "get",
                                       return_value=response):
                    with self.assertRaises(trainer_client.TrainerUnreachable):
                        trainer_client.job(JID)

    def test_post_malformed_is_submission_unknown(self):
        spec = {"id": JID}
        with mock.patch.object(trainer_client.requests, "post",
                               return_value=_Resp(200, {"ok": False})):
            with self.assertRaises(trainer_client.SubmissionUnknown):
                trainer_client.submit(spec)
        with mock.patch.object(trainer_client.requests, "post",
                               return_value=_Resp(200, None, json_error=True)):
            with self.assertRaises(trainer_client.SubmissionUnknown):
                trainer_client.submit(spec)

    def test_status_mapping(self):
        with mock.patch.object(trainer_client.requests, "post",
                               return_value=_Resp(404, {"detail": "x"})):
            with self.assertRaises(LookupError):
                trainer_client.cancel(JID)
        with mock.patch.object(trainer_client.requests, "post",
                               return_value=_Resp(409, {"detail": "占用"})):
            with self.assertRaises(trainer_client.WorkerRejected):
                trainer_client.submit({"id": JID})
        with mock.patch.object(trainer_client.requests, "post",
                               return_value=_Resp(500, {})):
            with self.assertRaises(trainer_client.SubmissionUnknown):
                trainer_client.submit({"id": JID})
        with mock.patch.object(trainer_client.requests, "get",
                               return_value=_Resp(401, {"detail": "令牌无效"})):
            with self.assertRaises(trainer_client.WorkerRejected):
                trainer_client.job(JID)

    def test_transport_errors(self):
        with mock.patch.object(trainer_client.requests, "post",
                               side_effect=requests.ConnectionError("refused")):
            with self.assertRaises(trainer_client.SubmissionUnknown):
                trainer_client.submit({"id": JID})
        with mock.patch.object(trainer_client.requests, "get",
                               side_effect=requests.Timeout("t")):
            with self.assertRaises(trainer_client.TrainerUnreachable):
                trainer_client.job(JID)

    def test_submit_404_is_worker_rejected(self):
        """POST 404（提交入口不存在）：确定性拒绝 WorkerRejected，
        不是 LookupError——Web 侧不能按"任务不在"继续轮询提交语义。"""
        with mock.patch.object(trainer_client.requests, "post",
                               return_value=_Resp(404, {"detail": "no route"})):
            with self.assertRaises(trainer_client.WorkerRejected):
                trainer_client.submit({"id": JID})

    def test_get_404_is_lookup_error(self):
        """GET/cancel 404 保持 LookupError：提交后确认与取消墓碑流程依赖它。"""
        with mock.patch.object(trainer_client.requests, "get",
                               return_value=_Resp(404, {"detail": "x"})):
            with self.assertRaises(LookupError):
                trainer_client.job(JID)
        with mock.patch.object(trainer_client.requests, "post",
                               return_value=_Resp(404, {"detail": "x"})):
            with self.assertRaises(LookupError):
                trainer_client.cancel(JID)

    def test_job_field_types_enforced(self):
        """state 非 str、spec/result/progress 非 dict 一律拒绝：
        GET→TrainerUnreachable，POST→SubmissionUnknown。"""
        cases = []
        for key, value in (("state", []), ("state", {}), ("spec", []),
                           ("result", []), ("progress", [])):
            payload = _job()
            payload["job"][key] = value
            cases.append((f"{key}={value!r}", payload))
        for name, payload in cases:
            with self.subTest(name):
                with mock.patch.object(trainer_client.requests, "get",
                                       return_value=_Resp(200, payload)):
                    with self.assertRaises(trainer_client.TrainerUnreachable):
                        trainer_client.job(JID)
                with mock.patch.object(trainer_client.requests, "post",
                                       return_value=_Resp(200, payload)):
                    with self.assertRaises(trainer_client.SubmissionUnknown):
                        trainer_client.submit({"id": JID})

    def test_cancel_sends_frozen_spec(self):
        seen = {}
        spec = {"id": JID, "mode": "evaluate"}

        def fake_post(url, json=None, **kw):
            seen["json"] = json
            return _Resp(200, _job(state="cancelled"))

        with mock.patch.object(trainer_client.requests, "post",
                               side_effect=fake_post):
            trainer_client.cancel(JID, spec)
        self.assertEqual(seen["json"], spec)

    def test_ready_and_logs_shapes(self):
        with mock.patch.object(trainer_client.requests, "get",
                               return_value=_Resp(200, {"ok": True})):
            self.assertEqual(trainer_client.ready(), {"ok": True})
        with mock.patch.object(trainer_client.requests, "get",
                               return_value=_Resp(200, {"ok": False})):
            with self.assertRaises(trainer_client.TrainerUnreachable):
                trainer_client.ready()
        with mock.patch.object(trainer_client.requests, "get",
                               return_value=_Resp(200, {"ok": True, "chunks": "x"})):
            with self.assertRaises(trainer_client.TrainerUnreachable):
                trainer_client.logs(JID)


if __name__ == "__main__":
    unittest.main()
