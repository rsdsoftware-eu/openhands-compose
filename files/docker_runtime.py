#!/usr/bin/env python3
"""Adapt the SDK's local Docker CLI assumptions to Docker Compose.

Normal Docker commands pass through unchanged. Session bind sources are mapped
to the shared data volume on the daemon, and loopback URLs tunnel through the
controller's relay to session containers on the project's Docker network.
"""
import json
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from stream_proxy import UnixHTTPConnection, pump

REAL_DOCKER = '/usr/bin/docker'
CONTROL_SOCKET = '/run/openhands-docker/control.sock'
OWNER_LABEL = 'ai.openhands.runtime-owner='


def bridge_info():
    host = os.environ.get('DOCKER_HOST', '')
    if not host.startswith('unix://'):
        raise RuntimeError('Docker sessions require the local Docker bridge Unix socket.')
    connection = UnixHTTPConnection(host.removeprefix('unix://'))
    try:
        connection.request('GET', '/openhands/bridge-info')
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError('Docker bridge metadata unavailable; run the project launcher.')
        info = json.loads(response.read())
    finally:
        connection.close()
    root = PurePosixPath(info['dataRoot'])
    if not root.is_absolute() or '..' in root.parts or not info['network']:
        raise RuntimeError('Invalid Docker shared storage configuration.')
    return info


def map_bind(binding, root):
    source, separator, remainder = binding.partition(':')
    if not separator:
        raise RuntimeError('Expected an absolute session bind mount.')
    resolved = Path(source).resolve()
    for prefix, subdir in [('/home/agent/.openhands', 'state'), ('/home/agent/workspace', 'workspace')]:
        try:
            relative = resolved.relative_to(Path(prefix).resolve())
        except ValueError:
            continue
        return str(PurePosixPath(root, subdir, *relative.parts)) + ':' + remainder
    raise RuntimeError('Session mounts must stay inside the project settings or workspace storage.')


def scope_owner(label, root):
    # Separate projects use identical controller paths. Include the data volume
    # identity so one controller's stale-container cleanup cannot stop another.
    if label.startswith(OWNER_LABEL):
        owner = hashlib.sha256((label + '\0' + root).encode()).hexdigest()[:24]
        return OWNER_LABEL + owner
    return label


def relay_call(payload):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(10)
        client.connect(CONTROL_SOCKET)
        client.sendall(json.dumps(payload).encode() + b'\n')
        result = json.loads(client.makefile('rb').readline(4096))
    if 'error' in result:
        raise RuntimeError('Session relay rejected the Docker container.')
    return result


class TCPRelay(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class Tunnel(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            target = socket.create_connection(self.server.target, timeout=10)
            target.settimeout(None)
            pump(self.request, target)
        except OSError:
            pass


class RelayControl(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            payload = json.loads(self.rfile.readline(4096))
            operation = payload['op']
            container = payload.get('container', '')
            with self.server.lock:
                if operation == 'ping':
                    result = {'ready': True}
                elif operation == 'open' and re.fullmatch(r'[a-f0-9]{12,64}', container):
                    tunnel = self.server.tunnels.get(container)
                    if tunnel is None:
                        # Only the controller's Unix socket clients register routes.
                        address = payload['address']
                        socket.inet_pton(socket.AF_INET, address)
                        tunnel = TCPRelay(('127.0.0.1', 0), Tunnel)
                        tunnel.target = (address, 8000)
                        self.server.tunnels[container] = tunnel
                        threading.Thread(target=tunnel.serve_forever, daemon=True).start()
                    result = {'port': tunnel.server_address[1]}
                elif operation == 'close':
                    tunnel = self.server.tunnels.pop(container, None)
                    if tunnel is not None:
                        tunnel.shutdown()
                        tunnel.server_close()
                    result = {'closed': True}
                else:
                    result = {'error': 'Unsupported relay operation'}
            self.wfile.write(json.dumps(result).encode() + b'\n')
        except (OSError, ValueError, KeyError):
            self.wfile.write(b'{"error":"Invalid relay request"}\n')


class ControlServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def serve():
    path = Path(CONTROL_SOCKET)
    path.unlink(missing_ok=True)
    with ControlServer(str(path), RelayControl) as server:
        path.chmod(0o600)
        server.lock = threading.Lock()
        server.tunnels = {}
        print('Session loopback relay ready.', flush=True)
        server.serve_forever()


def docker(args):
    if args and args[0] == 'run':
        info = bridge_info()
        rewritten = ['run', '--network', info['network'], '-e', 'NO_BROWSER=1']
        project = os.environ.get('OPENHANDS_COMPOSE_PROJECT')
        if project:
            rewritten.extend(['--label', 'io.openhands.compose.project=' + project])
        if os.environ.get('OPENHANDS_JIRA_ENABLED') == '1':
            rewritten.extend(['-v', map_bind('/home/agent/.openhands/integrations/jira:/opt/openhands-integrations:ro', info['dataRoot'])])
        iterator = iter(args[1:])
        for arg in iterator:
            rewritten.append(arg)
            if arg in ('-v', '--volume'):
                rewritten.append(map_bind(next(iterator), info['dataRoot']))
            elif arg in ('--label', '-l'):
                rewritten.append(scope_owner(next(iterator), info['dataRoot']))
        return subprocess.call([REAL_DOCKER, *rewritten])
    if args and args[0] == 'ps' and any(value.startswith('label=' + OWNER_LABEL) for value in args):
        info = bridge_info()
        args = ['label=' + scope_owner(arg.removeprefix('label='), info['dataRoot'])
                if arg.startswith('label=' + OWNER_LABEL) else arg for arg in args]
    if len(args) == 3 and args[0] == 'port' and args[2] == '8000/tcp':
        info = bridge_info()
        template = '{{(index .NetworkSettings.Networks ' + json.dumps(info['network']) + ').IPAddress}}'
        address = subprocess.check_output([REAL_DOCKER, 'inspect', '--format', template, args[1]], text=True).strip()
        result = relay_call({'op': 'open', 'container': args[1], 'address': address})
        print('127.0.0.1:' + str(result['port']))
        return 0
    result = subprocess.call([REAL_DOCKER, *args])
    if result == 0 and args and args[0] in ('stop', 'rm'):
        for arg in args[1:]:
            if re.fullmatch(r'[a-f0-9]{12,64}', arg):
                try:
                    relay_call({'op': 'close', 'container': arg})
                except OSError:
                    pass
    return result


def check():
    for _ in range(120):
        try:
            bridge_info()
            result = subprocess.run([REAL_DOCKER, 'info', '--format', '{{.OSType}}'],
                                    capture_output=True, text=True, timeout=10)
            if result.returncode == 0 and result.stdout.strip() == 'linux':
                if os.environ.get('OPENHANDS_JIRA_ENABLED') == '1':
                    destination = Path('/home/agent/.openhands/integrations/jira')
                    destination.mkdir(parents=True, mode=0o755, exist_ok=True)
                    descriptor, temporary = tempfile.mkstemp(dir=destination, prefix='.jira-')
                    try:
                        with os.fdopen(descriptor, 'wb') as stream:
                            stream.write(Path(os.environ.get('OPENHANDS_INTEGRATION_SOURCE', '/opt/openhands-integrations/jira_mcp.py')).read_bytes())
                        os.chmod(temporary, 0o444)
                        os.replace(temporary, destination / 'jira_mcp.py')
                    finally:
                        Path(temporary).unlink(missing_ok=True)
                print('Docker connection and shared storage metadata are ready.')
                return 0
        except (OSError, RuntimeError, ValueError):
            pass
        time.sleep(2)
    raise RuntimeError('Docker bridge not ready. Run the project launcher on the Docker host.')


if __name__ == '__main__':
    try:
        if sys.argv[1:] == ['serve']:
            serve()
        elif sys.argv[1:] == ['check']:
            sys.exit(check())
        elif sys.argv[1:] == ['relay-health']:
            sys.exit(0 if relay_call({'op': 'ping'}).get('ready') else 1)
        else:
            sys.exit(docker(sys.argv[1:]))
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        # Neither command environments nor engine response bodies are logged.
        print('Docker session adapter failed (' + type(exc).__name__ + '). Check Docker bridge and relay readiness.', file=sys.stderr)
        sys.exit(1)
