import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from module.server.auth import AuthError, AuthService


class MutableClock:
    def __init__(self, value=1_000_000):
        self.value = value

    def __call__(self):
        return self.value


class AuthServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / 'config' / 'auth.json'
        self.clock = MutableClock()
        self.service = AuthService(self.path, clock=self.clock)

    def tearDown(self):
        self.temp.cleanup()

    def pair(self, client_id='windows-test'):
        started = self.service.start_pair('127.0.0.1')
        return self.service.pair(started['code'], client_id, '127.0.0.1')

    def test_start_has_eight_digit_code_and_expiry(self):
        started = self.service.start_pair('127.0.0.1')
        self.assertRegex(started['code'], r'^\d{8}$')
        self.assertTrue(started['expires_at'].endswith('Z'))
        self.assertFalse(self.path.exists())

    def test_pair_is_one_time_and_persists_only_token_hash(self):
        started = self.service.start_pair('127.0.0.1')
        result = self.service.pair(started['code'], 'windows-test', '127.0.0.1')
        self.assertGreaterEqual(len(result['token']), 40)
        self.assertEqual(result['client_id'], 'windows-test')
        with self.assertRaises(AuthError) as caught:
            self.service.pair(started['code'], 'windows-test', '127.0.0.1')
        self.assertEqual(caught.exception.status_code, 401)

        document = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(document['version'], 1)
        self.assertNotIn(result['token'], self.path.read_text(encoding='utf-8'))
        self.assertNotIn(started['code'], self.path.read_text(encoding='utf-8'))
        digest = self.service.token_hash(result['token'])
        self.assertIn(digest, document['tokens'])
        restored = AuthService(self.path, clock=self.clock)
        self.assertEqual(restored.validate(result['token'])['client_id'], 'windows-test')

    def test_pair_expires_after_ten_minutes(self):
        started = self.service.start_pair('127.0.0.1')
        self.clock.value += 601
        with self.assertRaises(AuthError) as caught:
            self.service.pair(started['code'], 'windows-test', '127.0.0.1')
        self.assertEqual(caught.exception.status_code, 401)

    def test_pair_rate_limit_stops_brute_force(self):
        self.service.start_pair('127.0.0.1')
        for _ in range(5):
            with self.assertRaises(AuthError) as caught:
                self.service.pair('00000000', 'windows-test', '127.0.0.1')
            self.assertEqual(caught.exception.status_code, 401)
        with self.assertRaises(AuthError) as caught:
            self.service.pair('00000000', 'windows-test', '127.0.0.1')
        self.assertEqual(caught.exception.status_code, 429)
        self.assertGreater(caught.exception.retry_after, 0)

    def test_client_id_charset_is_enforced(self):
        started = self.service.start_pair('127.0.0.1')
        with self.assertRaises(AuthError) as caught:
            self.service.pair(started['code'], '../bad-client', '127.0.0.1')
        self.assertEqual(caught.exception.status_code, 400)

    def test_static_admin_bearer_is_not_persisted_or_rotatable(self):
        with patch.dict(os.environ, {'OAS_API_KEY': 'static-admin-secret'}):
            record = self.service.validate('static-admin-secret')
            self.assertEqual(record, {'client_id': 'admin', 'admin': True})
            self.assertIsNone(self.service.validate('wrong-secret'))
            self.assertFalse(self.path.exists())
            with self.assertRaises(AuthError) as rotate_error:
                self.service.rotate(self.service.token_hash('static-admin-secret'))
            with self.assertRaises(AuthError) as revoke_error:
                self.service.revoke(self.service.token_hash('static-admin-secret'))
        self.assertEqual(rotate_error.exception.status_code, 403)
        self.assertEqual(revoke_error.exception.status_code, 403)
        self.assertFalse(self.path.exists())

    def test_two_service_instances_preserve_both_tokens(self):
        other = AuthService(self.path, clock=self.clock)
        first = self.pair('first-client')
        started = other.start_pair('127.0.0.1')
        second = other.pair(started['code'], 'second-client', '127.0.0.1')
        restored = AuthService(self.path, clock=self.clock)
        self.assertEqual(restored.validate(first['token'])['client_id'], 'first-client')
        self.assertEqual(restored.validate(second['token'])['client_id'], 'second-client')

    def test_repair_replaces_only_the_same_client(self):
        first = self.pair()['token']
        other = self.pair('other')['token']
        replacement = self.pair()['token']
        restored = AuthService(self.path, clock=self.clock)
        self.assertIsNone(restored.validate(first))
        self.assertEqual(restored.validate(replacement)['client_id'], 'windows-test')
        self.assertEqual(restored.validate(other)['client_id'], 'other')

    def legacy_store(self):
        records = {
            self.service.token_hash(token): {'client_id': client, 'created_at': self.clock()}
            for token, client in [('old', 'first'), ('current', 'first'), ('other', 'second')]
        }
        self.path.write_text(json.dumps({'version': 1, 'tokens': records}), encoding='utf-8')
        return AuthService(self.path, clock=self.clock)

    def test_rotate_retires_legacy_siblings(self):
        service = self.legacy_store()
        rotated = service.rotate(service.token_hash('current'))
        restored = AuthService(self.path)
        self.assertIsNone(restored.validate('old'))
        self.assertIsNone(restored.validate('current'))
        self.assertEqual(restored.validate(rotated['token'])['client_id'], 'first')
        self.assertEqual(restored.validate('other')['client_id'], 'second')

    def test_revoke_retires_legacy_siblings(self):
        service = self.legacy_store()
        service.revoke(service.token_hash('current'))
        restored = AuthService(self.path)
        self.assertIsNone(restored.validate('old'))
        self.assertIsNone(restored.validate('current'))
        self.assertEqual(restored.validate('other')['client_id'], 'second')

    def test_second_instance_cannot_validate_revoked_token(self):
        first = self.pair()['token']
        cached = AuthService(self.path)
        self.assertIsNotNone(cached.validate(first))
        self.service.revoke(self.service.token_hash(first))
        self.assertIsNone(cached.validate(first))
        self.assertFalse(cached.has_tokens())

    def test_stale_request_cannot_replace_new_pairing(self):
        first = self.pair()['token']
        cached = AuthService(self.path)
        digest = cached.token_hash(first)
        self.assertIsNotNone(cached.validate(first))
        new = self.pair()['token']
        for operation in [cached.rotate, cached.revoke, cached.status,
                          lambda old: cached.rotate_commit(old, cached.token_hash('next'))]:
            with self.assertRaises(AuthError) as caught:
                operation(digest)
            self.assertEqual(caught.exception.status_code, 401)
        self.assertEqual(cached.validate(new)['client_id'], 'windows-test')
        self.assertIsNone(cached.validate('next'))

    def test_commit_recovers_disk_state_on_either_side_of_replace(self):
        service = self.legacy_store()
        old, candidate = service.token_hash('current'), service.token_hash('candidate')
        persist = service._persist_locked

        def after_replace(tokens):
            persist(tokens)
            raise OSError('after replace')

        with patch.object(service, '_persist_locked', side_effect=OSError('before replace')):
            with self.assertRaises(OSError):
                service.rotate_commit(old, candidate)
        self.assertEqual(service.status(old)['client_token_count'], 2)
        self.assertIsNone(service.validate('candidate'))
        with patch.object(service, '_persist_locked', side_effect=after_replace):
            with self.assertRaises(OSError):
                service.rotate_commit(old, candidate)
        self.assertIsNone(service.validate('current'))
        self.assertIsNone(service.validate('old'))
        self.assertEqual(service.status(candidate)['client_token_count'], 1)
        self.assertEqual(service.validate('other')['client_id'], 'second')

    def test_rotate_revokes_old_token_and_revoke_revokes_new_token(self):
        original = self.pair()
        old_token = original['token']
        rotated = self.service.rotate(self.service.token_hash(old_token))
        self.assertNotEqual(rotated['token'], old_token)
        self.assertIsNone(self.service.validate(old_token))
        self.assertEqual(self.service.validate(rotated['token'])['client_id'], 'windows-test')
        self.service.revoke(self.service.token_hash(rotated['token']))
        self.assertIsNone(self.service.validate(rotated['token']))
        with self.assertRaises(AuthError):
            self.service.rotate(self.service.token_hash(rotated['token']))


if __name__ == '__main__':
    unittest.main()
