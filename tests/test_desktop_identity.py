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


T0 = 133_000_000_000_000_000


class _ModuleProxy:
    """模块代理：只替换指定属性，其余委托真实模块。

    patch.object(di.time, 'sleep') 会改全局 time 模块属性、与并行测试
    串扰；改 patch di 内的引用名为代理后，替换只在 di 内可见。
    """

    def __init__(self, real, **overrides):
        object.__setattr__(self, '_real', real)
        object.__setattr__(self, '_overrides', overrides)

    def __getattr__(self, name):
        overrides = object.__getattribute__(self, '_overrides')
        if name in overrides:
            return overrides[name]
        return getattr(object.__getattribute__(self, '_real'), name)


class _FakeWinFunc:
    """假 Win32 导出函数：计数 restype/argtypes 赋值，argtypes 读回 tuple。

    ctypes 读回 argtypes 可能为 tuple；getter 恒返回 tuple 模拟该行为，
    验证守卫的 tuple 规范化下短路成立。
    """

    def __init__(self):
        self._restype = None
        self._argtypes = None
        self.restype_assignments = 0
        self.argtypes_assignments = 0

    @property
    def restype(self):
        return self._restype

    @restype.setter
    def restype(self, value):
        self.restype_assignments += 1
        self._restype = value

    @property
    def argtypes(self):
        if self._argtypes is None:
            return None
        return tuple(self._argtypes)

    @argtypes.setter
    def argtypes(self, value):
        self.argtypes_assignments += 1
        self._argtypes = value


for _module_name in ('win32api', 'win32process', 'win32gui', 'win32con'):
    sys.modules.setdefault(_module_name, MagicMock())

try:
    from module.device.method import desktop_impl as di
except Exception:
    di = None


class DesktopIdentityTestCase(unittest.TestCase):
    def test_desktop_impl_imported(self):
        # 守卫：导入失败必须让测试红，不能靠 skipIf 静默跳过整文件
        self.assertIsNotNone(di)
        self.assertTrue(hasattr(di, 'PROCESSENTRY32W'))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_record_valid(self):
        self.assertFalse(di._desktop_identity_record_valid({}))
        self.assertFalse(di._desktop_identity_record_valid(
            {'exe': '', 'created': 0}))
        self.assertTrue(di._desktop_identity_record_valid(
            {'exe': r'C:\\game\\bin\\onmyoji.exe', 'created': 0}))
        # created 使用 FILETIME 单位；123 是秒/毫秒级误写。
        self.assertFalse(di._desktop_identity_record_valid(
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
                {'exe': 'x', 'created': T0}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': 'C:/game/onmyoji.exe', 'created': 0},
                {'exe': 'C:/game/onmyoji.exe', 'created': T0}),
            'match')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': 12345, 'created': T0},
                {'exe': 'C:/game/onmyoji.exe', 'created': T0 + 10_000_000}),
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
                {'exe': r'C:\\game\\onmyoji.exe', 'created': T0},
                {'exe': '', 'created': T0}),
            'partial')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': T0},
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 0}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': T0},
                {'exe': r'C:\\game\\onmyoji.exe',
                 'created': T0 + 10_000_000}),
            'mismatch')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': T0},
                {'exe': '', 'created': 0}),
            'unverifiable')
        # current 侧完全空身份（进程已退出/查询失败）：不得判 match
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': T0}, {}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 'abc'},
                {'exe': r'C:\\game\\onmyoji.exe'}),
            'mismatch')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': '', 'created': 'abc'},
                {'exe': r'C:\\game\\onmyoji.exe', 'created': T0}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 1.9},
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 2}),
            'mismatch')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'created': '123'}, {'created': 123}),
            'unverifiable')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'created': str(T0)}, {'created': T0}),
            'match')
        self.assertEqual(
            di._desktop_identity_verdict(
                {'exe': '', 'created': T0},
                {'exe': '', 'created': T0}),
            'match')

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_state_identity_matches_new_format(self):
        identity = {'exe': 'C:/game/bin/onmyoji.exe', 'created': T0}

        with patch.object(
                di, '_desktop_process_identity',
                return_value={'exe': r'C:\\game\\bin\\onmyoji.exe',
                              'created': T0}), \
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
                {'pid': 7, 'exe': identity['exe'], 'created': T0}))

        with patch.object(
                di, '_desktop_process_identity',
                return_value={'exe': identity['exe'],
                              'created': T0 + 10_000_000}), \
             patch.object(
                 di, 'find_desktop_window_by_pid',
                 return_value=0):
            self.assertFalse(di._desktop_state_identity_matches(
                {'pid': 7, 'exe': identity['exe'], 'created': T0}))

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
                {'pid': 7, 'exe': identity['exe'], 'created': T0}))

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
                {'pid': 7, 'exe': identity['exe'], 'created': T0}))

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
                {'exe': '', 'created': T0},
                {'exe': '', 'created': T0 + 10_000_000}),
            {'exe': '', 'created': T0})
        self.assertEqual(
            di._desktop_merge_identity(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 0},
                {'exe': '', 'created': T0}),
            {'exe': r'C:\\game\\onmyoji.exe', 'created': T0})
        valid = {'exe': 'C:/game/onmyoji.exe', 'created': T0}
        self.assertEqual(
            di._desktop_merge_identity(valid, {}),
            valid)
        self.assertEqual(
            di._desktop_merge_identity({}, valid),
            valid)
        self.assertEqual(
            di._desktop_merge_identity(
                {'exe': 'C:/game/onmyoji.exe', 'created': T0},
                {'exe': 'C:/other/onmyoji.exe',
                 'created': T0 + 10_000_000}),
            {'exe': 'C:/game/onmyoji.exe', 'created': T0})
        self.assertEqual(
            di._desktop_merge_identity(
                {'exe': 'C:/game/onmyoji.exe', 'created': T0},
                {'exe': 'C:/other/onmyoji.exe', 'created': T0}),
            {'exe': '', 'created': T0})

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
                    'created': T0}), \
             patch.object(
                 obj, 'desktop_profile_dir',
                 return_value=Path('/tmp/x')):
            self.assertEqual(
                obj._desktop_bound_recorded_identity(7),
                {'exe': 'C:/game/onmyoji.exe', 'created': T0})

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
                         'created': T0}), \
                 patch.object(di, '_desktop_process_creation_time',
                              return_value=T0), \
                 patch.object(di, '_desktop_process_image',
                              return_value='C:/game/onmyoji.exe'), \
                 patch.object(di, '_desktop_foreign_owned_pids',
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
                'created': T0,
            }]), encoding='utf-8')
            self.assertEqual(
                di._desktop_pending_cleanup_records(None),
                {5: {'exe': 'C:/game/onmyoji.exe', 'created': T0}})
            self.assertTrue(di._desktop_write_pending_cleanup(
                None, {5: {'exe': 'C:/game/onmyoji.exe', 'created': T0}}))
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
            20, {10}, {20: 10}, {10: 0, 20: T0 + 10_000_000}, onmyoji,
            ancestor_created={10: T0}))
        self.assertFalse(run_descends(
            20, {10}, {20: 10},
            {10: 0, 20: T0 + 10_000_000}, 'C:/other/notepad.exe',
            ancestor_created={10: T0}))
        # 父死但 child 早于登记创建时间（超出 1 秒容差）：拒绝
        self.assertFalse(run_descends(
            20, {10}, {20: 10}, {10: 0, 20: T0}, onmyoji,
            ancestor_created={10: T0 + 20_000_000}))
        # child 超 30 分钟窗口：拒绝
        self.assertFalse(run_descends(
            20, {10}, {20: 10},
            {10: 0, 20: T0 + 30 * 60 * 10_000_000 + 1}, onmyoji,
            ancestor_created={10: T0}))
        # 父死且无登记创建时间：拒绝
        self.assertFalse(run_descends(
            20, {10}, {20: 10}, {10: 0, 20: T0 + 10_000_000}, onmyoji))
        # 父创建时间晚于子：PID 复用信号，拒绝认领
        self.assertFalse(run_descends(
            20, {10}, {20: 10},
            {10: T0 + 10_000_000, 20: T0}, onmyoji))
        # 正常父子创建时间序：认领
        self.assertTrue(run_descends(
            20, {10}, {20: 10},
            {10: T0, 20: T0 + 10_000_000}, onmyoji))
        # 父活着但实读创建时间与登记不一致（PID 被兄弟复用）：拒绝
        self.assertFalse(run_descends(
            20, {10}, {20: 10},
            {10: T0 + 10_000_000, 20: T0 + 20_000_000}, onmyoji,
            ancestor_created={10: T0}))
        # exclude 含 pid 本身或父：拒绝
        self.assertFalse(run_descends(
            20, {10}, {20: 10},
            {10: T0, 20: T0 + 10_000_000}, onmyoji,
            exclude={20}))
        self.assertFalse(run_descends(
            20, {10}, {20: 10},
            {10: T0, 20: T0 + 10_000_000}, onmyoji,
            exclude={10}))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_pid_descends_from_dead_intermediate_bridge(self):
        def run_descends(recorded):
            parents = {30: 20, 20: 0, 10: 0}
            created = {30: T0 + 10_000_000, 20: 0, 10: T0}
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
                    30, {10}, ancestor_created={10: T0},
                    recorded=recorded)

        # 中间进程 20 已死（实读父链断裂），凭登记记录桥接到祖先 10
        self.assertTrue(run_descends({
            20: {'created': T0 + 5_000_000, 'parent': 10}}))
        # 中间已死且不在 recorded：拒绝
        self.assertFalse(run_descends(None))
        self.assertFalse(run_descends({}))
        # recorded 中间记录缺 parent：拒绝
        self.assertFalse(run_descends({
            20: {'created': T0 + 5_000_000, 'parent': 0}}))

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

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_dead_intermediate_and_dead_root(self):
        parents = {100: 200, 200: 0, 300: 0}
        created = {
            100: T0 + 20_000_000,
            200: 0,
            300: 0,
        }
        recorded = {
            200: {'created': T0 + 10_000_000, 'parent': 300},
        }
        with patch.object(
                di, '_desktop_process_parent_pid',
                side_effect=lambda p: parents.get(p, 0)), \
             patch.object(
                 di, '_desktop_process_creation_time',
                 side_effect=lambda p: created.get(p, 0)), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value='C:/game/onmyoji.exe'):
            self.assertTrue(di._desktop_pid_descends_from(
                100, {300}, ancestor_created={300: T0},
                recorded=recorded))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_two_dead_intermediates(self):
        parents = {100: 200, 200: 0, 250: 0, 300: 0}
        created = {
            100: T0 + 30_000_000,
            200: 0,
            250: 0,
            300: T0,
        }
        recorded = {
            200: {'created': T0 + 20_000_000, 'parent': 250},
            250: {'created': T0 + 10_000_000, 'parent': 300},
        }
        with patch.object(
                di, '_desktop_process_parent_pid',
                side_effect=lambda p: parents.get(p, 0)), \
             patch.object(
                 di, '_desktop_process_creation_time',
                 side_effect=lambda p: created.get(p, 0)), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value='C:/game/onmyoji.exe'):
            self.assertTrue(di._desktop_pid_descends_from(
                100, {300}, ancestor_created={300: T0},
                recorded=recorded))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_unobserved_intermediate_polarity(self):
        parents = {100: 200, 200: 0}
        created = {100: T0 + 10_000_000, 200: 0}

        def run_descends(**kwargs):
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
                    100, {300}, recorded={}, **kwargs)

        self.assertFalse(run_descends())
        self.assertTrue(run_descends(unknown_result=True))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_unknown_result_polarity(self):
        def run_descends(parents, created, **kwargs):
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
                    100, {300}, **kwargs)

        child_created = T0 + 30 * 60 * 10_000_000 + 1
        parents = {100: 300}
        created = {100: child_created, 300: 0}
        self.assertFalse(run_descends(
            parents, created, ancestor_created={300: T0}))
        self.assertTrue(run_descends(
            parents, created, ancestor_created={300: T0},
            unknown_result=True))

        parents = {100: 200, 200: 300}
        created = {100: T0 + 10_000_000, 200: T0, 300: T0}
        self.assertFalse(run_descends(
            parents, created, ancestor_created={300: T0}, exclude={200}))
        self.assertFalse(run_descends(
            parents, created, ancestor_created={300: T0}, exclude={200},
            unknown_result=True))

        parents = {100: 300}
        created = {100: T0 + 10_000_000, 300: T0 + 5_000_000}
        self.assertFalse(run_descends(
            parents, created, ancestor_created={300: T0}))
        self.assertFalse(run_descends(
            parents, created, ancestor_created={300: T0},
            unknown_result=True))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_whitelist_leaf_only(self):
        # 死中间进程的父查询返回 None（OpenProcess 失败），登记记录是
        # 其唯一桥接通道；mock 用真实语义而非 0
        parents = {100: 200, 200: None, 300: 0}
        created = {
            100: T0 + 20_000_000,
            200: 0,
            300: 0,
        }
        recorded = {
            200: {'created': T0 + 10_000_000, 'parent': 300},
        }

        def run_descends(image, **kwargs):
            with patch.object(
                    di, '_desktop_process_parent_pid',
                    side_effect=lambda p: parents.get(p, 0)), \
                 patch.object(
                     di, '_desktop_process_creation_time',
                     side_effect=lambda p: created.get(p, 0)), \
                 patch.object(
                     di, '_desktop_process_image',
                     side_effect=lambda p: image.get(p, '')):
                return di._desktop_pid_descends_from(
                    100, {300}, ancestor_created={300: T0},
                    recorded=recorded, **kwargs)

        self.assertTrue(run_descends({
            100: 'C:/game/onmyoji.exe',
            200: 'C:/other/notepad.exe',
        }))
        self.assertFalse(run_descends({100: ''}))
        self.assertTrue(run_descends({100: ''}, unknown_result=True))
        self.assertFalse(run_descends({
            100: 'C:/other/notepad.exe',
        }))
        self.assertFalse(run_descends({
            100: 'C:/other/notepad.exe',
        }, unknown_result=True))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_no_hit_returns_false_under_unknown_true(self):
        def run(parents, created, ancestors, **kwargs):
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
                    100, ancestors, recorded={}, unknown_result=True,
                    **kwargs)

        # 空祖先集：没命中而非证据缺口
        self.assertFalse(run({}, {}, set()))
        self.assertFalse(run({}, {}, None))
        # 自然根：200 活着且创建时间一致，父查询为 0 终止
        self.assertFalse(run(
            {100: 200, 200: 0},
            {100: T0 + 10_000_000, 200: T0},
            {300}))
        # pending 非空但属别的树
        self.assertFalse(run(
            {100: 200, 200: 4, 4: 0},
            {100: T0 + 20_000_000, 200: T0 + 10_000_000, 4: T0},
            {300}))
        # 耗尽 max_hops 且无证据缺口：已知漏判（S-B 取舍，宁可漏判不全排除）
        self.assertFalse(run(
            {100: 200, 200: 300, 300: 400, 400: 500, 500: 600, 600: 0},
            {100: T0 + 50_000_000, 200: T0 + 40_000_000,
             300: T0 + 30_000_000, 400: T0 + 20_000_000,
             500: T0 + 10_000_000, 600: T0},
            {600}, max_hops=4))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_evidence_gap_returns_unknown_true(self):
        def run(parents, created, ancestors, **kwargs):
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
                    100, ancestors, recorded={}, **kwargs)

        # 父查询失败（mock 返回 None）：证据缺口，排除型 True/认领型 False
        self.assertTrue(run(
            {100: None}, {100: T0 + 10_000_000}, {300},
            unknown_result=True))
        self.assertFalse(run(
            {100: None}, {100: T0 + 10_000_000}, {300}))
        # 父查询成功确认无父（0）且无桥接：自然终止，两种极性均 False
        self.assertFalse(run(
            {100: 0}, {100: T0 + 10_000_000}, {300},
            unknown_result=True))
        self.assertFalse(run(
            {100: 0}, {100: T0 + 10_000_000}, {300}))
        # 死中间进程无登记记录：证据缺口（父查询 mock 用真实死进程
        # 语义 None；此处 parent_created<=0 分支先行判缺口）
        self.assertTrue(run(
            {100: 200, 200: None},
            {100: T0 + 10_000_000, 200: 0}, {300},
            unknown_result=True))
        self.assertFalse(run(
            {100: 200, 200: None},
            {100: T0 + 10_000_000, 200: 0}, {300}))
        # 父活着但子创建时间读不到：证据缺口
        self.assertTrue(run(
            {100: 200}, {100: 0, 200: T0}, {300},
            unknown_result=True))
        self.assertFalse(run(
            {100: 200}, {100: 0, 200: T0}, {300}))
        # 父链成环：两进程创建时间相等使每跳时间序均不触发复用 False，
        # 第三跳 parent=200 命中 seen 触发证据缺口
        self.assertTrue(run(
            {100: 200, 200: 100},
            {100: T0 + 10_000_000, 200: T0 + 10_000_000}, {300},
            unknown_result=True))
        self.assertFalse(run(
            {100: 200, 200: 100},
            {100: T0 + 10_000_000, 200: T0 + 10_000_000}, {300}))
        # ancestors=None 归「空」：没命中，两种极性均 False
        self.assertFalse(run(
            {100: 200}, {100: T0 + 10_000_000, 200: T0}, None,
            unknown_result=True))
        self.assertFalse(run(
            {100: 200}, {100: T0 + 10_000_000, 200: T0}, None))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_dead_intermediate_bridge(self):
        # 死中间进程父查询返回 None，凭登记记录桥接继续上溯：
        # 桥接父命中祖先 True；桥接父为非祖先且其父链终止 False
        def run(bridge_parent, unknown_result=False):
            parents = {100: 200, 200: None, 300: 0, 400: 0}
            created = {
                100: T0 + 20_000_000, 200: 0,
                300: T0, 400: T0 + 5_000_000,
            }
            recorded = {
                200: {'created': T0 + 10_000_000, 'parent': bridge_parent},
            }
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
                    100, {300}, ancestor_created={300: T0},
                    recorded=recorded, unknown_result=unknown_result)

        self.assertTrue(run(300))
        self.assertFalse(run(400))
        self.assertFalse(run(400, unknown_result=True))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_parent_query_failure_bridges_recorded(self):
        # 高权限/受保护进程父查询返回 None，快照登记记录可桥接补证
        with patch.object(
                di, '_desktop_process_parent_pid',
                side_effect=lambda p: None if p == 100 else 0), \
             patch.object(
                 di, '_desktop_process_creation_time',
                 side_effect=lambda p: {
                     100: T0 + 10_000_000, 300: T0}.get(p, 0)), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value='C:/game/onmyoji.exe'):
            self.assertTrue(di._desktop_pid_descends_from(
                100, {300}, ancestor_created={300: T0},
                recorded={
                    100: {'created': T0 + 10_000_000, 'parent': 300},
                }))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_system_pid4_is_endpoint(self):
        # 父链到达 System（pid 4）即自然终止，两种极性均 False，
        # 不因 pid 4 父查询失败（None）误判证据缺口
        parents = {100: 200, 200: 4, 4: None}
        created = {100: T0 + 20_000_000, 200: T0 + 10_000_000, 4: 0}
        with patch.object(
                di, '_desktop_process_parent_pid',
                side_effect=lambda p: parents.get(p, 0)), \
             patch.object(
                 di, '_desktop_process_creation_time',
                 side_effect=lambda p: created.get(p, 0)):
            self.assertFalse(di._desktop_pid_descends_from(
                100, {300}, ancestor_created={300: T0}))
            self.assertFalse(di._desktop_pid_descends_from(
                100, {300}, ancestor_created={300: T0},
                unknown_result=True))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_query_failure_without_record_is_unknown(self):
        # 父查询失败（None）且创建时间可读、无登记记录可桥接 = 证据缺口
        with patch.object(
                di, '_desktop_process_parent_pid',
                side_effect=lambda p: None if p == 100 else 0), \
             patch.object(
                 di, '_desktop_process_creation_time',
                 side_effect=lambda p: {
                     100: T0 + 10_000_000, 300: T0}.get(p, 0)), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value='C:/game/onmyoji.exe'):
            self.assertTrue(di._desktop_pid_descends_from(
                100, {300}, ancestor_created={300: T0},
                unknown_result=True))
            self.assertFalse(di._desktop_pid_descends_from(
                100, {300}, ancestor_created={300: T0}))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_query_failure_bridge_parent_nonpositive_is_unknown(self):
        # 有登记记录但桥接父 ≤0：查询失败下无法确认链路终止，判证据缺口
        with patch.object(
                di, '_desktop_process_parent_pid',
                side_effect=lambda p: None if p == 100 else 0), \
             patch.object(
                 di, '_desktop_process_creation_time',
                 side_effect=lambda p: {
                     100: T0 + 10_000_000, 300: T0}.get(p, 0)), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value='C:/game/onmyoji.exe'):
            for bridge_parent in (0, -5):
                self.assertTrue(di._desktop_pid_descends_from(
                    100, {300}, ancestor_created={300: T0},
                    recorded={
                        100: {'created': T0 + 10_000_000,
                              'parent': bridge_parent},
                    },
                    unknown_result=True))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_descends_bridge_record_type_defense(self):
        # 桥接记录字段类型防御：字符串父 PID 可桥接，None/非数字不抛
        # 异常判证据缺口；桥接 created 窗口不一致（PID 复用嫌疑）判缺口
        created = {100: T0 + 10_000_000, 300: T0}
        with patch.object(
                di, '_desktop_process_parent_pid',
                side_effect=lambda p: None if p == 100 else 0), \
             patch.object(
                 di, '_desktop_process_creation_time',
                 side_effect=lambda p: created.get(p, 0)), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value='C:/game/onmyoji.exe'):
            self.assertTrue(di._desktop_pid_descends_from(
                100, {300}, ancestor_created={300: T0},
                recorded={
                    100: {'created': T0 + 10_000_000, 'parent': '300'},
                }))
            for bad_parent in (None, 'abc'):
                self.assertTrue(di._desktop_pid_descends_from(
                    100, {300}, ancestor_created={300: T0},
                    recorded={
                        100: {'created': T0 + 10_000_000,
                              'parent': bad_parent},
                    },
                    unknown_result=True))
                # 桥接父非法属证据缺口（返回 unknown_result）：上方
                # assertTrue 已钉 True 极性，此处显式传 False 钉
                # False 极性，不靠默认值
                self.assertFalse(di._desktop_pid_descends_from(
                    100, {300}, ancestor_created={300: T0},
                    recorded={
                        100: {'created': T0 + 10_000_000,
                              'parent': bad_parent},
                    }, unknown_result=False))
            # 子创建时间远超桥接记录窗口：记录属上一代 PID，不桥接
            created[100] = T0 + 20_000_000_000
            self.assertTrue(di._desktop_pid_descends_from(
                100, {300}, ancestor_created={300: T0},
                recorded={100: {'created': T0, 'parent': 300}},
                unknown_result=True))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_snapshot_success_and_failure(self):
        import ctypes
        from types import SimpleNamespace

        def function(func):
            func.restype = None
            func.argtypes = None
            return func

        records = [(100, 200), (200, 300)]
        index = {'value': 0}

        def first(_handle, ptr):
            entry = ctypes.cast(
                ptr, ctypes.POINTER(di.PROCESSENTRY32W)).contents
            entry.th32ProcessID, entry.th32ParentProcessID = records[0]
            index['value'] = 1
            return True

        def next_entry(_handle, ptr):
            if index['value'] >= len(records):
                return False
            entry = ctypes.cast(
                ptr, ctypes.POINTER(di.PROCESSENTRY32W)).contents
            entry.th32ProcessID, entry.th32ParentProcessID = \
                records[index['value']]
            index['value'] += 1
            return True

        kernel32 = SimpleNamespace(
            CreateToolhelp32Snapshot=function(lambda *a: 12345),
            Process32FirstW=function(first),
            Process32NextW=function(next_entry))
        with patch.object(
                di, '_win_kernel32', return_value=kernel32):
            self.assertEqual(
                di._desktop_process_table_snapshot(),
                {100: 200, 200: 300})

        failed_kernel32 = SimpleNamespace(
            CreateToolhelp32Snapshot=function(lambda *a: 0),
            Process32FirstW=function(first),
            Process32NextW=function(next_entry))
        with patch.object(
                di, '_win_kernel32', return_value=failed_kernel32), \
             patch.object(di, '_desktop_warn_throttled') as warn:
            self.assertEqual(di._desktop_process_table_snapshot(), {})
            self.assertTrue(any(
                call.args and call.args[0] == 'desktop-snapshot-failed'
                for call in warn.call_args_list))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_refresh_observed(self):
        observed = {}
        created = {1: 100, 2: 100, 3: 200, 5: 0}
        with patch.object(
                di, '_desktop_process_creation_time',
                side_effect=lambda pid: created.get(pid, 0)):
            # 新 pid 建记录，返回同一 dict
            self.assertIs(
                di._desktop_refresh_observed(observed, {1: 10}), observed)
            self.assertEqual(observed[1], {'parent': 10, 'created': 100})
            # 同父同 created 不变
            di._desktop_refresh_observed(observed, {1: 10, 2: 20})
            self.assertEqual(observed[2], {'parent': 20, 'created': 100})
            # 同父 created 变化：PID 复用，记录重置为新 created
            created[2] = 150
            di._desktop_refresh_observed(observed, {1: 10, 2: 20})
            self.assertEqual(observed[2], {'parent': 20, 'created': 150})
            # 父变化：记录重置
            di._desktop_refresh_observed(observed, {1: 11, 2: 20, 3: 30})
            self.assertEqual(observed[1], {'parent': 11, 'created': 100})
            self.assertEqual(observed[3], {'parent': 30, 'created': 200})
            # 采样读不到（0）：建记录 created=0，之后采样恢复则补上
            di._desktop_refresh_observed(observed, {5: 50})
            self.assertEqual(observed[5], {'parent': 50, 'created': 0})
            created[5] = 500
            di._desktop_refresh_observed(observed, {5: 50})
            self.assertEqual(observed[5], {'parent': 50, 'created': 500})
            # 采样再次读不到：保留旧 created
            created[5] = 0
            di._desktop_refresh_observed(observed, {5: 50})
            self.assertEqual(observed[5], {'parent': 50, 'created': 500})
            # 快照消失的 pid 记录保留（死中间进程桥接靠它）
            di._desktop_refresh_observed(observed, {})
            self.assertIn(1, observed)

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_write_instance_state_preserves_spawned_when_unconfirmable(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            profile = Path(tmpdir)
            path = profile / 'oas_instance.json'
            original = (
                '{"pid": 7, "spawned": [{"pid": 8, "exe": "x", '
                '"created": 133000000000000000}]}')
            path.write_text(original, encoding='utf-8')
            with patch.object(
                    di, 'desktop_read_instance_state', return_value=None), \
                 patch.object(
                     di, 'time', _ModuleProxy(time, sleep=MagicMock())):
                result = di.desktop_write_instance_state(
                    profile, 9, spawned=None)
            self.assertFalse(result)
            self.assertEqual(path.read_text(encoding='utf-8'), original)

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_write_instance_state_retries_transient_read(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            profile = Path(tmpdir)
            path = profile / 'oas_instance.json'
            state = {
                'pid': 7,
                'spawned': [{
                    'pid': 8, 'exe': 'x',
                    'created': 133000000000000000,
                }],
            }
            # 首次读瞬时失败、重读成功：写入成功且 spawned 记录保留
            sleep = MagicMock()
            with patch.object(
                    di, 'desktop_read_instance_state',
                    side_effect=[None, state]), \
                 patch.object(
                     di, '_desktop_process_identity',
                     return_value={'exe': '', 'created': 0}), \
                 patch.object(di, 'time', _ModuleProxy(time, sleep=sleep)):
                result = di.desktop_write_instance_state(
                    profile, 9, spawned=None)
            self.assertTrue(result)
            sleep.assert_called_once_with(0.2)
            written = json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(written['pid'], 9)
            self.assertEqual(written['spawned'], state['spawned'])

            # 重读仍失败：重试后放弃，不覆盖既有文件
            sleep = MagicMock()
            with patch.object(
                    di, 'desktop_read_instance_state',
                    side_effect=[None, None]), \
                 patch.object(
                     di, '_desktop_process_identity',
                     return_value={'exe': '', 'created': 0}), \
                 patch.object(di, 'time', _ModuleProxy(time, sleep=sleep)):
                result = di.desktop_write_instance_state(
                    profile, 9, spawned=None)
            self.assertFalse(result)
            sleep.assert_called_once_with(0.2)

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_write_pending_cleanup_retries_transient_oserror(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            profile = Path(tmpdir)
            real_replace = os.replace
            calls = {'n': 0}

            def flaky_replace(src, dst):
                calls['n'] += 1
                if calls['n'] == 1:
                    raise PermissionError('sharing violation')
                return real_replace(src, dst)

            sleep = MagicMock()
            with patch.object(
                    di, 'os', _ModuleProxy(os, replace=flaky_replace)), \
                 patch.object(di, 'time', _ModuleProxy(time, sleep=sleep)):
                result = di._desktop_write_pending_cleanup(
                    profile,
                    {8: {'exe': 'x', 'created': 133000000000000000}})
            self.assertTrue(result)
            sleep.assert_called_once_with(0.2)
            records = di._desktop_pending_cleanup_records(profile)
            self.assertIn(8, records)

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_process_parent_pid_windll_paths(self):
        from types import SimpleNamespace

        close_calls = []
        open_result = [0]
        query_result = [0xC0000008]
        parent_value = [0]

        def open_process(*args):
            return open_result[0]

        def close_handle(handle):
            close_calls.append(handle)
            return 1

        def query_information_process(
                handle, info_class, info, length, return_length):
            slots = di.ctypes.cast(
                info, di.ctypes.POINTER(di.ctypes.c_void_p))
            # InheritedFromUniqueProcessId 为第 6 个指针槽
            slots[5] = parent_value[0]
            return query_result[0]

        kernel32 = SimpleNamespace(
            OpenProcess=open_process,
            CloseHandle=close_handle)
        ntdll = SimpleNamespace(
            NtQueryInformationProcess=query_information_process)

        # pid<=0 与 pid 4（System 终点）不依赖 windll
        self.assertEqual(di._desktop_process_parent_pid(0), 0)
        self.assertEqual(di._desktop_process_parent_pid(-1), 0)
        self.assertEqual(di._desktop_process_parent_pid(4), 0)

        with patch.object(
                di, '_win_kernel32', return_value=kernel32), \
             patch.object(
                 di, '_win_ntdll', return_value=ntdll), \
             patch.object(
                 di, '_win_get_last_error', return_value=5):
            # OpenProcess 失败：查询失败 None
            self.assertIsNone(di._desktop_process_parent_pid(100))
            # NtQuery 失败：None 且句柄被关闭
            open_result[0] = 12345
            self.assertIsNone(di._desktop_process_parent_pid(100))
            self.assertEqual(close_calls, [12345])
            # 查询成功且无父：0；成功且有父：父 PID
            query_result[0] = 0
            parent_value[0] = 0
            self.assertEqual(di._desktop_process_parent_pid(100), 0)
            parent_value[0] = 123
            self.assertEqual(di._desktop_process_parent_pid(100), 123)

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_write_instance_state_retries_transient_write(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            profile = Path(tmpdir)
            path = profile / 'oas_instance.json'
            real_replace = os.replace
            replace_calls = []

            def flaky_replace(src, dst):
                replace_calls.append((src, dst))
                if len(replace_calls) == 1:
                    raise PermissionError('sharing violation')
                return real_replace(src, dst)

            # 写盘首次 PermissionError、重试成功
            sleep = MagicMock()
            with patch.object(
                    di, '_desktop_process_identity',
                    return_value={'exe': '', 'created': 0}), \
                 patch.object(
                     di, 'os', _ModuleProxy(os, replace=flaky_replace)), \
                 patch.object(di, 'time', _ModuleProxy(time, sleep=sleep)):
                self.assertTrue(di.desktop_write_instance_state(
                    profile, 9, spawned=[]))
                sleep.assert_called_once_with(0.2)
            self.assertEqual(
                json.loads(path.read_text(encoding='utf-8'))['pid'], 9)

            # 两次 PermissionError：重试后放弃
            replace_calls.clear()

            def always_fails(src, dst):
                replace_calls.append((src, dst))
                raise PermissionError('persistent')

            sleep = MagicMock()
            with patch.object(
                    di, '_desktop_process_identity',
                    return_value={'exe': '', 'created': 0}), \
                 patch.object(
                     di, 'os', _ModuleProxy(os, replace=always_fails)), \
                 patch.object(di, 'time', _ModuleProxy(time, sleep=sleep)):
                self.assertFalse(di.desktop_write_instance_state(
                    profile, 9, spawned=[]))
                sleep.assert_called_once_with(0.2)
                self.assertEqual(len(replace_calls), 2)

            # 非 OSError 不重试：不 sleep 直接失败
            sleep = MagicMock()
            with patch.object(
                    di, '_desktop_process_identity',
                    return_value={'exe': '', 'created': 0}), \
                 patch.object(Path, 'write_text',
                              side_effect=TypeError('boom')), \
                 patch.object(di, 'time', _ModuleProxy(time, sleep=sleep)):
                self.assertFalse(di.desktop_write_instance_state(
                    profile, 9, spawned=[]))
                sleep.assert_not_called()

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_write_state_and_clear_pending_gates_clear(self):
        profile = object()
        with patch.object(
                di, '_desktop_write_state_or_log', return_value=True), \
             patch.object(di, '_desktop_clear_launch_pending') as clear, \
             patch.object(di.logger, 'warning') as warning:
            self.assertTrue(di._desktop_write_state_and_clear_pending(
                profile, 9, '测试场景'))
            clear.assert_called_once_with(profile)
            warning.assert_not_called()
        with patch.object(
                di, '_desktop_write_state_or_log', return_value=False), \
             patch.object(di, '_desktop_clear_launch_pending') as clear, \
             patch.object(di.logger, 'warning') as warning:
            self.assertFalse(di._desktop_write_state_and_clear_pending(
                profile, 9, '测试场景'))
            clear.assert_not_called()
            # 失败本身已由 _desktop_write_state_or_log 的 error 留痕，
            # 此处只报保留登记的后果，不得重复失败措辞
            warning.assert_called_once()
            warning_text = ' '.join(
                str(arg) for arg in warning.call_args.args)
            self.assertIn('保留启动登记', warning_text)
            self.assertNotIn('状态落盘失败', warning_text)

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_note_read_oserror_throttles_after_three(self):
        from types import SimpleNamespace

        old_counts = dict(di._DESKTOP_READ_OSError_COUNTS)
        old_error_times = dict(di._DESKTOP_ERROR_TIMES)
        old_warn_times = dict(di._DESKTOP_WARN_TIMES)
        di._DESKTOP_READ_OSError_COUNTS.clear()
        di._DESKTOP_ERROR_TIMES.clear()
        di._DESKTOP_WARN_TIMES.clear()
        clock = {'now': 1000.0}
        fake_time = SimpleNamespace(
            monotonic=lambda: clock['now'], sleep=lambda s: None)
        try:
            with patch.object(di, 'time', fake_time), \
                 patch.object(di.logger, 'error') as error, \
                 patch.object(di.logger, 'warning') as warning:
                results = [
                    di._desktop_note_read_oserror('p', OSError('x'))
                    for _ in range(5)
                ]
                self.assertEqual(results, [1, 2, 3, 4, 5])
                # count==3 直发 1 条 + count==4 限频首发 1 条；
                # count==5 在 600 秒窗内被限频
                self.assertEqual(error.call_count, 2)
                # count 1、2 同 key warning 限频只发 1 条
                self.assertEqual(warning.call_count, 1)
                clock['now'] += 601
                self.assertEqual(
                    di._desktop_note_read_oserror('p', OSError('x')), 6)
                self.assertEqual(error.call_count, 3)
        finally:
            di._DESKTOP_READ_OSError_COUNTS.clear()
            di._DESKTOP_READ_OSError_COUNTS.update(old_counts)
            di._DESKTOP_ERROR_TIMES.clear()
            di._DESKTOP_ERROR_TIMES.update(old_error_times)
            di._DESKTOP_WARN_TIMES.clear()
            di._DESKTOP_WARN_TIMES.update(old_warn_times)

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_write_instance_state_returns_true(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            profile = Path(tmpdir)
            with patch.object(
                    di, '_desktop_process_identity',
                    return_value={'exe': '', 'created': 0}):
                result = di.desktop_write_instance_state(
                    profile, 9, spawned=[])
            self.assertTrue(result)
            with (profile / 'oas_instance.json').open(
                    encoding='utf-8') as stream:
                self.assertEqual(json.load(stream)['pid'], 9)

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_parse_created_float(self):
        self.assertEqual(
            di._desktop_parse_created(1.33e17),
            ('valid', 133000000000000000))
        self.assertEqual(di._desktop_parse_created(1.7e9), ('garbage', 0))
        self.assertEqual(
            di._desktop_parse_created(133000000000000000.0),
            ('valid', 133000000000000000))
        self.assertEqual(di._desktop_parse_created(0.0), ('absent', 0))
        # float 往返舍入（≤16）不触发 verdict mismatch
        recorded = {'exe': 'C:/game/onmyoji.exe', 'created': 1.33e17}
        current = {'exe': 'C:/game/onmyoji.exe',
                   'created': 133000000000000016}
        self.assertEqual(
            di._desktop_identity_verdict(recorded, current), 'match')

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_read_counter_cleared_when_file_vanishes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            profile = Path(tmpdir)
            key = str(profile / 'oas_instance.json')
            previous = di._DESKTOP_READ_OSError_COUNTS.get(key)
            di._DESKTOP_READ_OSError_COUNTS[key] = 2
            try:
                self.assertEqual(di.desktop_read_instance_state(profile), {})
                self.assertNotIn(key, di._DESKTOP_READ_OSError_COUNTS)
            finally:
                if previous is None:
                    di._DESKTOP_READ_OSError_COUNTS.pop(key, None)
                else:
                    di._DESKTOP_READ_OSError_COUNTS[key] = previous

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_warn_throttled_dict_bounded(self):
        previous = dict(di._DESKTOP_WARN_TIMES)
        try:
            di._DESKTOP_WARN_TIMES.clear()
            for i in range(300):
                di._desktop_warn_throttled(f'k{i}', 'm')
            self.assertLessEqual(len(di._DESKTOP_WARN_TIMES), 256)
        finally:
            di._DESKTOP_WARN_TIMES.clear()
            di._DESKTOP_WARN_TIMES.update(previous)

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_foreign_owned_corrupt_quarantine(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            parent = Path(tmpdir)
            current = parent / 'current'
            sibling = parent / 'sibling'
            current.mkdir()
            sibling.mkdir()
            path = sibling / 'oas_instance.json'
            path.write_text('not json', encoding='utf-8')
            old_time = time.time() - 700
            os.utime(path, (old_time, old_time))

            self.assertEqual(di._desktop_foreign_owned_pids(current), set())
            self.assertFalse(path.exists())
            self.assertTrue(list(sibling.glob('oas_instance.json.corrupt-*')))

            path.write_text('not json', encoding='utf-8')
            now = time.time()
            os.utime(path, (now, now))
            self.assertIsNone(di._desktop_foreign_owned_pids(current))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_parse_created_units(self):
        self.assertEqual(di._desktop_parse_created(1_700_000_000),
                         ('garbage', 0))
        self.assertEqual(di._desktop_parse_created(133_000_000_000_000_000),
                         ('valid', 133_000_000_000_000_000))
        self.assertEqual(di._desktop_parse_created(0), ('absent', 0))
        self.assertEqual(
            di._desktop_parse_created('133000000000000000'),
            ('valid', 133_000_000_000_000_000))
        self.assertEqual(di._desktop_parse_created(-5), ('garbage', 0))
        self.assertEqual(di._desktop_parse_created(''), ('absent', 0))

    def test_state_identity_matches_legacy_format(self):
        with patch.object(
                di, '_desktop_process_image',
                return_value='C:/game/bin/onmyoji.exe'), \
             patch.object(
                 di, 'find_desktop_window_by_pid',
                 return_value=0):
            self.assertTrue(di._desktop_state_identity_matches({'pid': 7}))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_job_api_ready_guard_short_circuits(self):
        from types import SimpleNamespace

        create_job = _FakeWinFunc()
        assign_process = _FakeWinFunc()
        query_job = _FakeWinFunc()
        fake_kernel32 = SimpleNamespace(
            CreateJobObjectW=create_job,
            AssignProcessToJobObject=assign_process,
            QueryInformationJobObject=query_job,
        )
        functions = (
            (create_job, di.wintypes.HANDLE,
             [di.wintypes.LPVOID, di.wintypes.LPWSTR]),
            (assign_process, di.wintypes.BOOL,
             [di.wintypes.HANDLE, di.wintypes.HANDLE]),
            (query_job, di.wintypes.BOOL,
             [di.wintypes.HANDLE, di.wintypes.INT, di.wintypes.LPVOID,
              di.wintypes.DWORD, di.wintypes.PDWORD]),
        )
        with patch.object(di, '_win_kernel32', return_value=fake_kernel32):
            di._desktop_job_api_ready()
            for func, expected_restype, expected_argtypes in functions:
                self.assertEqual(func.restype_assignments, 1)
                self.assertEqual(func.argtypes_assignments, 1)
                self.assertIs(func.restype, expected_restype)
                self.assertEqual(
                    tuple(func.argtypes), tuple(expected_argtypes))
            di._desktop_job_api_ready()
            for func, expected_restype, expected_argtypes in functions:
                # 二次调用短路：赋值计数不变（argtypes 读回 tuple 亦然）
                self.assertEqual(func.restype_assignments, 1)
                self.assertEqual(func.argtypes_assignments, 1)
                self.assertIs(func.restype, expected_restype)
                self.assertEqual(
                    tuple(func.argtypes), tuple(expected_argtypes))

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_toolhelp_api_ready_guard_short_circuits(self):
        from types import SimpleNamespace

        create_snapshot = _FakeWinFunc()
        process_first = _FakeWinFunc()
        process_next = _FakeWinFunc()
        fake_kernel32 = SimpleNamespace(
            CreateToolhelp32Snapshot=create_snapshot,
            Process32FirstW=process_first,
            Process32NextW=process_next,
        )
        functions = (
            (create_snapshot, di.wintypes.HANDLE,
             [di.wintypes.DWORD, di.wintypes.DWORD]),
            (process_first, di.wintypes.BOOL,
             [di.wintypes.HANDLE, di.ctypes.c_void_p]),
            (process_next, di.wintypes.BOOL,
             [di.wintypes.HANDLE, di.ctypes.c_void_p]),
        )
        with patch.object(di, '_win_kernel32', return_value=fake_kernel32):
            di._desktop_toolhelp_api_ready()
            for func, expected_restype, expected_argtypes in functions:
                self.assertEqual(func.restype_assignments, 1)
                self.assertEqual(func.argtypes_assignments, 1)
                self.assertIs(func.restype, expected_restype)
                self.assertEqual(
                    tuple(func.argtypes), tuple(expected_argtypes))
            di._desktop_toolhelp_api_ready()
            for func, expected_restype, expected_argtypes in functions:
                # 二次调用短路：赋值计数不变（argtypes 读回 tuple 亦然）
                self.assertEqual(func.restype_assignments, 1)
                self.assertEqual(func.argtypes_assignments, 1)
                self.assertIs(func.restype, expected_restype)
                self.assertEqual(
                    tuple(func.argtypes), tuple(expected_argtypes))


if __name__ == '__main__':
    unittest.main()
