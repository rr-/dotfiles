"""Terminal input for the live view: cbreak mode, key decoding, suspending."""

from __future__ import annotations

import contextlib
import os
import select
from collections.abc import Iterator

from rich.live import Live


def cbreak(fd: int) -> None:
    """cbreak, and Enter left as \\r, so \\n is C-j."""
    import termios
    import tty

    tty.setcbreak(fd)
    mode = termios.tcgetattr(fd)
    mode[tty.IFLAG] &= ~termios.ICRNL
    termios.tcsetattr(fd, termios.TCSANOW, mode)


@contextlib.contextmanager
def terminal_input(fd: int) -> Iterator[list]:
    import termios

    settings = termios.tcgetattr(fd)
    try:
        cbreak(fd)
        yield settings
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, settings)


@contextlib.contextmanager
def suspended(live: Live, fd: int, settings: list) -> Iterator[None]:
    """Hands the terminal back, for an editor, and takes it again afterwards."""
    import termios

    live.stop()
    termios.tcsetattr(fd, termios.TCSADRAIN, settings)
    try:
        yield
    finally:
        cbreak(fd)
        live.start(refresh=True)


class Keys:
    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.pending = b""

    def read(self, timeout: float) -> str:
        if not self.pending:
            ready, _, _ = select.select([self.fd], [], [], max(0, timeout))
            if not ready:
                return ""
            data = os.read(self.fd, 128)
            if not data:
                return "q"
            self.pending += data
        if self.pending.startswith(b"\x1b"):
            ready, _, _ = select.select([self.fd], [], [], 0.02)
            if ready:
                self.pending += os.read(self.fd, 128)
        sequences = {
            b"\x1b[A": "up",
            b"\x1b[B": "down",
            b"\x1b[C": "right",
            b"\x1b[D": "left",
            b"\x1b[5~": "page-up",
            b"\x1b[6~": "page-down",
            b"\x1b[H": "home",
            b"\x1b[F": "end",
            b"\x1b[Z": "backtab",
        }
        for sequence, key in sequences.items():
            if self.pending.startswith(sequence):
                self.pending = self.pending[len(sequence) :]
                return key
        # Alt and a key comes as ESC and the key: M-w, never a lone escape
        # with a stray w after it.
        if (
            self.pending.startswith(b"\x1b")
            and len(self.pending) > 1
            and 0x20 < self.pending[1] < 0x7F
            and self.pending[1] != ord("[")
        ):
            key, self.pending = chr(self.pending[1]), self.pending[2:]
            return f"M-{key}"
        first = self.pending[0]
        length = 1 if first < 0xC0 else 2 if first < 0xE0 else 3 if first < 0xF0 else 4
        while len(self.pending) < length:
            ready, _, _ = select.select([self.fd], [], [], 0.02)
            if not ready:
                break
            self.pending += os.read(self.fd, 128)
        raw, self.pending = self.pending[:length], self.pending[length:]
        return {
            b"\x1b": "escape",
            b"\x7f": "backspace",
            b"\x08": "backspace",
            b"\r": "enter",
            b"\n": "C-j",
            b"\x0b": "C-k",
            b"\t": "tab",
            b"\x02": "C-b",
            b"\x03": "ctrl-c",
        }.get(raw, raw.decode("utf-8", errors="replace"))
