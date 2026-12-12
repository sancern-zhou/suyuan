"""VOCs PMF 使用共用的因子分解流程，保留物种优先级和精简结果格式。"""

from typing import Any, Dict, List, Optional

from app.tools.analysis.calculate_pm_pmf.calculator import PMFCalculator as BasePMFCalculator


class PMFCalculator(BasePMFCalculator):
    _component_fields = ("species_data", "components")
    _include_details = False

    def __init__(self, pollutant_type: str = "VOCs"):
        super().__init__(pollutant_type)

    def calculate(
        self,
        component_data: List[Dict[str, Any]],
        pollutant: str = "VOCs",
        run_quality_control: bool = True,
        rank: int = 5,
        max_iter: int = 100
    ) -> Dict[str, Any]:
        return super().calculate(component_data, pollutant, run_quality_control, rank, max_iter)

    @staticmethod
    def _quality_control_output(report):
        if not report:
            return None
        return {
            "kmo": report.get("kmo", {}).get("kmo"),
            "bartlett_passed": report.get("bartlett", {}).get("passed"),
            "overall_quality": report.get("overall_quality", {}).get("grade"),
            "preprocessing_score": report.get("preprocessing", {}).get("score"),
        }

    def _merge_gas_data(
        self,
        pm_records: List[Any],
        gas_records: Optional[List[Any]] = None
    ) -> List[Dict[str, Any]]:
        """合并数据（VOCs版本，留空）"""
        if not gas_records:
            result = []
            for r in pm_records:
                if hasattr(r, 'model_dump'):
                    result.append(r.model_dump())
                else:
                    result.append(dict(r))
            return result
        return pm_records
