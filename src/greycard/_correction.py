"""The correction model: two perceptual axes plus a gamma trim.

`tint` and `temp` are held in log-gain units, which is what makes the
forced-choice UI well behaved — a step of a given size is roughly the same
perceptual nudge wherever you are on the axis.

Sign convention, both chosen so that "turn it up" means "apply more of the
fix a green-cast panel needs":

    tint > 0  ->  less green  (pushes magenta)
    temp > 0  ->  less blue   (pushes warm)

Gains are normalised so the strongest channel sits at 1.0. We can only ever
attenuate — there is no headroom above full output — so correcting a cast
always costs a little peak brightness, and normalising keeps that cost as
small as it can be.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# Per-axis weights in log-gain space, (R, G, B).
_TINT = (0.5, -1.0, 0.5)
_TEMP = (0.5, 0.0, -0.5)

# Both axes are clamped to this, in log-gain units. It works out to about 18%
# on the worst-affected channel — several times any believable panel error,
# and well short of the point where this stops being calibration and starts
# being a color effect.
#
# There is a hard floor underneath it too: Hyprland rejects a whole ICC if the
# red ramp's top entry falls below 30000 of 65535 (helpers/cm/ICC.cpp), which
# is a red gain of 0.458. At the limit below the worst case is 0.787, so a
# correction that reaches the end of both axes still lands nowhere near it.
LIMIT = 0.12
GAMMA_RANGE = (0.5, 2.0)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass(frozen=True)
class Correction:
    tint: float = 0.0
    temp: float = 0.0
    gamma: float = 1.0

    def __post_init__(self) -> None:
        # Enforced here rather than at the call sites so that every route in —
        # nudging, dataclasses.replace, loading a saved file — lands in range.
        object.__setattr__(self, "tint", _clamp(self.tint, -LIMIT, LIMIT))
        object.__setattr__(self, "temp", _clamp(self.temp, -LIMIT, LIMIT))
        object.__setattr__(self, "gamma", _clamp(self.gamma, *GAMMA_RANGE))

    def nudged(self, *, tint: float = 0.0, temp: float = 0.0, gamma: float = 0.0) -> "Correction":
        return Correction(
            tint=self.tint + tint,
            temp=self.temp + temp,
            gamma=self.gamma + gamma,
        )

    def at_limit(self, axis: str) -> bool:
        return abs(getattr(self, axis)) >= LIMIT - 1e-9

    @property
    def gains(self) -> tuple[float, float, float]:
        logs = [self.tint * t + self.temp * w for t, w in zip(_TINT, _TEMP)]
        ceiling = max(logs)
        return tuple(math.exp(v - ceiling) for v in logs)

    def ramps(self, entries: int = 256) -> tuple[list[int], list[int], list[int]]:
        out: list[list[int]] = []
        exponent = 1.0 / self.gamma
        for gain in self.gains:
            ramp = []
            for i in range(entries):
                v = (i / (entries - 1)) ** exponent * gain
                ramp.append(max(0, min(65535, round(v * 65535))))
            out.append(ramp)
        return (out[0], out[1], out[2])

    def describe(self) -> str:
        r, g, b = self.gains
        return f"R {r * 100:5.1f}%  G {g * 100:5.1f}%  B {b * 100:5.1f}%  gamma {self.gamma:.2f}"

    def as_dict(self) -> dict:
        return {"tint": self.tint, "temp": self.temp, "gamma": self.gamma}

    @classmethod
    def from_dict(cls, data: dict) -> "Correction":
        return cls(
            tint=float(data.get("tint", 0.0)),
            temp=float(data.get("temp", 0.0)),
            gamma=float(data.get("gamma", 1.0)),
        )
