# 静态编写未运行，待 Rin/NAS 在 Windows 运行：
# python -m unittest tests.test_desktop_identity

import sys
import unittest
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
        identity = {'exe': r'C:\\game\\bin\\onmyoji.exe', 'created': 123}

        with patch.object(
                di, '_desktop_process_identity',
                return_value={'exe': r'C:\\game\\bin\\onmyoji.exe',
                              'created': 123}), \
             patch.object(
                 di, '_desktop_process_image',
                 return_value=r'C:\\game\\bin\\onmyoji.exe'), \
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
                 return_value=r'C:\\game\\bin\\onmyoji.exe'), \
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
                 return_value=r'C:\\game\\bin\\onmyoji.exe'), \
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
            {'exe': '', 'created': 0})
        self.assertEqual(
            di._desktop_merge_identity(
                {'exe': '', 'created': 123},
                {'exe': '', 'created': 456}),
            {'exe': '', 'created': 0})
        self.assertEqual(
            di._desktop_merge_identity(
                {'exe': r'C:\\game\\onmyoji.exe', 'created': 0},
                {'exe': '', 'created': 123}),
            {'exe': r'C:\\game\\onmyoji.exe', 'created': 123})

    @unittest.skipIf(di is None, 'desktop_impl 导入失败')
    def test_state_identity_matches_legacy_format(self):
        with patch.object(
                di, '_desktop_process_image',
                return_value=r'C:\\game\\bin\\onmyoji.exe'), \
             patch.object(
                 di, 'find_desktop_window_by_pid',
                 return_value=0):
            self.assertTrue(di._desktop_state_identity_matches({'pid': 7}))


if __name__ == '__main__':
    unittest.main()
