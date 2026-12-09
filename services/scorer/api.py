"""独立评分 HTTP 服务：FastAPI 工厂 + /v1 路由（v1 契约见 contracts.scoring）。

只接收 multipart 上传字节，不接受文件路径或 URL。后端在 lifespan 里常驻
初始化一次；单 uvicorn worker，进程内并发由引擎闸门限制。
"""

from __future__ import annotations

import asyncio
import hmac
import io
import os
import logging
from contextlib import asynccontextmanager
from typing import Any, Callable, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

from app.common.redact import scrub
from contracts.scoring import API_VERSION, ModelIdentity, Readiness, ScoreEnvelope
from services.scorer import settings
from services.scorer.backends.torch_model import TorchScoringBackend
from services.scorer.engine import BackendBusy, BackendUnavailable, ScorerEngine

logger = logging.getLogger("scorer.api")

_MAX_UPLOAD_BYTES = 20 * 1024 * 1024


def _register_heif() -> None:
    """首个 PIL 校验前注册 HEIF 解码（pillow-heif 可用时），不强制依赖。"""
    try:
        import pillow_heif
    except ImportError:
        return
    pillow_heif.register_heif_opener()


def _check_token(request: Request) -> None:
    token = settings.api_token()
    if not token:
        return
    header = request.headers.get("authorization") or ""
    if not hmac.compare_digest(header, f"Bearer {token}"):
        raise HTTPException(401, "评分服务令牌无效")


def _validate_image(raw: bytes) -> None:
    """用 PIL 做一次可解码校验；HEIC 由 pillow_heif 注册后同样可解。

    PIL 是服务必需依赖：缺失时不得跳过校验，生产镜像必须安装解码依赖。
    """
    from PIL import Image

    try:
        with Image.open(io.BytesIO(raw)) as image:
            image.verify()
    except Exception:
        raise HTTPException(422, "无法识别的图片内容")


def default_backend() -> Any:
    """按 SCORER_MODEL_KIND 选后端：默认 native_pt 行为完全不变。"""
    kind = settings.model_kind()
    if kind == "siglip2_ordinal8":
        from services.scorer.backends.siglip2 import Siglip2ScoringBackend

        return Siglip2ScoringBackend(
            settings.bundle_path(),
            model_id=settings.model_id(),
            device=settings.model_device(),
            threads=settings.model_threads(),
            allow_synthetic=settings.allow_synthetic(),
            expected_checkpoint_sha256=settings.expected_checkpoint_sha256(),
        )
    return TorchScoringBackend()


def create_app(backend_factory: Optional[Callable[[], Any]] = None) -> FastAPI:
    if os.environ.get("SCORER_API_TOKEN_FILE"):
        settings.api_token()  # 令牌文件缺失/空在昂贵模型加载前 fail closed
    engine = ScorerEngine(
        backend_factory or default_backend,
        identity=ModelIdentity(id=settings.model_id(), version="unloaded"),
        max_concurrency=settings.max_concurrency(),
    )
    _register_heif()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # 重初始化放线程池：不阻塞事件循环；失败只影响就绪，不杀进程
        await asyncio.to_thread(engine.load)
        try:
            yield
        finally:
            await asyncio.to_thread(engine.close)

    app = FastAPI(title="liuli scoring service", lifespan=lifespan)
    app.state.engine = engine

    @app.get("/v1/health")
    def health() -> dict:
        return {
            "api_version": API_VERSION,
            "status": "alive",
            "model": engine.identity.model_dump(),
            "in_flight": engine.in_flight,
        }

    @app.get("/v1/ready")
    def ready(_: None = Depends(_check_token)) -> JSONResponse:
        payload = Readiness(
            api_version=API_VERSION,
            ready=engine.ready,
            model=engine.identity,
            in_flight=engine.in_flight,
            detail="" if engine.ready else (engine.init_error or "后端尚未初始化"),
        )
        return JSONResponse(
            payload.model_dump(), status_code=200 if engine.ready else 503
        )

    @app.post("/v1/score")
    async def score(
        request: Request,
        file: UploadFile = File(...),
        user_id: str = Form("local-scoring"),
    ) -> dict:
        _check_token(request)
        raw = await file.read(_MAX_UPLOAD_BYTES + 1)
        if len(raw) > _MAX_UPLOAD_BYTES:
            raise HTTPException(413, "图片过大（>20MiB）")
        if not raw:
            raise HTTPException(422, "图片文件为空")
        _validate_image(raw)
        try:
            image_url, result = await asyncio.to_thread(
                engine.evaluate,
                raw,
                filename=file.filename or "upload",
                user_id=user_id,
            )
        except BackendUnavailable as exc:
            raise HTTPException(
                503, f"评分后端未就绪: {scrub(str(exc))[:300]}"
            )
        except BackendBusy:
            raise HTTPException(429, "评分服务忙，请稍后重试")
        except Exception as exc:
            detail = scrub(str(exc) or exc.__class__.__name__)[:500]
            raise HTTPException(503, f"{exc.__class__.__name__}: {detail}")
        # 评分卡 metadata 里加后端溯源；不改既有 model_version/score 字段
        data = result.get("data") if isinstance(result, dict) else None
        if isinstance(data, dict):
            metadata = data.get("metadata")
            if isinstance(metadata, dict):
                metadata["scoring_backend_id"] = engine.identity.id
                metadata["scoring_backend_version"] = engine.identity.version
        envelope = ScoreEnvelope(
            api_version=API_VERSION,
            model=engine.identity,
            image_url=image_url,
            result=result,
        )
        return envelope.model_dump()

    return app
