"""read_xlsx 工具：sheet 清单/预览/截断提示与错误反馈。"""

import pytest
from openpyxl import Workbook

from app.tools.office.read_xlsx_tool import ReadXlsxTool


@pytest.fixture
def workbook_file(tmp_path):
    workbook = Workbook()
    first = workbook.active
    first.title = "汇总"
    first.append(["城市", "AQI"])
    for index in range(1, 31):
        first.append([f"城市{index}", index])
    second = workbook.create_sheet("明细")
    second.append(["站点", "数值"])
    second.append(["站点A", 42])
    file_path = tmp_path / "sample.xlsx"
    workbook.save(file_path)
    return file_path


@pytest.mark.asyncio
async def test_read_xlsx_lists_sheets_and_previews_default_sheet(workbook_file):
    result = await ReadXlsxTool().execute(path=str(workbook_file))

    assert result["success"] is True
    data = result["data"]
    assert [sheet["name"] for sheet in data["sheets"]] == ["汇总", "明细"]
    assert data["active_sheet"] == "汇总"
    assert data["header"] == ["城市", "AQI"]
    assert data["preview_row_count"] == 19  # 默认 20 行预览含表头
    assert data["is_truncated"] is True
    assert "execute_python" in data["continue_hint"]


@pytest.mark.asyncio
async def test_read_xlsx_selects_sheet_by_name(workbook_file):
    result = await ReadXlsxTool().execute(path=str(workbook_file), sheet_name="明细")

    assert result["success"] is True
    assert result["data"]["active_sheet"] == "明细"
    assert result["data"]["header"] == ["站点", "数值"]
    assert result["data"]["is_truncated"] is False


@pytest.mark.asyncio
async def test_read_xlsx_reports_unknown_sheet_with_available_names(workbook_file):
    result = await ReadXlsxTool().execute(path=str(workbook_file), sheet_name="不存在")

    assert result["success"] is False
    assert "汇总" in result["data"]["error"] and "明细" in result["data"]["error"]


@pytest.mark.asyncio
async def test_read_xlsx_rejects_non_xlsx_files(tmp_path):
    file_path = tmp_path / "legacy.xls"
    file_path.write_bytes(b"legacy binary")

    result = await ReadXlsxTool().execute(path=str(file_path))

    assert result["success"] is False
    assert "execute_python" in result["data"]["error"]


@pytest.mark.asyncio
async def test_read_xlsx_reports_missing_file(tmp_path):
    result = await ReadXlsxTool().execute(path=str(tmp_path / "absent.xlsx"))

    assert result["success"] is False
    assert result["data"]["error"].startswith("文件不存在")
