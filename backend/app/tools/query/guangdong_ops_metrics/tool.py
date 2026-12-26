"""广东运维指标受限聚合入口（Web 助手能力插件 guangdong_ops_metrics）。

与 guangdong_query_metrics 同源：复用同一份生成目录、Cube 查询、质量门、审计
与结果契约（继承其 execute 编排）。差别只在授权边界——同一份允许名单同时约束
目录、度量、分组、时间维度、过滤、排序与结果投影：名单外的成员在这里既列不出
也查不到。人员、金额与高基数标识类成员不开放直载，需要时委派 gd_ops_data_*
专业子模式取证。目录新增成员默认不开放，须评审后加入名单。
"""

import difflib
import time
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.services.semantic_governance import (
    build_semantic_context,
    cube_entry,
    has_member,
    load_catalog,
    validate_result,
)
from app.tools.query.guangdong_cube_metrics.tool import (
    ALLOWED_FILTER_OPERATORS,
    CATALOG_PATH,
    CUBE_INDEX_KEYWORDS,
    CONTRACT,
    GuangdongQueryMetricsTool,
    _cube_index,
    _unknown_cube_summary,
)

if TYPE_CHECKING:
    from app.agent.context import ExecutionContext

logger = structlog.get_logger(__name__)

# 助手可直查的成员（Cube → measures/dimensions）。排除三类：人员姓名（创建人、
# 当前处理人、运维管理人）、金额（工单费用、绩效核减/扣款/实发）与高基数标识
# （设备编码、关联工单号，可反推到单条记录）。
ALLOWED_MEMBERS: Dict[str, Dict[str, Tuple[str, ...]]] = {
    "WorkOrder": {
        "measures": (
            "attachmentRate", "avgNodeCount", "avgProcessMinutes", "avgRepairMinutes",
            "avgResponseMinutes", "count", "faultCount", "finishRate", "finishedCount",
            "hasAttachmentCount", "overdueCount", "overdueEvaluable", "overdueRate",
            "repeatFaultCount", "repeatFaultRate", "responseEvaluable",
            "responseWithin2hCount", "responseWithin2hRate",
        ),
        "dimensions": (
            "cityCode", "cityName", "createTime", "deviceType", "finishTime", "isFinish",
            "isOverdue", "isRepeatFault", "maintenanceType", "orderOvertime", "orderStatus",
            "orderType", "stationCode", "stationName", "stationType", "stationTypeName",
            "totalOvertime", "urgency",
        ),
    },
    "AlarmNotify": {
        "measures": ("count", "distinctDayCount", "distinctStationCount"),
        "dimensions": (
            "alarmType", "cityName", "notifyChannels", "notifyTime", "stationCode",
            "stationName", "stationTypeName",
        ),
    },
    "StationAlarmStatus": {
        "measures": ("alarmingCount", "count"),
        "dimensions": (
            "alarmStatus", "cityName", "isAlarming", "latestAlarmDesc", "latestAlarmTime",
            "stationCode", "stationName", "stationTypeName",
        ),
    },
    "DeviceLifecycle": {
        "measures": (
            "checkEventCount", "count", "distinctDevices", "lifecycleEventCount",
            "stopEventCount",
        ),
        "dimensions": (
            "cityName", "deviceType", "eventTime", "eventType", "eventTypeCn", "stateAfter",
            "stationCode", "stationName",
        ),
    },
    "InspectionTask": {
        "measures": (
            "count", "distinctStations", "finishedCount", "finishedRate", "overdueCount",
            "overdueRate", "toOrderCount", "toOrderRate",
        ),
        "dimensions": (
            "cityName", "finishDatetime", "isFinished", "isOverdue", "isToOrder",
            "itemFormTag", "planDate", "pollutantType", "ruleCycle", "ruleName",
            "ruleType", "stationCode", "stationName",
        ),
    },
    "Performance": {
        "measures": (
            "avgQcQualifiedRate", "avgTotalScore", "below60Count", "count",
            "distinctStationCount",
        ),
        "dimensions": (
            "cityName", "contractCode", "contractName", "contractStartDate",
            "deductionRemark", "operationUnitName", "performanceMonth", "stationCode",
            "stationName", "stationTypeName", "statusCode",
        ),
    },
    "RoutineAuditEffectiveness": {
        "measures": (
            "auditedOrderCount", "batchCount", "coverageEvaluableBatchCount",
            "coverageRate", "dueOrderCount", "identifiedIssueCount", "overlapGapBatchCount",
            "suspectedAbnormalOrderCount",
        ),
        "dimensions": (
            "auditLine", "auditMonth", "auditWindowEnd", "auditWindowStart",
            "coverageStatus", "lineName", "overlapGap", "reportReady", "taskId",
        ),
    },
}

TIME_DIMENSIONS: Dict[str, Tuple[str, ...]] = {
    "WorkOrder": ("createTime", "finishTime"),
    "AlarmNotify": ("notifyTime",),
    "StationAlarmStatus": ("latestAlarmTime",),
    "DeviceLifecycle": ("eventTime",),
    "InspectionTask": ("planDate", "finishDatetime"),
    "Performance": ("contractStartDate",),
    "RoutineAuditEffectiveness": ("auditWindowStart", "auditWindowEnd"),
}

# 维度取值字典（代码 → 中文）所在文档，项目相对路径；按需 read_file，不内联。
VALUE_DICTIONARIES: Dict[str, str] = {
    "WorkOrder": "projects/guangdong/docs/work-order-semantics/01-工单类型与流程字典.md",
}

_PART_KEYS: Tuple[Tuple[str, ...], ...] = (("measures",), ("dimensions",), ("measures", "dimensions"))


class QueryGuangdongOpsMetricsTool(GuangdongQueryMetricsTool):
    """Web 助手直载的运维指标聚合查询：成员受 ALLOWED_MEMBERS 约束。"""

    name = "query_guangdong_ops_metrics"
    DEFAULT_LIMIT = 50
    MAX_LIMIT = 200
    audit_scope = "assistant_restricted"

    def __init__(self):
        self.tool_name = self.name
        cubes_line = "、".join(ALLOWED_MEMBERS)
        function_schema = {
            "name": self.name,
            "description": (
                "查询广东运维指标的聚合结果（语义层口径，免写 SQL）：工单量/完成率/超期率/2 小时响应率/"
                "30 天重复故障率、告警通知量与当前告警站点、巡检任务完成率/超期率/转工单率、"
                "设备周期检查与启停、站点绩效得分、例行工单审核成效（RoutineAuditEffectiveness 批次口径）。"
                "只开放业务聚合成员，按城市、站点、类型、状态或时间分组；"
                "人员、金额与单据明细不在本工具，需要时委派 gd_ops_data_* 专业节点。"
                "审核成效精确累计/按月、业务键去重与缺口/覆盖率说明优先用 "
                "query_guangdong_routine_audit_effectiveness。"
                f"describe_cube='cubes' 列出可查 Cube({cubes_line})；describe_cube='<Cube名>' 取该 Cube 的"
                "可查成员、口径与取值字典路径。"
                "红线：工单量与时效结论必须按 orderType/orderStatus 声明口径（全类型含作废单）；"
                "超期率只对有计划完成时间的单评估，例行单超期以源系统超时标记 orderOvertime 为准；"
                "响应类指标仅故障单(Fault/SupFault)可评估；告警通知没有处理状态，未处理率不可评估。"
                "返回含 semantic_context（指标定义、数据时点、质量状态），下结论前先判断可评估性。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "measures": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "度量成员，如 ['WorkOrder.finishRate','WorkOrder.count']，须同一 Cube",
                    },
                    "describe_cube": {
                        "type": "string",
                        "description": "(可选)只查目录不取数：'cubes' 列出可查 Cube，或传 Cube 名取可查成员与口径",
                    },
                    "dimensions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "(可选)分组维度，如 ['WorkOrder.cityName']",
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
            description="查询广东运维指标聚合结果（Web 助手受限入口，口径同语义层）",
            category=ToolCategory.QUERY,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    # ------------------------------------------------------------ 名单
    @staticmethod
    def _index_hint() -> str:
        return "describe_cube='cubes' 列出可查 Cube；describe_cube='<Cube名>' 取该 Cube 的可查成员"

    @staticmethod
    def _close_names(cube: str, name: str) -> str:
        allowed = ALLOWED_MEMBERS.get(cube) or {}
        pool = sorted({*allowed.get("measures", ()), *allowed.get("dimensions", ())})
        close = difflib.get_close_matches(name, pool, n=3, cutoff=0.5)
        return f"相近的可查成员：{', '.join(f'{cube}.{item}' for item in close)}。" if close else ""

    def _refused(self, catalog: Dict[str, Any], cube: str, name: str) -> str:
        """区分「目录里没有」与「目录里有但不开放」，各给下一步可用的指引。"""
        if any(has_member(catalog, cube, part, name) for part in ("measures", "dimensions")):
            return (
                f"成员 {cube}.{name} 属于人员、金额或单据明细类字段，不在助手可查范围；"
                f"需要时委派 gd_ops_data_* 专业节点取证。{self._close_names(cube, name)}"
            )
        return f"未知成员 {cube}.{name}。{self._close_names(cube, name)}{self._index_hint()}"

    def _allowed_cube(
        self, catalog: Dict[str, Any], member: Any, parts: Tuple[str, ...]
    ) -> Tuple[Optional[str], Optional[str]]:
        if not isinstance(member, str) or "." not in member:
            return None, f"成员须写成 'Cube.成员'，收到 {member!r}。{self._index_hint()}"
        cube, name = member.split(".", 1)
        allowed = ALLOWED_MEMBERS.get(cube)
        if allowed is None:
            return None, f"未知 Cube: {cube}。{self._index_hint()}"
        if not any(name in allowed[part] for part in parts):
            return None, self._refused(catalog, cube, name)
        return cube, None

    def _validate(
        self, catalog: Dict[str, Any], measures, dimensions, time_dimension, filters
    ) -> Tuple[Optional[str], Optional[str]]:
        if not measures:
            return None, "measures 不能为空"
        cubes = set()
        for member in measures:
            cube, err = self._allowed_cube(catalog, member, ("measures",))
            if err:
                return None, err
            cubes.add(cube)
        for member in dimensions or []:
            cube, err = self._allowed_cube(catalog, member, ("dimensions",))
            if err:
                return None, err
            cubes.add(cube)
        if time_dimension:
            cube, err = self._allowed_cube(catalog, time_dimension, ("dimensions",))
            if err:
                return None, err
            if time_dimension.split(".", 1)[1] not in TIME_DIMENSIONS[cube]:
                options = ", ".join(f"{cube}.{name}" for name in TIME_DIMENSIONS[cube])
                return None, f"time_dimension 须为该 Cube 的时间维度：{options}"
            cubes.add(cube)
        for item in filters or []:
            if not isinstance(item, dict):
                return None, f"过滤条件须为对象，收到 {item!r}"
            cube, err = self._allowed_cube(catalog, item.get("member"), ("dimensions",))
            if err:
                return None, f"过滤条件成员不可用：{err}"
            if item.get("operator") not in ALLOWED_FILTER_OPERATORS:
                # 规范 §1：需要修正时指出具体字段和合法值
                return None, (
                    f"不支持的过滤操作符: {item.get('operator')!r}。"
                    f"合法值：{', '.join(sorted(ALLOWED_FILTER_OPERATORS))}"
                )
            cubes.add(cube)
        if len(cubes) > 1:
            return None, f"一次查询只能用一个 Cube 的成员，当前跨了: {sorted(cubes)}"
        return cubes.pop(), None

    def _validate_order(self, catalog: Dict[str, Any], order: Any, measures: Any = None) -> Optional[str]:
        if order in (None, {}):
            return None
        if not isinstance(order, dict):
            return f"order 须为 {{'Cube.成员': 'asc'|'desc'}} 形式的对象"
        cubes = {member.split(".", 1)[0] for member in measures or [] if isinstance(member, str) and "." in member}
        for member, direction in order.items():
            _, err = self._allowed_cube(catalog, member, _PART_KEYS[2])
            if err:
                return f"排序成员不可用：{err}"
            if direction not in ("asc", "desc"):
                return f"排序方向只支持 asc 或 desc，收到 {direction!r}"
            if isinstance(member, str) and "." in member:
                cubes.add(member.split(".", 1)[0])
        if len(cubes) > 1:
            return f"排序成员须与本次查询同属一个 Cube，当前跨了: {sorted(cubes)}"
        return None

    async def execute(self, context=None, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        # 纯 describe_cube 分支（未带 measures）在父类里不校验查询参数；其余分支先补上
        # 父类未覆盖的 order 校验。describe_cube 与 measures 同时传入时父类按查询执行，
        # 所以同样要校验。
        if not kwargs.get("describe_cube") or kwargs.get("measures"):
            err = self._validate_order(
                load_catalog(CATALOG_PATH), kwargs.get("order"), kwargs.get("measures")
            )
            if err:
                return self._failure(f"参数校验失败: {err}")
        return await super().execute(context, *args, **kwargs)

    def _project_rows(self, cube: str, results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """只放行允许名单内的列；名单外的列一旦出现即剔除并高声告警。"""
        allowed = ALLOWED_MEMBERS.get(cube) or {}
        keys = {f"{cube}.{name}" for part in allowed.values() for name in part}
        dropped = sorted({key for row in results for key in row} - keys)
        if dropped:
            logger.warning(
                "assistant_metrics_projection_dropped", cube=cube, columns=dropped
            )
            results = [{key: value for key, value in row.items() if key in keys} for row in results]
        return results

    # ------------------------------------------------------------ 目录
    @staticmethod
    def _visible_catalog(catalog: Dict[str, Any]) -> Dict[str, Any]:
        """目录与查询共用同一份名单：列出来的成员恰好是查得到的成员。"""
        cubes = {}
        for cube, allowed in ALLOWED_MEMBERS.items():
            entry = cube_entry(catalog, cube)
            if not entry:
                continue
            cubes[cube] = {
                **entry,
                "measures": {k: v for k, v in entry["measures"].items() if k in allowed["measures"]},
                "dimensions": {k: v for k, v in entry["dimensions"].items() if k in allowed["dimensions"]},
            }
        return {**catalog, "cubes": cubes}

    async def _describe(self, context, describe_cube: str) -> Dict[str, Any]:
        started = time.monotonic()
        status, error = "ok", None
        visible = self._visible_catalog(load_catalog(CATALOG_PATH))
        try:
            if describe_cube.lower() in CUBE_INDEX_KEYWORDS:
                items = _cube_index(visible)
                return {
                    "status": "success",
                    "success": True,
                    "mode": "cube_index",
                    "total": len(items),
                    "cubes": items,
                    "summary": (
                        f"共 {len(items)} 个可查 Cube（只列助手可查的聚合成员）；"
                        "用 describe_cube='<Cube名>' 取该 Cube 的可查 measures/dimensions 与业务口径。"
                    ),
                }
            if describe_cube not in visible["cubes"]:
                status = "error"
                error = f"unknown cube: {describe_cube}"
                return self._failure(_unknown_cube_summary(visible, describe_cube), cube=describe_cube)
            entry = cube_entry(visible, describe_cube) or {}
            payload = {
                "status": "success",
                "success": True,
                "cube": describe_cube,
                "semantic_context": build_semantic_context(
                    visible.get("version", 0), entry,
                    metric_definitions=entry.get("measures", {}),
                    quality_status="unknown",
                ),
                "time_dimensions": [f"{describe_cube}.{name}" for name in TIME_DIMENSIONS[describe_cube]],
                "value_dictionary": VALUE_DICTIONARIES.get(describe_cube),
                "summary": (
                    f"{describe_cube} 可查成员与口径目录（registry v{visible.get('version', 0)}），"
                    "率类指标返回百分数 0-100；人员、金额与单据明细类成员未开放"
                ),
            }
            contract_errors = validate_result(CONTRACT, "metric_definition", payload)
            if contract_errors:
                logger.warning("assistant_metric_definition_contract_violation", errors=contract_errors)
            return payload
        finally:
            await self._audit(context, describe_cube, {"describe_cube": describe_cube}, 0,
                              status, error, False, int((time.monotonic() - started) * 1000))
