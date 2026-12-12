import asyncio
import os
import secrets
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from module.server.auth import AuthService
from module.server.auth_middleware import AuthMiddleware


class StreamRevocationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.service = AuthService(Path(temp.name) / 'auth.json')
        self.token = self.pair('first')
        self.digest = self.service.token_hash(self.token)
        self.tasks = []

    def pair(self, client):
        code = self.service.start_pair('127.0.0.1')['code']
        return self.service.pair(code, client, '127.0.0.1')['token']

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.assertEqual(len(self.service._streams), 0)

    async def open(self, app, ws=False, token=None, exempt=False):
        token = self.token if token is None else token
        headers = [(b'host', b'127.0.0.1:22288')]
        if token:
            headers.append((b'sec-websocket-protocol', b'oas.' + token.encode()) if ws else
                           (b'authorization', b'Bearer ' + token.encode()))
        scope = {'type': 'websocket' if ws else 'http', 'method': 'GET', 'path': '/test-stream',
                 'scheme': 'ws' if ws else 'http', 'headers': headers, 'client': ('127.0.0.1', 12345)}
        inbox, sent = asyncio.Queue(), []
        first = asyncio.Event()

        async def send(message):
            sent.append(message)
            first.set()

        middleware = AuthMiddleware(app, service=self.service, host='127.0.0.1', port=22288,
                                    allowed_networks=['127.0.0.0/8'], loopback_exempt=exempt)
        task = asyncio.create_task(middleware(scope, inbox.get, send))
        self.tasks.append(task)
        await asyncio.wait_for(first.wait(), 2)
        return task, inbox, sent

    async def test_revoked_socket_blocks_queued_input_and_external_broadcast(self):
        received, sender = [], []
        cleaned = asyncio.Event()

        async def app(scope, receive, send):
            sender.append(send)
            await send({'type': 'websocket.accept'})
            try:
                event = await receive()
                if event['type'] == 'websocket.receive':
                    received.append(event['text'])
            finally:
                cleaned.set()
                await send({'type': 'websocket.close', 'code': 1000})

        task, inbox, sent = await self.open(app, ws=True)
        self.service.revoke(self.digest)
        inbox.put_nowait({'type': 'websocket.receive', 'text': 'test-command'})
        try:
            await sender[0]({'type': 'websocket.send', 'text': 'stale'})
        except (OSError, RuntimeError):
            pass
        await asyncio.wait_for(task, 1)
        self.assertFalse(received)
        self.assertTrue(cleaned.is_set())
        self.assertEqual([m['type'] for m in sent], ['websocket.accept', 'websocket.close'])
        self.assertEqual(sent[-1]['code'], 1008)

    async def test_idle_sse_closes_on_commit_even_without_route_suffix(self):
        cleaned = asyncio.Event()

        async def app(scope, receive, send):
            try:
                await send({'type': 'http.response.start', 'status': 200,
                            'headers': [(b'content-type', b'Text/Event-Stream; charset=utf-8')]})
                await asyncio.Event().wait()
            finally:
                cleaned.set()

        task, _, sent = await self.open(app)
        self.service.rotate_commit(self.digest, secrets.token_hex(32))
        await asyncio.wait_for(task, 1)
        self.assertTrue(cleaned.is_set())
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[-1]['type'], 'http.response.body')
        self.assertFalse(sent[-1].get('more_body', False))
        self.assertFalse(sent[-1].get('body'))

    async def test_second_service_revokes_idle_push_only_websocket(self):
        async def app(scope, receive, send):
            await send({'type': 'websocket.accept'})
            await asyncio.Event().wait()

        task, _, sent = await self.open(app, ws=True)
        other = AuthService(self.service.path)
        await asyncio.to_thread(other.revoke, self.digest)
        await asyncio.wait_for(task, 2)
        self.assertEqual(sent[-1].get('code'), 1008)

    async def test_push_racing_revocation_sends_one_policy_close(self):
        async def push(scope, receive, send):
            await send({'type': 'websocket.accept'})
            self.service.revoke(self.digest)
            await send({'type': 'websocket.send', 'bytes': b'stale'})

        task, _, sent = await self.open(push, ws=True)
        await asyncio.wait_for(task, 1)
        self.assertEqual([m['type'] for m in sent], ['websocket.accept', 'websocket.close'])
        self.assertEqual(sent[-1]['code'], 1008)

    async def test_buffered_pushes_allow_revocation_to_run(self):
        async def app(scope, receive, send):
            await send({'type': 'websocket.accept'})
            asyncio.get_running_loop().call_soon(self.service.revoke, self.digest)
            for _ in range(32):
                await send({'type': 'websocket.send', 'bytes': b'frame'})
            await send({'type': 'websocket.close', 'code': 1000})

        task, _, sent = await self.open(app, ws=True)
        await asyncio.wait_for(task, 1)
        self.assertEqual(sent[-1].get('code'), 1008)
        self.assertLess(sum(m['type'] == 'websocket.send' for m in sent), 32)

    async def test_store_read_failure_during_command_closes_without_delivery(self):
        received = []

        async def app(scope, receive, send):
            await send({'type': 'websocket.accept'})
            message = await receive()
            if message['type'] == 'websocket.receive':
                received.append(message['text'])

        task, inbox, sent = await self.open(app, ws=True)
        with patch.object(self.service, '_read_from_disk', side_effect=OSError('read failed')):
            inbox.put_nowait({'type': 'websocket.receive', 'text': 'command'})
            await asyncio.wait_for(task, 1)
        self.assertFalse(received)
        self.assertEqual(sent[-1].get('code'), 1008)
        self.assertIsNotNone(self.service.validate(self.token))

    async def test_revoke_between_authentication_and_subscription(self):
        async def app(scope, receive, send):
            self.fail('A revoked socket reached the handler')

        validate = self.service.validate

        def revoke_on_return(token):
            record = validate(token)
            self.service.revoke(self.digest)
            return record

        with patch.object(self.service, 'validate', side_effect=revoke_on_return):
            task, _, sent = await self.open(app, ws=True)
            await asyncio.wait_for(task, 1)
        self.assertEqual([m['type'] for m in sent], ['websocket.close'])
        self.assertEqual(sent[0]['code'], 1008)

    async def test_sse_rejected_if_revoked_before_headers(self):
        async def app(scope, receive, send):
            self.service.revoke(self.digest)
            await send({'type': 'http.response.start', 'status': 200,
                        'headers': [(b'content-type', b'text/event-stream')]})
            await send({'type': 'http.response.body', 'body': b'stale', 'more_body': True})

        task, _, sent = await self.open(app)
        await asyncio.wait_for(task, 1)
        self.assertEqual([m['type'] for m in sent], ['http.response.start', 'http.response.body'])
        self.assertEqual(sent[0]['status'], 401)
        self.assertEqual(sent[1]['body'], b'')

    async def test_replace_succeeded_but_write_reported_an_error(self):
        async def app(scope, receive, send):
            await send({'type': 'websocket.accept'})
            await receive()

        persist = self.service._persist_locked

        def after_replace(tokens):
            persist(tokens)
            raise OSError('after replace')

        task, _, sent = await self.open(app, ws=True)
        with patch.object(self.service, '_persist_locked', side_effect=after_replace):
            with self.assertRaises(OSError):
                self.service.revoke(self.digest)
        await asyncio.wait_for(task, 1)
        self.assertIsNone(self.service.validate(self.token))
        self.assertEqual(sent[-1]['code'], 1008)

    async def test_no_interference_with_json_or_failed_mutation(self):
        release = asyncio.Event()

        async def finite(scope, receive, send):
            await send({'type': 'http.response.start', 'status': 200,
                        'headers': [(b'content-type', b'application/json')]})
            await release.wait()
            await send({'type': 'http.response.body', 'body': b'{}'})

        async def ws(scope, receive, send):
            await send({'type': 'websocket.accept'})
            await release.wait()
            await send({'type': 'websocket.close', 'code': 1000})

        body, _, response = await self.open(finite)
        socket, _, events = await self.open(ws, ws=True)
        with patch.object(self.service, '_persist_locked', side_effect=OSError('not committed')):
            with self.assertRaises(OSError):
                self.service.revoke(self.digest)
        release.set()
        await asyncio.gather(body, socket)
        self.service.revoke(self.digest)
        self.assertEqual(response[-1]['body'], b'{}')
        self.assertEqual([e.get('code') for e in events], [None, 1000])

    async def test_exempt_and_admin_streams_survive_unrelated_change(self):
        done = asyncio.Event()

        async def ws(scope, receive, send):
            await send({'type': 'websocket.accept'})
            await done.wait()
            await send({'type': 'websocket.send', 'text': 'ok'})
            await send({'type': 'websocket.close', 'code': 1000})

        admin = secrets.token_urlsafe(32)
        with patch.dict(os.environ, {'OAS_API_KEY': admin}):
            first, _, a = await self.open(ws, ws=True, token=admin)
            second, _, b = await self.open(ws, ws=True, token='', exempt=True)
            third, _, c = await self.open(ws, ws=True, token=self.pair('second'))
            self.service.revoke(self.digest)
            done.set()
            await asyncio.wait_for(asyncio.gather(first, second, third), 2)
            for events in (a, b, c):
                self.assertEqual([e['type'] for e in events], ['websocket.accept', 'websocket.send', 'websocket.close'])
                self.assertEqual(events[-1]['code'], 1000)
