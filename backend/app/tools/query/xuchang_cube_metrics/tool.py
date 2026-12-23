"""许昌空气质量语义层查询工具（Cube Core REST / 127.0.0.1:4610）。

对接 xuchang-cube 语义层（projects/xuchang/data-ops/cube，Cube Core 0.35，
docker 宿主机部署）。Agent 传"度量+维度+时间范围"点数即可，不写 SQL——
指标口径唯一锁死在 schema/*.js 与采集 fetcher，同一问题永远同一个数。

口径一致性: 本文件 CATALOG 必须与 schema/*.js、采集 fetcher 三方保持一致
（采集: backend/app/fetchers/xuchang_henan_ssfb_publish.py、
xuchang_henan_ranking_recalc.py）。
查询走 JWT（CUBE_API_SECRET），连库侧为 cube_reader 只读账号，
无新增数据库权限。
"""

from __future__ import annotations

import asyncio
import base64
import difflib
import hashlib
import hmac
import json
import os
import re
import time
from collections.abc import Iterator, Mapping
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

import httpx
import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.utils.error_sanitizer import sanitize_error_text
from app.utils.path_config import resolve_agent_path
from .quality_policy import quality_guidance
from .result_contract import validate_result
from .semantic_registry import cube_metadata

if TYPE_CHECKING:
    from app.agent.context import ExecutionContext

logger = structlog.get_logger()

# ---------------------------------------------------------------- 语义目录
# 成员真相: data-ops 管道生成产物 catalog.generated.json（cube/schema/*.js ×
# semantic/registry.yaml，生成器 projects/xuchang/data-ops/semantic/
# gen_semantic_artifacts.py，--check 漂移门）。改口径只改 schema/registry 后重跑生成器。
# fail-closed: 成员白名单是查询校验的地基，产物缺失/损坏必须启动即失败，不降级。
CATALOG_PATH = resolve_agent_path(
    "backend/app/tools/query/xuchang_cube_metrics/catalog.generated.json")


def _load_catalog() -> Dict[str, Dict[str, List[Dict[str, str]]]]:
    from pathlib import Path as _Path
    try:
        payload = json.loads(_Path(CATALOG_PATH).read_text(encoding="utf-8"))
        cubes = payload.get("cubes")
        if not isinstance(cubes, dict) or not cubes:
            raise ValueError("cubes 为空")
        return cubes
    except FileNotFoundError as exc:
        raise RuntimeError(
            f"语义目录产物缺失: {CATALOG_PATH}; "
            "运行 projects/xuchang/data-ops/semantic/gen_semantic_artifacts.py 生成"
        ) from exc
    except Exception as exc:
        raise RuntimeError(f"语义目录产物损坏: {CATALOG_PATH} ({exc})") from exc


class _LazyCatalog(Mapping):
    """导入期不读产物，首次访问才 fail-closed 加载语义目录。

    目录缺失/损坏仍在首次使用时抛 RuntimeError（保留 fail-closed 的数据正确性），
    但不再让「导入工具模块」本身成为进程启动硬依赖——纯 main / 非许昌项目工作树
    没有 xuchang 生成产物时也能正常启动。
    """

    def __init__(self) -> None:
        self._data: Optional[Dict[str, Dict[str, List[Dict[str, str]]]]] = None

    def _load(self) -> Dict[str, Dict[str, List[Dict[str, str]]]]:
        if self._data is None:
            self._data = _load_catalog()
        return self._data

    def __getitem__(self, key: str):
        return self._load()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._load())

    def __len__(self) -> int:
        return len(self._load())


CATALOG: Mapping[str, Dict[str, List[Dict[str, str]]]] = _LazyCatalog()

ALLOWED_FILTER_OPERATORS = {
    "equals", "notEquals", "contains", "notContains", "in", "notIn",
    "afterDate", "beforeDate", "afterOrOnDate", "beforeOrOnDate",
    "set", "notSet",
}

DATA_WINDOW_NOTE = "数据窗口: 2026-10-03 起(源平台仅保留约8天滚动+每日累积);"


def _make_token(secret: str, ttl_seconds: int = 300) -> str:
    """HS256 JWT（Cube API_SECRET 鉴权, 短时效, 每次调用现签）。"""
    def b64url(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    header = b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = b64url(json.dumps({"exp": int(time.time()) + ttl_seconds}).encode())
    signature = b64url(
        hmac.new(secret.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
    )
    return f"{header}.{payload}.{signature}"


async def cube_load(query: Dict[str, Any]) -> List[Dict[str, Any]]:
    """执行一次 Cube Core /load 查询，返回解包 value 后的扁平行。

    工具执行路径（XuchangCubeMetricsTool.execute）与大屏快照 fetcher
    共用此入口，鉴权、排队等待与错误语义只维护一份。
    """
    base_url = os.getenv("CUBE_API_URL", "http://127.0.0.1:4610/cubejs-api/v1")
    secret = os.getenv("CUBE_API_SECRET", "")
    if not secret:
        raise RuntimeError("CUBE_API_SECRET 未配置(语义层鉴权)")

    token = _make_token(secret)
    wait_seconds = float(os.getenv("CUBE_API_WAIT_SECONDS", "60"))
    started = time.monotonic()
    deadline = started + wait_seconds
    body: Dict[str, Any] = {}
    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            resp = await client.post(
                f"{base_url}/load",
                json={"query": query},
                headers={"Authorization": token},
            )
            if resp.status_code != 200:
                detail = resp.text[:500]
                raise RuntimeError(f"语义层返回 {resp.status_code}: {detail}")
            body = resp.json()
            pending = str(body.get("error") or "")
            if "continue wait" not in pending.lower():
                break
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"语义层查询排队超时({round(time.monotonic() - started, 1)}s): {pending}"
                )
            await asyncio.sleep(1.5)
    if body.get("error"):
        raise RuntimeError(f"语义层错误: {body['error']}")
    rows = body.get("data")
    if not isinstance(rows, list):
        raise RuntimeError("语义层响应缺少有效的数据列表")

    return [
        {k: (v.get("value") if isinstance(v, dict) else v)
         for k, v in row.items()}
        for row in rows
    ]


class XuchangCubeMetricsTool(LLMTool):
    """经语义层查询许昌空气质量指标（口径唯一,免写SQL）。"""

    DEFAULT_LIMIT = 50
    MAX_LIMIT = 1000

    def __init__(self):
        self.tool_name = "xuchang_cube_metrics"
        function_schema = {
            "name": self.tool_name,
            "description": (
                "查询许昌空气质量(语义层,免SQL):河南18城市组(含济源)小时/日"
                "六参数与AQI、区县聚合与县级站小时/日、"
                "月度统计(CountyMonth*/ProvinceMonth*)与省平台补充(HenanPlatformAqMonth/Year/Accumulate)。"
                "年度目标=XuchangCityYearTarget等3个;168排名:历史官方定版=Rank168CityMonthly,"
                "最新/实时参考排名=airdata_calc_report_summary is_rank=true,仅作参考非定版)。"
                "【路由】城市日排名=SsfbCityRanking(仅periodType=daily);"
                "区县排名=SsfbCounty*Rank,站点排名=SsfbSite*Rank(排名规则:数值越低越靠前,并列);"
                "区县级查询有五类口径:区县聚合=SsfbCountyHour/Day,区内县级站=SsfbSite*,"
                "乡镇=Town*,办事处(城区街道)=OfficeFiveMinute/OfficeHour(仅PM2.5/PM10),"
                "省控(六参数,仅小时)=ShengkongHour(办事处/省控滚动保留30天,不做历史回看;"
                "无AQI按HJ633推算并注明);区内梯度与局地异常优先乡镇/办事处站网,"
                "县级站/省控站是单点参照;示范区/开发区/东城区区域浓度/过程/对比首选"
                "SsfbCountyHour/Day,单站不得替代区县聚合值;"
                "月度及以上统计只用官方口径Cube:已发布历史优先ProvinceMonth/Cum与CountyMonth/Cum;"
                "许昌市及县市区当月MTD、当年截至某日YTD、完整月/年及官方报表缺期一律用"
                "HenanPlatformAqMonth/Year/Accumulate(来源=河南省城市空气质量大数据综合应用系统),"
                "累计过滤periodType=mtd/ytd,均须单一standard;年度考核仍以Xuchang*YearTarget定版,省平台仅补充;"
                "中台airdata_calc_report_summary不支持区县市统计,禁止调用或改查城市/站点结果替代;"
                "禁止把日值自算成月度及以上;"
                "乡镇站小时/日用TownHour/TownDay且必须过滤caliber(官方结论用app,"
                "app断档时回退src并注明未审核);5分钟实时用TownFiveMinute(原始口径,AQI按HJ633推算)。"
                "【数据窗口】2026-10-03起(源仅保留约8天滚动+每日累积);月报/年度Cube窗口见describe。"
                "【成员目录】describe_cube='cubes' 列索引,传Cube名取成员与限制;目录与查询分次调用。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "measures": {
                        "type": "array", "items": {"type": "string"},
                        "description": "度量成员,如 ['SsfbCityRanking.rankPm25','SsfbCityRanking.avgPm25'],须同一Cube",
                    },
                    "describe_cube": {
                        "type": "string",
                        "description": "(可选)只查语义目录不执行查询:'cubes'列出全部Cube索引;传Cube名取其成员目录(中文名)、口径、窗口与限制",
                    },
                    "dimensions": {
                        "type": "array", "items": {"type": "string"},
                        "description": "(可选)分组维度,如 ['SsfbCityRanking.city']",
                    },
                    "time_dimension": {
                        "type": "string",
                        "description": "(可选)时间维度成员,如 'SsfbCityHour.dataTime'",
                    },
                    "date_range": {
                        "description": "(可选)'last 7 days'等关键字,或 ['2026-10-03','2026-10-09']",
                    },
                    "granularity": {
                        "type": "string", "enum": ["hour", "day", "week", "month", "year"],
                        "description": "(可选)时间粒度,给趋势序列时用",
                    },
                    "filters": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "member": {"type": "string"},
                                "operator": {"type": "string"},
                                "values": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["member", "operator"],
                        },
                        "description": "(可选)过滤条件,如 SsfbCityRanking.period equals 2026-10、SsfbCityHour.city in [济源市,许昌市]",
                    },
                    "order": {
                        "type": "object",
                        "description": "(可选)排序,如 {'SsfbCityRanking.rankPm25':'asc'}",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 1000,
                        "description": "返回行数上限(默认50,1~1000)",
                        "default": 50,
                    },
                },
                "required": [],
            },
        }
        super().__init__(
            name=self.tool_name,
            description="查询许昌空气质量指标(语义层REST,口径唯一,免SQL,含济源排名)",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    # ------------------------------------------------------------ 校验
    def _member_cube(self, member: str, kind: str) -> Optional[str]:
        if not isinstance(member, str) or "." not in member:
            return None
        cube, name = member.split(".", 1)
        part = CATALOG.get(cube)
        if not part:
            return None
        key = "measures" if kind == "measure" else "dimensions"
        if name not in {m["name"] for m in part[key]}:
            return None
        return cube

    def _suggest(self, member: str, *, kind: Optional[str] = None) -> str:
        """未知成员的相近名召回（错误信息即召回钩子）。

        分层给出最可能的纠正路径（借鉴江苏/广东工具实践）：
        - 漏写 Cube 前缀：先按短成员名跨 Cube 召回，再提示 'Cube.成员' 写法；
        - Cube 名拼错：给出相近 Cube 与可用 Cube/索引入口；
        - 成员名拼错：限定类别给同 Cube 相近成员与成员速查，避免把写错的维度又推荐回来。
        """
        member = str(member)
        if "." not in member:
            short_to_full: list[tuple[str, str]] = []
            for cube_name in CATALOG:
                part = CATALOG.get(cube_name) or {}
                if kind in (None, "measure"):
                    short_to_full.extend(
                        (m["name"], f"{cube_name}.{m['name']}")
                        for m in part.get("measures", [])
                    )
                if kind in (None, "dimension"):
                    short_to_full.extend(
                        (d["name"], f"{cube_name}.{d['name']}")
                        for d in part.get("dimensions", [])
                    )
            short_names = [short for short, _ in short_to_full]
            close_short = difflib.get_close_matches(member, short_names, n=4, cutoff=0.6)
            full_matches: list[str] = []
            for short in close_short:
                for maybe_short, full in short_to_full:
                    if maybe_short == short and full not in full_matches:
                        full_matches.append(full)
                        if len(full_matches) >= 4:
                            break
                if len(full_matches) >= 4:
                    break
            if full_matches:
                return (
                    f";缺少 Cube 前缀，相近成员: {', '.join(full_matches)}"
                    ";正确写法为 'Cube.成员'"
                )
            return (
                ";缺少 Cube 前缀，正确写法为 'Cube.成员'；"
                "用 describe_cube='cubes' 查看全部 Cube"
            )
        cube, _, _name = member.partition(".")
        part = CATALOG.get(cube)
        if not part:
            close_cubes = difflib.get_close_matches(cube, list(CATALOG), n=3, cutoff=0.4)
            hint = f";相近 Cube: {', '.join(close_cubes)}" if close_cubes else ""
            return (
                f";未知 Cube {cube}{hint}；可用 Cube: {', '.join(CATALOG)}；"
                "用 describe_cube='cubes' 查看索引"
            )
        candidates = []
        if kind in (None, "measure"):
            candidates.extend(f"{cube}.{m['name']}" for m in part.get("measures", []))
        if kind in (None, "dimension"):
            candidates.extend(f"{cube}.{d['name']}" for d in part.get("dimensions", []))
        close = [
            item
            for item in difflib.get_close_matches(member, candidates, n=4, cutoff=0.6)
            if item != member
        ][:3]
        suffix = f";相近成员: {', '.join(close)}" if close else ";用 describe_cube='<Cube名>' 查该Cube成员目录"
        return suffix + self._member_digest(cube)

    def _member_digest(self, cube: Optional[str]) -> str:
        """错误即目录：附该 Cube 紧凑成员清单，模型下一轮即可修对，无需再 describe。"""
        if not cube or cube not in CATALOG:
            return ""
        part = CATALOG[cube]
        measures = ",".join(m["name"] for m in part.get("measures", []))
        dimensions = ",".join(d["name"] for d in part.get("dimensions", []))
        return f"；{cube} 成员速查: measures=[{measures}] dimensions=[{dimensions}]"

    def _related_member_hint(self, cube: str, queried_measures: Optional[List[str]]) -> str:
        """成功结果的相关成员提示：Cube 含同比成员而本次完全未查时提示直接查询（目录在需要的时刻送达）。"""
        part = CATALOG.get(cube) or {}
        queried_short = {
            str(m).split(".", 1)[-1] for m in (queried_measures or [])
        }
        if any("yoy" in name.lower() for name in queried_short):
            return ""
        related = [m for m in part.get("measures", []) if "yoy" in m["name"].lower()]
        if not related:
            return ""
        detail = "、".join(f"{m['name']}={m.get('title', '')}" for m in related[:3])
        return f"；本 Cube 含官方同比成员可直接查询勿手算: {detail}"

    def _validate(self, measures, dimensions, time_dimension, filters):
        if not measures:
            return None, "measures 不能为空"
        cubes = set()
        for m in measures:
            c = self._member_cube(m, "measure")
            if c is None:
                if self._member_cube(m, "dimension") is not None:
                    cube = self._member_cube(m, "dimension")
                    return None, (
                        f"{m} 是维度不是度量，请放到 dimensions 中使用，"
                        f"不要在 measures 里查{self._member_digest(cube)}"
                    )
                return None, f"未知度量 {m}(不在语义目录中){self._suggest(m, kind='measure')}"
            cubes.add(c)
        for d in dimensions or []:
            c = self._member_cube(d, "dimension")
            if c is None:
                if self._member_cube(d, "measure") is not None:
                    cube = self._member_cube(d, "measure")
                    return None, (
                        f"{d} 是度量不是维度，请放到 measures 中使用，"
                        f"不要在 dimensions 里查{self._member_digest(cube)}"
                    )
                return None, f"未知维度 {d}(不在语义目录中){self._suggest(d, kind='dimension')}"
            cubes.add(c)
        if time_dimension:
            c = self._member_cube(time_dimension, "dimension")
            if c is None:
                return None, (
                    f"未知时间维度 {time_dimension}"
                    f"{self._suggest(time_dimension, kind='dimension')}"
                )
            cubes.add(c)
        if filters is not None and not isinstance(filters, list):
            return None, "filters 必须为过滤条件对象数组"
        for f in filters or []:
            if not isinstance(f, dict):
                return None, f"过滤条件必须是对象: {f!r}"
            member = str(f.get("member", ""))
            c = self._member_cube(member, "dimension")
            if c is None:
                return None, (
                    f"过滤条件成员未知或不是维度: {member}"
                    f"{self._suggest(member, kind='dimension')}"
                )
            if f.get("operator") not in ALLOWED_FILTER_OPERATORS:
                if member == time_dimension:
                    return None, (
                        f"时间范围不要用 filters: 请传 date_range=['YYYY-MM-DD','YYYY-MM-DD'] "
                        f"并给 granularity='hour'；time_dimension={time_dimension}"
                    )
                allowed = ",".join(sorted(ALLOWED_FILTER_OPERATORS))
                return None, f"不支持的过滤操作符: {f.get('operator')}；可用: {allowed}"
            if f.get("operator") not in {"set", "notSet"} and not f.get("values"):
                return None, (
                    f"过滤条件 {member} 缺少 values；可用示例: "
                    f"{{\"member\":\"{member}\",\"operator\":\"equals\",\"values\":[\"...\"]}}"
                )
            cubes.add(c)
        if len(cubes) > 1:
            return None, f"一次查询只能用一个 Cube 的成员,当前跨了: {sorted(cubes)}"
        cube = cubes.pop()
        if cube.startswith("HenanPlatformAq"):
            standard_values = {
                str(value) for item in filters or []
                if item.get("member") == f"{cube}.standard"
                for value in (item.get("values") or [])
            }
            if not standard_values.intersection({"new", "old"}):
                return None, f"{cube} 必须明确过滤 standard=new 或 standard=old；2026年起仅有 new"
            if cube == "HenanPlatformAqAccumulate":
                period_values = {
                    str(value) for item in filters or []
                    if item.get("member") == f"{cube}.periodType"
                    for value in (item.get("values") or [])
                }
                if not period_values.intersection({"mtd", "ytd"}):
                    return None, "HenanPlatformAqAccumulate 必须明确过滤 periodType=mtd(当月累计) 或 ytd(当年累计)"
        if cube in {"TownHour", "TownDay"}:
            caliber_filters = [
                f for f in filters or []
                if f.get("member") == f"{cube}.caliber"
            ]
            if not caliber_filters:
                return None, f"{cube} 必须明确过滤 caliber=app 或 caliber=src，避免原始与审核口径重复计数"
            values = {
                str(value) for item in caliber_filters for value in (item.get("values") or [])
            }
            if not values.intersection({"app", "src"}):
                return None, f"{cube}.caliber 只能使用 app 或 src"
        return cube, None

    # ------------------------------------------------------------ 执行
    async def execute(
        self,
        context: Optional["ExecutionContext"] = None,
        measures: Optional[List[str]] = None,
        dimensions: Optional[List[str]] = None,
        time_dimension: Optional[str] = None,
        date_range: Any = None,
        granularity: Optional[str] = None,
        filters: Optional[List[Dict[str, Any]]] = None,
        order: Optional[Dict[str, str]] = None,
        limit: Optional[int] = None,
        describe_cube: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        # 混合调用（describe_cube+查询参数）按查询执行：意图明确时服务意图，
        # 参数问题交给校验器纠错；describe_cube 仅在无查询参数时才走目录分支。
        has_query_params = any((
            measures, dimensions, time_dimension, date_range, filters, granularity, order,
        ))
        mixed_describe = bool(describe_cube) and has_query_params
        if describe_cube and not mixed_describe:
            if describe_cube in {"cubes", "all", "index", "目录", "全部"}:
                items = []
                for name in sorted(CATALOG):
                    meta = cube_metadata(name, CATALOG)
                    items.append({
                        "cube": name,
                        "measures": len(CATALOG[name]["measures"]),
                        "dimensions": len(CATALOG[name]["dimensions"]),
                        "applicability": meta.get("applicability"),
                        "source_window": meta.get("source_window"),
                    })
                return {
                    "status": "success",
                    "success": True,
                    "cubes": items,
                    "metadata": {
                        "tool_name": self.tool_name,
                        "mode": "cube_index",
                        "cube_count": len(items),
                    },
                    "summary": f"共 {len(items)} 个 Cube；传具体 Cube 名取成员目录",
                }
            if describe_cube not in CATALOG:
                close = difflib.get_close_matches(describe_cube, list(CATALOG), n=3, cutoff=0.6)
                hint = f"相近 Cube: {', '.join(close)}; " if close else ""
                return {
                    "status": "failed",
                    "success": False,
                    "data": None,
                    "metadata": {
                        "tool_name": self.tool_name,
                        "mode": "cube_describe",
                        "requested_cube": describe_cube,
                        "close_matches": close,
                    },
                    "summary": f"未知 Cube: {describe_cube}。{hint}用 describe_cube='cubes' 列出全部 Cube。",
                }
            semantic = cube_metadata(describe_cube, CATALOG)
            members = CATALOG[describe_cube]
            payload = {
                "status": "success",
                "success": True,
                "cube": describe_cube,
                "metadata": {
                    "tool_name": self.tool_name,
                    "mode": "cube_describe",
                    "cube": describe_cube,
                    "measure_count": len(members["measures"]),
                    "dimension_count": len(members["dimensions"]),
                },
                "members": {
                    "measures": [
                        {"name": f"{describe_cube}.{m['name']}", "title": m.get("title", m["name"])}
                        for m in members["measures"]
                    ],
                    "dimensions": [
                        {"name": f"{describe_cube}.{d['name']}", "title": d.get("title", d["name"])}
                        for d in members["dimensions"]
                    ],
                },
                "semantic_context": {
                    "registry_version": semantic.get("registry_version", 0),
                    "dataset": semantic.get("dataset"),
                    "grain": semantic.get("grain"),
                    "applicability": semantic.get("applicability"),
                    "source_window": semantic.get("source_window"),
                    "limitations": semantic.get("limitations", []),
                    "metric_definitions": semantic.get("measures", {}),
                },
                "summary": f"{describe_cube} 成员目录与指标定义（registry v{semantic.get('registry_version', 0)}）",
            }
            contract_errors = validate_result("metric_definition", payload)
            if contract_errors:
                logger.warning("xuchang_metric_definition_contract_violation", errors=contract_errors)
            return payload
        cube, err = self._validate(measures, dimensions, time_dimension, filters)
        if err:
            return {
                "status": "failed",
                "success": False,
                "error": err,
                "data": None,
                "metadata": {"tool_name": self.tool_name},
                "summary": f"参数校验失败: {err}",
            }
        if granularity is not None and granularity not in {"hour", "day", "week", "month", "year"}:
            message = (
                f"granularity 不支持: {granularity}；可用: hour, day, week, month, year"
            )
            return {
                "status": "failed",
                "success": False,
                "error": message,
                "data": None,
                "metadata": {"tool_name": self.tool_name, "cube": cube},
                "summary": f"参数校验失败: {message}",
            }
        if limit is None:
            effective_limit = self.DEFAULT_LIMIT
        else:
            if isinstance(limit, bool):
                effective_limit = None
            else:
                try:
                    effective_limit = int(limit)
                except (TypeError, ValueError):
                    effective_limit = None
            if effective_limit is None or not 1 <= effective_limit <= self.MAX_LIMIT:
                message = f"limit 需为 1~{self.MAX_LIMIT} 的整数，收到: {limit!r}"
                return {
                    "status": "failed",
                    "success": False,
                    "error": message,
                    "data": None,
                    "metadata": {"tool_name": self.tool_name, "cube": cube},
                    "summary": f"参数校验失败: {message}",
                }
        if order is not None:
            if not isinstance(order, dict):
                message = "order 必须为对象，如 {'SsfbCityRanking.rankPm25':'asc'}"
                return {
                    "status": "failed",
                    "success": False,
                    "error": message,
                    "data": None,
                    "metadata": {"tool_name": self.tool_name, "cube": cube},
                    "summary": f"参数校验失败: {message}",
                }
            part = CATALOG.get(cube) or {}
            allowed_members = {
                f"{cube}.{m['name']}" for m in part.get("measures", []) + part.get("dimensions", [])
            }
            invalid = [str(k) for k in order if str(k) not in allowed_members]
            if invalid:
                close = difflib.get_close_matches(str(invalid[0]), list(allowed_members), n=3, cutoff=0.6)
                hint = f"；相近成员: {', '.join(close)}" if close else ""
                message = (
                    f"order 成员不属于 {cube}: {', '.join(invalid)}{hint}"
                    f"{self._member_digest(cube)}"
                )
                return {
                    "status": "failed",
                    "success": False,
                    "error": message,
                    "data": None,
                    "metadata": {"tool_name": self.tool_name, "cube": cube},
                    "summary": f"参数校验失败: {message}",
                }
            bad_dir = [str(v) for v in order.values() if str(v).lower() not in {"asc", "desc"}]
            if bad_dir:
                message = f"order 方向只能是 asc/desc，收到: {', '.join(bad_dir)}"
                return {
                    "status": "failed",
                    "success": False,
                    "error": message,
                    "data": None,
                    "metadata": {"tool_name": self.tool_name, "cube": cube},
                    "summary": f"参数校验失败: {message}",
                }
            order = {str(k): str(v).lower() for k, v in order.items()}

        query: Dict[str, Any] = {"measures": measures}
        if dimensions:
            query["dimensions"] = dimensions
        if time_dimension:
            td: Dict[str, Any] = {"dimension": time_dimension}
            if date_range:
                td["dateRange"] = date_range
            if granularity:
                td["granularity"] = granularity
            query["timeDimensions"] = [td]
        if filters:
            query["filters"] = filters
        if order:
            query["order"] = order
        query["limit"] = effective_limit

        started = time.monotonic()
        try:
            results = await cube_load(query)
            row_count = len(results)
        except Exception as exc:
            logger.error(
                "xuchang_cube_metrics_failed",
                cube=cube,
                query=json.dumps(query, ensure_ascii=False),
                error=str(exc),
            )
            safe_error = sanitize_error_text(exc, limit=300) or "语义层查询失败"
            return {
                "status": "failed",
                "success": False,
                "error": safe_error,
                "data": None,
                "metadata": {"tool_name": self.tool_name, "cube": cube},
                "summary": f"语义层查询失败: {safe_error}",
            }

        elapsed = round(time.monotonic() - started, 2)
        preview_truncated = len(results) > 24
        sample_data = results[:12] + results[-12:] if preview_truncated else results
        saved_path = None
        if preview_truncated and context:
            saved_path = context.save_data(
                data=results,
                schema="metrics_query_result",
                metadata={"cube": cube, "query": query, "row_count": row_count},
            )
            logger.info(
                "xuchang_cube_metrics_large_result_saved",
                path=str(saved_path),
                row_count=row_count,
            )

        semantic = cube_metadata(cube, CATALOG)
        data_as_of = self._infer_data_as_of(results)
        if not row_count:
            quality_status = "blocked"
        elif data_as_of:
            quality_status = "ok"
        else:
            quality_status = "degraded"
        payload = {
            "status": "success" if row_count else "empty",
            "success": True,
            "data": sample_data,
            **({"file_path": saved_path} if saved_path else {}),
            "metadata": {
                "tool_name": self.tool_name,
                "cube": cube,
                "row_count": row_count,
                "displayed_count": len(sample_data),
                "preview_truncated": preview_truncated,
                "elapsed_seconds": elapsed,
                "truncated_to_sample": len(sample_data) < row_count,
            },
            "count": row_count,
            "sample_count": len(sample_data),
            "data_as_of": data_as_of,
            "quality_status": quality_status,
            "semantic_context": {
                "registry_version": semantic.get("registry_version", 0),
                "dataset": semantic.get("dataset"),
                "grain": semantic.get("grain"),
                "applicability": semantic.get("applicability"),
                "source_window": semantic.get("source_window"),
                "data_as_of": data_as_of,
                "limitations": semantic.get("limitations", []),
                "metric_definitions": {
                    member.split(".", 1)[-1]: semantic.get("measures", {}).get(member.split(".", 1)[-1], {})
                    for member in measures or []
                },
                "quality_guidance": quality_guidance(quality_status),
            },
            "summary": (
                f"查询 {cube} 返回 {row_count} 行"
                + (
                    f"；仅展示首尾各 12 行共 {len(sample_data)} 行"
                    + (
                        f"，完整结果已保存为 {saved_path}（可用 read_file 读取）"
                        if saved_path
                        else "，完整结果未落盘"
                    )
                    if preview_truncated
                    else ""
                )
                + (f"；本次结果中最新日期为 {data_as_of}" if data_as_of else "")
                + ("；当前条件匹配零行，无法据此形成定量结论" if not row_count else "")
                + (f"；命中 {query['limit']} 行上限，可能还有匹配记录" if row_count == query["limit"] else "")
                + ("；已忽略同时传入的 describe_cube，目录与查询分两次调用" if mixed_describe else "")
                + (self._related_member_hint(cube, measures) if row_count else "")
            ),
        }
        contract_errors = validate_result("metric_query", payload)
        if contract_errors:
            logger.warning("xuchang_metric_result_contract_violation", errors=contract_errors)
        return payload

    _TIME_KEY_NAMES = frozenset({
        "datatime", "datadate", "computedat", "period", "datamonth",
        "periodend", "month", "day", "hour",
    })
    _DATE_LIKE = re.compile(r"^\d{4}-\d{2}(-\d{2})?")

    @classmethod
    def _infer_data_as_of(cls, results: List[Dict[str, Any]]) -> Optional[str]:
        values = []
        for row in results:
            for key, value in row.items():
                short_key = str(key).lower().rsplit(".", 1)[-1]
                if short_key not in cls._TIME_KEY_NAMES or value is None:
                    continue
                text = str(value).strip()
                if cls._DATE_LIKE.match(text):
                    values.append(text)
        return max(values) if values else None
