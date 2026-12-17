"""Console setup and saved-secret lifecycle; fixtures contain fake credentials."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'files'))
import compose_support


class SecretLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name) / 'secrets'
        self.directory.mkdir()
        patcher = patch.object(compose_support, 'SECRET_DIR', self.directory)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.args = argparse.Namespace(interactive=True)
        self.auth = json.dumps({'auth_mode': 'chatgpt', 'tokens': {
            'access_token': 'fake-sensitive-access', 'refresh_token': 'fake-sensitive-refresh'}})

    def configure(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            compose_support.configure(self.args)
        return output.getvalue()

    def console(self, normal=None, tokens=None):
        self.args.interactive = True
        normal = ['', '', 'n', 'n', ''] if normal is None else normal
        tokens = ['fake-go-token'] if tokens is None else tokens
        with patch('builtins.input', side_effect=normal) as normal_input, \
             patch('compose_support.secret_input', side_effect=tokens) as token_input:
            output = self.configure()
        self.normal_prompts = [call.args[0] for call in normal_input.call_args_list]
        self.token_prompts = [call.args[0] for call in token_input.call_args_list]
        return output

    def saved(self):
        return json.loads((self.directory / 'bootstrap.json').read_text())

    def files(self):
        return {p.name: p.read_bytes() for p in self.directory.iterdir()}

    def test_normal_start_reuses_console_configuration_without_replacing_keys_or_seed(self):
        self.console()
        files = list(self.directory.iterdir())
        before = {p.name: (p.read_bytes(), p.stat().st_ino) for p in files}
        self.args.interactive = False
        with patch('builtins.input', side_effect=AssertionError('Normal start must not prompt')):
            output = self.configure()
        self.assertEqual(before, {p.name: (p.read_bytes(), p.stat().st_ino) for p in files})
        for value, _ in before.values():
            self.assertNotIn(value.decode().strip(), output)
        self.assertTrue(self.saved()['dockerSessionsEnabled'])
        if os.name == 'posix':
            self.assertTrue(all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in files))

    def test_pasted_codex_go_model_and_default_are_configured_only_at_prompts(self):
        output = self.console(['2', 'fake-codex-model', '', 'opencode-go', 'n', 'n', ''],
                              [self.auth, 'fake-go-token'])
        saved = self.saved()
        self.assertTrue(saved['codex']['enabled'])
        self.assertEqual(saved['codex']['model'], 'fake-codex-model')
        self.assertIn('fake-sensitive-refresh', saved['codex']['authJson'])
        self.assertEqual(saved['defaultProvider'], 'opencode-go')
        self.assertNotIn('fake-sensitive', output)
        self.assertNotIn('fake-go-token', output)

    def test_additional_application_secret_is_entered_at_console(self):
        output = self.console(['', '', 'n', 'n', 'OTHER_TOKEN', ''],
                              ['fake-go-token', 'fake-application-secret'])
        self.assertEqual(self.saved()['secrets']['OTHER_TOKEN'], 'fake-application-secret')
        self.assertNotIn('fake-application-secret', output)

    def test_invalid_pasted_auth_does_not_replace_existing_secrets(self):
        self.console()
        before = self.files()
        with self.assertRaises(ValueError):
            self.console(['2', '', '', '', 'n', 'n', ''], ['invalid-json', ''])
        self.assertEqual(before, self.files())

    def test_missing_key_requires_restore_instead_of_silent_rotation(self):
        self.console()
        (self.directory / 'encryption_key').unlink()
        self.args.interactive = False
        with self.assertRaisesRegex(ValueError, 'Authentication keys are missing'):
            self.configure()
        self.assertFalse((self.directory / 'encryption_key').exists())

    def test_partial_jira_credentials_rejected_before_writing_keys(self):
        with self.assertRaises(RuntimeError):
            self.console(['', '', 'y', '', '', '', 'n', ''], ['fake-go-token', 'fake-jira-token'])
        self.assertFalse((self.directory / 'encryption_key').exists())

    def test_no_provider_rejected_without_writing_keys(self):
        with self.assertRaisesRegex(ValueError, 'At least one credential'):
            self.console([''], [''])
        self.assertFalse((self.directory / 'session_api_key').exists())

    def test_first_start_without_saved_configuration_requires_console_setup(self):
        self.args.interactive = False
        with self.assertRaisesRegex(ValueError, 'Run -Configure / --configure'):
            self.configure()
        self.assertEqual(self.files(), {})

    def test_codex_only_and_both_are_accepted(self):
        for go in ({}, {'enabled': True, 'token': 'fake-go-token'}):
            config = {'codex': {'enabled': True, 'authJson': self.auth}, 'opencodeGo': go}
            result = compose_support.validate_configuration(config)
            self.assertEqual(result['defaultProvider'], 'codex')
            self.assertTrue(result['requireProvider'])

    def test_default_cannot_select_missing_provider(self):
        with self.assertRaisesRegex(ValueError, 'configured provider'):
            compose_support.validate_configuration({'opencodeGo': {'enabled': True, 'token': 'fake-go-token'},
                                                    'defaultProvider': 'codex'})

    def test_device_sign_in_uses_private_temporary_home_and_saves_result(self):
        homes = []

        def fake_login(command, env):
            self.assertIn('--device-auth', command)
            self.assertIn('cli_auth_credentials_store="file"', command)
            homes.append(Path(env['CODEX_HOME']))
            (homes[-1] / 'auth.json').write_text(self.auth)
            return argparse.Namespace(returncode=0)

        with patch('compose_support.subprocess.run', side_effect=fake_login):
            output = self.console(['1', '', 'n', 'n', ''], [''])
        self.assertNotIn('fake-sensitive-access', output)
        self.assertFalse(homes[0].exists())
        self.assertEqual(self.saved()['defaultProvider'], 'codex')

    def test_codex_model_can_be_retained_and_reset_from_console(self):
        self.console(['2', 'fake-selected-model', 'n', 'n', ''], [self.auth, ''])
        with patch('compose_support.login_codex', return_value=self.auth):
            self.console(['1', '', 'n', 'n', ''], [''])
        self.assertEqual(self.saved()['codex']['model'], 'fake-selected-model')
        self.console(['', 'automatic', 'n', 'n', ''], [''])
        self.assertEqual(self.saved()['codex']['model'], '')

    def test_jira_url_email_use_normal_input_and_tokens_use_clearing_prompt(self):
        output = self.console(['', '', 'y', 'https://example.atlassian.net', 'test@example.com', '', 'n', ''],
                              ['fake-go-token', 'fake-jira-token'])
        self.assertTrue(any(prompt.startswith('JIRA_URL ') for prompt in self.normal_prompts))
        self.assertTrue(any(prompt.startswith('JIRA_EMAIL ') for prompt in self.normal_prompts))
        self.assertTrue(any(prompt.startswith('JIRA_API_TOKEN ') for prompt in self.token_prompts))
        self.assertFalse(any(prompt.startswith(('JIRA_URL ', 'JIRA_EMAIL ')) for prompt in self.token_prompts))
        self.assertIn('Jira site: https://example.atlassian.net', output)
        self.assertEqual(self.saved()['secrets']['JIRA_EMAIL'], 'test@example.com')
        self.assertEqual(self.saved()['secrets']['JIRA_API_TOKEN'], 'fake-jira-token')

    def test_github_prompt_uses_clearing_input_and_empty_keeps_token_and_keys(self):
        output = self.console(['', '', 'n', 'y', ''], ['fake-go-token', 'fake-github-token'])
        self.assertTrue(any(prompt.startswith('GITHUB_TOKEN ') for prompt in self.token_prompts))
        self.assertNotIn('fake-github-token', output)
        before = self.files()
        self.console(['', '', 'n', 'y', ''], ['', ''])
        self.assertEqual(before, self.files())

    def test_invalid_console_token_does_not_replace_existing_secrets(self):
        self.console()
        before = self.files()
        with self.assertRaisesRegex(RuntimeError, 'whitespace'):
            self.console(['', '', 'n', 'y', ''], ['', 'fake-token\nheader-injection'])
        self.assertEqual(before, self.files())

    def test_local_ui_auto_connects_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(compose_support.canvas_command(),
                             ['agent-canvas', '--host', '0.0.0.0', '--allow-lan-session-key', '--port', '8000'])

    def test_manual_backend_key_entry_can_be_explicitly_enabled(self):
        with patch.dict(os.environ, OPENHANDS_AUTO_CONNECT='false'):
            self.assertEqual(compose_support.canvas_command(),
                             ['agent-canvas', '--host', '0.0.0.0', '--public', '--port', '8000'])


class StorageMountTests(unittest.TestCase):
    def test_discovers_daemon_path_for_named_volume_and_desktop_bind(self):
        for kind, source, expected in [
            ('volume', '/var/lib/docker/volumes/test_data/_data', '/var/lib/docker/volumes/test_data/_data'),
            ('bind', '/run/desktop/mnt/host/c/OpenHands Data', '/run/desktop/mnt/host/c/OpenHands Data'),
            ('bind', 'C:/OpenHands Data', '/run/desktop/mnt/host/c/OpenHands Data'),
            ('bind', r'D:\OpenHands Data', '/run/desktop/mnt/host/d/OpenHands Data'),
        ]:
            with self.subTest(kind=kind), \
                 patch.dict(os.environ, HOSTNAME='bridge-test'), \
                 patch.object(compose_support, 'engine_json', return_value={'Mounts': [
                     {'Type': kind, 'Source': source, 'Destination': '/data'},
                     {'Type': 'volume', 'Source': '/socket-data', 'Destination': '/run/openhands-bridge'},
                 ]}) as inspect:
                self.assertEqual(compose_support.shared_data_root(), expected)
                inspect.assert_called_once_with('/containers/bridge-test/json')

    def test_rejects_missing_ambiguous_or_invalid_data_mounts(self):
        valid = {'Type': 'bind', 'Source': '/host/data', 'Destination': '/data'}
        for mounts in [[], [valid, valid], [dict(valid, Type='tmpfs')],
                       [dict(valid, Source='relative/data')], [dict(valid, Source='/data/../etc')]]:
            with self.subTest(mounts=mounts), \
                 patch.dict(os.environ, HOSTNAME='bridge-test'), \
                 patch.object(compose_support, 'engine_json', return_value={'Mounts': mounts}):
                with self.assertRaises(RuntimeError):
                    compose_support.shared_data_root()


if __name__ == '__main__':
    unittest.main()
