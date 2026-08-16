"""The process that holds the correction for the session.

wlr-gamma-control drops a client's ramps the moment it disconnects, so
something has to stay resident. That is how gammastep, wl-gammarelay and
hyprsunset all work, and on Hyprland 0.56 it is the only approach that does
not fight the compositor:

  - An ICC profile in a monitor rule *does* survive without a process, but
    changing one never refreshes the gamma ramps (`updateVCGTRamps()` is
    reachable only from the hard apply path), so making one take effect means
    forcing a geometry change — visible, and liable to be written back into
    your config by anything that persists monitor state.
  - While an ICC owns the ramps, gamma control is refused outright, so the
    two mechanisms cannot even take turns without that same geometry dance.

A resident holder sidesteps all of it. The cost is one small sleeping
process; the benefit is that nothing ever touches your display geometry.
"""

from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from ._correction import Correction
from ._gamma import GammaControl, GammaError
from ._state import STATE_DIR, load_state

PIDFILE = STATE_DIR / "daemon.pid"

_screen: GammaControl | None = None


def pid() -> int | None:
    """The running daemon's pid, or None. Clears the pidfile if it is stale."""
    try:
        value = int(PIDFILE.read_text().strip())
    except (OSError, ValueError):
        return None
    try:
        os.kill(value, 0)
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            PIDFILE.unlink(missing_ok=True)
            return None
        if exc.errno != errno.EPERM:
            return None
    return value


def stop() -> bool:
    existing = pid()
    if existing is None:
        return False
    try:
        os.kill(existing, signal.SIGTERM)
    except OSError:
        PIDFILE.unlink(missing_ok=True)
        return False
    for _ in range(40):
        time.sleep(0.05)
        if pid() is None:
            return True
    return True


def nudge() -> bool:
    """Tell a running daemon to re-read the saved calibration."""
    existing = pid()
    if existing is None:
        return False
    try:
        os.kill(existing, signal.SIGHUP)
    except OSError:
        return False
    return True


def start(output: str | None = None) -> bool:
    """Launch the daemon detached, and wait until it has the ramps."""
    if nudge():
        return True
    argv = [sys.executable, "-m", "greycard", "daemon"]
    if output:
        argv[3:3] = ["--output", output]
    subprocess.Popen(
        argv,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(60):
        time.sleep(0.05)
        if pid() is not None:
            return True
    return False


def serve(output: str) -> int:
    """Hold the ramps until told otherwise. This is the daemon body."""
    global _screen

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    correction = load_state() or Correction()

    def reload_state(*_args) -> None:
        nonlocal correction
        correction = load_state() or Correction()
        if _screen is not None:
            try:
                _screen.set(correction.ramps())
            except (GammaError, OSError):
                pass

    def shutdown(*_args) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGHUP, reload_state)
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    PIDFILE.write_text(f"{os.getpid()}\n")
    try:
        while True:
            try:
                _screen = GammaControl(output)
                _screen.set(correction.ramps())
                while True:
                    # Woken only by a signal; SIGHUP re-applies, SIGTERM exits.
                    signal.pause()
            except (GammaError, OSError):
                # The compositor may be restarting, or the monitor may have
                # gone away. Neither is fatal — wait and take the ramps again.
                if _screen is not None:
                    _screen.close()
                    _screen = None
                time.sleep(3)
    except SystemExit:
        return 0
    finally:
        if _screen is not None:
            _screen.close()
        PIDFILE.unlink(missing_ok=True)
