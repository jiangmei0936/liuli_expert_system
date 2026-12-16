"""评语生成模型配置：多槽位默认值、原子落盘与 API Key 环境变量回退。

配置持久化在 ``data/config/critique_models.json``（可用 ``CRITIQUE_CONFIG_FILE``
覆盖），受 ``.gitignore`` 保护不入库。API Key 支持后台保存或由环境变量注入，
所有对外返回一律脱敏，绝不回显明文。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import urlparse

from app.config import DATA_DIR, ROOT

SCHEMA_VERSION = 1
_config_lock = threading.RLock()

SLOTS_ORDER: Tuple[str, ...] = ("doubao", "gpt", "gemini", "self")

THINKING_LABELS: Dict[str, str] = {
    "off": "关闭",
    "disabled": "关闭 (disabled)",
    "auto": "自动 (auto)",
    "enabled": "开启 (enabled)",
    "minimal": "极低",
    "low": "低",
    "medium": "中",
    "high": "高",
    "xhigh": "超高",
}

DEFAULT_CRITIQUE_PROMPT = (
    "你是一位拥有 15 年省级美术联考阅卷经验的中国美术高考评卷专家。"
    "请严格按照**中国美术高考（省级联考）分档评分标准**评阅用户上传的美术作品，"
    "严守联考阅卷尺度（切忌一味夸赞或虚高定档），并且**只给出分数档，严禁给出具体点分**"
    "（例如只写 `80-84分（良好档）`，不要出现 `82分`、`83.5分` 等具体分数）。"
    "请使用清晰的 Markdown 格式输出：\n\n"
    "### 分档标准（中国美术高考省级联考口径）\n"
    "- **90-94分（高分档 / 一类上）**：构图考究，造型精准生动，黑白灰或色彩大关系高级，空间体积与质感塑造深入，具备很强艺术表现力。\n"
    "- **85-89分（优秀档 / 一类卷）**：构图完整，比例结构准确，色调与明暗关系明确，主次虚实得当，画面完成度高。\n"
    "- **80-84分（良好档 / 二类上）**：大关系稳定、基本形较准，具备一定体积与色彩塑造能力，但局部结构、节奏或细节深入度仍有提升空间。\n"
    "- **75-79分（中等偏上 / 二类卷）**：基本构图与大色调尚可，但形体理解偏概念、明暗/冷暖层次偏平或局部发灰发腻。\n"
    "- **70-74分（中等档 / 三类上）**：能呈现基本画面意图，但存在明显造型偏差、构图失衡、画面灰闷花乱或塑造松散等问题。\n"
    "- **65-69分（中下档 / 三类下）**：造型比例与大关系均存在较多问题，塑造薄弱，画面较零散。\n"
    "- **60-64分（及格档 / 临界卷）**：构图、比例、透视、明暗或色彩基础问题突出，完成度偏低。\n"
    "- **60分以下（待提升 / 四类卷）**：基础造型与大关系尚未建立，存在严重结构透视错误或明显未完成。\n\n"
    "请严格按以下 Markdown 结构输出评语（顶部必须写明所属分数档，全文不得出现具体数字分）：\n\n"
    "## 综合分档：XX-XX分（XX档）\n"
    "- **画种判断**：（素描头像 / 素描静物 / 色彩静物 / 色彩风景 / 速写等）\n"
    "- **总评定性**：2–3 句话概括画面在联考阅卷中的档次定位与第一视觉印象。\n\n"
    "## 分维度分析\n"
    "| 维度 | 表现定级 | 具体分析 |\n"
    "| --- | :---: | --- |\n"
    "| 构图与比例 | 优/良/中/弱 | ... |\n"
    "| 造型与结构 | 优/良/中/弱 | ... |\n"
    "| 明暗 / 色彩关系 | 优/良/中/弱 | ... |\n"
    "| 空间层次与虚实 | 优/良/中/弱 | ... |\n"
    "| 细节塑造与完成度 | 优/良/中/弱 | ... |\n\n"
    "## 核心优点\n"
    "- 列出 2–3 个画面中真实成立的具体亮点\n\n"
    "## 主要扣分点\n"
    "- 指出 2–4 个在联考阅卷中最影响提档的问题及画面具体位置\n\n"
    "## 提档改进建议\n"
    "1. 按优先级给出 3 条具体、可落地的修改步骤与训练方向"
)

_SLOT_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "doubao": {
        "slot": "doubao",
        "label": "豆包 (Doubao)",
        "protocol": "openai_chat",
        "enabled": True,
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": "doubao-seed-2-1-pro-260915",
        "model_presets": [
            "doubao-seed-2-1-pro-260915",
            "doubao-seed-2-1-pro-260628",
            "doubao-seed-2-1-turbo-260628",
            "doubao-seed-2-1-lite-260915",
            "doubao-seed-2-0-pro-260215",
        ],
        "thinking_level": "low",
        "thinking_options": ["off", "minimal", "low", "medium", "high"],
        "needs_prompt": True,
        "default_prompt": DEFAULT_CRITIQUE_PROMPT,
        "max_tokens": 4096,
        "timeout_sec": 180,
        "env_key_vars": ["CRITIQUE_DOUBAO_API_KEY"],
    },
    "gpt": {
        "slot": "gpt",
        "label": "GPT",
        "protocol": "openai_chat",
        "enabled": True,
        "base_url": "https://api.nonelinear.com.cn/v1",
        "model": "gpt-6.2-astra",
        "model_presets": [
            "gpt-6.2-astra",
            "gpt-6.3-astra",
            "gpt-6.2-sol",
            "gpt-6-astra",
            "gpt-5.5-pro",
            "gpt-5.4-pro",
            "gpt-5.4",
        ],
        "thinking_level": "medium",
        "thinking_options": ["off", "low", "medium", "high", "xhigh"],
        "needs_prompt": True,
        "default_prompt": DEFAULT_CRITIQUE_PROMPT,
        "max_tokens": 4096,
        "timeout_sec": 180,
        "env_key_vars": ["CRITIQUE_GPT_API_KEY", "CRITIQUE_NONELINEAR_API_KEY"],
    },
    "gemini": {
        "slot": "gemini",
        "label": "Gemini",
        "protocol": "openai_chat",
        "enabled": True,
        "base_url": "https://api.nonelinear.com.cn/v1",
        "model": "gemini-4-neon",
        "model_presets": [
            "gemini-4-neon",
            "gemini-4-argon",
            "gemini-4-carbon",
            "gemini-4-hydrogen",
            "gemini-3.1-pro-preview",
            "gemini-3-flash-preview",
        ],
        "thinking_level": "medium",
        "thinking_options": ["low", "medium", "high", "off"],
        "needs_prompt": True,
        "default_prompt": DEFAULT_CRITIQUE_PROMPT,
        "max_tokens": 8192,
        "timeout_sec": 180,
        "env_key_vars": ["CRITIQUE_GEMINI_API_KEY", "CRITIQUE_NONELINEAR_API_KEY"],
    },
    "self": {
        "slot": "self",
        "label": "自研评语（系统打分）",
        "protocol": "custom_self",
        "enabled": True,
        "base_url": "http://47.108.67.130:8000",
        "model": "formal-commentary",
        "model_presets": [],
        "thinking_level": "disabled",
        "thinking_options": ["disabled", "auto", "enabled"],
        "needs_prompt": False,
        "default_prompt": "",
        "template_id": "1",
        "art_type": "auto",
        "province": "",
        "include_score": True,
        "max_tokens": 4096,
        "timeout_sec": 180,
        "env_key_vars": ["CRITIQUE_SELF_API_KEY"],
    },
}


class CritiqueConfigError(ValueError):
    """评语模型配置非法或损坏。"""


def config_file() -> Path:
    override = (os.environ.get("CRITIQUE_CONFIG_FILE") or "").strip()
    if not override:
        return DATA_DIR / "config" / "critique_models.json"
    path = Path(override)
    return path if path.is_absolute() else ROOT / path


def normalize_base_url(url: str, *, allow_empty: bool = False) -> str:
    text = (url or "").strip()
    if not text:
        if allow_empty:
            return ""
        raise CritiqueConfigError("接口地址不能为空")
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https"):
        raise CritiqueConfigError("接口地址必须是 http 或 https")
    if parsed.username or parsed.password:
        raise CritiqueConfigError("接口地址不允许内嵌凭证")
    if parsed.query or parsed.fragment:
        raise CritiqueConfigError("接口地址不允许包含 query 或 fragment")
    if not parsed.netloc:
        raise CritiqueConfigError("接口地址缺少主机名")
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def mask_api_key(key: str) -> str:
    text = (key or "").strip()
    if not text:
        return ""
    if len(text) <= 10:
        return "***"
    return f"{text[:4]}...{text[-4:]}"


def resolve_api_key(slot_cfg: Dict[str, Any]) -> Tuple[str, str]:
    """返回 (api_key, source)，source 为 config / env / none。"""
    stored = str(slot_cfg.get("api_key") or "").strip()
    if stored:
        return stored, "config"
    for var_name in slot_cfg.get("env_key_vars") or ():
        val = (os.environ.get(var_name) or "").strip()
        if val:
            return val, "env"
    return "", "none"


def _read_raw_overrides() -> Dict[str, Dict[str, Any]]:
    path = config_file()
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    slots = payload.get("slots")
    return slots if isinstance(slots, dict) else {}


def _write_raw_overrides(slots: Dict[str, Dict[str, Any]]) -> None:
    path = config_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": SCHEMA_VERSION, "slots": slots}
    tmp = tempfile.NamedTemporaryFile(
        "w", dir=str(path.parent), delete=False, encoding="utf-8"
    )
    try:
        with tmp:
            json.dump(payload, tmp, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp.name, 0o600)
        except OSError:
            pass
        os.replace(tmp.name, path)
    except BaseException:
        Path(tmp.name).unlink(missing_ok=True)
        raise


def _merge_slot(slot: str, saved: Dict[str, Any]) -> Dict[str, Any]:
    base = dict(_SLOT_DEFAULTS[slot])
    base["model_presets"] = list(base["model_presets"])
    base["thinking_options"] = list(base["thinking_options"])
    base["env_key_vars"] = list(base["env_key_vars"])
    base["api_key"] = ""
    for key in (
        "label",
        "enabled",
        "base_url",
        "model",
        "thinking_level",
        "default_prompt",
        "template_id",
        "art_type",
        "province",
        "include_score",
        "max_tokens",
        "timeout_sec",
        "api_key",
    ):
        if key in saved and saved[key] is not None:
            base[key] = saved[key]
    if not base["needs_prompt"]:
        base["default_prompt"] = ""
    return base


def _readiness(slot_cfg: Dict[str, Any]) -> Tuple[bool, str]:
    if not str(slot_cfg.get("base_url") or "").strip():
        return False, "未配置接口地址"
    if slot_cfg["protocol"] != "custom_self" and not str(slot_cfg.get("model") or "").strip():
        return False, "未配置模型 ID"
    api_key, _src = resolve_api_key(slot_cfg)
    if not api_key:
        return False, "未配置 API Key"
    return True, ""


def load_slot(slot: str) -> Dict[str, Any]:
    if slot not in _SLOT_DEFAULTS:
        raise CritiqueConfigError(f"未知模型槽位: {slot}")
    with _config_lock:
        saved = _read_raw_overrides().get(slot)
        return _merge_slot(slot, saved if isinstance(saved, dict) else {})


def load_all_slots() -> List[Dict[str, Any]]:
    with _config_lock:
        overrides = _read_raw_overrides()
        return [
            _merge_slot(slot, overrides[slot] if isinstance(overrides.get(slot), dict) else {})
            for slot in SLOTS_ORDER
        ]


def public_admin_slot(slot_cfg: Dict[str, Any]) -> Dict[str, Any]:
    api_key, source = resolve_api_key(slot_cfg)
    ready, reason = _readiness(slot_cfg)
    return {
        "slot": slot_cfg["slot"],
        "label": slot_cfg["label"],
        "protocol": slot_cfg["protocol"],
        "enabled": bool(slot_cfg["enabled"]),
        "base_url": slot_cfg["base_url"],
        "model": slot_cfg["model"],
        "model_presets": list(slot_cfg["model_presets"]),
        "thinking_level": slot_cfg["thinking_level"],
        "thinking_options": list(slot_cfg["thinking_options"]),
        "needs_prompt": bool(slot_cfg["needs_prompt"]),
        "default_prompt": slot_cfg["default_prompt"] if slot_cfg["needs_prompt"] else "",
        "template_id": str(slot_cfg.get("template_id") or "1"),
        "art_type": str(slot_cfg.get("art_type") or "auto"),
        "province": str(slot_cfg.get("province") or ""),
        "include_score": bool(slot_cfg.get("include_score", True)),
        "max_tokens": int(slot_cfg["max_tokens"]),
        "timeout_sec": int(slot_cfg["timeout_sec"]),
        "has_api_key": bool(api_key),
        "api_key_masked": mask_api_key(api_key),
        "api_key_source": source,
        "ready": ready,
        "ready_reason": reason,
        "env_key_vars": list(slot_cfg["env_key_vars"]),
    }


def public_user_slot(slot_cfg: Dict[str, Any]) -> Dict[str, Any]:
    ready, reason = _readiness(slot_cfg)
    return {
        "slot": slot_cfg["slot"],
        "label": slot_cfg["label"],
        "model": slot_cfg["model"],
        "thinking_level": slot_cfg["thinking_level"],
        "thinking_label": THINKING_LABELS.get(slot_cfg["thinking_level"], slot_cfg["thinking_level"]),
        "needs_prompt": bool(slot_cfg["needs_prompt"]),
        "ready": ready,
        "ready_reason": reason,
    }


def update_slot(slot: str, patch: Dict[str, Any]) -> Dict[str, Any]:
    if slot not in _SLOT_DEFAULTS:
        raise CritiqueConfigError(f"未知模型槽位: {slot}")
    with _config_lock:
        overrides = _read_raw_overrides()
        current = _merge_slot(
            slot, overrides[slot] if isinstance(overrides.get(slot), dict) else {}
        )
        updated = dict(current)

        if "label" in patch and patch["label"] is not None:
            label = str(patch["label"]).strip()
            if not label or len(label) > 40:
                raise CritiqueConfigError("显示名称长度需为 1–40 字符")
            updated["label"] = label

        if "enabled" in patch and patch["enabled"] is not None:
            updated["enabled"] = bool(patch["enabled"])

        if "base_url" in patch and patch["base_url"] is not None:
            updated["base_url"] = normalize_base_url(
                str(patch["base_url"]), allow_empty=False
            )

        if "model" in patch and patch["model"] is not None:
            model = str(patch["model"]).strip()
            if slot != "self" and not model:
                raise CritiqueConfigError("模型 ID 不能为空")
            if len(model) > 120:
                raise CritiqueConfigError("模型 ID 过长")
            updated["model"] = model or updated["model"]

        if "template_id" in patch and patch["template_id"] is not None:
            tpl = str(patch["template_id"]).strip() or "1"
            if len(tpl) > 64:
                raise CritiqueConfigError("模板标识过长")
            updated["template_id"] = tpl

        if "art_type" in patch and patch["art_type"] is not None:
            art_type = str(patch["art_type"]).strip() or "auto"
            if len(art_type) > 32:
                raise CritiqueConfigError("画种参数过长")
            updated["art_type"] = art_type

        if "province" in patch and patch["province"] is not None:
            province = str(patch["province"]).strip()
            if len(province) > 32:
                raise CritiqueConfigError("省份参数过长")
            updated["province"] = province

        if "include_score" in patch and patch["include_score"] is not None:
            updated["include_score"] = bool(patch["include_score"])

        if "thinking_level" in patch and patch["thinking_level"] is not None:
            level = str(patch["thinking_level"]).strip().lower()
            allowed = current["thinking_options"]
            if level not in allowed:
                raise CritiqueConfigError(
                    f"思考强度无效，支持：{' / '.join(allowed)}"
                )
            if slot == "gemini" and updated["model"] == "gemini-4-neon" and level == "minimal":
                raise CritiqueConfigError("gemini-4-neon 不支持 minimal 思考强度")
            updated["thinking_level"] = level

        if "max_tokens" in patch and patch["max_tokens"] is not None:
            max_tokens = int(patch["max_tokens"])
            if max_tokens < 64 or max_tokens > 32768:
                raise CritiqueConfigError("max_tokens 必须在 64–32768 之间")
            updated["max_tokens"] = max_tokens

        if "timeout_sec" in patch and patch["timeout_sec"] is not None:
            timeout_sec = int(patch["timeout_sec"])
            if timeout_sec < 10 or timeout_sec > 600:
                raise CritiqueConfigError("超时时间必须在 10–600 秒之间")
            updated["timeout_sec"] = timeout_sec

        if current["needs_prompt"]:
            if "default_prompt" in patch and patch["default_prompt"] is not None:
                prompt = str(patch["default_prompt"]).strip()
                if len(prompt) > 12000:
                    raise CritiqueConfigError("默认提示词不能超过 12000 字符")
                updated["default_prompt"] = prompt
        else:
            updated["default_prompt"] = ""

        if patch.get("clear_api_key"):
            updated["api_key"] = ""
        elif "api_key" in patch and patch["api_key"] is not None:
            new_key = str(patch["api_key"]).strip()
            if new_key:
                updated["api_key"] = new_key

        overrides[slot] = {
            "label": updated["label"],
            "enabled": updated["enabled"],
            "base_url": updated["base_url"],
            "model": updated["model"],
            "thinking_level": updated["thinking_level"],
            "default_prompt": updated["default_prompt"],
            "template_id": updated.get("template_id", "1"),
            "art_type": updated.get("art_type", "auto"),
            "province": updated.get("province", ""),
            "include_score": bool(updated.get("include_score", True)),
            "max_tokens": updated["max_tokens"],
            "timeout_sec": updated["timeout_sec"],
            "api_key": updated["api_key"],
        }
        _write_raw_overrides(overrides)
        return updated
