"""Offline contract tests for PR #1 S-24 adb_push_atomic cleanup."""

from types import SimpleNamespace

import pytest

from adbutils.errors import AdbError
from module.device.connection import Connection


def make_connection(push_error=None, shell_results=None):
    conn = object.__new__(Connection)
    calls = {'push': [], 'shell': []}
    results = list(shell_results or [])

    def push(local, remote):
        calls['push'].append((local, remote))
        if push_error is not None:
            raise push_error
        return b'1 file pushed'

    def shell(cmd, **kwargs):
        calls['shell'].append(cmd)
        if results:
            result = results.pop(0)
            if isinstance(result, BaseException):
                raise result
            return result
        return ''

    conn.adb_push = push
    conn.adb_shell = shell
    return conn, calls


def test_s24_push_failure_cleans_remote_tmp_and_preserves_exception():
    error = AdbError('push failed: permission denied')
    conn, calls = make_connection(push_error=error)

    with pytest.raises(AdbError) as exc:
        conn.adb_push_atomic('/local/scrcpy.jar', '/data/local/tmp/scrcpy-server.jar')

    assert exc.value is error
    assert calls['push'] == [('/local/scrcpy.jar', '/data/local/tmp/scrcpy-server.jar.tmp')]
    assert calls['shell'] == [['rm', '-f', '/data/local/tmp/scrcpy-server.jar.tmp']]


def test_s24_mv_failure_cleans_remote_tmp_and_preserves_exception():
    tmp = '/data/local/tmp/scrcpy-server.jar.tmp'

    # mv 抛异常：清理临时文件并原样保留异常
    error = AdbError('mv denied')
    conn, calls = make_connection(shell_results=[error, ''])
    with pytest.raises(AdbError) as exc:
        conn.adb_push_atomic('/local/scrcpy.jar', '/data/local/tmp/scrcpy-server.jar')
    assert exc.value is error
    assert calls['shell'] == [
        f'mv /data/local/tmp/scrcpy-server.jar.tmp /data/local/tmp/scrcpy-server.jar && echo ADB_PUSH_ATOMIC_OK',
        ['rm', '-f', tmp],
    ]

    # adb shell 不回传退出码：mv 静默失败（输出无成功哨兵）也必须清理并报错
    conn, calls = make_connection(shell_results=['mv: permission denied', ''])
    with pytest.raises(AdbError, match='Failed to move temporary file'):
        conn.adb_push_atomic('/local/scrcpy.jar', '/data/local/tmp/scrcpy-server.jar')
    assert calls['shell'] == [
        f'mv /data/local/tmp/scrcpy-server.jar.tmp /data/local/tmp/scrcpy-server.jar && echo ADB_PUSH_ATOMIC_OK',
        ['rm', '-f', tmp],
    ]

    # 成功路径不清理 tmp，返回空输出（与原 mv 成功输出一致）
    conn, calls = make_connection(shell_results=['ADB_PUSH_ATOMIC_OK'])
    assert conn.adb_push_atomic('/local/scrcpy.jar', '/data/local/tmp/scrcpy-server.jar') == ''
    assert calls['push'] == [('/local/scrcpy.jar', '/data/local/tmp/scrcpy-server.jar.tmp')]
    assert calls['shell'] == [
        'mv /data/local/tmp/scrcpy-server.jar.tmp /data/local/tmp/scrcpy-server.jar && echo ADB_PUSH_ATOMIC_OK',
    ]
