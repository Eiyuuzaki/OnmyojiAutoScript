import json
import os
import socket
import ssl
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from onepush.core import Provider

from module.notify import notify as notify
from module.server import notify_router


PUBLIC = '93.184.216.34'
PRIVATE = '10.0.0.8'
HOOK = 'https://notify.example/hook'


def records(*addresses):
    return [(socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM,
             6, '', (ip, 443)) for ip in addresses]


class CustomNotificationTests(unittest.TestCase):
    def setUp(self):
        self.env = {notify.CUSTOM_ENABLED_ENV: 'true', notify.CUSTOM_ALLOWED_HOSTS_ENV: ''}
        self.add_patch(patch.dict(os.environ, self.env))
        self.add_patch(patch('module.server.config_manager.ConfigManager.all_script_files', return_value=['oas1']))
        self.dns = self.add_patch(patch.object(notify.socket, 'getaddrinfo', return_value=records(PUBLIC)))
        self.tls = self.add_patch(patch.object(notify, 'HTTPSConnection'))
        self.http = self.add_patch(patch.object(notify, 'HTTPConnection'))
        self.raw = MagicMock(status=200, headers={})
        self.raw.read.side_effect = [b'ok', b'']
        for connection in (self.http, self.tls):
            connection.return_value.getresponse.return_value = self.raw

    def add_patch(self, item):
        self.addCleanup(item.stop)
        return item.start()

    def test_custom_off_never_resolves_or_sends(self):
        os.environ.pop(notify.CUSTOM_ENABLED_ENV, None)
        with self.assertRaises(notify.CustomNotifyDisabledError):
            notify.send_custom_notification({'url': HOOK})
        self.assertFalse(notify.Notifier('provider: custom\nurl: ' + HOOK, True).push(title='title'))
        self.dns.assert_not_called()
        self.http.assert_not_called()
        self.tls.assert_not_called()

    def test_invalid_urls_methods_and_data_fail_before_connection(self):
        invalid = ['file:///tmp/a', 'https://user@notify.example', 'https://notify.example:0',
                   'https://notify.example:90000', 'http://', 'https://notify.example/\nfoo',
                   'https://notify.example\\a', 'https://notify.example#fragment']
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(notify.CustomNotifyError):
                notify.send_custom_notification({'url': url})
        for fields in [{'method': 'PATCH'}, {'data': []}, {'datatype': 'other'}]:
            with self.subTest(fields=fields), self.assertRaises(notify.CustomNotifyError):
                notify.send_custom_notification({'url': HOOK, **fields})
        self.http.assert_not_called()
        self.tls.assert_not_called()

    def test_all_dns_records_must_be_allowed(self):
        for addr in [PRIVATE, '127.0.0.1', '::1', '::ffff:127.0.0.1', '169.254.169.254',
                     'fe80::1', 'fc00::1', '0.0.0.0', '224.0.0.1', '100.64.1.1']:
            self.dns.return_value = records(PUBLIC, addr)
            with self.subTest(address=addr), self.assertRaises(notify.CustomNotifyError):
                notify.send_custom_notification({'url': HOOK})
        self.tls.assert_not_called()

    def test_exact_host_port_and_only_that_endpoint(self):
        self.dns.return_value = records(PRIVATE)
        for rule in ('notify.example:444', '*.example:443', 'user@notify.example:443',
                     'notify.example:443/path', 'other.example:443'):
            os.environ[notify.CUSTOM_ALLOWED_HOSTS_ENV] = rule
            with self.subTest(rule=rule), self.assertRaises(notify.CustomNotifyError):
                notify.send_custom_notification({'url': HOOK})
        self.tls.assert_not_called()
        os.environ[notify.CUSTOM_ALLOWED_HOSTS_ENV] = 'NOTIFY.example:443'
        response = notify.send_custom_notification({'url': HOOK})
        self.assertEqual(response.content, b'ok')
        self.assertEqual(self.tls.call_args.args, (PRIVATE, 443))

    def test_pinned_ip_original_host_and_tls_verification(self):
        self.dns.side_effect = [records(PUBLIC), records(PRIVATE)]
        with patch.object(Provider, 'request', side_effect=AssertionError('unsafe transport')):
            instance = notify.Notifier('provider: custom\nurl: ' + HOOK + '\ndata: {extra: 12}', True)
            instance.config_name = 'demo'
            self.assertTrue(instance.push(title='测试', content='正文'))
        self.dns.assert_called_once()
        self.assertEqual(self.tls.call_args.args, (PUBLIC, 443))
        self.assertEqual(self.tls.call_args.kwargs['server_hostname'], 'notify.example')
        self.assertEqual(self.tls.call_args.kwargs['cert_reqs'], ssl.CERT_REQUIRED)
        connection = self.tls.return_value
        connection.request.assert_called_once()
        self.assertEqual(connection.request.call_args.args, ('POST', '/hook'))
        args = connection.request.call_args.kwargs
        self.assertFalse(args['preload_content'])
        self.assertEqual(args['headers']['Host'], 'notify.example')
        self.assertEqual(json.loads(args['body']), {'extra': 12, 'title': 'demo 测试', 'content': '正文'})
        self.assertEqual(instance.config['data'], {'extra': 12})
        self.raw.close.assert_called_once()
        connection.close.assert_called_once()

    def test_get_and_form_keep_payload(self):
        for method in ('GET', 'POST'):
            self.raw.read.side_effect = [b'']
            notify.send_custom_notification({'url': HOOK, 'method': method, 'datatype': 'data',
                                             'data': {'extra': 3}, 'title': 'title', 'content': 'body'})
            sent = self.tls.return_value.request.call_args
            encoded = sent.args[1] if method == 'GET' else sent.kwargs['body']
            for field in ('extra=3', 'title=title', 'content=body'):
                self.assertIn(field, encoded)

    def test_redirects_refused_without_reading_body(self):
        self.raw.headers = {'Location': 'https://other.example/'}
        for code in (301, 302, 303, 307, 308):
            self.raw.status = code
            with self.subTest(code=code), self.assertRaises(notify.CustomNotifyError):
                notify.send_custom_notification({'url': HOOK})
        self.assertEqual(self.tls.return_value.request.call_count, 5)
        self.assertEqual(self.raw.close.call_count, 5)
        self.raw.read.assert_not_called()

    def test_limit_checks_declared_and_actual_bytes(self):
        with patch.object(notify, 'MAX_CUSTOM_RESPONSE_BYTES', 5):
            self.raw.headers = {'Content-Length': '6'}
            with self.assertRaises(notify.CustomNotifyError):
                notify.send_custom_notification({'url': HOOK})
            self.raw.read.assert_not_called()
            self.raw.headers = {}
            self.raw.read.side_effect = [b'123', b'456']
            with self.assertRaises(notify.CustomNotifyError):
                notify.send_custom_notification({'url': HOOK})
            self.raw.read.side_effect = [b'12345', b'']
            self.assertEqual(notify.send_custom_notification({'url': HOOK}).content, b'12345')
        self.assertEqual(self.raw.close.call_count, 3)
        self.assertEqual(self.tls.return_value.close.call_count, 3)

    def test_timeout_interrupts_read_and_closes_connection(self):
        interrupted = threading.Event()
        self.tls.return_value.sock.shutdown.side_effect = lambda how: interrupted.set()
        def wait_for_timeout(*args, **kwargs):
            self.assertTrue(interrupted.wait(1))
            return b''

        self.raw.read.side_effect = wait_for_timeout
        with patch.object(notify, 'TOTAL_TIMEOUT_SECONDS', 0.15):
            with self.assertRaises(notify.CustomNotifyError):
                notify.send_custom_notification({'url': HOOK})
        self.assertTrue(interrupted.is_set())
        self.raw.close.assert_called_once()
        self.tls.return_value.close.assert_called_once()

    def test_interrupted_empty_response_is_timeout_even_before_deadline(self):
        interrupted = threading.Event()
        interrupted.set()
        self.raw.read.side_effect = None
        self.raw.read.return_value = b''
        with self.assertRaises(notify.CustomNotifyError):
            notify._bounded_response(self.raw, notify.time.monotonic() + 1, interrupted)

    def test_dns_timeout_cannot_connect_later(self):
        release = threading.Event()
        done = threading.Event()

        def slow_lookup(*args, **kwargs):
            release.wait(1)
            done.set()
            return records(PUBLIC)

        self.dns.side_effect = slow_lookup
        try:
            with patch.object(notify, 'CONNECT_TIMEOUT_SECONDS', 0.05):
                with self.assertRaises(notify.CustomNotifyError):
                    notify.send_custom_notification({'url': HOOK})
        finally:
            release.set()
        self.assertTrue(done.wait(1))
        self.tls.assert_not_called()

    def test_transport_errors_do_not_disclose_webhook(self):
        self.tls.return_value.connect.side_effect = ssl.SSLError('sensitive-endpoint')
        with patch.object(notify, 'logger') as log:
            instance = notify.Notifier('provider: custom\nurl: ' + HOOK + '?secret=sensitive-endpoint', True)
            self.assertFalse(instance.push(title='test'))
            self.assertNotIn('sensitive-endpoint', str(log.mock_calls))
        self.tls.return_value.connect.assert_called_once()
        self.http.assert_not_called()

    def test_other_channels_cannot_skip_transport_checks(self):
        for config in ('provider: discord\nwebhook: https://unapproved.example/',
                       'provider: gocqhttp\nendpoint: http://unapproved.example',
                       'provider: smtp\nhost: unapproved.example\nuser: example\npassword: test'):
            with patch.object(Provider, 'request') as unsafe, patch('smtplib.SMTP') as smtp:
                self.assertFalse(notify.Notifier(config, True).push(title='test', content='demo'))
                unsafe.assert_not_called()
                smtp.assert_not_called()
        self.dns.assert_not_called()
        self.tls.assert_not_called()
        self.http.assert_not_called()

    def test_provider_formatting_keeps_bounded_transport(self):
        os.environ[notify.CUSTOM_ENABLED_ENV] = 'false'
        with patch.object(Provider, 'request') as unsafe:
            self.assertTrue(notify.Notifier('provider: pushplus\ntoken: sample', True).push(title='T', content='C'))
            unsafe.assert_not_called()
        self.assertEqual(self.tls.call_args.kwargs['server_hostname'], 'www.pushplus.plus')
        self.assertEqual(json.loads(self.tls.return_value.request.call_args.kwargs['body'])['content'], 'C')

    def test_config_rejects_disabled_or_overridden_provider(self):
        os.environ[notify.CUSTOM_ENABLED_ENV] = 'false'
        for provider, params in [('custom', {}), ('unknown', {}), ('pushplus', {'provider': 'custom'})]:
            body = notify_router.NotifyConfigBody(provider=provider, params=params, notify_enable=True)
            with patch.object(notify_router, '_config_wrapper') as config:
                with self.assertRaises(HTTPException):
                    notify_router.write_config(body=body)
                config.assert_not_called()

    def test_retry_records_only_success_and_preserves_concurrent_settings(self):
        state = {'cycle_hours': 6}

        def send(**kwargs):
            state['cycle_hours'] = 8
            return True

        with patch.object(notify_router, '_notifier_of') as provider, \
                patch.object(notify_router, '_read_state', side_effect=lambda: dict(state)), \
                patch.object(notify_router, '_read_reward_t', return_value=1), \
                patch.object(notify_router, '_read_oas_card_type', return_value='test'), \
                patch('module.server.activity_router._ensure_bridge'), \
                patch.object(notify_router, '_write_state', side_effect=state.update) as write:
            provider.return_value.push.return_value = False
            notify_router._foster_check_once()
            write.assert_not_called()
            provider.return_value.push.side_effect = send
            notify_router._foster_check_once()
            notify_router._foster_check_once()
            write.assert_called_once()
            self.assertEqual(provider.return_value.push.call_count, 2)
            self.assertEqual(state['cycle_hours'], 8)
            self.assertEqual(state['notified'], 'oas1:1')

    def test_failure_is_reported_and_not_marked_notified(self):
        with patch.object(notify_router, '_notifier_of') as provider, \
                patch.object(notify_router, '_read_state', return_value={}), \
                patch.object(notify_router, '_read_reward_t', return_value=1), \
                patch.object(notify_router, '_read_oas_card_type', return_value='test'), \
                patch('module.server.activity_router._ensure_bridge') as bridge, \
                patch.object(notify_router, '_write_state') as write:
            provider.return_value.push.return_value = False
            self.assertFalse(notify_router.test_notify()['success'])
            notify_router._foster_check_once()
            bridge.assert_called_once()
            self.assertEqual(provider.return_value.push.call_count, 2)
            write.assert_not_called()


class NotificationStateTests(unittest.TestCase):
    def test_saved_script_drives_notifications_unless_explicitly_overridden(self):
        with TemporaryDirectory() as root, patch.object(notify_router, 'STATE_PATH', Path(root) / 'state.json'), \
                patch.object(notify_router, '_config_wrapper'), \
                patch.object(notify_router, '_notifier_of') as provider:
            body = notify_router.NotifyConfigBody(cycle_hours=72)
            notify_router.write_config(script='secondary', body=body)
            self.assertEqual(notify_router._read_state()['cycle_hours'], 48)
            notify_router.test_notify()
            provider.assert_called_once_with('secondary')
            notify_router.test_notify(script='other')
            provider.assert_called_with('other')
            self.assertEqual(notify_router._read_state()['script'], 'secondary')

    def test_alert_poll_keeps_settings_saved_while_reading_board(self):
        from module.server import huijuan_alert_router as alerts

        def read_board(script, force):
            alerts.write_alert_config(alerts.AlertConfigBody(enabled=False, threshold=95, script='new'))
            return {'success': True, 'issue': 7, 'scrolls': []}

        with TemporaryDirectory() as root, patch.object(notify_router, 'STATE_PATH', Path(root) / 'state.json'), \
                patch.object(alerts, 'huijuan_board', side_effect=read_board):
            alerts.write_alert_config(alerts.AlertConfigBody(enabled=True, threshold=70, script='old'))
            alerts._check_once()
            saved = alerts.read_alert_config()
            self.assertFalse(saved['enabled'])
            self.assertEqual(saved['threshold'], 95)
            self.assertEqual(saved['script'], 'new')
            self.assertIsNotNone(saved['last_poll'])

    def test_interrupted_save_preserves_previous_state(self):
        with TemporaryDirectory() as root, patch.object(notify_router, 'STATE_PATH', Path(root) / 'state.json'):
            previous = {'notified': 'test:1', 'cycle_hours': 8}
            notify_router._write_state(previous)
            with self.assertRaises(TypeError):
                notify_router._write_state({'notified': 'test:2', 'bad': object()})
            self.assertEqual(notify_router._read_state(), previous)

    def test_alert_update_preserves_foster_and_settings(self):
        from module.server import huijuan_alert_router as alerts
        with TemporaryDirectory() as root, patch.object(notify_router, 'STATE_PATH', Path(root) / 'state.json'):
            notify_router._write_state({'notified': 'test:1', 'cycle_hours': 8})
            alerts._save_alert_state({'enabled': True})
            self.assertEqual(notify_router._read_state(), {
                'notified': 'test:1', 'cycle_hours': 8, 'huijuan_alert': {'enabled': True},
            })


class LoopbackNotificationTests(unittest.TestCase):
    def test_real_http_payload_and_redirect_not_followed(self):
        received = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                received.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                self.send_response(307 if self.path == '/redirect' else 200)
                self.send_header('Location', '/unexpected')
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'ok')

        with HTTPServer(('127.0.0.1', 0), Handler) as server:
            port = server.server_port
            env = {notify.CUSTOM_ENABLED_ENV: 'true', notify.CUSTOM_ALLOWED_HOSTS_ENV: f'127.0.0.1:{port}'}
            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, env), patch.object(Provider, 'request') as unsafe:
                    for path, expected in [('/ok', True), ('/redirect', False)]:
                        cfg = f'provider: custom\nurl: http://127.0.0.1:{port}{path}'
                        self.assertEqual(notify.Notifier(cfg, True).push(title='test', content='合成消息'), expected)
                    unsafe.assert_not_called()
            finally:
                server.shutdown()
                thread.join(2)
        self.assertEqual([item[0] for item in received], ['/ok', '/redirect'])
        self.assertEqual(received[0][1], {'title': 'test', 'content': '合成消息'})


if __name__ == '__main__':
    unittest.main()
