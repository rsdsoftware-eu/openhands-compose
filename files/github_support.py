"""GitHub setup checks. Credentials and API response bodies are never logged."""
import json
import socket
import ssl
import sys
import time
from urllib import error, request

GITHUB_SECRET = 'GITHUB_TOKEN'
GITHUB_MCP_URL = 'https://api.githubcopilot.com/mcp/'


class GitHubError(RuntimeError):
    pass


def normalize_token(value):
    if not isinstance(value, str) or not value.strip():
        raise GitHubError('GitHub requires a nonempty personal access token.')
    value = value.strip()
    if any(ord(char) < 33 or ord(char) > 126 for char in value):
        raise GitHubError('GitHub token must be a single value without whitespace or control characters.')
    return value


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class GitHubClient:
    def __init__(self, token, opener=None, attempts=4):
        self.headers = {'Authorization': 'Bearer ' + normalize_token(token),
                        'Accept': 'application/vnd.github+json',
                        'X-GitHub-Api-Version': '2022-11-28',
                        'User-Agent': 'openhands-compose-bootstrap'}
        self.opener = opener or request.build_opener(NoRedirect)
        self.attempts = max(1, min(int(attempts), 4))

    def get(self, path):
        if path not in ('/user', '/user/repos?per_page=1'):
            raise GitHubError('Unsupported GitHub setup check.')
        for attempt in range(self.attempts):
            try:
                req = request.Request('https://api.github.com' + path, headers=self.headers)
                with self.opener.open(req, timeout=20) as response:
                    raw = response.read(2 * 1024 * 1024 + 1)
                    if len(raw) > 2 * 1024 * 1024:
                        raise GitHubError('GitHub setup response is too large.')
                    return json.loads(raw)
            except error.HTTPError as exc:
                code = exc.code
                exc.close()
                if code in (401, 403):
                    raise GitHubError(f'GitHub authentication or access check failed (HTTP {code}). Check token expiry, repository permissions and organization approval/SSO.') from None
                message = f'GitHub returned HTTP {code}; response body omitted.'
                retryable = code in (408, 500, 502, 503, 504)
            except (error.URLError, OSError, TimeoutError) as exc:
                reason = exc.reason if isinstance(exc, error.URLError) else exc
                retryable = not isinstance(reason, ssl.SSLCertVerificationError)
                if not retryable:
                    message = 'GitHub HTTPS certificate verification failed. Check the trusted CA configuration in Docker.'
                elif isinstance(reason, socket.gaierror):
                    message = 'GitHub DNS resolution failed inside Docker.'
                else:
                    message = 'GitHub HTTPS connection failed or timed out from this container.'
            except (ValueError, UnicodeError):
                raise GitHubError('GitHub returned an unexpected non-JSON response.') from None
            if not retryable or attempt == self.attempts - 1:
                raise GitHubError(message) from None
            delay = 2 ** attempt
            print(f'{message} Retrying in {delay}s (attempt {attempt + 2}/{self.attempts}).', file=sys.stderr, flush=True)
            time.sleep(delay)

    def connection(self):
        identity = self.get('/user')
        repos = self.get('/user/repos?per_page=1')
        if not isinstance(identity, dict) or not identity.get('id') or not isinstance(repos, list):
            raise GitHubError('GitHub did not confirm an authenticated account and repository access.')
        return {'authenticated': True, 'repositoriesReadable': True}
