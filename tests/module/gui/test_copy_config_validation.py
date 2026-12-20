"""Offline contract tests for PR #1 S-18 GUI config copy name validation."""

import importlib
import sys
import types

import pytest

from module.server.config_manager import ConfigManager


def load_add_module(monkeypatch):
    """Import GUI Add without PySide6 installed: stub only QtCore pieces used at class creation."""

    class QObject:
        pass

    def Slot(*args, **kwargs):
        return lambda func: func

    class Signal:
        def __init__(self, *args, **kwargs):
            pass

    qtcore = types.ModuleType('PySide6.QtCore')
    qtcore.QObject = QObject
    qtcore.Slot = Slot
    qtcore.Signal = Signal
    pyside = types.ModuleType('PySide6')
    pyside.QtCore = qtcore
    monkeypatch.setitem(sys.modules, 'PySide6', pyside)
    monkeypatch.setitem(sys.modules, 'PySide6.QtCore', qtcore)
    monkeypatch.delitem(sys.modules, 'module.gui.context.add', raising=False)
    return importlib.import_module('module.gui.context.add')


def test_s18_gui_copy_reuses_shared_config_name_validation(tmp_path, monkeypatch):
    work = tmp_path / 'work'
    config_dir = work / 'config'
    config_dir.mkdir(parents=True)
    (config_dir / 'template.json').write_text('{"name": "tpl"}', encoding='utf-8')
    monkeypatch.chdir(work)

    add_mod = load_add_module(monkeypatch)
    add = add_mod.Add()

    add.copy('oas_new')
    created = config_dir / 'oas_new.json'
    assert created.read_text(encoding='utf-8') == '{"name": "tpl"}'

    # 同名已存在时保持独占创建语义，不覆盖已有配置
    created.write_text('{"name": "kept"}', encoding='utf-8')
    add.copy('oas_new')
    assert created.read_text(encoding='utf-8') == '{"name": "kept"}'

    # 服务端同款配置名校验拒绝路径穿越/分隔符/盘符，不产生越界文件
    for bad in ('../escape', 'nested/escape', '..', 'C:escape'):
        add.copy(bad)
        assert not (tmp_path / 'escape.json').exists()
        assert not (work / 'escape.json').exists()
    add.copy('oas_bad_template', '../template')
    assert not (config_dir / 'oas_bad_template.json').exists()

    with pytest.raises(ValueError):
        ConfigManager._config_file_path('../escape')
