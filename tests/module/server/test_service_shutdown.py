import asyncio
import os
import sys
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from starlette.requests import ClientDisconnect

from module.server.config_manager import ConfigManager

with patch.object(ConfigManager, 'all_script_files', return_value=[]):
    import server as server_module
    from module.server import app as app_module
    from module.server import home_router, notify_router, script_router
    from module.server import huijuan_alert_router
    from module.server import script_process as process_module
    from module.server.main_manager import MainManager


def run_async(coroutine, timeout=10):
    return asyncio.run(asyncio.wait_for(coroutine, timeout=timeout))


class ReminderLoopTests(unittest.TestCase):
    def exercise_loop(self, module, check_name, ensure, stop):
        with patch.object(module, check_name, return_value=None):
            ensure()
            first = module._thread
            self.assertIsNotNone(first)
            self.assertTrue(first.is_alive())
            ensure()
            self.assertIs(module._thread, first)
            self.assertTrue(stop(timeout=1))
            self.assertFalse(first.is_alive())
            self.assertIsNone(module._thread)
            self.assertTrue(stop(timeout=1))
            ensure()
            second = module._thread
            self.assertIsNot(second, first)
            self.assertTrue(stop(timeout=1))

    def test_foster_loop_start_stop_is_idempotent(self):
        self.addCleanup(lambda: notify_router.stop_foster_loop(timeout=1))
        self.exercise_loop(
            notify_router,
            '_foster_check_once',
            notify_router.ensure_foster_loop,
            notify_router.stop_foster_loop,
        )

    def test_huijuan_loop_start_stop_is_idempotent(self):
        self.addCleanup(lambda: huijuan_alert_router.stop_huijuan_alert_loop(timeout=1))
        self.exercise_loop(
            huijuan_alert_router,
            '_check_once',
            huijuan_alert_router.ensure_huijuan_alert_loop,
            huijuan_alert_router.stop_huijuan_alert_loop,
        )


class ApplicationLifecycleTests(unittest.TestCase):
    def test_cancelled_websocket_is_removed_from_broadcasts(self):
        from module.server.script_websocket import ScriptWSManager

        async def scenario():
            waiting = asyncio.Event()
            async def receive():
                waiting.set()
                await asyncio.Event().wait()

            socket = SimpleNamespace(accept=AsyncMock(), send_json=AsyncMock(), receive_text=receive,
                                     client_state=None, close=AsyncMock())
            manager = ScriptWSManager()
            manager.state = process_module.ScriptState.INACTIVE
            with patch.object(script_router.mm, 'get_or_create_script', return_value=manager), \
                    patch.object(script_router.mm, 'config_cache'), \
                    patch.object(script_router, '_schedule_payload', return_value={}):
                connection = asyncio.create_task(script_router.websocket_endpoint(socket, 'demo'))
                await asyncio.wait_for(waiting.wait(), 2)
                self.assertEqual(manager.active_connections, [socket])
                connection.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await connection
            self.assertFalse(manager.active_connections)
            socket.close.assert_awaited_once()

        run_async(scenario())

    def test_lifespan_starts_and_stops_reminders(self):
        async def scenario():
            with patch.object(app_module, 'on_startup', new=AsyncMock()) as startup, \
                    patch.object(app_module, 'on_shutdown', new=AsyncMock()) as shutdown, \
                    patch.object(app_module, 'ensure_foster_loop') as foster, \
                    patch.object(app_module, 'ensure_huijuan_alert_loop') as huijuan:
                async with app_module.lifespan(app_module.app):
                    startup.assert_awaited_once()
                    foster.assert_called_once_with()
                    huijuan.assert_called_once_with()
                shutdown.assert_awaited_once()

        run_async(scenario())

    def test_lifespan_cleans_up_after_startup_failure(self):
        async def scenario():
            with patch.object(app_module, 'on_startup',
                              new=AsyncMock(side_effect=RuntimeError('startup failed'))), \
                    patch.object(app_module, 'on_shutdown', new=AsyncMock()) as shutdown:
                with self.assertRaises(RuntimeError):
                    async with app_module.lifespan(app_module.app):
                        pass
                shutdown.assert_awaited_once()

        run_async(scenario())

    def test_shutdown_invokes_all_cleanup_steps(self):
        async def scenario():
            from module.resource.collector import collector_registry

            with patch.object(app_module.update_coordinator, 'close', new=AsyncMock()) as update, \
                    patch.object(app_module, '_stop_notify_loops', new=AsyncMock()) as reminders, \
                    patch.object(app_module.mm, 'shutdown', new=AsyncMock()) as manager, \
                    patch.object(collector_registry, 'stop_all') as collectors, \
                    patch.object(app_module, 'shutdown_ocr_server') as ocr:
                await app_module.on_shutdown()
                update.assert_awaited_once()
                reminders.assert_awaited_once()
                manager.assert_awaited_once()
                collectors.assert_called_once_with()
                ocr.assert_called_once_with()

        run_async(scenario())

    def test_disconnect_is_swallowed_without_499_response(self):
        async def scenario():
            application = app_module.OASApplication()
            application.add_exception_handler(Exception, app_module.global_exception_handler)

            @application.get('/disconnect')
            async def disconnect():
                raise ClientDisconnect()

            scope = {
                'type': 'http',
                'asgi': {'version': '3.0'},
                'http_version': '1.1',
                'method': 'GET',
                'scheme': 'http',
                'path': '/disconnect',
                'raw_path': b'/disconnect',
                'query_string': b'',
                'headers': [],
                'client': ('127.0.0.1', 12345),
                'server': ('127.0.0.1', 80),
            }

            async def receive():
                return {'type': 'http.request', 'body': b'', 'more_body': False}

            messages = []

            async def send(message):
                messages.append(message)

            await application(scope, receive, send)
            self.assertEqual(messages, [])

        run_async(scenario())


class ShutdownRequestTests(unittest.TestCase):
    def test_kill_server_sets_uvicorn_should_exit(self):
        fake_server = SimpleNamespace(should_exit=False)
        app_module.mm.set_uvicorn_server(fake_server)
        self.addCleanup(app_module.mm.set_uvicorn_server, None)
        result = run_async(home_router.kill_server(), timeout=2)
        self.assertEqual(result, 'success')
        self.assertTrue(fake_server.should_exit)

    def test_uvicorn_factory_registers_server(self):
        fake_server = SimpleNamespace()
        with patch('uvicorn.Config') as config, \
                patch('uvicorn.Server', return_value=fake_server) as server, \
                patch.object(server_module.mm, 'set_uvicorn_server') as register:
            result = server_module.create_uvicorn_server('127.0.0.1', 22288)
            self.assertIs(result, fake_server)
            config.assert_called_once_with(
                'module.server.app:fastapi_app',
                host='127.0.0.1',
                port=22288,
                factory=True,
            )
            server.assert_called_once_with(config.return_value)
            register.assert_called_once_with(fake_server)

    def test_cli_key_is_injected_before_server_creation(self):
        fake_server = SimpleNamespace(run=Mock())
        with patch.dict(os.environ, {}, clear=False), \
                patch.object(sys, 'argv', ['server.py', '-k', 'static-admin-secret']), \
                patch.object(server_module, 'ensure_ocr_server_started'), \
                patch.object(server_module, 'create_uvicorn_server', return_value=fake_server) as create, \
                patch.object(server_module, 'shutdown_ocr_server'):
            server_module.fun(None)
            self.assertEqual(os.environ['OAS_API_KEY'], 'static-admin-secret')
            create.assert_called_once()
            fake_server.run.assert_called_once_with()

    def test_fastapi_factory_also_accepts_legacy_key(self):
        with patch.dict(os.environ, {}, clear=False), \
                patch.object(sys, 'argv', ['server.py', '-k', 'factory-secret']):
            app_module.fastapi_app()
            self.assertEqual(os.environ['OAS_API_KEY'], 'factory-secret')

    def test_manager_shutdown_disposes_scripts_and_closes_ipc(self):
        class FakeIPC:
            def __init__(self):
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

            def empty(self):
                return True

            def poll(self):
                return False

        async def scenario():
            state_queue = FakeIPC()
            log_pipe_in = FakeIPC()
            log_pipe_out = FakeIPC()
            with patch.object(ConfigManager, 'all_script_files', return_value=['demo']), \
                    patch.object(process_module.multiprocessing, 'Pipe',
                                 side_effect=lambda duplex: (log_pipe_out, log_pipe_in)), \
                    patch.object(process_module.multiprocessing, 'Queue',
                                 side_effect=lambda: state_queue):
                process = process_module.ScriptProcess('demo')
            process._collect_final_async = AsyncMock()
            process._remove_from_instance_queue = Mock()

            with patch.object(ConfigManager, 'all_script_files', return_value=[]):
                manager = MainManager(start_background=False)
            manager.script_process = {'demo': process}
            await manager.shutdown()
            self.assertTrue(process._disposed)
            self.assertEqual(state_queue.close_calls, 1)
            self.assertEqual(log_pipe_in.close_calls, 1)
            self.assertEqual(log_pipe_out.close_calls, 1)
            await manager.shutdown()
            self.assertEqual(state_queue.close_calls, 1)
            self.assertEqual(log_pipe_in.close_calls, 1)
            self.assertEqual(log_pipe_out.close_calls, 1)

        run_async(scenario(), timeout=5)


class ArgumentLogTests(unittest.TestCase):
    def test_raw_value_is_not_logged(self):
        class FakeModel:
            def script_set_arg(self, *args):
                return True

        class FakeConfig:
            model = FakeModel()

            @contextmanager
            def transaction(self):
                yield

            def reload(self):
                pass

        secret = 'raw-value-must-not-appear'
        with patch.object(script_router.mm, 'config_cache', return_value=FakeConfig()), \
                patch('module.logger.logger.info') as log:
            result = run_async(script_router.script_task(
                'script', 'task', 'group', 'argument', 'string', secret
            ), timeout=2)
        self.assertTrue(result)
        rendered = '\n'.join(str(call) for call in log.call_args_list)
        self.assertNotIn(secret, rendered)
        self.assertIn('types=string', rendered)


def tearDownModule():
    run_async(app_module.mm.shutdown(), timeout=6)


if __name__ == '__main__':
    unittest.main()
