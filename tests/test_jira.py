from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'files'))
import io
import json
import unittest
import contextlib
import socket
import ssl
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from jira_mcp import JiraClient, JiraError, call_tool, handle, normalize_credentials


class JiraTests(unittest.TestCase):
    credentials = {'JIRA_URL': 'https://example.atlassian.net/jira', 'JIRA_EMAIL': 'test@example.com', 'JIRA_API_TOKEN': 'fake-jira-token'}

    def test_only_https_tenant_or_explicit_official_gateway_is_allowed(self):
        self.assertEqual(normalize_credentials(self.credentials)['JIRA_URL'], 'https://example.atlassian.net')
        for url in ['http://example.atlassian.net', 'https://example.atlassian.net.evil.test', 'https://user@example.atlassian.net', 'https://example.atlassian.net/?token=bad']:
            with self.assertRaises(JiraError):
                normalize_credentials(dict(self.credentials, JIRA_URL=url))
        gateway = 'https://api.atlassian.com/ex/jira/11111111-1111-4111-8111-111111111111'
        self.assertEqual(normalize_credentials(dict(self.credentials, JIRA_API_BASE_URL=gateway))['JIRA_API_BASE_URL'], gateway)
        for gateway in ['https://evil.test/ex/jira/11111111-1111-4111-8111-111111111111', 'https://api.atlassian.com/ex/jira/not-a-cloud-id']:
            with self.assertRaises(JiraError):
                normalize_credentials(dict(self.credentials, JIRA_API_BASE_URL=gateway))

    def test_connection_returns_only_safe_authentication_summary(self):
        client = JiraClient(self.credentials)
        with patch.object(client, 'get', side_effect=[{'accountId': 'private-id', 'emailAddress': 'private-email', 'active': True}, {'total': 3}]) as get:
            result = client.connection()
        self.assertTrue(result['authenticated'])
        self.assertEqual(result['visibleProjectCount'], 3)
        self.assertNotIn('private', json.dumps(result))
        self.assertEqual(get.call_args_list[0].args[0], '/rest/api/3/myself')

    def test_http_failure_does_not_echo_token_or_response_body(self):
        opener = Mock()
        opener.open.side_effect = HTTPError('https://example.atlassian.net', 401, 'Unauthorized', {}, io.BytesIO(b'fake-jira-token'))
        client = JiraClient(self.credentials, opener)
        with self.assertRaises(JiraError) as result:
            client.get('/rest/api/3/myself')
        self.assertIn('401', str(result.exception))
        self.assertNotIn('fake-jira-token', str(result.exception))
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), 'GET')
        self.assertNotIn('fake-jira-token', request.full_url)
        self.assertTrue(request.get_header('Authorization').startswith('Basic '))

    def test_search_uses_enhanced_api_and_issue_keys_cannot_inject_paths(self):
        client = Mock()
        call_tool('jira_search', {'jql': 'project = DEMO'}, client)
        self.assertEqual(client.get.call_args.args[0], '/rest/api/3/search/jql')
        for key in ['../myself', 'ABC-1?redirect=evil', 'https://evil.test']:
            with self.assertRaises(JiraError):
                call_tool('jira_issue', {'key': key}, client)
        call_tool('jira_issue', {'key': 'demo-12'}, client)
        self.assertEqual(client.get.call_args.args[0], '/rest/api/3/issue/DEMO-12')

    def test_mcp_handshake_and_tools_are_discoverable_without_credentials(self):
        result = handle({'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}})
        self.assertEqual(result['result']['protocolVersion'], '2025-06-18')
        tools = handle({'id': 2, 'method': 'tools/list'})['result']['tools']
        self.assertEqual({tool['name'] for tool in tools}, {'jira_connection', 'jira_projects', 'jira_search', 'jira_issue'})
        self.assertTrue(all(tool['annotations']['readOnlyHint'] for tool in tools))
        self.assertIsNone(handle({'method': 'notifications/initialized'}))

    def test_startup_retries_transient_dns_and_timeout_then_succeeds(self):
        opener = Mock()
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b'{"active":true}'
        opener.open.side_effect = [URLError(socket.gaierror(-3, 'fake-jira-token')),
                                   TimeoutError('fake-jira-token'), response]
        output = io.StringIO()
        with patch('jira_mcp.time.sleep') as sleep, contextlib.redirect_stderr(output):
            result = JiraClient(self.credentials, opener, attempts=4).get('/rest/api/3/myself')
        self.assertTrue(result['active'])
        self.assertEqual(opener.open.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
        self.assertIn('DNS resolution failed', output.getvalue())
        self.assertIn('timed out', output.getvalue())
        self.assertNotIn('fake-jira-token', output.getvalue())

    def test_authentication_and_permission_errors_are_never_retried(self):
        for status in (401, 403):
            opener = Mock()
            opener.open.side_effect = HTTPError('https://example.atlassian.net', status, 'fake-jira-token', {}, io.BytesIO(b'fake-jira-token'))
            with patch('jira_mcp.time.sleep') as sleep, self.assertRaises(JiraError) as result:
                JiraClient(self.credentials, opener, attempts=4).get('/rest/api/3/myself')
            self.assertEqual(opener.open.call_count, 1)
            sleep.assert_not_called()
            self.assertIn(str(status), str(result.exception))
            self.assertNotIn('fake-jira-token', str(result.exception))

    def test_certificate_verification_failure_is_specific_and_not_retried(self):
        opener = Mock()
        opener.open.side_effect = URLError(ssl.SSLCertVerificationError(1, 'fake-jira-token'))
        with patch('jira_mcp.time.sleep') as sleep, self.assertRaises(JiraError) as result:
            JiraClient(self.credentials, opener, attempts=4).get('/rest/api/3/myself')
        self.assertIn('certificate verification failed', str(result.exception))
        self.assertNotIn('fake-jira-token', str(result.exception))
        self.assertEqual(opener.open.call_count, 1)
        sleep.assert_not_called()

    def test_transport_retries_are_bounded_and_do_not_leak_details(self):
        opener = Mock()
        opener.open.side_effect = URLError(OSError('fake-jira-token'))
        output = io.StringIO()
        with patch('jira_mcp.time.sleep') as sleep, contextlib.redirect_stderr(output), self.assertRaises(JiraError) as result:
            JiraClient(self.credentials, opener, attempts=4).get('/rest/api/3/myself')
        self.assertEqual(opener.open.call_count, 4)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2, 4])
        self.assertIn('Failed after 4 attempts', str(result.exception))
        self.assertNotIn('fake-jira-token', str(result.exception) + output.getvalue())

    def test_temporary_server_failure_retries_without_logging_response(self):
        opener = Mock()
        opener.open.side_effect = HTTPError('https://example.atlassian.net', 503, 'fake-jira-token', {}, io.BytesIO(b'fake-jira-token'))
        output = io.StringIO()
        with patch('jira_mcp.time.sleep') as sleep, contextlib.redirect_stderr(output), self.assertRaises(JiraError) as result:
            JiraClient(self.credentials, opener, attempts=4).get('/rest/api/3/myself')
        self.assertEqual(opener.open.call_count, 4)
        self.assertEqual(sleep.call_count, 3)
        self.assertIn('503', str(result.exception))
        self.assertNotIn('fake-jira-token', output.getvalue())


if __name__ == '__main__':
    unittest.main()
