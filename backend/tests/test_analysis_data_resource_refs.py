"""分析类工具的 file_path 数据引用与恢复上下文契约。

会话数据统一为文件资源后（8a530f5b），refs 一律是 file_path + usage + tool，
恢复上下文使用 source_file_paths / file_paths。
"""

from app.tools.analysis.aggregate_data.tool import AggregateDataTool
from app.tools.analysis.calculate_pm_pmf.tool import CalculatePMFTool
from app.tools.analysis.calculate_vocs_pmf.tool import CalculateVOCSPMFTool
from app.tools.analysis.meteorological_trajectory_analysis.tool import MeteorologicalTrajectoryAnalysisTool
from app.tools.analysis.trajectory_source_analysis.tool import TrajectorySourceAnalysisTool


SOURCE_PATH = "/tmp/sessions/agent_session_x/data/source.json"
GENERATED_PATH = "/tmp/sessions/agent_session_x/data/aggregated.json"


class FakeAggregateContext:
    def get_raw_data(self, file_path):
        assert file_path == SOURCE_PATH
        return [
            {"city": "广州", "value": 1},
            {"city": "广州", "value": 2},
        ]

    def save_data(self, data, schema, metadata):
        assert schema == "aggregated_result"
        assert metadata["source_file_path"] == SOURCE_PATH
        return GENERATED_PATH


async def test_aggregate_data_returns_file_refs_and_resume_context():
    result = await AggregateDataTool().execute(
        context=FakeAggregateContext(),
        file_path=SOURCE_PATH,
        aggregations=[{"function": "SUM", "column": "value", "alias": "total_value"}],
        group_by=["city"],
    )

    assert result["success"] is True
    assert [(ref["file_path"], ref["usage"]) for ref in result["refs"]["data"]] == [
        (SOURCE_PATH, "source"),
        (GENERATED_PATH, "generated"),
    ]
    assert result["llm_resume"]["source_file_paths"] == [SOURCE_PATH]
    assert result["llm_resume"]["file_paths"] == [GENERATED_PATH]


def test_pmf_tools_attach_file_refs_and_resume_context():
    pm_source = "/tmp/sessions/agent_session_x/data/particulate.json"
    pm_gas = "/tmp/sessions/agent_session_x/data/gas.json"
    pm_generated = "/tmp/sessions/agent_session_x/data/pmf_result.json"

    pm_result = {
        "success": True,
        "file_path": pm_generated,
        "metadata": {
            "file_path": pm_source,
            "gas_file_path": pm_gas,
        },
    }
    vocs_source = "/tmp/sessions/agent_session_x/data/vocs.json"
    vocs_generated = "/tmp/sessions/agent_session_x/data/vocs_pmf_result.json"
    vocs_result = {
        "success": True,
        "file_path": vocs_generated,
        "metadata": {"file_path": vocs_source},
    }

    CalculatePMFTool()._attach_resume_context(pm_result)
    CalculateVOCSPMFTool()._attach_resume_context(vocs_result)

    assert [(ref["file_path"], ref["usage"]) for ref in pm_result["refs"]["data"]] == [
        (pm_source, "source"),
        (pm_gas, "source"),
        (pm_generated, "generated"),
    ]
    assert pm_result["llm_resume"]["source_file_paths"] == [pm_source, pm_gas]
    assert pm_result["llm_resume"]["file_paths"] == [pm_generated]

    assert [(ref["file_path"], ref["usage"]) for ref in vocs_result["refs"]["data"]] == [
        (vocs_source, "source"),
        (vocs_generated, "generated"),
    ]
    assert vocs_result["llm_resume"]["source_file_paths"] == [vocs_source]
    assert vocs_result["llm_resume"]["file_paths"] == [vocs_generated]


def test_trajectory_tools_attach_generated_file_refs():
    meteo_path = "/tmp/sessions/agent_session_x/data/trajectory_endpoints.json"
    meteo_result = {
        "success": True,
        "file_path": meteo_path,
        "metadata": {"generator": "meteorological_trajectory_analysis"},
    }
    analysis_path = "/tmp/sessions/agent_session_x/data/trajectory_analysis.json"
    source_result = {
        "success": True,
        "file_path": analysis_path,
        "metadata": {"generator": "analyze_trajectory_sources"},
    }

    MeteorologicalTrajectoryAnalysisTool()._attach_resume_context(meteo_result)
    TrajectorySourceAnalysisTool()._attach_resume_context(source_result)

    assert [(ref["file_path"], ref["usage"]) for ref in meteo_result["refs"]["data"]] == [
        (meteo_path, "generated"),
    ]
    assert meteo_result["llm_resume"]["file_paths"] == [meteo_path]

    assert [(ref["file_path"], ref["usage"]) for ref in source_result["refs"]["data"]] == [
        (analysis_path, "generated"),
    ]
    assert source_result["llm_resume"]["file_paths"] == [analysis_path]
