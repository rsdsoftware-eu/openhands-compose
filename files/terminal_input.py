"""Visible secret entry which replaces the input line immediately on submit.

Runs in the Linux container's TTY on every host OS. Keeping the input viewport
on one row prevents long tokens from wrapping into terminal scrollback.
"""
import codecs
import os
import select
import shutil
import sys
import unicodedata


def _width(text):
    return sum(0 if unicodedata.combining(c) else 2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in text)


def _head(text, columns):
    result = ''
    for character in text:
        if _width(result + character) > columns:
            break
        result += character
    return result


def _entry_line(prompt, value, columns):
    # Reserve the final terminal column so writing never triggers line wrap.
    available = max(1, columns - 1)
    label = _head(prompt, max(0, available - 4))
    budget = available - _width(label)
    if _width(value) > budget:
        tail = ''
        for character in reversed(value):
            if _width(character + tail) > max(0, budget - 1):
                break
            tail = character + tail
        value = '<' + tail
    return label + value


def _escape(fd):
    sequence = b''
    while len(sequence) < 16 and select.select([fd], [], [], 0.05)[0]:
        sequence += os.read(fd, 1)
        if sequence[:1] == b'[':
            if len(sequence) > 1 and 0x40 <= sequence[-1] <= 0x7e:
                break
        elif sequence[:1] == b'O':
            if len(sequence) >= 2:
                break
        else:
            break
    return sequence


def secret_input(prompt):
    """Show editable input, then replace it with a value-free confirmation.

    This clears the visible line, not a terminal recorder's captured byte
    stream. Credential configuration requires an interactive terminal.
    """
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError('Credential entry requires an interactive terminal. Run -Configure / --configure from a terminal.')
    import termios
    import tty

    fd = sys.stdin.fileno()
    previous = termios.tcgetattr(fd)
    decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
    characters = []
    pasted = False
    submitted = False

    def redraw(value):
        columns = shutil.get_terminal_size(fallback=(80, 24)).columns
        sys.stdout.write('\r\x1b[2K' + _entry_line(prompt, value, columns))
        sys.stdout.flush()

    try:
        tty.setraw(fd)
        sys.stdout.write('\x1b[?2004h')
        redraw('')
        while True:
            raw = os.read(fd, 1)
            if not raw:
                raise EOFError('Input was closed.')
            if raw == b'\x1b':
                sequence = _escape(fd)
                if sequence == b'[200~':
                    pasted = True
                elif sequence == b'[201~':
                    pasted = False
                continue
            text = decoder.decode(raw)
            for character in text:
                if character in ('\r', '\n') and not pasted:
                    submitted = True
                    return ''.join(characters)
                if character == '\x03' and not pasted:
                    raise KeyboardInterrupt
                if character == '\x04' and not pasted:
                    raise EOFError('Input was closed.')
                if character in ('\x7f', '\b') and not pasted:
                    if characters:
                        characters.pop()
                elif character == '\x15' and not pasted:
                    characters.clear()
                elif character.isprintable():
                    characters.append(character)
                elif character in ('\r', '\n') and pasted:
                    characters.append(' ')
            redraw(''.join(characters))
    finally:
        # Clear on Enter, cancellation, EOF, or an exception. Never print the
        # returned value after submitting it or pass it to shell readline.
        status = '[submitted]' if submitted and characters else '[kept/skipped]' if submitted else '[cancelled]'
        try:
            redraw(status)
            sys.stdout.write('\x1b[?2004l\r\n')
            sys.stdout.flush()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, previous)
