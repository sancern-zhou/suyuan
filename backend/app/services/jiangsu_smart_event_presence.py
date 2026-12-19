"""人员在场与运维工单相对线索时刻的时间对齐。

证据导读首页（模型每轮先读）与提交复核（代码强制）共用这一份事实。这里只做时间对齐、
归类和定类提示，不下「是否合规运维」的结论：结论由模型按研判规则判断，提交工具只在
结论与这份事实矛盾时要求模型显式复核。

判定表（2026-12-18 用户口径，线索时刻前后 3 小时为临近时段；以触发告警为准，成因必须先于异常）：
- 异常发生前 3 小时内有门禁记录：先按「合规运维核查」，不要求计划单；
- 临近时段有进站或抓拍，且当日有计划运维工单：按「合规运维核查」；
- 触发后运维到场并新建了工单：已在处置，按「合规运维核查」；
- 触发前只有安防抓拍、没有门禁记录，当日也没有计划工单：先按「疑似人员进入采样区干扰操作」核验；
- 触发之后才出现的进站或抓拍是到场处置的线索，不作异常成因，也不据此判合规；
- 临近时段内没有进站或抓拍：当日有计划单也不据此判合规（以触发告警为准）。

证据包只带事件窗口的首末线索时刻。多条线索的事件里，「异常发生前」取首条线索前 3 小时与触发
（末条）线索前 3 小时两段；夹在首末线索之间、离两头都超过 3 小时的进站/抓拍既不是成因也不是到场
处置，不下提示。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

# 线索时刻前后这么多分钟内出现的进站/抓拍属于临近时段（放宽到异常发生前 3 小时内）。
NEAR_MINUTES = 180
PLAN_TYPES = frozenset({"计划", "Plan"})
NEGATIVE_RESULTS = frozenset({"不能解释", "无合规记录"})
COMPLIANT_TYPE = "合规运维核查"
INTERFERENCE_TYPE = "疑似人员进入采样区干扰操作"
NOTE_CHECK_NAME = "在场与运维工单"
COMPLIANCE_HINT = "compliance"
INTERFERENCE_HINT = "interference"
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
        """按判定表，这份对齐事实把定类引向哪一类；触发前后 3 小时没有进站或抓拍时不下提示。"""
        if any(item.kind == "door" for item in self.before_trigger):
            return COMPLIANCE_HINT
        if not self.near:
            return None
        if self.plan_orders or self.orders_after_trigger:
            return COMPLIANCE_HINT
        if any(item.kind == "capture" for item in self.before_trigger):
            return INTERFERENCE_HINT
        return None

    def relation(self, at: datetime) -> str:
        """相对线索窗口的位置：单条线索说触发前/后，多条线索区分首条与末条。"""
        if at < self.start:
            return f"{'触发' if self.start == self.end else '首条线索'}前{_span(self.start - at)}"
        if at > self.end:
            return f"{'触发' if self.start == self.end else '末条线索'}后{_span(at - self.end)}"
        if self.start == self.end:
            return "线索时段内"
        # 落在首末线索之间：写明离触发多远，离触发 3 小时以上的进站不解释本次触发。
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
    # 临近时段 = 首条线索前 3 小时 + 末条（触发）线索前后 3 小时。窗口不足 3 小时时两段相连；
    # 更长的窗口只看两头：夹在首末线索之间、离两头都超过 3 小时的进站既不是成因也不是到场处置
    # （证据包只带首末线索时刻，拿不到中间每条线索的时间）。
    near = tuple(item for item in presence
                 if start - margin <= item.at <= start or end - margin <= item.at <= end + margin)
    return OnsiteAlignment(start, end, tuple(presence), tuple(collect_orders(sources)), near)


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
    """导读首页的「在场与工单对齐」段：只写代码对齐出的事实，不下结论。"""
    if alignment is None or not (alignment.presence or alignment.orders):
        return
    yield "## 在场与工单对齐（代码按时间对齐的事实；是否属合规运维按研判规则判断）"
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


def review_problem(alignment: OnsiteAlignment | None, *, event_type: str, compliance: str,
                   note: str | None) -> str | None:
    """结论与对齐事实矛盾时返回要求复核的说明；其余情况返回 None。

    这里不替模型下结论：按判定表该先核验哪一类而结论绕开了它时，要么改判，要么显式写下理由。
    """
    if alignment is None or (note or "").strip():
        return None
    hint = alignment.hint
    if hint == COMPLIANCE_HINT:
        if event_type == COMPLIANT_TYPE or compliance not in NEGATIVE_RESULTS:
            return None
        return (
            f"证据包「在场与工单对齐」显示：{review_summary(alignment)}。"
            "按研判规则，异常发生前 3 小时内有门禁记录，或临近时段有进站/抓拍且当日有计划运维工单，"
            "或触发后运维到场并新建了工单时，先按「合规运维核查」核验：计划巡检/维护工单是作业前的合规依据，"
            "触发后到场并新建工单说明已在处置；工单处理中、待分配或未填执行内容都不是否定理由。"
            "请据此改判事件类型或合规解释；在场与工单确实不能解释本次触发时，"
            f"填写 onsite_om_note 写明理由后重新提交，该说明会记入核验记录「{NOTE_CHECK_NAME}」。"
        )
    if hint == INTERFERENCE_HINT:
        if event_type == INTERFERENCE_TYPE:
            return None
        return (
            f"证据包「在场与工单对齐」显示：{review_summary(alignment)}。"
            "异常发生前只有安防抓拍、没有门禁记录，当日也没有计划运维工单："
            "按研判规则先按「疑似人员进入采样区干扰操作」核验，读取线索时刻前后最近的抓拍画面，"
            "确认是否运维人员及有无作业。核实后确属其他情形时，"
            f"填写 onsite_om_note 写明依据后重新提交，该说明会记入核验记录「{NOTE_CHECK_NAME}」。"
        )
    return None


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
