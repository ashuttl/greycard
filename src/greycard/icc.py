"""Minimal ICC v2 display-profile writer.

We only need one very specific profile: one that claims the display is sRGB
(so the compositor's sRGB -> display 3D LUT comes out as an identity) and
carries our by-eye correction in the `vcgt` tag, which Hyprland pushes down
to the KMS gamma LUT.

Everything here is stdlib. The ICC spec calls this a matrix/TRC display
profile; it is about the simplest legal thing that a CMS will accept.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

# sRGB colorants, already chromatically adapted to the D50 PCS the way every
# stock sRGB profile stores them. Paired with the Bradford `chad` below, this
# round-trips back to a D65 sRGB display.
SRGB_COLORANTS = {
    "rXYZ": (0.436066, 0.222488, 0.013916),
    "gXYZ": (0.385147, 0.716873, 0.097076),
    "bXYZ": (0.143066, 0.060608, 0.714096),
}
D50 = (0.964203, 1.000000, 0.824905)
BRADFORD_D65_TO_D50 = (
    1.047882, 0.022919, -0.050201,
    0.029587, 0.990479, -0.017059,
    -0.009232, 0.015076, 0.751678,
)

TRC_ENTRIES = 1024
VCGT_ENTRIES = 256


def _s15f16(x: float) -> bytes:
    return struct.pack(">i", int(round(x * 65536.0)))


def _pad4(data: bytes) -> bytes:
    return data + b"\0" * (-len(data) % 4)


def _xyz_tag(xyz: tuple[float, float, float]) -> bytes:
    return b"XYZ " + b"\0" * 4 + b"".join(_s15f16(v) for v in xyz)


def _curve_tag(table: list[int]) -> bytes:
    return (
        b"curv"
        + b"\0" * 4
        + struct.pack(">I", len(table))
        + struct.pack(f">{len(table)}H", *table)
    )


def _text_tag(text: str) -> bytes:
    return b"text" + b"\0" * 4 + text.encode("ascii", "replace") + b"\0"


def _desc_tag(text: str) -> bytes:
    """textDescriptionType — the v2 spec's peculiar three-encodings-in-one tag."""
    ascii_bytes = text.encode("ascii", "replace") + b"\0"
    return (
        b"desc"
        + b"\0" * 4
        + struct.pack(">I", len(ascii_bytes))
        + ascii_bytes
        + struct.pack(">I", 0)          # unicode language code
        + struct.pack(">I", 0)          # unicode count
        + struct.pack(">H", 0)          # scriptcode code
        + struct.pack(">B", 0)          # scriptcode count
        + b"\0" * 67                    # scriptcode description
    )


def _chad_tag(matrix: tuple[float, ...]) -> bytes:
    return b"sf32" + b"\0" * 4 + b"".join(_s15f16(v) for v in matrix)


def _vcgt_tag(ramps: tuple[list[int], list[int], list[int]]) -> bytes:
    """Apple's videoCardGammaTable tag, table flavour.

    Layout is 'vcgt', 4 reserved bytes, uint32 tag type (0 = table), then
    uint16 channels / entry count / entry size, then the samples. That puts
    the first sample at offset 18 — the odd-looking offset Hyprland's parser
    goes looking for.
    """
    # Hyprland treats a red ramp topping out below this as a corrupt table and
    # throws the whole profile away (helpers/cm/ICC.cpp, "invalid table
    # values"). Correction.LIMIT keeps us far clear of it; fail loudly here
    # rather than emit a profile the compositor will silently refuse.
    if ramps[0][-1] < 30000:
        raise ValueError(
            f"red ramp tops out at {ramps[0][-1]}, below the 30000 a compositor will accept"
        )

    count = len(ramps[0])
    body = struct.pack(">IHHH", 0, 3, count, 2)
    for ramp in ramps:
        body += struct.pack(f">{count}H", *ramp)
    return b"vcgt" + b"\0" * 4 + body


def _srgb_trc() -> list[int]:
    """The sRGB electro-optical transfer function, sampled for a `curv` tag."""
    table = []
    for i in range(TRC_ENTRIES):
        v = i / (TRC_ENTRIES - 1)
        linear = v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
        table.append(max(0, min(65535, round(linear * 65535))))
    return table


@dataclass
class Profile:
    """An sRGB-shaped display profile carrying a per-channel correction."""

    ramps: tuple[list[int], list[int], list[int]]
    description: str = "greycard calibration"
    copyright: str = "Public domain"

    def to_bytes(self) -> bytes:
        trc = _curve_tag(_srgb_trc())
        tags: list[tuple[bytes, bytes]] = [
            (b"desc", _desc_tag(self.description)),
            (b"wtpt", _xyz_tag(D50)),
            (b"rXYZ", _xyz_tag(SRGB_COLORANTS["rXYZ"])),
            (b"gXYZ", _xyz_tag(SRGB_COLORANTS["gXYZ"])),
            (b"bXYZ", _xyz_tag(SRGB_COLORANTS["bXYZ"])),
            (b"rTRC", trc),
            (b"gTRC", trc),
            (b"bTRC", trc),
            (b"chad", _chad_tag(BRADFORD_D65_TO_D50)),
            (b"vcgt", _vcgt_tag(self.ramps)),
            (b"cprt", _text_tag(self.copyright)),
        ]

        # The three TRC tags are byte-identical, so point them all at one copy.
        table_size = 4 + 12 * len(tags)
        offset = 128 + table_size
        blobs: list[bytes] = []
        placed: dict[bytes, tuple[int, int]] = {}
        entries: list[bytes] = []
        for sig, data in tags:
            key = data
            if key not in placed:
                placed[key] = (offset, len(data))
                padded = _pad4(data)
                blobs.append(padded)
                offset += len(padded)
            start, size = placed[key]
            entries.append(sig + struct.pack(">II", start, size))

        body = struct.pack(">I", len(tags)) + b"".join(entries) + b"".join(blobs)
        total = 128 + len(body)

        header = bytearray(128)
        struct.pack_into(">I", header, 0, total)
        header[4:8] = b"none"                       # preferred CMM
        struct.pack_into(">I", header, 8, 0x02400000)  # v2.4.0
        header[12:16] = b"mntr"
        header[16:20] = b"RGB "
        header[20:24] = b"XYZ "
        struct.pack_into(">HHHHHH", header, 24, 2026, 1, 1, 0, 0, 0)
        header[36:40] = b"acsp"
        header[40:44] = b"*nix"
        header[64:68] = struct.pack(">I", 0)        # perceptual
        header[68:80] = b"".join(_s15f16(v) for v in D50)
        header[80:84] = b"grey"                     # profile creator

        return bytes(header) + body

    def write(self, path) -> None:
        with open(path, "wb") as fh:
            fh.write(self.to_bytes())
