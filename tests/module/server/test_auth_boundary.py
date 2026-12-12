import asyncio
import json
import os
import socket
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI, Request, WebSocket

from module.server.auth import AuthService
from module.server.auth_middleware import AuthMiddleware
from module.server.auth_router import auth_app


HOST = '127.0.0.1:22288'


def run_async(coroutine):
    return asyncio.run(asyncio.wait_for(coroutine, timeout=5))


def http_scope(method, path, headers=None, client=('127.0.0.1', 54321), body=b'', scheme='http'):
    raw_headers = {'host': HOST}
    raw_headers.update(headers or {})
    return {
        'type': 'http',
        'asgi': {'version': '3.0'},
        'http_version': '1.1',
        'method': method,
        'scheme': scheme,
        'path': path,
        'raw_path': path.encode(),
        'query_string': b'',
        'headers': [(k.lower().encode(), str(v).encode()) for k, v in raw_headers.items()],
        'client': client,
        'server': ('127.0.0.1', 22288),
    }


async def http_call(app, scope):
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {'type': 'http.request', 'body': scope.get('body', b''), 'more_body': False}
        return {'type': 'http.disconnect'}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    start = next(message for message in messages if message['type'] == 'http.response.start')
    body = b''.join(message.get('body', b'') for message in messages
                    if message['type'] == 'http.response.body')
    headers = {key.decode().lower(): value.decode() for key, value in start['headers']}
    try:
        payload = json.loads(body) if body else None
    except json.JSONDecodeError:
        payload = body
    return start['status'], headers, payload


def json_scope(method, path, value, headers=None, client=('127.0.0.1', 54321)):
    headers = dict(headers or {})
    headers['content-type'] = 'application/json'
    scope = http_scope(method, path, headers, client, json.dumps(value).encode())
    scope['body'] = json.dumps(value).encode()
    return scope


class AuthBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.service = AuthService(Path(self.temp.name) / 'auth.json')
        self.app = self.make_app()
        self.router_patch = patch('module.server.auth_router.get_auth_service', return_value=self.service)
        self.router_patch.start()

    def make_app(self, loopback_exempt=None, allowed_networks=None):
        app = FastAPI()
        app.include_router(auth_app)

        @app.get('/test')
        async def public_test():
            return {'success': True}

        @app.get('/protected')
        async def protected(request: Request):
            return {
                'client_id': (request.scope.get('auth_record') or {}).get('client_id'),
                'loopback': request.scope.get('auth_loopback'),
            }

        @app.websocket('/ws/demo')
        async def websocket_demo(websocket: WebSocket):
            await websocket.accept()
            await websocket.send_json({
                'client_id': (websocket.scope.get('auth_record') or {}).get('client_id')
            })
            await websocket.close()

        app.add_middleware(
            AuthMiddleware,
            service=self.service,
            host='127.0.0.1',
            port=22288,
            allowed_hosts=['example.com'],
            allowed_origins=['http://allowed.test'],
            loopback_exempt=loopback_exempt,
            allowed_networks=allowed_networks,
        )
        return app

    def tearDown(self):
        self.router_patch.stop()
        self.temp.cleanup()

    def token(self, client_id='test-client'):
        started = self.service.start_pair('127.0.0.1')
        return self.service.pair(started['code'], client_id, '127.0.0.1')['token']

    def test_static_admin_bearer_works_but_cannot_rotate_or_revoke(self):
        with patch.dict(os.environ, {'OAS_API_KEY': 'static-admin-secret'}):
            headers = {
                'host': 'example.com:22288',
                'authorization': 'Bearer static-admin-secret',
            }
            status, _, payload = run_async(http_call(self.app, http_scope(
                'GET', '/protected', headers, ('192.168.31.20', 54321))))
            self.assertEqual(status, 200)
            self.assertEqual(payload['client_id'], 'admin')
            status, _, _ = run_async(http_call(self.app, http_scope(
                'POST', '/auth/rotate', headers, ('192.168.31.20', 54321))))
            self.assertEqual(status, 403)
            status, _, _ = run_async(http_call(self.app, http_scope(
                'POST', '/auth/revoke', headers, ('192.168.31.20', 54321))))
            self.assertEqual(status, 403)
            status, _, status_payload = run_async(http_call(self.app, http_scope(
                'GET', '/auth/status', headers, ('192.168.31.20', 54321))))
            self.assertEqual(status, 200)
            self.assertTrue(status_payload['paired'])
            self.assertTrue(status_payload['admin_configured'])

    def test_pair_rest_rotate_revoke_and_old_token_rejection(self):
        status, _, started = run_async(http_call(self.app, json_scope('POST', '/auth/pair/start', {})))
        self.assertEqual(status, 200)
        self.assertRegex(started['code'], r'^\d{8}$')
        status, _, paired = run_async(http_call(self.app, json_scope(
            'POST', '/auth/pair', {'code': started['code'], 'client_id': 'test-client'})))
        self.assertEqual(status, 200)
        old_token = paired['token']
        headers = {'authorization': f'Bearer {old_token}'}
        status, _, _ = run_async(http_call(self.app, http_scope('GET', '/protected', headers)))
        self.assertEqual(status, 200)

        status, _, rotated = run_async(http_call(self.app, http_scope('POST', '/auth/rotate', headers)))
        self.assertEqual(status, 200)
        new_token = rotated['token']
        self.assertNotEqual(new_token, old_token)
        status, _, _ = run_async(http_call(self.app, http_scope('GET', '/protected', headers)))
        self.assertEqual(status, 401)
        new_headers = {'authorization': f'Bearer {new_token}'}
        status, _, _ = run_async(http_call(self.app, http_scope('GET', '/protected', new_headers)))
        self.assertEqual(status, 200)
        status, _, revoked = run_async(http_call(self.app, http_scope('POST', '/auth/revoke', new_headers)))
        self.assertEqual(status, 200)
        self.assertEqual(revoked, {'success': True})
        status, _, _ = run_async(http_call(self.app, http_scope('GET', '/protected', new_headers)))
        self.assertEqual(status, 401)

    def test_status_and_commit_are_bound_to_current_bearer(self):
        import secrets

        token = self.token()
        other = self.token('second')
        headers = {'authorization': f'Bearer {token}'}
        status, _, public = run_async(http_call(self.app, http_scope('GET', '/auth/status')))
        self.assertEqual(status, 200)
        self.assertTrue(public['paired'])
        self.assertFalse(public['authenticated'])
        self.assertIsNone(public['client_id'])
        self.assertEqual(public['client_token_count'], 0)
        self.assertIsNone(public['created_at'])
        candidate = secrets.token_urlsafe(48)
        digest = self.service.token_hash(candidate)
        scope = json_scope('POST', '/auth/rotate/commit', {'next_hash': digest}, headers)
        status, _, payload = run_async(http_call(self.app, scope))
        self.assertEqual(status, 200)
        self.assertEqual(payload, {'success': True, 'client_id': 'test-client'})
        self.assertNotIn(candidate, self.service.path.read_text(encoding='utf-8'))
        status, _, _ = run_async(http_call(self.app, http_scope('GET', '/auth/status', headers)))
        self.assertEqual(status, 401)
        headers = {'authorization': f'Bearer {candidate}'}
        status, _, result = run_async(http_call(self.app, http_scope('GET', '/auth/status', headers)))
        self.assertEqual(status, 200)
        self.assertTrue(result['authenticated'])
        self.assertEqual(result['client_id'], 'test-client')
        self.assertEqual(result['client_token_count'], 1)
        self.assertEqual(result['created_at'], self.service._iso(self.service.validate(candidate)['created_at']))
        self.assertEqual(self.service.validate(other)['client_id'], 'second')

    def test_status_and_commit_recheck_after_middleware(self):
        other = AuthService(self.service.path)
        validate = self.service.validate

        def revoke_after_validation(token):
            record = validate(token)
            other.revoke(other.token_hash(token))
            return record

        for path in ['/auth/status', '/auth/rotate/commit']:
            headers = {'authorization': f'Bearer {self.token()}'}
            scope = (http_scope('GET', path, headers) if path == '/auth/status' else
                     json_scope('POST', path, {'next_hash': other.token_hash('next')}, headers))
            with patch.object(self.service, 'validate', side_effect=revoke_after_validation):
                status, _, _ = run_async(http_call(self.app, scope))
            self.assertEqual(status, 401)
            self.assertFalse(other.has_tokens())

    def test_commit_rejects_untrusted_inputs_without_echo(self):
        app = self.make_app(loopback_exempt=True)
        token = self.token()
        other = self.token('second')
        candidate = self.service.token_hash('candidate')

        def check(bearer, body, expected):
            headers = {'authorization': f'Bearer {bearer}'} if bearer else {}
            scope = json_scope('POST', '/auth/rotate/commit', body, headers)
            status, _, result = run_async(http_call(app, scope))
            self.assertEqual(status, expected)
            self.assertNotIn(candidate, json.dumps(result))

        with patch.dict(os.environ, {'OAS_API_KEY': 'static-admin-secret'}):
            for bearer, expected in [(None, 401), ('invalid', 401), ('static-admin-secret', 403)]:
                check(bearer, {'next_hash': candidate}, expected)
            for conflict in [token, other, 'static-admin-secret']:
                check(token, {'next_hash': self.service.token_hash(conflict)}, 409)
            for invalid in [None, 123, 'a' * 63, 'A' * 64, 'g' * 64, candidate + '\n']:
                check(token, {'next_hash': invalid}, 400)
            for body in [[], {}, {'token': 'candidate'}, {'next_hash': candidate, 'client_id': 'second'}]:
                check(token, body, 400)
        self.assertIsNone(self.service.validate('candidate'))
        self.assertIsNotNone(self.service.validate(token))
        self.assertIsNotNone(self.service.validate(other))

    def test_public_status_and_loopback_boundary(self):
        remote = ('192.168.31.20', 54321)
        status, _, _ = run_async(http_call(self.app, http_scope(
            'GET', '/test', {'host': 'example.com:22288'}, remote)))
        self.assertEqual(status, 200)
        status, _, _ = run_async(http_call(self.app, http_scope(
            'GET', '/protected', {'host': 'example.com:22288'}, remote)))
        self.assertEqual(status, 401)
        status, _, _ = run_async(http_call(self.app, http_scope('GET', '/protected')))
        self.assertEqual(status, 401)
        status, _, _ = run_async(http_call(self.app, http_scope('GET', '/protected', {'host': 'evil.test'})))
        self.assertEqual(status, 400)
        status, _, _ = run_async(http_call(self.app, http_scope('GET', '/docs', {'host': 'example.com:22288'}, remote)))
        self.assertEqual(status, 401)
        status, _, _ = run_async(http_call(self.app, http_scope('GET', '/auth/status', {'host': 'example.com:22288'}, remote)))
        self.assertEqual(status, 200)

    def test_launch_proof_is_bound_to_local_probe_and_challenge(self):
        import hmac
        import secrets

        def query(headers, peer='127.0.0.1'):
            scope = http_scope('GET', '/auth/status', headers, (peer, 12345))
            status, _, body = run_async(http_call(self.app, scope))
            self.assertEqual(status, 200)
            return body

        key, challenge = secrets.token_hex(32), secrets.token_hex(32)
        headers = {'x-oasx-launch-probe': '1', 'x-oasx-challenge': challenge}
        with patch('module.server.auth._LAUNCH_ID', key):
            proof = query(headers)['launch_proof']
            self.assertEqual(proof, hmac.digest(bytes.fromhex(key), challenge.encode('ascii'), 'sha256').hex())
            self.assertNotEqual(query({**headers, 'x-oasx-challenge': secrets.token_hex(32)})['launch_proof'], proof)
            self.assertNotIn('launch_proof', query(headers, '192.168.31.20'))
            self.assertNotIn('launch_proof', query({'x-oasx-challenge': challenge}))
            self.assertNotIn('launch_proof', query({**headers, 'x-oasx-challenge': 'invalid'}))
            self.assertFalse(self.service.has_tokens())
            with patch.dict(os.environ, {'OAS_API_KEY': secrets.token_hex(32)}):
                self.assertNotIn('launch_proof', query(headers))
            token = self.token()
            self.assertNotIn('launch_proof', query(headers))
            self.service.revoke(self.service.token_hash(token))
            self.assertFalse(query(headers)['paired'])
            self.assertNotIn('launch_proof', query(headers))

    def test_explicit_loopback_exemption_allows_passwordless_requests(self):
        exempt_app = self.make_app(loopback_exempt=True)
        status, _, payload = run_async(http_call(exempt_app, http_scope('GET', '/protected')))
        self.assertEqual(status, 200)
        self.assertTrue(payload['loopback'])
        with patch.dict(os.environ, {'OAS_AUTH_LOOPBACK_EXEMPT': 'true'}):
            env_app = self.make_app()
            status, _, _ = run_async(http_call(env_app, http_scope('GET', '/protected')))
            self.assertEqual(status, 200)

    def test_pair_start_rejects_non_loopback_socket(self):
        status, _, _ = run_async(http_call(self.app, json_scope(
            'POST', '/auth/pair/start', {}, {'host': 'example.com:22288'}, ('192.168.31.20', 54321))))
        self.assertEqual(status, 403)

    def test_origin_and_preflight_have_no_credentials(self):
        status, _, _ = run_async(http_call(self.app, http_scope('GET', '/test', {'origin': 'http://evil.test'})))
        self.assertEqual(status, 403)
        status, headers, _ = run_async(http_call(self.app, http_scope('GET', '/test', {'origin': 'http://allowed.test'})))
        self.assertEqual(status, 200)
        self.assertEqual(headers['access-control-allow-origin'], 'http://allowed.test')
        self.assertNotIn('access-control-allow-credentials', headers)
        status, headers, _ = run_async(http_call(self.app, http_scope(
            'OPTIONS', '/protected', {
                'origin': 'http://allowed.test',
                'access-control-request-method': 'POST',
                'access-control-request-headers': 'authorization,content-type',
            })))
        self.assertEqual(status, 200)
        self.assertNotIn('access-control-allow-credentials', headers)

    def test_lan_interface_host_accepts_valid_bearer(self):
        token = self.token()
        interfaces = {
            'Ethernet': [SimpleNamespace(family=socket.AF_INET, address='192.168.31.17')],
        }
        with patch('module.server.auth_middleware.psutil.net_if_addrs', return_value=interfaces):
            status, _, payload = run_async(http_call(self.app, http_scope(
                'GET', '/protected', {
                    'host': '192.168.31.17:22288',
                    'authorization': f'Bearer {token}',
                }, ('192.168.31.20', 54321))))
        self.assertEqual(status, 200)
        self.assertEqual(payload['client_id'], 'test-client')

    def test_emulator_alias_host_accepts_valid_bearer(self):
        token = self.token()
        status, _, payload = run_async(http_call(self.app, http_scope(
            'GET', '/protected', {
                'host': '10.0.2.2:22288',
                'authorization': f'Bearer {token}',
            }, ('192.168.31.20', 54321))))
        self.assertEqual(status, 200)
        self.assertEqual(payload['client_id'], 'test-client')

    def test_websocket_rejects_before_accept_and_selects_valid_subprotocol(self):
        remote = ('192.168.31.20', 54321)
        messages = run_async(self.websocket_call({'host': 'example.com:22288'}, remote))
        self.assertEqual(messages[0]['type'], 'websocket.close')
        self.assertEqual(messages[0]['code'], 1008)

        token = self.token()
        messages = run_async(self.websocket_call({
            'host': 'example.com:22288',
            'sec-websocket-protocol': f'oas.{token}',
        }, remote))
        self.assertEqual(messages[0]['type'], 'websocket.accept')
        self.assertEqual(messages[0]['subprotocol'], f'oas.{token}')

        exempt_app = self.make_app(loopback_exempt=True)
        messages = run_async(self.websocket_call({}, ('127.0.0.1', 54321), app=exempt_app))
        self.assertEqual(messages[0]['type'], 'websocket.accept')

    async def websocket_call(self, headers, client, scheme='ws', app=None):
        scope = {
            'type': 'websocket',
            'asgi': {'version': '3.0'},
            'scheme': scheme,
            'path': '/ws/demo',
            'raw_path': b'/ws/demo',
            'query_string': b'',
            'headers': [(key.lower().encode(), str(value).encode())
                        for key, value in {'host': HOST, **headers}.items()],
            'client': client,
            'server': ('127.0.0.1', 22288),
            'subprotocols': [],
        }
        messages = []
        connected = False

        async def receive():
            nonlocal connected
            if not connected:
                connected = True
                return {'type': 'websocket.connect'}
            return {'type': 'websocket.disconnect'}

        async def send(message):
            messages.append(message)

        await (app or self.app)(scope, receive, send)
        return messages

    def test_public_http_is_rejected_but_https_is_allowed(self):
        token = self.token()
        headers = {
            'host': 'example.com:22288',
            'authorization': f'Bearer {token}',
            'x-forwarded-for': '127.0.0.1',
        }
        public = ('203.0.113.10', 54321)
        status, _, payload = run_async(http_call(self.app, http_scope(
            'GET', '/protected', headers, public)))
        self.assertEqual(status, 403)
        self.assertIn('HTTPS/WSS', payload['detail'])
        status, _, payload = run_async(http_call(self.app, http_scope(
            'GET', '/protected', headers, public, scheme='https')))
        self.assertEqual(status, 200)
        self.assertEqual(payload['client_id'], 'test-client')

    def test_public_ws_is_rejected_but_wss_is_allowed(self):
        token = self.token()
        headers = {
            'host': 'example.com:22288',
            'sec-websocket-protocol': f'oas.{token}',
        }
        public = ('203.0.113.10', 54321)
        messages = run_async(self.websocket_call(headers, public, scheme='ws'))
        self.assertEqual(messages[0]['type'], 'websocket.close')
        self.assertEqual(messages[0]['code'], 1008)
        self.assertIn('HTTPS/WSS', messages[0]['reason'])
        messages = run_async(self.websocket_call(headers, public, scheme='wss'))
        self.assertEqual(messages[0]['type'], 'websocket.accept')
        self.assertEqual(messages[0]['subprotocol'], f'oas.{token}')

    def test_custom_cidr_list_is_enforced(self):
        custom_app = self.make_app(allowed_networks='203.0.113.0/24,10.0.0.0/8')
        token = self.token()
        headers = {
            'host': 'example.com:22288',
            'authorization': f'Bearer {token}',
        }
        status, _, _ = run_async(http_call(custom_app, http_scope(
            'GET', '/protected', headers, ('203.0.113.10', 54321))))
        self.assertEqual(status, 200)
        status, _, _ = run_async(http_call(custom_app, http_scope(
            'GET', '/protected', headers, ('198.51.100.10', 54321))))
        self.assertEqual(status, 403)

    def test_invalid_network_configuration_fails_closed(self):
        bad_app = self.make_app(allowed_networks='not-a-cidr')
        token = self.token()
        headers = {'authorization': f'Bearer {token}'}
        status, _, _ = run_async(http_call(bad_app, http_scope('GET', '/protected', headers)))
        self.assertEqual(status, 403)
        status, _, _ = run_async(http_call(bad_app, http_scope(
            'GET', '/protected', headers, scheme='https')))
        self.assertEqual(status, 200)

    def test_environment_origin_allowlist_is_applied(self):
        with patch.dict(os.environ, {'OAS_ALLOWED_ORIGINS': 'http://env.test'}):
            middleware = AuthMiddleware(
                self.app, service=self.service, host='127.0.0.1', port=22288,
            )
        self.assertIn(('http', 'env.test', 80), middleware.allowed_origins)

    def test_websocket_same_origin_is_allowed(self):
        token = self.token()
        messages = run_async(self.websocket_call({
            'sec-websocket-protocol': f'oas.{token}',
            'origin': 'http://127.0.0.1:22288',
        }, ('192.168.31.20', 54321)))
        self.assertEqual(messages[0]['type'], 'websocket.accept')
        self.assertEqual(messages[0]['subprotocol'], f'oas.{token}')
        messages = run_async(self.websocket_call({
            'origin': 'http://evil.test',
        }, ('192.168.31.20', 54321)))
        self.assertEqual(messages[0]['type'], 'websocket.close')
        self.assertEqual(messages[0]['code'], 1008)


if __name__ == '__main__':
    unittest.main()
