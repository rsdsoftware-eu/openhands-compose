"""Run as uid 1000 inside Compose's controller; no account/token required.

Creates two short-lived sibling containers and verifies their isolated bind
mounts and HTTP relay. Uses the configured session image, not an LLM account.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from urllib import request
import uuid

ADAPTER = '/run/openhands-docker/bin/docker'


def docker(*args):
    # Execute the same wrapper selected by the SDK, including mount flags and
    # permissions. Invoking its Python module directly hides noexec failures.
    return subprocess.check_output([ADAPTER, *args], text=True).strip()


def main():
    identifier = 'compose-smoke-' + uuid.uuid4().hex[:12]
    base = Path('/home/agent/workspace', identifier)
    containers = []
    try:
        for index in range(2):
            workspace = base / str(index)
            workspace.mkdir(parents=True)
            (workspace / 'marker.txt').write_text(str(index))
            container = docker('run', '-d', '--name', identifier + '-' + str(index),
                               '-v', str(workspace) + ':/workspace', '--entrypoint', 'python3',
                               os.environ['OH_CONVERSATION_IMAGE'], '-m', 'http.server', '8000',
                               '--directory', '/workspace')
            containers.append(container)
            address = docker('port', container, '8000/tcp')
            for attempt in range(30):
                try:
                    with request.urlopen('http://' + address + '/marker.txt', timeout=2) as response:
                        assert response.read().decode() == str(index)
                    break
                except OSError:
                    time.sleep(1)
            else:
                raise RuntimeError('Session relay did not become ready.')
            definition = json.loads(docker('inspect', container))[0]
            assert not any(mount['Destination'] == '/var/run/docker.sock' for mount in definition['Mounts'])
            assert definition['Config']['Labels']['io.openhands.compose.project'] == os.environ['OPENHANDS_COMPOSE_PROJECT']
        assert containers[0] != containers[1]
        print('PASS: two distinct session containers, separate persisted workspaces, HTTP relays, and no session Docker socket.')
    finally:
        for container in containers:
            docker('rm', '-f', container)
        shutil.rmtree(base, ignore_errors=True)


if __name__ == '__main__':
    main()
