"""
新旧标准对比查询工具测试（广东项目专属）

测试内容：
1. 工具导入和注册
2. 新标准IAQI计算
3. 综合指数计算
4. 工具基本功能

归属说明：被测工具在 app/tools/query/query_gd_suncere（广东项目层，
main 上无此模块），因此本文件只在 project/guangdong 维护；曾以
tests/test_query_standard_comparison.py 名义放在共享路径，main 上必红
（2026-12-13 从 main 删除，见 88e5d304c）。
"""
import sys
import os

# 添加项目根目录到Python路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from datetime import datetime, timedelta

# 仅脚本直跑时切 UTF-8 输出；pytest 导入时重包 sys.stdout/sys.stderr 会替换掉
# pytest 的捕获流（旧包装器被回收时连带关闭底层缓冲），导致整批测试 INTERNALERROR
if __name__ == "__main__" and sys.platform == 'win32':
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')


class TestNewStandardCalculations:
    """测试新标准计算函数"""

    def test_import_calculations(self):
        """测试导入计算函数（对齐现行符号与 HJ 633-2026 断点）"""
        from app.tools.query.query_gd_suncere.tool import (
            calculate_iaqi,
            calculate_new_composite_index,
            IAQI_BREAKPOINTS_NEW,
            IAQI_BREAKPOINTS_OLD,
            WEIGHTS
        )

        # 验证断点配置（PM2.5 IAQI=50 的日均断点为 35）
        assert 'PM2_5' in IAQI_BREAKPOINTS_NEW
        assert 'PM10' in IAQI_BREAKPOINTS_NEW
        assert IAQI_BREAKPOINTS_NEW['PM2_5'][1] == (35, 50)
        assert IAQI_BREAKPOINTS_NEW['PM2_5'][2] == (60, 100)
        assert IAQI_BREAKPOINTS_NEW['PM10'][2] == (120, 100)
        assert 'PM2_5' in IAQI_BREAKPOINTS_OLD

        # 验证权重配置
        assert WEIGHTS['PM2_5'] == 3
        assert WEIGHTS['O3_8h'] == 2
        assert WEIGHTS['NO2'] == 2
        assert WEIGHTS['SO2'] == 1

    def test_calculate_new_iaqi_pm25(self):
        """测试PM2.5新标准IAQI计算"""
        from app.tools.query.query_gd_suncere.tool import calculate_iaqi

        # 测试新标准断点
        assert calculate_iaqi(35, 'PM2_5') == 50  # 新标准IAQI=50的断点
        assert calculate_iaqi(60, 'PM2_5') == 100  # 新标准IAQI=100的断点

        # 测试线性插值
        result = calculate_iaqi(45, 'PM2_5')
        assert 50 < result < 100  # 在两个断点之间

        # 测试边界值
        assert calculate_iaqi(0, 'PM2_5') == 0
        assert calculate_iaqi(500, 'PM2_5') == 500

    def test_calculate_new_iaqi_pm10(self):
        """测试PM10新标准IAQI计算"""
        from app.tools.query.query_gd_suncere.tool import calculate_iaqi

        # 测试新标准断点
        assert calculate_iaqi(50, 'PM10') == 50  # IAQI=50的断点
        assert calculate_iaqi(120, 'PM10') == 100  # 新标准IAQI=100的断点

        # 测试线性插值
        result = calculate_iaqi(85, 'PM10')
        assert 50 < result < 100

    def test_calculate_new_composite_index(self):
        """测试新标准综合指数计算（浓度/年均限值后按权重求和）"""
        from app.tools.query.query_gd_suncere.tool import calculate_new_composite_index

        # 各污染物浓度恰好等于收严后的年均标准限值（PM2.5=30、PM10=60）：单项指数 Ii 全为 1，
        # 加权和 = 3×1 + 1×1 + 1×1 + 2×1 + 1×1 + 2×1 = 10
        concentrations = {'PM2_5': 30.0, 'PM10': 60.0, 'SO2': 60.0, 'NO2': 40.0, 'CO': 4.0, 'O3_8h': 160.0}

        result = calculate_new_composite_index(concentrations)

        assert result == 10.0, f"期望 10.0，实际 {result}"
        assert isinstance(result, (int, float)), f"结果类型应该是数字，实际是 {type(result)}"


class TestToolRegistration:
    """测试工具注册"""

    def test_tool_import(self):
        """测试工具导入"""
        from app.tools.query.query_gd_suncere import QueryStandardComparisonTool

        tool = QueryStandardComparisonTool()
        assert tool.name == "query_standard_comparison"
        assert tool.requires_context == True

        print("✓ 工具导入测试通过")

    def test_tool_registration(self):
        """休眠兼容工具：类可实例化，但不对本项目各模式的 LLM 暴露。"""
        from app.tools import create_global_tool_registry

        registry = create_global_tool_registry()
        tools = registry.list_tools()

        assert "query_standard_comparison" not in tools


class TestToolSchema:
    """测试工具Schema"""

    def test_function_schema(self):
        """测试函数Schema"""
        from app.tools.query.query_gd_suncere import QueryStandardComparisonTool

        tool = QueryStandardComparisonTool()
        schema = tool.function_schema

        assert schema["name"] == "query_standard_comparison"
        assert "description" in schema
        assert "parameters" in schema

        params = schema["parameters"]
        assert params["type"] == "object"
        assert "properties" in params

        properties = params["properties"]
        assert "cities" in properties
        assert "start_date" in properties
        assert "end_date" in properties

        # 检查必需参数
        required = params.get("required", [])
        assert "cities" in required
        assert "start_date" in required
        assert "end_date" in required

        print("✓ 函数Schema测试通过")


class TestToolDescription:
    """测试工具描述"""

    def test_description_content(self):
        """测试描述内容（对齐现行描述文案）"""
        from app.tools.query.query_gd_suncere import QueryStandardComparisonTool

        tool = QueryStandardComparisonTool()
        description = tool.function_schema["description"]

        # 验证描述包含关键信息
        assert "新旧" in description
        assert "综合指数" in description
        assert "不要手算" in description


class TestIntegration:
    """集成测试"""

    def test_tool_context_requirement(self):
        """测试工具上下文要求"""
        from app.tools.query.query_gd_suncere import QueryStandardComparisonTool

        tool = QueryStandardComparisonTool()
        assert tool.requires_context == True

        print("✓ 工具上下文要求测试通过")

    def test_export_in_module(self):
        """测试模块导出"""
        from app.tools.query.query_gd_suncere import (
            QueryStandardComparisonTool,
            execute_query_standard_comparison
        )

        assert QueryStandardComparisonTool is not None
        assert execute_query_standard_comparison is not None

        print("✓ 模块导出测试通过")


def run_all_tests():
    """运行所有测试"""
    print("=" * 60)
    print("新旧标准对比查询工具测试")
    print("=" * 60)

    test_classes = [
        TestNewStandardCalculations,
        TestToolRegistration,
        TestToolSchema,
        TestToolDescription,
        TestIntegration
    ]

    total_tests = 0
    passed_tests = 0

    for test_class in test_classes:
        print(f"\n{test_class.__name__}:")
        print("-" * 60)

        instance = test_class()

        # 获取所有测试方法
        test_methods = [method for method in dir(instance) if method.startswith("test_")]

        for method_name in test_methods:
            total_tests += 1
            try:
                method = getattr(instance, method_name)
                method()
                passed_tests += 1
            except Exception as e:
                print(f"✗ {method_name} 失败: {str(e)}")

    print("\n" + "=" * 60)
    print(f"测试完成: {passed_tests}/{total_tests} 通过")
    print("=" * 60)

    return passed_tests == total_tests


if __name__ == "__main__":
    success = run_all_tests()
    exit(0 if success else 1)
