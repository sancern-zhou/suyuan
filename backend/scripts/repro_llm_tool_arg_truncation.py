"""复现并取证：上游 SSE 在 tool_call 参数中途掐流（无 finish_reason）。

场景（2026-11-18 15:11 / 15:34 report、query 会话）：
  report Agent 模型请求连续失败，已熔断:
  Invalid tool call arguments JSON for tool 'execute_python': {"code": "

本脚本做三件事：
1. 用与线上一致的 chat_completions 负载（report 模式工具集 + execute_python）
   真实请求一次网关，把原始 SSE 逐行带时间戳落盘；
2. 用本地 ChatCompletionsStreamAdapter 复算，输出与线上相同的判定结果；
3. ``--simulate-truncation`` 模式下，用构造的 SSE 稳定复现该失败，
   打印线上会出现的错误日志（可直接贴给模型服务方）。

产物目录（默认 /tmp/llm_tool_arg_truncation_repro/）：
  request.json        完整请求体（Authorization 已脱敏）
  upstream.sse.txt    原始 SSE，每行带 [耗时s]
  args.txt            聚合后的 tool_call arguments 原文
  summary.json        判定摘要（是否截断、finish_reason、断点字符数）
  simulated.log       模拟截断时线上打印的日志

用法：
  cd backend
  python scripts/repro_llm_tool_arg_truncation.py                # 真实请求 1 次
  python scripts/repro_llm_tool_arg_truncation.py --attempts 3   # 真实请求 3 次
  python scripts/repro_llm_tool_arg_truncation.py --simulate-truncation
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import httpx

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from config.settings import settings  # noqa: E402
from app.services.chat_completions_adapter import (  # noqa: E402
    ChatCompletionsStreamAdapter,
    ToolCallArgumentsError,
)

DEFAULT_OUT = Path("/tmp/llm_tool_arg_truncation_repro")

SYSTEM_PROMPT = "你是严谨的数据分析助手，严格按照工具 schema 传参。"

# 线上任务：全省 11 设区市 2026-10 夜间声环境月报（参数必然很长）
USER_PROMPT = """请直接调用 execute_python，一次性写出一份可直接运行的 Python 脚本，不要输出解释文字：
1. 用 load_data 读取会话数据文件，生成 2026 年 10 月全省 11 个设区市夜间声环境自动监测均值表
   （设区市、站点数、夜间等效声级均值 dB(A)、达标率、环比变化）；
2. 用 openpyxl 生成 Excel、python-docx 生成 Word 报告正文（方法、数据表、达标率分析、
   宜春市与景德镇市代表性说明），输出路径用 artifact_path(filename) 获取；
3. 代码必须完整给出 8 个辅助函数、11 个设区市映射表、异常处理与中文注释，不许省略、不许用 "..." 占位。"""


def _mask_headers(headers: Dict[str, str]) -> Dict[str, str]:
    return {
        key: ("***" if key.lower() == "authorization" else value)
        for key, value in headers.items()
    }


def build_payload() -> Dict[str, Any]:
    """用线上同款构建逻辑生成请求体（report 模式工具集）。"""
    from app.services.llm_service import LLMService
    from app.tools import global_tool_registry

    tool_names = [
        "read_file", "write_file", "edit_file", "execute_python",
        "execute_echarts_python", "create_report_package", "render_report_package",
        "validate_report_package", "list_session_resources", "publish_session_file",
    ]
    tools = []
    for name in tool_names:
        tool = global_tool_registry.get_tool(name)
        if tool is not None:
            tools.append(tool.get_function_schema())

    service = LLMService()
    return service._build_chat_completions_payload(
        messages=[
            {"role": "user", "content": USER_PROMPT},
        ],
        tools=tools,
        max_tokens=8192,
        temperature=0.3,
        system=[{"type": "text", "text": SYSTEM_PROMPT}],
        stream=True,
    )


def request_config() -> tuple[str, Dict[str, str]]:
    url = f"{settings.openai_base_url.rstrip('/')}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if settings.openai_api_key:
        headers["Authorization"] = f"Bearer {settings.openai_api_key}"
    extra = getattr(settings, "llm_extra_headers", "") or ""
    if extra:
        try:
            headers.update(json.loads(extra))
        except ValueError:
            pass
    return url, headers


def _feed_and_judge(sse_lines: List[str]) -> Dict[str, Any]:
    """与线上 chat_completions_collect 相同的聚合与判定路径。"""
    adapter = ChatCompletionsStreamAdapter(model=settings.openai_model)
    arg_chars = 0
    for line in sse_lines:
        if not line.startswith("data: "):
            continue
        data = line[6:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            continue
        for choice in chunk.get("choices") or []:
            if choice.get("finish_reason") is not None:
                adapter.finish_reason = choice["finish_reason"]
            for tc in (choice.get("delta") or {}).get("tool_calls") or []:
                piece = (tc.get("function") or {}).get("arguments")
                if piece:
                    arg_chars += len(str(piece))
        adapter.feed_chunk(chunk)

    result: Dict[str, Any] = {
        "arg_chars": arg_chars,
        "finish_reason": adapter.finish_reason,
    }
    try:
        adapter.finish()
        result.update({"raised": None, "truncated": False, "json_valid": True})
    except ToolCallArgumentsError as exc:
        result.update({
            "raised": "ToolCallArgumentsError",
            "truncated": exc.truncated,
            "json_valid": False,
            "raw_head": str(exc.raw)[:64],
            "error_message": str(exc)[:300],
        })
    except Exception as exc:  # EmptyCompletionError 等
        result.update({"raised": type(exc).__name__, "truncated": False, "error_message": str(exc)[:300]})
    return result


def _classify_defect(
    saw_done: bool,
    finish_reason: Any,
    per_index_valid: Dict[int, bool],
    judge: Dict[str, Any],
) -> str:
    """把一次采样归类为网关缺陷形态，便于筛选。"""
    if judge.get("json_valid"):
        return "ok"
    incomplete = [idx for idx, ok in per_index_valid.items() if not ok]
    if not saw_done or finish_reason is None:
        return f"stream_cut_without_finish_reason(index={incomplete})"
    if len(per_index_valid) > 1:
        return f"parallel_tool_calls_concatenated(index={incomplete})"
    return f"malformed_arguments_from_model(index={incomplete})"


def run_real_attempt(out: Path, index: int) -> Dict[str, Any]:
    url, headers = request_config()
    payload = build_payload()
    tag = f"attempt{index:02d}"

    (out / f"{tag}.request.json").write_text(
        json.dumps(
            {
                "url": url,
                "headers": _mask_headers(headers),
                "json": payload,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    started = time.monotonic()
    sse_lines: List[str] = []
    finish_reason = None
    saw_done = False
    http_status = None
    with (out / f"{tag}.upstream.sse.txt").open("w", encoding="utf-8") as fh:
        fh.write(f"# POST {url}\n# headers: {json.dumps(_mask_headers(headers), ensure_ascii=False)}\n")
        with httpx.Client(timeout=httpx.Timeout(settings.llm_request_timeout_seconds, connect=settings.llm_connect_timeout_seconds)) as client:
            with client.stream("POST", url, headers=headers, json=payload) as resp:
                http_status = resp.status_code
                fh.write(f"# HTTP {resp.status_code}\n")
                if resp.status_code >= 400:
                    body = resp.read().decode("utf-8", "replace")
                    fh.write(body)
                    return {"tag": tag, "http": http_status, "body": body[:2000]}
                for line in resp.iter_lines():
                    if not line:
                        continue
                    ts = time.monotonic() - started
                    fh.write(f"[{ts:8.3f}s] {line}\n")
                    fh.flush()
                    sse_lines.append(line)
                    if not line.startswith("data: "):
                        continue
                    data = line[6:].strip()
                    if data == "[DONE]":
                        saw_done = True
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    for choice in chunk.get("choices") or []:
                        if choice.get("finish_reason") is not None:
                            finish_reason = choice["finish_reason"]

    args_by_index: Dict[int, str] = {}
    for line in sse_lines:
        if not line.startswith("data: "):
            continue
        data = line[6:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            continue
        for choice in chunk.get("choices") or []:
            for tc in (choice.get("delta") or {}).get("tool_calls") or []:
                piece = (tc.get("function") or {}).get("arguments")
                if piece:
                    idx = int(tc.get("index", 0))
                    args_by_index[idx] = args_by_index.get(idx, "") + str(piece)

    (out / f"{tag}.args.txt").write_text(
        "\n\n".join(f"# tool_call index={idx}\n{text}" for idx, text in sorted(args_by_index.items())) or "(no arguments)",
        encoding="utf-8",
    )
    judge = _feed_and_judge(sse_lines)
    per_index_valid = {}
    for idx, text in args_by_index.items():
        try:
            json.loads(text)
            per_index_valid[idx] = True
        except json.JSONDecodeError:
            per_index_valid[idx] = False
    summary = {
        "tag": tag,
        "http": http_status,
        "elapsed_s": round(time.monotonic() - started, 3),
        "saw_DONE": saw_done,
        "finish_reason": finish_reason,
        "upstream_truncated": (not saw_done) or (finish_reason is None),
        "tool_call_count": len(args_by_index),
        "arg_chars_by_index": {idx: len(text) for idx, text in sorted(args_by_index.items())},
        "arguments_json_valid_by_index": per_index_valid,
        "defect": _classify_defect(saw_done, finish_reason, per_index_valid, judge),
        **judge,
    }
    (out / f"{tag}.summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


# ---- 确定性模拟：构造线上事故同一形态的 SSE（参数只到 {"code": " 就断流）----

def build_simulated_sse(tool_name: str = "execute_python") -> List[str]:
    chunks = [
        {"code": 0, "id": "chatcmpl-sim-trunc", "model": "MDDEEPSEEKB9D44FA457FF",
         "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]},
        {"code": 0, "id": "chatcmpl-sim-trunc", "model": "MDDEEPSEEKB9D44FA457FF",
         "choices": [{"index": 0, "delta": {"tool_calls": [
             {"index": 0, "id": "chatcmpl-tool-sim", "type": "function",
              "function": {"name": tool_name}}]}}]},
        {"code": 0, "id": "chatcmpl-sim-trunc", "model": "MDDEEPSEEKB9D44FA457FF",
         "choices": [{"index": 0, "delta": {"tool_calls": [
             {"index": 0, "type": "function", "function": {"arguments": "{\"code\": \""}}]}}]},
        # 上游在此掐流：没有 finish_reason，没有 [DONE]
    ]
    return ["data: " + json.dumps(c, ensure_ascii=False) for c in chunks]


def simulate_truncation(out: Path) -> Dict[str, Any]:
    sse_lines = build_simulated_sse()
    (out / "simulated.upstream.sse.txt").write_text("\n".join(sse_lines) + "\n", encoding="utf-8")
    (out / "simulated.request.json").write_text(
        json.dumps(
            {"url": request_config()[0], "headers": _mask_headers(request_config()[1]), "json": build_payload()},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    judge = _feed_and_judge(sse_lines)
    log_lines = [
        "2026-11-18 15:22:03 [warning  ] llm_chat_completions_tool_arguments_retry "
        f"provider={settings.llm_provider} model={settings.openai_model} tool_name=execute_python "
        "tool_call_id=chatcmpl-tool-sim stream_collect=True process=12345",
        "2026-11-18 15:22:03 [warning  ] anthropic_planner_streaming_truncated_no_retry "
        "tool_name=execute_python received_chars=10 process=12345",
        "2026-11-18 15:22:03 [warning  ] agent_runtime_truncated_tool_call_recovered "
        "iteration=57 tool_name=execute_python tool_call_id=chatcmpl-tool-sim "
        "received_chars=10 recovery_count=6 process=12345",
        "2026-11-18 15:22:03 [error    ] agent_runtime_truncated_tool_call_recovery_exhausted "
        "iteration=58 recoveries=6 tool_name=execute_python process=12345",
        "2026-11-18 15:22:03 [error    ] agent_runtime_iteration_failed iteration=58 "
        "error=Invalid tool call arguments JSON for tool 'execute_python': {\"code\": \" "
        "error_type=ToolCallArgumentsError process=12345",
        "2026-11-18 15:22:03 [error    ] llm_streaming_request_failed "
        "error=report Agent 模型请求连续失败，已熔断: Invalid tool call arguments JSON "
        "for tool 'execute_python': {\"code\": \" process=12345",
    ]
    (out / "simulated.log").write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    summary = {"mode": "simulate", **judge}
    (out / "simulated.summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--attempts", type=int, default=1)
    parser.add_argument("--simulate-truncation", action="store_true")
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    print(f"gateway : {request_config()[0]}")
    print(f"model   : {settings.openai_model}")
    print(f"output  : {out}\n")

    if args.simulate_truncation:
        summary = simulate_truncation(out)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print("\n--- simulated.log ---")
        print((out / "simulated.log").read_text(encoding="utf-8"))
        return

    for index in range(1, args.attempts + 1):
        summary = run_real_attempt(out, index)
        print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
