import json
from pathlib import Path

import pytest

import app.services.report_preview_refresh as report_preview_refresh
import app.tools.report.report_package.tool as report_package_tool
from app.services.quarto_report_renderer import QuartoReportRenderer

def test_get_qmd_path_falls_back_to_report_package_qmd(tmp_path):
    report_root = tmp_path / "reports"
    report_dir = report_root / "air_report"
    report_dir.mkdir(parents=True)
    package_qmd = report_dir / "report.qmd"
    package_qmd.write_text("# Package report\n", encoding="utf-8")

    renderer = QuartoReportRenderer(report_root=report_root)

    assert renderer.get_qmd_path("air_report") == package_qmd.resolve()

def test_refresh_report_preview_ignores_source_qmd_when_it_is_report_qmd(tmp_path, monkeypatch):
    report_root = tmp_path / "reports"
    report_dir = report_root / "air_report"
    charts_dir = report_dir / "assets" / "charts"
    charts_dir.mkdir(parents=True)
    package_qmd = report_dir / "report.qmd"
    package_qmd.write_text("# Package report\n\n![](assets/charts/a.png)\n", encoding="utf-8")
    (charts_dir / "a.png").write_bytes(b"png")
    (report_dir / "meta.json").write_text(
        json.dumps(
            {
                "files": {
                    "qmd": str(package_qmd),
                    "source_qmd": str(package_qmd),
                },
                "version": 1,
            }
        ),
        encoding="utf-8",
    )

    renderer = QuartoReportRenderer(report_root=report_root)

    def fake_run_quarto(cwd: Path, args: list[str]) -> None:
        (report_dir / "report.html").write_text("<h1>Package</h1>", encoding="utf-8")

    renderer._run_quarto = fake_run_quarto
    monkeypatch.setattr(report_preview_refresh, "quarto_report_renderer", renderer)

    result = report_preview_refresh.refresh_report_preview_for_qmd_path(package_qmd)

    assert result["report_preview_refresh"]["success"] is True
    meta = json.loads((report_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["files"]["qmd"] == str(package_qmd)
    assert "source_qmd" not in meta["files"]

@pytest.mark.asyncio
async def test_create_report_package_omits_source_qmd_when_it_is_report_qmd(tmp_path, monkeypatch):
    report_root = tmp_path / "reports"
    report_dir = report_root / "air_report"
    report_dir.mkdir(parents=True)
    package_qmd = report_dir / "report.qmd"
    package_qmd.write_text("# Existing package report\n", encoding="utf-8")

    renderer = QuartoReportRenderer(report_root=report_root)
    monkeypatch.setattr(report_package_tool, "quarto_report_renderer", renderer)
    monkeypatch.setattr(report_preview_refresh, "quarto_report_renderer", renderer)

    result = await report_package_tool.CreateReportPackageTool().execute(
        report_id="air_report",
        qmd_content="# Updated package report\n",
        source_qmd_path=str(package_qmd),
        render_html=False,
    )

    assert result["success"] is True
    meta = json.loads((report_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta["files"]["qmd"] == str(package_qmd)
    assert "source_qmd" not in meta["files"]


@pytest.mark.asyncio
async def test_create_report_package_rejects_r_chunks_before_writing_qmd(tmp_path, monkeypatch):
    report_root = tmp_path / "reports"
    renderer = QuartoReportRenderer(report_root=report_root)
    monkeypatch.setattr(report_package_tool, "quarto_report_renderer", renderer)

    result = await report_package_tool.CreateReportPackageTool().execute(
        report_id="air_report",
        qmd_content='''---
title: "Report"
---

```{r chart, echo=FALSE}
knitr::include_graphics("assets/charts/chart.png")
```
''',
        render_html=False,
    )

    assert result["success"] is False
    assert "unsupported R/knitr content" in result["data"]["error"]
    assert "R code chunk" in result["data"]["unsupported_r_features"]
    assert "knitr::" in result["data"]["unsupported_r_features"]
    assert not (report_root / "air_report" / "report.qmd").exists()


@pytest.mark.asyncio
async def test_create_report_package_rejects_r_in_source_qmd_path(tmp_path, monkeypatch):
    report_root = tmp_path / "reports"
    source_dir = tmp_path / "source"
    source_qmd = source_dir / "original.qmd"
    source_dir.mkdir(parents=True)
    source_qmd.write_text("Report date: `r Sys.Date()`\n", encoding="utf-8")

    renderer = QuartoReportRenderer(report_root=report_root)
    monkeypatch.setattr(report_package_tool, "quarto_report_renderer", renderer)

    result = await report_package_tool.CreateReportPackageTool().execute(
        report_id="air_report",
        qmd_content="# Snapshot report\n",
        source_qmd_path=str(source_qmd),
        render_html=False,
    )

    assert result["success"] is False
    assert "unsupported R/knitr content" in result["data"]["error"]
    assert result["data"]["unsupported_r_features"] == ["inline R expression"]
    assert not (report_root / "air_report" / "report.qmd").exists()


