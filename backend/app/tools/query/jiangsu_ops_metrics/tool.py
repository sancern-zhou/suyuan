"""江苏运维指标受限聚合入口（Web 助手能力插件 jiangsu_ops_metrics）。

与 jiangsu_query_metrics 同源：复用同一份语义目录、Cube 查询、质量门、审计与结果
契约（继承其 execute 编排）。差别只在授权边界——同一份允许名单同时约束目录、度量、
分组、时间维度、过滤、排序与结果投影：名单外的成员在这里既列不出也查不到。
人员（质控日志操作用户）与高基数标识（任务 rId、设备编码，可反推到单条记录）不开放
直载，需要时委派 jiangsu_ops_* 专业子模式取证。目录新增成员默认不开放，须评审后
加入名单（tests/test_jiangsu_ops_metrics_tool.py 对账）。
"""

import difflib
import time
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.tools.query.jiangsu_cube_metrics.tool import (
    ALLOWED_FILTER_OPERATORS,
    CATALOG,
    JiangsuQueryMetricsTool,
)

if TYPE_CHECKING:
    from app.agent.context import ExecutionContext

logger = structlog.get_logger(__name__)

# 助手可直查的成员（Cube → measures/dimensions），显式逐项列出：目录新增成员不会
# 自动进入名单。排除三类：人员（QcRunLog.userName 操作用户）与高基数标识
# （QcTaskStatus.rid / QcRunLog.rid 任务标识、DeviceLifecycle.deviceCode 设备编码）。
ALLOWED_MEMBERS: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "WorkOrder": {
        "measures": (
            "count", "overdueCount", "overdueRate", "responseEvaluable",
            "responseWithin2hCount", "responseWithin2hRate", "recoverEvaluable",
            "recoverWithin4hCount", "recoverWithin4hRate", "repeatFaultCount",
            "repeatFaultRate", "avgResponseMinutes", "avgProcessMinutes",
            "avgRepairMinutes", "avgLinkedAlarms1d",
        ),
        "dimensions": (
            "cityName", "cityCode", "stationCode", "stationName", "stationTypeName",
            "orderStatus", "urgency", "orderType", "isOverdue", "isRepeatFault",
            "repeatBasis", "createTime", "finishTime",
        ),
    },
    "AlarmEvent": {
        "measures": (
            "count", "unresolvedCount", "unresolvedRate", "convertedCount",
            "toWorkOrderRate", "avgDurationMinutes", "avgHandleMinutes",
        ),
        "dimensions": (
            "cityName", "stationCode", "stationName", "alarmLevel", "alarmState",
            "ruleType", "isUnresolved", "alarmTime",
        ),
    },
    "StationAlarmLog": {
        "measures": ("count", "severeCount", "urgentCount", "unresolvedCount"),
        "dimensions": (
            "cityName", "stationCode", "stationName", "alarmGrade", "alarmType",
            "subcatalog", "source", "alarmStatus", "description", "alarmTime",
        ),
    },
    "QcTaskStatus": {
        "measures": ("count",),
        "dimensions": ("cityName", "stationCode", "stationName", "poll", "qcType", "rStart"),
    },
    "StationEnvPower": {
        "measures": ("count", "avgValue", "maxValue", "minValue"),
        "dimensions": (
            "cityName", "stationCode", "stationName", "pollutantCode", "timePoint", "mark",
        ),
    },
    "QcAirData": {
        "measures": ("count", "avgDataValue", "maxDataValue", "minDataValue"),
        "dimensions": (
            "cityName", "stationCode", "stationName", "poll", "qcType", "timePoint",
            "unit", "isQCing",
        ),
    },
    "QcRunLog": {
        "measures": ("count", "errorCount", "warnCount"),
        "dimensions": ("stationCode", "stationName", "poll", "qcType", "strEvent", "target", "recordTime"),
    },
    "QcExecution": {
        "measures": ("count", "assessedCount", "qualifiedCount", "qualifiedRate", "avgInaccuracy"),
        "dimensions": (
            "cityName", "stationCode", "stationName", "pollutant", "taskType", "resultCn",
            "isQualified", "qcDate",
        ),
    },
    "Inspection": {
        "measures": (
            "count", "finishedCount", "finishedRate", "overdueCount", "overdueRate",
            "linkedOrderCount", "toWorkOrderRate",
        ),
        "dimensions": (
            "cityName", "stationCode", "stationName", "stationTypeName", "ruleType",
            "statusCn", "isFinished", "isOverdue", "taskDate",
        ),
    },
    "StationHealth": {
        "measures": (
            "count", "highRiskCount", "midRiskCount", "totalOrders30d", "totalOverdue30d",
            "totalRepeatFault30d", "avgOverdueRate30d", "avgResponseMinutes30d",
            "totalAlarms7d", "totalAlarms30d", "totalUnresolvedAlarms",
        ),
        "dimensions": (
            "cityName", "stationCode", "stationName", "riskLevel", "stationStatus",
            "isMonitor", "lastAlarmTime",
        ),
    },
    "StationDaily": {
        "measures": (
            "count", "activeStations", "createdSum", "finishedSum", "overdueCreatedSum",
            "alarmsSum", "signinsSum",
        ),
        "dimensions": ("profileDate", "cityName", "stationCode", "stationName"),
    },
    "DeviceLifecycle": {
        "measures": ("count", "distinctDevices", "startEvents", "repairEvents", "stopEvents", "scrapEvents"),
        "dimensions": (
            "cityName", "cityCode", "stationCode", "stationName", "deviceTypeName",
            "eventType", "stateAfter", "eventSource", "eventTime",
        ),
    },
    "QcArrangement": {
        "measures": ("count", "expiredCount", "waitingCount", "runningCount", "deletedCount"),
        "dimensions": (
            "cityName", "cityCode", "stationCode", "stationName", "pollutant", "taskType",
            "statusCn", "plannedTime",
        ),
    },
}

TIME_DIMENSIONS: Dict[str, Tuple[str, ...]] = {
    "WorkOrder": ("createTime", "finishTime"),
    "AlarmEvent": ("alarmTime",),
    "StationAlarmLog": ("alarmTime",),
    "QcTaskStatus": ("rStart",),
    "StationEnvPower": ("timePoint",),
    "QcAirData": ("timePoint",),
    "QcRunLog": ("recordTime",),
    "QcExecution": ("qcDate",),
    "Inspection": ("taskDate",),
    "StationHealth": ("lastAlarmTime",),
    "StationDaily": ("profileDate",),
    "DeviceLifecycle": ("eventTime",),
    "QcArrangement": ("plannedTime",),
}

CUBE_INDEX_KEYWORDS = {"cubes"}

_PART_KEYS: Tuple[Tuple[str, ...], ...] = (("measures",), ("dimensions",), ("measures", "dimensions"))


class JiangsuOpsMetricsTool(JiangsuQueryMetricsTool):
    """Web 助手直载的运维指标聚合查询：成员受 ALLOWED_MEMBERS 约束。"""

    name = "query_jiangsu_ops_metrics"
    DEFAULT_LIMIT = 50
    MAX_LIMIT = 200
    audit_scope = "assistant_restricted"

    def __init__(self):
        self.tool_name = self.name
        cubes_line = "、".join(ALLOWED_MEMBERS)
        function_schema = {
            "name": self.name,
            "description": (
                "查询江苏运维指标的聚合结果（语义层口径，免写 SQL）：故障工单量/2 小时响应率/4 小时恢复率/"
                "30 天重复故障率、告警量/未处理率/转工单率、巡检完成率/超期率/转工单率、质控合格率与质控任务积压、"
                "站点健康与风险分级、站点日趋势、设备生命周期事件、动环与质控曲线点数。"
                "只开放业务聚合成员，按城市、站点、类型或状态分组；人员、单条任务与设备标识不在本工具，"
                "需要时委派 jiangsu_ops_* 专业节点。"
                f"describe_cube='cubes' 列出可查 Cube({cubes_line})；describe_cube='<Cube名>' 取该 Cube 的"
                "可查成员与口径。"
                "红线：WorkOrder 仅故障工单口径，其超期率恒 0 不可评估；4 小时恢复率分母为有解除告警证据的工单"
                "（约 47%），须注明占比；平台获取率/有效率/传输率不在本工具。"
                "返回含 semantic_context（指标定义、数据时点、质量状态），下结论前先判断可评估性。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "measures": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "度量成员，如 ['WorkOrder.responseWithin2hRate','WorkOrder.count']，须同一 Cube",
                    },
                    "describe_cube": {
                        "type": "string",
                        "description": "(可选)只查目录不取数：'cubes' 列出可查 Cube，或传 Cube 名取可查成员与口径",
                    },
                    "dimensions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "(可选)分组维度，如 ['WorkOrder.cityName']；按站点筛选可直接用 stationName 维度",
                    },
                    "time_dimension": {
                        "type": "string",
                        "description": "(可选)时间维度成员，如 'WorkOrder.createTime'",
                    },
                    "date_range": {
                        "description": "(可选)'last 7 days' 等关键字，或 ['2026-10-01','2026-10-31']",
                    },
                    "granularity": {
                        "type": "string",
                        "enum": ["day", "week", "month", "year"],
                        "description": "(可选)时间粒度，取趋势序列时使用",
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
                        "description": "(可选)过滤条件，operator ∈ equals/notEquals/contains/in/afterDate/beforeDate 等",
                    },
                    "order": {
                        "type": "object",
                        "description": "(可选)排序，键为可查成员，值为 asc 或 desc，如 {'WorkOrder.count':'desc'}",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "返回行数上限（默认 50，最大 200）",
                        "default": 50,
                        "maximum": 200,
                    },
                },
                "required": [],
            },
        }
        LLMTool.__init__(
            self,
            name=self.name,
            description="查询江苏运维指标聚合结果（Web 助手受限入口，口径同语义层）",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    # ------------------------------------------------------------ 名单
    def _catalog(self) -> Dict[str, Dict[str, List[Dict[str, str]]]]:
        """目录与查询共用同一份名单：列出来的成员恰好是查得到的成员。"""
        visible = {}
        for cube, allowed in ALLOWED_MEMBERS.items():
            parts = CATALOG.get(cube)
            if not parts:
                continue
            visible[cube] = {
                "measures": [m for m in parts["measures"] if m["name"] in allowed["measures"]],
                "dimensions": [d for d in parts["dimensions"] if d["name"] in allowed["dimensions"]],
            }
        return visible

    @staticmethod
    def _index_hint() -> str:
        return "describe_cube='cubes' 列出可查 Cube；describe_cube='<Cube名>' 取该 Cube 的可查成员"

    @staticmethod
    def _close_names(cube: str, name: str) -> str:
        allowed = ALLOWED_MEMBERS.get(cube) or {}
        pool = sorted({*allowed.get("measures", ()), *allowed.get("dimensions", ())})
        close = difflib.get_close_matches(name, pool, n=3, cutoff=0.5)
        return f"相近的可查成员：{', '.join(f'{cube}.{item}' for item in close)}。" if close else ""

    def _refused(self, cube: str, name: str) -> str:
        """区分「目录里没有」与「目录里有但不开放」，各给下一步可用的指引。"""
        parts = CATALOG.get(cube) or {}
        declared = {m["name"] for m in parts.get("measures", [])} | {d["name"] for d in parts.get("dimensions", [])}
        if name in declared:
            return (
                f"成员 {cube}.{name} 属于人员或单条记录标识类字段，不在助手可查范围；"
                f"需要时委派 jiangsu_ops_* 专业节点取证。{self._close_names(cube, name)}"
            )
        return f"未知成员 {cube}.{name}。{self._close_names(cube, name)}{self._index_hint()}"

    def _allowed_cube(
        self, member: Any, parts: Tuple[str, ...]
    ) -> Tuple[Optional[str], Optional[str]]:
        if not isinstance(member, str) or "." not in member:
            return None, f"成员须写成 'Cube.成员'，收到 {member!r}。{self._index_hint()}"
        cube, name = member.split(".", 1)
        allowed = ALLOWED_MEMBERS.get(cube)
        if allowed is None:
            close = difflib.get_close_matches(cube, ALLOWED_MEMBERS, n=2, cutoff=0.4)
            hint = f"相近的 Cube：{', '.join(close)}。" if close else self._index_hint()
            return None, f"未知 Cube: {cube}。{hint}"
        if not any(name in allowed[part] for part in parts):
            return None, self._refused(cube, name)
        return cube, None

    def _validate(
        self, measures, dimensions, time_dimension, filters
    ) -> Tuple[Optional[str], Optional[str]]:
        if not measures:
            return None, "measures 不能为空"
        cubes = set()
        for member in measures:
            cube, err = self._allowed_cube(member, ("measures",))
            if err:
                return None, err
            cubes.add(cube)
        for member in dimensions or []:
            cube, err = self._allowed_cube(member, ("dimensions",))
            if err:
                return None, err
            cubes.add(cube)
        if time_dimension:
            cube, err = self._allowed_cube(time_dimension, ("dimensions",))
            if err:
                return None, err
            if time_dimension.split(".", 1)[1] not in TIME_DIMENSIONS[cube]:
                options = ", ".join(f"{cube}.{name}" for name in TIME_DIMENSIONS[cube])
                return None, f"time_dimension 须为该 Cube 的时间维度：{options}"
            cubes.add(cube)
        for item in filters or []:
            if not isinstance(item, dict):
                return None, f"过滤条件须为对象，收到 {item!r}"
            cube, err = self._allowed_cube(item.get("member"), ("dimensions",))
            if err:
                return None, f"过滤条件成员不可用：{err}"
            if item.get("operator") not in ALLOWED_FILTER_OPERATORS:
                return None, f"不支持的过滤操作符: {item.get('operator')}"
            cubes.add(cube)
        if len(cubes) > 1:
            return None, f"一次查询只能用一个 Cube 的成员,当前跨了: {sorted(cubes)}"
        return cubes.pop(), None

    def _validate_order(self, order: Any, measures: Any = None) -> Optional[str]:
        if order in (None, {}):
            return None
        if not isinstance(order, dict):
            return "order 须为 {'Cube.成员': 'asc'|'desc'} 形式的对象"
        cubes = {m.split(".", 1)[0] for m in measures or [] if isinstance(m, str) and "." in m}
        for member, direction in order.items():
            _, err = self._allowed_cube(member, _PART_KEYS[2])
            if err:
                return f"排序成员不可用：{err}"
            if direction not in ("asc", "desc"):
                return f"排序方向只支持 asc 或 desc，收到 {direction!r}"
            cubes.add(member.split(".", 1)[0])
        if len(cubes) > 1:
            return f"排序成员须与本次查询同属一个 Cube，当前跨了: {sorted(cubes)}"
        return None

    def _project_rows(self, cube: str, results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """只放行允许名单内的列；名单外的列一旦出现即剔除并高声告警。"""
        allowed = ALLOWED_MEMBERS.get(cube) or {}
        keys = {f"{cube}.{name}" for part in allowed.values() for name in part}
        dropped = sorted({key for row in results for key in row} - keys)
        if dropped:
            logger.warning("assistant_metrics_projection_dropped", cube=cube, columns=dropped)
            results = [{key: value for key, value in row.items() if key in keys} for row in results]
        return results

    # ------------------------------------------------------------ 执行
    async def execute(self, context=None, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        # describe_cube 分支在父类里不校验查询参数；其余分支先补上父类未覆盖的 order 校验。
        if not kwargs.get("describe_cube"):
            err = self._validate_order(kwargs.get("order"), kwargs.get("measures"))
            if err:
                return {
                    "status": "failed",
                    "success": False,
                    "data": None,
                    "metadata": {"tool_name": self.tool_name, "failed_stage": "参数校验"},
                    "summary": f"参数校验失败: {err}",
                }
        return await super().execute(context, *args, **kwargs)

    async def _describe(self, context, describe_cube: str) -> Dict[str, Any]:
        if describe_cube.strip().lower() in CUBE_INDEX_KEYWORDS:
            return await self._describe_index(context, describe_cube)
        payload = await super()._describe(context, describe_cube)
        if payload.get("success"):
            semantic = payload["semantic_context"]
            allowed = ALLOWED_MEMBERS[describe_cube]["measures"]
            # 注册表可能登记了名单外的度量：目录与查询共用同一份名单，这里再收口一次。
            semantic["metric_definitions"] = {
                name: spec for name, spec in semantic.get("metric_definitions", {}).items()
                if name in allowed
            }
            payload["time_dimensions"] = [f"{describe_cube}.{name}" for name in TIME_DIMENSIONS[describe_cube]]
            payload["summary"] = (
                f"{describe_cube} 可查成员与口径目录（registry v{semantic.get('registry_version', 0)}），"
                "率类指标返回百分数 0-100；人员、单条任务与设备标识类成员未开放"
            )
        return payload

    async def _describe_index(self, context, describe_cube: str) -> Dict[str, Any]:
        started = time.monotonic()
        try:
            items = [
                {
                    "cube": cube,
                    "measures": [m["name"] for m in parts["measures"]],
                    "dimensions": [d["name"] for d in parts["dimensions"]],
                }
                for cube, parts in self._catalog().items()
            ]
            return {
                "status": "success",
                "success": True,
                "mode": "cube_index",
                "metadata": {"tool_name": self.tool_name, "operation": "cube_index", "cube_count": len(items)},
                "total": len(items),
                "cubes": items,
                "summary": (
                    f"共 {len(items)} 个可查 Cube（只列助手可查的聚合成员）；"
                    "用 describe_cube='<Cube名>' 取该 Cube 的可查 measures/dimensions 与业务口径。"
                ),
            }
        finally:
            await self._audit(context, describe_cube, {"describe_cube": describe_cube}, 0, "ok", None,
                              False, int((time.monotonic() - started) * 1000))
