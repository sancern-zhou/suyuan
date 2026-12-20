"""Runtime accessors for the visual-rule tunables and recognition prompts.

Tolerances, confidence floors and prompts are exactly the variables a rule
iteration needs to change. Keeping them in ``semantic_review.yaml`` /
``visual_prompts.yaml`` (instead of inline literals and ``os.getenv`` calls)
means a candidate experiment can vary them through :func:`use_visual_overrides`
inside the evaluation process — no code change, no backend restart.

Precedence for the numeric profile: environment variable > YAML > built-in
default, so existing deployments keep their current behaviour. An override
supplied by an evaluation run replaces the whole effective profile, because the
run must execute exactly the configuration it declared.
"""

from __future__ import annotations

import hashlib
import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterable, Iterator

from app.services.ops_audit import config as _config

PROFILE_FILE = "semantic_review.yaml"
PROFILE_SECTION = "visual_rules"
PROMPTS_FILE = "visual_prompts.yaml"

DEFAULT_VISUAL_PROFILE: dict[str, Any] = {
    "value_tolerance": 0.05,
    "value_rel_tolerance": 0.01,
    # 季度气表：手持流量计照片读数对表单誊写值的实测偏差可达 ~1.4%，全局 1% 会误报。
    "quarterly_value_rel_tolerance": 0.02,
    "pm_membrane_value_tolerance": 0.001,
    "watermark_confidence_min": 0.85,
    "promotion_confidence_min": 0.85,
    "review_confidence_min": 0.7,
    # 每单识别名额不低于实际工单的峰值（2026-12-11 常规站单张工单最多 19 张可比对照片）。
    "max_attachments_per_order": 20,
    "concurrency": 8,
    "timeout_seconds": 90,
}

# 环境变量名 → 配置键。保持原有的运维调参入口；非法取值的处理：容差与数量直接报错
# （配置错误不应被吞掉），超时视为未设置、回退到 YAML 或内置默认。
_ENV_OVERRIDES = {
    "value_tolerance": "OPS_AUDIT_FLOW_VISUAL_VALUE_TOLERANCE",
    "value_rel_tolerance": "OPS_AUDIT_FLOW_VISUAL_VALUE_REL_TOLERANCE",
    "quarterly_value_rel_tolerance": "OPS_AUDIT_QUARTERLY_FLOW_VALUE_REL_TOLERANCE",
    "pm_membrane_value_tolerance": "OPS_AUDIT_PM_MEMBRANE_VISUAL_VALUE_TOLERANCE",
    "max_attachments_per_order": "OPS_AUDIT_OCR_MAX_ATTACHMENTS_PER_ORDER",
    "concurrency": "OPS_AUDIT_FLOW_VISUAL_CONCURRENCY",
    "timeout_seconds": "OPS_AUDIT_FLOW_VISUAL_TIMEOUT_SECONDS",
}

_OVERRIDE: ContextVar[dict[str, Any] | None] = ContextVar("ops_audit_visual_overrides", default=None)
# (路径, mtime, 大小) → 解析结果。候选实验会在子进程里整体替换配置目录，路径变化即失效。
_document_cache: dict[tuple[str, int, int], Any] = {}


def _load_document(name: str) -> Any:
    path = Path(_config.CONFIG_DIR) / name
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _document_cache:
        _document_cache[key] = _config.load_yaml_config(name, None)
    return _document_cache[key]


def _coerce(name: str, default: Any, raw: str) -> Any:
    if isinstance(default, bool):
        return raw.strip().lower() in {"1", "true", "on", "yes"}
    if isinstance(default, int):
        return max(1, int(raw))
    return float(raw)


def load_visual_profile() -> dict[str, Any]:
    """部署当前生效的视觉规则参数（环境变量 > YAML > 内置默认）。"""

    document = _load_document(PROFILE_FILE)
    section = document.get(PROFILE_SECTION) if isinstance(document, dict) else None
    profile = dict(DEFAULT_VISUAL_PROFILE)
    for key, value in (section or {}).items():
        if key not in profile or value is None:
            continue
        try:
            profile[key] = _coerce(key, DEFAULT_VISUAL_PROFILE[key], str(value))
        except (TypeError, ValueError):
            raise ValueError(
                f"{PROFILE_FILE} 的 {PROFILE_SECTION}.{key} 不是合法数值：{value!r}"
            ) from None
    for key, env_name in _ENV_OVERRIDES.items():
        raw = os.getenv(env_name)
        if raw in (None, ""):
            continue
        try:
            profile[key] = _coerce(key, DEFAULT_VISUAL_PROFILE[key], raw)
        except (TypeError, ValueError):
            if key != "timeout_seconds":
                raise ValueError(f"环境变量 {env_name} 不是合法数值：{raw!r}") from None
    return profile


def visual_profile() -> dict[str, Any]:
    """当前上下文生效的视觉规则参数；评测候选实验里就是它声明的那一份。"""

    override = _OVERRIDE.get()
    if override is not None and override.get("profile") is not None:
        return dict(override["profile"])
    return load_visual_profile()


def load_visual_prompts() -> dict[str, str]:
    document = _load_document(PROMPTS_FILE)
    if not isinstance(document, dict):
        return {}
    return {str(key): str(value) for key, value in document.items()}


def visual_prompt(key: str, **fields: Any) -> str:
    """按任务名取识别提示词；``{{name}}`` 占位符用 ``fields`` 原样替换。"""

    override = _OVERRIDE.get()
    prompts = override.get("prompts") if override is not None else None
    if prompts is None:
        prompts = load_visual_prompts()
    text = prompts.get(key)
    if not isinstance(text, str) or not text.strip():
        raise KeyError(f"缺少视觉识别提示词：{key}")
    for name, value in fields.items():
        text = text.replace("{{" + name + "}}", str(value if value not in (None, "") else ""))
    return text


@contextmanager
def use_visual_overrides(
    *,
    profile: dict[str, Any] | None = None,
    prompts: dict[str, str] | None = None,
    enabled_rule_ids: Iterable[str] | None = None,
) -> Iterator[None]:
    """评测回放用：在当前上下文里换上候选参数、提示词与启用规则清单，退出后恢复。"""

    token = _OVERRIDE.set({"profile": dict(profile) if profile is not None else None,
                           "prompts": dict(prompts) if prompts is not None else None,
                           "enabled_rule_ids": (sorted({str(rule_id) for rule_id in enabled_rule_ids})
                                                if enabled_rule_ids is not None else None)})
    try:
        yield
    finally:
        _OVERRIDE.reset(token)


def flow_visual_enabled_rule_ids() -> set[str] | None:
    """当前上下文生效的启用规则清单；评测没有覆盖时返回 None，由调用方读部署配置。"""

    override = _OVERRIDE.get()
    rule_ids = override.get("enabled_rule_ids") if override is not None else None
    return set(rule_ids) if rule_ids is not None else None


def visual_versions() -> dict[str, str]:
    """当前生效参数与提示词的指纹，写进评测清单用于核对版本。"""

    prompts = (_OVERRIDE.get() or {}).get("prompts")
    return {
        "visual_profile_sha256": _digest(visual_profile()),
        "visual_prompts_sha256": _digest(load_visual_prompts() if prompts is None else prompts),
    }


def current_visual_overrides() -> dict[str, Any] | None:
    """当前上下文里的评测覆盖（没有覆盖为 None）。

    视觉规则在线程池里执行，工作线程不继承提交线程的上下文变量：引擎用这个
    访问器把候选参数与提示词显式带进任务，否则候选实验在规则里不生效。
    """

    override = _OVERRIDE.get()
    return dict(override) if override is not None else None


def _digest(value: Any) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = [
    "DEFAULT_VISUAL_PROFILE",
    "current_visual_overrides",
    "flow_visual_enabled_rule_ids",
    "load_visual_profile",
    "load_visual_prompts",
    "use_visual_overrides",
    "visual_profile",
    "visual_prompt",
    "visual_versions",
]
