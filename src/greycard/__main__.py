"""greycard — by-eye display calibration for Hyprland."""

from __future__ import annotations

import argparse
import sys

from . import _daemon, _state
from ._correction import Correction
from ._gamma import GammaControl, GammaError
from ._term import Aborted, Terminal
from ._ui import run


def _calibrate(output: str, guided: bool) -> int:
    # Only one client may hold a monitor's gamma ramps, so the daemon has to
    # let go before we can take them. Stop it outright rather than racing it:
    # Hyprland permanently leaks any gamma controller that loses that race.
    was_running = _daemon.stop()

    try:
        screen = GammaControl(output)
        screen.set(Correction().ramps(), verify=True)
    except GammaError as exc:
        print(f"greycard: {exc}", file=sys.stderr)
        if was_running:
            _daemon.start(output)
        return 1

    try:
        with Terminal() as term:
            try:
                correction = run(term, screen, guided=guided)
            except Aborted:
                correction = None
    except GammaError as exc:
        print(f"greycard: {exc}", file=sys.stderr)
        correction = None
    finally:
        screen.close()

    if correction is None:
        if was_running:
            _daemon.start(output)
        print("Nothing saved — display left as it was.")
        return 0

    _state.save_state(correction)
    _state.write_profile(correction)
    _state.install_autostart()
    _daemon.start(output)

    print(f"Calibrated: {correction.describe()}")
    print(f"Saved to:   {_state.STATE}")
    print(f"ICC export: {_state.PROFILE}")
    print("Held by `greycard daemon`, started with your session from now on.")
    print("`greycard off` to compare, `greycard on` to bring it back.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="greycard", description="By-eye display calibration for Hyprland."
    )
    parser.add_argument("-o", "--output", help="monitor name (default: the internal panel)")
    parser.add_argument(
        "-g",
        "--guided",
        action="store_true",
        help="converge by picking the most neutral of five patches, instead of by slider",
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("calibrate", help="run the calibration interview (default)")
    sub.add_parser("on", help="apply the saved calibration now")
    sub.add_parser("off", help="drop to an uncorrected screen")
    sub.add_parser("status", help="show the saved calibration")
    sub.add_parser("remove", help="stop applying it, and unhook it from startup")
    sub.add_parser("daemon", help="hold the calibration for this session (run at startup)")

    args = parser.parse_args(argv)
    output = args.output or _state.default_output()
    command = args.command or "calibrate"

    if command == "calibrate":
        if not sys.stdin.isatty():
            print("greycard needs a terminal to run in.", file=sys.stderr)
            return 1
        return _calibrate(output, args.guided)

    if command == "daemon":
        return _daemon.serve(output)

    if command == "on":
        if _state.load_state() is None:
            print("No saved calibration. Run `greycard` first.", file=sys.stderr)
            return 1
        if _daemon.start(output):
            print("Applied.")
            return 0
        print("greycard: could not take the gamma ramps.", file=sys.stderr)
        return 1

    if command == "off":
        print("Uncorrected." if _daemon.stop() else "Was not applied.")
        return 0

    if command == "status":
        saved = _state.load_state()
        if saved is None:
            print("No saved calibration.")
            return 0
        running = _daemon.pid()
        print(f"Calibration: {saved.describe()}")
        print(f"Applied now: {'yes (pid %d)' % running if running else 'no'}")
        print(f"At startup:  {'yes' if _state.autostarts() else 'no'}")
        print(f"ICC export:  {_state.PROFILE}")
        return 0

    if command == "remove":
        _daemon.stop()
        removed = _state.remove_autostart()
        print("Removed." if removed else "Nothing was installed.")
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
