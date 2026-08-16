"""The calibration interview.

The screen can only ever wear one correction at a time, so candidates are
baked into the patch pixels instead and compared side by side. Judging which
of five patches is closest to neutral is a far easier and more repeatable
task than judging whether one patch in isolation *is* neutral — which is the
question a lone slider asks, and the reason eyeballing a white point usually
goes badly.

Each candidate is luminance-matched to the neutral reference, so the patches
differ in color and nothing else. Without that they differ in brightness
too, and brightness wins every tie.
"""

from __future__ import annotations

import dataclasses

from ._correction import Correction
from ._gamma import GammaControl
from ._live import gamma_match, grey_balance
from ._term import Aborted, Terminal, at, bg, fg

SURROUND = (26, 26, 26)
INK = (128, 128, 128)
INK_BRIGHT = (200, 200, 200)
MARKER = (150, 150, 150)

CANDIDATES = 5
LUMA = (0.2126, 0.7152, 0.0722)


def _to_linear(v: float) -> float:
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _to_srgb(v: float) -> float:
    v = max(0.0, min(1.0, v))
    return v * 12.92 if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def patch_rgb(level: int, correction: Correction) -> tuple[int, int, int]:
    """A neutral grey pushed by `correction`, then put back to the same luminance.

    The correction is defined on encoded values (that is what a gamma ramp
    acts on), so it is applied there; the luminance rescale has to happen in
    linear light, where luminance actually means something.
    """
    base = level / 255
    encoded = [base * gain for gain in correction.gains]
    linear = [_to_linear(v) for v in encoded]

    y = sum(w * c for w, c in zip(LUMA, linear))
    y_ref = _to_linear(base)
    if y > 0:
        linear = [c * (y_ref / y) for c in linear]

    return tuple(max(0, min(255, round(_to_srgb(c) * 255))) for c in linear)


def _draw_strip(
    term: Terminal,
    title: str,
    hint: str,
    level: int,
    corrections: list[Correction],
    selected: int,
) -> None:
    cols, rows = term.size
    gap = 2
    width = max(6, min(16, (cols - gap * (CANDIDATES + 1)) // CANDIDATES))
    height = max(5, min(13, rows - 9))

    span = CANDIDATES * width + (CANDIDATES - 1) * gap
    left = max(1, (cols - span) // 2 + 1)
    top = max(3, (rows - height) // 2)

    out = [bg(SURROUND), f"\x1b[2J"]

    out.append(at(1, max(1, (cols - len(title)) // 2 + 1)))
    out.append(bg(SURROUND) + fg(INK) + title)

    swatches = [patch_rgb(level, c) for c in corrections]
    for row in range(height):
        out.append(at(top + row, left))
        for i, rgb in enumerate(swatches):
            if i:
                out.append(bg(SURROUND) + " " * gap)
            out.append(bg(rgb) + " " * width)

    # Selection marker and index sit outside the patches so their own color
    # cannot contaminate the judgement.
    out.append(at(top + height, left))
    for i in range(CANDIDATES):
        if i:
            out.append(bg(SURROUND) + " " * gap)
        mark = "─" * width if i == selected else " " * width
        out.append(bg(SURROUND) + fg(MARKER) + mark)

    out.append(at(top + height + 1, left))
    for i in range(CANDIDATES):
        if i:
            out.append(bg(SURROUND) + " " * gap)
        label = str(i + 1).center(width)
        color = INK_BRIGHT if i == selected else INK
        out.append(bg(SURROUND) + fg(color) + label)

    out.append(at(rows - 1, max(1, (cols - len(hint)) // 2 + 1)))
    out.append(bg(SURROUND) + fg(INK) + hint)
    out.append(at(rows, 1) + bg(SURROUND))

    term.write("".join(out))


def _choose(
    term: Terminal,
    title: str,
    level: int,
    base: Correction,
    axis: str,
    values: list[float],
) -> int:
    corrections = [dataclasses.replace(base, **{axis: v}) for v in values]
    selected = CANDIDATES // 2
    hint = "←/→ or 1-5 to compare  ·  enter to pick the most neutral  ·  q to quit"

    while True:
        _draw_strip(term, title, hint, level, corrections, selected)
        key = term.read_key()
        if key in ("q", "esc", "ctrl-c"):
            raise Aborted
        if key == "left":
            selected = max(0, selected - 1)
        elif key == "right":
            selected = min(CANDIDATES - 1, selected + 1)
        elif key in "12345":
            selected = int(key) - 1
        elif key == "enter":
            return selected


def refine(
    term: Terminal,
    title: str,
    level: int,
    base: Correction,
    axis: str,
    *,
    center: float = 0.0,
    span: float = 0.10,
    rounds: int = 4,
) -> float:
    """Narrow in on one axis by repeated five-way comparison."""
    for round_no in range(rounds):
        step = span / 2
        values = [center + (i - CANDIDATES // 2) * step for i in range(CANDIDATES)]
        heading = f"{title}   ·   pass {round_no + 1} of {rounds}"
        center = values[_choose(term, heading, level, base, axis, values)]
        span *= 0.45
    return center


def message(term: Terminal, lines: list[str], hint: str) -> str:
    cols, rows = term.size
    out = [bg(SURROUND), "\x1b[2J"]
    top = max(2, (rows - len(lines)) // 2)
    for i, line in enumerate(lines):
        color = INK_BRIGHT if i == 0 else INK
        out.append(at(top + i, max(1, (cols - len(line)) // 2 + 1)))
        out.append(bg(SURROUND) + fg(color) + line)
    out.append(at(rows - 1, max(1, (cols - len(hint)) // 2 + 1)))
    out.append(bg(SURROUND) + fg(INK) + hint)
    out.append(at(rows, 1))
    term.write("".join(out))
    return term.read_key()


def review(term: Terminal, correction: Correction, screen: GammaControl) -> str:
    """Full-screen before/after, applied for real through the compositor."""
    showing_correction = True
    screen.set(correction.ramps())

    while True:
        cols, rows = term.size
        state = "CORRECTED" if showing_correction else "uncorrected"
        lines = [
            "Here it is on everything at once.",
            "",
            f"[{state}]   {correction.describe()}",
        ]
        out = [bg((235, 235, 235)), "\x1b[2J"]
        top = max(2, rows // 2 - 2)
        for i, line in enumerate(lines):
            out.append(at(top + i, max(1, (cols - len(line)) // 2 + 1)))
            out.append(bg((235, 235, 235)) + fg((60, 60, 60)) + line)
        hint = "space to toggle before/after  ·  s to save  ·  r to redo  ·  q to discard"
        out.append(at(rows - 1, max(1, (cols - len(hint)) // 2 + 1)))
        out.append(bg((235, 235, 235)) + fg((110, 110, 110)) + hint)
        out.append(at(rows, 1))
        term.write("".join(out))

        key = term.read_key()
        if key == "space":
            showing_correction = not showing_correction
            screen.set((correction if showing_correction else Correction()).ramps())
        elif key in ("s", "r"):
            return key
        elif key in ("q", "esc", "ctrl-c"):
            return "q"


def _guided(term: Terminal, screen: GammaControl) -> Correction:
    """Converge by comparison rather than by eye-balling a slider."""
    # Candidates are baked into the patch pixels, so the ramps must be
    # neutral or the comparison is measuring both at once.
    screen.set(Correction().ramps())
    base = Correction()

    tint = refine(
        term, "Green ←→ magenta, in the highlights", 220, base, "tint",
        span=0.10, rounds=4,
    )
    base = dataclasses.replace(base, tint=tint)

    temp = refine(
        term, "Warm ←→ cool, in the highlights", 220, base, "temp",
        span=0.10, rounds=3,
    )
    base = dataclasses.replace(base, temp=temp)

    # Casts are rarely uniform across the tone range. Re-checking tint in the
    # midtones and splitting the difference beats calibrating the highlights
    # perfectly and letting everything else drift.
    tint_mid = refine(
        term, "Green ←→ magenta, in the midtones", 140, base, "tint",
        center=tint, span=0.03, rounds=2,
    )
    return dataclasses.replace(base, tint=(tint + tint_mid) / 2)


LIVE_INTRO = [
    "greycard",
    "",
    "A by-eye calibration for the panel you are looking at.",
    "",
    "Two steps. First you take the color out of a row of greys, then you",
    "trim the gamma. The whole screen responds as you adjust, so what you",
    "are looking at is always exactly what you will get.",
    "",
    "Set your brightness where you normally keep it, and give your eyes a",
    "few seconds to settle before you start trusting them.",
]

GUIDED_INTRO = [
    "greycard — guided",
    "",
    "You will be shown five grey patches at a time. One of them is the most",
    "neutral. Pick it. The spread narrows each pass until you genuinely",
    "cannot tell — that is the right place to stop.",
    "",
    "Picking the most neutral of five is something eyes are good at.",
    "Deciding whether one patch alone is neutral is something eyes are bad",
    "at, which is why this asks you to compare and never to judge.",
]


def run(term: Terminal, screen: GammaControl, *, guided: bool = False) -> Correction | None:
    """The whole interview. Returns the chosen correction, or None if abandoned."""
    intro = GUIDED_INTRO if guided else LIVE_INTRO
    if message(term, intro, "enter to begin  ·  q to quit") in ("q", "esc", "ctrl-c"):
        return None

    correction = Correction()
    while True:
        if guided:
            correction = _guided(term, screen)
        else:
            correction = grey_balance(term, screen, correction)
            correction = gamma_match(term, screen, correction)

        verdict = review(term, correction, screen)
        if verdict == "s":
            return correction
        if verdict == "q":
            return None
