import contextlib
import io
import json
import os
from pathlib import Path
import socket
import socketserver
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'files'))
import docker_bridge
import docker_runtime
from stream_proxy import UnixHTTPConnection, pump


class RuntimeTests(unittest.TestCase):
    def test_bind_mapping_preserves_target_and_rejects_other_storage(self):
        self.assertEqual(docker_runtime.map_bind('/home/agent/.openhands/runtime-data/a:/persist:ro', '/daemon/data'),
                         '/daemon/data/state/runtime-data/a:/persist:ro')
        self.assertEqual(docker_runtime.map_bind('/home/agent/workspace/a:/workspace', '/daemon/data'),
                         '/daemon/data/workspace/a:/workspace')
        for source in ['/etc:/etc', '/home/agent/workspace/../../etc:/etc']:
            with self.assertRaises(RuntimeError):
                docker_runtime.map_bind(source, '/daemon/data')

    def test_symlink_outside_workspace_is_not_bind_mounted(self):
        root = Path('/home/agent/workspace')
        root.mkdir(parents=True, exist_ok=True)
        link = root / 'adapter-test-escape'
        link.symlink_to('/etc', target_is_directory=True)
        try:
            with self.assertRaises(RuntimeError):
                docker_runtime.map_bind(str(link) + ':/workspace', '/daemon/data')
        finally:
            link.unlink()

    def test_run_injects_network_and_headless_mode_and_maps_storage(self):
        with patch.object(docker_runtime, 'bridge_info', return_value={'dataRoot': '/daemon/data', 'network': 'openhands_sessions'}), \
             patch.object(docker_runtime.subprocess, 'call', return_value=0) as call:
            self.assertEqual(docker_runtime.docker(['run', '-d', '-v', '/home/agent/workspace/a:/workspace', 'image']), 0)
            args = call.call_args.args[0]
            self.assertEqual(args[:6], ['/usr/bin/docker', 'run', '--network', 'openhands_sessions', '-e', 'NO_BROWSER=1'])
            self.assertIn('/daemon/data/workspace/a:/workspace', args)

    def test_cleanup_owner_is_scoped_to_the_same_volume_as_container_creation(self):
        original = 'ai.openhands.runtime-owner=shared-logical-path'
        scoped = docker_runtime.scope_owner(original, '/daemon/data-a')
        self.assertNotEqual(scoped, docker_runtime.scope_owner(original, '/daemon/data-b'))
        with patch.object(docker_runtime, 'bridge_info', return_value={'dataRoot': '/daemon/data-a', 'network': 'openhands_sessions'}), \
             patch.object(docker_runtime.subprocess, 'call', return_value=0) as call:
            docker_runtime.docker(['run', '--label', original, 'image'])
            self.assertIn(scoped, call.call_args.args[0])
            docker_runtime.docker(['ps', '-aq', '--filter', 'label=' + original])
            self.assertIn('label=' + scoped, call.call_args.args[0])

    def test_jira_code_is_mounted_read_only_without_credentials_in_arguments(self):
        with patch.dict(os.environ, OPENHANDS_JIRA_ENABLED='1'), \
             patch.object(docker_runtime, 'bridge_info', return_value={'dataRoot': '/daemon/data', 'network': 'openhands_sessions'}), \
             patch.object(docker_runtime.subprocess, 'call', return_value=0) as call:
            docker_runtime.docker(['run', 'image'])
        self.assertIn('/daemon/data/state/integrations/jira:/opt/openhands-integrations:ro', call.call_args.args[0])
        self.assertNotIn('JIRA_API_TOKEN', ' '.join(call.call_args.args[0]))

    def test_stream_proxy_preserves_upgrade_bytes_and_half_close(self):
        client, left = socket.socketpair()
        right, upstream = socket.socketpair()
        task = threading.Thread(target=pump, args=(left, right), daemon=True)
        task.start()
        with client, upstream:
            client.settimeout(2)
            upstream.settimeout(2)
            request = b'GET /sockets HTTP/1.1\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n'
            client.sendall(request)
            self.assertEqual(upstream.recv(4096), request)
            upgrade = b'HTTP/1.1 101 Switching Protocols\r\n\r\n\x81\x05hello'
            upstream.sendall(upgrade)
            self.assertEqual(client.recv(4096), upgrade)
            client.shutdown(socket.SHUT_WR)
            self.assertEqual(upstream.recv(1), b'')
            upstream.sendall(b'final-frame')
            upstream.shutdown(socket.SHUT_WR)
            self.assertEqual(client.recv(4096), b'final-frame')
        task.join(2)
        self.assertFalse(task.is_alive())

    def test_bridge_metadata_and_engine_requests_use_private_unix_socket(self):
        class Engine(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.recv(8192)
                self.request.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK')
        with tempfile.TemporaryDirectory() as directory:
            engine_path = directory + '/engine.sock'
            bridge_path = directory + '/bridge.sock'
            with socketserver.ThreadingUnixStreamServer(engine_path, Engine) as engine, \
                 docker_bridge.Server(bridge_path, docker_bridge.Bridge) as bridge, \
                 patch.object(docker_bridge, 'ENGINE_SOCKET', engine_path), \
                 patch.dict(os.environ, OPENHANDS_SHARED_DATA_ROOT='/daemon/data', OPENHANDS_DOCKER_NETWORK='openhands_sessions'):
                threading.Thread(target=engine.serve_forever, daemon=True).start()
                threading.Thread(target=bridge.serve_forever, daemon=True).start()
                try:
                    for path in ['/openhands/bridge-info', '/_ping']:
                        connection = UnixHTTPConnection(bridge_path)
                        connection.request('GET', path)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 200)
                        data = response.read()
                        if path.endswith('bridge-info'):
                            self.assertEqual(json.loads(data)['dataRoot'], '/daemon/data')
                        else:
                            self.assertEqual(data, b'OK')
                        connection.close()
                finally:
                    bridge.shutdown()
                    engine.shutdown()


if __name__ == '__main__':
    unittest.main()
