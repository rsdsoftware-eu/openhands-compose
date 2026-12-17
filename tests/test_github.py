from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'files'))
import io
import json
import socket
import ssl
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from github_support import GitHubClient, GitHubError, normalize_token


class GitHubTests(unittest.TestCase):
    def test_connection_checks_account_and_repository_access_without_disclosing_details(self):
        opener = Mock()
        opener.open.side_effect = [io.BytesIO(b'{"id":1,"login":"private-name"}'),
                                   io.BytesIO(b'[{"full_name":"private/repo"}]')]
        client = GitHubClient('fake-private-token', opener)
        result = client.connection()
        self.assertEqual(result, {'authenticated': True, 'repositoriesReadable': True})
        self.assertNotIn('private', json.dumps(result))
        for call in opener.open.call_args_list:
            req = call.args[0]
            self.assertTrue(req.full_url.startswith('https://api.github.com/'))
            self.assertEqual(req.get_method(), 'GET')
            self.assertEqual(req.get_header('Authorization'), 'Bearer fake-private-token')
            self.assertNotIn('fake-private-token', req.full_url)

    def test_auth_permission_and_redirect_errors_are_not_retried_or_echoed(self):
        for code in (401, 403, 302):
            opener = Mock()
            opener.open.side_effect = HTTPError('https://api.github.com/user', code, 'fake-private-token', {}, io.BytesIO(b'fake-private-token'))
            with self.assertRaises(GitHubError) as result:
                GitHubClient('fake-private-token', opener).connection()
            self.assertNotIn('fake-private-token', str(result.exception))
            self.assertIn(str(code), str(result.exception))
            self.assertEqual(opener.open.call_count, 1)

    def test_transient_transport_failure_retries_without_exception_text(self):
        opener = Mock()
        opener.open.side_effect = [URLError(socket.gaierror(-3, 'fake-private-token')), io.BytesIO(b'{"id":1}')]
        with patch('github_support.time.sleep') as sleep, patch('github_support.sys.stderr', new_callable=io.StringIO) as output:
            value = GitHubClient('fake-private-token', opener).get('/user')
        self.assertEqual(value, {'id': 1})
        sleep.assert_called_once_with(1)
        self.assertNotIn('fake-private-token', output.getvalue())

    def test_certificate_failure_is_not_retried(self):
        opener = Mock()
        opener.open.side_effect = URLError(ssl.SSLCertVerificationError('fake-private-token'))
        with self.assertRaisesRegex(GitHubError, 'certificate'):
            GitHubClient('fake-private-token', opener).get('/user')
        self.assertEqual(opener.open.call_count, 1)

    def test_invalid_tokens_and_non_json_responses_are_safe(self):
        for value in ('', ' ', 'token\nHeader: value', 'token with spaces', None):
            with self.assertRaises(GitHubError):
                normalize_token(value)
        opener = Mock()
        opener.open.return_value = io.BytesIO(b'fake-private-token')
        with self.assertRaises(GitHubError) as result:
            GitHubClient('fake-private-token', opener).get('/user')
        self.assertNotIn('fake-private-token', str(result.exception))


if __name__ == '__main__':
    unittest.main()
