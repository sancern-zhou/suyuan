import json
from types import SimpleNamespace

import pytest

from app.tools.utility.execute_python_tool import ExecutePythonTool


def context_for(directory):
    return SimpleNamespace(
        data_manager=SimpleNamespace(memory=SimpleNamespace(
            session=SimpleNamespace(data_dir=directory))),
        available_file_paths=[], authorized_input_paths=[],
    )


@pytest.mark.asyncio
async def test_declared_inputs_support_dynamic_paths_and_excel(tmp_path):
    sources = [tmp_path / 'one.json', tmp_path / 'two.json']
    for index, source in enumerate(sources):
        source.write_text('[{"value": %d}]' % index)
    tool = ExecutePythonTool()
    context = context_for(tmp_path)
    result = await tool.execute(context=context, input_files=list(map(str, sources)), code="""
from pathlib import Path
from openpyxl import Workbook, load_workbook
rows = []
for source in input_files:
    path = Path(source)
    rows.extend(load_data(str(path.parent / path.name)))
workbook = Workbook()
for row in rows:
    workbook.active.append([row['value']])
destination = artifact_path('declared_inputs.xlsx')
workbook.save(destination)
assert list(load_workbook(destination).active.values) == [(0,), (1,)]
print('EXCEL_OK')
""")
    assert result['success'] is True, result
    assert 'EXCEL_OK' in result['data']['output']
    assert result.get('resources'), result
    assert sources[0].read_text() == '[{"value": 0}]'
    denied = await tool.execute(context=context, input_files=[],
                                code=f"load_data({str(sources[0])!r})")
    assert denied['success'] is False, denied


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['outside', 'symlink', 'missing', 'directory', 'invalid'])
async def test_invalid_inputs_fail_before_execution(tmp_path, kind):
    directory = tmp_path / 'session'
    directory.mkdir()
    outside = tmp_path / 'outside.json'
    outside.write_text('[]')
    source = directory / 'missing.json'
    if kind == 'outside':
        source = outside
    elif kind == 'symlink':
        source.symlink_to(outside)
    elif kind == 'directory':
        source = directory
    inputs = [str(source)] if kind != 'invalid' else 'not-an-array'
    result = await ExecutePythonTool().execute(
        context=context_for(directory), input_files=inputs,
        code="raise AssertionError('must not execute')")
    assert result['error_code'] == 'INVALID_INPUT_FILES', result


def test_authorized_external_input_and_schema(tmp_path):
    source = tmp_path / 'upload.json'
    source.write_text('[]')
    context = context_for(tmp_path / 'session')
    context.authorized_input_paths = [str(source)]
    tool = ExecutePythonTool()
    assert tool._validate_input_files([str(source)], context) == [str(source)]
    schema = tool.get_function_schema()
    assert 'input_files' in schema['parameters']['properties']
    assert '独立环境' in schema['description']


def test_registry_evidence_file_is_declared_input(tmp_path, monkeypatch):
    """Scenario product files under the data registry are valid declared inputs."""
    registry_root = tmp_path / 'registry'
    evidence_dir = registry_root / 'xuchang_weather_situation' / '20260928_demo'
    evidence_dir.mkdir(parents=True)
    manifest = evidence_dir / 'manifest.json'
    manifest.write_text('{"schema_version": "weather.evidence.v1"}', encoding='utf-8')
    monkeypatch.setattr(
        'app.tools.utility.execute_python_tool.agent_declared_input_roots',
        lambda: [registry_root],
    )
    context = context_for(tmp_path / 'session')
    assert ExecutePythonTool()._validate_input_files([str(manifest)], context) == [str(manifest)]


@pytest.mark.asyncio
async def test_cross_session_registry_file_reads_and_error_self_correction(tmp_path, monkeypatch):
    """Another session's registry data file is readable; rejection explains the policy."""
    registry_root = tmp_path / 'registry'
    other_session_data = registry_root / 'sessions' / 'agent_session_other' / 'data'
    other_session_data.mkdir(parents=True)
    payload = other_session_data / 'air_quality_unified--demo.json'
    payload.write_text('[{"pm25": 42}]', encoding='utf-8')
    monkeypatch.setattr(
        'app.tools.utility.execute_python_tool.agent_declared_input_roots',
        lambda: [registry_root],
    )
    tool = ExecutePythonTool()
    context = context_for(tmp_path / 'session')
    result = await tool.execute(
        context=context, input_files=[str(payload)],
        code="import json\nrows = json.load(open(input_files[0]))\nprint('PM25', rows[0]['pm25'])\n")
    assert result['success'] is True, result
    assert 'PM25 42' in result['data']['output']

    sensitive = tmp_path / 'session' / '.env'
    sensitive.write_text('SECRET=1', encoding='utf-8')
    denied = await tool.execute(
        context=context, input_files=[str(sensitive)], code="raise AssertionError('must not execute')")
    assert denied['success'] is False and denied['error_code'] == 'INVALID_INPUT_FILES'
    assert '敏感文件' in denied['error']


def _guarded_registry(tmp_path, monkeypatch):
    """A registered read-guarded subtree inside the data registry (same mechanism read_file goes through)."""
    from app.utils import path_config

    registry_root = tmp_path / 'registry'
    protected = registry_root / 'protected' / 'round' / 'detail.json'
    protected.parent.mkdir(parents=True)
    protected.write_text('{"paths": ["p1"]}', encoding='utf-8')
    plain = registry_root / 'plain.json'
    plain.write_text('[]', encoding='utf-8')
    monkeypatch.setattr(
        'app.tools.utility.execute_python_tool.agent_declared_input_roots',
        lambda: [registry_root],
    )
    path_config.register_read_guard(
        registry_root / 'protected',
        lambda path, context: bool(getattr(context, 'may_read_protected', False)),
    )
    return protected, plain


def _execution_context(*, may_read_protected):
    return SimpleNamespace(may_read_protected=may_read_protected)


def test_declared_inputs_respect_registered_read_guards(tmp_path, monkeypatch):
    """Declared inputs must pass the same read guards as read_file: no context or a denying guard rejects."""
    from app.utils import path_config

    protected, plain = _guarded_registry(tmp_path, monkeypatch)
    tool = ExecutePythonTool()
    session = context_for(tmp_path / 'session')
    with pytest.raises(ValueError, match='受保护'):
        tool._validate_input_files([str(protected)], session)        # no execution context
    token = path_config.set_current_execution_context(_execution_context(may_read_protected=False))
    try:
        with pytest.raises(ValueError, match='受保护'):
            tool._validate_input_files([str(protected)], session)    # guard denies this context
        assert tool._validate_input_files([str(plain)], session) == [str(plain)]   # outside the guarded subtree
    finally:
        path_config.reset_current_execution_context(token)
    token = path_config.set_current_execution_context(_execution_context(may_read_protected=True))
    try:
        assert tool._validate_input_files([str(protected)], session) == [str(protected)]
    finally:
        path_config.reset_current_execution_context(token)


@pytest.mark.asyncio
async def test_literal_reads_in_code_respect_registered_read_guards(tmp_path, monkeypatch):
    """A literal open() of a guarded file is rejected before the code runs unless the guard admits the context."""
    from app.utils import path_config

    protected, _ = _guarded_registry(tmp_path, monkeypatch)
    tool = ExecutePythonTool()
    session = context_for(tmp_path / 'session')
    code = f"print('READ', open({str(protected)!r}).read())"
    denied = await tool.execute(context=session, input_files=[], code=code)
    assert denied['success'] is False and denied['error_code'] == 'INVALID_INPUT_FILES', denied
    assert '受保护' in denied['error'] and 'READ' not in json.dumps(denied, ensure_ascii=False)
    token = path_config.set_current_execution_context(_execution_context(may_read_protected=True))
    try:
        allowed = await tool.execute(context=session, input_files=[str(protected)], code=code)
    finally:
        path_config.reset_current_execution_context(token)
    assert allowed['success'] is True, allowed
    assert 'READ {"paths": ["p1"]}' in allowed['data']['output']
