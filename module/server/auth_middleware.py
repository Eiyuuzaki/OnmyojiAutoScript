import asyncio
import ipaddress
import json
import os
import socket
import time
from contextlib import suppress
from dataclasses import dataclass
from urllib.parse import urlsplit

import anyio
import psutil
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

from module.server.auth import get_auth_service


_PUBLIC_PATHS = {
    '/test': {'GET'},
    '/auth/status': {'GET'},
    '/auth/pair/start': {'POST'},
    '/auth/pair': {'POST'},
}
_TOKEN_REQUIRED_PATHS = {'/auth/rotate', '/auth/rotate/commit', '/auth/revoke'}
_CORS_METHODS = {'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'}
_CORS_HEADERS = {'authorization', 'content-type'}
_DEFAULT_HTTP_NETWORKS = (
    '127.0.0.0/8',
    '::1/128',
    '10.0.0.0/8',
    '172.16.0.0/12',
    '192.168.0.0/16',
    'fc00::/7',
    'fe80::/10',
)


@dataclass(frozen=True)
class ServerPolicy:
    host: str
    port: int


_policy = ServerPolicy('0.0.0.0', 22288)


def configure_auth(host: str, port: int) -> None:
    global _policy
    _policy = ServerPolicy(host, int(port))


def get_auth_policy() -> ServerPolicy:
    return _policy


def _host_parts(raw: str):
    if not isinstance(raw, str):
        return None
    raw = raw.strip()
    if not raw or any(c.isspace() for c in raw) or any(c in raw for c in '/\\@?#'):
        return None
    host = raw
    port = None
    try:
        if raw.startswith('['):
            end = raw.find(']')
            if end < 0:
                return None
            host = raw[1:end]
            suffix = raw[end + 1:]
            if suffix:
                if not suffix.startswith(':') or not suffix[1:].isdigit():
                    return None
                port = int(suffix[1:])
            ipaddress.ip_address(host)
        else:
            if raw.count(':') > 1:
                return None
            if ':' in raw:
                host, port_text = raw.rsplit(':', 1)
                if not port_text.isdigit():
                    return None
                port = int(port_text)
            if not host or len(host) > 253 or '..' in host:
                return None
            try:
                ipaddress.ip_address(host)
            except ValueError:
                labels = host.rstrip('.').split('.')
                if any(not label or len(label) > 63 or label.startswith('-') or label.endswith('-')
                       or not all(c.isalnum() or c == '-' for c in label) for label in labels):
                    return None
        if port is not None and not 1 <= port <= 65535:
            return None
        return host.rstrip('.').lower(), port
    except ValueError:
        return None


def _is_loopback_host(host: str) -> bool:
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_loopback_client(scope) -> bool:
    client = scope.get('client')
    if not client:
        return False
    try:
        return ipaddress.ip_address(client[0]).is_loopback
    except (ValueError, TypeError, IndexError):
        return False


def _origin_parts(origin: str):
    try:
        parsed = urlsplit(origin)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            return None
        if parsed.username is not None or parsed.password is not None:
            return None
        if parsed.path not in ('', '/') or parsed.query or parsed.fragment:
            return None
        host = parsed.hostname.rstrip('.').lower()
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        return parsed.scheme, host, port
    except (ValueError, UnicodeError):
        return None


class _StreamGuard:
    def __init__(self, middleware, digest, websocket, receive, send):
        self.middleware = middleware
        self.digest = digest
        self.websocket = websocket
        self.receive = receive
        self.send = send
        self.loop = asyncio.get_running_loop()
        self.cancel = anyio.CancelScope()
        self.active = self.revoked = self.started = self.closed = False
        self.watched = self.monitor_started = False

    def revoke(self):
        # 写入来自线程池，收发路径必须先看到失效标记，不能等事件循环调度。
        self.revoked = True
        with suppress(RuntimeError):
            self.loop.call_soon_threadsafe(self._cancel_active)

    def _cancel_active(self):
        if self.active:
            self.cancel.cancel()

    async def _start(self):
        self.active = True
        self.service = self.middleware.service or get_auth_service()
        self.service.watch_stream(self.digest, self.revoke)
        self.watched = True
        self.middleware._start_monitor(self.service)
        self.monitor_started = True
        # 先订阅再复核，避免握手与首次发送之间漏掉撤销。
        await run_in_threadpool(self.service.refresh_streams)

    async def _receive(self):
        message = await self.receive()
        if message['type'] == 'websocket.disconnect':
            self.closed = True
        elif message['type'] == 'websocket.receive' and not self.revoked:
            await run_in_threadpool(self.service.refresh_streams)
        if self.revoked:
            return {'type': 'websocket.disconnect', 'code': 1008}
        return message

    async def _send(self, message):
        kind = message['type']
        if kind == 'http.response.start':
            content_type = Headers(raw=message.get('headers', [])).get('content-type', '')
            if content_type.partition(';')[0].strip().lower() == 'text/event-stream':
                await self._start()
        elif self.active and kind in ('websocket.send', 'http.response.body'):
            # 缓冲未满时，连续发送可能一直不让出事件循环。
            await anyio.lowlevel.checkpoint()
        if self.revoked or self.closed:
            if kind not in ('websocket.send', 'http.response.body'):
                return
            # 广播可能运行在另一个事件循环，不能取消广播任务。
            if self.revoked and asyncio.get_running_loop() is self.loop:
                self._cancel_active()
                await anyio.lowlevel.checkpoint()
            raise ConnectionError('Stream closed')
        if kind == 'websocket.close' or (kind == 'http.response.body' and not message.get('more_body')):
            self.closed = True
        if kind in ('http.response.start', 'websocket.accept'):
            self.started = True
        await self.send(message)

    async def run(self, scope):
        with self.cancel:
            try:
                if self.websocket:
                    await self._start()
                if not self.revoked:
                    await self.middleware.app(scope, self._receive if self.websocket else self.receive, self._send)
            finally:
                if self.active:
                    self.active = False
                    if self.watched:
                        self.watched = False
                        self.service.unwatch_stream(self.digest, self.revoke)
                    if self.monitor_started:
                        self.monitor_started = False
                        self.middleware._stop_monitor()
        if not self.revoked or self.closed:
            return
        self.closed = True
        with suppress(OSError, RuntimeError):
            if self.websocket:
                await self.send({'type': 'websocket.close', 'code': 1008, 'reason': 'Authorization expired'})
            else:
                if not self.started:
                    await self.send({'type': 'http.response.start', 'status': 401, 'headers': []})
                await self.send({'type': 'http.response.body', 'body': b'', 'more_body': False})


class AuthMiddleware:
    def __init__(self, app, service=None, host=None, port=None,
                 allowed_hosts=None, allowed_origins=None, loopback_exempt=None,
                 allowed_networks=None):
        self.app = app
        self.service = service
        self.host = host
        self.port = int(port) if port is not None else None
        self.allowed_hosts = {item.strip().lower() for item in allowed_hosts} \
            if allowed_hosts is not None else None
        self.allowed_origins = self._parse_origins(allowed_origins)
        self.loopback_exempt = self._parse_loopback_exempt(loopback_exempt)
        self.allowed_networks, self.network_config_valid = self._parse_networks(allowed_networks)
        self._interface_names = None
        self._interface_names_at = 0.0
        self._stream_count = 0
        self._monitor = None

    def _start_monitor(self, service):
        self._stream_count += 1
        if self._monitor is None:
            self._monitor = asyncio.create_task(self._monitor_streams(service))

    def _stop_monitor(self):
        if self._stream_count <= 0:
            return
        self._stream_count -= 1
        if not self._stream_count and self._monitor is not None:
            self._monitor.cancel()
            self._monitor = None

    @staticmethod
    async def _monitor_streams(service):
        # 同进程直接通知；共享存档的其他进程只需每轮读一次，不按连接数轮询。
        while True:
            await asyncio.sleep(0.5)
            await run_in_threadpool(service.refresh_streams)

    async def _serve(self, scope, receive, send):
        digest = scope.get('auth_token_hash')
        if digest is None or scope['auth_record'].get('admin'):
            await self.app(scope, receive, send)
            return
        guard = _StreamGuard(self, digest, scope['type'] == 'websocket', receive, send)
        await guard.run(scope)

    @staticmethod
    def _parse_loopback_exempt(value) -> bool:
        if value is None:
            value = os.environ.get('OAS_AUTH_LOOPBACK_EXEMPT', 'false')
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {'1', 'true', 'yes', 'on'}

    @staticmethod
    def _parse_networks(value):
        if value is None:
            value = os.environ.get('OAS_HTTP_ALLOWED_NETWORKS', ','.join(_DEFAULT_HTTP_NETWORKS))
        items = value.split(',') if isinstance(value, str) else value
        networks = []
        try:
            for item in items:
                text = item.strip()
                if text:
                    networks.append(ipaddress.ip_network(text, strict=False))
        except (ValueError, TypeError):
            return (), False
        return tuple(networks), True

    @staticmethod
    def _parse_origins(value):
        if value is None:
            value = os.environ.get('OAS_ALLOWED_ORIGINS', '')
        if isinstance(value, str):
            value = value.split(',')
        result = set()
        for origin in value:
            parts = _origin_parts(origin.strip())
            if parts is not None:
                scheme, host, port = parts
                result.add((scheme, host, port))
        return result

    def _policy(self):
        configured = get_auth_policy()
        return self.host if self.host is not None else configured.host, \
            self.port if self.port is not None else configured.port

    def _local_interface_hostnames(self):
        now = time.monotonic()
        if self._interface_names is not None and now - self._interface_names_at < 60.0:
            return self._interface_names
        names = set()
        try:
            for addresses in psutil.net_if_addrs().values():
                for address in addresses:
                    if address.family not in (socket.AF_INET, socket.AF_INET6):
                        continue
                    try:
                        names.add(str(ipaddress.ip_address(address.address.split('%')[0])))
                    except ValueError:
                        continue
        except Exception:
            try:
                for info in socket.getaddrinfo(socket.gethostname(), None):
                    try:
                        names.add(str(ipaddress.ip_address(info[4][0].split('%')[0])))
                    except ValueError:
                        continue
            except OSError:
                pass
        self._interface_names = names
        self._interface_names_at = now
        return names

    def _allowed_hostnames(self):
        host, _ = self._policy()
        names = {'localhost', '127.0.0.1', '::1', '10.0.2.2'}
        names.update(self._local_interface_hostnames())
        try:
            names.update({socket.gethostname().lower(), socket.getfqdn().lower()})
        except OSError:
            pass
        if host and host not in ('0.0.0.0', '::'):
            names.add(host.lower())
        if self.allowed_hosts is not None:
            names.update(self.allowed_hosts)
        else:
            names.update(
                item.strip().lower() for item in os.environ.get('OAS_ALLOWED_HOSTS', '').split(',')
                if item.strip()
            )
        return names

    def _valid_host(self, scope):
        headers = Headers(scope=scope)
        raw = headers.get('host')
        if raw is None or len(headers.getlist('host')) != 1:
            return None
        parts = _host_parts(raw)
        if parts is None:
            return None
        hostname, port = parts
        _, expected_port = self._policy()
        if port is not None and port != expected_port:
            return None
        if hostname not in self._allowed_hostnames() and not _is_loopback_host(hostname):
            return None
        return hostname

    def _origin_allowed(self, scope, hostname):
        origin = Headers(scope=scope).get('origin')
        if origin is None:
            return True, None
        parts = _origin_parts(origin)
        if parts is None:
            return False, origin
        scheme, host, port = parts
        if (scheme, host, port) in self.allowed_origins:
            return True, origin
        request_scheme = scope.get('scheme', 'http')
        if request_scheme == 'ws':
            request_scheme = 'http'
        elif request_scheme == 'wss':
            request_scheme = 'https'
        _, expected_port = self._policy()
        host_header = Headers(scope=scope).get('host', '')
        parsed_host = _host_parts(host_header)
        if parsed_host is not None:
            request_host, request_port = parsed_host
            request_port = request_port or expected_port
            if scheme == request_scheme and host == request_host and port == request_port:
                return True, origin
        return False, origin

    @staticmethod
    def _bearer(scope):
        value = Headers(scope=scope).get('authorization', '')
        scheme, _, token = value.partition(' ')
        if scheme.lower() != 'bearer' or not token or token != token.strip() or ' ' in token:
            return None
        return token

    def _authenticated(self, token):
        service = self.service or get_auth_service()
        record = service.validate(token)
        if record is None:
            return None
        return service.token_hash(token), record

    async def _json(self, scope, receive, send, status, detail, headers=None):
        body = json.dumps({'detail': detail}, ensure_ascii=False).encode('utf-8')
        response_headers = [(b'content-type', b'application/json; charset=utf-8'),
                            (b'content-length', str(len(body)).encode())]
        if headers:
            response_headers.extend((k.lower().encode(), str(v).encode()) for k, v in headers.items())
        origin = Headers(scope=scope).get('origin')
        if origin and self._origin_allowed(scope, self._valid_host(scope))[0]:
            response_headers.extend([(b'access-control-allow-origin', origin.encode()),
                                     (b'vary', b'Origin')])
        await send({'type': 'http.response.start', 'status': status, 'headers': response_headers})
        await send({'type': 'http.response.body', 'body': body})

    async def _preflight(self, scope, receive, send):
        headers = Headers(scope=scope)
        method = headers.get('access-control-request-method', '').upper()
        requested = {item.strip().lower() for item in
                     headers.get('access-control-request-headers', '').split(',') if item.strip()}
        origin = headers['origin']
        if method not in _CORS_METHODS:
            await self._json(scope, receive, send, 405, 'CORS 方法不被允许')
            return
        if not requested.issubset(_CORS_HEADERS):
            await self._json(scope, receive, send, 400, 'CORS 请求头不被允许')
            return
        response_headers = [
            (b'access-control-allow-origin', origin.encode()),
            (b'access-control-allow-methods', b'GET, POST, PUT, PATCH, DELETE, OPTIONS'),
            (b'access-control-allow-headers', b'Authorization, Content-Type'),
            (b'access-control-max-age', b'600'),
            (b'vary', b'Origin'),
        ]
        await send({'type': 'http.response.start', 'status': 200, 'headers': response_headers})
        await send({'type': 'http.response.body', 'body': b''})

    def _transport_allowed(self, scope) -> bool:
        if scope.get('scheme') in ('https', 'wss'):
            return True
        if not self.network_config_valid:
            return False
        client = scope.get('client')
        try:
            address = ipaddress.ip_address(client[0].split('%', 1)[0])
        except (ValueError, TypeError, IndexError):
            return False
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return any(address in network for network in self.allowed_networks)

    async def __call__(self, scope, receive, send):
        scope_type = scope['type']
        if scope_type not in ('http', 'websocket'):
            await self.app(scope, receive, send)
            return

        if not self._transport_allowed(scope):
            if scope_type == 'websocket':
                await send({'type': 'websocket.close', 'code': 1008,
                            'reason': 'Plain HTTP/WS is restricted; use HTTPS/WSS'})
            else:
                await self._json(scope, receive, send, 403,
                                 '当前客户端网段不允许使用明文 HTTP，请使用 HTTPS/WSS')
            return

        hostname = self._valid_host(scope)
        if hostname is None:
            if scope_type == 'websocket':
                await send({'type': 'websocket.close', 'code': 1008, 'reason': 'Invalid Host'})
            else:
                await self._json(scope, receive, send, 400, 'Host 无效或不在允许列表')
            return

        origin_ok, origin = self._origin_allowed(scope, hostname)
        if not origin_ok:
            if scope_type == 'websocket':
                await send({'type': 'websocket.close', 'code': 1008, 'reason': 'Origin not allowed'})
            else:
                await self._json(scope, receive, send, 403, 'Origin 不在允许列表')
            return

        if scope_type == 'http' and scope['method'] == 'OPTIONS' and \
                'access-control-request-method' in Headers(scope=scope):
            await self._preflight(scope, receive, send)
            return

        is_loopback = _is_loopback_client(scope) and _is_loopback_host(hostname)
        scope['auth_loopback'] = is_loopback
        scope['auth_client_host'] = hostname
        path = scope.get('path', '')
        if scope_type == 'websocket':
            await self._websocket(scope, receive, send, path, is_loopback)
            return

        if path == '/auth/pair/start' and not is_loopback:
            await self._json(scope, receive, send, 403, '配对仅允许真实回环客户端')
            return

        public = path in _PUBLIC_PATHS and scope['method'] in _PUBLIC_PATHS[path]
        token = self._bearer(scope)
        if token is not None:
            authentication = await run_in_threadpool(self._authenticated, token)
            if authentication is None:
                await self._json(scope, receive, send, 401, 'Bearer 令牌无效',
                                 {'WWW-Authenticate': 'Bearer'})
                return
            scope['auth_token_hash'], scope['auth_record'] = authentication

        if path in _TOKEN_REQUIRED_PATHS and 'auth_token_hash' not in scope:
            await self._json(scope, receive, send, 401, '需要当前 Bearer 令牌',
                             {'WWW-Authenticate': 'Bearer'})
            return
        if not public and not (self.loopback_exempt and is_loopback) and 'auth_token_hash' not in scope:
            await self._json(scope, receive, send, 401, '需要 Bearer 令牌',
                             {'WWW-Authenticate': 'Bearer'})
            return

        async def send_with_cors(message):
            if message['type'] == 'http.response.start' and origin:
                headers = list(message.get('headers', []))
                if not any(k.lower() == b'access-control-allow-origin' for k, _ in headers):
                    headers.append((b'access-control-allow-origin', origin.encode()))
                if not any(k.lower() == b'vary' for k, _ in headers):
                    headers.append((b'vary', b'Origin'))
                message = dict(message)
                message['headers'] = headers
            await send(message)

        await self._serve(scope, receive, send_with_cors)

    async def _websocket(self, scope, receive, send, path, is_loopback):
        offered = []
        for value in Headers(scope=scope).getlist('sec-websocket-protocol'):
            offered.extend(item.strip() for item in value.split(',') if item.strip())
        selected = None
        for protocol in offered:
            if not protocol.startswith('oas.'):
                continue
            authentication = await run_in_threadpool(self._authenticated, protocol[4:])
            if authentication is not None:
                selected = protocol
                scope['auth_token_hash'], scope['auth_record'] = authentication
                break
        if selected is None and not (self.loopback_exempt and is_loopback):
            await send({'type': 'websocket.close', 'code': 1008,
                        'reason': 'Bearer subprotocol required'})
            return
        if offered and selected is None:
            await send({'type': 'websocket.close', 'code': 1008,
                        'reason': 'Invalid bearer subprotocol'})
            return
        if path in _TOKEN_REQUIRED_PATHS and selected is None:
            await send({'type': 'websocket.close', 'code': 1008,
                        'reason': 'Bearer subprotocol required'})
            return
        scope['auth_ws_protocol'] = selected

        async def send_with_protocol(message):
            if message['type'] == 'websocket.accept' and selected is not None:
                message = dict(message)
                message['subprotocol'] = selected
            await send(message)

        await self._serve(scope, receive, send_with_protocol)
