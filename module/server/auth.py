import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from filelock import FileLock

from module.config.atomicwrites import atomic_write


_CLIENT_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$')
_CODE_RE = re.compile(r'^[0-9]{8}$')
_LAUNCH_ID = os.environ.pop('OASX_LAUNCH_ID', '')


def launch_proof(challenge: str) -> str | None:
    if not re.fullmatch(r'[0-9a-f]{64}', _LAUNCH_ID) or not re.fullmatch(r'[0-9a-f]{64}', challenge):
        return None
    return hmac.new(bytes.fromhex(_LAUNCH_ID), challenge.encode('ascii'), hashlib.sha256).hexdigest()


class AuthError(Exception):
    def __init__(self, status_code: int, detail: str, retry_after: int = 0):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.retry_after = retry_after


class AuthService:
    PAIR_TTL_SECONDS = 600
    RATE_WINDOW_SECONDS = 60
    MAX_PAIR_ATTEMPTS = 5
    MAX_START_ATTEMPTS = 5

    def __init__(self, path=None, clock=None):
        self.path = Path(path or os.environ.get('OAS_AUTH_FILE', 'config/auth.json'))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock or time.time
        self._lock = threading.RLock()
        self._file_lock = FileLock(f'{self.path}.lock', timeout=10)
        self._challenge = None
        self._failures = {}
        self._starts = {}
        self._stream_lock = threading.Lock()
        self._streams = {}
        self._load()  # 启动时检查存档，不跨请求缓存授权。

    @staticmethod
    def token_hash(token: str) -> str:
        return hashlib.sha256(token.encode('utf-8')).hexdigest()

    @staticmethod
    def _admin_token() -> str:
        return os.environ.get('OAS_API_KEY', '')

    @classmethod
    def _is_admin(cls, token: str) -> bool:
        expected = cls._admin_token()
        if not expected or not isinstance(token, str):
            return False
        return hmac.compare_digest(token.encode('utf-8'), expected.encode('utf-8'))

    @classmethod
    def _is_admin_hash(cls, token_hash: str) -> bool:
        expected = cls._admin_token()
        return bool(expected) and hmac.compare_digest(token_hash, cls.token_hash(expected))

    @staticmethod
    def _new_token() -> str:
        return secrets.token_urlsafe(48)

    @staticmethod
    def _iso(timestamp: float) -> str:
        return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace('+00:00', 'Z')

    def _read_from_disk(self) -> dict:
        if not self.path.exists():
            return {}
        with self.path.open('r', encoding='utf-8') as f:
            data = json.load(f)
        if data.get('version') != 1 or not isinstance(data.get('tokens'), dict):
            raise ValueError('Invalid auth store format')
        tokens = {}
        for token_hash, record in data['tokens'].items():
            if not isinstance(token_hash, str) or not re.fullmatch(r'[0-9a-f]{64}', token_hash):
                raise ValueError('Invalid token hash in auth store')
            if not isinstance(record, dict) or not self.valid_client_id(record.get('client_id', '')):
                raise ValueError('Invalid client_id in auth store')
            tokens[token_hash] = {
                'client_id': record['client_id'],
                'created_at': float(record['created_at']),
            }
        return tokens

    def _load(self) -> dict:
        with self._lock, self._file_lock:
            return self._read_from_disk()

    def _persist_locked(self, tokens: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {'version': 1, 'tokens': tokens}
        with atomic_write(self.path, overwrite=True, encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def watch_stream(self, digest, revoke):
        with self._stream_lock:
            self._streams.setdefault(digest, set()).add(revoke)

    def unwatch_stream(self, digest, revoke):
        with self._stream_lock:
            callbacks = self._streams.get(digest)
            if callbacks is not None:
                callbacks.discard(revoke)
                if not callbacks:
                    del self._streams[digest]

    def _expire_streams(self, tokens):
        with self._stream_lock:
            expired = self._streams.keys() - tokens.keys()
            callbacks = [callback for digest in expired for callback in self._streams.pop(digest)]
        for callback in callbacks:
            callback()

    def refresh_streams(self):
        with self._lock:
            try:
                with self._file_lock:
                    tokens = self._read_from_disk()
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
                # 无法确认授权时结束连接，不覆盖存档，也不把解析内容写进日志。
                logging.getLogger(__name__).warning('授权存档复核失败，关闭动态授权连接：%s', type(exc).__name__)
                tokens = {}
            self._expire_streams(tokens)

    @contextmanager
    def _transaction(self):
        with self._lock, self._file_lock:
            tokens = self._read_from_disk()
            yield tokens
            try:
                self._persist_locked(tokens)
            except Exception:
                # 原子替换之后也可能报错，是否撤销要以磁盘为准。
                self.refresh_streams()
                raise
            self._expire_streams(tokens)

    @staticmethod
    def valid_client_id(client_id: str) -> bool:
        return isinstance(client_id, str) and bool(_CLIENT_ID_RE.fullmatch(client_id))

    def has_tokens(self) -> bool:
        return bool(self._load())

    def _current(self, tokens, digest):
        if self._is_admin_hash(digest):
            raise AuthError(403, '静态管理员令牌不支持轮换或撤销')
        if digest not in tokens:
            raise AuthError(401, '令牌无效或已撤销')
        return tokens[digest]

    def status(self, digest: str | None) -> dict:
        tokens = self._load()
        admin_configured = bool(self._admin_token())
        result = {
            'paired': bool(tokens) or admin_configured, 'admin_configured': admin_configured,
            'authenticated': False, 'client_id': None, 'client_token_count': 0, 'created_at': None,
        }
        if digest is None:
            return result
        if self._is_admin_hash(digest):
            return dict(result, authenticated=True, client_id='admin')
        current = self._current(tokens, digest)
        client_id = current['client_id']
        return dict(result, authenticated=True, client_id=client_id,
                    client_token_count=sum(r['client_id'] == client_id for r in tokens.values()),
                    created_at=self._iso(current['created_at']))

    def validate(self, token: str):
        if not isinstance(token, str) or not token:
            return None
        if self._is_admin(token):
            return {'client_id': 'admin', 'admin': True}
        if len(token) > 256:
            return None
        try:
            digest = self.token_hash(token)
        except (UnicodeEncodeError, AttributeError):
            return None
        return self._load().get(digest)

    def _rate_locked(self, bucket: dict, key: str, limit: int) -> None:
        now = self.clock()
        recent = [t for t in bucket.get(key, []) if now - t < self.RATE_WINDOW_SECONDS]
        if len(recent) >= limit:
            retry = max(1, int(self.RATE_WINDOW_SECONDS - (now - recent[0]) + 0.999))
            raise AuthError(429, '请求过于频繁，请稍后重试', retry)
        bucket[key] = recent

    def _record_failure_locked(self, client_key: str) -> None:
        self._failures.setdefault(client_key, []).append(self.clock())

    def start_pair(self, client_key: str) -> dict:
        with self._lock:
            self._rate_locked(self._starts, client_key, self.MAX_START_ATTEMPTS)
            self._starts.setdefault(client_key, []).append(self.clock())
            code = f'{secrets.randbelow(100000000):08d}'
            expires = self.clock() + self.PAIR_TTL_SECONDS
            self._challenge = {
                'hash': self.token_hash(code),
                'expires_at': expires,
            }
            return {'code': code, 'expires_at': self._iso(expires)}

    def pair(self, code: str, client_id: str, client_key: str) -> dict:
        if not self.valid_client_id(client_id):
            raise AuthError(400, 'client_id 只能包含字母、数字、点、下划线和短横线，长度 1-64')
        if not isinstance(code, str) or not _CODE_RE.fullmatch(code):
            raise AuthError(400, '配对码必须是 8 位数字')
        with self._lock:
            self._rate_locked(self._failures, client_key, self.MAX_PAIR_ATTEMPTS)
            challenge = self._challenge
            now = self.clock()
            if challenge is None or now >= challenge['expires_at'] or not hmac.compare_digest(
                    challenge['hash'], self.token_hash(code)):
                self._record_failure_locked(client_key)
                if challenge is not None and now >= challenge['expires_at']:
                    self._challenge = None
                raise AuthError(401, '配对码无效或已过期')

            self._challenge = None
            with self._transaction() as tokens:
                result = self._issue(tokens, client_id)
            self._failures.pop(client_key, None)
            return result

    @staticmethod
    def _retire(tokens: dict, client_id: str) -> None:
        for digest, record in list(tokens.items()):
            if record['client_id'] == client_id:
                del tokens[digest]

    def _replace(self, tokens: dict, client_id: str, digest: str) -> None:
        if digest in tokens or self._is_admin_hash(digest):
            raise AuthError(409, '新令牌与已有凭据冲突')
        self._retire(tokens, client_id)
        tokens[digest] = {'client_id': client_id, 'created_at': self.clock()}

    def _issue(self, tokens: dict, client_id: str) -> dict:
        token = self._new_token()
        self._replace(tokens, client_id, self.token_hash(token))
        return {'token': token, 'client_id': client_id}

    def rotate(self, old_hash: str) -> dict:
        with self._transaction() as tokens:
            current = self._current(tokens, old_hash)
            return self._issue(tokens, current['client_id'])

    def rotate_commit(self, old_hash: str, next_hash: str) -> dict:
        with self._transaction() as tokens:
            client_id = self._current(tokens, old_hash)['client_id']
            if not isinstance(next_hash, str) or not re.fullmatch(r'[0-9a-f]{64}', next_hash):
                raise AuthError(400, 'next_hash 必须是 64 位小写十六进制字符串')
            self._replace(tokens, client_id, next_hash)
        return {'success': True, 'client_id': client_id}

    def revoke(self, token_hash: str) -> None:
        with self._transaction() as tokens:
            current = self._current(tokens, token_hash)
            self._retire(tokens, current['client_id'])


_service = None
_service_lock = threading.Lock()


def get_auth_service() -> AuthService:
    global _service
    with _service_lock:
        if _service is None:
            _service = AuthService()
        return _service


def set_auth_service(service) -> None:
    global _service
    with _service_lock:
        _service = service
