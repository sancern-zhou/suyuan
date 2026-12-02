#!/usr/bin/env python3
"""流式 tool_calls 静默截断探测脚本（零依赖，仅用 Python 标准库）。

用途：验证「流式 + 工具调用 + 较长参数」时，服务端是否在未下发
finish_reason / [DONE] 的情况下直接关闭 SSE 连接。

判定标准（不要看 HTTP 状态码）：
  - 正常 OK    ：收到 finish_reason（非 null）且收到 data: [DONE]
  - 失败 KILLED：连接提前 EOF，没有 finish_reason、没有 [DONE]、没有 error 帧

用法：
  python3 probe_stream_truncation.py \
      --base-url "http://<gateway>/large-model/api/v1" \
      --api-key  "<你的 key>" \
      --model    "<model id>" \
      --repeat   12

可选：
  --header "jcmp-token: <value>"   额外请求头（可重复）
  --raw-out /tmp/probe_raw.sse     保存原始 SSE 帧
"""
import argparse
import contextlib
import json
import time
import urllib.error
import urllib.request

TASK = (
    "调用 execute_python 一次，参数 code 是一份完整可运行的 Python 脚本，"
    "不少于 400 行：定义 12 个函数（含 docstring 与类型注解），"
    "内置 11 个城市每城 5 个站点的字面量清单，用 openpyxl 与 python-docx 双输出，"
    "含 8 类异常处理分支，禁止使用省略占位。不要输出解释文字，直接给 tool call。"
)

TOOLS = [{
    "type": "function",
    "function": {
        "name": "execute_python",
        "description": "执行一段 Python 代码并返回标准输出。",
        "parameters": {
            "type": "object",
            "properties": {"code": {"type": "string"}},
            "required": ["code"],
        },
    },
}]


def build_body(model):
    return {
        "model": model,
        "stream": True,
        "max_tokens": 16384,
        "temperature": 0.3,
        "tool_choice": "auto",
        "stream_options": {"include_usage": True},
        "tools": TOOLS,
        "messages": [{"role": "user", "content": TASK}],
    }


def probe_once(url, headers, model, raw_out):
    body = json.dumps(build_body(model), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    frames = 0
    arg_chars = 0
    finish = None
    done = False
    req_id = None
    started = time.monotonic()
    raw = contextlib.ExitStack()
    raw_file = (
        raw.enter_context(open(raw_out, "w", encoding="utf-8"))  # noqa: SIM115
        if raw_out else None
    )
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            req_id = resp.headers.get("x-request-id")
            for line_bytes in resp:
                line = line_bytes.decode("utf-8", errors="replace").rstrip("\n")
                if raw_file is not None:
                    raw_file.write(f"[{time.monotonic() - started:8.3f}s] {line}\n")
                    raw_file.flush()
                if not line.startswith("data: "):
                    continue
                data = line[6:].strip()
                if data == "[DONE]":
                    done = True
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                for ch in chunk.get("choices") or []:
                    frames += 1
                    if ch.get("finish_reason") is not None:
                        finish = ch["finish_reason"]
                    for tc in (ch.get("delta") or {}).get("tool_calls") or []:
                        part = (tc.get("function") or {}).get("arguments")
                        if part:
                            arg_chars += len(part)
    finally:
        raw.close()
    killed = (not done) or finish is None
    return {
        "x_request_id": req_id,
        "elapsed_s": round(time.monotonic() - started, 3),
        "frames": frames,
        "arg_chars": arg_chars,
        "saw_DONE": done,
        "finish_reason": finish,
        "verdict": "KILLED" if killed else "OK",
    }


def main():
    ap = argparse.ArgumentParser(description="Probe streaming tool_calls silent truncation")
    ap.add_argument("--base-url", required=True, help="例如 http://host/large-model/api/v1")
    ap.add_argument("--api-key", default="", help="Authorization Bearer 的 key；不传则不带头")
    ap.add_argument("--model", required=True)
    ap.add_argument("--repeat", type=int, default=12, help="重复次数（默认 12）")
    ap.add_argument("--header", action="append", default=[], metavar="K: V",
                    help="额外请求头，可重复，例如 --header 'jcmp-token: xxx'")
    ap.add_argument("--raw-out", default="", help="保存最后一次原始 SSE 到该文件")
    args = ap.parse_args()

    url = args.base_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if args.api_key:
        headers["Authorization"] = "Bearer " + args.api_key
    for h in args.header:
        if ":" in h:
            k, v = h.split(":", 1)
            headers[k.strip()] = v.strip()

    print(">>> POST", url, flush=True)
    results = []
    for _ in range(args.repeat):
        rec = probe_once(url, headers, args.model, args.raw_out or None)
        results.append(rec)
        print(json.dumps(rec, ensure_ascii=False), flush=True)

    killed = [r for r in results if r["verdict"] == "KILLED"]
    print("\n===== 汇总 =====", flush=True)
    print(f"KILLED {len(killed)}/{len(results)}", flush=True)
    for r in killed:
        print(f"  FAILED x-request-id={r['x_request_id']} "
              f"elapsed={r['elapsed_s']}s arg_chars={r['arg_chars']}", flush=True)
    print("\n请把上面的 KILLED 行及对应 x-request-id 提供给我们/网关方排查。", flush=True)


if __name__ == "__main__":
    main()
