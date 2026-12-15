"""Conditional defaults must not be published as fixed model inputs."""

from app.tools.analysis.calculate_pm_pmf.tool import CalculatePMFTool
from app.tools.analysis.calculate_vocs_pmf.tool import CalculateVOCSPMFTool
from app.tools.utility.read_file_tool import ReadFileTool


def test_conditional_defaults():
    for tool in (CalculatePMFTool(), CalculateVOCSPMFTool()):
        rank = tool.get_function_schema()["parameters"]["properties"]["nimfa_rank"]
        assert "default" not in rank
        assert "自动" in rank["description"]

    properties = ReadFileTool().get_function_schema()["parameters"]["properties"]
    for key in ("auto_analyze", "as_multimodal_attachment"):
        assert "default" not in properties[key]
