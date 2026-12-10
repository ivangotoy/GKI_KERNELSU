"""Offline HTTP/time coverage through real NoMount source/discovery paths."""
import contextlib
import email.message
import email.utils
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback
import unittest
import urllib.error
import urllib.request
from unittest import mock

from tests import _disk_scratch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
from tools import nomount_contract as contract
from tools import nomount_refresh as refresh


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(refresh, '_rate_limit_wait_used', 0.0))
        self.stack.enter_context(mock.patch.object(refresh.time, 'time', return_value=1800000000))
        self.sleep = self.stack.enter_context(mock.patch.object(refresh.time, 'sleep'))
        self.stderr = self.stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.open = self.stack.enter_context(mock.patch.object(urllib.request.OpenerDirector, 'open'))
        self.stack.enter_context(mock.patch.dict(os.environ, {}, clear=False))
        os.environ.pop('GKI_GITHUB_TOKEN_FILE', None)
        self.url = refresh.API + 'git/commits/test'

    def error(self, headers=None, code=429, url=None):
        message = email.message.Message()
        for key, value in (headers or {}).items():
            message[key] = value
        return urllib.error.HTTPError(url or self.url, code, 'secret-canary', message, io.BytesIO(b'secret-canary'))

    def response(self, payload=b'{}', url=None):
        response = io.BytesIO(payload)
        response.url = url or self.url
        return response

    def test_reset_retry_after_and_later_deadline(self):
        date = email.utils.formatdate(1800000020, usegmt=True)
        for code in (403, 429):
            for headers, delay in (({'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '1800000010'}, 12),
                                   ({'Retry-After': '10'}, 12), ({'Retry-After': date}, 22),
                                   ({'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '1800000030', 'Retry-After': date}, 32),
                                   ({'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': '1800000010', 'Retry-After': date}, 22)):
                with self.subTest(code=code, headers=headers):
                    error = self.error(headers, code)
                    self.open.reset_mock()
                    self.sleep.reset_mock()
                    self.open.side_effect = [error, self.response()]
                    self.sleep.side_effect = lambda _: self.assertTrue(error.closed)
                    self.assertEqual(refresh.request_bytes(self.url), b'{}')
                    self.sleep.assert_called_once_with(delay)
                    self.assertEqual(self.open.call_count, 2)
                    first, second = self.open.call_args_list
                    self.assertIs(first.args[0], second.args[0])
                    self.assertEqual(first.kwargs, {'timeout': 30})
                    self.assertEqual(first.args[0].header_items(), [
                        ('User-agent', 'gki-nomount-refresh'), ('Accept', 'application/vnd.github+json')])
        self.assertNotIn('secret-canary', self.stderr.getvalue())

    def test_cumulative_budget_is_not_reset_per_request(self):
        self.open.side_effect = [self.error({'Retry-After': '1800'}), self.response(),
                                 self.error({'Retry-After': '1798'}), self.response(),
                                 self.error({'Retry-After': '0'})]
        refresh.request_bytes(self.url)
        refresh.request_bytes(self.url)
        self.assertEqual(refresh._rate_limit_wait_used, 3602)
        with self.assertRaisesRegex(contract.ContractError, 'budget exhausted'):
            refresh.request_bytes(self.url)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertEqual(self.open.call_count, 5)

    def test_invalid_missing_excessive_and_duplicate_headers(self):
        headers = [{}, {'X-RateLimit-Remaining': '0'}, {'X-RateLimit-Reset': '1800000010'},
                   {'X-RateLimit-Remaining': '1', 'X-RateLimit-Reset': '1800000010'}]
        for value in ('-1', '+1', '1.5', 'NaN', 'inf', ' 1', '1 ', '١', '9'*100, '3601',
                      'yesterday', email.utils.formatdate(1799999999, usegmt=True)):
            headers.append({'Retry-After': value})
        for value in ('-1', 'bad', '1799999999', '1800003601'):
            headers.append({'X-RateLimit-Remaining': '0', 'X-RateLimit-Reset': value, 'Retry-After': '1'})
        headers.append({'X-RateLimit-Remaining': 'bad', 'Retry-After': '1'})
        errors = [self.error(h) for h in headers]
        duplicate = self.error({'Retry-After': '1'})
        duplicate.headers['Retry-After'] = '2'
        errors.append(duplicate)
        for error in errors:
            with self.subTest(headers=error.headers):
                self.open.reset_mock()
                self.open.side_effect = error
                with self.assertRaises(contract.ContractError) as caught:
                    refresh.request_bytes(self.url)
                self.assertNotIn('secret-canary', str(caught.exception))
                self.assertTrue(error.closed)
                self.assertEqual(self.open.call_count, 1)
        self.sleep.assert_not_called()

    def test_ordinary_errors_and_other_hosts_never_retry(self):
        cases = [(self.url, self.error({'Retry-After': '1'}, code)) for code in (401, 404, 500, 503)]
        cases.append((self.url, self.error({}, 403)))
        for url in ('https://nightly.link/file', 'http://api.github.com/file',
                    'https://api.github.com.evil/file', 'https://user@api.github.com/file'):
            cases.extend(((url, self.error({'Retry-After': '1'}, url=url)),
                          (self.url, self.error({'Retry-After': '1'}, url=url))))
        for url, error in cases:
            with self.subTest(url=url, code=error.code):
                self.open.side_effect = error
                with self.assertRaises(contract.ContractError):
                    refresh.request_bytes(url)
                self.assertTrue(error.closed)
        self.sleep.assert_not_called()

    def test_repeat_error_is_closed_without_second_wait(self):
        for code in (403, 429, 500):
            self.open.reset_mock()
            self.sleep.reset_mock()
            errors = [self.error({'Retry-After': '1'}), self.error({'Retry-After': '1'}, code)]
            self.open.side_effect = errors
            with self.assertRaisesRegex(contract.ContractError, 'after one rate-limit retry'):
                refresh.request_bytes(self.url)
            self.assertTrue(all(e.closed for e in errors))
            self.assertEqual(self.open.call_count, 2)
            self.sleep.assert_called_once_with(3)

    def test_https_and_size_checks_also_apply_after_retry(self):
        for retry in (False, True):
            for payload, url, diagnostic in ((b'{}', 'http://api.github.com/file', 'left HTTPS'),
                                             (b'x' * (refresh.MAX_BYTES + 1), self.url, 'exceeds review bound')):
                response = self.response(payload, url)
                self.open.side_effect = ([self.error({'Retry-After': '0'})] if retry else []) + [response]
                with self.assertRaisesRegex(contract.ContractError, diagnostic):
                    refresh.request_bytes(self.url)
                self.assertTrue(response.closed)
        handler = refresh.HTTPSRedirect()
        with self.assertRaisesRegex(contract.ContractError, 'redirect left HTTPS'):
            handler.redirect_request(urllib.request.Request(self.url), None, 302, '', {}, 'http://example.com')
        redirected = handler.redirect_request(urllib.request.Request(self.url), None, 302, '', {}, 'https://example.com')
        self.assertEqual(redirected.full_url, 'https://example.com')

    def credential(self):
        directory = self.stack.enter_context(tempfile.TemporaryDirectory())
        path = Path(directory) / 'synthetic-token'
        path.write_text('synthetic_token_123\n')
        path.chmod(0o600)
        os.environ['GKI_GITHUB_TOKEN_FILE'] = str(path)
        return path

    def test_explicit_auth_origin_and_retry(self):
        self.credential()
        self.open.side_effect = [self.error({'Retry-After': '1'}), self.response()]
        refresh.request_bytes(self.url)
        for call in self.open.call_args_list:
            self.assertEqual(call.args[0].get_header('Authorization'), 'Bearer synthetic_token_123')
            self.assertEqual(call.args[0].get_method(), 'GET')
        self.assertEqual(refresh._rate_limit_wait_used, 3)
        self.assertNotIn('synthetic_token', self.stderr.getvalue())
        for url in ('https://api.github.com:443/rate_limit', 'https://raw.githubusercontent.com/file',
                    'https://github.com/release.zip', 'https://objects.githubusercontent.com/file',
                    'https://sub.api.github.com/file', 'https://api.github.com:444/file',
                    'https://user@api.github.com/file', 'https://api.github.com.evil/file',
                    'http://api.github.com/file'):
            self.open.side_effect = [self.response()]
            refresh.request_bytes(url)
            self.assertEqual(self.open.call_args.args[0].has_header('Authorization'),
                             url == 'https://api.github.com:443/rate_limit')

    def test_ambient_credentials_ignored(self):
        os.environ.update(GH_TOKEN='ambient_canary', GITHUB_TOKEN='ambient_canary')
        self.open.side_effect = [self.response()]
        refresh.request_bytes(self.url)
        self.assertFalse(self.open.call_args.args[0].has_header('Authorization'))

    def test_invalid_explicit_credentials_are_secret_free(self):
        path = self.credential()
        for payload in (b'', b'secret-canary\r\n', b'secret-canary\nInjected: value', b'x'*257, b'\xff'):
            path.write_bytes(payload)
            with self.assertRaises(contract.ContractError) as caught:
                refresh.request_bytes(self.url)
            self.assertEqual(str(caught.exception), 'NoMount explicit GitHub credential file is invalid')
        path.write_text('synthetic_token_123')
        for mode in (0o644, 0o620, 0o000):
            path.chmod(mode)
            with self.assertRaises(contract.ContractError):
                refresh.request_bytes(self.url)
        path.chmod(0o600)
        with mock.patch.object(refresh.os, 'geteuid', return_value=path.stat().st_uid + 1):
            with self.assertRaises(contract.ContractError):
                refresh.request_bytes(self.url)
        link = path.with_name('link'); link.symlink_to(path)
        fifo = path.with_name('fifo'); os.mkfifo(fifo)
        for value in ('', 'relative', str(path.parent), str(link), str(fifo), str(path)+'missing'):
            os.environ['GKI_GITHUB_TOKEN_FILE'] = value
            with self.assertRaises(contract.ContractError):
                refresh.request_bytes(self.url)
        self.open.assert_not_called()

    def test_redirect_origin_and_method_boundaries(self):
        handler = refresh.HTTPSRedirect()
        for url in ('https://api.github.com/next', 'https://api.github.com:443/next',
                    'https://sub.api.github.com/next', 'https://api.github.com:444/next',
                    'https://user@api.github.com/next', 'https://raw.githubusercontent.com/next',
                    'https://github.com/release.zip', 'https://objects.githubusercontent.com/next'):
            request = urllib.request.Request(self.url, headers={'Authorization': 'Bearer synthetic_token_123'})
            redirected = handler.redirect_request(request, None, 302, '', {}, url)
            self.assertEqual(redirected.has_header('Authorization'), refresh.github_origin(url))
        for url in ('http://api.github.com/next', 'file:///file', 'ftp://api.github.com/file'):
            with self.assertRaises(contract.ContractError):
                handler.redirect_request(request, None, 302, '', {}, url)
        request = urllib.request.Request(self.url, data=b'', headers={'Authorization': 'Bearer synthetic_token_123'})
        self.assertFalse(handler.redirect_request(request, None, 302, '', {}, self.url).has_header('Authorization'))

    def test_exception_traceback_is_sanitized(self):
        self.credential()
        for error in (self.error(code=401), urllib.error.URLError('synthetic_token_123')):
            self.open.side_effect = error
            output = None
            try:
                refresh.request_bytes(self.url)
            except contract.ContractError:
                output = traceback.format_exc()
            self.assertIsNotNone(output, error)
            self.assertNotIn('synthetic_token_123', output)
            self.assertNotIn('secret-canary', output)

    def test_real_rewrite_discovery_uses_fresh_http_and_verified_zip(self):
        evidence = contract.reviewed_source_rewrite()
        old, new = evidence['old'], evidence['new']
        source = os.environ.get('NOMOUNT_REWRITE_MODULE')
        if not source:
            self.skipTest('NOMOUNT_REWRITE_MODULE required')
        asset = Path(source)
        contract.verify_module_asset(new, asset)
        payload = asset.read_bytes()
        responses = json.loads((ROOT / 'tests/fixtures/nomount-reviewed-source-rewrite-api.json').read_text())
        seen = []
        error = self.error({'Retry-After': '1'})
        def opened(request, timeout):
            url = request.full_url
            seen.append(url)
            if len(seen) == 1:
                raise error
            if url == new['module_asset_url']:
                return self.response(payload, url)
            self.assertTrue(url.startswith(refresh.API))
            return self.response(json.dumps(responses[url[len(refresh.API):]]).encode(), url)
        self.open.side_effect = opened
        self.sleep.side_effect = lambda _: self.assertTrue(error.closed)
        with tempfile.TemporaryDirectory(dir=os.environ['TMPDIR']) as directory:
            workspace = Path(directory)
            cfg = workspace / '.github/config/nomount.json'
            cfg.parent.mkdir(parents=True)
            cfg.write_text(json.dumps(old))
            old_asset = workspace / old['module_asset_path']
            old_asset.parent.mkdir(parents=True)
            from tests.nomount_fixture import module_asset, bind_module_cache
            old_asset.write_bytes(module_asset(old).read_bytes())
            bind_module_cache(self, workspace)
            remote = mock.Mock(return_value=new['commit'])
            result = refresh.discover(workspace, workspace / 'download', remote)
            self.assertEqual(result, evidence)
            self.assertEqual(refresh.asset_bytes(result, workspace / 'download'), payload)
            self.assertEqual(remote.call_count, 3)
        self.assertEqual(seen[0], seen[1])
        self.assertGreaterEqual(seen.count(refresh.API + f"actions/runs/{new['module_build']['run_id']}/artifacts?per_page=100"), 4)
        self.sleep.assert_called_once_with(3)


if __name__ == '__main__':
    unittest.main()
