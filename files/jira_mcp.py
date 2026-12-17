"""Small stdio MCP server for Jira Cloud REST reads; no extra dependencies.

Credentials are resolved by OpenHands and supplied through the subprocess
environment. They are never returned by tools or included in diagnostics.
"""
import base64
import json
import os
import re
import socket
import ssl
import sys
import time
from urllib import error, parse, request
from uuid import UUID

JIRA_REQUIRED = ('JIRA_URL', 'JIRA_EMAIL', 'JIRA_API_TOKEN')
JIRA_OPTIONAL = 'JIRA_API_BASE_URL'


class JiraError(RuntimeError):
    pass


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def transport_failure(exc):
    """Return an authored diagnostic without URLs, headers or exception text."""
    reason = exc.reason if isinstance(exc, error.URLError) else exc
    if isinstance(reason, ssl.SSLCertVerificationError):
        return 'Jira HTTPS certificate verification failed. Check the trusted CA configuration in Docker.', False
    if isinstance(reason, socket.gaierror):
        return 'Jira DNS resolution failed inside Docker. Check Docker networking or VPN/DNS connectivity.', True
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return 'Jira HTTPS request timed out from this container.', True
    if isinstance(reason, ssl.SSLError):
        return 'The Jira TLS connection failed from this container.', True
    return 'Jira could not be reached over HTTPS from this container.', True


def normalize_credentials(values):
    result = {}
    for name in JIRA_REQUIRED:
        value = values.get(name)
        if not isinstance(value, str) or not value.strip():
            raise JiraError('Jira configuration requires JIRA_URL, JIRA_EMAIL and JIRA_API_TOKEN together.')
        result[name] = value.strip()
    site = parse.urlsplit(result['JIRA_URL'])
    if (site.scheme != 'https' or not site.hostname or not site.hostname.endswith('.atlassian.net')
            or site.username or site.password or site.query or site.fragment
            or site.port not in (None, 443) or site.path.rstrip('/') not in ('', '/jira')):
        raise JiraError('JIRA_URL must be the HTTPS Atlassian tenant URL, without credentials or query parameters.')
    result['JIRA_URL'] = 'https://' + site.hostname
    if '@' not in result['JIRA_EMAIL'] or any(char in result['JIRA_EMAIL'] for char in '\r\n:'):
        raise JiraError('JIRA_EMAIL must be the Atlassian email belonging to the API token.')
    api_base = values.get(JIRA_OPTIONAL, '')
    if api_base:
        if not isinstance(api_base, str):
            raise JiraError('JIRA_API_BASE_URL must be a URL string.')
        api = parse.urlsplit(api_base.strip())
        match = re.fullmatch(r'/ex/jira/([a-fA-F0-9-]{36})/?', api.path)
        if (api.scheme != 'https' or api.hostname != 'api.atlassian.com' or not match
                or api.username or api.password or api.query or api.fragment or api.port not in (None, 443)):
            raise JiraError('JIRA_API_BASE_URL must be https://api.atlassian.com/ex/jira/<cloudId>.')
        try:
            cloud_id = str(UUID(match.group(1)))
        except ValueError:
            raise JiraError('The Atlassian gateway cloudId is invalid.') from None
        result[JIRA_OPTIONAL] = 'https://api.atlassian.com/ex/jira/' + cloud_id
    return result


class JiraClient:
    def __init__(self, credentials=None, opener=None, *, attempts=1):
        self.credentials = normalize_credentials(os.environ if credentials is None else credentials)
        self.base = self.credentials.get(JIRA_OPTIONAL, self.credentials['JIRA_URL'])
        encoded = base64.b64encode((self.credentials['JIRA_EMAIL'] + ':' + self.credentials['JIRA_API_TOKEN']).encode()).decode()
        self.headers = {'Accept': 'application/json', 'Authorization': 'Basic ' + encoded}
        self.opener = opener or request.build_opener(NoRedirect)
        self.attempts = max(1, min(int(attempts), 4))

    def get(self, path, query=None):
        if not path.startswith('/rest/api/3/') or '..' in path or '?' in path or '#' in path:
            raise JiraError('Unsupported Jira REST path.')
        url = self.base + path
        if query:
            url += '?' + parse.urlencode(query)
        for attempt in range(self.attempts):
            try:
                with self.opener.open(request.Request(url, headers=self.headers, method='GET'), timeout=20) as response:
                    raw = response.read(2 * 1024 * 1024 + 1)
                    if len(raw) > 2 * 1024 * 1024:
                        raise JiraError('Jira response is too large; narrow the query.')
                    return json.loads(raw)
            except error.HTTPError as exc:
                code = exc.code
                exc.close()
                if code == 401:
                    raise JiraError('Jira authentication failed (HTTP 401). Check the token/email and whether a scoped-token gateway URL is required.') from None
                if code == 403:
                    raise JiraError('Jira denied this API operation (HTTP 403). Check the token scopes and Jira permissions.') from None
                message = f'Jira returned HTTP {code}; response body omitted.'
                retryable = code in (408, 500, 502, 503, 504)
            except (error.URLError, OSError, TimeoutError) as exc:
                message, retryable = transport_failure(exc)
            except (ValueError, UnicodeError):
                raise JiraError('Jira returned an unexpected non-JSON response.') from None
            if not retryable or attempt == self.attempts - 1:
                suffix = f' Failed after {self.attempts} attempts.' if retryable and self.attempts > 1 else ''
                raise JiraError(message + suffix) from None
            delay = 2 ** attempt
            # stderr leaves the MCP stdout protocol clean and never includes
            # credentials, response bodies, or original exception messages.
            print(f'{message} Retrying in {delay}s (attempt {attempt + 2}/{self.attempts}).', file=sys.stderr, flush=True)
            time.sleep(delay)

    def connection(self):
        identity = self.get('/rest/api/3/myself')
        projects = self.get('/rest/api/3/project/search', {'maxResults': 1})
        if not identity.get('accountId') or identity.get('active') is False:
            raise JiraError('Jira did not confirm an active authenticated account.')
        return {'authenticated': True, 'active': identity.get('active', True),
                'projectsReadable': True, 'visibleProjectCount': projects.get('total', len(projects.get('values', []))),
                'site': self.credentials['JIRA_URL']}


def integer(arguments, name, default, minimum, maximum):
    value = arguments.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise JiraError('A Jira pagination argument is outside its supported range.')
    return value


TOOLS = [
    {'name': 'jira_connection', 'description': 'Verify authenticated access to the configured Jira site and count visible projects. Never returns credentials.',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'jira_projects', 'description': 'List or search projects visible to the configured Jira account.',
     'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'}, 'startAt': {'type': 'integer', 'minimum': 0},
                      'maxResults': {'type': 'integer', 'minimum': 1, 'maximum': 50}}, 'additionalProperties': False}},
    {'name': 'jira_search', 'description': 'Search Jira issues with JQL using the current enhanced search API.',
     'inputSchema': {'type': 'object', 'required': ['jql'], 'properties': {'jql': {'type': 'string'},
                      'maxResults': {'type': 'integer', 'minimum': 1, 'maximum': 50}, 'nextPageToken': {'type': 'string'}}, 'additionalProperties': False}},
    {'name': 'jira_issue', 'description': 'Read a Jira issue by key, including its description, status, assignee and priority.',
     'inputSchema': {'type': 'object', 'required': ['key'], 'properties': {'key': {'type': 'string'}}, 'additionalProperties': False}},
]
for tool in TOOLS:
    tool['annotations'] = {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': True}


def call_tool(name, arguments, client=None):
    client = client or JiraClient()
    if not isinstance(arguments, dict):
        raise JiraError('Jira tool arguments must be an object.')
    if name == 'jira_connection':
        return client.connection()
    if name == 'jira_projects':
        query = {'startAt': integer(arguments, 'startAt', 0, 0, 1000000),
                 'maxResults': integer(arguments, 'maxResults', 20, 1, 50)}
        if arguments.get('query'):
            if not isinstance(arguments['query'], str) or len(arguments['query']) > 256:
                raise JiraError('The Jira project query is invalid.')
            query['query'] = arguments['query']
        return client.get('/rest/api/3/project/search', query)
    if name == 'jira_search':
        jql = arguments.get('jql')
        if not isinstance(jql, str) or not jql.strip() or len(jql) > 4096:
            raise JiraError('Provide a nonempty JQL query of at most 4096 characters.')
        query = {'jql': jql, 'maxResults': integer(arguments, 'maxResults', 20, 1, 50),
                 'fields': 'summary,status,assignee,priority,project,issuetype'}
        if arguments.get('nextPageToken'):
            value = arguments['nextPageToken']
            if not isinstance(value, str) or len(value) > 4096:
                raise JiraError('The Jira pagination token is invalid.')
            query['nextPageToken'] = value
        return client.get('/rest/api/3/search/jql', query)
    if name == 'jira_issue':
        key = arguments.get('key')
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*-[0-9]+', key):
            raise JiraError('Provide a Jira issue key such as PROJECT-123.')
        return client.get('/rest/api/3/issue/' + key.upper(), {'fields': 'summary,status,description,assignee,priority,project,issuetype,labels'})
    raise JiraError('Unknown Jira tool.')


def handle(message):
    method = message.get('method')
    if 'id' not in message:
        return None
    response = {'jsonrpc': '2.0', 'id': message['id']}
    if method == 'initialize':
        response['result'] = {'protocolVersion': message.get('params', {}).get('protocolVersion', '2024-11-05'),
                              'capabilities': {'tools': {}}, 'serverInfo': {'name': 'openhands-jira', 'version': '1.0.0'},
                              'instructions': 'Use these tools for the configured Jira Cloud site. Credentials are already supplied; never display them.'}
    elif method == 'ping':
        response['result'] = {}
    elif method == 'tools/list':
        response['result'] = {'tools': TOOLS}
    elif method == 'tools/call':
        try:
            params = message.get('params', {})
            result = call_tool(params.get('name'), params.get('arguments', {}))
            response['result'] = {'content': [{'type': 'text', 'text': json.dumps(result)}]}
        except JiraError as exc:
            response['result'] = {'isError': True, 'content': [{'type': 'text', 'text': str(exc)}]}
        except Exception:
            response['result'] = {'isError': True, 'content': [{'type': 'text', 'text': 'Jira tool failed; private details omitted.'}]}
    else:
        response['error'] = {'code': -32601, 'message': 'Method not found'}
    return response


def main():
    if sys.argv[1:] == ['--check']:
        print(json.dumps(JiraClient().connection()))
        return
    for line in sys.stdin:
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                raise ValueError
            response = handle(message)
        except (ValueError, TypeError, KeyError):
            response = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Invalid JSON-RPC request'}}
        if response is not None:
            print(json.dumps(response), flush=True)


if __name__ == '__main__':
    try:
        main()
    except JiraError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
