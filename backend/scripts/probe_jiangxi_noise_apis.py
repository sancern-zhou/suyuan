"""探测江西噪声平台接口发版状态(只读,最小参数)。

用途:目录式接入(api_catalog)的新接口上线前,在部署服务器上运行本脚本,
确认生产平台已发布对应路由,避免智能体调用打到 404。

示例:
    python scripts/probe_jiangxi_noise_apis.py --env-file .env
    python scripts/probe_jiangxi_noise_apis.py --env-file .env.jiangxi --timeout 10

探测项两处来源:
- API_CATALOG 全部条目(参数取各条目的 example,新增目录项自动纳入);
- EXTRA_PROBES:尚未入目录的候选路由(手工维护)。

按 HTTP 状态分类：200=已发版；400/403(带业务消息)/500=已发版但参数或业务校验未通过；
401/403(无业务消息)=认证或授权问题；404=路由或资源不存在，须结合请求路径与记录 ID 复核。
详情接口先从对应分页结果取真实 ID，无数据时跳过。结果与平台业务消息打印到 stdout。
"""

from __future__ import annotations

import argparse
import asyncio
import io
import os
import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import httpx  # noqa: E402

from app.project_config.extensions.jiangxi.backend.noise.client import (  # noqa: E402
    JiangxiNoiseDataClient,
    _sm4_encrypt_base64,
    platform_error_message,
)


def _load_catalog() -> dict[str, Any]:
    """按文件路径加载接口目录,绕开 app.tools 包导入链(不依赖 agent 运行时)。"""
    import importlib.util

    catalog_path = BACKEND_DIR.parent / "projects/jiangxi/backend/noise/api_catalog.py"
    spec = importlib.util.spec_from_file_location("jiangxi_api_catalog", catalog_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.API_CATALOG


def _encode_query_params(payload: dict[str, Any]) -> dict[str, Any]:
    """GET 编码:列表按平台 name[i] 形式展开,其余平铺。"""
    query: dict[str, Any] = {}
    for key, value in payload.items():
        if isinstance(value, list):
            for index, item in enumerate(value):
                query[f"{key}[{index}]"] = item
        else:
            query[key] = value
    return query


API_CATALOG = _load_catalog()

TOKEN_PATH = "/api/noiseproduct/AirCityBaseCommon/GetExternalApiToken"

# 尚未入目录的候选路由:(名称, 方法, 路径)
EXTRA_PROBES: list[tuple[str, str, str]] = [
    (
        "p2_directional_events",
        "GET",
        "/api/noiseproduct/airdata/NoiseEvent/GetNoiseDirectionalEventsAsync",
    ),
    (
        "p2_station_any_date",
        "GET",
        "/api/noiseproduct/airdata/DATStationDay/GetNoiseStationAnyDateDisplayPagedListAsync",
    ),
    (
        "p2_station_hour_paged2",
        "GET",
        "/api/noiseproduct/airdata/DATStationHour/GetDATStationHourDisplayPaged2ListAsync",
    ),
    (
        "p2_network_by_page",
        "GET",
        "/api/noiseproduct/netoverview/NetworkDataQuery/GetNetworkDataByPageAsync",
    ),
    (
        "p2_station_type_network",
        "GET",
        "/api/noiseproduct/netoverview/NetworkDataQuery/GetStationTypeNetworkDataAsync",
    ),
    (
        "p2_receiving_rate_by_page",
        "GET",
        "/api/noiseproduct/netoverview/DataReceivingRateQuery/GetDataReceivingRateByPageAsync",
    ),
]

# 详情接口的示例 id=1 只是调用示例，不代表生产库中存在该记录。探测时从对应
# 分页接口的首条记录取真实主键，避免把“记录不存在”的 404 误判为“路由未发版”。
DETAIL_LIST_PROBES = {
    "substation_maintenance_detail": "substation_maintenance_records",
    "opa_organization": "opa_organization_paged",
    "opa_assessment": "opa_assessment_paged",
    "operation_flow_design_detail": "operation_flow_design_paged",
    "operation_flow_instance_detail": "operation_flow_instance_paged",
}


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    return values


def build_catalog_probes() -> list[tuple[str, str, str, dict[str, Any] | None]]:
    """从 API_CATALOG 派生探测项:参数取 example,GET 按 name[i] 编码。"""
    probes = []
    missing_routes: list[str] = []
    for api, entry in API_CATALOG.items():
        route = entry["route"]
        if route not in JiangxiNoiseDataClient.API_ROUTES:
            missing_routes.append(f"{api} -> {route}")
            continue
        method, endpoint = JiangxiNoiseDataClient.API_ROUTES[route]
        example = dict(entry.get("example", {}))
        if method == "GET":
            probes.append((api, "GET", endpoint, _encode_query_params(example)))
        else:
            probes.append((api, "POST", endpoint, example))
    if missing_routes:
        raise ValueError(
            "目录与客户端路由表不一致，请同步部署代码版本："
            + "、".join(missing_routes)
        )
    return probes


async def fetch_token(client: httpx.AsyncClient, env: dict[str, str]) -> str:
    """按客户端同样的优先级取令牌：静态 token > 本地认证服务 > 外部换取。"""
    static_token = (env.get("JIANGXI_NOISE_AUTH_TOKEN") or "").strip()
    if static_token:
        return static_token
    auth_base_url = (env.get("JIANGXI_NOISE_AUTH_BASE_URL") or "").strip().rstrip("/")
    auth_username = (env.get("JIANGXI_NOISE_AUTH_USERNAME") or "").strip()
    auth_password = (env.get("JIANGXI_NOISE_AUTH_PASSWORD") or "").strip()
    if auth_base_url and auth_username:
        response = await client.post(
            f"{auth_base_url}{JiangxiNoiseDataClient.LOCAL_TOKEN_ENDPOINT}",
            data={
                "client_id": JiangxiNoiseDataClient.AUTH_CLIENT_ID,
                "client_secret": JiangxiNoiseDataClient.AUTH_CLIENT_SECRET,
                "grant_type": JiangxiNoiseDataClient.AUTH_GRANT_TYPE,
                "username": _sm4_encrypt_base64(auth_username),
                "password": _sm4_encrypt_base64(auth_password),
            },
            headers={"syscode": "NOISE"},
        )
        payload = response.json()
        result = payload.get("result") if payload.get("success") else None
        token = result.get("accessToken") if isinstance(result, dict) else None
        if not isinstance(token, str) or not token.strip():
            raise RuntimeError(f"本地认证换取失败：{payload}")
        return token.strip()
    response = await client.get(
        TOKEN_PATH,
        params={
            "UserName": env["JIANGXI_NOISE_USERNAME"],
            "SecretKey": env["JIANGXI_NOISE_SECRET_KEY"],
        },
        headers={"syscode": "NOISE"},
    )
    payload = response.json()
    token = payload.get("result") if payload.get("success") else None
    if not isinstance(token, str) or not token.strip():
        raise RuntimeError(f"token 换取失败：{payload}")
    return token.strip()


def _first_item_id(payload: Any) -> int | None:
    """从平台分页响应中提取首条记录的正整数主键。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), dict):
        return None
    items = payload["result"].get("items")
    if not isinstance(items, list):
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        for key, value in item.items():
            if key.lower() != "id" or isinstance(value, bool):
                continue
            if not isinstance(value, (int, str)):
                continue
            try:
                record_id = int(value)
            except ValueError:
                continue
            if record_id > 0:
                return record_id
    return None


def classify(status: int, payload: Any) -> str:
    if status == 200:
        if isinstance(payload, dict) and payload.get("success") is False:
            return "已发版(业务提示,路由存在)"
        return "已发版"
    if status == 404:
        return "待复核(路由或资源不存在)"
    if status == 400:
        return "已发版(请求参数校验失败)"
    if status == 500:
        return "已发版(平台执行错误)"
    if status == 403 and platform_error_message(payload):
        # 平台用 403 承载业务校验失败（如"请选择统计期次"、"流程设计不存在"），
        # 说明路由已发版，与真正的鉴权失败（无业务消息）区分。
        return "已发版(业务校验拒绝)"
    if status in (401, 403):
        return "认证/授权问题"
    return f"其他 {status}"


async def run(base_url: str, env: dict[str, str], timeout: float, list_only: bool = False) -> int:
    try:
        probes = build_catalog_probes() + [
            (name, method, path, {}) for name, method, path in EXTRA_PROBES
        ]
    except ValueError as exc:
        print(f"目录预检失败：{exc}")
        return 2
    if list_only:
        for name, method, path, _params in probes:
            print(f"{name}: {method} {path}")
        print(f"\n共 {len(probes)} 条(目录 {len(probes) - len(EXTRA_PROBES)} + 额外 {len(EXTRA_PROBES)})")
        return 0
    unresolved: list[str] = []
    auth_failures: list[str] = []
    skipped_details: list[str] = []
    exit_code = 0
    payloads: dict[str, Any] = {}
    async with httpx.AsyncClient(base_url=base_url, timeout=timeout, trust_env=False) as client:
        try:
            token = await fetch_token(client, env)
        except Exception as exc:  # noqa: BLE001
            print(f"token 换取失败：{type(exc).__name__}: {exc}")
            print(f"base_url={base_url} —— 请确认本机到平台网络可达")
            return 2
        print(f"token=OK base={base_url} 探测项={len(probes)}")
        headers = {"Authorization": f"Bearer {token}", "syscode": "NOISE"}
        for name, method, path, params in probes:
            list_api = DETAIL_LIST_PROBES.get(name)
            if list_api:
                record_id = _first_item_id(payloads.get(list_api))
                if record_id is None:
                    verdict = f"跳过({list_api} 未返回可用记录 ID，不能判定详情路由状态)"
                    skipped_details.append(name)
                    print(f"{name}: {verdict}")
                    continue
                params = dict(params or {})
                params["id"] = record_id
            try:
                if method == "GET":
                    response = await client.get(path, params=params, headers=headers)
                else:
                    body = params or {}
                    response = await client.post(path, json=body, headers=headers)
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
                if response.status_code == 200:
                    payloads[name] = payload
                verdict = classify(response.status_code, payload)
                detail = platform_error_message(payload)
                if detail and (
                    response.status_code >= 400
                    or (isinstance(payload, dict) and payload.get("success") is False)
                ):
                    verdict = f"{verdict}；平台消息：{detail}"
                if response.status_code == 404:
                    unresolved.append(name)
                elif response.status_code == 401 or (
                    response.status_code == 403 and not detail
                ):
                    auth_failures.append(name)
            except Exception as exc:  # noqa: BLE001
                verdict = f"连接失败 {type(exc).__name__}: {exc}"
                exit_code = 3
            print(f"{name}: {verdict}")
    if unresolved:
        if exit_code == 0:
            exit_code = 1
        print(f"\n404 待复核 {len(unresolved)} 条：{', '.join(unresolved)}")
        print("请核对请求路径、HTTP 方法与资源 ID；不能仅凭 404 判定接口未发版。")
    if auth_failures:
        if exit_code == 0:
            exit_code = 1
        print(f"\n认证/授权异常 {len(auth_failures)} 条：{', '.join(auth_failures)}")
    if exit_code == 0:
        if skipped_details:
            print(f"\n其余探测项已完成；{len(skipped_details)} 条详情因无测试数据跳过。")
        else:
            print("\n全部探测项均已发版。")
    return exit_code


def main() -> None:
    parser = argparse.ArgumentParser(description="探测江西噪声平台接口发版状态")
    parser.add_argument(
        "--env-file",
        default=".env",
        help="环境文件路径(默认 .env；本地参照环境可用 .env.jiangxi)",
    )
    parser.add_argument("--timeout", type=float, default=15.0, help="单请求超时秒数")
    parser.add_argument(
        "--list-only",
        action="store_true",
        help="只列出将探测的路由，不发请求",
    )
    args = parser.parse_args()

    env = {**load_env_file(BACKEND_DIR / args.env_file), **os.environ}
    base_url = (env.get("JIANGXI_NOISE_BASE_URL") or "").strip().rstrip("/")
    if not base_url:
        raise SystemExit(
            "缺少 JIANGXI_NOISE_BASE_URL —— 用 --env-file 指定包含该变量的环境文件"
        )
    missing = [
        key
        for key in ("JIANGXI_NOISE_USERNAME", "JIANGXI_NOISE_SECRET_KEY")
        if not (env.get(key) or "").strip()
    ]
    has_alternate_auth = bool(
        (env.get("JIANGXI_NOISE_AUTH_TOKEN") or "").strip()
        or (
            (env.get("JIANGXI_NOISE_AUTH_BASE_URL") or "").strip()
            and (env.get("JIANGXI_NOISE_AUTH_USERNAME") or "").strip()
        )
    )
    if missing and not has_alternate_auth and not args.list_only:
        raise SystemExit(f"环境文件缺少变量：{'、'.join(missing)}")
    exit_code = asyncio.run(run(base_url, env, args.timeout, list_only=args.list_only))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
