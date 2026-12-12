import asyncio
import json
import os
import secrets
import socket
import sys
import unittest
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import patch

import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import StreamingResponse
from websockets.exceptions import InvalidHandshake
from websockets.legacy.client import connect

# Skip module.server's file logger without substituting any authentication code.
server_package = sys.modules.get('module.server')
if server_package is None:
    server_package = ModuleType('module.server')
    server_package.__path__ = [str(Path(__file__).resolve().parents[3] / 'module' / 'server')]
with patch.dict(sys.modules, {'module.server': server_package}), patch.dict(os.environ, OASX_LAUNCH_ID=''):
    from module.server import auth_router
    from module.server.auth import AuthService
    from module.server.auth_middleware import AuthMiddleware


HOST = '127.0.0.1'
TIMEOUT = 2
READY = b'data: ready\n\n'
ALIVE = b'data: alive\n\n'


class IdleStream:
    def __init__(self):
        self.emit = asyncio.Event()
        self.cleaned = asyncio.Event()

    async def events(self):
        try:
            yield READY
            await self.emit.wait()
            yield ALIVE
            await asyncio.Event().wait()
        finally:
            self.cleaned.set()


class AuthLiveTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        service = AuthService(Path(temp.name) / 'auth.json')
        for override in (patch.dict(os.environ, OAS_API_KEY=''),
                         patch.object(auth_router, 'get_auth_service', return_value=service)):
            override.start()
            self.addCleanup(override.stop)

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(sock.close)
        sock.bind((HOST, 0))
        self.port = sock.getsockname()[1]
        self.streams = {}
        config = uvicorn.Config(
            self.make_app(service), host=HOST, port=self.port, access_log=False, log_config=None,
            proxy_headers=False, lifespan='off', ws_ping_interval=None, timeout_graceful_shutdown=1,
        )
        self.server = uvicorn.Server(config)
        self.serving = asyncio.create_task(self.server.serve(sockets=[sock]))
        self.addAsyncCleanup(self.stop_server)
        await asyncio.wait_for(self.wait_started(), TIMEOUT)

        self.original = await self.pair('first')
        self.peer = await self.open_channels(await self.pair('peer'), 'peer')
        self.old = await self.open_channels(self.original, 'first')

    async def wait_started(self):
        while not self.server.started:
            if self.serving.done():
                await self.serving
                self.fail('Server exited before startup')
            await asyncio.sleep(0.01)

    async def stop_server(self):
        self.server.should_exit = True
        await asyncio.wait_for(self.serving, TIMEOUT)

    def make_app(self, service):
        app = FastAPI()
        app.include_router(auth_router.auth_app)
        app.add_middleware(AuthMiddleware, service=service, host=HOST, port=self.port,
                           allowed_networks=[HOST], allowed_hosts=[HOST], allowed_origins=[],
                           loopback_exempt=False)

        @app.websocket('/ws')
        async def echo(ws: WebSocket):
            await ws.accept()
            async for message in ws.iter_text():
                await ws.send_text(message)

        @app.get('/events')
        async def events(request: Request):
            stream = IdleStream()
            self.streams[request.scope['auth_record']['client_id']] = stream
            return StreamingResponse(stream.events(), media_type='text/event-stream')

        return app

    async def request(self, method, path, token=None, body=None):
        conn = HTTPConnection(HOST, self.port, timeout=TIMEOUT)
        self.addCleanup(conn.close)
        headers = {'Content-Type': 'application/json'} if body else {}
        if token:
            headers['Authorization'] = f'Bearer {token}'
        await asyncio.to_thread(conn.request, method, path, body, headers)
        response = await asyncio.to_thread(conn.getresponse)
        self.addCleanup(response.close)
        self.assertEqual(response.status, 200, path)
        return response

    async def post(self, path, token=None, **body):
        response = await self.request('POST', path, token, json.dumps(body))
        return await asyncio.to_thread(json.load, response)

    async def pair(self, client_id):
        started = await self.post('/auth/pair/start')
        paired = await self.post('/auth/pair', code=started['code'], client_id=client_id)
        return paired['token']

    async def open_channels(self, token, client_id):
        protocol = f'oas.{token}'
        try:
            ws = await connect(f'ws://{HOST}:{self.port}/ws', subprotocols=[protocol],
                               ping_interval=None, open_timeout=TIMEOUT, close_timeout=0.4)
        except (InvalidHandshake, ValueError) as error:
            raise AssertionError(f'WS handshake failed: {type(error).__name__}') from None
        self.addAsyncCleanup(ws.close)
        self.assertTrue(ws.subprotocol == protocol)
        sse = await self.request('GET', '/events', token)
        self.assertEqual(sse.headers.get_content_type(), 'text/event-stream')
        self.assertTrue(sse.chunked)
        self.assertEqual(await asyncio.to_thread(sse.read, len(READY)), READY)
        stream = self.streams[client_id]
        self.assertFalse(stream.cleaned.is_set())
        self.assertTrue(ws.open)
        return ws, sse, stream

    async def assert_replaced(self, replacement=None):
        ws, sse, stream = self.old
        # A truncated chunked response raises IncompleteRead, not a clean EOF.
        closed, tail, cleaned = await asyncio.gather(
            asyncio.wait_for(ws.wait_closed(), TIMEOUT), asyncio.to_thread(sse.read, 1),
            asyncio.wait_for(stream.cleaned.wait(), TIMEOUT), return_exceptions=True,
        )
        observed = (ws.close_code if closed is None else None, tail == b'', cleaned is True)
        with self.subTest('idle WS code, SSE EOF, SSE cleanup'):
            self.assertEqual(observed, (1008, True, True))

        peer_ws, peer_sse, peer_stream = self.peer
        await asyncio.wait_for(peer_ws.send('echo'), TIMEOUT)
        self.assertEqual(await asyncio.wait_for(peer_ws.recv(), TIMEOUT), 'echo')
        peer_stream.emit.set()
        self.assertEqual(await asyncio.to_thread(peer_sse.read, len(ALIVE)), ALIVE)
        if replacement is None:
            replacement = await self.pair('first')
        await self.open_channels(replacement, 'first')

    async def test_revoke(self):
        await self.post('/auth/revoke', self.original)
        await self.assert_replaced()

    async def test_rotate(self):
        rotated = await self.post('/auth/rotate', self.original)
        await self.assert_replaced(rotated['token'])

    async def test_rotate_commit(self):
        candidate = secrets.token_urlsafe(48)
        await self.post('/auth/rotate/commit', self.original, next_hash=AuthService.token_hash(candidate))
        await self.assert_replaced(candidate)

    async def test_pair_same_client_again(self):
        await self.assert_replaced(await self.pair('first'))


if __name__ == '__main__':
    unittest.main()
