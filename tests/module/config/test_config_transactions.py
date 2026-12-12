import copy
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from module.config.config import Config
from module.config.config_model import ConfigModel


def make_model():
    old = datetime(2020, 1, 1)
    return SimpleNamespace(
        alpha=SimpleNamespace(scheduler=SimpleNamespace(
            next_run=old,
            success_interval=timedelta(seconds=1),
            failure_interval=timedelta(seconds=1),
        )),
        beta=SimpleNamespace(scheduler=SimpleNamespace(
            next_run=old,
            success_interval=timedelta(seconds=1),
            failure_interval=timedelta(seconds=1),
        )),
    )


class MemoryConfig(Config):
    def __init__(self, config_name, store, read_gate=None):
        self.config_name = config_name
        self.store = store
        self.read_gate = None
        self.model = None
        self.reload()
        self.read_gate = read_gate

    def reload(self):
        self.model = copy.deepcopy(self.store['model'])
        if self.read_gate is not None:
            first_read, continue_read = self.read_gate
            first_read.set()
            if not continue_read.wait(2):
                raise TimeoutError('test read gate timed out')

    def save(self):
        self.store['model'] = copy.deepcopy(self.model)


class ConfigTransactionTests(unittest.TestCase):
    def test_concurrent_task_delay_does_not_lose_other_task_update(self):
        store = {'model': make_model()}
        first_read = threading.Event()
        continue_read = threading.Event()
        with TemporaryDirectory() as directory:
            with patch('module.config.config._CONFIG_DIR', Path(directory)):
                first = MemoryConfig('demo', store, (first_read, continue_read))
                second = MemoryConfig('demo', store)
                start = datetime(2026, 12, 12, 4, 0, 0)
                errors = []

                def delay(config, task):
                    try:
                        config.task_delay(task=task, start_time=start,
                                          success=True, server=False)
                    except BaseException as exc:
                        errors.append(exc)

                first_thread = threading.Thread(target=delay, args=(first, 'alpha'))
                second_thread = threading.Thread(target=delay, args=(second, 'beta'))
                first_thread.start()
                self.assertTrue(first_read.wait(2))
                second_thread.start()
                time.sleep(0.05)
                self.assertTrue(second_thread.is_alive())
                continue_read.set()
                first_thread.join(2)
                second_thread.join(2)
                self.assertFalse(first_thread.is_alive())
                self.assertFalse(second_thread.is_alive())
                self.assertEqual(errors, [])

        expected = start + timedelta(seconds=1)
        self.assertEqual(store['model'].alpha.scheduler.next_run, expected)
        self.assertEqual(store['model'].beta.scheduler.next_run, expected)

    def test_transaction_lock_does_not_deadlock_existing_write_lock(self):
        store = {'model': make_model()}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir = root / 'config'
            with patch('module.config.config._CONFIG_DIR', config_dir), \
                    patch.object(Path, 'cwd', return_value=root):
                config = MemoryConfig('demo', store)
                with config.transaction():
                    ConfigModel.write_json('demo', {'value': 1})
                self.assertEqual(ConfigModel.read_json('demo'), {'value': 1})

    def test_transaction_blocks_direct_model_writes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config_dir = root / 'config'
            with patch('module.config.config._CONFIG_DIR', config_dir), \
                    patch.object(Path, 'cwd', return_value=root):
                config = MemoryConfig('demo', {'model': make_model()})
                entered = threading.Event()
                release = threading.Event()
                errors = []

                def hold_transaction():
                    try:
                        with config.transaction():
                            entered.set()
                            if not release.wait(2):
                                raise TimeoutError('test transaction timed out')
                    except BaseException as exc:
                        errors.append(exc)

                def write_directly():
                    try:
                        ConfigModel.write_json('demo', {'value': 2})
                    except BaseException as exc:
                        errors.append(exc)

                holder = threading.Thread(target=hold_transaction)
                holder.start()
                self.assertTrue(entered.wait(2))
                writer = threading.Thread(target=write_directly)
                writer.start()
                time.sleep(0.05)
                self.assertTrue(writer.is_alive())
                release.set()
                holder.join(2)
                writer.join(2)
                self.assertFalse(holder.is_alive())
                self.assertFalse(writer.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(ConfigModel.read_json('demo'), {'value': 2})


if __name__ == '__main__':
    unittest.main()
