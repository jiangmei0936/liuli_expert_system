"""专家图像生成评价台 API。"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.gzip import GZipMiddleware

import pillow_heif

from app.critique.routes import admin_router as critique_admin_router
from app.critique.routes import router as critique_router
from app.scoring.categories import router as scoring_category_router
from app.scoring.categories import validate_category
from app.scoring.routes import router as scoring_service_router
from app.scoring.service import health as art_eval_health
from app.auth import (
    bootstrap_admins,
    clear_admin_cookie,
    clear_session_cookie,
    create_account,
    current_admin,
    current_user,
    hash_password,
    login_admin,
    login_user,
    logout_admin,
    logout_user,
    register_user,
    require_admin,
    require_user,
    set_admin_cookie,
    set_session_cookie,
    validate_password,
)
from app.config import (
    DATA_DIR,
    DEFAULT_CATEGORY,
    DEFAULT_SUBCATEGORY,
    LEGACY_REVIEW_BANDS,
    REVIEW_CATEGORIES,
    REVIEW_SCORE_BANDS,
    SCORE_BANDS,
    SCORES_DIR,
    STATIC_DIR,
    VERDICTS,
    bootstrap_env,
    ensure_dirs,
)
from app.db import (
    _decorate_score_item,
    clear_score_reviews,
    create_score_item,
    data_file,
    db_session,
    delete_item,
    delete_score_item,
    delete_user,
    delete_user_sessions,
    evaluations_by_user,
    evaluations_of_user,
    get_item,
    get_job,
    get_score_item,
    get_user_by_id,
    init_db,
    list_items,
    list_score_items,
    list_source_scores,
    list_users,
    public_user,
    reset_interrupted_scoring,
    requeue_score_items,
    score_item_exists,
    score_reviews_by_user,
    score_reviews_for_item,
    score_reviews_of_user,
    score_reviews_before_day,
    score_reviews_on_day,
    score_reviews_since,
    set_user_disabled,
    source_scores_map,
    update_score_item,
    update_user_password,
    upsert_evaluation,
    upsert_score_review,
    upsert_source_score,
)
from app.review_quota import (
    DAILY_TOTAL,
    band_of,
    category_of,
    expert_hist,
    pick_pending,
    quota_summary,
)
from app.scoring.queue import start_workers as start_scoring_workers
from app.training.dataset_routes import router as training_dataset_router
from app.training.feedback_routes import router as training_feedback_router
from app.training.job_routes import router as training_job_router
from app.training.lifecycle_routes import router as training_lifecycle_router
from app.training.predictions import StalePrediction
from app.training.routes import router as training_router
from app.eval_report import accuracy_overview
from app.stats import (
    generate_overview,
    per_batch_stats,
    per_user_stats,
    score_distribution,
    score_overview,
    user_score_summary,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("eval_image")

pillow_heif.register_heif_opener()

bootstrap_env()
ensure_dirs()
init_db()

app = FastAPI(title="AI Eval Image Debug", version="1.0.0")
app.include_router(scoring_service_router)
app.include_router(scoring_category_router)
app.include_router(training_router)
app.include_router(training_feedback_router)
app.include_router(training_dataset_router)
app.include_router(training_job_router)
app.include_router(training_lifecycle_router)
app.include_router(critique_router)
app.include_router(critique_admin_router)


class GZipExceptMediaMiddleware(GZipMiddleware):
    """/media/ 下全是已经压过的 JPEG/PNG，再 gzip 只烧 CPU 不减体积。"""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/media/"):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


class NoCacheStaticFiles(StaticFiles):
    """前端 JS/CSS 改得勤，默认没有 Cache-Control 时浏览器会按启发式缓存很久，
    专家端就会出现「明明发了新版却还在跑旧代码」。这里让它每次都做条件请求（命中就 304）。"""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "no-cache"
        return response


# 评分列表一次返回六千多条，未压缩 3.5MB；uvicorn 前面没有 nginx，压缩只能自己做
app.add_middleware(GZipExceptMediaMiddleware, minimum_size=1024, compresslevel=6)
app.mount("/static", NoCacheStaticFiles(directory=str(STATIC_DIR)), name="static")

MAX_UPLOAD_BYTES = 20 * 1024 * 1024


class AuthBody(BaseModel):
    username: str
    password: str


class EvalBody(BaseModel):
    score_band: str
    comment: str = ""


class NewUserBody(BaseModel):
    username: str
    password: str


class PasswordBody(BaseModel):
    password: str


class DisabledBody(BaseModel):
    disabled: bool


class IdsBody(BaseModel):
    ids: List[str]


class RetryFailedBody(BaseModel):
    status: str = "failed"


class ReviewBody(BaseModel):
    """对 AI 评分的审判：分数与评语各自判定；不认同要给修正分档，原因选填。"""

    score_verdict: str
    score_label_fixed: str = ""
    score_value_fixed: Optional[float] = None
    score_reason: str = ""
    comment_verdict: str
    comment_fixed: str = ""
    comment_reason: str = ""
    # 已知版本须显式绑定；重评后仍可引用教师实际所见的旧预测，未知 ID 一律 409
    prediction_id: Optional[str] = Field(default=None, max_length=80)


DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".heic", ".heif"}
_MIME_BY_SUFFIX = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".heic": "image/heic",
    ".heif": "image/heif",
}


_THUMB_DIR = DATA_DIR / ".thumbs"
_THUMB_MAX_WIDTH = 1600


def _thumb_cache_path(path: Path, width: int) -> Path:
    stat = path.stat()
    key = f"{path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}|{width}"
    return _THUMB_DIR / (hashlib.sha1(key.encode("utf-8")).hexdigest() + ".jpg")


def _thumb_for(path: Path, width: int) -> Optional[Path]:
    """按宽度缩一张 JPEG 并落盘缓存；缩不了就返回 None，让调用方退回原图。"""
    if path.suffix.lower() not in _IMAGE_SUFFIXES:
        return None
    target = _thumb_cache_path(path, width)
    if target.is_file():
        return target
    from PIL import Image, ImageOps

    with Image.open(path) as image:
        if image.width <= width:
            return None
        height = max(1, round(image.height * width / float(image.width)))
        # reducing_gap 让 JPEG 走 draft 解码，8MB 的原图缩到 480 宽约 190ms，比全量解码快一倍
        image.thumbnail((width, height), Image.Resampling.LANCZOS, reducing_gap=2.5)
        image = ImageOps.exif_transpose(image)
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / f"{target.name}.{uuid.uuid4().hex}.part"
        image.save(tmp, "JPEG", quality=82, optimize=True)
    tmp.replace(target)
    return target


def _media_file(path: Path, width: int = 0) -> FileResponse:
    """width 为 0 时原样返回后台上传的文件；给了宽度就返回缩略图，用于列表卡片。"""
    if width > 0:
        width = min(width, _THUMB_MAX_WIDTH)
        try:
            thumb = _thumb_for(path, width)
        except Exception:
            logging.getLogger(__name__).warning("缩略图生成失败，退回原图：%s", path)
            thumb = None
        if thumb is not None:
            path = thumb
    return FileResponse(
        path,
        media_type=_MIME_BY_SUFFIX.get(path.suffix.lower()),
        headers={
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _item_batch_date(item: Dict[str, Any]) -> str:
    return (item.get("batch_date") or str(item.get("created_at") or "")[:10] or "").strip()


def _unique_dates(rows: List[Dict[str, Any]]) -> List[str]:
    dates: List[str] = []
    seen = set()
    for row in rows:
        value = _item_batch_date(row)
        if value and value not in seen:
            seen.add(value)
            dates.append(value)
    dates.sort(reverse=True)
    return dates


def _validate_image_bytes(raw: bytes) -> None:
    if not raw:
        raise HTTPException(400, "空文件")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, "图片不能超过 20MB")
    try:
        from PIL import Image, ImageOps

        # verify() 只校验文件完整性、不解码像素；原 exif_transpose+load 会整图解码（约 66ms/张），
        # 批量送评时是纯冗余（工作台已读文件+算 md5），改用 verify() 后约 0.4ms/张。
        image = Image.open(io.BytesIO(raw))
        image.verify()
        image = Image.open(io.BytesIO(raw))
        orientation = image.getexif().get(274, 1)
        if orientation and orientation != 1:
            image = ImageOps.exif_transpose(image)
        width, height = image.size
    except Exception as exc:
        raise HTTPException(400, "不是有效图片") from exc
    if width < 64 or height < 64:
        raise HTTPException(400, "图片尺寸过小")


def _normalize_batch_date(raw: Optional[str]) -> str:
    value = (raw or "").strip()
    if not value:
        return date.today().isoformat()
    if not DATE_RE.match(value):
        raise HTTPException(400, "日期格式必须是 YYYY-MM-DD")
    return value


def _save_score_upload(raw: bytes, filename: str, batch_date: str) -> str:
    """评分图库按日归档到 data/scores/{日期}/，返回相对 data 的路径。"""
    target_dir = SCORES_DIR / batch_date
    target_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(filename).suffix.lower() or ".jpg"
    if suffix not in _IMAGE_SUFFIXES:
        suffix = ".jpg"
    stem = Path(filename).stem[:60] or "artwork"
    dest = target_dir / f"{stem}__{uuid.uuid4().hex[:10]}{suffix}"
    dest.write_bytes(raw)
    return str(dest.relative_to(DATA_DIR))


def _decorate_score_for_user(
    item: Dict[str, Any], reviews: Dict[str, Dict[str, Any]], *, brief: bool = False
) -> Dict[str, Any]:
    payload = dict(item)
    review = reviews.get(item["id"])
    payload["reviewed"] = bool(review)
    payload["my_review"] = review
    payload["image_view_url"] = f"/media/score/{item['id']}"
    # 七个类别之一，前端按它显示配额；认不出来的老图留空
    payload["review_category"] = category_of(item) or ""
    # 审判档按条目各自的分档版本下发：新旧结果混排时不会粘错档
    from app.scoring.bands import LEGACY_SCHEMA as _LEGACY_SCHEMA
    from app.scoring.bands import review_bands as _review_bands

    payload["score_bands"] = _review_bands(
        item.get("ai_score_band_schema") or _LEGACY_SCHEMA)
    # OSS 直链只在后台排查时有用，用户端一律走本地图，避免外链失效
    payload.pop("image_url", None)
    payload.pop("uploader_user_id", None)
    payload.pop("relpath", None)
    if brief:
        # 列表卡片只显示分档和画种，评语和维度留给详情页
        payload.pop("ai_comment", None)
        payload.pop("ai_card", None)
        payload.pop("ai_dimensions", None)
    return payload


def _decorate_for_user(item: Dict[str, Any], evals: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    payload = dict(item)
    evaluation = evals.get(item["id"])
    payload["evaluated"] = bool(evaluation)
    payload["my_eval"] = evaluation
    payload["original_url"] = f"/media/original/{item['id']}"
    payload["generated_url"] = (
        f"/media/generated/{item['id']}" if item.get("generated_relpath") else ""
    )
    payload.pop("metadata_json", None)
    return payload


@app.on_event("startup")
def on_startup() -> None:
    bootstrap_admins()
    try:
        recovered_score = reset_interrupted_scoring()
        logger.info("[Startup] recovered interrupted scoring items=%s", recovered_score)
    except Exception:
        logger.exception("[Startup] failed to recover interrupted scoring items")
    try:
        # 历史来源回填只认已登记的活动部署；没有部署就不给旧审判补来源
        from app.training import deployments as training_deployments
        from app.training import migration as training_migration
        from app.training import publication as training_publication

        training_publication.reconcile()  # 指针文件与 DB 对账只修元数据，不切换服务

        current_deployment = training_deployments.active()
        if current_deployment is not None:
            training_migration.migrate_current(current_deployment, legacy_offset="+00:00")
    except Exception:
        logger.exception("[Startup] training source migration failed")
    try:
        from app.critique.storage import recover_interrupted as recover_interrupted_critiques

        recovered_critiques = recover_interrupted_critiques()
        if recovered_critiques:
            logger.info("[Startup] recovered interrupted critique results=%s", recovered_critiques)
    except Exception:
        logger.exception("[Startup] failed to recover interrupted critique results")
    start_scoring_workers()
    logger.info("[Startup] scoring workers started")


# 页面本身不能缓存：它指向带版本号的 js/css，页面被缓存住就会一直加载老的资源
NO_CACHE_HEADERS = {"Cache-Control": "no-cache, must-revalidate"}


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html", headers=NO_CACHE_HEADERS)


@app.get("/admin")
def admin_page():
    return FileResponse(STATIC_DIR / "admin.html", headers=NO_CACHE_HEADERS)


@app.get("/admin/training")
def admin_training_page():
    return FileResponse(STATIC_DIR / "admin" / "training.html", headers=NO_CACHE_HEADERS)


@app.get("/api/health")
def health():
    return {"ok": True}


@app.post("/api/auth/register")
def api_register(body: AuthBody):
    user = register_user(body.username, body.password)
    _, token = login_user(body.username, body.password)
    payload = JSONResponse({"ok": True, "user": user})
    set_session_cookie(payload, token)
    return payload


@app.post("/api/auth/login")
def api_login(body: AuthBody):
    user, token = login_user(body.username, body.password)
    payload = JSONResponse({"ok": True, "user": user})
    set_session_cookie(payload, token)
    return payload


@app.post("/api/auth/logout")
def api_logout(request: Request):
    logout_user(request)
    payload = JSONResponse({"ok": True})
    clear_session_cookie(payload)
    return payload


@app.get("/api/auth/me")
def api_me(request: Request):
    user = current_user(request)
    if not user:
        return {"ok": True, "user": None}
    return {"ok": True, "user": user}


def require_any(request: Request) -> Dict:
    """专家和管理员都能看的资源（画种预设、评分原图）。"""
    who = current_user(request) or current_admin(request)
    if not who:
        raise HTTPException(401, "请先登录")
    return who


@app.get("/api/presets")
def api_presets(_who: Dict = Depends(require_any)):
    # 生图执行已移除，generate/repaint 恒为空；历史条目仍可查看/评价
    return {
        "ok": True,
        "default_category": DEFAULT_CATEGORY,
        "default_subcategory": DEFAULT_SUBCATEGORY,
        "score_bands": SCORE_BANDS,
        "review_categories": list(REVIEW_CATEGORIES),
        "generate": {},
        "repaint": {},
    }


@app.get("/api/items")
def api_items(request: Request, view: str = "pending", batch_date: Optional[str] = None):
    user = require_user(request)
    evals = evaluations_by_user(user["id"])
    all_rows = [_decorate_for_user(item, evals) for item in list_items()]
    dates = _unique_dates(all_rows)
    if batch_date:
        if not DATE_RE.match(batch_date):
            raise HTTPException(400, "日期格式必须是 YYYY-MM-DD")
        all_rows = [row for row in all_rows if _item_batch_date(row) == batch_date]

    def _is_pending_eval(row: Dict[str, Any]) -> bool:
        return (not row["evaluated"]) and row.get("status") != "failed"

    if view == "pending":
        rows = [row for row in all_rows if _is_pending_eval(row)]
    elif view == "done":
        rows = [row for row in all_rows if row["evaluated"]]
    else:
        rows = all_rows
    return {
        "ok": True,
        "items": rows,
        "pending_count": sum(1 for row in all_rows if _is_pending_eval(row)),
        "done_count": sum(1 for row in all_rows if row["evaluated"]),
        "total": len(all_rows),
        "view": view,
        "batch_date": batch_date or "",
        "dates": dates,
    }


@app.get("/api/items/{item_id}")
def api_item(item_id: str, request: Request):
    user = require_user(request)
    item = get_item(item_id)
    if not item:
        raise HTTPException(404, "作品不存在")
    evals = evaluations_by_user(user["id"])
    return {"ok": True, "item": _decorate_for_user(item, evals)}


@app.post("/api/items/{item_id}/eval")
def api_eval(item_id: str, body: EvalBody, request: Request):
    user = require_user(request)
    item = get_item(item_id)
    if not item or item.get("status") != "ready":
        raise HTTPException(404, "作品不存在或尚未生成完成")
    score_band = (body.score_band or "").strip()
    if score_band not in SCORE_BANDS:
        raise HTTPException(400, f"分数必须是 {' / '.join(SCORE_BANDS)}")
    comment = (body.comment or "").strip()
    evaluation = upsert_evaluation(item_id, user["id"], score_band, comment)
    return {"ok": True, "evaluation": evaluation}


@app.get("/api/score/items")
def api_score_items(request: Request, view: str = "pending", batch_date: Optional[str] = None):
    user = require_user(request)
    reviews = score_reviews_by_user(user["id"])
    # 只有拿到分数的条目才值得审判：门控拦截和失败的留给后台处理
    ready = [item for item in list_score_items() if item["status"] == "ready"]
    dates = _unique_dates(ready)
    if batch_date:
        if not DATE_RE.match(batch_date):
            raise HTTPException(400, "日期格式必须是 YYYY-MM-DD")
        ready = [item for item in ready if _item_batch_date(item) == batch_date]
    rows = [_decorate_score_for_user(item, reviews, brief=True) for item in ready]
    done_rows = [row for row in rows if row["reviewed"]]

    # 按专家累计最终分数段缺档推送：以全部历史（不含今天）为基准，缺档优先，一天一批
    used = expert_hist(score_reviews_before_day(user["id"], date.today().isoformat()))
    reviewed_today = len(score_reviews_on_day(user["id"], date.today().isoformat()))
    source_map = source_scores_map()
    pending_rows, _counts, pushed = pick_pending(
        rows,
        used=used,
        reviewed={row["id"] for row in done_rows},
        reviewed_today=reviewed_today,
        source_map=source_map,
    )
    if view == "pending":
        visible = pending_rows
    elif view == "done":
        visible = done_rows
    else:
        visible = rows
    return {
        "ok": True,
        "items": visible,
        "pending_count": len(pending_rows),
        "done_count": len(done_rows),
        "total": len(rows),
        "view": view,
        "batch_date": batch_date or "",
        "dates": dates,
        "score_bands": REVIEW_SCORE_BANDS,
        "quota": quota_summary(used=used, pushed=pushed, reviewed_today=reviewed_today),
        # 老「未分类」批次不落在七个类别里，仅用于展示画种标签
        "uncategorized": sum(1 for row in rows if not row.get("review_category")),
    }


@app.get("/api/score/items/{item_id}")
def api_score_item(item_id: str, request: Request):
    user = require_user(request)
    # 详情页需要完整评分卡（八维度明细）
    item = get_score_item(item_id)
    if not item or item["status"] != "ready":
        raise HTTPException(404, "评分条目不存在或还没评分完成")
    reviews = score_reviews_by_user(user["id"])
    return {
        "ok": True,
        "item": _decorate_score_for_user(item, reviews),
        "score_bands": REVIEW_SCORE_BANDS,
    }


@app.post("/api/score/items/{item_id}/review")
def api_score_review(item_id: str, body: ReviewBody, request: Request):
    user = require_user(request)
    item = get_score_item(item_id)
    if not item or item["status"] != "ready":
        raise HTTPException(404, "评分条目不存在或还没评分完成")

    existing_reviews = score_reviews_by_user(user["id"])
    # 每天总配额 120 张；改已经判过的那些不计新名额，第一次判定才卡
    if item_id not in existing_reviews:
        reviewed_today = len(score_reviews_on_day(user["id"], date.today().isoformat()))
        if reviewed_today >= DAILY_TOTAL:
            raise HTTPException(400, f"今天已经评满 {DAILY_TOTAL} 张，明天再来")

    score_verdict = (body.score_verdict or "").strip()
    comment_verdict = (body.comment_verdict or "").strip()
    if score_verdict not in VERDICTS or comment_verdict not in VERDICTS:
        raise HTTPException(400, "请分别判定分数和评价是否正确")

    score_label_fixed = (body.score_label_fixed or "").strip()
    score_reason = (body.score_reason or "").strip()
    score_value_fixed = body.score_value_fixed
    # 分档版本按本条目/绑定预测快照各自解析：新旧档不混算
    from app.scoring.bands import (
        LEGACY_SCHEMA as _LEGACY_SCHEMA,
        point_in_band,
        review_bands as _review_bands,
    )
    from app.training import predictions as _predictions

    schema = item.get("ai_score_band_schema") or _LEGACY_SCHEMA
    if body.prediction_id:
        try:
            with db_session() as _conn:
                _prediction = _predictions.for_review(_conn, item_id, body.prediction_id)
        except StalePrediction as exc:
            raise HTTPException(409, str(exc) or "AI 预测已更新，请刷新作品后重试") from exc
        schema = _prediction["label_schema"]
    if score_verdict == "disagree":
        bands = _review_bands(schema)
        if not bands:
            raise HTTPException(400, "该条目的分档版本不可用，请刷新后重试")
        # 老页面 / 旧草稿可能还在提交合并前的细分档（如 45-49），一律折算成「50以下」
        if schema in ("", _LEGACY_SCHEMA):
            score_label_fixed = LEGACY_REVIEW_BANDS.get(score_label_fixed, score_label_fixed)
        if score_label_fixed not in bands:
            raise HTTPException(400, "分数不正确时必须选择你认为正确的分档")
        # 原因选填：专家只判不给理由也收，别把人卡在这儿
        if score_value_fixed is not None and not point_in_band(
                score_value_fixed, score_label_fixed, schema):
            raise HTTPException(400, f"精确分数需要落在 {score_label_fixed} 区间内")
    else:
        score_label_fixed, score_reason, score_value_fixed = "", "", None

    comment_fixed = (body.comment_fixed or "").strip()
    comment_reason = (body.comment_reason or "").strip()
    if comment_verdict == "disagree":
        # 意见类不强制必填，允许只判不写；仍互相兜底回填
        if not comment_fixed:
            comment_fixed = comment_reason
        if not comment_reason:
            comment_reason = comment_fixed
    else:
        comment_fixed, comment_reason = "", ""

    try:
        review = upsert_score_review(
            item_id=item_id,
            user_id=user["id"],
            score_verdict=score_verdict,
            score_label_fixed=score_label_fixed,
            score_value_fixed=score_value_fixed,
            score_reason=score_reason,
            comment_verdict=comment_verdict,
            comment_fixed=comment_fixed,
            comment_reason=comment_reason,
            # 把当时的 AI 分数快照进审判记录，之后重评也不影响历史反馈的可比性
            ai_score_total=item.get("ai_score_total"),
            ai_score_label=item.get("ai_score_label") or "",
            prediction_id=body.prediction_id,
            score_band_schema=schema,
        )
    except StalePrediction as exc:
        raise HTTPException(409, str(exc) or "AI 预测已更新，请刷新作品后重试") from exc
    return {"ok": True, "review": review}


@app.get("/api/score/my-summary")
def api_my_score_summary(request: Request):
    """专家本人的今日 / 累计总结，用于「完成今日任务」弹窗。"""
    user = require_user(request)
    summary = user_score_summary(user["id"], day=date.today().isoformat())
    return {"ok": True, **summary}


@app.get("/media/score/{item_id}")
def media_score(item_id: str, request: Request, w: int = 0):
    require_any(request)
    item = get_score_item(item_id)
    if not item:
        raise HTTPException(404, "评分条目不存在")
    path = data_file(item["relpath"])
    if not path.is_file():
        raise HTTPException(404, "图片文件缺失")
    return _media_file(path, max(0, w))


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str, request: Request):
    require_user(request)
    job = get_job(job_id)
    if not job:
        raise HTTPException(404, "任务不存在")
    item = get_item(job["item_id"])
    return {"ok": True, "job": job, "item_status": (item or {}).get("status")}


@app.get("/media/original/{item_id}")
def media_original(item_id: str, request: Request, w: int = 0):
    require_any(request)
    item = get_item(item_id)
    if not item:
        raise HTTPException(404, "作品不存在")
    path = data_file(item["original_relpath"])
    if not path.is_file():
        raise HTTPException(404, "原图文件缺失")
    return _media_file(path, max(0, w))


@app.get("/media/generated/{item_id}")
def media_generated(item_id: str, request: Request, w: int = 0):
    require_any(request)
    item = get_item(item_id)
    if not item or not item.get("generated_relpath"):
        raise HTTPException(404, "生成图不存在")
    path = data_file(item["generated_relpath"])
    if not path.is_file():
        raise HTTPException(404, "生成图文件缺失")
    return _media_file(path, max(0, w))


# ── 后台管理 ────────────────────────────────────────────────


@app.post("/api/admin/auth/login")
def api_admin_login(body: AuthBody):
    admin, token = login_admin(body.username, body.password)
    payload = JSONResponse({"ok": True, "user": admin})
    set_admin_cookie(payload, token)
    return payload


@app.post("/api/admin/auth/logout")
def api_admin_logout(request: Request):
    logout_admin(request)
    payload = JSONResponse({"ok": True})
    clear_admin_cookie(payload)
    return payload


@app.get("/api/admin/auth/me")
def api_admin_me(request: Request):
    return {"ok": True, "user": current_admin(request)}


def _managed_user(user_id: str) -> Dict[str, Any]:
    """只允许后台操作普通专家账号，管理员账号由 ADMIN_USERNAMES 管，界面里动不了。"""
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(404, "账号不存在")
    if user.get("is_admin"):
        raise HTTPException(400, "管理员账号只能通过 ADMIN_USERNAMES 环境变量调整")
    return user


@app.post("/api/admin/users")
def api_admin_create_user(body: NewUserBody, _admin: Dict = Depends(require_admin)):
    user = create_account(body.username, body.password)
    return {"ok": True, "user": user}


@app.post("/api/admin/users/{user_id}/password")
def api_admin_reset_password(
    user_id: str, body: PasswordBody, _admin: Dict = Depends(require_admin)
):
    user = _managed_user(user_id)
    update_user_password(user_id, hash_password(validate_password(body.password)))
    # 改完密码原来的登录态就不该继续有效
    delete_user_sessions(user_id)
    return {"ok": True, "user": public_user(user)}


@app.post("/api/admin/users/{user_id}/disabled")
def api_admin_set_disabled(
    user_id: str, body: DisabledBody, _admin: Dict = Depends(require_admin)
):
    _managed_user(user_id)
    set_user_disabled(user_id, body.disabled)
    if body.disabled:
        delete_user_sessions(user_id)
    refreshed = get_user_by_id(user_id)
    return {"ok": True, "user": public_user(refreshed or {})}


@app.delete("/api/admin/users/{user_id}")
def api_admin_delete_user(user_id: str, _admin: Dict = Depends(require_admin)):
    user = _managed_user(user_id)
    removed = delete_user(user_id)
    return {"ok": True, "username": user["username"], "removed": removed}


@app.get("/api/admin/users/{user_id}/detail")
def api_admin_user_detail(user_id: str, _admin: Dict = Depends(require_admin)):
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(404, "账号不存在")
    return {
        "ok": True,
        "user": public_user(user),
        "score_reviews": score_reviews_of_user(user_id),
        "evaluations": evaluations_of_user(user_id),
    }


@app.get("/api/admin/users/{user_id}/summary")
def api_admin_user_summary(user_id: str, _admin: Dict = Depends(require_admin)):
    """单个专家今日 / 累计总结：评了多少画、与 AI 分档差几档。"""
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(404, "账号不存在")
    summary = user_score_summary(user_id, day=date.today().isoformat())
    return {"ok": True, "user": public_user(user), **summary}


@app.get("/api/admin/quota")
def api_admin_quota(_admin: Dict = Depends(require_admin)):
    """每位专家：累计（不含今天）的专家最终分数段分布 + 今日推送分布（缺档倾斜）。"""
    today = date.today().isoformat()
    ready_items = [item for item in list_score_items() if item["status"] == "ready"]
    source_map = source_scores_map()
    experts = []
    for user in list_users(include_admins=False):
        reviews = score_reviews_by_user(user["id"])
        used = expert_hist(score_reviews_before_day(user["id"], today))
        _picked, _counts, pushed = pick_pending(
            ready_items, used=used, reviewed=set(reviews.keys()), source_map=source_map
        )
        experts.append({
            "user_id": user["id"],
            "username": user["username"],
            "used": used,
            "pushed": pushed,
            "pending_count": len(_picked),
        })
    return {"ok": True, "day": today, "experts": experts}


@app.get("/api/admin/overview")
def api_admin_overview(_admin: Dict = Depends(require_admin)):
    return {
        "ok": True,
        "accuracy": accuracy_overview(),
        "score": score_overview(),
        "generate": generate_overview(),
        "distribution": score_distribution(),
        "art_eval": art_eval_health(),
    }


@app.get("/api/admin/users")
def api_admin_users(_admin: Dict = Depends(require_admin)):
    return {"ok": True, "users": per_user_stats()}


@app.get("/api/admin/batches")
def api_admin_batches(_admin: Dict = Depends(require_admin)):
    return {"ok": True, **per_batch_stats()}


@app.get("/api/admin/score-items")
def api_admin_score_items(
    _admin: Dict = Depends(require_admin),
    batch_date: Optional[str] = None,
    status: Optional[str] = None,
    with_reviews: bool = False,
    limit: int = 2000,
):
    rows = list_score_items(batch_date, with_card=True)
    if status:
        rows = [row for row in rows if row["status"] == status]
    capped = max(1, min(5000, limit))
    payload = []
    for row in rows[:capped]:
        item = _decorate_score_item(dict(row))
        item["image_view_url"] = f"/media/score/{item['id']}"
        if with_reviews:
            item["reviews"] = score_reviews_for_item(item["id"])
        item.pop("ai_card", None)
        item.pop("relpath", None)
        payload.append(item)
    return {"ok": True, "items": payload, "total": len(rows), "truncated": len(rows) > capped}


@app.get("/api/admin/generate-items")
def api_admin_generate_items(
    _admin: Dict = Depends(require_admin),
    batch_date: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 2000,
):
    rows = list_items()
    if batch_date:
        rows = [
            row
            for row in rows
            if (row.get("batch_date") or str(row.get("created_at") or "")[:10]) == batch_date
        ]
    if status:
        rows = [row for row in rows if row["status"] == status]
    capped = max(1, min(5000, limit))
    payload = []
    for row in rows[:capped]:
        item = {
            "id": row["id"],
            "original_name": row.get("original_name") or "",
            "batch_date": row.get("batch_date") or str(row.get("created_at") or "")[:10],
            "status": row.get("status"),
            "kind": row.get("kind"),
            "category": row.get("category"),
            "subcategory": row.get("subcategory"),
            "error": row.get("error"),
            "created_at": row.get("created_at"),
            "original_url": f"/media/original/{row['id']}",
            "generated_url": f"/media/generated/{row['id']}" if row.get("generated_relpath") else "",
        }
        payload.append(item)
    return {"ok": True, "items": payload, "total": len(rows), "truncated": len(rows) > capped}


def _delete_many(ids: List[str], deleter) -> Dict[str, Any]:
    removed, missing = [], []
    for item_id in ids:
        result = deleter(item_id)
        if result:
            removed.append(result)
        else:
            missing.append(item_id)
    return {"ok": True, "removed": removed, "missing": missing}


@app.delete("/api/admin/score-items/{item_id}")
def api_admin_delete_score_item(item_id: str, _admin: Dict = Depends(require_admin)):
    result = delete_score_item(item_id)
    if not result:
        raise HTTPException(404, "评分条目不存在")
    return {"ok": True, **result}


@app.post("/api/admin/score-items/bulk-delete")
def api_admin_bulk_delete_score(body: IdsBody, _admin: Dict = Depends(require_admin)):
    return _delete_many(body.ids, delete_score_item)


@app.delete("/api/admin/generate-items/{item_id}")
def api_admin_delete_generate_item(item_id: str, _admin: Dict = Depends(require_admin)):
    result = delete_item(item_id)
    if not result:
        raise HTTPException(404, "生图条目不存在")
    return {"ok": True, **result}


@app.post("/api/admin/generate-items/bulk-delete")
def api_admin_bulk_delete_generate(body: IdsBody, _admin: Dict = Depends(require_admin)):
    return _delete_many(body.ids, delete_item)


@app.post("/api/admin/score-items/{item_id}/rescore")
def api_admin_rescore(item_id: str, _admin: Dict = Depends(require_admin)):
    item = get_score_item(item_id)
    if not item:
        raise HTTPException(404, "评分条目不存在")
    if item["status"] in {"pending", "scoring"}:
        raise HTTPException(400, "这张已经在评分队列里")
    # 退回重评：清掉旧专家审判（重评后旧分数不再被拉回），再回队列重跑 AI
    cleared = clear_score_reviews(item_id)
    update_score_item(item_id, status="pending", error=None)
    return {"ok": True, "cleared_reviews": cleared}


@app.post("/api/admin/score-items/retry-failed")
def api_admin_retry_failed(body: RetryFailedBody, _admin: Dict = Depends(require_admin)):
    """把失败或被门控的评分图一次性重新入队，避免几百张逐条点重试。"""
    status = (body.status or "failed").strip()
    if status not in {"failed", "gated"}:
        raise HTTPException(400, "只能重试失败或被门控的条目")
    requeued = requeue_score_items(status)
    return {"ok": True, "requeued": requeued}


@app.post("/api/admin/score-items/re-score")
def api_admin_re_score(body: IdsBody, _admin: Dict = Depends(require_admin)):
    """Only reset to pending (keep expert reviews) for missing-AI backfill."""
    requeued = 0
    for item_id in (body.ids or []):
        item = get_score_item(item_id)
        if not item or item["status"] in {"pending", "scoring"}:
            continue
        update_score_item(item_id, status="pending", error=None)
        requeued += 1
    return {"ok": True, "requeued": requeued}


@app.get("/api/admin/score-reviews")
def api_admin_score_reviews(
    _admin: Dict = Depends(require_admin),
    updated_since: Optional[str] = None,
    limit: int = 5000,
):
    """增量拉取专家审判：updated_at ≥ updated_since（ISO 时间戳）。"""
    rows = score_reviews_since(updated_since) if updated_since else []
    capped = max(1, min(5000, limit))
    return {"ok": True, "reviews": rows[:capped], "total": len(rows)}


@app.get("/api/admin/source-scores")
def api_admin_source_scores(_admin: Dict = Depends(require_admin)):
    """拉取来源分数（image_id/scorer/score_band），供工作台统计与同步。"""
    rows = list_source_scores()
    return {"ok": True, "source_scores": rows, "total": len(rows)}


@app.post("/api/admin/library/score")
async def api_admin_upload_score(
    files: List[UploadFile] = File(...),
    batch_date: str = Form(""),
    review_category: str = Form(""),
    source: str = Form(""),
    subject: str = Form(""),
    scorer: str = Form(""),
    score_band: str = Form(""),
    _admin: Dict = Depends(require_admin),
):
    """上传评分图库：手绘作品原作，逐张送去 AI 评分。画种可选；来源分数（source/subject/scorer/score_band）可选。"""
    batch = _normalize_batch_date(batch_date)
    category = validate_category(review_category) or ""
    src = (source or "").strip()
    subj = (subject or "").strip()
    scr = (scorer or "").strip()
    band = (score_band or "").strip()
    accepted, skipped, errors = [], [], []
    for upload in files:
        filename = Path(upload.filename or "artwork.jpg").name
        try:
            raw = await upload.read()
            _validate_image_bytes(raw)
            if score_item_exists(filename, batch):
                skipped.append(filename)
                continue
            relpath = _save_score_upload(raw, filename, batch)
            item = create_score_item(
                batch_date=batch,
                relpath=relpath,
                original_name=filename,
                uploader_user_id=_admin["id"],
                review_category=category,
                md5=hashlib.md5(raw).hexdigest(),
                source=src,
                subject=subj,
            )
            src_result = None
            if scr and band:
                src_result = upsert_source_score(item["id"], scr, band)
            accepted.append({"id": item["id"], "name": filename, "source_score": src_result})
        except HTTPException as exc:
            errors.append({"name": filename, "error": exc.detail})
        except Exception as exc:
            logger.exception("[AdminUpload] score failed name=%s", filename)
            errors.append({"name": filename, "error": str(exc)[:200]})
    return {
        "ok": True,
        "batch_date": batch,
        "accepted": accepted,
        "skipped": skipped,
        "errors": errors,
    }


