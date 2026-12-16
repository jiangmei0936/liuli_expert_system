"""评语生成模型调用适配器：多模态图片编码、思考强度映射与错误脱敏。

支持 OpenAI 兼容 Chat Completions（覆盖豆包官方 Volcengine Ark、Nonelinear GPT 与
Gemini）并预留自研模型 ``custom_self`` 适配钩子。不依赖第三方 LLM SDK，直接用
``requests``，所有异常经 ``scrub`` 脱敏。
"""

from __future__ import annotations

import base64
import io
import time
from pathlib import Path
from typing import Any, Dict, Tuple

import requests

from app.common.redact import scrub
from app.critique.config import resolve_api_key

_CONNECT_TIMEOUT = 15.0
_MAX_IMAGE_EDGE = 1536
_FALLBACK_PROMPT = "请对这张美术作品给出专业的 Markdown 格式评语。"


class CritiqueProviderError(RuntimeError):
    """模型调用失败或响应不可用。"""


def prepare_image_data_url(image_path: Path, *, max_edge: int = _MAX_IMAGE_EDGE) -> str:
    """将本地图片做 EXIF 纠偏与限边压缩，转为 JPEG data URL 供视觉模型读取。"""
    from PIL import Image, ImageOps

    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    try:
        with Image.open(image_path) as raw_img:
            img = ImageOps.exif_transpose(raw_img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            if max(img.width, img.height) > max_edge:
                img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=88, optimize=True)
    except Exception as exc:
        raise CritiqueProviderError(f"图片预处理失败: {scrub(str(exc))[:200]}") from exc
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def build_thinking_params(slot_cfg: Dict[str, Any]) -> Dict[str, Any]:
    """把统一的思考强度枚举映射到各服务商实际接受的请求字段。"""
    slot = slot_cfg["slot"]
    level = str(slot_cfg.get("thinking_level") or "off").strip().lower()
    base_url = str(slot_cfg.get("base_url") or "").lower()
    model = str(slot_cfg.get("model") or "").lower()

    if slot == "doubao" or "volces.com" in base_url:
        if level == "off":
            return {"thinking": {"type": "disabled"}}
        return {"reasoning_effort": level}

    if slot == "gemini" or "gemini" in model:
        if level == "off":
            # gemini-4-neon 等强制思考模型不接受关闭，留空由服务端默认或传 none
            if "gemini-4-neon" in model:
                return {"reasoning_effort": "low"}
            return {"reasoning_effort": "none"}
        if level == "minimal" and "gemini-4-neon" in model:
            return {"reasoning_effort": "low"}
        return {"reasoning_effort": level}

    if level == "off":
        return {"reasoning_effort": "none"}
    return {"reasoning_effort": level}


def build_chat_payload(
    slot_cfg: Dict[str, Any],
    *,
    image_data_url: str,
    prompt_override: str = "",
) -> Dict[str, Any]:
    """构造多模态 Chat Completions JSON 请求体。"""
    prompt = (
        prompt_override.strip()
        if prompt_override
        else (
            str(slot_cfg.get("default_prompt") or "").strip()
            if slot_cfg.get("needs_prompt")
            else ""
        )
    )
    messages = []
    if prompt:
        messages.append({"role": "system", "content": prompt})
    user_text = "请按照要求对这张作品生成评语。" if prompt else _FALLBACK_PROMPT
    messages.append(
        {
            "role": "user",
            "content": [
                {"type": "text", "text": user_text},
                {"type": "image_url", "image_url": {"url": image_data_url}},
            ],
        }
    )
    payload: Dict[str, Any] = {
        "model": slot_cfg["model"],
        "messages": messages,
        "max_tokens": int(slot_cfg.get("max_tokens") or 4096),
    }
    payload.update(build_thinking_params(slot_cfg))
    return payload


def _stringify_content(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, list):
        parts = []
        for item in raw:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in ("text", "output_text"):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(p.strip() for p in parts if p and p.strip()).strip()
    return str(raw).strip()


def extract_response(body: Any) -> Tuple[str, str, Dict[str, Any]]:
    """解析 OpenAI 兼容响应，提取 Markdown 文本、思考过程与 usage。"""
    if not isinstance(body, dict):
        raise CritiqueProviderError("模型返回格式异常（非 JSON 对象）")
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        detail = body.get("error") or body
        raise CritiqueProviderError(f"模型未返回有效结果: {scrub(str(detail))[:300]}")
    first = choices[0] if isinstance(choices[0], dict) else {}
    message = first.get("message") if isinstance(first.get("message"), dict) else {}
    finish = str(first.get("finish_reason") or "")
    content = _stringify_content(message.get("content"))
    reasoning = _stringify_content(
        message.get("reasoning_content") or message.get("reasoning")
    )
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    if not content:
        if finish == "length":
            raise CritiqueProviderError(
                "模型思考阶段耗尽 max_tokens 未输出正文，请在后台调大 max_tokens 或调低思考强度"
            )
        raise CritiqueProviderError("模型返回了空评语内容")
    return content, reasoning, usage


def _extract_http_error(resp: requests.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        detail = resp.text
    else:
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                detail = err.get("message") or err
            else:
                detail = err or body.get("detail") or body
        else:
            detail = body
    return f"HTTP {resp.status_code}: {scrub(str(detail or ''))[:320]}"


def _post_openai_chat(
    slot_cfg: Dict[str, Any], payload: Dict[str, Any], *, timeout_sec: float
) -> Tuple[str, str, Dict[str, Any], int]:
    base_url = str(slot_cfg.get("base_url") or "").strip().rstrip("/")
    if not base_url:
        raise CritiqueProviderError("未配置模型接口地址")
    api_key, _src = resolve_api_key(slot_cfg)
    if not api_key:
        raise CritiqueProviderError("未配置 API Key")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    started = time.monotonic()
    try:
        resp = requests.post(
            f"{base_url}/chat/completions",
            headers=headers,
            json=payload,
            timeout=(_CONNECT_TIMEOUT, timeout_sec),
            allow_redirects=False,
        )
    except requests.Timeout as exc:
        raise CritiqueProviderError(f"模型请求超时（>{int(timeout_sec)}s）") from exc
    except requests.RequestException as exc:
        raise CritiqueProviderError(
            f"模型接口连接失败: {scrub(str(exc))[:240]}"
        ) from exc
    latency_ms = int((time.monotonic() - started) * 1000)
    if resp.status_code != 200:
        raise CritiqueProviderError(_extract_http_error(resp))
    try:
        body = resp.json()
    except ValueError as exc:
        raise CritiqueProviderError("模型返回了非 JSON 响应") from exc
    content, reasoning, usage = extract_response(body)
    return content, reasoning, usage, latency_ms


_COMMENTARY_PATH = "/api/creation/commentary"
_TEMPLATES_PATH = "/api/creation/commentary/templates"
_LEGACY_STRIP_SUFFIXES = (
    "/api/creation/commentary/templates",
    "/api/creation/commentary",
    "/api/critique/commentary/templates",
    "/api/critique/commentary",
)
_MIME_FOR_UPLOAD = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}


def commentary_endpoint(base_url: str, *, templates: bool = False) -> str:
    """兼容填写根地址 http://host:8000 或完整路径 .../api/creation/commentary。"""
    clean = str(base_url or "").strip().rstrip("/")
    for suffix in _LEGACY_STRIP_SUFFIXES:
        if clean.endswith(suffix):
            clean = clean[: -len(suffix)].rstrip("/")
    return f"{clean}{_TEMPLATES_PATH if templates else _COMMENTARY_PATH}"


def _prepare_multipart_image(image_path: Path) -> Tuple[bytes, str, str]:
    """HEIC/HEIF 自动转 JPEG；其余受支持格式原样上传（超大图片适度压缩）。"""
    suffix = image_path.suffix.lower()
    raw = image_path.read_bytes()
    if suffix in _MIME_FOR_UPLOAD and len(raw) <= 15 * 1024 * 1024:
        return raw, image_path.name, _MIME_FOR_UPLOAD[suffix]
    from PIL import Image, ImageOps

    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    try:
        with Image.open(image_path) as raw_img:
            img = ImageOps.exif_transpose(raw_img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            if max(img.width, img.height) > _MAX_IMAGE_EDGE:
                img.thumbnail((_MAX_IMAGE_EDGE, _MAX_IMAGE_EDGE), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=90, optimize=True)
    except Exception as exc:
        raise CritiqueProviderError(f"图片转码失败: {scrub(str(exc))[:200]}") from exc
    return buf.getvalue(), f"{image_path.stem or 'artwork'}.jpg", "image/jpeg"


def _map_self_thinking(level: Any) -> str:
    raw = str(level or "disabled").strip().lower()
    if raw in ("disabled", "auto", "enabled"):
        return raw
    if raw == "off":
        return "disabled"
    return "enabled"


def _score_fields_from_local_scorer(image_path: Path) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """先调用本系统当前活动的评分服务取得分数档，统一以 score_band 交给自研评语接口。"""
    from app.scoring.bands import standard_band
    from app.scoring.models import ArtEvalError
    from app.scoring.service import score_image

    try:
        result = score_image(image_path, user_id="critique-self")
    except ArtEvalError as exc:
        raise CritiqueProviderError(f"系统评分模型打分失败: {scrub(str(exc))[:240]}") from exc
    except Exception as exc:
        raise CritiqueProviderError(f"系统评分模型调用异常: {scrub(str(exc))[:240]}") from exc

    if result.status != "ready":
        detail = scrub(result.comment or "未产出有效评分")[:200]
        raise CritiqueProviderError(f"系统评分模型未给出分档（{result.status}）：{detail}")

    label = str(result.score_label or "").strip()
    if not label and result.score_total is not None:
        label = standard_band("", result.score_total)
    if not label:
        raise CritiqueProviderError("系统评分模型返回了空分档")

    normalized_band = "0-49" if label == "50以下" else label
    form: Dict[str, str] = {"score_band": normalized_band}
    meta = {
        "scorer_score_label": label,
        "scorer_grade": result.grade,
    }
    return form, meta


def _call_self_model(
    slot_cfg: Dict[str, Any], image_path: Path
) -> Dict[str, Any]:
    """自研评语接口：本系统模型先打分 → multipart 调 POST /api/creation/commentary。"""
    base_url = str(slot_cfg.get("base_url") or "").strip()
    if not base_url:
        raise CritiqueProviderError("未配置自研评语接口地址")
    api_key, _src = resolve_api_key(slot_cfg)
    if not api_key:
        raise CritiqueProviderError("未配置自研评语 API Key，请在后台填写")

    started = time.monotonic()
    score_form, scorer_meta = _score_fields_from_local_scorer(image_path)
    img_bytes, img_name, img_mime = _prepare_multipart_image(image_path)

    form_data: Dict[str, str] = {
        **score_form,
        "template_id": str(slot_cfg.get("template_id") or "1").strip() or "1",
        "art_type": str(slot_cfg.get("art_type") or "auto").strip() or "auto",
        "include_score": "true" if slot_cfg.get("include_score", True) else "false",
        "thinking": _map_self_thinking(slot_cfg.get("thinking_level")),
        "stream": "false",
    }
    province = str(slot_cfg.get("province") or "").strip()
    if province:
        form_data["province"] = province

    url = commentary_endpoint(base_url, templates=False)
    timeout_sec = float(slot_cfg.get("timeout_sec") or 180)
    try:
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            data=form_data,
            files={"file": (img_name, img_bytes, img_mime)},
            timeout=(_CONNECT_TIMEOUT, timeout_sec),
            allow_redirects=False,
        )
    except requests.Timeout as exc:
        raise CritiqueProviderError(f"自研评语接口超时（>{int(timeout_sec)}s）") from exc
    except requests.RequestException as exc:
        raise CritiqueProviderError(
            f"自研评语接口连接失败: {scrub(str(exc))[:240]}"
        ) from exc

    latency_ms = int((time.monotonic() - started) * 1000)
    if resp.status_code != 200:
        raise CritiqueProviderError(_extract_http_error(resp))
    try:
        body = resp.json()
    except ValueError as exc:
        raise CritiqueProviderError("自研评语接口返回了非 JSON 响应") from exc
    if not isinstance(body, dict):
        raise CritiqueProviderError("自研评语接口响应格式异常")

    content = str(body.get("full_text") or body.get("commentary") or "").strip()
    if not content:
        raise CritiqueProviderError("自研评语接口返回了空评语")

    tpl = body.get("template") if isinstance(body.get("template"), dict) else {}
    usage = {
        **scorer_meta,
        "commentary_model": body.get("model") or "",
        "thinking": body.get("thinking") or form_data["thinking"],
        "template_id": tpl.get("id") or tpl.get("code") or form_data["template_id"],
        "template_name": tpl.get("name") or "",
        "commentary_elapsed_ms": body.get("elapsed_ms"),
    }
    return {
        "content_md": content,
        "reasoning_text": "",
        "usage": usage,
        "latency_ms": latency_ms,
    }


def generate_critique(
    slot_cfg: Dict[str, Any], image_path: Path
) -> Dict[str, Any]:
    """调用指定模型对本地图片生成 Markdown 评语。"""
    protocol = slot_cfg.get("protocol") or "openai_chat"
    if protocol == "custom_self":
        return _call_self_model(slot_cfg, image_path)
    image_data_url = prepare_image_data_url(image_path)
    payload = build_chat_payload(slot_cfg, image_data_url=image_data_url)
    timeout_sec = float(slot_cfg.get("timeout_sec") or 180)
    content, reasoning, usage, latency_ms = _post_openai_chat(
        slot_cfg, payload, timeout_sec=timeout_sec
    )
    return {
        "content_md": content,
        "reasoning_text": reasoning,
        "usage": usage,
        "latency_ms": latency_ms,
    }


def test_connection(slot_cfg: Dict[str, Any]) -> Dict[str, Any]:
    """管理端连通性探测：验证地址、Key、模型 ID 与思考参数。"""
    if slot_cfg.get("protocol") == "custom_self":
        return _test_self_connection(slot_cfg)
    probe_max_tokens = 1024 if slot_cfg["slot"] == "gemini" else 128
    payload: Dict[str, Any] = {
        "model": slot_cfg["model"],
        "messages": [{"role": "user", "content": "请回复 OK"}],
        "max_tokens": probe_max_tokens,
    }
    payload.update(build_thinking_params(slot_cfg))
    content, _reasoning, usage, latency_ms = _post_openai_chat(
        slot_cfg, payload, timeout_sec=min(45.0, float(slot_cfg.get("timeout_sec") or 45))
    )
    return {
        "ok": True,
        "model": slot_cfg["model"],
        "thinking_level": slot_cfg["thinking_level"],
        "latency_ms": latency_ms,
        "sample_reply": content[:80],
        "usage": usage,
    }


def _test_self_connection(slot_cfg: Dict[str, Any]) -> Dict[str, Any]:
    """探测自研评语模板接口 + 检查本系统评分服务就绪态（不消耗大模型 token）。"""
    base_url = str(slot_cfg.get("base_url") or "").strip()
    if not base_url:
        raise CritiqueProviderError("未配置自研评语接口地址")
    api_key, _src = resolve_api_key(slot_cfg)
    if not api_key:
        raise CritiqueProviderError("未配置 API Key")
    url = commentary_endpoint(base_url, templates=True)
    started = time.monotonic()
    try:
        resp = requests.get(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=(_CONNECT_TIMEOUT, 20.0),
            allow_redirects=False,
        )
    except requests.Timeout as exc:
        raise CritiqueProviderError("自研评语接口探测超时") from exc
    except requests.RequestException as exc:
        raise CritiqueProviderError(f"自研评语接口连接失败: {scrub(str(exc))[:240]}") from exc
    latency_ms = int((time.monotonic() - started) * 1000)
    if resp.status_code != 200:
        raise CritiqueProviderError(_extract_http_error(resp))
    try:
        body = resp.json()
    except ValueError as exc:
        raise CritiqueProviderError("自研评语接口返回了非 JSON 响应") from exc
    templates = body.get("templates") if isinstance(body, dict) else None
    tpl_count = len(templates) if isinstance(templates, list) else 0

    from app.scoring.service import health as scorer_health

    scorer_state = scorer_health()
    scorer_note = "本地评分服务就绪" if scorer_state.get("ok") else (
        f"本地评分服务未就绪（{scorer_state.get('detail', '不可用')}）"
    )
    return {
        "ok": True,
        "model": (body.get("default_model") if isinstance(body, dict) else None) or slot_cfg["model"],
        "thinking_level": _map_self_thinking(slot_cfg.get("thinking_level")),
        "latency_ms": latency_ms,
        "sample_reply": f"模板库正常（{tpl_count} 套）· {scorer_note}",
        "usage": {"templates_count": tpl_count, "scorer_ok": bool(scorer_state.get("ok"))},
    }
