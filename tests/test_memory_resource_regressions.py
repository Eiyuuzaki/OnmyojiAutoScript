import base64
import json
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest import mock

from module.memory.bridge import (
    DEFAULT_PACKAGE,
    FridaServerManager,
    MemoryBridge,
    MemoryBridgeError,
)
from module.memory.resource_reader import ResourceReader
from module.resource.collector import CollectorRegistry, ResourceCollector
from module.resource import store


class FakeScript:
    def __init__(self, fail_load=False, fail_unload=False):
        self.fail_load = fail_load
        self.fail_unload = fail_unload
        self.unload_called = False

    def on(self, *_args):
        pass

    def load(self):
        if self.fail_load:
            raise RuntimeError("load failed")

    def unload(self):
        self.unload_called = True
        if self.fail_unload:
            raise RuntimeError("unload failed")


class FakeSession:
    def __init__(self, script=None, fail_create=False):
        self.script = script
        self.fail_create = fail_create
        self.detach_called = False

    def create_script(self, _source):
        if self.fail_create:
            raise RuntimeError("create failed")
        return self.script

    def detach(self):
        self.detach_called = True


class FakeDevice:
    def __init__(self, session):
        self.session = session

    def enumerate_processes(self):
        return [types.SimpleNamespace(name=DEFAULT_PACKAGE, pid=123)]

    def attach(self, pid):
        assert pid == 123
        return self.session


def fake_frida(session, serial="emulator-5554"):
    device = FakeDevice(session)
    devices = [types.SimpleNamespace(id=serial)]
    manager = types.SimpleNamespace(enumerate_devices=lambda: devices)
    return types.SimpleNamespace(
        get_device_manager=lambda: manager,
        get_device=lambda *_args, **_kwargs: device,
    )


class ExecBridge:
    def __init__(self, fail_query=False):
        self.namespace = {}
        self.fail_query = fail_query
        self.exec_calls = []

    def exec(self, code):
        self.exec_calls.append(code)
        if self.fail_query and code.startswith("def _query_"):
            raise MemoryBridgeError("query failed")
        exec(code, self.namespace)

    def eval_json(self, name):
        raw = self.namespace[name]
        return json.loads(base64.b64decode(raw).decode("utf-8"))


class FakeClosableBridge:
    def __init__(self, collector):
        self.collector = collector
        self.closed = False
        self.lock_was_owned = False

    def close(self):
        self.lock_was_owned = self.collector._collect_lock.locked()
        self.closed = True


class BridgeRegressionTests(unittest.TestCase):
    def test_only_unique_emulator_is_eligible_for_fallback(self):
        bridge = MemoryBridge()
        cases = [
            ("127.0.0.1:16384", ["127.0.0.1:7555"], "127.0.0.1:7555"),
            ("", ["emulator-5554"], "emulator-5554"),
        ]
        for requested, candidates, expected in cases:
            with self.subTest(requested=requested, candidates=candidates):
                bridge.device_serial = requested
                self.assertEqual(
                    bridge._select_device_serial(requested, candidates), expected
                )

        invalid = [
            ("", ["usb-device"]),
            ("missing-phone", ["127.0.0.1:7555"]),
            ("", ["emulator-5554", "127.0.0.1:7555"]),
        ]
        for requested, candidates in invalid:
            with self.subTest(requested=requested, candidates=candidates):
                with self.assertRaises(MemoryBridgeError):
                    bridge._select_device_serial(requested, candidates)

    def test_explicit_real_device_is_not_replaced(self):
        bridge = MemoryBridge("usb-device")
        self.assertEqual(
            bridge._select_device_serial(
                "usb-device", ["usb-device", "127.0.0.1:7555"]
            ),
            "usb-device",
        )

    def test_manager_and_bridge_resolve_the_same_emulator(self):
        serials = ["emulator-5554"]
        manager_api = types.SimpleNamespace(
            enumerate_devices=lambda: [types.SimpleNamespace(id=s) for s in serials]
        )
        frida = types.SimpleNamespace(get_device_manager=lambda: manager_api)
        bridge = MemoryBridge("127.0.0.1:16384")
        manager = FridaServerManager("127.0.0.1:16384")
        adb_result = types.SimpleNamespace(
            stdout="List of devices attached\nemulator-5554 device\n"
        )
        with mock.patch.object(bridge, "_ensure_adb_connected", return_value=None):
            with mock.patch("subprocess.run", return_value=adb_result):
                bridge_serial = bridge._resolve_serial(frida)
                manager_serial = manager._pick_serial()
        self.assertEqual(bridge_serial, "emulator-5554")
        self.assertEqual(manager_serial, bridge_serial)

    def test_create_script_failure_detaches_session(self):
        session = FakeSession(fail_create=True)
        bridge = MemoryBridge("emulator-5554")
        with mock.patch.dict(sys.modules, {"frida": fake_frida(session)}):
            with self.assertRaisesRegex(RuntimeError, "create failed"):
                bridge.connect()
        self.assertTrue(session.detach_called)
        self.assertIsNone(bridge._session)
        self.assertIsNone(bridge._script)

    def test_load_failure_unloads_script_and_detaches_session(self):
        script = FakeScript(fail_load=True)
        session = FakeSession(script=script)
        bridge = MemoryBridge("emulator-5554")
        with mock.patch.dict(sys.modules, {"frida": fake_frida(session)}):
            with self.assertRaisesRegex(RuntimeError, "load failed"):
                bridge.connect()
        self.assertTrue(script.unload_called)
        self.assertTrue(session.detach_called)
        self.assertIsNone(bridge._api)
        self.assertIsNone(bridge._pid)

    def test_close_reports_unload_failure_after_detaching(self):
        script = FakeScript(fail_unload=True)
        session = FakeSession(script=script)
        bridge = MemoryBridge("emulator-5554")
        bridge._script = script
        bridge._session = session
        with self.assertRaisesRegex(MemoryBridgeError, "unload failed"):
            bridge.close()
        self.assertTrue(session.detach_called)
        self.assertIsNone(bridge._script)
        self.assertIsNone(bridge._session)


class ReaderRegressionTests(unittest.TestCase):
    def test_json_block_cleans_function_and_output_after_success(self):
        bridge = ExecBridge()
        result = ResourceReader(bridge)._run_json_block(["_res['ok'] = 1"], "_out_test")
        self.assertEqual(result, {"ok": 1})
        self.assertLessEqual(set(bridge.namespace), {"__builtins__"})

    def test_query_failure_still_cleans_function_and_output(self):
        bridge = ExecBridge(fail_query=True)
        with self.assertRaisesRegex(MemoryBridgeError, "query failed"):
            ResourceReader(bridge)._run_json_block(["_res['ok'] = 1"], "_out_test")
        cleanup = bridge.exec_calls[-1]
        self.assertIn("globals().pop", cleanup)
        self.assertIn("_query_", cleanup)
        self.assertIn("_out_test", cleanup)

    def test_snapshot_rejects_role_change_during_reads(self):
        reader = ResourceReader(object())
        reader.read_identity = mock.Mock(side_effect=[
            {"role_key": "role-a@1", "name": "A"},
            {"role_key": "role-b@1", "name": "B"},
        ])
        reader.read_currency = mock.Mock(return_value={1: 100})
        reader.read_player_info = mock.Mock(return_value={"name": "B"})
        with self.assertRaisesRegex(MemoryBridgeError, "角色已切换"):
            reader.snapshot(include_meta=False)

    def test_snapshot_uses_rechecked_identity(self):
        reader = ResourceReader(object())
        reader.read_identity = mock.Mock(side_effect=[
            {"role_key": "role-a@1", "name": "old"},
            {"role_key": "role-a@1", "name": "new"},
        ])
        reader.read_currency = mock.Mock(return_value={1: 100})
        reader.read_player_info = mock.Mock(return_value={})
        snapshot = reader.snapshot(include_meta=False)
        self.assertEqual(snapshot["role"]["name"], "new")
        self.assertEqual(snapshot["items"]["1"]["count"], 100)


class CollectorRegressionTests(unittest.TestCase):
    def make_collector(self):
        collector = ResourceCollector("test", exclude_ids=frozenset())
        collector.STOP_TIMEOUT_SECONDS = 0.1
        return collector

    def test_stop_times_out_without_closing_busy_bridge(self):
        collector = self.make_collector()
        bridge = FakeClosableBridge(collector)
        collector._bridge = bridge
        collector._collect_lock.acquire()
        started = time.monotonic()
        try:
            with self.assertRaises(TimeoutError):
                collector.stop()
        finally:
            elapsed = time.monotonic() - started
            collector._collect_lock.release()
        self.assertLess(elapsed, 1.0)
        self.assertFalse(bridge.closed)
        self.assertIn("停止超时", collector.stop_error)

    def test_registry_retains_failed_stop_and_rejects_restart(self):
        registry = CollectorRegistry()
        collector = self.make_collector()
        registry._collectors["test"] = collector
        collector._collect_lock.acquire()
        try:
            with self.assertRaises(TimeoutError):
                registry.stop("test")
            self.assertIs(registry.get("test"), collector)
            with self.assertRaisesRegex(RuntimeError, "停止"):
                registry.start("test", exclude_ids=frozenset())
        finally:
            collector._collect_lock.release()
        registry.stop("test")
        self.assertIsNone(registry.get("test"))

    def test_collection_exception_closes_bridge_under_collect_lock(self):
        collector = self.make_collector()
        bridge = FakeClosableBridge(collector)
        collector._bridge = bridge
        collector._ensure_bridge = mock.Mock(
            side_effect=MemoryBridgeError("read failed")
        )
        with self.assertRaisesRegex(MemoryBridgeError, "read failed"):
            collector._collect_once()
        self.assertTrue(bridge.closed)
        self.assertTrue(bridge.lock_was_owned)
        self.assertIsNone(collector._bridge)


class StoreRegressionTests(unittest.TestCase):
    def test_concurrent_append_preserves_every_sample(self):
        original_root = store.RESOURCE_ROOT
        with tempfile.TemporaryDirectory() as temp_dir:
            store.RESOURCE_ROOT = Path(temp_dir)
            snapshot = {
                "role": {"name": "role"},
                "player": {},
                "items": {"1": {"count": 1, "name": "item", "icon": ""}},
            }
            when = datetime(2026, 1, 2, 3, 4, 5)

            def append(worker):
                for _ in range(10):
                    store.append_sample("test", "role@1", snapshot, when)

            try:
                with ThreadPoolExecutor(max_workers=8) as executor:
                    list(executor.map(append, range(12)))
                data = store.load_day("test", "role@1", "2026-01-02")
                self.assertEqual(len(data["samples"]), 120)
            finally:
                store.RESOURCE_ROOT = original_root

    def test_sanitize_role_key_strips_trailing_dot(self):
        original_root = store.RESOURCE_ROOT
        with tempfile.TemporaryDirectory() as temp_dir:
            store.RESOURCE_ROOT = Path(temp_dir)
            try:
                self.assertEqual(store.sanitize_role_key("role@1."), "role@1")
                snap = {"role": {"name": "r"}, "items": {"900001": {"count": 10, "name": "金币", "icon": ""}}}
                saved = store.append_sample("oas1", "role@1.", snap, datetime(2026, 2, 1, 9, 0, 0))
                self.assertEqual(saved["role_key"], "role@1")
            finally:
                store.RESOURCE_ROOT = original_root

    def test_cross_config_views_merge_all_configs_and_track_vanished_items(self):
        original_root = store.RESOURCE_ROOT
        with tempfile.TemporaryDirectory() as temp_dir:
            store.RESOURCE_ROOT = Path(temp_dir)
            try:
                day1_oas1 = {
                    "role": {"name": "甲", "server_id": "101"},
                    "items": {
                        "900001": {"count": 100, "name": "金币", "icon": ""},
                        "490001": {"count": 5, "name": "神秘的符咒", "icon": ""},
                    },
                }
                day2_oas1_early = {
                    "role": {"name": "甲", "server_id": "101"},
                    "items": {"900001": {"count": 120, "name": "金币", "icon": ""}},
                }
                day2_device_late = {
                    "role": {"name": "甲", "server_id": "101"},
                    "items": {"900001": {"count": 250, "name": "金币", "icon": ""}},
                }
                store.append_sample("oas1", "r@101", day1_oas1, datetime(2026, 3, 1, 10, 0, 0))
                store.append_sample("oas1", "r@101", day2_oas1_early, datetime(2026, 3, 2, 8, 0, 0))
                store.append_sample("device", "r@101", day2_device_late, datetime(2026, 3, 2, 20, 0, 0))
                # Day 3 exists ONLY under device (not in oas1)
                store.append_sample("device", "r@101", {
                    "role": {"name": "甲", "server_id": "101"},
                    "items": {"900001": {"count": 300, "name": "金币", "icon": ""}},
                }, datetime(2026, 3, 3, 12, 0, 0))

                day2 = store.build_day_view_across_configs("r@101", "2026-03-02")
                gold2 = next(i for i in day2["items"] if i["id"] == "900001")
                self.assertEqual(gold2["count"], 250)
                self.assertEqual(gold2["delta"], 130)  # 250 - 120 across merged day2 samples

                hist = store.build_history_across_configs("r@101", item_id="900001")
                self.assertEqual([p["date"] for p in hist], ["2026-03-01", "2026-03-02", "2026-03-03"])
                self.assertEqual([p["count"] for p in hist], [100, 250, 300])

                ledger = store.build_ledger_across_configs("r@101", days=7)
                by_id = {i["id"]: i for i in ledger["items"]}
                self.assertEqual(by_id["900001"]["delta"], 200)
                # 490001 disappeared completely from day3 items -> must still appear with delta -5
                self.assertEqual(by_id["490001"]["count"], 0)
                self.assertEqual(by_id["490001"]["delta"], -5)
            finally:
                store.RESOURCE_ROOT = original_root

    def test_resource_collectors_route_precedes_wildcard_config_route(self):
        from module.server.resource_router import resource_app

        paths = [r.path for r in resource_app.routes]
        self.assertIn("/resource/collectors", paths)
        self.assertIn("/resource/{config_name}", paths)
        self.assertLess(paths.index("/resource/collectors"), paths.index("/resource/{config_name}"))


if __name__ == "__main__":
    unittest.main()
