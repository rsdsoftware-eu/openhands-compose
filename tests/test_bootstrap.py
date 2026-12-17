from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'files'))
from bootstrap import ApiError, configure, configure_codex

import copy
import json
import unittest
from unittest.mock import patch
from jira_mcp import JiraError


class FakeClient:
    def __init__(self):
        self.settings = {'agent_settings': {}, 'misc_settings': {}}
        self.secrets = {}
        self.writes = []
        self.profile = None
        self.profiles = {}
        self.active_id = None
        self.runtime = 'docker'

    def call(self, method, path, payload=None):
        if method == 'GET':
            if path == '/server_info':
                return {'conversation_runtime': self.runtime}
            if path == '/api/agent-profiles':
                return {'active_agent_profile_id': self.active_id}
            if path.startswith('/api/agent-profiles/'):
                return {'profile': copy.deepcopy(self.profiles[path.rsplit('/', 1)[1]])}
            if path.endswith('/secrets'):
                return {'secrets': [{'name': name} for name in self.secrets]}
            return copy.deepcopy(self.settings)
        self.writes.append((method, path))
        if path.startswith('/api/settings/mcp/'):
            name = path.rsplit('/', 1)[1]
            if method == 'POST' and name in self.settings['agent_settings'].get('mcp_config', {}):
                raise ApiError(409)
            self.settings['agent_settings'].setdefault('mcp_config', {})[name] = copy.deepcopy(payload)
            return {}
        if path.startswith('/api/agent-profiles/') and not path.endswith('/activate'):
            slug = path.rsplit('/', 1)[1]
            self.profile = dict(payload, id=slug)
            self.profiles[slug] = self.profile
            return {}
        if path.endswith('/activate'):
            self.active_id = path.split('/')[-2]
            self.profile = self.profiles[self.active_id]
            return {}
        if method == 'PUT':
            self.secrets[payload['name']] = payload['value']
        else:
            for key, value in payload.items():
                self.settings[key.removesuffix('_diff')].update(value)
        return {}


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.codex = {'enabled': True, 'authJson': json.dumps({
            'auth_mode': 'chatgpt', 'tokens': {'access_token': 'test-access', 'refresh_token': 'test-refresh'},
        })}

    def test_empty_configuration_does_not_write(self):
        configure(self.client, {})
        self.assertEqual(self.client.writes, [])

    def test_wrong_runtime_is_rejected_before_settings_are_changed(self):
        self.client.runtime = 'local'
        with self.assertRaises(RuntimeError):
            configure(self.client, {'dockerSessionsEnabled': True, 'codex': self.codex})
        self.assertEqual(self.client.writes, [])

    def test_registers_codex_and_preserves_refreshed_login_on_repeat(self):
        configure_codex(self.client, self.codex)
        self.assertEqual(self.client.settings['agent_settings']['acp_server'], 'codex')
        self.client.secrets['CODEX_AUTH_JSON'] = 'runtime-refreshed-login'
        configure_codex(self.client, self.codex)
        self.assertEqual(self.client.secrets['CODEX_AUTH_JSON'], 'runtime-refreshed-login')
        changed = copy.deepcopy(self.codex)
        changed['authJson'] = changed['authJson'].replace('test-refresh', 'new-refresh')
        configure_codex(self.client, changed)
        self.assertEqual(self.client.secrets['CODEX_AUTH_JSON'], changed['authJson'])

    def test_invalid_account_causes_no_write(self):
        for raw in ['bad-json', '[]', '{"OPENAI_API_KEY":"test-key"}']:
            with self.assertRaises(RuntimeError):
                configure_codex(self.client, {'enabled': True, 'authJson': raw})
        self.assertEqual(self.client.writes, [])

    def test_conflicting_generic_config_causes_no_write(self):
        with self.assertRaises(RuntimeError):
            configure(self.client, {'codex': self.codex, 'secrets': {'CODEX_AUTH_JSON': 'conflict'}})
        self.assertEqual(self.client.writes, [])

    def test_compose_requires_at_least_one_provider_before_any_write(self):
        with self.assertRaises(RuntimeError):
            configure(self.client, {'requireProvider': True})
        self.assertEqual(self.client.writes, [])

    def test_opencode_go_only_registers_provider_specific_auth_and_activates(self):
        configure(self.client, {'requireProvider': True, 'opencodeGo': {'enabled': True, 'token': 'fake-go-token'}})
        auth = json.loads(self.client.secrets['OPENCODE_AUTH_CONTENT'])
        self.assertEqual(auth, {'opencode-go': {'type': 'api', 'key': 'fake-go-token'}})
        self.assertEqual(self.client.active_id, 'opencode-go')
        self.assertEqual(self.client.profile['acp_server'], 'opencode')
        self.assertEqual(self.client.profile['acp_model'], 'opencode-go/kimi-k3')
        self.assertNotIn('CODEX_AUTH_JSON', self.client.secrets)

    def test_both_profiles_are_saved_and_only_requested_default_is_activated(self):
        for selected in ('codex', 'opencode-go'):
            client = FakeClient()
            configure(client, {'requireProvider': True, 'codex': self.codex,
                               'opencodeGo': {'enabled': True, 'token': 'fake-go-token'}, 'defaultProvider': selected})
            self.assertEqual(set(client.profiles), {'codex-chatgpt', 'opencode-go'})
            self.assertEqual(client.active_id, 'codex-chatgpt' if selected == 'codex' else 'opencode-go')
            self.assertNotIn('OPENCODE_AUTH_CONTENT', client.profiles['codex-chatgpt']['secret_refs'])
            self.assertNotIn('CODEX_AUTH_JSON', client.profiles['opencode-go']['secret_refs'])

    def test_invalid_second_provider_prevents_partial_registration(self):
        with self.assertRaises(RuntimeError):
            configure(self.client, {'codex': self.codex, 'opencodeGo': {'enabled': True, 'token': ''}})
        self.assertEqual(self.client.writes, [])

    def test_go_profile_receives_jira_secret_references(self):
        secrets = {'JIRA_URL': 'https://example.atlassian.net', 'JIRA_EMAIL': 'test@example.com', 'JIRA_API_TOKEN': 'test-token'}
        with patch('bootstrap.JiraClient') as jira:
            jira.return_value.connection.return_value = {'visibleProjectCount': 2}
            configure(self.client, {'secrets': secrets, 'opencodeGo': {'enabled': True, 'token': 'fake-go-token'}})
        self.assertTrue(set(secrets).issubset(self.client.profile['secret_refs']))

    def test_jira_auth_failure_does_not_change_saved_configuration(self):
        secrets = {'JIRA_URL': 'https://example.atlassian.net', 'JIRA_EMAIL': 'test@example.com', 'JIRA_API_TOKEN': 'test-token'}
        with patch('bootstrap.JiraClient') as jira:
            jira.return_value.connection.side_effect = JiraError('Jira authentication failed (HTTP 401).')
            with self.assertRaises(JiraError):
                configure(self.client, {'secrets': secrets, 'codex': self.codex})
        self.assertEqual(self.client.writes, [])

    def test_jira_is_registered_and_allowed_in_new_codex_sessions(self):
        secrets = {'JIRA_URL': 'https://example.atlassian.net', 'JIRA_EMAIL': 'test@example.com', 'JIRA_API_TOKEN': 'test-token'}
        with patch('bootstrap.JiraClient') as jira:
            jira.return_value.connection.return_value = {'visibleProjectCount': 2}
            configure(self.client, {'secrets': secrets, 'codex': self.codex})
        self.assertTrue(set(secrets).issubset(self.client.secrets))
        self.assertTrue(set(secrets).issubset(self.client.profile['secret_refs']))
        server = self.client.settings['agent_settings']['mcp_config']['jira']
        self.assertEqual(server['command'], 'python3')
        self.assertEqual(server['env'], secrets)
        self.assertIsNone(self.client.profile['mcp_server_refs'])

    def test_repeated_jira_bootstrap_updates_existing_server(self):
        secrets = {'JIRA_URL': 'https://example.atlassian.net', 'JIRA_EMAIL': 'test@example.com', 'JIRA_API_TOKEN': 'test-token'}
        with patch('bootstrap.JiraClient') as jira:
            jira.return_value.connection.return_value = {'visibleProjectCount': 2}
            configure(self.client, {'secrets': secrets, 'codex': self.codex})
            self.client.secrets['CODEX_AUTH_JSON'] = 'runtime-refreshed-login'
            secrets['JIRA_API_TOKEN'] = 'updated-token'
            configure(self.client, {'secrets': secrets, 'codex': self.codex})
        self.assertIn(('PATCH', '/api/settings/mcp/jira'), self.client.writes)
        self.assertEqual(self.client.settings['agent_settings']['mcp_config']['jira']['env'], secrets)
        self.assertEqual(self.client.secrets['CODEX_AUTH_JSON'], 'runtime-refreshed-login')

    def test_github_registers_native_token_and_mcp_for_both_agent_profiles(self):
        configuration = {'secrets': {'GITHUB_TOKEN': 'fake-github-token'}, 'codex': self.codex,
                         'opencodeGo': {'enabled': True, 'token': 'fake-go-token'}}
        with patch('bootstrap.GitHubClient') as github:
            configure(self.client, configuration)
        github.return_value.connection.assert_called_once_with()
        self.assertEqual(self.client.secrets['GITHUB_TOKEN'], 'fake-github-token')
        for profile in self.client.profiles.values():
            self.assertIn('GITHUB_TOKEN', profile['secret_refs'])
            self.assertIsNone(profile['mcp_server_refs'])
        server = self.client.settings['agent_settings']['mcp_config']['github']
        self.assertEqual(server['transport'], 'http')
        self.assertEqual(server['url'], 'https://api.githubcopilot.com/mcp/')
        self.assertEqual(server['headers'], {'Authorization': 'Bearer fake-github-token'})

    def test_github_rotation_updates_existing_mcp_and_preserves_codex_refresh(self):
        configuration = {'secrets': {'GITHUB_TOKEN': 'fake-github-token'}, 'codex': self.codex}
        with patch('bootstrap.GitHubClient'):
            configure(self.client, configuration)
            self.client.secrets['CODEX_AUTH_JSON'] = 'runtime-refreshed-login'
            configuration['secrets']['GITHUB_TOKEN'] = 'rotated-github-token'
            configure(self.client, configuration)
        self.assertIn(('PATCH', '/api/settings/mcp/github'), self.client.writes)
        self.assertEqual(self.client.secrets['CODEX_AUTH_JSON'], 'runtime-refreshed-login')
        self.assertEqual(self.client.settings['agent_settings']['mcp_config']['github']['headers']['Authorization'], 'Bearer rotated-github-token')

    def test_github_failure_makes_no_configuration_writes(self):
        from github_support import GitHubError
        with patch('bootstrap.GitHubClient') as github:
            github.return_value.connection.side_effect = GitHubError('GitHub authentication failed (HTTP 401).')
            with self.assertRaises(GitHubError):
                configure(self.client, {'codex': self.codex, 'secrets': {'GITHUB_TOKEN': 'fake-invalid-token'}})
        self.assertEqual(self.client.writes, [])


if __name__ == '__main__':
    unittest.main()
