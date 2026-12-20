# 静态编写未运行，待 Rin/NAS 在 Windows 运行：
# python -m unittest tests.test_desktop_identity

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


for _module_name in ('win32api', 'win32process', 'win32gui', 'win32con'):
    sys.modules.setdefault(_module_name, MagicMock())

try:
    from module.device.method import desktop_impl as di
except Exception:
    di = None


class DesktopIdentityTestCase(unittest.TestCase):
    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_record_valid(self):
        self.assertFalse(di._desktop_identity_record_valid({}))
        self.assertFalse(di._desktop_identity_record_valid(
            {'exe': '', 'created': 0}))
        self.assertTrue(di._desktop_identity_record_valid(
            {'exe': r'C:\\game\\bin\\onmyoji.exe', 'created': 0}))
        self.assertTrue(di._desktop_identity_record_valid(
            {'exe': '', 'created': 123}))
        self.assertFalse(di._desktop_identity_record_valid({'exe': '  '}))
        self.assertFalse(di._desktop_identity_record_valid({'created': 'abc'}))
        self.assertFalse(di._desktop_identity_record_valid(None))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_format(self):
        self.assertFalse(di._desktop_state_is_new_format({'pid': 1}))
        self.assertTrue(di._desktop_state_is_new_format({'pid': 1, 'exe': ''}))
        self.assertTrue(di._desktop_state_is_new_format({'pid': 1, 'created': 0}))
        self.assertFalse(di._desktop_state_is_new_format({}))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_verdict(self):
        self.assertEqual(
            di._desktop_identity_verdict({}, {}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict({}, {'exe': 'x'}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': '', 'created': 0},
                {'exe': 'x', 'created': 1}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': 'C:/game/onmyoji.exe', 'created': 0},
                {'exe': 'C:/game/onmyoji.exe', 'created': 999}),
            'match')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': 12345, 'created': 111},
                {'exe': 'C:/game/onmyoji.exe', 'created': 222}),
            'mismatch')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe'},
                {'exe': r'C:\\game\\onmyoji.exe'}),
            'match')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe'},
                {'exe': r'C:\\other\\onmyoji.exe'}),
            'mismatch')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe'},
                {'exe': ''}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 123},
                {'exe': '', 'created': 123}),
            'partial')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 123},
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 0}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 123},
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 456}),
            'mismatch')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 123},
                {'exe': '', 'created': 0}),
            'unverifiable')
        # current 侧完全空身份（进程已退出/查询失败）：不得判 match
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 123}, {}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 'abc'},
                {'exe': r'C:\\game\\onmyoji.exe'}),
            'mismatch')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': '', 'created': 'abc'},
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 1}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 1.9},
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 2}),
            'mismatch')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'created': '123'}, {'created': 123}),
            'match')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'created': 123}, {'created': 123}),
            'match')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': '', 'created': 123},
                {'exe': '', 'created': 123}),
            'match')

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_state_identity_matches_new_format(self):
        identity = {'exe': 'C:/game/bin/onmyoji.exe', 'created': 123}

        with patch.object(
                di, '_desktop_process_identity',
                return_value={'exe': r'C:\\game\\bin\\onmyoji.exe',
                              'created': 123}), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value='C:/game/bin/onmyoji.exe'), \
             patch.object(
                 di, 'find_desktop_window_by_pid',
                 side_effect=di.EmulatorNotRunningError):
            self.assertFalse(di._desktop_state_identity_matches(
                {'pid': 7, 'exe': '', 'created': 0}))

        with patch.object(
                di, '_desktop_process_identity',
                return_value=identity), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value='C:/game/bin/onmyoji.exe'), \
             patch.object(
                 di, 'find_desktop_window_by_pid',
                 return_value=0):
            self.assertTrue(di._desktop_state_identity_matches(
                {'pid': 7, 'exe': identity['exe'], 'created': 123}))

        with patch.object(
                di, '_desktop_process_identity',
                return_value={'exe': identity['exe'], 'created': 456}), \
             patch.object(
                 di, 'find_desktop_window_by_pid',
                 return_value=0):
            self.assertFalse(di._desktop_state_identity_matches(
                {'pid': 7, 'exe': identity['exe'], 'created': 123}))

        with patch.object(
                di, '_desktop_process_identity',
                return_value={'exe': identity['exe'], 'created': 0}), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value=identity['exe']), \
             patch.object(
                 di, 'find_desktop_window_by_pid',
                 return_value=1234):
            self.assertTrue(di._desktop_state_identity_matches(
                {'pid': 7, 'exe': identity['exe'], 'created': 123}))

        with patch.object(
                di, '_desktop_process_identity',
                return_value={'exe': identity['exe'], 'created': 0}), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value=identity['exe']), \
             patch.object(
                 di, 'find_desktop_window_by_pid',
                 return_value=0):
            self.assertFalse(di._desktop_state_identity_matches(
                {'pid': 7, 'exe': identity['exe'], 'created': 123}))

        with patch.object(
                di, '_desktop_process_identity',
                return_value={'exe': '', 'created': 0}), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value='C:/game/bin/onmyoji.exe'), \
             patch.object(
                 di, 'find_desktop_window_by_pid',
                 return_value=1234):
            self.assertTrue(di._desktop_state_identity_matches(
                {'pid': 7, 'exe': '', 'created': 0}))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_merge_identity(self):
        self.assertEqual(
            di._desktop_merge_identity(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 0},
                {'exe': r'C:\\other\\onmyoji.exe', 'created': 0}),
            {'exe': r'C:\\game\\onmyoji.exe', 'created': 0})
        self.assertEqual(
            di._desktop_merge_identity(
                {'exe': '', 'created': 123},
                {'exe': '', 'created': 456}),
            {'exe': '', 'created': 123})
        self.assertEqual(
            di._desktop_merge_identity(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 0},
                {'exe': '', 'created': 123}),
            {'exe': r'C:\\game\\onmyoji.exe', 'created': 123})
        valid = {'exe': 'C:/game/onmyoji.exe', 'created': 123}
        self.assertEqual(
            di._desktop_merge_identity(valid, {}),
            valid)
        self.assertEqual(
            di._desktop_merge_identity({}, valid),
            valid)
        self.assertEqual(
            di._desktop_merge_identity(
                {'exe': 'C:/game/onmyoji.exe', 'created': 1},
                {'exe': 'C:/other/onmyoji.exe', 'created': 2}),
            {'exe': 'C:/game/onmyoji.exe', 'created': 1})
        self.assertEqual(
            di._desktop_merge_identity(
                {'exe': 'C:/game/onmyoji.exe', 'created': 1},
                {'exe': 'C:/other/onmyoji.exe', 'created': 1}),
            {'exe': '', 'created': 1})

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_bound_recorded_identity(self):
        obj = di.DesktopWindow.__new__(di.DesktopWindow)
        obj._desktop_spawned_identities = {
            7: {'exe': '', 'created': 0}}
        with patch.object(
                di, 'desktop_read_instance_state',
                return_value={
                    'pid': 7,
                    'exe': 'C:/game/onmyoji.exe',
                    'created': 123}), \
             patch.object(
                 obj, 'desktop_profile_dir',
                 return_value=Path('/tmp/x')):
            self.assertEqual(
                obj._desktop_bound_recorded_identity(7),
                {'exe': 'C:/game/onmyoji.exe', 'created': 123})

        with patch.object(
                di, 'desktop_read_instance_state',
                return_value={}), \
             patch.object(
                 obj, 'desktop_profile_dir',
                 return_value=Path('/tmp/x')):
            self.assertIsNone(obj._desktop_bound_recorded_identity(7))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_spawn_timeout_preserves_identity(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            profile = Path(tmpdir)
            mock_sub = MagicMock()
            mock_sub.CREATE_NEW_PROCESS_GROUP = 0
            mock_sub.Popen.return_value.pid = 4242
            with patch.object(di, 'list_desktop_windows', return_value=[]), \
                 patch.object(di, 'subprocess', mock_sub), \
                 patch.object(di, '_desktop_attach_job', return_value=None), \
                 patch.object(di, '_desktop_terminate_pids', return_value=set()), \
                 patch.object(di, '_desktop_pending_cleanup_records',
                              return_value={}), \
                 patch.object(di, '_desktop_write_pending_cleanup',
                              return_value=True), \
                 patch.object(di, 'desktop_pid_alive', return_value=False), \
                 patch.object(
                     di, '_desktop_process_identity',
                     return_value={
                         'exe': 'C:/game/onmyoji.exe',
                         'created': 1000}), \
                 patch.object(di, '_desktop_process_creation_time',
                              return_value=1000), \
                 patch.object(di, '_desktop_process_image',
                              return_value='C:/game/onmyoji.exe'), \
                 patch.object(di, '_desktop_foreign_owned_pids',
                              return_value=set()), \
                 patch.object(di, '_desktop_foreign_pending_launchers',
                              return_value=set()), \
                 patch.object(
                     di, '_desktop_foreign_pending_launcher_identities',
                     return_value={}):
                result = di.desktop_spawn_client(
                    'C:/game/onmyoji.exe', 'C:/game',
                    profile=profile, timeout=0)
            self.assertIsInstance(result, tuple)
            self.assertEqual(result[0], 0)
            self.assertEqual(result[1], {4242})
            self.assertIsInstance(result[2], dict)
            self.assertFalse((profile / 'oas_launch_pending.json').exists())

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_pending_cleanup_recovery_and_legacy_migration(self):
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.object(di.tempfile, 'gettempdir', return_value=tmpdir), \
             patch.object(di.getpass, 'getuser', return_value='tester'):
            path = Path(tmpdir) / 'oas_pending_cleanup_tester.json'
            path.write_text('not json', encoding='utf-8')
            old_mtime = time.time() - 3600
            os.utime(path, (old_mtime, old_mtime))
            self.assertEqual(di._desktop_pending_cleanup_records(None), {})
            corrupt = Path(
                tmpdir) / f'oas_pending_cleanup_tester.json.corrupt-{int(old_mtime)}'
            self.assertTrue(corrupt.exists())
            self.assertFalse(path.exists())

            path.write_text('not json', encoding='utf-8')
            self.assertIsNone(di._desktop_pending_cleanup_records(None))
            self.assertTrue(path.exists())

            path.unlink()
            legacy = Path(tmpdir) / 'oas_pending_cleanup.json'
            legacy.write_text(json.dumps([{
                'pid': 5,
                'exe': 'C:/game/onmyoji.exe',
                'created': 42,
            }]), encoding='utf-8')
            self.assertEqual(
                di._desktop_pending_cleanup_records(None),
                {5: {'exe': 'C:/game/onmyoji.exe', 'created': 42}})
            self.assertTrue(di._desktop_write_pending_cleanup(
                None, {5: {'exe': 'C:/game/onmyoji.exe', 'created': 42}}))
            self.assertTrue(path.exists())
            self.assertFalse(legacy.exists())

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_pending_cleanup_read_error_is_not_quarantined(self):
        # 瞬时 OSError（PermissionError 等）不是损坏：返回 None 且不隔离文件
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.object(di.tempfile, 'gettempdir', return_value=tmpdir), \
             patch.object(di.getpass, 'getuser', return_value='tester'):
            path = Path(tmpdir) / 'oas_pending_cleanup_tester.json'
            path.write_text('[]', encoding='utf-8')
            old_mtime = time.time() - 3600
            os.utime(path, (old_mtime, old_mtime))
            with patch.object(
                    Path, 'read_text', side_effect=PermissionError):
                self.assertIsNone(di._desktop_pending_cleanup_records(None))
            self.assertTrue(path.exists())
            self.assertEqual(list(Path(tmpdir).glob('*.corrupt-*')), [])

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_pid_descends_from_parent_dead_and_reuse(self):
        def run_descends(pid, ancestors, parents, created, image, **kwargs):
            with patch.object(
                    di, '_desktop_process_parent_pid',
                    side_effect=lambda p: parents.get(p, 0)), \
                 patch.object(
                     di, '_desktop_process_creation_time',
                     side_effect=lambda p: created.get(p, 0)), \
                 patch.object(
                     di, '_desktop_process_image', return_value=image):
                return di._desktop_pid_descends_from(
                    pid, ancestors, **kwargs)

        onmyoji = 'C:/game/onmyoji.exe'
        # 父（祖先）已死：登记创建时间窗口内 + 子 exe 白名单才认领
        self.assertTrue(run_descends(
            20, {10}, {20: 10}, {10: 0, 20: 100}, onmyoji,
            ancestor_created={10: 50}))
        self.assertFalse(run_descends(
            20, {10}, {20: 10}, {10: 0, 20: 100}, 'C:/other/notepad.exe',
            ancestor_created={10: 50}))
        # 父死但 child 早于登记创建时间（超出 1 秒容差）：拒绝
        self.assertFalse(run_descends(
            20, {10}, {20: 10}, {10: 0, 20: 100}, onmyoji,
            ancestor_created={10: 20_000_000}))
        # child 超 30 分钟窗口：拒绝
        self.assertFalse(run_descends(
            20, {10}, {20: 10},
            {10: 0, 20: 50 + 30 * 60 * 10_000_000 + 1}, onmyoji,
            ancestor_created={10: 50}))
        # 父死且无登记创建时间：拒绝
        self.assertFalse(run_descends(
            20, {10}, {20: 10}, {10: 0, 20: 100}, onmyoji))
        # 父创建时间晚于子：PID 复用信号，拒绝认领
        self.assertFalse(run_descends(
            20, {10}, {20: 10}, {10: 200, 20: 100}, onmyoji))
        # 正常父子创建时间序：认领
        self.assertTrue(run_descends(
            20, {10}, {20: 10}, {10: 100, 20: 200}, onmyoji))
        # 父活着但实读创建时间与登记不一致（PID 被兄弟复用）：拒绝
        self.assertFalse(run_descends(
            20, {10}, {20: 10}, {10: 999, 20: 1000}, onmyoji,
            ancestor_created={10: 100}))
        # exclude 含 pid 本身或父：拒绝
        self.assertFalse(run_descends(
            20, {10}, {20: 10}, {10: 100, 20: 200}, onmyoji,
            exclude={20}))
        self.assertFalse(run_descends(
            20, {10}, {20: 10}, {10: 100, 20: 200}, onmyoji,
            exclude={10}))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_pid_descends_from_dead_intermediate_bridge(self):
        def run_descends(recorded):
            parents = {30: 20, 20: 0, 10: 0}
            created = {30: 200, 20: 0, 10: 100}
            with patch.object(
                    di, '_desktop_process_parent_pid',
                    side_effect=lambda p: parents.get(p, 0)), \
                 patch.object(
                     di, '_desktop_process_creation_time',
                     side_effect=lambda p: created.get(p, 0)), \
                 patch.object(
                     di, '_desktop_process_image',
                     return_value='C:/game/onmyoji.exe'):
                return di._desktop_pid_descends_from(
                    30, {10}, ancestor_created={10: 100},
                    recorded=recorded)

        # 中间进程 20 已死（实读父链断裂），凭登记记录桥接到祖先 10
        self.assertTrue(run_descends({20: {'created': 150, 'parent': 10}}))
        # 中间已死且不在 recorded：拒绝
        self.assertFalse(run_descends(None))
        self.assertFalse(run_descends({}))
        # recorded 中间记录缺 parent：拒绝
        self.assertFalse(run_descends({20: {'created': 150, 'parent': 0}}))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_pending_cleanup_file_vanished_returns_empty(self):
        # exists 与 read 之间的删除竞态：FileNotFoundError 按无记录处理
        with tempfile.TemporaryDirectory() as tmpdir, \
             patch.object(di.tempfile, 'gettempdir', return_value=tmpdir), \
             patch.object(di.getpass, 'getuser', return_value='tester'):
            path = Path(tmpdir) / 'oas_pending_cleanup_tester.json'
            path.write_text('[]', encoding='utf-8')
            with patch.object(
                    Path, 'read_text', side_effect=FileNotFoundError):
                self.assertEqual(di._desktop_pending_cleanup_records(None), {})

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_foreign_pending_file_vanished_skips_sibling(self):
        # 兄弟启动登记在 exists 与 read 之间被删：跳过该兄弟，不整体 fail
        with tempfile.TemporaryDirectory() as tmpdir:
            profile = Path(tmpdir) / 'profile_a'
            sibling = Path(tmpdir) / 'profile_b'
            profile.mkdir()
            sibling.mkdir()
            (sibling / 'oas_launch_pending.json').write_text(
                '{}', encoding='utf-8')
            with patch.object(
                    Path, 'read_text', side_effect=FileNotFoundError):
                self.assertEqual(
                    di._desktop_foreign_pending_launcher_identities(profile),
                    {})
                self.assertEqual(
                    di._desktop_foreign_pending_launchers(profile), set())

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_read_instance_state_oserror_is_unconfirmable(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            profile = Path(tmpdir)
            (profile / 'oas_instance.json').write_text(
                '{"pid": 7}', encoding='utf-8')
            with patch.object(
                    Path, 'read_text', side_effect=PermissionError):
                self.assertIsNone(di.desktop_read_instance_state(profile))
            with patch.object(
                    Path, 'read_text', side_effect=FileNotFoundError):
                self.assertEqual(di.desktop_read_instance_state(profile), {})
            self.assertEqual(
                di.desktop_read_instance_state(profile), {'pid': 7})

    def test_state_identity_matches_legacy_format(self):
        with patch.object(
                di, '_desktop_process_image',
                return_value='C:/game/bin/onmyoji.exe'), \
             patch.object(
                 di, 'find_desktop_window_by_pid',
                 return_value=0):
            self.assertTrue(di._desktop_state_identity_matches({'pid': 7}))


if __name__ == '__main__':
    unittest.main()
