import asyncio
import json
import os
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import HTTPException

from module.base.path_safety import (
    PathSafetyError,
    safe_child_path,
    validate_component,
)
from module.config.config_model import ConfigModel
from module.resource import store
from module.server.config_manager import ConfigManager
from module.server.resource_router import _normalize_config


class PathComponentTests(unittest.TestCase):
    def test_unicode_and_existing_style_names_are_allowed(self):
        for name in ['oas1', '御灵', '配置 甲', 'config-z', '配置.测试', 'oas_1']:
            with self.subTest(name=name):
                self.assertEqual(validate_component(name), name)

    def test_windows_path_variants_are_rejected(self):
        invalid = [
            '../outside', r'..\outside', '/tmp/outside', r'\tmp\outside',
            r'C:\temp\outside', 'C:outside', 'file.json:ads', 'a/b', r'a\b',
            '.', '..', 'a..b', 'bad\x00name', 'bad\nname', 'con', 'nul', 'con.log',
            'name.', 'name ', 'name\t', 'one*', 'bad?', 'LPT1.txt', 'COM¹', 'a|b', 'a"b',
        ]
        for name in invalid:
            with self.subTest(name=name):
                with self.assertRaises(PathSafetyError):
                    validate_component(name)

    @unittest.skipUnless(os.name == 'nt', 'Windows 扩展路径')
    def test_extended_drive_prefix_does_not_change_directory_boundary(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            name = '2026-01-02.json'
            prefix = '\\\\?\\'
            with patch.object(Path, 'resolve', side_effect=[root, Path(prefix + str(root / name))]):
                self.assertEqual(safe_child_path(root, name), root / name)
            extended_root = Path(prefix + str(root))
            with patch.object(Path, 'resolve', side_effect=[extended_root, root / name]):
                self.assertEqual(safe_child_path(root, name), extended_root / name)
            for other in (root.parent / name, root / 'different.json'):
                with patch.object(Path, 'resolve', side_effect=[root, Path(prefix + str(other))]):
                    with self.assertRaises(PathSafetyError):
                        safe_child_path(root, name)

    @unittest.skipUnless(os.name == 'nt', 'Windows 扩展路径')
    def test_unc_alias_comparison_preserves_share_and_device_boundaries(self):
        from module.base.path_safety import _comparison_path
        ordinary = Path(r'\\server\share\folder\file.json')
        extended = Path(r'\\?\UNC\server\share\folder\file.json')
        self.assertEqual(_comparison_path(extended), ordinary)
        self.assertNotEqual(_comparison_path(extended), Path(r'\\server\other\folder\file.json'))
        device = Path(r'\\?\GLOBALROOT\Device\example')
        self.assertEqual(_comparison_path(device), device)

    def test_resolve_result_must_remain_under_root(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            child = safe_child_path(root, '配置')
            self.assertEqual(child.parent, root.resolve())
            with self.assertRaises(PathSafetyError):
                safe_child_path(root, '..')


class ConfigPathTests(unittest.TestCase):
    def test_config_manager_round_trip_and_traversal_rejection(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir = root / 'config'
            config_dir.mkdir()
            (config_dir / 'template.json').write_text('{"ok": true}', encoding='utf-8')
            with patch.object(Path, 'cwd', return_value=root):
                ConfigManager.copy('御灵')
                self.assertTrue((config_dir / '御灵.json').exists())
                self.assertTrue(ConfigManager.rename('御灵', '新配置'))
                self.assertTrue(ConfigManager.delete('新配置'))
                for bad in ['../outside', r'..\outside', r'C:\temp\outside']:
                    with self.subTest(bad=bad):
                        with self.assertRaises(PathSafetyError):
                            ConfigManager.copy(bad)
                        with self.assertRaises(PathSafetyError):
                            ConfigManager.rename('template', bad)
                        with self.assertRaises(PathSafetyError):
                            ConfigManager.delete(bad)

    def test_config_model_read_write_uses_same_guard(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'config').mkdir()
            with patch.object(Path, 'cwd', return_value=root):
                ConfigModel.write_json('御灵', {'value': 7})
                self.assertEqual(ConfigModel.read_json('御灵'), {'value': 7})
                with self.assertRaises(PathSafetyError):
                    ConfigModel.read_json('../outside')
                with self.assertRaises(PathSafetyError):
                    ConfigModel.write_json('bad:name', {'value': 1})


class ResourcePathTests(unittest.TestCase):
    def test_store_accepts_unicode_config_and_rejects_escape(self):
        snapshot = {
            'role': {'name': '测试'},
            'player': {},
            'items': {'1': {'count': 1, 'name': '金币', 'icon': ''}},
        }
        with TemporaryDirectory() as directory:
            with patch.object(store, 'RESOURCE_ROOT', Path(directory)):
                result = store.append_sample(
                    '御灵', '{{SECRET_g55uy3fc}}', snapshot,
                    when=datetime(2026, 1, 2, 3, 4, 5),
                )
                self.assertEqual(result['config_name'], '御灵')
                loaded = store.load_day('御灵', '{{SECRET_g55uy3fc}}', '2026-01-02')
                self.assertEqual(loaded['samples'][0]['items']['1']['count'], 1)
                for bad in ['../outside', r'..\outside', 'bad:name']:
                    with self.subTest(bad=bad):
                        with self.assertRaises(PathSafetyError):
                            store.list_roles(bad)

    def test_resource_router_normalization_matches_store_policy(self):
        self.assertEqual(_normalize_config('御灵'), '御灵')
        for bad in ['../outside', r'..\outside', 'bad:name', 'bad\nname']:
            with self.subTest(bad=bad):
                with self.assertRaises(HTTPException) as caught:
                    _normalize_config(bad)
                self.assertEqual(caught.exception.status_code, 400)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.folder = self.base / 'config'
        self.folder.mkdir()
        self.resources = self.base / 'resource'
        self.resources.mkdir()
        (self.folder / 'template.json').write_text('{}', encoding='utf-8')
        (self.folder / '配置甲.json').write_text('{"abc": {"ok": true}}', encoding='utf-8')
        self.sentinel = self.base / 'outside.json'
        self.sentinel.write_text('{"untouched": true}', encoding='utf-8')
        for item in (patch.object(Path, 'cwd', return_value=self.base),
                     patch.object(store, 'RESOURCE_ROOT', self.resources)):
            item.start()
            self.addCleanup(item.stop)

    def tearDown(self):
        self.assertEqual(json.loads(self.sentinel.read_text(encoding='utf-8')), {'untouched': True})

    def test_auth_storage_is_never_a_script_or_transfer_source(self):
        from module.server import transfer_router as transfer
        with patch.dict(os.environ, {'OAS_AUTH_FILE': str(self.folder / 'internal.json')}):
            for name in ('auth', 'internal'):
                (self.folder / f'{name}.json').write_text('{}', encoding='utf-8')
                with self.assertRaises(PathSafetyError):
                    ConfigManager.copy('副本', name)
                with self.assertRaises(PathSafetyError):
                    ConfigModel.write_json(name, {})
                with self.assertRaises(HTTPException) as caught:
                    asyncio.run(transfer.config_export(name, 'backup'))
                self.assertEqual(caught.exception.status_code, 400)
            self.assertEqual(ConfigManager.all_script_files(), ['配置甲'])
            self.assertEqual(ConfigManager.all_json_file(), ['template', '配置甲'])
            self.assertFalse((self.folder / '副本.json').exists())

    def test_export_chinese_filename_and_exclusive_import(self):
        from module.server import transfer_router as transfer
        result = asyncio.run(transfer.config_export('配置甲', 'backup'))
        self.assertIn("filename*=UTF-8''", result.headers['Content-Disposition'])
        self.assertTrue(json.loads(result.body)['config']['abc']['ok'])
        with self.assertRaises(HTTPException) as caught:
            transfer._atomic_write_json('配置甲', {}, overwrite=False)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertTrue(ConfigModel.read_json('配置甲')['abc']['ok'])

    def test_device_and_config_lock_reject_invalid_inputs_before_side_effects(self):
        from module.server import device_router as device
        from module.config.utils import filepath_config, shared_file_lock
        with patch.object(device, 'CONFIG_ROOT', self.folder), patch.object(device, '_adb_devices') as adb:
            for name in ('../outside', 'auth', 'template'):
                with self.assertRaises(PathSafetyError):
                    device._read_config_device(name)
                with self.assertRaises(PathSafetyError):
                    asyncio.run(device.switch_device(device.SwitchDeviceRequest(config_name=name, serial='test')))
            adb.assert_not_called()
        with self.assertRaises(PathSafetyError):
            filepath_config('../outside')
        (self.folder / 'alias.json.lock').hardlink_to(self.sentinel)
        with self.assertRaises(PathSafetyError):
            shared_file_lock(self.folder / 'alias.json')

    def test_invalid_rename_does_not_stop_process(self):
        from unittest.mock import AsyncMock
        from module.server.main_manager import MainManager
        with patch.object(ConfigManager, 'all_script_files', return_value=[]):
            manager = MainManager(start_background=False)
        process = AsyncMock()
        manager.script_process['配置甲'] = process
        with self.assertRaises(PathSafetyError):
            asyncio.run(manager.rename_config('配置甲', '../outside'))
        process.stop.assert_not_called()
        self.assertIs(manager.get_script('配置甲'), process)

    def test_linked_configs_and_days_are_not_followed(self):
        from module.server import transfer_router as transfer
        (self.folder / 'linked.json').hardlink_to(self.sentinel)
        with self.assertRaises(PathSafetyError):
            ConfigManager.delete('linked')
        with self.assertRaises(HTTPException):
            transfer._read_config('linked')
        role = self.resources / '配置甲' / 'player'
        role.mkdir(parents=True)
        (role / '2026-01-02.json').hardlink_to(self.sentinel)
        (role.parent / '2026-01-03.json').hardlink_to(self.sentinel)
        with self.assertRaises(PathSafetyError):
            store.load_day('配置甲', 'player', '2026-01-02')
        self.assertEqual(store.list_dates('配置甲', 'player'), [])
        self.assertEqual(store.list_roles('配置甲'), [])
        self.assertEqual(store.migrate_legacy('配置甲', 'player'), 0)

    def test_directory_link_is_not_enumerated(self):
        parent = self.resources / '配置甲'
        parent.mkdir()
        try:
            (parent / 'linked').symlink_to(self.folder, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f'创建符号链接需要系统授权: {exc.errno}')
        with self.assertRaises(PathSafetyError):
            store.list_dates('配置甲', 'linked')
        self.assertEqual(store.list_roles('配置甲'), [])


if __name__ == '__main__':
    unittest.main()
