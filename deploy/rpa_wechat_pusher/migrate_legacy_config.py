"""把旧版单后端配置升级为多后端写法（一次性，升级 agent 前在部署目录里运行）。

旧版 agent 只支持一个后端：[backend] 表 + [wechat] 的 group_name / message_prefix，
推送接口前缀写死在 agent.py 里。现在的 agent 按 [[backend]] 列表轮询，前缀和默认群
挪进了每一段。

    python migrate_legacy_config.py --name xuchang --prefix /api/xuchang-wechat-push

做两件事（都可重复执行）：
1. config.toml：[backend] 表升级为一段 [[backend]]（带上 name、prefix，以及原
   [wechat] 的 group_name / message_prefix），原文件备份为 config.toml.bak-<时间>；
2. data/sent_markers.json：已发送标记的键从「消息 id」改为「后端名:消息 id」。不改的
   话，升级那一刻"已发出但回执未达"的消息会被新 agent 当成没发过而重发一遍。

token 原样搬运，不出现在任何输出里。升级后用 agent.load_config() 校验一遍结果。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tomllib
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.toml"
MARKERS_PATH = ROOT / "data" / "sent_markers.json"


def _string(value: str) -> str:
    # TOML 基本字符串的转义规则与 JSON 字符串一致
    return json.dumps(str(value), ensure_ascii=False)


def migrate_config_text(raw_text: str, name: str, prefix: str) -> str | None:
    """返回升级后的 config.toml 内容；已是新版或认不出旧版结构时返回 None。"""
    raw = tomllib.loads(raw_text)
    if isinstance(raw.get("backend"), list):
        return None
    backend = raw.get("backend")
    if not isinstance(backend, dict) or not str(backend.get("base_url") or "").strip():
        return None
    wechat = raw.get("wechat") or {}
    lines = ["[[backend]]", f"name = {_string(name)}"]
    for key in ("base_url", "token"):
        if key in backend:
            lines.append(f"{key} = {_string(backend[key])}")
    lines.append(f"prefix = {_string(prefix)}")
    lines.append(f"group_name = {_string(str(wechat.get('group_name') or ''))}")
    lines.append(f"message_prefix = {_string(str(wechat.get('message_prefix') or ''))}")
    lines.append("")
    if "enable_ocr" in wechat:
        lines += ["[wechat]", f"enable_ocr = {'true' if wechat['enable_ocr'] else 'false'}", ""]
    settings = raw.get("agent")
    if isinstance(settings, dict) and settings:
        lines.append("[agent]")
        for key, value in settings.items():
            if isinstance(value, bool):
                lines.append(f"{key} = {'true' if value else 'false'}")
            elif isinstance(value, (int, float, str)):
                lines.append(f"{key} = {_string(value) if isinstance(value, str) else value}")
            else:
                print(f"[提示] [agent].{key} 的类型（{type(value).__name__}）无法自动搬运，请手工补到新配置里")
        lines.append("")
    return "\n".join(lines)


def migrate_markers(data: dict, name: str) -> tuple[dict, int]:
    """标记键改成「后端名:消息 id」；已带后端名前缀的键（含冒号）原样保留。"""
    markers = data.get("markers")
    if not isinstance(markers, dict):
        return data, 0
    renamed: dict = {}
    changed = 0
    for key, value in markers.items():
        new_key = key if ":" in key else f"{name}:{key}"
        changed += new_key != key
        renamed[new_key] = value
    data["markers"] = renamed
    return data, changed


def main() -> int:
    parser = argparse.ArgumentParser(description="旧版单后端 config.toml 升级为 [[backend]] 列表")
    parser.add_argument("--name", required=True, help="给这个后端起的名字，如 xuchang")
    parser.add_argument("--prefix", required=True, help="旧版 agent 写死的推送接口前缀，如 /api/xuchang-wechat-push")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass

    import agent

    if CONFIG_PATH.is_file():
        try:
            upgraded = migrate_config_text(CONFIG_PATH.read_text(encoding="utf-8"), args.name, args.prefix)
        except tomllib.TOMLDecodeError as exc:
            print(f"[错误] config.toml 无法解析：{exc}")
            return 1
        if upgraded is None:
            print("config.toml 已是 [[backend]] 列表，或认不出旧版单后端写法：未改动。")
        else:
            # 先把升级结果写成临时文件、用 agent 实际加载一遍，通过了才替换原配置：
            # 参数写错时（比如前缀没以 / 开头）原文件保持不动
            staged = CONFIG_PATH.with_name("config.toml.new")
            staged.write_text(upgraded, encoding="utf-8")
            original_path, agent.CONFIG_PATH = agent.CONFIG_PATH, staged
            try:
                agent.load_config()
            except (agent.ConfigError, ValueError) as exc:
                staged.unlink(missing_ok=True)
                print(f"[错误] 升级结果不可用，原 config.toml 未改动：{exc}")
                return 1
            finally:
                agent.CONFIG_PATH = original_path
            backup = CONFIG_PATH.with_name(f"config.toml.bak-{datetime.now():%Y%m%d-%H%M%S}")
            shutil.copy2(CONFIG_PATH, backup)
            staged.replace(CONFIG_PATH)
            print(f"config.toml 已升级为 [[backend]]，原文件备份为 {backup.name}")
    else:
        print(f"[错误] 找不到 {CONFIG_PATH}")
        return 1

    if MARKERS_PATH.is_file():
        data, changed = migrate_markers(json.loads(MARKERS_PATH.read_text(encoding="utf-8")), args.name)
        if changed:
            temp_path = MARKERS_PATH.with_suffix(".tmp")
            temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            temp_path.replace(MARKERS_PATH)
            print(f"已发送标记：{changed} 条的键改为「{args.name}:消息 id」")
        else:
            print("已发送标记无需改动。")

    try:
        cfg = agent.load_config()
    except (agent.ConfigError, ValueError) as exc:
        print(f"[错误] 升级后的 config.toml 仍不可用：{exc}")
        return 1
    for backend in cfg["backends"]:
        print(
            f"校验通过：后端 [{backend['name']}] {backend['base_url']}{backend['prefix']}，"
            f"默认群「{backend['group_name']}」"
        )
    print("接下来：用 --dry-run 连一次后端，再 run-restart.bat 重启 agent。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
