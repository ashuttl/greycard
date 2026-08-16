"""Live adjustment: you turn a knob, the whole screen answers.

Ramps go straight to the compositor over wlr-gamma-control, which lands on
the next frame, so this behaves like a slider rather than a render queue.
What you are looking at while you adjust is what the saved profile will do.
"""

from __future__ import annotations

import dataclasses

from ._correction import LIMIT, Correction
from ._gamma import GammaControl
from ._term import Aborted, Terminal, at, bg, fg

FIELD = (230, 230, 230)
INK = (70, 70, 70)
FAINT = (140, 140, 140)

# A tone ramp, so a cast that only shows in one part of the range is visible.
RAMP = (255, 220, 185, 150, 115, 75, 35)

# Sized against Correction.LIMIT: roughly fifty presses from centre to either
# end on the coarse step, so a held key sweeps the usable range in a second or
# two without shooting past it.
COARSE = 0.0025
FINE = 0.0005

# Encoded value whose light output is half of white on a gamma-2.2 display:
# 255 * 0.5 ** (1 / 2.2). Match a 50% dither to this and the panel is at 2.2.
GAMMA_TARGET_LEVEL = 186

BLACK = (0, 0, 0)
WHITE = (255, 255, 255)

# Ways to get half the pixels black and half white. The shade glyphs (░▒▓) are
# the obvious choice and the wrong one: plenty of terminals render them as a
# flat alpha blend, which is a solid mid-grey and measures nothing. Block
# elements are geometry rather than shading, so they come out crisp. Which of
# these blends best still depends on the font, hence the cycle key.
PATTERNS = ("stripes", "checker", "quadrant", "cells", "shade")

PATTERN_HELP = {
    "stripes": "half-cell horizontal stripes",
    "checker": "half-cell checkerboard",
    "quadrant": "quarter-cell checkerboard",
    "cells": "whole-cell checkerboard",
    "shade": "shade glyph (only if your font dithers it)",
}


def _dither(kind: str, start: int, width: int, row: int) -> str:
    """A run of 50%-duty black and white, phase-correct from column `start`."""
    if kind == "stripes":
        return fg(BLACK) + bg(WHITE) + "▀" * width
    if kind == "quadrant":
        return fg(BLACK) + bg(WHITE) + ("▚" if row % 2 == 0 else "▞") * width
    if kind == "shade":
        return fg(BLACK) + bg(WHITE) + "▒" * width
    if kind == "checker":
        glyphs = "".join("▀" if (start + i + row) % 2 == 0 else "▄" for i in range(width))
        return fg(BLACK) + bg(WHITE) + glyphs
    # cells: coarsest, but it cannot be defeated by font rendering
    return "".join(
        bg(BLACK if (start + i + row) % 2 else WHITE) + " " for i in range(width)
    )


def _chrome(term: Terminal, title: str, readout: list[str], hint: str, out: list[str]) -> None:
    cols, rows = term.size
    out.append(at(1, max(1, (cols - len(title)) // 2 + 1)))
    out.append(bg(FIELD) + fg(INK) + title)
    first = rows - 1 - len(readout)
    for i, line in enumerate(readout):
        out.append(at(first + i, max(1, (cols - len(line)) // 2 + 1)))
        out.append(bg(FIELD) + fg(INK) + line)
    out.append(at(rows - 1, max(1, (cols - len(hint)) // 2 + 1)))
    out.append(bg(FIELD) + fg(FAINT) + hint)
    out.append(at(rows, 1) + bg(FIELD))


def _scale(value: float, low_label: str, high_label: str, width: int = 21) -> str:
    """A little travel indicator, so the end of the range is never a surprise."""
    position = round((value / LIMIT + 1) / 2 * (width - 1))
    position = max(0, min(width - 1, position))
    track = ["─"] * width
    track[width // 2] = "┼"
    track[position] = "●"
    edge = "!" if abs(value) >= LIMIT - 1e-9 else " "
    return f"{low_label:>7s} {''.join(track)} {high_label:<7s}{edge}"


def grey_balance(term: Terminal, screen: GammaControl, start: Correction) -> Correction:
    """Nudge the white point while watching the whole screen move."""
    correction = start
    bypassed = False
    fine = False
    screen.set(correction.ramps())

    while True:
        cols, rows = term.size
        count = len(RAMP)
        gap = 1
        width = max(4, min(14, (cols - gap * (count - 1) - 4) // count))
        height = max(4, min(11, rows - 8))
        span = count * width + (count - 1) * gap
        left = max(1, (cols - span) // 2 + 1)
        top = max(3, (rows - height) // 2 - 1)

        out = [bg(FIELD), "\x1b[2J"]
        for row in range(height):
            out.append(at(top + row, left))
            for i, level in enumerate(RAMP):
                if i:
                    out.append(bg(FIELD) + " " * gap)
                out.append(bg((level, level, level)) + " " * width)

        step = FINE if fine else COARSE
        state = "   [BYPASSED]" if bypassed else ""
        readout = [
            _scale(correction.tint, "green", "magenta") + "   " + _scale(correction.temp, "cool", "warm"),
            f"{correction.describe()}   step {'fine' if fine else 'coarse'}{state}",
        ]
        hint = (
            "←/→ green–magenta  ·  ↑/↓ warm–cool  ·  f fine  ·  space bypass"
            "  ·  0 reset  ·  enter next  ·  q quit"
        )
        _chrome(term, "Grey balance — take the color out of the greys", readout, hint, out)
        term.write("".join(out))

        key = term.read_key()
        changed = True
        if key in ("q", "esc", "ctrl-c"):
            raise Aborted
        elif key == "left":
            correction = correction.nudged(tint=-step)
        elif key == "right":
            correction = correction.nudged(tint=step)
        elif key == "up":
            correction = correction.nudged(temp=step)
        elif key == "down":
            correction = correction.nudged(temp=-step)
        elif key == "0":
            correction = dataclasses.replace(correction, tint=0.0, temp=0.0)
        elif key == "f":
            fine = not fine
            changed = False
        elif key == "space":
            bypassed = not bypassed
        elif key == "enter":
            screen.set(correction.ramps())
            return correction
        else:
            changed = False

        if changed:
            screen.set((Correction() if bypassed else correction).ramps())


def gamma_match(term: Terminal, screen: GammaControl, start: Correction) -> Correction:
    """The old Apple trick: make a solid patch vanish into a dithered field.

    Half the field's pixels are black and half are white, so it emits half of
    white's light no matter what a gamma ramp does to the midtones — it is a
    fixed reference the correction cannot move. The solid patch floating in
    it sits at the value that *should* be half the light at gamma 2.2. Trim
    until the patch disappears and the panel is at 2.2 by definition.

    A patch embedded in the field is much easier to judge than two fields
    meeting at a seam: you are looking for something to stop existing.
    """
    correction = start
    fine = False
    pattern = 0
    screen.set(correction.ramps())

    while True:
        cols, rows = term.size
        field_w = max(20, min(64, cols - 8))
        field_h = max(6, min(16, rows - 10))
        patch_w = max(6, field_w // 3)
        patch_h = max(2, field_h // 3)
        left = max(1, (cols - field_w) // 2 + 1)
        top = max(3, (rows - field_h) // 2 - 1)

        patch_left = (field_w - patch_w) // 2
        patch_top = (field_h - patch_h) // 2
        kind = PATTERNS[pattern]
        solid = (GAMMA_TARGET_LEVEL,) * 3

        out = [bg(FIELD), "\x1b[2J"]
        for row in range(field_h):
            out.append(at(top + row, left))
            if patch_top <= row < patch_top + patch_h:
                out.append(_dither(kind, 0, patch_left, row))
                out.append(bg(solid) + " " * patch_w)
                out.append(
                    _dither(kind, patch_left + patch_w, field_w - patch_left - patch_w, row)
                )
            else:
                out.append(_dither(kind, 0, field_w, row))

        step = 0.02 if not fine else 0.005
        effective = 2.2 / correction.gamma if correction.gamma else 2.2
        readout = [
            "Squint, lean back, or shrink your font until the texture blends to"
            " flat grey. Then trim until the centre patch disappears.",
            f"gamma trim {correction.gamma:.3f}   ·   panel reads about {effective:.2f}"
            f"   ·   {PATTERN_HELP[kind]}",
        ]
        hint = (
            "←/→ trim  ·  d change texture  ·  f fine  ·  0 reset"
            "  ·  s skip  ·  enter next  ·  q quit"
        )
        _chrome(term, "Gamma — make the centre patch disappear", readout, hint, out)
        term.write("".join(out))

        key = term.read_key()
        changed = True
        if key in ("q", "esc", "ctrl-c"):
            raise Aborted
        elif key == "left":
            correction = correction.nudged(gamma=-step)
        elif key == "right":
            correction = correction.nudged(gamma=step)
        elif key == "0":
            correction = dataclasses.replace(correction, gamma=1.0)
        elif key == "d":
            pattern = (pattern + 1) % len(PATTERNS)
            changed = False
        elif key == "f":
            fine = not fine
            changed = False
        elif key == "s":
            correction = dataclasses.replace(correction, gamma=1.0)
            screen.set(correction.ramps())
            return correction
        elif key == "enter":
            screen.set(correction.ramps())
            return correction
        else:
            changed = False

        if changed:
            screen.set(correction.ramps())
