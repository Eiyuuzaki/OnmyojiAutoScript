import asyncio
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from module.server.config_manager import ConfigManager
import module.server.script_process as process_module
from module.server.script_process import ScriptProcess, ScriptState


class FakeIPC:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True

    def empty(self):
        return True

    def poll(self):
        return False


class FakeProcess:
    def __init__(self, events, fail_start=False, survive_terminate=False, join_delay=0):
        self.events = events
        self.fail_start = fail_start
        self.survive_terminate = survive_terminate
        self.join_delay = join_delay
        self.alive = False
        self.closed = False
        self.join_threads = []

    def start(self):
        if self.fail_start:
            raise RuntimeError('simulated start failure')
        self.alive = True

    def is_alive(self):
        return self.alive

    def terminate(self):
        self.events.append('terminate')
        if not self.survive_terminate:
            self.alive = False

    def kill(self):
        self.events.append('kill')
        self.alive = False

    def join(self, timeout):
        self.join_threads.append((timeout, threading.get_ident()))
        if self.join_delay:
            time.sleep(self.join_delay)

    def close(self):
        self.closed = True
        self.events.append('process-close')


class ProcessFactory:
    def __init__(self, **process_options):
        self.process_options = process_options
        self.created = []
        self.events = []

    def __call__(self, *args, **kwargs):
        process = FakeProcess(self.events, **self.process_options)
        self.created.append(process)
        return process


class FakeGuard:
    def __init__(self, events):
        self.events = events
        self.remove_calls = 0

    def remove_from_queue(self):
        self.remove_calls += 1
        self.events.append('guard-remove')


with patch.object(ConfigManager, 'all_script_files', return_value=[]), \
        patch.object(process_module.multiprocessing, 'Pipe', side_effect=lambda duplex: (FakeIPC(), FakeIPC())), \
        patch.object(process_module.multiprocessing, 'Queue', side_effect=FakeIPC):
    from module.server.main_manager import MainManager


def run_async(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, timeout=5))


class ProcessLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.factory = ProcessFactory()
        self.guard = FakeGuard(self.factory.events)
        self.patches = [
            patch.object(ConfigManager, 'all_script_files', side_effect=lambda: ['demo']),
            patch.object(process_module.multiprocessing, 'Pipe',
                         side_effect=lambda duplex: (FakeIPC(), FakeIPC())),
            patch.object(process_module.multiprocessing, 'Queue', side_effect=FakeIPC),
            patch.object(process_module.multiprocessing, 'Process', self.factory),
            patch.object(process_module, 'InstanceGuard', return_value=self.guard),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    @staticmethod
    def _neutralize(process):
        process._notify_resource = lambda event: None

        async def no_collect():
            return None

        process._collect_final_async = no_collect
        return process

    def make_process(self):
        return self._neutralize(ScriptProcess('demo'))

    def make_manager(self):
        manager = MainManager(start_background=False)
        for _name, process in manager._process_snapshot():
            self._neutralize(process)
        return manager

    def test_start_competes_across_two_event_loops(self):
        process = self.make_process()
        entered = threading.Event()
        release = threading.Event()
        errors = []

        async def broadcast(_data):
            if not entered.is_set():
                entered.set()
                await asyncio.to_thread(release.wait, 2)

        process.broadcast_state = broadcast

        def run_start():
            try:
                run_async(process.start())
            except BaseException as exc:
                errors.append(exc)

        first = threading.Thread(target=run_start)
        second = threading.Thread(target=run_start)
        first.start()
        self.assertTrue(entered.wait(2), 'first loop did not reach broadcast')
        second.start()
        time.sleep(0.1)
        self.assertTrue(second.is_alive(), 'second loop did not wait for lifecycle lock')
        release.set()
        first.join(3)
        second.join(3)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(self.factory.created), 2)
        self.assertFalse(self.factory.created[0].alive)
        self.assertTrue(self.factory.created[1].alive)
        self.assertEqual(process.state, ScriptState.RUNNING)
        run_async(process.stop(collect_final=False))

    def test_cancelled_stop_finishes_cleanup_and_releases_token(self):
        process = self.make_process()

        async def scenario():
            await process.start()
            native = self.factory.created[0]
            collecting = asyncio.Event()
            release = asyncio.Event()

            async def collect():
                collecting.set()
                await release.wait()

            process._collect_final_async = collect
            stopping = asyncio.create_task(process.stop())
            await collecting.wait()
            stopping.cancel()
            await asyncio.sleep(0.05)
            self.assertTrue(native.alive)
            self.assertEqual(process.state, ScriptState.RUNNING)
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await stopping
            self.assertFalse(native.alive)
            self.assertTrue(native.closed)
            self.assertEqual(process.state, ScriptState.INACTIVE)
            self.assertEqual(self.guard.remove_calls, 1)

        run_async(scenario())

    def test_start_failure_rolls_back_running_state(self):
        self.factory.process_options['fail_start'] = True
        process = self.make_process()
        with self.assertRaisesRegex(RuntimeError, 'simulated start failure'):
            run_async(process.start())
        self.assertEqual(process.state, ScriptState.INACTIVE)
        self.assertIsNone(process._process)
        self.assertTrue(self.factory.created[0].closed)

    def test_join_runs_off_event_loop_and_token_release_follows_close(self):
        self.factory.process_options.update(survive_terminate=True, join_delay=0.01)
        process = self.make_process()
        main_thread = threading.get_ident()

        async def scenario():
            await process.start()
            await process.stop(collect_final=False)

        run_async(scenario())
        native = self.factory.created[0]
        self.assertEqual(len(native.join_threads), 2)
        self.assertTrue(all(thread_id != main_thread for _timeout, thread_id in native.join_threads))
        self.assertLess(self.factory.events.index('process-close'),
                        self.factory.events.index('guard-remove'))
        self.assertEqual(self.guard.remove_calls, 1)

    def test_watchdog_cannot_restart_after_requested_stop(self):
        process = self.make_process()

        async def scenario():
            await process.start()
            await process.stop(collect_final=False)
            await process.start(from_watchdog=True)
            self.assertEqual(len(self.factory.created), 1)
            self.assertEqual(process.state, ScriptState.INACTIVE)
            await process.start()
            self.assertEqual(len(self.factory.created), 2)
            await process.stop(collect_final=False)

        run_async(scenario())

    def test_delete_closes_old_tasks_and_ipc_then_recreates_clean_instance(self):
        manager = self.make_manager()
        manager.delete = lambda name: True
        process = manager.get_script('demo')
        process.state = ScriptState.RUNNING
        tasks = []
        ready = threading.Event()
        finish = threading.Event()

        def run_background_loop():
            async def run():
                process.ensure_background_tasks()
                tasks.extend(process._background_tasks.values())
                ready.set()
                await asyncio.to_thread(finish.wait, 2)

            run_async(run())

        thread = threading.Thread(target=run_background_loop)
        thread.start()
        self.assertTrue(ready.wait(2))
        self.assertTrue(run_async(manager.delete_config('demo')))
        finish.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertIsNone(manager.get_script('demo'))
        self.assertTrue(all(task.done() for task in tasks))
        self.assertTrue(process.state_queue.closed)
        self.assertTrue(process.log_pipe_in.closed)
        self.assertTrue(process.log_pipe_out.closed)

        replacement = manager.add_script_file('demo')
        self.assertIsNot(replacement, process)
        self.assertFalse(replacement._disposed)
        self.assertFalse(replacement.state_queue.closed)

        async def verify_replacement_tasks():
            replacement.ensure_background_tasks()
            new_tasks = list(replacement._background_tasks.values())
            self.assertEqual(len(new_tasks), 3)
            await replacement.stop_background_tasks()
            self.assertTrue(all(task.done() for task in new_tasks))

        run_async(verify_replacement_tasks())

    def test_delete_failure_restores_fresh_instance(self):
        manager = self.make_manager()
        manager.delete = lambda name: False
        original = manager.get_script('demo')
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'config').mkdir()
            (root / 'config' / 'demo.json').write_text('{}', encoding='utf-8')
            with patch.object(Path, 'cwd', return_value=root):
                self.assertFalse(run_async(manager.delete_config('demo')))
        replacement = manager.get_script('demo')
        self.assertIsNot(replacement, original)
        self.assertTrue(original._disposed)
        self.assertTrue(original.state_queue.closed)
        self.assertFalse(replacement._disposed)
        self.assertFalse(replacement.state_queue.closed)
        self.assertEqual(manager._changing_configs, set())

    def test_rename_failure_restores_original_instance_and_ipc(self):
        manager = self.make_manager()
        manager.rename = lambda old_name, new_name: False
        original = manager.get_script('demo')
        self.assertFalse(run_async(manager.rename_config('demo', 'renamed')))
        self.assertIs(manager.get_script('demo'), original)
        self.assertIsNone(manager.get_script('renamed'))
        self.assertEqual(original.config_name, 'demo')
        self.assertEqual(original.state, ScriptState.INACTIVE)
        self.assertFalse(original.state_queue.closed)
        self.assertEqual(manager._changing_configs, set())

    def test_background_reconcile_runs_on_main_event_loop(self):
        async def scenario():
            manager = MainManager(start_background=True)
            for _name, proc in manager._process_snapshot():
                self._neutralize(proc)
            try:
                self.assertIsNone(manager.push_data_thread)
                manager.ensure_background_loop()
                self.assertIsNotNone(manager._reconcile_task)
                self.assertIs(manager._reconcile_task.get_loop(), asyncio.get_running_loop())
                await manager.start_script('demo')
                proc = manager.get_script('demo')
                self.assertEqual(len(proc._background_tasks), 3)
                for task in proc._background_tasks.values():
                    self.assertIs(task.get_loop(), asyncio.get_running_loop())
            finally:
                await manager.shutdown()

        run_async(scenario())

    def test_same_device_exclusivity_blocks_watchdog_preemption(self):
        with patch.object(ConfigManager, 'all_script_files', side_effect=lambda: ['a', 'b']):
            manager = self.make_manager()
            proc_a = manager.get_script('a')
            proc_b = manager.get_script('b')

            async def scenario():
                with patch.object(ScriptProcess, 'device_serial', new_callable=property,
                                  fget=lambda self: '127.0.0.1:16384'):
                    await manager.start_script('a')
                    self.assertEqual(proc_a.state, ScriptState.RUNNING)
                    # Explicit start of b stops a on the same serial.
                    await manager.start_script('b')
                    self.assertEqual(proc_a.state, ScriptState.INACTIVE)
                    self.assertEqual(proc_b.state, ScriptState.RUNNING)
                    # Watchdog restart for a must NOT preempt running b on the same serial.
                    proc_a._stop_requested = False
                    await manager.start_script('a', from_watchdog=True)
                    self.assertEqual(proc_a.state, ScriptState.INACTIVE)
                    self.assertEqual(proc_b.state, ScriptState.RUNNING)
                await manager.shutdown()

            run_async(scenario())


if __name__ == '__main__':
    unittest.main()
