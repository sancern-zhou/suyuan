"""人员在场与运维工单相对线索时刻的时间对齐。

证据导读首页（模型每轮先读）与提交复核（代码强制）共用这一份事实。这里只做时间对齐、
归类和定类提示，不下「是否合规运维」的结论：结论由模型按研判规则判断，提交工具只在
结论与这份事实矛盾时要求模型显式复核。

判定表（2026-12-20 用户口径：线索前后 6 小时为临近时段；计划工单/故障单非必须，工单常为事后补录）：
- 临近时段内有门禁记录或安防抓拍在场记录：先按「合规运维核查」核验，不要求计划单、故障单或作业记录；
- 触发后运维到场（门禁/抓拍）属于到场处置，同样按「合规运维核查」、不另派单，不要求工单已建；
- 只有安防抓拍、没有门禁：先读抓拍画面确认身份与作业；能确认为运维到场或无法排除运维的先按合规运维核查，
  有明确进入采样区干扰操作的画面/行为证据时才按「疑似人员进入采样区干扰操作」，不得因无工单判人为干扰；
- 触发之后才出现的进站或抓拍不作异常起点或成因；
- 离首条/末条线索超过 6 小时的进站/抓拍不解释本次触发，当日有计划单也不据此判合规；
- 临近时段内没有进站或抓拍：当日有计划单也不单独据此判合规（以触发告警为准）。

证据包只带事件窗口的首末线索时刻。多条线索的事件里，临近时段取首条线索前 6 小时与触发
（末条）线索前后 6 小时两段；夹在首末线索之间、离两头都超过 6 小时的进站/抓拍既不是成因
也不是到场处置，不下提示。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

# 线索时刻前后这么多分钟内出现的进站/抓拍属于临近时段（2026-12-20 由 3 小时放宽到 6 小时）。
NEAR_MINUTES = 360
PLAN_TYPES = frozenset({"计划", "Plan"})
POSITIVE_RESULTS = frozenset({"完全解释", "部分解释"})
NEGATIVE_RESULTS = frozenset({"不能解释", "无合规记录"})
COMPLIANT_TYPE = "合规运维核查"
INTERFERENCE_TYPE = "疑似人员进入采样区干扰操作"
NOTE_CHECK_NAME = "在场与运维工单"
COMPLIANCE_HINT = "compliance"
# 落盘证据包把来源明细外置到 sources/<来源名>.json，index.json 里只留元数据。
_EXTERNAL_SOURCES = ("door", "video", "compliance")

_CHINA_TZ = timezone(timedelta(hours=8))
_FRACTION = re.compile(r"(.*:\d\d:\d\d)(\.\d+)$")


def window_text(minutes: int = NEAR_MINUTES) -> str:
    hours, rest = divmod(minutes, 60)
    if hours and rest:
        return f"{hours}小时{rest}分"
    return f"{hours}小时" if hours else f"{rest}分钟"


def parse_time(value) -> datetime | None:
    """来源里的时间统一成不带时区的本地时间；带时区的换算到北京时间。"""
    text = str(value or "").strip()
    if not text:
        return None
    match = _FRACTION.match(text)
    if match:
        # 秒的小数位不足 6 位时 fromisoformat 不认，补齐。
        text = match.group(1) + "." + match.group(2)[1:].ljust(6, "0")
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(_CHINA_TZ).replace(tzinfo=None)
    return parsed


def _rows(source) -> list[dict]:
    data = source.get("data") if isinstance(source, dict) else None
    if isinstance(data, dict):
        data = data.get("list")
    return [row for row in (data if isinstance(data, list) else []) if isinstance(row, dict)]


def door_label(row) -> str:
    raw = str(row.get("eventName") or row.get("eventType") or "").strip()
    low = raw.lower()
    if "successcard" in low:
        return "刷卡"
    if "button" in low:
        return "按钮开门"
    return raw or "门禁事件"


@dataclass(frozen=True)
class Presence:
    at: datetime
    kind: str  # door=门禁，capture=抓拍
    who: str
    label: str
    has_image: bool = False

    def __str__(self) -> str:
        if self.kind == "capture":
            return f"抓拍{'（有图）' if self.has_image else ''}"
        return f"{self.who} {self.label}".strip()


@dataclass(frozen=True)
class Order:
    code: str
    kind: str
    create_type: str
    created_at: datetime | None
    status: str
    title: str
    content: str
    device: str
    unit: str

    @property
    def planned(self) -> bool:
        return self.create_type in PLAN_TYPES

    def __str__(self) -> str:
        detail = [self.create_type or "—", *(part for part in self.status.split("/") if part)]
        if self.unit:
            detail.append(self.unit)
        return f"{self.kind or '工单'}（{'｜'.join(detail)}）"


@dataclass(frozen=True)
class OnsiteAlignment:
    start: datetime  # 最早线索
    end: datetime  # 最新线索，即触发线索
    presence: tuple[Presence, ...]  # 当日全部，时间升序
    orders: tuple[Order, ...]
    near: tuple[Presence, ...]  # 首条线索前与触发线索前后 NEAR_MINUTES 内
    source_rows: dict  # 本轮原始记录，用于验证反证引用

    @property
    def doors_near(self) -> tuple[Presence, ...]:
        return tuple(item for item in self.near if item.kind == "door")

    @property
    def captures_near(self) -> tuple[Presence, ...]:
        return tuple(item for item in self.near if item.kind == "capture")

    @property
    def plan_orders(self) -> tuple[Order, ...]:
        """当日新建的计划巡检/维护等计划工单。"""
        return tuple(item for item in self.orders if item.planned)

    @property
    def orders_after_trigger(self) -> tuple[Order, ...]:
        """触发线索之后新建的工单：运维接报警后到场处置的痕迹。"""
        return tuple(item for item in self.orders
                     if item.created_at is not None and item.created_at > self.end)

    @property
    def before_trigger(self) -> tuple[Presence, ...]:
        """临近时段内不晚于触发的在场记录：以触发告警为准，先于线索的到场才可能是成因。"""
        return tuple(item for item in self.near if item.at <= self.end)

    @property
    def covers_window(self) -> bool:
        """临近时段内的在场记录从不晚于首条线索延伸到不早于末条线索。"""
        return (bool(self.near) and any(item.at <= self.start for item in self.near)
                and any(item.at >= self.end for item in self.near))

    @property
    def hint(self) -> str | None:
        """临近时段内有在场记录（门禁或抓拍）→ 先按合规运维核查核验；无在场记录不下提示。

        2026-12-20 起不再以计划单/故障单为条件：工单常为事后补录，无工单不能否定在场事实。
        """
        return COMPLIANCE_HINT if self.near else None

    def relation(self, at: datetime) -> str:
        """相对线索窗口的位置：单条线索说触发前/后，多条线索区分首条与末条。"""
        if at < self.start:
            return f"{'触发' if self.start == self.end else '首条线索'}前{_span(self.start - at)}"
        if at > self.end:
            return f"{'触发' if self.start == self.end else '末条线索'}后{_span(at - self.end)}"
        if self.start == self.end:
            return "线索时段内"
        # 落在首末线索之间：写明离触发多远，离触发 6 小时以上的进站不解释本次触发。
        return f"线索时段内，触发前{_span(self.end - at)}"


def _span(delta: timedelta) -> str:
    seconds = int(abs(delta).total_seconds())
    if seconds < 60:
        return f"{seconds}秒"
    minutes, _rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}分钟"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}小时{minutes}分" if minutes else f"{hours}小时"


def collect_presence(sources) -> list[Presence]:
    hits: list[Presence] = []
    for row in _rows(sources.get("door")):
        at = parse_time(row.get("eventTime"))
        if at is not None:
            hits.append(Presence(at, "door", str(row.get("personName") or "").strip() or "无姓名", door_label(row)))
    for row in _rows(sources.get("video")):
        at = parse_time(row.get("captured_at"))
        if at is not None:
            hits.append(Presence(at, "capture", "抓拍", "抓拍", bool(str(row.get("image_path") or "").strip())))
    hits.sort(key=lambda item: item.at)
    return hits


def collect_orders(sources) -> list[Order]:
    orders: list[Order] = []
    for row in _rows(sources.get("compliance")):
        status = "/".join(dict.fromkeys(filter(None, (
            str(row.get("orderStatusStr") or "").strip(), str(row.get("currentPointName") or "").strip()))))
        orders.append(Order(
            code=str(row.get("workingOrderCode") or "").strip(),
            kind=f"{row.get('ruleTypeName') or ''}{row.get('orderTypeStr') or ''}".strip(),
            create_type=str(row.get("orderCreateTypeStr") or row.get("orderCreateType") or "").strip(),
            created_at=parse_time(row.get("createTime")),
            status=status,
            title=str(row.get("orderTitle") or "").strip(),
            content=str(row.get("orderContent") or "").strip(),
            device=str(row.get("deviceInfo") or "").strip(),
            unit=str(row.get("operationUnitName") or "").strip(),
        ))
    orders.sort(key=lambda item: (item.created_at is None, item.created_at or datetime.min))
    return orders


def align(sources, package) -> OnsiteAlignment | None:
    """事件窗口取最早与最晚线索（缺结束时与开始相同）；没有线索时刻就无法对齐。"""
    sources = sources if isinstance(sources, dict) else {}
    window = package.get("time_windows") if isinstance(package, dict) else None
    event = window.get("event") if isinstance(window, dict) else None
    start = parse_time(event.get("start")) if isinstance(event, dict) else None
    if start is None:
        return None
    end = parse_time(event.get("end")) or start
    if end < start:
        end = start
    presence = collect_presence(sources)
    margin = timedelta(minutes=NEAR_MINUTES)
    # 临近时段 = 首条线索前 6 小时 + 末条（触发）线索前后 6 小时。窗口不足 6 小时时两段相连；
    # 更长的窗口只看两头：夹在首末线索之间、离两头都超过 6 小时的进站既不是成因也不是到场处置
    # （证据包只带首末线索时刻，拿不到中间每条线索的时间）。
    near = tuple(item for item in presence
                 if start - margin <= item.at <= start or end - margin <= item.at <= end + margin)
    return OnsiteAlignment(start, end, tuple(presence), tuple(collect_orders(sources)), near, sources)


def _order_line(order: Order, alignment: OnsiteAlignment) -> str:
    when = f"{order.created_at:%H:%M:%S} " if order.created_at else ""
    created = f"{alignment.relation(order.created_at)}创建" if order.created_at else "创建时间未知"
    text = "｜".join(part for part in (order.title or order.content, order.device) if part)
    return f"{when}{order} {created}" + (f"，{text}" if text else "")


def _count_text(items, alignment: OnsiteAlignment) -> str:
    """临近时段内的分布：单条线索说触发前后各几条；多条线索分首条线索前、触发前、触发后。"""
    after = [item for item in items if item.at > alignment.end]
    if alignment.start == alignment.end:
        before = len(items) - len(after)
        if not after:
            return f"触发前{before}"
        return f"触发后{len(after)}" if not before else f"触发前{before}、后{len(after)}"
    first = [item for item in items if item.at <= alignment.start]
    before = len(items) - len(after) - len(first)
    bits = []
    if first:
        bits.append(f"首条线索前{len(first)}")
    if before:
        bits.append(f"触发前{before}")
    if after:
        bits.append(f"触发后{len(after)}")
    return "、".join(bits)


def _side_text(items, alignment: OnsiteAlignment) -> str:
    """一类记录在临近时段的分布：各几条，离线索最近的是哪条。"""
    before = [item for item in items if item.at <= alignment.end]
    after = [item for item in items if item.at > alignment.end]
    bits = [_count_text(items, alignment)]
    if before:
        bits.append(f"触发前最近 {before[-1].at:%H:%M:%S} {before[-1]}，{alignment.relation(before[-1].at)}")
    if after:
        bits.append(f"触发后最近 {after[0].at:%H:%M:%S} {after[0]}，{alignment.relation(after[0].at)}")
    # 多条线索且首条线索前也有记录时，「触发前最近」说的是靠触发的那条，首条线索前的另点一条。
    first = [item for item in before if item.at <= alignment.start]
    if alignment.start != alignment.end and first and before[-1].at > alignment.start:
        bits.append(f"首条线索前最近 {first[-1].at:%H:%M:%S} {first[-1]}，{alignment.relation(first[-1].at)}")
    return "；".join(bits)


def _near_line(alignment: OnsiteAlignment) -> str:
    near = alignment.near
    if not near:
        text = f"线索前后{window_text()}内无进站/抓拍记录"
        if not alignment.presence:
            return text
        closest = min(alignment.presence, key=lambda item: min(
            abs((item.at - alignment.start).total_seconds()), abs((item.at - alignment.end).total_seconds())))
        return f"{text}（当日最近 {closest.at:%H:%M:%S} {closest}，{alignment.relation(closest.at)}）"
    doors, captures = alignment.doors_near, alignment.captures_near
    parts = []
    if doors:
        parts.append(f"门禁{len(doors)}条（{_side_text(doors, alignment)}）")
    if captures:
        parts.append(f"抓拍{len(captures)}条（{_side_text(captures, alignment)}）")
    if not doors:
        parts.append("无门禁记录")
    if not captures:
        parts.append("无抓拍")
    if alignment.covers_window:
        parts.append("在场记录跨越线索时刻")
    return f"线索前后{window_text()}内：" + "；".join(parts)


def alignment_lines(alignment: OnsiteAlignment | None, mark_text: str = "") -> Iterator[str]:
    """导读首页的「在场与工单对齐」段：只写代码对齐出的事实和规则提示，不下最终结论。"""
    if alignment is None or not (alignment.presence or alignment.orders):
        return
    yield "## 在场与工单对齐（代码按线索时刻对齐的事实；规则提示见下）"
    yield f"触发线索时刻 {alignment.end:%H:%M:%S}" + (f"；异常标记：{mark_text}" if mark_text else "")
    doors = [item for item in alignment.presence if item.kind == "door"]
    captures = [item for item in alignment.presence if item.kind == "capture"]
    if alignment.presence:
        first, last = alignment.presence[0], alignment.presence[-1]
        counts = "、".join(part for part in (
            f"门禁{len(doors)}条" if doors else "", f"抓拍{len(captures)}条" if captures else "") if part)
        span = (f"{first.at:%m-%d %H:%M}—{last.at:%m-%d %H:%M}" if first.at.date() != last.at.date()
                else f"{first.at:%H:%M:%S}—{last.at:%H:%M:%S}")
        yield f"人员在场：{counts}，{span}"
        for item in doors[-3:]:
            yield f"门禁 {item.at:%H:%M:%S} {item.who} {item.label}（{alignment.relation(item.at)}）"
        yield _near_line(alignment)
        if alignment.hint == COMPLIANCE_HINT:
            if alignment.doors_near:
                yield "规则提示：临近时段内有门禁记录，先按「合规运维核查」核验；计划工单、故障单非必须（工单常事后补录）。"
            else:
                yield "规则提示：临近时段内有抓拍，先读抓拍画面按「合规运维核查」核验（计划工单非必须）；有明确采样区干扰证据的除外。"
    else:
        yield "人员在场：当日无门禁与抓拍记录"
    if alignment.orders:
        rest = f"；另有{len(alignment.orders) - 3}条" if len(alignment.orders) > 3 else ""
        yield (f"当日同站工单{len(alignment.orders)}条："
               + "；".join(_order_line(item, alignment) for item in alignment.orders[:3]) + rest)


def review_summary(alignment: OnsiteAlignment) -> str:
    """提交复核时回给模型的事实摘要，与导读首页同源。"""
    lines = [f"触发线索时刻 {alignment.end:%m-%d %H:%M:%S}", _near_line(alignment)]
    if alignment.orders:
        lines.append("当日同站工单：" + "；".join(_order_line(item, alignment) for item in alignment.orders[:3]))
    else:
        lines.append("当日无同站工单")
    return "；".join(lines)


def _source_rows(sources, name: str) -> list[dict]:
    return _rows(sources.get(name)) if isinstance(sources, dict) else []


def _evidence_matches(alignment: OnsiteAlignment, evidence) -> bool:
    """引用必须精确指向当前包中的在场/工单记录，且时段落在该记录时间内。"""
    source = str(evidence.source)
    record_id = str(evidence.record_id).strip()
    if source not in {"door", "video", "compliance"} or not record_id:
        return False
    source_rows = _source_rows(alignment.source_rows, source)
    id_keys = {"door": ("eventId", "record_id"), "video": ("alarm_id", "eventId"),
               "compliance": ("workingOrderCode", "eventId")}[source]
    matches = [row for row in source_rows
               if any(str(row.get(key) or "").strip() == record_id for key in id_keys)]
    if len(matches) != 1:
        return False
    row = matches[0]
    stamp = parse_time(row.get({"door": "eventTime", "video": "captured_at", "compliance": "createTime"}[source]))
    start, end = parse_time(evidence.start), parse_time(evidence.end)
    if stamp is None or start is None or end is None or end < start:
        return False
    if start != stamp or end != stamp:
        return False
    if source in {"door", "video"} and not any(item.at == stamp for item in alignment.near):
        return False
    return True


def validate_rebuttal(alignment: OnsiteAlignment, rebuttal) -> bool:
    if not str(getattr(rebuttal, "direction", "") or "").strip():
        return False
    if not _evidence_matches(alignment, rebuttal):
        return False
    start, end = parse_time(rebuttal.start), parse_time(rebuttal.end)
    return bool(start and end and start <= end)


def review_problem(alignment: OnsiteAlignment | None, *, event_type: str, compliance: str,
                   rebuttals: list | None = None, note: str | None = None) -> str | None:
    """现场反证必须结构化并由调用方验证引用；空说明文本不作为反证。"""
    if alignment is None or alignment.hint != COMPLIANCE_HINT:
        return None
    if event_type == COMPLIANT_TYPE and compliance in POSITIVE_RESULTS:
        return None
    if event_type == COMPLIANT_TYPE and compliance in NEGATIVE_RESULTS and rebuttals:
        return (
            f"证据包「在场与工单对齐」显示：{review_summary(alignment)}。"
            "已选择「合规运维核查」，但合规解释与类型冲突；"
            "请按证据能解释的程度填写「完全解释」或「部分解释」，避免把人员身份反证误作告警成因反证。"
        )
    if rebuttals:
        return None
    if event_type == COMPLIANT_TYPE and compliance in NEGATIVE_RESULTS:
        return (
            f"证据包「在场与工单对齐」显示：{review_summary(alignment)}。"
            "临近时段内已有在场记录，按研判规则应先按「合规运维核查」定类；合规解释按在场记录能解释触发告警的程度填"
            "「完全解释」或「部分解释」（仅有门禁/抓拍、没有作业内容记录时至少填「部分解释」），"
            "不得因没有计划单、故障单或作业内容填「不能解释」或「无合规记录」。如有独立反证，请按 rebuttals 结构提交。"
        )
    return (
        f"证据包「在场与工单对齐」显示：{review_summary(alignment)}。"
        "按研判规则，线索前后 6 小时内有门禁记录或安防抓拍在场记录时，先按「合规运维核查」定类；"
        "如原因或证据仍待定，可选择「数据异常待研判」、填写 evidence_insufficient_reason 并提交人工补证，等级按原规则推导。"
        "如确有当轮反证，请在 rebuttals 中提供结构化证据引用；onsite_om_note 保留为说明并记入核验记录。"
    )


def load_alignment(package_path: str | Path) -> OnsiteAlignment | None:
    """从落盘证据包读取对齐事实；路径无效或文件损坏时抛错，由调用方决定如何记录。"""
    from app.utils.path_config import resolve_agent_path

    path = resolve_agent_path(package_path)
    package = json.loads(path.read_text(encoding="utf-8"))
    sources = dict(package.get("sources") or {}) if isinstance(package, dict) else {}
    for name in _EXTERNAL_SOURCES:
        source = sources.get(name)
        if isinstance(source, dict) and "data" not in source:
            external = path.parent / "sources" / f"{name}.json"
            if external.is_file():
                payload = json.loads(external.read_text(encoding="utf-8"))
                if isinstance(payload, dict) and "data" in payload:
                    sources[name] = {**source, "data": payload["data"]}
    return align(sources, package)
