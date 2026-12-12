import asyncio
import sys
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from module.server.config_manager import ConfigManager

with patch.object(ConfigManager, 'all_script_files', return_value=[]):
    from module.server import home_router
    from module.server import updater as updater_module


def run_async(coroutine, timeout=10):
    return asyncio.run(asyncio.wait_for(coroutine, timeout=timeout))


class UpdateProcessTests(unittest.TestCase):
    def test_timeout_terminates_and_reaps_child(self):
        async def scenario():
            updater = updater_module.Updater.__new__(updater_module.Updater)
            original = asyncio.create_subprocess_exec
            processes = []

            async def capture(*args, **kwargs):
                process = await original(*args, **kwargs)
                processes.append(process)
                return process

            with patch.object(updater_module.asyncio, 'create_subprocess_exec', new=capture):
                with self.assertRaises(updater_module.UpdateTimeoutError):
                    await updater._run_command(
                        [sys.executable, '-c', 'import time; time.sleep(30)'],
                        timeout=0.1,
                    )
            self.assertEqual(len(processes), 1)
            self.assertIsNotNone(processes[0].returncode)

        run_async(scenario())

    def test_cancellation_terminates_and_reaps_child(self):
        async def scenario():
            updater = updater_module.Updater.__new__(updater_module.Updater)
            original = asyncio.create_subprocess_exec
            started = asyncio.Event()
            processes = []

            async def capture(*args, **kwargs):
                process = await original(*args, **kwargs)
                processes.append(process)
                started.set()
                return process

            with patch.object(updater_module.asyncio, 'create_subprocess_exec', new=capture):
                task = asyncio.create_task(updater._run_command(
                    [sys.executable, '-c', 'import time; time.sleep(30)'],
                    timeout=30,
                ))
                await asyncio.wait_for(started.wait(), timeout=2)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertIsNotNone(processes[0].returncode)

        run_async(scenario())


class UpdateCoordinatorTests(unittest.TestCase):
    def test_concurrent_requests_share_one_update(self):
        async def scenario():
            gate = asyncio.Event()
            calls = 0

            class FakeUpdater:
                async def execute_pull_async(self):
                    nonlocal calls
                    calls += 1
                    await gate.wait()
                    return True

            coordinator = home_router.UpdateCoordinator()
            with patch.object(home_router, 'Updater', FakeUpdater):
                first = asyncio.create_task(coordinator.run())
                second = asyncio.create_task(coordinator.run())
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                shared = coordinator._task
                self.assertEqual(calls, 1)
                self.assertIsNotNone(shared)
                gate.set()
                self.assertEqual(await asyncio.gather(first, second), [True, True])
            await coordinator.close()

        run_async(scenario())

    def test_close_cancels_shared_update(self):
        async def scenario():
            class FakeUpdater:
                async def execute_pull_async(self):
                    await asyncio.sleep(30)
                    return True

            coordinator = home_router.UpdateCoordinator()
            with patch.object(home_router, 'Updater', FakeUpdater):
                request = asyncio.create_task(coordinator.run())
                await asyncio.sleep(0)
                await coordinator.close()
                with self.assertRaises(asyncio.CancelledError):
                    await request
                with self.assertRaises(RuntimeError):
                    await coordinator.run()

        run_async(scenario())

    def test_endpoint_maps_failures_to_http_status(self):
        async def scenario():
            cases = (
                (updater_module.UpdateTimeoutError('late'), 504),
                (RuntimeError('bad update'), 500),
            )
            for error, expected in cases:
                with patch.object(home_router.update_coordinator, 'run',
                                  new=AsyncMock(side_effect=error)):
                    with self.assertRaises(HTTPException) as caught:
                        await home_router.execute_update()
                self.assertEqual(caught.exception.status_code, expected)

            with patch.object(home_router.update_coordinator, 'run',
                              new=AsyncMock(return_value=False)):
                with self.assertRaises(HTTPException) as caught:
                    await home_router.execute_update()
            self.assertEqual(caught.exception.status_code, 502)

        run_async(scenario())


class UpdateQueryTests(unittest.TestCase):
    @staticmethod
    def make_updater():
        updater = updater_module.Updater.__new__(updater_module.Updater)
        updater.__dict__['git'] = 'git'
        updater.__dict__['Branch'] = 'main'
        return updater

    def test_info_commands_share_one_deadline(self):
        async def scenario():
            updater = self.make_updater()
            responses = iter([
                (0, ''),
                (0, ''),
                (0, ''),
                (0, 'current---author---date---message'),
                (0, 'latest---author---date---message'),
                (0, 'one---author---date---message\ntwo---author---date---message'),
            ])
            timeouts = []

            async def run_command(command, timeout):
                timeouts.append(timeout)
                await asyncio.sleep(0.001)
                return next(responses)

            updater._run_command = run_command
            result = await updater.get_update_info_async(timeout=30)
            self.assertFalse(result['is_update'])
            self.assertEqual(result['current_commit'][0], 'current')
            self.assertEqual(result['latest_commit'][0], 'latest')
            self.assertEqual(len(result['commit']), 2)
            self.assertEqual(len(timeouts), 6)
            self.assertTrue(all(0 < value <= 30 for value in timeouts))
            self.assertEqual(timeouts, sorted(timeouts, reverse=True))

        run_async(scenario())

    def test_fetch_failure_is_not_reported_as_no_update(self):
        async def scenario():
            updater = self.make_updater()
            updater._run_command = AsyncMock(return_value=(1, 'fetch failed'))
            with self.assertRaises(updater_module.UpdateCommandError):
                await updater.check_update_async(timeout=1)
            self.assertEqual(updater._run_command.await_count, 3)

        run_async(scenario())

    def test_info_endpoint_maps_errors_to_http_status(self):
        async def scenario():
            cases = (
                (updater_module.UpdateTimeoutError('late'), 504),
                (updater_module.UpdateCommandError('fetch failed'), 502),
                (RuntimeError('bad query'), 500),
            )
            for error, expected in cases:
                with patch.object(home_router.update_coordinator, 'info',
                                  new=AsyncMock(side_effect=error)):
                    with self.assertRaises(HTTPException) as caught:
                        await home_router.update_info()
                self.assertEqual(caught.exception.status_code, expected)

        run_async(scenario())


class UpdateCoordinationTests(unittest.TestCase):
    def test_info_and_pull_do_not_run_concurrently_or_share_results(self):
        async def scenario():
            gate = asyncio.Event()
            active = 0
            maximum = 0

            class FakeUpdater:
                async def get_update_info_async(self):
                    nonlocal active, maximum
                    active += 1
                    maximum = max(maximum, active)
                    await gate.wait()
                    active -= 1
                    return {'is_update': False}

                async def execute_pull_async(self):
                    nonlocal active, maximum
                    active += 1
                    maximum = max(maximum, active)
                    await asyncio.sleep(0)
                    active -= 1
                    return True

            coordinator = home_router.UpdateCoordinator()
            with patch.object(home_router, 'Updater', FakeUpdater):
                info = asyncio.create_task(coordinator.info())
                await asyncio.sleep(0)
                pull = asyncio.create_task(coordinator.run())
                await asyncio.sleep(0)
                self.assertFalse(pull.done())
                gate.set()
                info_result, pull_result = await asyncio.gather(info, pull)
                self.assertEqual(info_result, {'is_update': False})
                self.assertIs(pull_result, True)
                self.assertEqual(maximum, 1)
            await coordinator.close()

        run_async(scenario())


if __name__ == '__main__':
    unittest.main()
