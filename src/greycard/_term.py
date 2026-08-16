"""Raw-mode terminal plumbing: alternate screen, key reads, truecolor fills."""

from __future__ import annotations

import os
import sys
import termios
import tty

ESC = "\x1b"


class Aborted(Exception):
    """The user backed out."""


_KEYS = {
    "\x1b[A": "up",
    "\x1b[B": "down",
    "\x1b[C": "right",
    "\x1b[D": "left",
    "\r": "enter",
    "\n": "enter",
    "\x1b": "esc",
    "\x7f": "backspace",
    " ": "space",
    "\x03": "ctrl-c",
}


class Terminal:
    def __init__(self) -> None:
        self._fd = sys.stdin.fileno()
        self._saved: list | None = None

    def __enter__(self) -> "Terminal":
        self._saved = termios.tcgetattr(self._fd)
        tty.setraw(self._fd)
        self.write(f"{ESC}[?1049h{ESC}[?25l")
        return self

    def __exit__(self, *exc) -> None:
        self.write(f"{ESC}[?25h{ESC}[?1049l")
        if self._saved is not None:
            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._saved)

    # -- output ---------------------------------------------------------

    @property
    def size(self) -> tuple[int, int]:
        try:
            cols, rows = os.get_terminal_size()
        except OSError:
            return 80, 24
        return cols, rows

    def write(self, text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()

    def clear(self, rgb: tuple[int, int, int]) -> None:
        r, g, b = rgb
        self.write(f"{ESC}[48;2;{r};{g};{b}m{ESC}[2J{ESC}[H")

    # -- input ----------------------------------------------------------

    def read_key(self) -> str:
        ch = os.read(self._fd, 1).decode("utf-8", "ignore")
        if ch == ESC:
            # Could be a bare escape or the start of a CSI sequence. The rest
            # of a real sequence is already buffered, so a short read settles
            # it without a timeout dance.
            rest = b""
            try:
                os.set_blocking(self._fd, False)
                rest = os.read(self._fd, 8) or b""
            except BlockingIOError:
                pass
            finally:
                os.set_blocking(self._fd, True)
            ch += rest.decode("utf-8", "ignore")
        return _KEYS.get(ch, ch.lower())


def bg(rgb: tuple[int, int, int]) -> str:
    r, g, b = rgb
    return f"{ESC}[48;2;{r};{g};{b}m"


def fg(rgb: tuple[int, int, int]) -> str:
    r, g, b = rgb
    return f"{ESC}[38;2;{r};{g};{b}m"


def at(row: int, col: int) -> str:
    return f"{ESC}[{row};{col}H"


RESET = f"{ESC}[0m"
