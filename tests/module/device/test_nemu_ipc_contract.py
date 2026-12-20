"""Offline contract tests for PR #1 MF-8 NemuIpc constructor error handling."""

import pytest

import module.device.method.nemu_ipc as nemu_mod
from module.device.method.nemu_ipc import NemuIpc


def test_mf8_nemu_ipc_constructor_failure_is_inside_try(monkeypatch):
    """NemuIpcImpl 构造失败必须被 try 捕获，不能在 except 里 close 未绑定对象。"""

    class IncompatibleImpl:
        def __init__(self, **kwargs):
            raise nemu_mod.NemuIpcIncompatible('incompatible')

        def close(self):
            raise AssertionError('close must not be called for failed construction')

    monkeypatch.setattr(nemu_mod, 'NemuIpcImpl', IncompatibleImpl)
    assert NemuIpc._create_nemu_ipc('C:/MuMu', 0) is None

    class KnownErrorImpl:
        def __init__(self, **kwargs):
            raise nemu_mod.NemuIpcError('known error')

        def close(self):
            raise AssertionError('close must not be called for failed construction')

    monkeypatch.setattr(nemu_mod, 'NemuIpcImpl', KnownErrorImpl)
    assert NemuIpc._create_nemu_ipc('C:/MuMu', 0) is None

    class BoomImpl:
        def __init__(self, **kwargs):
            raise RuntimeError('boom')

        def close(self):
            raise AssertionError('close must not be called for failed construction')

    monkeypatch.setattr(nemu_mod, 'NemuIpcImpl', BoomImpl)
    with pytest.raises(RuntimeError, match='boom'):
        NemuIpc._create_nemu_ipc('C:/MuMu', 0)

    closed = []

    class EnterFailImpl:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            raise nemu_mod.NemuIpcError('enter failed')

        def close(self):
            closed.append(True)

    monkeypatch.setattr(nemu_mod, 'NemuIpcImpl', EnterFailImpl)
    assert NemuIpc._create_nemu_ipc('C:/MuMu', 0) is None
    assert closed == [True]

    class OkImpl:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return 'impl'

        def close(self):
            raise AssertionError('close must not be called on success')

    monkeypatch.setattr(nemu_mod, 'NemuIpcImpl', OkImpl)
    assert NemuIpc._create_nemu_ipc('C:/MuMu', 0) == 'impl'
