"""Share the Docker engine's Unix API with the Compose controller.

No TCP listener is created. The socket lives on a separate Linux volume.
"""
import json
import os
from pathlib import Path
import socket
import socketserver
import stat
from stream_proxy import pump

ENGINE_SOCKET = '/var/run/docker.sock'

class Bridge(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            header = b''
            while b'\r\n\r\n' not in header:
                part = self.request.recv(4096)
                if not part:
                    return
                header += part
                if len(header) > 65536:
                    return
            if header.split(b'\r\n', 1)[0] == b'GET /openhands/bridge-info HTTP/1.1':
                body = json.dumps({
                    'dataRoot': os.environ['OPENHANDS_SHARED_DATA_ROOT'],
                    'network': os.environ['OPENHANDS_DOCKER_NETWORK'],
                }).encode()
                self.request.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
                                     + f'Content-Length: {len(body)}\r\nConnection: close\r\n\r\n'.encode() + body)
                return
            upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            upstream.connect(ENGINE_SOCKET)
            upstream.sendall(header)
            pump(self.request, upstream)
        except (OSError, ValueError):
            # Engine request bodies and environment values may contain secrets.
            pass


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


if __name__ == '__main__':
    path = Path(os.environ.get('OPENHANDS_BRIDGE_SOCKET', '/run/openhands-bridge/docker.sock'))
    if path.exists():
        if not stat.S_ISSOCK(path.stat().st_mode):
            raise SystemExit('Refusing to replace a non-socket bridge path.')
        path.unlink()
    with Server(str(path), Bridge) as server:
        path.chmod(0o600)
        if os.environ.get('OPENHANDS_BRIDGE_UID'):
            os.chown(path, int(os.environ['OPENHANDS_BRIDGE_UID']), int(os.environ['OPENHANDS_BRIDGE_UID']))
        print('Docker bridge ready (Unix socket only).', flush=True)
        server.serve_forever()
