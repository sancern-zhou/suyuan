"""按固定四章模板，用证据包事实组装江西省声环境质量报告 QMD。

Agent 只提供文字分析，表格、数值与图表全部由本模块从 evidence 事实中程序化生成，
校验失败会抛出异常要求重写，从而杜绝编造数值与结构漂移。
"""

from __future__ import annotations

import json
import re
from datetime import date
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from app.utils.path_config import resolve_agent_path

from .constants import FUNCTION_AREA_ORDER, SCHEMA_MONTHLY, SCHEMA_WEEKLY

TITLES = {"weekly": "江西省声环境质量周报", "monthly": "江西省声环境质量月报"}
SCHEMAS = {"weekly": SCHEMA_WEEKLY, "monthly": SCHEMA_MONTHLY}
HEADINGS = (
    "一、声环境质量概况",
    "二、重点问题分析",
    "三、趋势分析",
    "四、声源结构分析",
)
HEADERS = (
    ("指标", "昼间", "夜间", "综合"),
    ("城市", "昼间达标率", "夜间达标率", "昼间 Ld", "夜间 Ln", "有效天数"),
    ("功能区类别", "昼间达标率", "夜间达标率", "昼间限值", "夜间限值"),
    ("站点", "城市", "功能区类别", "昼间超标次数", "夜间超标次数", "最大昼间超标", "最大夜间超标"),
    ("日期", "站点", "功能区类别", "昼间 Ld / 限值", "夜间 Ln / 限值", "超标幅度"),
    ("统计周期", "昼间达标率", "夜间达标率", "综合达标率", "昼间 Ld", "夜间 Ln"),
    ("声源类型", "事件次数", "本期占比", "上期占比", "占比变化"),
)
RISK_COLORS = {
    "高": ("risk-high", "#FFC7CE"),
    "中": ("risk-medium", "#FCE4D6"),
    "低": ("risk-low", "#FFEB9C"),
}
LEGEND = "达标率为审核数据口径；标注“—”表示平台未返回该类数据，不代表 100% 达标。"
CSS = """<style>
.jiangxi-noise-report table { width: 100%; border-collapse: collapse; }
.jiangxi-noise-report th { background: #1F5C99; color: #FFFFFF; text-align: center; }
.jiangxi-noise-report th, .jiangxi-noise-report td { border: 1px solid #D9E2F3; padding: 6px 8px; vertical-align: middle; }
.risk-high { background: #FFC7CE; color: #9C0006; font-weight: 700; }
.risk-medium { background: #FCE4D6; color: #974706; font-weight: 700; }
.risk-low { background: #FFEB9C; color: #9C6500; font-weight: 700; }
</style>"""


def _text(value: Any, fallback: str = "—") -> str:
    if value is None:
        return fallback
    text = str(value).strip()
    return text or fallback


def _num(value: Any, unit: str = "") -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    return f"{number:g}{unit}"


def _pct(value: Any) -> str:
    return _num(value, "%")


def _cell(value: Any, risk: str | None = None) -> str:
    style = "border:1px solid #D9E2F3;padding:6px 8px;vertical-align:middle"
    cls = ""
    if risk in RISK_COLORS:
        cls, bg = RISK_COLORS[risk]
        style += f";background:{bg};font-weight:700"
    attr = f' class="{cls}"' if cls else ""
    body = escape(_text(value)).replace("\n", "<br/>")
    return f'<td{attr} style="{style}">{body}</td>'


def _table(headers: tuple[str, ...], rows: list[list[str]]) -> str:
    head = "".join(
        f'<th style="background:#1F5C99;color:#FFFFFF;text-align:center;'
        f'border:1px solid #D9E2F3;padding:6px 8px">{escape(label)}</th>'
        for label in headers
    )
    body = "".join("<tr>" + "".join(row) + "</tr>" for row in rows)
    return ('<div class="jiangxi-noise-report"><table><thead><tr>' + head
            + "</tr></thead><tbody>" + body + "</tbody></table></div>")


def _short(value: Any, limit: int) -> str:
    result = _text(value, "")
    if not result or len(result) > limit or "\n" in result:
        raise ValueError(f"Agent 分析须为 1—{limit} 字单行短句")
    return result


def validate_agent_text(agent_text: dict[str, Any]) -> None:
    _short(agent_text.get("conclusion"), 80)
    chapters = agent_text.get("chapters")
    if not isinstance(chapters, dict) or tuple(chapters) != HEADINGS:
        raise ValueError("Agent 章节必须严格覆盖固定四章，且键名与模板一致")
    for heading in HEADINGS:
        paragraphs = chapters[heading]
        if not isinstance(paragraphs, list) or not 1 <= len(paragraphs) <= 4:
            raise ValueError(f"{heading} 须为 1—4 段文字")
        for paragraph in paragraphs:
            _short(paragraph, 300)


def _period_title(kind: str, facts: dict[str, Any]) -> str:
    period = facts["period"]
    start = date.fromisoformat(period["start"])
    if kind == "monthly":
        return f"{TITLES[kind]}（{start.year}年{start.month}月）"
    end = date.fromisoformat(period["end"])
    iso = start.isocalendar()
    return (f"{TITLES[kind]}（{iso.year}年第{iso.week}周，"
            f"{start:%m月%d日}—{end:%m月%d日}）")


def _summary_rows(facts: dict[str, Any]) -> list[list[str]]:
    summary, previous = facts["summary"], facts["previous"]
    return [
        [_cell("达标率"), _cell(_pct(summary["day_rate"])), _cell(_pct(summary["night_rate"])),
         _cell(_pct(summary["overall_rate"]))],
        [_cell("达标站点/统计站点"), _cell(f"{summary['day_count']}/{summary['day_total']}"),
         _cell(f"{summary['night_count']}/{summary['night_total']}"), _cell("—")],
        [_cell("平均等效声级"), _cell(_num(summary["ld"], " dB(A)")),
         _cell(_num(summary["ln"], " dB(A)")), _cell(_num(summary["ldn"], " dB(A)"))],
        [_cell("上期达标率"), _cell(_pct(previous["day_rate"])), _cell(_pct(previous["night_rate"])),
         _cell(_pct(previous["overall_rate"]))],
    ]


def _city_rows(facts: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in facts["city_ranking"]:
        rows.append([
            _cell(item["city_name"]),
            _cell(_pct(item["day_rate"])),
            _cell(_pct(item["night_rate"])),
            _cell(_num(item["ld"], " dB")),
            _cell(_num(item["ln"], " dB")),
            _cell(item["valid_day_count"] if item["has_data"] else "缺测"),
        ])
    return rows


def _area_rows(facts: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in facts["function_areas"]:
        if item["name"] not in FUNCTION_AREA_ORDER:
            continue
        rows.append([
            _cell(item["name"]),
            _cell(_pct(item["day_rate"])),
            _cell(_pct(item["night_rate"])),
            _cell(_num(item["day_limit"], " dB")),
            _cell(_num(item["night_limit"], " dB")),
        ])
    return rows


def _exceedance_rows(facts: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in facts["exceedances"]["summary"][:15]:
        worst = max(item["max_day_over"] or 0.0, item["max_night_over"] or 0.0)
        risk = "高" if worst >= 10 else "中" if worst >= 5 else "低"
        rows.append([
            _cell(item["station_name"] or item["station_code"]),
            _cell(item["city_name"]),
            _cell(item["function_area"]),
            _cell(item["day_exceed_count"]),
            _cell(item["night_exceed_count"], risk),
            _cell(_num(item["max_day_over"], " dB")),
            _cell(_num(item["max_night_over"], " dB")),
        ])
    if not rows:
        rows.append([_cell("本期无超标站点")] + [_cell("—")] * 6)
    return rows


def _detail_rows(facts: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in facts["exceedances"]["details"][:20]:
        over = max(item["day_over_by"] or 0.0, item["night_over_by"] or 0.0)
        risk = "高" if over >= 10 else "中" if over >= 5 else "低"
        notes = []
        if item["day_exceed"]:
            notes.append(f"昼间超标 {_num(item['day_over_by'], ' dB')}")
        if item["night_exceed"]:
            notes.append(f"夜间超标 {_num(item['night_over_by'], ' dB')}")
        rows.append([
            _cell(item["monitor_date"]),
            _cell(item["station_name"] or item["station_code"]),
            _cell(item["function_area"]),
            _cell(f"{_num(item['ld'])} / {_num(item['ld_limit'])}"),
            _cell(f"{_num(item['ln'])} / {_num(item['ln_limit'])}"),
            _cell("；".join(notes) or "—", risk),
        ])
    if not rows:
        rows.append([_cell("本期无超标明细")] + [_cell("—")] * 5)
    return rows


def _trend_rows(facts: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in facts["trend"]:
        rows.append([
            _cell(item["label"]),
            _cell(_pct(item["day_rate"])),
            _cell(_pct(item["night_rate"])),
            _cell(_pct(item["overall_rate"])),
            _cell(_num(item["ld"], " dB")),
            _cell(_num(item["ln"], " dB")),
        ])
    if not rows:
        rows.append([_cell("趋势数据不足")] + [_cell("—")] * 5)
    return rows


def _source_rows(facts: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in facts["source_comparison"]["rows"]:
        change = item["ratio_change"]
        risk = "中" if change is not None and change >= 5 else None
        rows.append([
            _cell(item["name"]),
            _cell(_num(item["count"])),
            _cell(_pct(item["ratio"])),
            _cell(_pct(item["previous_ratio"])),
            _cell(f"{change:+.1f} 个百分点" if change is not None else "—", risk),
        ])
    if not rows:
        rows.append([_cell("声源结构数据缺失")] + [_cell("—")] * 4)
    return rows


def _chart(manifest: dict[str, Any], key: str) -> str | None:
    for item in manifest.get("charts", []):
        if item.get("key") == key and item.get("name"):
            return item["name"]
    return None


def _figure(name: str | None, caption: str) -> list[str]:
    if not name:
        return [f"{caption}：数据不足，未生成图表。", ""]
    return [f"![{caption}](assets/charts/{name})", "", f"{caption}。", ""]


def _data_note(facts: dict[str, Any]) -> str:
    period = facts["period"]
    quality = facts["data_quality"]
    notes = [f"统计周期 {period['start']} 至 {period['end']}，评价口径为审核数据"]
    if facts["report_kind"] == "weekly":
        notes.append("综合达标率按昼间 60%、夜间 40% 加权")
    notes.append("评判依据 GB 3096 功能区限值，昼间 06:00—22:00、夜间 22:00—06:00")
    ratio = quality["missing_ratio"]
    if ratio is not None:
        notes.append(f"统计单元缺测比例 {ratio}%（缺测值 -99 不参与统计）")
    else:
        notes.append("缺测值 -99 不参与统计")
    notes.append(
        f"监测明细覆盖 {quality['detail_day_count']} 天、{quality['detail_station_count']} 个站点")
    notes.append("趋势对比基准期为报告期之前的同口径序列")
    for warning in facts["warnings"]:
        notes.append(warning)
    return "数据来源与口径说明：" + "；".join(notes) + "。"


def build_qmd(kind: str, facts: dict[str, Any], manifest: dict[str, Any],
              agent_text: dict[str, Any]) -> str:
    validate_agent_text(agent_text)
    chapters = agent_text["chapters"]
    lines = [
        "---", "preserve-template-structure: true", "lang: zh-CN",
        "format:", "  html:", "    toc: true", "    toc-depth: 3",
        "    number-sections: false", "  docx:", "    toc: false",
        "    number-sections: false", "---", "", CSS, "",
        f"# {_period_title(kind, facts)}", "",
        _short(agent_text["conclusion"], 80), "",
        f"## {HEADINGS[0]}", "",
    ]
    lines.extend(chapters[HEADINGS[0]])
    lines.extend(["", _table(HEADERS[0], _summary_rows(facts)), "", LEGEND, ""])
    lines.extend(_figure(_chart(manifest, "city_ranking"), "各设区市昼间与夜间达标率对比"))
    lines.extend(_figure(_chart(manifest, "function_area"), "各功能区类别昼间与夜间达标率对比"))
    lines.extend([_table(HEADERS[1], _city_rows(facts)), "",
                  _table(HEADERS[2], _area_rows(facts)), ""])
    lines.extend([f"## {HEADINGS[1]}", ""])
    lines.extend(chapters[HEADINGS[1]])
    lines.extend(["", _table(HEADERS[3], _exceedance_rows(facts)), ""])
    lines.extend(_figure(_chart(manifest, "exceedance_ranking"), "昼间超标站点排序"))
    lines.extend([_table(HEADERS[4], _detail_rows(facts)), "", LEGEND, ""])
    lines.extend([f"## {HEADINGS[2]}", ""])
    lines.extend(chapters[HEADINGS[2]])
    lines.extend(["", _table(HEADERS[5], _trend_rows(facts)), ""])
    lines.extend(_figure(_chart(manifest, "rate_trend"), "昼夜达标率变化趋势"))
    lines.extend(_figure(_chart(manifest, "level_trend"), "昼间与夜间等效声级趋势"))
    lines.extend([f"## {HEADINGS[3]}", ""])
    lines.extend(chapters[HEADINGS[3]])
    lines.extend(["", _table(HEADERS[6], _source_rows(facts)), ""])
    lines.extend(_figure(_chart(manifest, "source_structure"), "噪声声源结构占比"))
    lines.extend(["", _data_note(facts), ""])
    return "\n".join(lines)


class _TableReader(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self.row: list[str] | None = None
        self.cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self.row = []
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = []

    def handle_data(self, data: str) -> None:
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self.cell is not None and self.row is not None:
            self.row.append("".join(self.cell))
            self.cell = None
        elif tag == "tr" and self.row is not None and self.tables:
            self.tables[-1].append(self.row)
            self.row = None


def validate_qmd_structure(qmd: str, *, chart_count: int) -> dict[str, Any]:
    headings = re.findall(r"^## (.+)$", qmd, re.MULTILINE)
    if tuple(headings) != HEADINGS:
        raise ValueError("报告章节与固定四章模板不一致")
    reader = _TableReader()
    reader.feed(qmd)
    if len(reader.tables) != len(HEADERS):
        raise ValueError(f"报告必须包含 {len(HEADERS)} 张固定表格")
    for index, (table, headers) in enumerate(zip(reader.tables, HEADERS, strict=True)):
        if not table or tuple(table[0]) != headers:
            raise ValueError(f"第 {index + 1} 张表表头不符合模板")
    if qmd.count("](assets/charts/") != chart_count:
        raise ValueError("报告插图数量与证据包可用图表不一致")
    if "数据来源与口径说明：" not in qmd:
        raise ValueError("报告缺少数据来源与口径说明")
    return {"headings": len(headings), "tables": len(reader.tables),
            "chart_count": chart_count}


def write_qmd_report_from_evidence(kind: str, manifest_path: str,
                                   agent_text: dict[str, Any], output_path: str,
                                   execution_id: str) -> dict[str, Any]:
    if kind not in SCHEMAS:
        raise ValueError(f"不支持的报告类型：{kind}")
    manifest = json.loads(resolve_agent_path(manifest_path).read_text(encoding="utf-8"))
    if manifest.get("schema_version") != SCHEMAS[kind]:
        raise ValueError("证据包版本与报告类型不匹配")
    facts = json.loads(resolve_agent_path(manifest["facts_path"]).read_text(encoding="utf-8"))
    if facts.get("report_kind") != kind:
        raise ValueError("证据包报告类型与调用参数不一致")
    charts = [item for item in manifest.get("charts", []) if item.get("name")]
    for item in charts:
        if not resolve_agent_path(item["path"]).is_file():
            raise FileNotFoundError(item["path"])
    qmd = build_qmd(kind, facts, manifest, agent_text)
    validation = validate_qmd_structure(qmd, chart_count=len(charts))
    output = Path(output_path).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(qmd, encoding="utf-8")
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", execution_id)
    if not safe_id:
        raise ValueError("execution_id 不能为空")
    return {
        "report_id": f"jiangxi_noise_{kind}_{safe_id}",
        "title": _period_title(kind, facts),
        "source_qmd_path": str(output),
        "source_qmd_name": output.name,
        "assets": [{"path": item["path"], "type": "image", "name": item["name"]}
                   for item in charts],
        "validation": validation,
        "warnings": facts.get("warnings", []),
    }
