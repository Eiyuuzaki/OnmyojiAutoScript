# This Python file uses the following encoding: utf-8
"""批次 6 离线回归测试：GLM-5.4 独立评审 6 项阻塞修复的契约锁定（不连设备/网络）。"""
import ast
import lzma
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from module.server.config_manager import ConfigManager

REPO_ROOT = Path(__file__).resolve().parents[1]

with patch.object(ConfigManager, 'all_script_files', return_value=[]):
    import server as server_module
    from module.server import script_process as process_module


def read_source(relative_path: str) -> str:
    return (REPO_ROOT / relative_path).read_text(encoding='utf-8')


class ServerBindingContractTests(unittest.TestCase):
    def run_fun(self, deploy_config):
        fake_server = SimpleNamespace(run=Mock())
        with patch.dict(os.environ, {}, clear=False), \
                patch.object(sys, 'argv', ['server.py']), \
                patch.object(server_module.State, 'deploy_config', deploy_config), \
                patch.object(server_module, 'ensure_ocr_server_started'), \
                patch.object(server_module, 'shutdown_ocr_server'), \
                patch.object(server_module, 'create_uvicorn_server', return_value=fake_server) as create:
            server_module.fun(None)
        fake_server.run.assert_called_once_with()
        return create

    def test_lan_binding_without_password_or_key_keeps_0_0_0_0(self):
        config = SimpleNamespace(WebuiHost='0.0.0.0', WebuiPort=22270, Password=None)
        create = self.run_fun(config)
        create.assert_called_once_with('0.0.0.0', 22270)

    def test_invalid_webui_port_falls_back_to_22270(self):
        config = SimpleNamespace(WebuiHost='0.0.0.0', WebuiPort='not-a-port', Password=None)
        create = self.run_fun(config)
        create.assert_called_once_with('0.0.0.0', 22270)

    def test_deploy_config_drops_password_middleware_warning_but_keeps_execute_hardening(self):
        source = read_source('deploy/config.py')
        self.assertNotIn('WARNING: Webui listens on all interfaces', source)
        self.assertNotIn('默认监听全部接口且无密码', source)
        self.assertNotIn('and not self.config.get("Password")', source)
        self.assertIn("if '\\n' in command or '\\r' in command:", source)

    def test_app_unused_password_middleware_imports_removed(self):
        source = read_source('module/server/app.py')
        tree = ast.parse(source)
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
        }
        used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        for name in ('ip_address', 'compare_digest', 'Headers'):
            self.assertNotIn(name, imported)
            self.assertNotIn(name, used)


class OrochiImportTests(unittest.TestCase):
    def test_orochi_task_imports_monotonic(self):
        import tasks.Orochi.script_task as orochi_task
        self.assertTrue(callable(orochi_task.monotonic))
        self.assertIsInstance(orochi_task.monotonic(), float)
        source = read_source('tasks/Orochi/script_task.py')
        self.assertIn('from time import monotonic, sleep', source)


class SchedulerReloadTests(unittest.TestCase):
    def test_script_has_no_del_cached_property_call_and_network_hold_reloads_config(self):
        source = read_source('script.py')
        tree = ast.parse(source)
        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == 'del_cached_property'
        ]
        self.assertEqual(calls, [])
        self.assertRegex(
            source,
            r"if self\._hold_for_network\(task\):\n\s+self\._reload_config\(\)",
        )


class BigGodFridaExtractTests(unittest.TestCase):
    def test_module_imports_shutil_and_extracts_frida_server_to_temp_file(self):
        import tasks.AutoCheckinBigGod.script_task as biggod_task
        self.assertIn('shutil', biggod_task.__dict__)
        self.assertEqual(biggod_task.shutil.__name__, 'shutil')

        payload = b'frida-server-offline-test-payload' * 64
        task = object.__new__(biggod_task.ScriptTask)
        with tempfile.TemporaryDirectory() as temp_dir:
            xz_file = Path(temp_dir) / 'frida-server.xz'
            local_file = Path(temp_dir) / 'frida-server-17.6.2-android-x86_64'
            xz_file.write_bytes(lzma.compress(payload))
            with patch.object(biggod_task, 'FRIDA_SERVER_XZ', str(xz_file)), \
                    patch.object(biggod_task, 'FRIDA_SERVER_LOCAL', str(local_file)):
                self.assertTrue(task._ensure_frida_local())
            self.assertEqual(local_file.read_bytes(), payload)


class ScriptProcessFuncTests(unittest.TestCase):
    @staticmethod
    def fake_script_class(scheduler_state, last_error=None):
        class FakeScript:
            def __init__(self, config_name):
                self.config_name = config_name
                self.state_queue = None
                self.scheduler_state = None
                self.last_error = None

            def loop(self):
                self.scheduler_state = scheduler_state
                self.last_error = last_error

        return FakeScript

    def test_error_state_reports_single_warning_and_exits_minus_one(self):
        state_queue = Mock()
        with patch('script.Script', self.fake_script_class('error', 'boom')), \
                patch.object(process_module.signal, 'signal'), \
                patch.object(process_module.time, 'sleep'), \
                patch('module.logger.set_file_logger'), \
                patch('module.logger.set_func_logger'):
            with self.assertRaises(SystemExit) as context:
                process_module.func('oas1', state_queue, Mock())
        self.assertEqual(context.exception.code, -1)
        state_queue.put.assert_called_once_with({'state': process_module.ScriptState.WARNING})

    def test_stopped_state_returns_without_warning(self):
        state_queue = Mock()
        with patch('script.Script', self.fake_script_class('stopped')), \
                patch.object(process_module.signal, 'signal'), \
                patch.object(process_module.time, 'sleep'), \
                patch('module.logger.set_file_logger'), \
                patch('module.logger.set_func_logger'):
            result = process_module.func('oas1', state_queue, Mock())
        self.assertIsNone(result)
        state_queue.put.assert_not_called()


class GeneralInviteReconciliationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = read_source('tasks/Component/GeneralInvite/general_invite.py')

    def test_both_original_tab_paths_route_through_appear_check(self):
        # main 02339c88b 的两处 FLAG_2_ON 检测（RECENT_FRIEND 与 index==1）
        # 在移植重构中统一收敛到 _switch_friend_tab(tab_index=1)，两处调用点均保留。
        self.assertEqual(self.source.count('self._switch_friend_tab('), 2)
        self.assertNotIn('self.I_FLAG_2_ON.match_mean_color', self.source)
        self.assertIn('self.appear(self.I_FLAG_2_ON)', self.source)
        self.assertIn(
            'if self.I_FLAG_1_ON.match_mean_color(self.device.image, self.I_FLAG_1_ON.mean_color, 10):',
            self.source,
        )

    def test_second_tab_uses_appear_and_first_tab_keeps_mean_color(self):
        from tasks.Component.GeneralInvite.general_invite import GeneralInvite
        import numpy as np

        task = object.__new__(GeneralInvite)
        task.device = SimpleNamespace(image=np.zeros((4, 4, 3), dtype=np.uint8))
        task.screenshot = Mock()
        task.appear = Mock(return_value=True)
        task.click = Mock(return_value=False)
        task.appear_then_click = Mock(return_value=False)
        flag_2 = SimpleNamespace(match_mean_color=Mock(return_value=False))
        task.I_FLAG_2_ON = flag_2
        self.assertTrue(task._switch_friend_tab(1))
        task.appear.assert_called_once_with(flag_2)
        flag_2.match_mean_color.assert_not_called()

        task.appear.reset_mock()
        task.click.reset_mock()
        flag_1 = SimpleNamespace(
            match_mean_color=Mock(side_effect=[False, True]),
            mean_color=(227, 193, 153),
        )
        task.I_FLAG_1_ON = flag_1
        task.I_FLAG_1_OFF = object()
        self.assertTrue(task._switch_friend_tab(0))
        flag_1.match_mean_color.assert_called_with(task.device.image, (227, 193, 153), 10)
        task.click.assert_called_with(task.I_FLAG_1_OFF, interval=1)

    def test_invite_again_default_invite_click_interval_restored(self):
        pattern = re.compile(
            r"logger\.warning\('Invite again: check default invite timeout'\)\s*\n\s*"
            r"return False\s*\n\s*"
            r"if self\.appear_then_click\(self\.I_UI_UNCHECK, interval=1\):"
        )
        self.assertIsNotNone(pattern.search(self.source))
        self.assertIn("if self.appear_then_click(self.I_UI_UNCHECK, interval=3):", self.source)


if __name__ == '__main__':
    unittest.main()
