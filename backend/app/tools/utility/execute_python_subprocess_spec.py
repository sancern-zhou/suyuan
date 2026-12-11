import asyncio
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from matplotlib import font_manager

from app.agent.resources.contracts import ResourceDeclaration
from app.tools.utility.execute_python_tool import ExecuteEChartsPythonTool, ExecutePythonTool
from app.utils.font_utils import select_preferred_chinese_font_path
from app.tools.visualization.create_business_chart.theme import REPORT_THEME, SERIES_COLORS


def test_python_execution_tools_are_pinned_to_sandbox():
    assert ExecutePythonTool().execution_engine == "bubblewrap"
    assert ExecuteEChartsPythonTool().execution_engine == "bubblewrap"


@pytest.mark.skipif(os.name != "nt", reason="Windows 兜底命令仅在 nt 上生效")
def test_windows_fallback_builds_plain_subprocess_command(tmp_path):
    """Windows 无 bubblewrap 时退化为直接执行：纯子进程命令 + 空挂载。"""
    tool = ExecutePythonTool()
    command, sync_dirs, input_mounts = tool._build_bubblewrap_command(
        code="print('test')",
        script_file=str(tmp_path / "script.py"),
        working_dir=str(tmp_path),
        timeout=5,
    )

    assert command == [sys.executable, "script.py"]
    assert sync_dirs == []
    assert input_mounts == []
    assert (tmp_path / "backend_shim" / "backend" / "__init__.py").is_file()

    env = ExecutePythonTool._windows_sandbox_env(str(tmp_path))
    assert "PATH" in env and "SYSTEMROOT" in env
    assert str(tmp_path / "backend_shim") in env["PYTHONPATH"]
    # 服务以基础解释器 + PYTHONPATH 指向 venv 启动时，子进程必须带回同一批包目录：
    # 只留 backend_shim 与 backend 会让 venv 的 matplotlib/pandas 全部丢掉。
    package_roots = {
        entry for entry in sys.path
        if entry and "site-packages" in entry.lower() and os.path.isdir(entry)
    }
    assert package_roots
    assert package_roots <= set(env["PYTHONPATH"].split(os.pathsep))
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    # 子进程必须按 UTF-8 写 stdout，否则中文（ECharts option 等）会变成 U+FFFD。
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONUTF8"] == "1"


def test_deliverable_heuristic_ignores_in_place_edits_of_registry_files(tmp_path, tmp_path_factory, monkeypatch):
    """原地改写注册表里已有的文件不是“产物丢在沙箱里”：不该判未发布。"""
    monkeypatch.setattr("app.utils.path_config.get_data_registry", lambda: tmp_path)
    tool = ExecutePythonTool()
    existing = tmp_path / "reports" / "monthly" / "report.docx"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"")
    target = str(existing)
    new_target = str(tmp_path / "new" / "report.docx")
    # 注册表之外已有文件（如系统临时目录里上次运行留下的）不算原地修订。
    leftover = tmp_path_factory.mktemp("outside_registry") / "panel.csv"
    leftover.write_bytes(b"")

    assert tool._code_intends_deliverable_file(f"d.save({target!r})\n") is False
    assert tool._code_intends_deliverable_file(f"open({target!r}, 'w').write('x')\n") is False
    # 新建交付物仍然要判定：没出现在产物里就是丢了。
    assert tool._code_intends_deliverable_file(f"d.save({new_target!r})\n") is True
    assert tool._code_intends_deliverable_file(f"open({new_target!r}, 'w')\n") is True
    assert tool._code_intends_deliverable_file(f"df.to_csv({str(leftover)!r})\n") is True
    assert tool._code_intends_deliverable_file("artifact_path('a.xlsx')\n") is True


@pytest.mark.skipif(os.name != "nt", reason="Windows 兜底无沙箱隔离，原地改写落在真实路径")
@pytest.mark.asyncio
async def test_python_can_edit_an_existing_document_in_place(tmp_path, monkeypatch):
    """历史轨迹实测：用 python-docx 修订报告包里的 report.docx，保存成功却报未发布。"""
    from docx import Document

    monkeypatch.setattr("app.utils.path_config.get_data_registry", lambda: tmp_path)
    target = tmp_path / "reports" / "monthly" / "report.docx"
    target.parent.mkdir(parents=True)
    Document().save(str(target))
    result = await ExecutePythonTool().execute(
        code=(
            "from docx import Document\n"
            f"p = {str(target)!r}\n"
            "d = Document(p)\n"
            "d.add_paragraph('原地修订')\n"
            "d.save(p)\n"
        ),
        timeout=60,
    )
    assert result["success"] is True, result
    assert "原地修订" in [paragraph.text for paragraph in Document(str(target)).paragraphs]


@pytest.mark.asyncio
async def test_environment_chart_helpers_are_available_in_python_sandbox():
    result = await ExecutePythonTool().execute(
        code="""
import matplotlib.pyplot as plt
fig, ax = plt.subplots(figsize=(8, 5))
ax.plot([1, 2, 3], [30, 70, 45], label='PM2.5 daily')
ax.set_xlabel('Date')
ax.set_ylabel('PM2.5 (ug/m3)')
context = dict(pollutant='PM2.5', average_time='24h', observed_on='2026-05-01', unit='ug/m3')
assert pollutant_color(60, **context) == '#FFFF00'
assert get_pollutant_scale(**context)['concentration_breakpoints'][2] == 60
line = add_standard_limit(ax, data_average_time='24h', grade=2, **context)
assert line.environment_standard['value'] == 60
legend = legend_below(ax, ncols=1)
assert len(legend.get_texts()) == 2
save_chart(fig, 'environment-standard.png')
""",
        timeout=30,
    )
    assert result["success"] is True, result
    assert any(item["resource_key"] == "chart-image" for item in result["resources"])


@pytest.mark.asyncio
async def test_python_report_theme_preserves_custom_multiplot_and_exports_png():
    import json

    result = await ExecutePythonTool().execute(
        code="""
import json
import matplotlib.pyplot as plt
from PIL import Image
fig, axes = plt.subplots(1, 2, figsize=(8, 4), layout='constrained')
line, = axes[0].plot([1, 2, 3], [3, 5, 4])
axes[0].set_title('Trend')
axes[1].bar(['A', 'B'], [4, 6], color=theme_color('warning'))
axes[1].set_title('Comparison')
axes[1].set_ylabel('Value', fontsize=13)
path = save_chart(fig, 'python-report-theme.png')
with Image.open(path) as image:
    dpi = image.info['dpi'][0]
print('THEME=' + json.dumps({
    'line_color': line.get_color(),
    'title_size': axes[0].title.get_fontsize(),
    'axis_color': axes[0].spines['bottom'].get_edgecolor(),
    'top_visible': axes[0].spines['top'].get_visible(),
    'custom_size': axes[1].yaxis.label.get_fontsize(),
    'canvas': fig.get_size_inches().tolist(),
    'axes_count': len(fig.axes), 'dpi': dpi,
}))
""",
        timeout=15,
    )
    assert result["success"] is True, result
    output = result["data"]["output"]
    values = json.loads(next(line[6:] for line in output.splitlines() if line.startswith("THEME=")))
    assert values["line_color"] == SERIES_COLORS[0]
    assert values["title_size"] == REPORT_THEME["font_sizes"]["title"]
    from matplotlib.colors import to_rgba
    assert values["axis_color"] == list(to_rgba(REPORT_THEME["colors"]["grid"]))
    assert values["top_visible"] is False
    assert values["custom_size"] == 13
    assert values["canvas"] == [8, 4]
    assert values["axes_count"] == 2
    assert values["dpi"] == pytest.approx(REPORT_THEME["dpi"], abs=0.1)
    image_resources = [item for item in result["resources"] if item["resource_key"] == "chart-image"]
    assert len(image_resources) == 1


@pytest.mark.asyncio
async def test_seaborn_only_script_can_restore_shared_report_style():
    result = await ExecutePythonTool().execute(
        code="""
import seaborn as sns
sns.set_theme(style='darkgrid')
apply_report_style()
ax = sns.lineplot(x=[1, 2, 3], y=[3, 5, 4])
assert ax.get_facecolor() == (1, 1, 1, 1)
assert ax.lines[0].get_color() == SERIES_COLORS[0]
ax.set_title('Seaborn report chart')
save_chart(ax.figure, 'seaborn-report-theme.png')
""",
        timeout=15,
    )
    assert result["success"] is True, result
    assert any(item["resource_key"] == "chart-image" for item in result["resources"])


@pytest.mark.asyncio
async def test_execute_python_defaults_matplotlib_to_preferred_biaosong():
    font_path = select_preferred_chinese_font_path()
    assert font_path is not None
    expected_name = font_manager.FontProperties(fname=str(font_path)).get_name()

    result = await ExecutePythonTool().execute(
        code=(
            "import matplotlib.pyplot as plt\n"
            "print('SUYUAN_FONT=' + plt.rcParams['font.sans-serif'][0])\n"
        ),
        timeout=10,
    )

    assert result["success"] is True
    assert f"SUYUAN_FONT={expected_name}" in result["data"]["output"]


@pytest.mark.asyncio
async def test_execute_python_does_not_block_worker_event_loop():
    tool = ExecutePythonTool()
    original_cwd = os.getcwd()
    event_loop_progressed = False

    async def mark_progress():
        nonlocal event_loop_progressed
        await asyncio.sleep(0.05)
        event_loop_progressed = True

    progress_task = asyncio.create_task(mark_progress())
    result = await tool.execute(
        code='import time; time.sleep(0.2); print("isolated")',
        timeout=5,
    )
    await progress_task

    assert result["success"] is True
    assert result["data"]["engine"] == "bubblewrap"
    assert "isolated" in result["data"]["output"]
    assert event_loop_progressed is True
    assert os.getcwd() == original_cwd


@pytest.mark.asyncio
async def test_execute_python_publishes_matplotlib_as_one_visual_group():
    result = await ExecutePythonTool().execute(
        code=(
            "import matplotlib.pyplot as plt\n"
            "fig, ax = plt.subplots()\n"
            "ax.plot([1, 2], [3, 4])\n"
            "save_chart(fig, 'unified-resource-test.png')\n"
        ),
        timeout=10,
    )

    assert result["success"] is True
    resources = [
        ResourceDeclaration.model_validate(item) for item in result["resources"]
    ]
    assert [resource.resource_key for resource in resources] == [
        "chart-spec",
        "chart-image",
    ]
    assert resources[0].renderer.value == "chart"
    assert resources[1].renderer.value == "image"
    assert resources[1].parent_key == resources[0].resource_key
    assert "/api/image/" not in result["summary"]
    tool_hint = result["llm_resume"]["tool_hint"]
    # 收缩路径形态：提示不再携带发布前的绝对路径，内嵌只认 [[chart:…]] 标记。
    assert "/root/" not in tool_hint
    assert "[[chart:" in tool_hint


@pytest.mark.asyncio
async def test_execute_python_publishes_qmd_as_rendered_report_package(monkeypatch, tmp_path):
    from app.tools import artifact_utils

    report_dir = tmp_path / "reports" / "source_qmd_demo"
    package_qmd = report_dir / "report.qmd"
    package_html = report_dir / "report.html"
    package_qmd.parent.mkdir(parents=True)
    package_qmd.write_text("# Report", encoding="utf-8")
    package_html.write_text("<h1>Report</h1>", encoding="utf-8")

    def fake_attach(data, path, *, generator):
        assert str(path).lower().endswith(".qmd")
        artifact_utils.attach_report_package_resources(
            data,
            package_qmd,
            report_id="source_qmd_demo",
            html_path=package_html,
            generator=generator,
        )
        data["resources"][0]["label"] = Path(path).name
        return True

    monkeypatch.setattr(
        "app.tools.utility.execute_python_tool.attach_rendered_qmd_report_resources",
        fake_attach,
    )

    result = await ExecutePythonTool().execute(
        code=(
            "from pathlib import Path\n"
            "Path('draft_report.qmd').write_text('# Report', encoding='utf-8')\n"
        ),
        timeout=10,
    )

    assert result["success"] is True
    resources = [
        ResourceDeclaration.model_validate(item) for item in result["resources"]
    ]
    assert [resource.resource_key for resource in resources] == ["qmd", "html"]
    assert resources[0].group_key == "report:source_qmd_demo"
    assert resources[0].relation.value == "primary"
    assert resources[0].label.startswith("draft_report")
    assert resources[0].label.endswith(".qmd")
    assert "render" in {item.value for item in resources[0].capabilities}
    assert resources[1].relation.value == "preview"
    assert resources[1].renderer.value == "html"
    assert resources[1].parent_key == "qmd"


@pytest.mark.asyncio
async def test_execute_python_keeps_qmd_downloadable_when_render_fails(monkeypatch):
    def fake_attach(data, _path, *, generator):
        del generator
        data["preview_error"] = "quarto unavailable"
        return False

    monkeypatch.setattr(
        "app.tools.utility.execute_python_tool.attach_rendered_qmd_report_resources",
        fake_attach,
    )

    result = await ExecutePythonTool().execute(
        code=(
            "from pathlib import Path\n"
            "Path('draft_report.qmd').write_text('# Report', encoding='utf-8')\n"
        ),
        timeout=10,
    )

    assert result["success"] is True
    [resource] = [
        ResourceDeclaration.model_validate(item) for item in result["resources"]
    ]
    assert resource.resource_key == "primary:qmd"
    assert resource.relation.value == "primary"
    assert resource.renderer.value == "markdown"
    assert {item.value for item in resource.capabilities} == {"preview", "download"}
    assert result["data"]["preview_error"] == "quarto unavailable"


@pytest.mark.asyncio
async def test_execute_echarts_python_publishes_only_interactive_spec():
    result = await ExecuteEChartsPythonTool().execute(
        code=(
            "import json\n"
            "option = {'title': {'text': '趋势'}, "
            "'xAxis': {'data': ['A']}, 'yAxis': {}, "
            "'series': [{'type': 'line', 'data': [1]}]}\n"
            "print(json.dumps(option, ensure_ascii=False))\n"
        ),
        timeout=10,
    )

    assert result["success"] is True
    resources = [
        ResourceDeclaration.model_validate(item) for item in result["resources"]
    ]
    assert [resource.resource_key for resource in resources] == ["chart-spec"]
    assert resources[0].kind.value == "visual"
    assert resources[0].renderer.value == "chart"
    assert resources[0].metadata["interactive"] is True
    assert "local_path" not in result["visuals"][0]
    assert "image_url" not in result["visuals"][0]
    assert "/api/image/" not in result["summary"]


@pytest.mark.asyncio
async def test_execute_python_timeout_is_a_tool_failure():
    result = await ExecutePythonTool().execute(
        code="import time; time.sleep(5)",
        timeout=1,
    )

    assert result["success"] is False
    assert result["status"] == "failed"
    assert result["error_code"] == "PYTHON_TIMEOUT"
    assert result["data"]["error"] == "执行超时"
    assert result["data"]["engine"] == "bubblewrap"


@pytest.mark.asyncio
async def test_large_injected_context_stays_in_subprocess(tmp_path):
    file_path = str(tmp_path / "air_quality.json")
    records = [
        {
            "timestamp": f"2026-07-{(index // 24) + 1:02d} {index % 24:02d}:00:00",
            "measurements": {"AQI": index % 80},
            "padding": "x" * 350,
        }
        for index in range(744)
    ]
    import json

    (tmp_path / "air_quality.json").write_text(
        json.dumps(records, ensure_ascii=False),
        encoding="utf-8",
    )
    context = SimpleNamespace(
        available_file_paths=[file_path],
        data_manager=SimpleNamespace(
            memory=SimpleNamespace(
                session=SimpleNamespace(data_dir=tmp_path),
            ),
        ),
    )

    result = await ExecutePythonTool().execute(
        context=context,
        code=f'records = load_data({file_path!r}); print(len(records))',
        timeout=10,
    )

    assert result["success"] is True
    assert result["data"]["engine"] == "bubblewrap"
    assert result["data"]["output"].strip() == "744"


def test_large_context_is_allowlisted_without_being_embedded(tmp_path):
    file_path = str(tmp_path / "air_quality.json")
    records = [{"value": index, "padding": "x" * 350} for index in range(744)]
    import json

    (tmp_path / "air_quality.json").write_text(json.dumps(records), encoding="utf-8")
    context = SimpleNamespace(available_file_paths=[file_path])
    tool = ExecutePythonTool()

    injected = tool._inject_data_context(
        f"print(len(load_data({file_path!r})))",
        SimpleNamespace(
            available_file_paths=[file_path],
            data_manager=SimpleNamespace(
                memory=SimpleNamespace(session=SimpleNamespace(data_dir=tmp_path)),
            ),
        ),
    )

    assert len(injected) < 10_000
    assert '"padding": "' not in injected


def test_large_echarts_stdout_does_not_block_file_path_detection():
    tool = ExecuteEChartsPythonTool()
    output = '{"series":[{"type":"line","data":[' + ",".join(
        str(index % 100) for index in range(35_000)
    ) + "]}]}"

    started = time.perf_counter()
    paths = tool._extract_file_paths_from_output(output)
    elapsed = time.perf_counter() - started

    assert paths == []
    assert len(output) > 100_000
    assert elapsed < 1.0


def test_file_path_detection_keeps_explicit_markers(tmp_path):
    report_path = tmp_path / "空气质量报告.docx"
    report_path.write_text("test", encoding="utf-8")

    paths = ExecutePythonTool()._extract_file_paths_from_output(
        f"报告已生成：{report_path}\n"
    )

    assert paths == [str(report_path)]


@pytest.mark.asyncio
async def test_bubblewrap_hides_host_files_and_worker_secrets(monkeypatch):
    monkeypatch.setenv("EXECUTE_PYTHON_TEST_SECRET", "must-not-leak")

    result = await ExecutePythonTool().execute(
        code=(
            "import json, os\n"
            "from pathlib import Path\n"
            "print(json.dumps({"
            "'passwd_visible': Path('/etc/passwd').exists(), "
            "'project_visible': Path('/home/xckj/suyuan/backend/app/main.py').exists(), "
            "'secret': os.getenv('EXECUTE_PYTHON_TEST_SECRET')"
            "}))"
        ),
        timeout=5,
    )

    import json

    payload = json.loads(result["data"]["output"])
    assert result["success"] is True
    assert payload == {
        "passwd_visible": False,
        "project_visible": False,
        "secret": None,
    }


@pytest.mark.skipif(
    os.name == "nt",
    reason="Windows 无 bubblewrap，_build_bubblewrap_command 在 nt 上退化为直接执行",
)
def test_bubblewrap_is_fail_closed_when_dependency_is_missing(monkeypatch, tmp_path):
    tool = ExecutePythonTool()
    monkeypatch.setattr(
        "app.tools.utility.execute_python_tool.shutil.which",
        lambda name: None if name == "bwrap" else f"/usr/bin/{name}",
    )

    sandbox_spec = tool._build_bubblewrap_command(
        code="print('test')",
        script_file=str(tmp_path / "script.py"),
        working_dir=str(tmp_path),
        timeout=5,
    )

    assert sandbox_spec is None


def _extract_bind_pairs(command):
    pairs = []
    index = 0
    while index < len(command):
        token = command[index]
        if token in {"--ro-bind", "--bind"} and index + 2 < len(command):
            pairs.append((token, Path(command[index + 1]), Path(command[index + 2])))
            index += 3
        else:
            index += 1
    return pairs


def _image_context(images_dir: Path, session_dir: Path, image_names):
    image_paths = [str(images_dir / name) for name in image_names]
    return SimpleNamespace(
        available_file_paths=image_paths,
        data_manager=SimpleNamespace(
            memory=SimpleNamespace(session=SimpleNamespace(data_dir=session_dir)),
        ),
    )


@pytest.mark.skipif(
    os.name == "nt",
    reason="Windows 无 bubblewrap，_build_bubblewrap_command 在 nt 上退化为直接执行",
)
def test_bubblewrap_stages_image_inputs_instead_of_ro_binding_them(
    monkeypatch, tmp_path
):
    images_dir = tmp_path / "registry_images"
    images_dir.mkdir()
    persisted = images_dir / "既有图表.png"
    persisted.write_bytes(b"\x89PNG\r\n\x1a\npersisted")
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    monkeypatch.setattr(
        "app.tools.utility.execute_python_tool.get_images_dir",
        lambda: images_dir,
    )

    working_dir = tmp_path / "workdir"
    working_dir.mkdir()
    sandbox_spec = ExecutePythonTool()._build_bubblewrap_command(
        code="print('test')",
        script_file=str(working_dir / "script.py"),
        working_dir=str(working_dir),
        timeout=5,
        context=_image_context(images_dir, session_dir, ["既有图表.png"]),
    )

    assert sandbox_spec is not None
    _, sync_dirs, _ = sandbox_spec
    bind_pairs = _extract_bind_pairs(sandbox_spec[0])

    images_binds = [
        (source, destination)
        for mode, source, destination in bind_pairs
        if destination == images_dir
    ]
    assert images_binds and images_binds[0][0] == working_dir / "images_output"

    for _, _, destination in bind_pairs:
        if destination == images_dir:
            continue
        assert not destination.is_relative_to(images_dir)

    staged_copy = working_dir / "images_output" / "既有图表.png"
    assert staged_copy.read_bytes() == b"\x89PNG\r\n\x1a\npersisted"

    images_sync = next(
        (staged, destination, originals)
        for staged, destination, originals in sync_dirs
        if destination == images_dir
    )
    assert images_sync[0] == working_dir / "images_output"
    assert "既有图表.png" in images_sync[2]


@pytest.mark.asyncio
async def test_execute_python_run_never_truncates_persisted_images(
    monkeypatch, tmp_path
):
    images_dir = tmp_path / "registry_images"
    images_dir.mkdir()
    persisted = images_dir / "既有图表.png"
    persisted_bytes = b"\x89PNG\r\n\x1a\npersisted-charts-must-survive"
    persisted.write_bytes(persisted_bytes)
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    monkeypatch.setattr(
        "app.tools.utility.execute_python_tool.get_images_dir",
        lambda: images_dir,
    )

    result = await ExecutePythonTool().execute(
        context=_image_context(images_dir, session_dir, ["既有图表.png"]),
        code=(
            "import matplotlib\n"
            "matplotlib.use('Agg')\n"
            "import matplotlib.pyplot as plt\n"
            "fig, ax = plt.subplots()\n"
            "ax.bar(['a', 'b'], [1, 2])\n"
            "save_chart(fig, '新图表.png')\n"
            "print('done')\n"
        ),
        timeout=30,
    )

    assert result["success"] is True
    assert persisted.read_bytes() == persisted_bytes
    published = images_dir / "新图表.png"
    assert published.is_file()
    assert published.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def _agent_context(tmp_path: Path, session_id: str = "agent-session"):
    return SimpleNamespace(
        session_id=session_id,
        available_file_paths=[],
        authorized_input_paths=[],
        data_manager=SimpleNamespace(
            memory=SimpleNamespace(session=SimpleNamespace(data_dir=tmp_path)),
        ),
    )


@pytest.mark.asyncio
async def test_agent_context_does_not_enforce_runtime_guidance_gate(tmp_path):
    result = await ExecutePythonTool().execute(
        context=_agent_context(tmp_path),
        code="print('schema-guided')",
        timeout=10,
    )
    assert result["success"] is True, result
    assert "schema-guided" in result["data"]["output"]


@pytest.mark.asyncio
async def test_same_session_python_calls_are_serialized(monkeypatch, tmp_path):
    tool = ExecutePythonTool()
    active = 0
    peak = 0

    async def fake_execute(*args, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.05)
        active -= 1
        return {"success": True}

    monkeypatch.setattr(tool, "_execute_unlocked", fake_execute)
    context = _agent_context(tmp_path)
    await asyncio.gather(
        tool.execute(context=context, code="print(1)"),
        tool.execute(context=context, code="print(2)"),
    )
    assert peak == 1


@pytest.mark.asyncio
async def test_stdout_capture_is_bounded_and_not_published_as_artifact():
    result = await ExecutePythonTool().execute(code="print('x' * 400000)", timeout=10)
    assert result["success"] is True, result
    execution = result["data"]["execution"]
    assert execution["stdout_bytes"] > 256 * 1024
    assert execution["stdout_truncated"] is True
    assert len(result["data"]["output"]) < 270_000
    assert not any(Path(path).name in {"stdout.log", "stderr.log"} for path in result["data"]["files"])


@pytest.mark.asyncio
async def test_python_traceback_maps_to_original_user_line():
    result = await ExecutePythonTool().execute(
        code="value = 1\nraise ValueError('mapped line')\n",
        timeout=10,
    )
    details = result["data"]["error_details"]
    assert result["success"] is False
    assert details["line_number"] == 2
    assert details["raw_line_number"] > details["line_number"]
    assert "raise ValueError" in details["code_context"]


def test_dynamic_loader_mapping_failure_is_bootstrap_error():
    details = ExecutePythonTool()._parse_subprocess_error(
        "libtorch.so: failed to map segment from shared object",
        "import torch",
    )
    assert details["error_type"] == "SandboxBootstrapError"
