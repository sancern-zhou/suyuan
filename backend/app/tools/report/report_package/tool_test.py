import os
from datetime import datetime

from app.tools.report.report_package.tool import (
    MAX_REPORT_ID_LENGTH,
    CreateReportPackageTool,
    _normalize_static_qmd,
    _safe_report_id,
    _strip_tool_call_markup,
)


def test_create_report_package_accepts_qmd_source_path_in_schema():
    schema = CreateReportPackageTool().function_schema["parameters"]
    assert schema["required"] == ["report_id"]
    assert {tuple(choice["required"]) for choice in schema["anyOf"]} == {
        ("qmd_content",), ("source_qmd_path",),
    }


def test_safe_report_id_drops_tool_call_markup_leaked_into_the_argument():
    """模型偶发把工具调用标记写进参数值（2026-12-20 预跑实测）：目录名只保留标记前的第一段。"""
    leaked = (
        'gd_sup_visual_20261213_ea9cfe1b</report_id>\n<｜｜DSML｜｜ parameter name="title" string="true">'
        "广东组分站例行工单图片视觉审核专项报告"
    )

    assert _safe_report_id(leaked) == "gd_sup_visual_20261213_ea9cfe1b"
    assert _safe_report_id("gd_sup_visual_audit_20261213") == "gd_sup_visual_audit_20261213"


def test_safe_report_id_stays_short_enough_for_windows_report_paths(monkeypatch):
    """报告目录以 report_id 命名，Windows 下过长会让渲染路径超出 MAX_PATH（100 字符实测渲染失败）：
    超长 ID 收敛到上限内，同一原始 ID 始终落到同一目录。"""
    monkeypatch.setattr(os, "name", "nt")
    long_id = "gd_sup_station_work_order_visual_audit_exec_" + "x" * 80

    shortened = _safe_report_id(long_id)

    assert len(shortened) == MAX_REPORT_ID_LENGTH
    assert shortened.startswith("gd_sup_station_work_order_visual_audit_exec_")
    assert _safe_report_id(long_id) == shortened
    assert _safe_report_id(long_id[:-1]) != shortened


def test_strip_tool_call_markup_keeps_the_leading_segment():
    assert _strip_tool_call_markup('analysis</report_type>\n<｜｜DSML｜｜ parameter name="design_profile">formal') == "analysis"
    assert _strip_tool_call_markup("常规站视觉审核专项报告") == "常规站视觉审核专项报告"
    assert _strip_tool_call_markup(None) == ""


def test_normalize_static_qmd_removes_r_only_template_markup():
    qmd = """---
title: "Demo"
date: "`r Sys.Date()`"
output:
  html_document:
    toc: true
---

```{r setup, include=FALSE}
knitr::opts_chunk$set(echo = FALSE, warning = FALSE, message = FALSE)
```

## Summary

Body.
"""

    normalized = _normalize_static_qmd(qmd)

    assert "`r Sys.Date()`" not in normalized
    assert "```{r setup" not in normalized
    assert "knitr::opts_chunk" not in normalized
    assert f'date: "{datetime.now().strftime("%Y-%m-%d")}"' in normalized
    assert "## Summary" in normalized


def test_normalize_static_qmd_converts_ascii_quotes_around_chinese_text():
    qmd = '2. **强化扬尘管控**：春季施工高峰期严格落实"六个百分百"要求\n'

    normalized = _normalize_static_qmd(qmd)

    assert '"六个百分百"' not in normalized
    assert "落实“六个百分百”要求" in normalized


def test_normalize_static_qmd_converts_quotes_around_mixed_chinese_numeric_text():
    qmd = 'FPI品牌"厂家备案参数0-4.096V"、SHARP5030"最高加热温度60℃"\n'

    normalized = _normalize_static_qmd(qmd)

    assert '"厂家备案参数0-4.096V"' not in normalized
    assert "FPI品牌“厂家备案参数0-4.096V”" in normalized
    assert "SHARP5030“最高加热温度60℃”" in normalized
