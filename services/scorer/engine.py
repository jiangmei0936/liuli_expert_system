"""常驻评分引擎：单一后端实例、并发闸门、就绪与在途统计。"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional, Tuple

from app.common.redact import scrub
from contracts.scoring import ModelIdentity


class BackendUnavailable(RuntimeError):
    """后端尚未就绪（初始化失败或仍在加载）。"""


class BackendBusy(RuntimeError):
    """并发槽占满：调用方应收到 429。"""


class ScorerEngine:
    """lifespan 里 load 一次、close 一次；请求期只做闸门与转发。"""

    def __init__(
        self,
        backend_factory: Callable[[], Any],
        *,
        identity: ModelIdentity,
        max_concurrency: int,
    ):
        self._factory = backend_factory
        self.identity = identity
        self._slots = threading.BoundedSemaphore(max(1, max_concurrency))
        self._lock = threading.Lock()
        self._in_flight = 0
        self._backend: Any = None
        self._init_error: Optional[str] = None

    @property
    def ready(self) -> bool:
        return self._backend is not None

    @property
    def in_flight(self) -> int:
        with self._lock:
            return self._in_flight

    @property
    def init_error(self) -> Optional[str]:
        return self._init_error

    def load(self) -> None:
        """一次性初始化；失败留存脱敏错误并清理半成品后端，服务保持 unready。"""
        if self._backend is not None:
            return  # 已就绪：重复 load 是无操作
        backend = None
        identity = None
        try:
            backend = self._factory()
            backend.load()
            # 后端自检身份（checkpoint 指纹）必须先过契约校验；校验失败与
            # load 失败同样处理：关闭半成品后端并保持 unready
            raw_identity = getattr(backend, "identity", None)
            if raw_identity is not None:
                identity = ModelIdentity.model_validate(raw_identity)
        except Exception as exc:
            if backend is not None:
                try:
                    backend.close()  # 释放已建 scratch 等半成品资源
                except Exception:
                    pass
            message = scrub(str(exc) or exc.__class__.__name__)
            self._init_error = f"{exc.__class__.__name__}: {message}"[:500]
            return
        if identity is not None:
            self.identity = identity
        self._backend = backend

    def close(self) -> None:
        backend = self._backend
        self._backend = None
        if backend is not None:
            backend.close()

    def evaluate(
        self,
        raw: bytes,
        *,
        filename: str,
        user_id: str,
    ) -> Tuple[str, Dict[str, Any]]:
        if self._backend is None:
            raise BackendUnavailable(self._init_error or "评分后端尚未就绪")
        if not self._slots.acquire(blocking=False):
            raise BackendBusy("评分服务忙，请稍后重试")
        try:
            with self._lock:
                self._in_flight += 1
            try:
                return self._backend.evaluate(
                    raw, filename=filename, user_id=user_id
                )
            finally:
                with self._lock:
                    self._in_flight -= 1
        finally:
            self._slots.release()
