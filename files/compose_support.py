"""Compose lifecycle and secret setup; runs in the image, never on the host."""
import argparse
import json
import os
from pathlib import Path
import runpy
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
from urllib import request

from stream_proxy import UnixHTTPConnection
from provider_config import DEFAULT_GO_MODEL, validate_providers
from terminal_input import secret_input
from github_support import GITHUB_SECRET, GitHubError, normalize_token

CODE = Path(__file__).resolve().parent
SECRET_DIR = Path('/configuration')


class SetupError(ValueError):
    """An authored, credential-free message that is safe to show to the user."""


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def save_secret(path, value):
    """Publish complete files atomically, retaining private Unix permissions."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix='.secret-')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(value)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def validate_configuration(config):
    if not isinstance(config, dict):
        raise SetupError('Bootstrap configuration must be a JSON object.')
    if not isinstance(config.get('settingsPatch', {}), dict) or not isinstance(config.get('secrets', {}), dict):
        raise SetupError('settingsPatch and secrets must be JSON objects.')
    named = config.get('secrets', {})
    if GITHUB_SECRET in named:
        named[GITHUB_SECRET] = normalize_token(named[GITHUB_SECRET])
    import re
    for name, value in named.items():
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', name) or not isinstance(value, str) or not value:
            raise SetupError('Secret names and values must be nonempty valid strings.')
    try:
        config['defaultProvider'] = validate_providers(config, required=True)
    except ValueError as exc:
        raise SetupError(str(exc)) from None
    from jira_mcp import JIRA_REQUIRED, JIRA_OPTIONAL, normalize_credentials
    if any(k in named for k in (*JIRA_REQUIRED, JIRA_OPTIONAL)):
        normalize_credentials(named)
    # Compose always runs isolated Docker sessions.
    config['dockerSessionsEnabled'] = True
    config['requireProvider'] = True
    return config


def login_codex():
    print('Codex ChatGPT sign-in: open the official URL printed below and enter its one-time code.')
    print('Enable device-code login in ChatGPT Settings > Security if it is unavailable.')
    print('Your password is entered only on the OpenAI website, never in this script.', flush=True)
    with tempfile.TemporaryDirectory(prefix='codex-login-') as home:
        environment = os.environ.copy()
        environment['CODEX_HOME'] = home
        environment['npm_config_cache'] = '/tmp/npm-cache'
        command = ['npx', '--yes', '@openai/codex', '--config', 'cli_auth_credentials_store="file"', 'login', '--device-auth']
        result = subprocess.run(command, env=environment)
        if result.returncode:
            raise SetupError('Codex sign-in did not complete. Run -Configure / --configure again and choose browser/device sign-in.')
        auth = read_json(Path(home) / 'auth.json')
        return json.dumps(auth)


def configure(args):
    SECRET_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = SECRET_DIR / 'bootstrap.json'
    if not args.interactive and not path.exists():
        raise SetupError('No saved configuration found. Run -Configure / --configure to enter credentials at the console.')
    config = read_json(path) if path.exists() else {'settingsPatch': {}, 'secrets': {}, 'codex': {'enabled': False}}
    if args.interactive:
        print('Provide Codex, OpenCode Go, or both. Empty prompts retain existing credentials.')
        choice = input('Codex ChatGPT: [1] browser/device sign-in, [2] paste auth.json, [Enter] keep/skip: ').strip()
        codex_model = config.get('codex', {}).get('model', '')
        if choice == '1':
            config['codex'] = {'enabled': True, 'authJson': login_codex(), 'model': codex_model}
        elif choice == '2':
            raw = secret_input('Codex auth.json (visible until Enter; NOT your password): ').strip()
            if raw:
                config['codex'] = {'enabled': True, 'authJson': raw, 'model': codex_model}
        elif choice:
            raise SetupError('Choose 1, 2, or Enter for Codex setup.')
        if config.get('codex', {}).get('enabled'):
            model = input('Codex model ID [' + (codex_model or 'automatic') + '; Enter keeps, automatic resets]: ').strip()
            if model:
                config['codex']['model'] = '' if model == 'automatic' else model
        print('OpenCode Go key: https://opencode.ai/console > Account > Personal API keys (use a Go workspace).')
        token = secret_input('OpenCode Go API token (visible until Enter; Enter keeps/skips): ').strip()
        if token:
            config.setdefault('opencodeGo', {}).update(enabled=True, token=token)
        if config.get('opencodeGo', {}).get('enabled'):
            go = config['opencodeGo']
            go.setdefault('model', DEFAULT_GO_MODEL)
            model = input('OpenCode Go model ID [' + go['model'] + ']: ').strip()
            if model:
                go['model'] = model.removeprefix('opencode-go/')
        if config.get('codex', {}).get('enabled') and config.get('opencodeGo', {}).get('enabled'):
            default = config.get('defaultProvider') or 'codex'
            chosen = input('Default provider: codex or opencode-go [' + default + ']: ').strip()
            config['defaultProvider'] = chosen or default
        # Fail before prompting for unrelated integrations if both are missing.
        try:
            validate_providers(config, required=True)
        except ValueError as exc:
            raise SetupError(str(exc)) from None
        if input('Configure Jira? [y/N]: ').strip().lower() == 'y':
            named = config.setdefault('secrets', {})
            for name in ('JIRA_URL', 'JIRA_EMAIL', 'JIRA_API_TOKEN', 'JIRA_API_BASE_URL'):
                if name == 'JIRA_API_TOKEN':
                    if named.get('JIRA_URL'):
                        print('Jira site: ' + named['JIRA_URL'])
                    print('Create Jira API token: https://id.atlassian.com/manage-profile/security/api-tokens')
                    print('Select Create API token, name it OpenHands, choose an expiry date, then Create.')
                    print('Copy the token and paste it below. Use the same account as JIRA_EMAIL.')
                    value = secret_input('JIRA_API_TOKEN (visible until Enter; Enter keeps existing): ').strip()
                else:
                    hint = 'optional; Enter keeps existing' if name == 'JIRA_API_BASE_URL' else 'Enter keeps existing'
                    value = input(name + ' (' + hint + '): ').strip()
                if value:
                    named[name] = value
        if input('Configure GitHub? [y/N]: ').strip().lower() == 'y':
            print('GitHub personal access token: https://github.com/settings/personal-access-tokens')
            print('Select the repositories and permissions this agent should access.')
            token = secret_input('GITHUB_TOKEN (visible until Enter; Enter keeps/skips): ').strip()
            if token:
                config.setdefault('secrets', {})[GITHUB_SECRET] = token
        while True:
            name = input('Additional application secret name (empty finishes): ').strip()
            if not name:
                break
            config.setdefault('secrets', {})[name] = secret_input('Value (visible until Enter): ')
    config = validate_configuration(config)
    keys = [SECRET_DIR / name for name in ('session_api_key', 'encryption_key')]
    # Losing a key while retaining data must require a deliberate recovery.
    if (path.exists() or any(p.exists() for p in keys)) and not all(p.exists() for p in keys):
        raise SetupError('Authentication keys are missing. Restore both keys from the same backup.')
    for key in keys:
        if key.exists():
            if not key.read_text().strip():
                raise SetupError('An existing authentication key is empty; restore it from backup.')
        else:
            save_secret(key, secrets.token_hex(32))
    # Do not replace unchanged seeds (or their active Compose bind mounts).
    value = json.dumps(config, indent=2) + '\n'
    if not path.exists() or path.read_text() != value:
        save_secret(path, value)
    for file in (*keys, path):
        file.chmod(0o600)
    print('Secret files ready; credential values omitted. Existing authentication keys preserved.')


def engine_json(path):
    connection = UnixHTTPConnection('/var/run/docker.sock')
    try:
        connection.request('GET', path)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError('Docker metadata discovery failed.')
        return json.loads(response.read())
    finally:
        connection.close()


def shared_data_root():
    # Inspect the actual mount so Docker Desktop translates Windows/macOS host
    # paths for us. Session containers need the daemon's path, not the CLI path.
    from urllib.parse import quote
    container = engine_json('/containers/' + quote(os.environ['HOSTNAME'], safe='') + '/json')
    mounts = [mount for mount in container['Mounts'] if mount['Destination'] == '/data']
    if len(mounts) != 1 or mounts[0]['Type'] not in ('bind', 'volume'):
        raise RuntimeError('Expected one shared Docker data mount.')
    root = mounts[0]['Source']
    # Docker Desktop's proxy can retain the original Windows spelling in
    # inspect responses. Linux sibling containers use Desktop's host mount.
    import re
    if re.match(r'^[A-Za-z]:[\\/]', root):
        root = '/run/desktop/mnt/host/' + root[0].lower() + root[2:].replace('\\', '/')
    if not root.startswith('/') or '..' in Path(root).parts:
        raise RuntimeError('Invalid Docker data mountpoint.')
    return root


def bridge():
    root = shared_data_root()
    os.environ['OPENHANDS_SHARED_DATA_ROOT'] = root
    os.environ['OPENHANDS_BRIDGE_UID'] = '1000'
    for name in ('state', 'workspace'):
        path = Path('/data', name)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chown(path, 1000, 1000)
    # Unix sockets stay on a Linux volume even when /data is a Windows bind.
    socket_dir = Path(os.environ['OPENHANDS_BRIDGE_SOCKET']).parent
    socket_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    socket_dir.chmod(0o700)
    os.chown(socket_dir, 1000, 1000)
    runpy.run_path(str(CODE / 'docker_bridge.py'), run_name='__main__')


def secret(name):
    value = Path('/run/secrets', name).read_text().strip()
    if not value:
        raise RuntimeError('An authentication secret is empty.')
    return value


def canvas_command():
    # Canvas 1.54 defaults to loopback. Listen on the container interface;
    # Compose still publishes the port only on the host's 127.0.0.1.
    command = ['agent-canvas', '--host', '0.0.0.0']
    if os.environ.get('OPENHANDS_AUTO_CONNECT', 'true').lower() == 'true':
        command.append('--allow-lan-session-key')
    else:
        command.append('--public')
    return [*command, '--port', '8000']


def controller():
    os.environ['LOCAL_BACKEND_API_KEY'] = secret('session_api_key')
    os.environ['OH_SECRET_KEY'] = secret('encryption_key')
    # Stable paths expected by the existing SDK and bind-mapping adapter.
    for target, source in (('/home/agent/.openhands', '/data/state'), ('/home/agent/workspace', '/data/workspace')):
        path = Path(target)
        if path.is_symlink():
            if os.readlink(path) != source:
                raise RuntimeError('Unexpected controller storage symlink.')
        else:
            if path.exists():
                path.rmdir()  # Never hide or remove image-provided nonempty data.
            path.symlink_to(source, target_is_directory=True)
    os.chdir('/home/agent/workspace')
    directory = Path('/run/openhands-docker/bin')
    directory.mkdir(exist_ok=True)
    adapter = directory / 'docker'
    adapter.write_text('#!/usr/bin/env python3\nimport runpy, sys\nsys.path.insert(0, ' + repr(str(CODE)) + ')\nrunpy.run_path(' + repr(str(CODE / 'docker_runtime.py')) + ', run_name="__main__")\n')
    adapter.chmod(0o755)
    os.environ['PATH'] = str(directory) + ':' + os.environ['PATH']
    # Compose file secrets retain host ownership. Only this tiny launcher reads
    # them as root; neither credential is in the container definition's Env.
    os.setgroups([])
    os.setgid(1000)
    os.setuid(1000)
    if shutil.which('docker') != str(adapter):
        raise SetupError('The Docker session adapter is not executable. Mount /run/openhands-docker with exec enabled; refusing to start with unadapted Docker commands.')
    import docker_runtime
    if docker_runtime.check() != 0:
        raise RuntimeError('Docker bridge readiness check failed.')
    relay_env = os.environ.copy()
    for name in ('LOCAL_BACKEND_API_KEY', 'OH_SECRET_KEY'):
        relay_env.pop(name, None)
    relay = subprocess.Popen([sys.executable, '-B', str(CODE / 'docker_runtime.py'), 'serve'], env=relay_env)
    canvas = subprocess.Popen(canvas_command())
    processes = (canvas, relay)

    def stop(signum, frame):
        for process in processes:
            if process.poll() is None:
                process.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        # A dead relay must restart the service even while HTTP still responds.
        while all(p.poll() is None for p in processes):
            try:
                canvas.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
        result = canvas.returncode if canvas.returncode is not None else 1
    finally:
        stop(None, None)
        for process in processes:
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['configure', 'bridge', 'bridge-health', 'controller', 'controller-health', 'bootstrap'])
    parser.add_argument('--interactive', action='store_true')
    args = parser.parse_args()
    if args.action == 'configure':
        configure(args)
    elif args.action == 'bridge':
        bridge()
    elif args.action == 'bridge-health':
        connection = UnixHTTPConnection(os.environ['OPENHANDS_BRIDGE_SOCKET'])
        try:
            connection.request('GET', '/_ping')
            response = connection.getresponse()
            if response.status != 200 or response.read() != b'OK':
                raise RuntimeError('Docker bridge is not ready.')
        finally:
            connection.close()
    elif args.action == 'controller':
        return controller()
    elif args.action == 'controller-health':
        # The relay socket is private to uid 1000.
        os.setgroups([])
        os.setgid(1000)
        os.setuid(1000)
        from docker_runtime import relay_call
        if not relay_call({'op': 'ping'}).get('ready'):
            raise RuntimeError('Session relay is not ready.')
        with request.urlopen('http://127.0.0.1:8000/health', timeout=3) as response:
            if response.status != 200:
                raise RuntimeError('Canvas is not ready.')
    elif args.action == 'bootstrap':
        os.environ['OPENHANDS_API_KEY'] = secret('session_api_key')
        os.environ['OPENHANDS_BOOTSTRAP_FILE'] = '/run/secrets/bootstrap_config'
        from bootstrap import ApiError, main as bootstrap_main
        try:
            bootstrap_main()
        except (RuntimeError, ApiError) as exc:
            # Bootstrap's authored errors contain status/validation messages,
            # never response bodies or credential values.
            raise SetupError(str(exc)) from None
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (SetupError, GitHubError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        # Parsing errors can contain credential fragments; never print them.
        print('Compose setup failed (' + type(exc).__name__ + '); check input files, permissions and service readiness. Credential values omitted.', file=sys.stderr)
        sys.exit(1)
