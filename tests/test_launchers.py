"""Run Bash's real setup flow with fake Docker and fake account credentials."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == 'posix' and shutil.which('bash'), 'Bash launcher runs on Linux/macOS')
class BashLauncherTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project = self.root / 'project with spaces'
        self.project.mkdir()
        for name in ('start-openhands.sh', '.env.example'):
            shutil.copyfile(REPO / name, self.project / name)
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        mock = self.bin / 'docker'
        mock.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ['TEST_DOCKER_LOG'], 'a') as log:
    log.write(json.dumps({'args': args, 'data': os.environ.get('OPENHANDS_DATA_PATH'), 'canvas': os.environ.get('CANVAS_IMAGE')}) + '\\n')
if args[0] == 'info':
    print(os.environ.get('TEST_ENGINE', 'linux'))
    sys.exit(1 if os.environ.get('TEST_ENGINE') == 'unavailable' else 0)
if args[:2] == ['volume', 'inspect']:
    sys.exit(0 if os.environ.get('TEST_VOLUME_EXISTS') == 'true' else 1)
if args[0] == 'run':
    if os.environ.get('TEST_CONFIG_FAIL') == 'true':
        sys.exit(1)
    sys.path.insert(0, os.environ['TEST_SUPPORT'])
    import compose_support
    compose_support.SECRET_DIR = Path(os.environ['TEST_SECRETS'])
    # The terminal editor has its own real-PTY tests. Here we exercise the
    # shared credential flow and launcher's stdin/argument forwarding.
    compose_support.secret_input = input
    sys.argv = ['compose_support.py', *args[args.index('/opt/openhands-compose/compose_support.py') + 1:]]
    compose_support.main()
''')
        mock.chmod(0o755)
        self.log = self.root / 'docker.jsonl'
        self.env = {**os.environ, 'PATH': str(self.bin) + ':' + os.environ['PATH'],
                    'TEST_DOCKER_LOG': str(self.log), 'TEST_SUPPORT': str(REPO / 'files'),
                    'TEST_SECRETS': str(self.project / '.secrets')}
        self.env.pop('COMPOSE_PROJECT_NAME', None)

    def launch(self, *args, answers='', success=True):
        result = subprocess.run(['bash', str(self.project / 'start-openhands.sh'),
                                 '--skip-image-pull', *args], input=answers,
                                text=True, capture_output=True, env=self.env)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def secret_files(self):
        return {p.name: p.read_bytes() for p in (self.project / '.secrets').iterdir()}

    def test_console_secrets_storage_persist_restart_and_return_to_volume(self):
        data = self.root / 'local data'
        answers = [str(data), '', 'fake-go', '', 'y', 'https://example.atlassian.net',
                   'test@example.com', 'fake-jira', '', 'y', 'fake-github',
                   'OTHER_TOKEN', 'fake-other', '']
        result = self.launch('--configure', '--secrets-only', answers='\n'.join(answers) + '\n')
        self.assertIn(f'Data folder [{self.project / "data"}]:', result.stdout)
        config = json.loads((self.project / '.secrets/bootstrap.json').read_text())
        self.assertEqual(config['opencodeGo']['token'], 'fake-go')
        self.assertEqual(config['secrets']['JIRA_API_TOKEN'], 'fake-jira')
        self.assertEqual(config['secrets']['GITHUB_TOKEN'], 'fake-github')
        self.assertEqual(config['secrets']['OTHER_TOKEN'], 'fake-other')
        setup = next(call for call in self.calls() if call['args'][0] == 'run')
        self.assertIn('-it', setup['args'])
        self.assertIn('--interactive', setup['args'])
        before = self.secret_files()
        # Empty built-in prompts keep tokens; skipped integrations remain.
        result = self.launch('--configure', '--secrets-only', answers='\n\n\n\nn\nn\n\n')
        self.assertIn(f'Data folder [{data}]:', result.stdout)
        self.assertEqual(before, self.secret_files())
        self.launch()
        up = next(call for call in self.calls() if 'up' in call['args'])
        self.assertEqual(up['data'], str(data))
        self.launch('--stop')
        self.assertEqual(self.calls()[-1]['data'], str(data))
        self.launch('--configure', '--secrets-only', answers='docker-volume\n\n\n\nn\nn\n\n')
        self.assertEqual((self.project / '.storage/data-path').read_text(), 'docker-volume\n')
        self.assertTrue(data.is_dir())
        self.assertEqual(before, self.secret_files())

    def test_removed_configuration_arguments_are_rejected_before_docker(self):
        for option in ('--bootstrap-file', '--codex-auth-file', '--opencode-go-token-file',
                       '--github-token-file', '--model', '--opencode-go-model',
                       '--default-provider', '--data-path', '--login-codex'):
            with self.subTest(option=option):
                result = self.launch(option, 'unused', success=False)
                self.assertIn('Usage:', result.stderr)
                self.assertFalse(self.log.exists())
                self.assertFalse((self.project / '.secrets').exists())

    def test_first_start_without_setup_gives_console_setup_instructions(self):
        result = self.launch(success=False)
        self.assertIn('Run -Configure / --configure', result.stderr)
        self.assertFalse((self.project / '.secrets/bootstrap.json').exists())

    def test_invalid_or_nonempty_storage_without_keys_is_rejected(self):
        for path in ('relative/path', '/tmp/invalid:path'):
            self.launch('--configure', '--secrets-only', answers=path + '\n', success=False)
        occupied = self.root / 'occupied'
        occupied.mkdir()
        (occupied / '.saved-data').write_text('keep me')
        result = self.launch('--configure', '--secrets-only', answers=str(occupied) + '\n', success=False)
        self.assertIn('authentication keys are missing', result.stderr)
        self.assertEqual((occupied / '.saved-data').read_text(), 'keep me')
        self.assertFalse((self.project / '.secrets/encryption_key').exists())
        self.assertFalse((self.project / '.storage/data-path').exists())

    def test_engine_failure_does_not_create_configuration(self):
        self.env['TEST_ENGINE'] = 'unavailable'
        result = self.launch('--configure', success=False)
        self.assertIn('Docker engine connection failed', result.stderr)
        self.assertFalse((self.project / '.env').exists())
        self.assertFalse((self.project / '.secrets').exists())

    def test_old_default_image_is_upgraded_and_custom_image_is_preserved(self):
        old_env = (self.project / '.env.example').read_text().replace(
            'openhands-compose-canvas:1.54.0', 'openhands-compose-canvas:1.48.0')
        (self.project / '.env').write_text(old_env)
        self.env.pop('CANVAS_IMAGE', None)
        self.launch('--configure', '--secrets-only', answers='\n\nfake-go\n\nn\nn\n\n')
        setup = next(call for call in self.calls() if call['args'][0] == 'run')
        self.assertIn('openhands-compose-canvas:1.54.0', setup['args'])
        self.assertEqual(setup['canvas'], 'openhands-compose-canvas:1.54.0')
        self.env['CANVAS_IMAGE'] = 'example/custom-canvas:pinned'
        previous_calls = len(self.calls())
        self.launch('--secrets-only')
        new_calls = self.calls()[previous_calls:]
        self.assertFalse(any(call['args'][0] == 'build' for call in new_calls))
        setup = next(call for call in new_calls if call['args'][0] == 'run')
        self.assertIn('example/custom-canvas:pinned', setup['args'])

    def test_predefined_folder_and_custom_choice_survive_account_setup_failure(self):
        self.env['TEST_CONFIG_FAIL'] = 'true'
        result = self.launch('--configure', answers='\n', success=False)
        predefined = self.project / 'data'
        self.assertIn(f'Predefined local folder: {predefined}', result.stdout)
        self.assertIn(f'Data folder [{predefined}]:', result.stdout)
        storage = self.project / '.storage/data-path'
        self.assertEqual(storage.read_text().strip(), str(predefined))
        custom = self.root / 'remember this folder'
        self.launch('--configure', answers=str(custom) + '\n', success=False)
        result = self.launch('--configure', answers='\n', success=False)
        self.assertIn(f'Data folder [{custom}]:', result.stdout)
        self.assertEqual(storage.read_text().strip(), str(custom))

    def test_existing_volume_is_kept_until_local_is_selected(self):
        self.env['TEST_VOLUME_EXISTS'] = 'true'
        self.env['TEST_CONFIG_FAIL'] = 'true'
        # A previous installation has authentication keys alongside its volume.
        secrets = self.project / '.secrets'
        secrets.mkdir()
        for name in ('session_api_key', 'encryption_key'):
            (secrets / name).write_text('fake-key')
        result = self.launch('--configure', answers='\n', success=False)
        self.assertIn('Data folder [docker-volume]:', result.stdout)
        self.assertIn(f'Predefined local folder: {self.project / "data"}', result.stdout)
        storage = self.project / '.storage/data-path'
        self.assertEqual(storage.read_text().strip(), 'docker-volume')
        self.launch('--configure', answers='local\n', success=False)
        self.assertEqual(storage.read_text().strip(), str(self.project / 'data'))


if __name__ == '__main__':
    unittest.main()
