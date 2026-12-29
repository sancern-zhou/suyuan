"""报告包 assets 的拷贝须过与 read_file 相同的读取护栏：受保护只读子树不能靠"拷出来再读"绕开。"""
from types import SimpleNamespace

from app.tools.report.report_package.tool import _copy_file_to_dir
from app.utils import path_config


def test_copying_an_asset_respects_registered_read_guards(tmp_path, monkeypatch):
    registry_root = tmp_path / 'registry'
    guarded = registry_root / 'protected' / 'round' / 'detail.json'
    guarded.parent.mkdir(parents=True)
    guarded.write_text('{"paths": []}', encoding='utf-8')
    plain = registry_root / 'plain.json'
    plain.write_text('[]', encoding='utf-8')
    monkeypatch.setattr('app.tools.report.report_package.tool.get_data_registry', lambda: registry_root)
    monkeypatch.setattr('app.utils.path_config.get_data_registry', lambda: registry_root)
    path_config.register_read_guard(
        registry_root / 'protected',
        lambda path, context: bool(getattr(context, 'may_read_protected', False)),
    )
    target = tmp_path / 'report' / 'assets' / 'images'

    assert _copy_file_to_dir(str(plain), target)['success'] is True           # 受保护子树之外不受影响
    denied = _copy_file_to_dir(str(guarded), target)                          # 无执行上下文：拒绝拷出
    assert denied['success'] is False and 'protected' in denied['error']
    assert not (target / 'detail.json').exists()
    token = path_config.set_current_execution_context(SimpleNamespace(may_read_protected=False))
    try:
        assert _copy_file_to_dir(str(guarded), target)['success'] is False    # 护栏拒绝当前上下文
    finally:
        path_config.reset_current_execution_context(token)
    token = path_config.set_current_execution_context(SimpleNamespace(may_read_protected=True))
    try:
        assert _copy_file_to_dir(str(guarded), target)['success'] is True     # 有权上下文才拷得出
    finally:
        path_config.reset_current_execution_context(token)
    assert (target / 'detail.json').read_text(encoding='utf-8') == '{"paths": []}'
