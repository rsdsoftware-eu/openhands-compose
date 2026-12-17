"""Exercise visible token entry in a real Linux pseudo-terminal with fake data."""
import json
import os
from pathlib import Path
import re
import select
import struct
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'files'))
import terminal_input


def visible_screen(data):
    """Render the CR/LF and erase-line controls emitted by the prompt."""
    rows = ['']
    column = 0
    index = 0
    while index < len(data):
        escape = re.match(r'\x1b\[[?0-9;]*[A-Za-z~]', data[index:])
        if escape:
            if escape.group() == '\x1b[2K':
                rows[-1] = ''
            index += len(escape.group())
            continue
        character = data[index]
        if character == '\r':
            column = 0
        elif character == '\n':
            rows.append('')
        elif character.isprintable():
            row = rows[-1].ljust(column)
            rows[-1] = row[:column] + character + row[column + 1:]
            column += 1
        index += 1
    return '\n'.join(rows)


@unittest.skipUnless(os.name == 'posix', 'Prompts run in the Linux Docker TTY')
class TerminalInputTests(unittest.TestCase):
    def setUp(self):
        import fcntl
        import pty
        import termios
        self.termios = termios
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.result = Path(self.directory.name) / 'result.json'
        self.master, self.slave = pty.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, self.slave)
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 60, 0, 0))
        self.previous = termios.tcgetattr(self.slave)
        code = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from terminal_input import secret_input
try:
    result = {'value': secret_input('Token (visible until Enter): ')}
except (KeyboardInterrupt, EOFError) as error:
    result = {'cancelled': type(error).__name__}
Path(sys.argv[2]).write_text(json.dumps(result))
"""
        self.process = subprocess.Popen([sys.executable, '-B', '-c', code,
                                         str(Path(terminal_input.__file__).parent), str(self.result)],
                                        stdin=self.slave, stdout=self.slave, stderr=self.slave)
        self.addCleanup(self.stop)
        self.output = ''
        self.read_until(lambda: 'Token (visible until Enter): ' in self.output)

    def stop(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(timeout=5)

    def read_until(self, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if select.select([self.master], [], [], 0.05)[0]:
                self.output += os.read(self.master, 65536).decode('utf-8', errors='replace')
            if predicate():
                return
        self.fail('Prompt did not reach expected state: ' + repr(self.output))

    def submit(self, data=b'\r'):
        os.write(self.master, data)
        self.read_until(lambda: self.process.poll() is not None)
        while select.select([self.master], [], [], 0.05)[0]:
            self.output += os.read(self.master, 65536).decode('utf-8', errors='replace')
        self.assertEqual(self.process.returncode, 0)
        self.assertEqual(self.termios.tcgetattr(self.slave), self.previous)
        return json.loads(self.result.read_text())

    def test_value_visible_before_enter_and_erased_after_submit(self):
        token = 'fake-visible-token-123'
        os.write(self.master, token.encode())
        self.read_until(lambda: token in visible_screen(self.output))
        self.assertEqual(self.submit(), {'value': token})
        self.assertNotIn(token, visible_screen(self.output))
        self.assertIn('[submitted]', visible_screen(self.output))

    def test_long_token_stays_on_one_row_and_entire_value_is_returned(self):
        token = 'fake-' + 'abcdef0123456789' * 24
        os.write(self.master, token.encode())
        self.read_until(lambda: token[-20:] in visible_screen(self.output))
        self.assertLess(len(visible_screen(self.output).split('\n')[0]), 60)
        self.assertEqual(self.submit(), {'value': token})
        self.assertNotIn('abcdef0123456789', visible_screen(self.output))

    def test_backspace_edits_without_leaving_previous_characters(self):
        os.write(self.master, b'fake-wrongX\x7f')
        self.read_until(lambda: 'fake-wrong' in visible_screen(self.output))
        self.assertEqual(self.submit(), {'value': 'fake-wrong'})
        self.assertNotIn('fake-wrong', visible_screen(self.output))

    def test_ctrl_u_clears_the_entry(self):
        os.write(self.master, b'fake-old-secret\x15replacement')
        self.read_until(lambda: 'replacement' in visible_screen(self.output))
        self.assertNotIn('fake-old-secret', visible_screen(self.output))
        self.assertEqual(self.submit(), {'value': 'replacement'})

    def test_cancel_erases_entry_and_restores_terminal(self):
        os.write(self.master, b'fake-cancel-secret')
        self.read_until(lambda: 'fake-cancel-secret' in visible_screen(self.output))
        self.assertEqual(self.submit(b'\x03'), {'cancelled': 'KeyboardInterrupt'})
        self.assertNotIn('fake-cancel-secret', visible_screen(self.output))
        self.assertIn('[cancelled]', visible_screen(self.output))

    def test_empty_entry_keeps_or_skips(self):
        self.assertEqual(self.submit(), {'value': ''})
        self.assertIn('[kept/skipped]', visible_screen(self.output))

    def test_bracketed_paste_does_not_submit_embedded_newlines(self):
        token = '{\n"token":"fake-pasted-json"\n}'
        os.write(self.master, b'\x1b[200~' + token.encode() + b'\x1b[201~')
        self.read_until(lambda: 'fake-pasted-json' in visible_screen(self.output))
        self.assertIsNone(self.process.poll())
        self.assertEqual(json.loads(self.submit()['value']), {'token': 'fake-pasted-json'})
        self.assertNotIn('fake-pasted-json', visible_screen(self.output))

    def test_eof_erases_entry_and_restores_terminal(self):
        os.write(self.master, b'fake-eof-secret')
        self.read_until(lambda: 'fake-eof-secret' in visible_screen(self.output))
        self.assertEqual(self.submit(b'\x04'), {'cancelled': 'EOFError'})
        self.assertNotIn('fake-eof-secret', visible_screen(self.output))
