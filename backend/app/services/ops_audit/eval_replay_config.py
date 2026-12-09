"""部署当前生效的规则配置快照，供规则阶段的候选实验作基线。"""
from __future__ import annotations

from typing import Any

from app.services.ops_audit import config as config_module
from app.tools.guangdong.ops_audit_eval_replay_runner import ALLOWED_CONFIG_FILES


def deployment_config_files() -> dict[str, str]:
    """读取部署目录下的全部可替换配置，按文件名返回原始文本。"""
    files: dict[str, str] = {}
    for name in ALLOWED_CONFIG_FILES:
        path = config_module.CONFIG_DIR / name
        if path.is_file():
            files[name] = path.read_text(encoding="utf-8")
    if not files:
        raise ValueError("部署目录没有可用的规则配置")
    return files


def config_summary(files: dict[str, str]) -> dict[str, Any]:
    """配置清单摘要：文件名 → 字节数，用于在结果里展示本次实验改了哪些文件。"""
    return {name: len(text.encode("utf-8")) for name, text in sorted(files.items())}
