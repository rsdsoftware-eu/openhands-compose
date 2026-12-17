"""First-start configuration template for the public OpenHands settings API.

The default configuration is empty: readiness is checked, nothing is changed.
Optional Codex account setup uses the same public settings and secrets APIs.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib import error, request
from jira_mcp import JIRA_REQUIRED, JIRA_OPTIONAL, JiraClient, normalize_credentials
from provider_config import DEFAULT_GO_MODEL, validate_providers
from github_support import GITHUB_SECRET, GITHUB_MCP_URL, GitHubClient, normalize_token


class ApiError(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__(f'OpenHands API returned HTTP {status}; response body omitted.')


class Client:
    def __init__(self):
        self.base = os.environ['OPENHANDS_URL'].rstrip('/')
        self.headers = {
            'X-Session-API-Key': os.environ['OPENHANDS_API_KEY'],
            'Content-Type': 'application/json',
        }

    def call(self, method, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        req = request.Request(self.base + path, data=data, headers=self.headers, method=method)
        try:
            with request.urlopen(req, timeout=10) as response:
                raw = response.read()
                return json.loads(raw) if raw else {}
        except error.HTTPError as exc:
            raise ApiError(exc.code) from None


def wait_ready(client, timeout=300):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            return client.call('GET', '/api/settings')
        except ApiError as exc:
            if exc.status in (401, 403):
                raise RuntimeError('OpenHands rejected the bootstrap session API key.') from None
            if exc.status == 404:
                raise RuntimeError('This image does not expose the expected /api/settings endpoint.') from None
            if exc.status not in (429, 500, 502, 503, 504):
                raise
        except (error.URLError, TimeoutError, OSError):
            pass
        time.sleep(2)
    raise RuntimeError('OpenHands settings API did not become ready in time.')


def contains(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and contains(actual[key], value) for key, value in expected.items())
    return actual == expected


def configure_codex(client, codex, jira_secret_names=(), activate=True):
    if not codex.get('enabled', False):
        return
    raw = codex.get('authJson', '')
    try:
        auth = json.loads(raw)
    except (TypeError, ValueError):
        raise RuntimeError('bootstrap.codex.authJson must contain a complete Codex auth.json.') from None
    if (not isinstance(auth, dict) or auth.get('auth_mode') not in (None, 'chatgpt')
            or not isinstance(auth.get('tokens'), dict)
            or not all(isinstance(auth['tokens'].get(key), str) and auth['tokens'][key]
                       for key in ('access_token', 'refresh_token'))):
        raise RuntimeError('Codex bootstrap requires ChatGPT access and refresh tokens from auth.json.')
    model = codex.get('model') or None
    if model is not None and not isinstance(model, str):
        raise RuntimeError('bootstrap.codex.model must be a string.')
    seed = hashlib.sha256(json.dumps(auth, sort_keys=True).encode()).hexdigest()
    saved = client.call('GET', '/api/settings')
    registered = {item['name'] for item in client.call('GET', '/api/settings/secrets')['secrets']}
    marker = saved.get('misc_settings', {}).get('compose_bootstrap', {})
    # The runtime refreshes the stored login. Reapplying an unchanged seed must
    # not replace refreshed tokens with the original imported auth.json.
    if marker.get('codex_seed_sha256') != seed or 'CODEX_AUTH_JSON' not in registered:
        client.call('PUT', '/api/settings/secrets', {
            'name': 'CODEX_AUTH_JSON', 'value': raw,
            'description': 'Codex ChatGPT account bootstrap',
        })
    expected = {'agent_kind': 'acp', 'acp_server': 'codex',
                'acp_command': [], 'acp_args': [], 'acp_model': model}
    update = {'misc_settings_diff': {'compose_bootstrap': {'codex_seed_sha256': seed}}}
    if activate:
        update['agent_settings_diff'] = expected
    client.call('PATCH', '/api/settings', update)
    # Canvas selects an agent profile ahead of legacy agent_settings. Activate
    # a real ACP profile as well so a preexisting "default" profile cannot win.
    profile_path = '/api/agent-profiles/codex-chatgpt'
    profile = {'agent_kind': 'acp', 'acp_server': 'codex', 'acp_model': model,
               'secret_refs': ['CODEX_AUTH_JSON', *jira_secret_names], 'mcp_server_refs': None}
    client.call('POST', profile_path, profile)
    detail = client.call('GET', profile_path)['profile']
    if activate:
        client.call('POST', '/api/agent-profiles/' + detail['id'] + '/activate', {})
    profiles = client.call('GET', '/api/agent-profiles')
    if not contains(detail, profile) or (activate and profiles.get('active_agent_profile_id') != detail['id']):
        raise RuntimeError('Codex agent profile could not be activated and verified.')
    saved = client.call('GET', '/api/settings')
    registered = {item['name'] for item in client.call('GET', '/api/settings/secrets')['secrets']}
    if (activate and not contains(saved.get('agent_settings'), expected)) or 'CODEX_AUTH_JSON' not in registered:
        raise RuntimeError('Codex settings or account secret could not be verified.')
    print('Codex profile configured; ChatGPT account secret registered. Live account access requires a conversation test.')


def configure_opencode_go(client, go, jira_secret_names=(), activate=True):
    if not go.get('enabled', False):
        return
    model = go.get('model', DEFAULT_GO_MODEL).removeprefix('opencode-go/')
    model = 'opencode-go/' + model
    auth = json.dumps({'opencode-go': {'type': 'api', 'key': go['token'].strip()}})
    client.call('PUT', '/api/settings/secrets', {
        'name': 'OPENCODE_AUTH_CONTENT', 'value': auth,
        'description': 'OpenCode Go provider authentication',
    })
    expected = {'agent_kind': 'acp', 'acp_server': 'opencode',
                'acp_command': [], 'acp_args': [], 'acp_model': model}
    profile = {'agent_kind': 'acp', 'acp_server': 'opencode', 'acp_model': model,
               'secret_refs': ['OPENCODE_AUTH_CONTENT', *jira_secret_names], 'mcp_server_refs': None}
    if activate:
        client.call('PATCH', '/api/settings', {'agent_settings_diff': expected})
    path = '/api/agent-profiles/opencode-go'
    client.call('POST', path, profile)
    detail = client.call('GET', path)['profile']
    if activate:
        client.call('POST', '/api/agent-profiles/' + detail['id'] + '/activate', {})
    profiles = client.call('GET', '/api/agent-profiles')
    registered = {item['name'] for item in client.call('GET', '/api/settings/secrets')['secrets']}
    if (not contains(detail, profile) or 'OPENCODE_AUTH_CONTENT' not in registered
            or (activate and profiles.get('active_agent_profile_id') != detail['id'])):
        raise RuntimeError('OpenCode Go profile or account secret could not be verified.')
    if activate and not contains(client.call('GET', '/api/settings').get('agent_settings'), expected):
        raise RuntimeError('OpenCode Go agent settings could not be verified.')
    print('OpenCode Go profile configured; API token registered. Live account access requires a conversation test.')


def configure_jira(client, credentials):
    # MCPServer.env is a typed secret map: OpenHands encrypts these values in
    # persisted settings and decrypts them for the isolated runtime at launch.
    server = {'transport': 'stdio', 'command': 'python3',
              'args': ['-B', '/opt/openhands-integrations/jira_mcp.py'],
              'env': credentials, 'enabled': True,
              'description': 'Jira Cloud: connection, projects, JQL search and issue details'}
    try:
        client.call('POST', '/api/settings/mcp/jira', server)
    except ApiError as exc:
        if exc.status != 409:
            raise
        client.call('PATCH', '/api/settings/mcp/jira', server)
    saved = client.call('GET', '/api/settings').get('agent_settings', {}).get('mcp_config', {}).get('jira', {})
    expected = {key: server[key] for key in ('transport', 'command', 'args', 'enabled')}
    if not contains(saved, expected) or not set(credentials).issubset(saved.get('env', {})):
        raise RuntimeError('Jira MCP configuration could not be verified.')
    print('Jira MCP tools configured for new sessions; credential values omitted.')


def configure_github(client, token):
    server = {'transport': 'http', 'url': GITHUB_MCP_URL,
              'headers': {'Authorization': 'Bearer ' + token}, 'enabled': True,
              'description': 'Official GitHub MCP: repositories, issues and pull requests'}
    try:
        client.call('POST', '/api/settings/mcp/github', server)
    except ApiError as exc:
        if exc.status != 409:
            raise
        client.call('PATCH', '/api/settings/mcp/github', server)
    saved = client.call('GET', '/api/settings').get('agent_settings', {}).get('mcp_config', {}).get('github', {})
    if not contains(saved, {key: server[key] for key in ('transport', 'url', 'enabled')}) or 'Authorization' not in (saved.get('headers') or {}):
        raise RuntimeError('GitHub MCP configuration could not be verified.')
    print('GitHub repository integration and official MCP configured for new sessions; credential values omitted. Live MCP access requires a conversation test.')


def configure(client, configuration):
    try:
        default_provider = validate_providers(configuration, required=configuration.get('requireProvider', False))
    except ValueError as exc:
        raise RuntimeError(str(exc)) from None
    # FIRST TEMPLATE: add the requested initial configuration through values.
    # All operations below use supported APIs, not private database files.
    if 'dockerSessionsEnabled' in configuration:
        expected_runtime = 'docker' if configuration['dockerSessionsEnabled'] else 'local'
        info = client.call('GET', '/server_info')
        if info.get('conversation_runtime') != expected_runtime:
            raise RuntimeError('OpenHands is not running the configured conversation runtime.')
        print(f'Conversation runtime verified: {expected_runtime}.')
    secrets = configuration.get('secrets', {})
    patch = configuration.get('settingsPatch', {})
    codex = configuration.get('codex', {})
    go = configuration.get('opencodeGo', {})
    if codex.get('enabled') and ('CODEX_AUTH_JSON' in secrets or 'agent_settings_diff' in patch):
        raise RuntimeError('Use bootstrap.codex without overriding its account secret or agent settings in generic fields.')
    for name in secrets:
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', name):
            raise RuntimeError('A bootstrap secret name is invalid.')
        if not isinstance(secrets[name], str) or not secrets[name]:
            raise RuntimeError('Bootstrap secret values must be nonempty strings.')
    github_token = normalize_token(secrets[GITHUB_SECRET]) if GITHUB_SECRET in secrets else None
    jira = None
    if any(name in secrets for name in (*JIRA_REQUIRED, JIRA_OPTIONAL)):
        jira = normalize_credentials(secrets)
        # Verify actual authentication and project visibility before changing
        # saved account/profile configuration. No Jira data is modified.
        result = JiraClient(jira, attempts=4).connection()
        print('Jira authentication and project API verified; visible projects:', result['visibleProjectCount'])
        secrets = {**secrets, **jira}
    if github_token:
        GitHubClient(github_token).connection()
        secrets = {**secrets, GITHUB_SECRET: github_token}
        print('GitHub authentication and repository API verified; account and repository details omitted.')
    for name, value in secrets.items():
        client.call('PUT', '/api/settings/secrets', {'name': name, 'value': value})
    if patch:
        client.call('PATCH', '/api/settings', patch)
    if secrets:
        registered = {item['name'] for item in client.call('GET', '/api/settings/secrets')['secrets']}
        if not set(secrets).issubset(registered):
            raise RuntimeError('Not all bootstrap secrets were registered.')
    if patch:
        saved = client.call('GET', '/api/settings')
        for key, expected in patch.items():
            response_key = key.removesuffix('_diff')
            if response_key not in saved or not contains(saved[response_key], expected):
                raise RuntimeError('Saved settings did not match the requested configuration.')
    integration_names = (tuple(jira) if jira else ()) + ((GITHUB_SECRET,) if github_token else ())
    configure_codex(client, codex, integration_names, activate=default_provider == 'codex')
    configure_opencode_go(client, go, integration_names, activate=default_provider == 'opencode-go')
    if jira:
        configure_jira(client, jira)
    if github_token:
        configure_github(client, github_token)
    if not patch and not secrets and not codex.get('enabled') and not go.get('enabled'):
        print('OpenHands API is ready. Bootstrap template is empty; no settings changed.')
    else:
        print('Bootstrap configuration applied and registered state verified.')


def main():
    configuration = json.loads(Path(os.environ.get('OPENHANDS_BOOTSTRAP_FILE', '/configuration/bootstrap.json')).read_text())
    client = Client()
    wait_ready(client, timeout=int(os.environ.get('OPENHANDS_BOOTSTRAP_TIMEOUT', '300')))
    configure(client, configuration)


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, ApiError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f'Bootstrap failed ({type(exc).__name__}); secret values and response bodies omitted.', file=sys.stderr)
        sys.exit(1)
