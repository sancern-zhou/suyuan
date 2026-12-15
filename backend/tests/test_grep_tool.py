"""
测试 Grep 工具

验证功能：
1. 基础内容搜索（content 模式）
2. 文件路径模式（files_with_matches）
3. 统计模式（count）
4. 文件类型过滤（type）
5. 上下文行（context / A / B）
6. 大小写不敏感
7. 错误处理（无效正则、路径不存在）
8. head_limit 限制
"""
import pytest
import sys
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from app.tools.utility.grep_tool import GrepTool


class TestGrepTool:

    @pytest.fixture
    def grep(self):
        return GrepTool()

    @pytest.fixture(autouse=True)
    def test_files(self):
        """在项目测试目录创建临时测试文件"""
        test_dir = project_root / "tests" / "grep_test_data"
        test_dir.mkdir(exist_ok=True)

        (test_dir / "alpha.py").write_text(
            "class AlphaAgent:\n    def execute(self):\n        return 'alpha'\n\nHELLO = 'world'\n",
            encoding="utf-8"
        )
        (test_dir / "beta.py").write_text(
            "class BetaAgent:\n    def run(self):\n        return 'beta'\n\nHELLO = 'beta'\n",
            encoding="utf-8"
        )
        (test_dir / "config.json").write_text(
            '{"port": 8000, "host": "localhost", "debug": true}\n',
            encoding="utf-8"
        )
        (test_dir / "notes.txt").write_text(
            "Line one\nHELLO world\nLine three\nHELLO again\nLine five\n",
            encoding="utf-8"
        )

        yield test_dir

        # 清理
        import shutil
        shutil.rmtree(test_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # 1. files_with_matches 模式
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_files_with_matches(self, grep, test_files):
        result = await grep.execute(
            pattern="class.*Agent",
            path=str(test_files),
            output_mode="files_with_matches"
        )
        assert result["success"] is True
        assert result["data"]["numFiles"] == 2
        # 结果是文件路径列表（files_with_matches 模式不提供 numMatches）
        assert result["data"]["numMatches"] is None
        paths = result["data"]["filenames"]
        assert any("alpha.py" in p for p in paths)
        assert any("beta.py" in p for p in paths)

    # ------------------------------------------------------------------
    # 2. content 模式
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_content_mode(self, grep, test_files):
        result = await grep.execute(
            pattern="HELLO",
            path=str(test_files),
            output_mode="content"
        )
        assert result["success"] is True
        assert result["data"]["numLines"] == 4  # alpha.py 1次 + beta.py 1次 + notes.txt 2次
        # content 包含匹配行
        assert "HELLO" in result["data"]["content"]

    # ------------------------------------------------------------------
    # 3. count 模式
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_count_mode(self, grep, test_files):
        result = await grep.execute(
            pattern="HELLO",
            path=str(test_files),
            output_mode="count"
        )
        assert result["success"] is True
        assert result["data"]["numFiles"] == 3
        assert result["data"]["numMatches"] == 4

    # ------------------------------------------------------------------
    # 4. 文件类型过滤
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_type_filter_py(self, grep, test_files):
        result = await grep.execute(
            pattern="HELLO",
            path=str(test_files),
            output_mode="files_with_matches",
            type="py"
        )
        assert result["success"] is True
        # 只搜索 .py 文件，notes.txt 应被排除
        assert result["data"]["numFiles"] == 2
        for p in result["data"]["filenames"]:
            assert p.endswith(".py")

    @pytest.mark.asyncio
    async def test_glob_filter(self, grep, test_files):
        result = await grep.execute(
            pattern="port",
            path=str(test_files),
            output_mode="files_with_matches",
            glob="*.json",
            case_insensitive=True
        )
        assert result["success"] is True
        assert result["data"]["numFiles"] == 1
        assert "config.json" in result["data"]["filenames"][0]

    # ------------------------------------------------------------------
    # 5. 上下文行
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_context_lines(self, grep, test_files):
        result = await grep.execute(
            pattern="HELLO",
            path=str(test_files / "notes.txt"),
            output_mode="content",
            context=1
        )
        assert result["success"] is True
        text = result["data"]["content"]
        # 上下文行应包含 "Line one" 和 "Line three"
        assert "Line one" in text
        assert "Line three" in text

    @pytest.mark.asyncio
    async def test_A_B_context(self, grep, test_files):
        result = await grep.execute(
            pattern="HELLO world",
            path=str(test_files / "notes.txt"),
            output_mode="content",
            context_lines_before=1,
            context_lines_after=1
        )
        assert result["success"] is True
        text = result["data"]["content"]
        assert "Line one" in text   # B=1，匹配行前一行
        assert "Line three" in text  # A=1，匹配行后一行

    # ------------------------------------------------------------------
    # 6. 大小写不敏感
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_case_insensitive(self, grep, test_files):
        result_sensitive = await grep.execute(
            pattern="hello",
            path=str(test_files),
            output_mode="files_with_matches"
        )
        result_insensitive = await grep.execute(
            pattern="hello",
            path=str(test_files),
            output_mode="files_with_matches",
            case_insensitive=True
        )
        # 大小写敏感时不匹配（文件里是 HELLO）
        assert result_sensitive["data"]["numFiles"] == 0
        # 不敏感时匹配
        assert result_insensitive["data"]["numFiles"] == 3

    # ------------------------------------------------------------------
    # 7. head_limit 限制
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_head_limit(self, grep, test_files):
        result = await grep.execute(
            pattern="HELLO",
            path=str(test_files),
            output_mode="files_with_matches",
            head_limit=1
        )
        assert result["success"] is True
        assert len(result["data"]["filenames"]) == 1

    # ------------------------------------------------------------------
    # 8. 搜索单个文件
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_single_file(self, grep, test_files):
        result = await grep.execute(
            pattern="def execute",
            path=str(test_files / "alpha.py"),
            output_mode="content"
        )
        assert result["success"] is True
        assert result["data"]["numLines"] == 1
        assert "execute" in result["data"]["content"]

    # ------------------------------------------------------------------
    # 9. 无匹配
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_no_match(self, grep, test_files):
        result = await grep.execute(
            pattern="NONEXISTENT_PATTERN_XYZ",
            path=str(test_files)
        )
        assert result["success"] is True
        # 默认 output_mode=files_with_matches：无匹配时不提供 numMatches
        assert result["status"] == "empty"
        assert result["data"]["numFiles"] == 0
        assert result["data"]["numMatches"] is None

    # ------------------------------------------------------------------
    # 10. 无效正则
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_invalid_regex(self, grep, test_files):
        result = await grep.execute(
            pattern="[invalid regex(",
            path=str(test_files)
        )
        assert result["success"] is False
        assert result["status"] == "failed"
        assert result["data"] is None
        assert "正则" in result["error"]

    # ------------------------------------------------------------------
    # 11. 路径不存在
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_path_not_found(self, grep):
        result = await grep.execute(
            pattern="test",
            path="D:/溯源/nonexistent_path_xyz"
        )
        assert result["success"] is False

    # ------------------------------------------------------------------
    # 12. 真实代码库搜索
    # ------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_real_codebase_search(self, grep):
        result = await grep.execute(
            pattern="class.*Tool",
            path="backend/app/tools/utility",
            output_mode="files_with_matches",
            type="py"
        )
        assert result["success"] is True
        assert result["data"]["numFiles"] > 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

@pytest.mark.asyncio
async def test_grep_contract_and_thread_isolation(monkeypatch):
    import threading
    from app.tools.utility import grep_tool
    from app.agent.tool_adapter import _standardize_tool_result
    from app.agent.memory.session_memory import _prepare_tool_result_for_history

    tool = GrepTool()
    properties = tool.get_function_schema()["parameters"]["properties"]
    assert "context" not in properties
    assert {"context_lines", "context_lines_before", "context_lines_after"} <= properties.keys()
    caller = threading.get_ident()
    calls = []

    def run(cmd, **kwargs):
        calls.append((threading.get_ident(), cmd))
        return grep_tool.subprocess.CompletedProcess(cmd, 2, "", "regex parse error")

    monkeypatch.setattr(grep_tool, "_RIPGREP_PATH", "rg")
    monkeypatch.setattr(grep_tool.subprocess, "run", run)
    for options in ({"context_before": 2}, {"context_lines_before": 2}):
        result = await tool.execute(pattern="[", output_mode="content", **options)
        assert result["metadata"]["tool_name"] == "grep"
        history = _prepare_tool_result_for_history(_standardize_tool_result("grep", result, 0.01))
        assert history["status"] == "failed" and history["success"] is False
    assert len(calls) == 2
    for thread, command in calls:
        assert thread != caller
        assert command[command.index("-B") + 1] == "2"
