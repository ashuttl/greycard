"""A minimal Wayland client speaking zwlr_gamma_control_unstable_v1.

Why this exists: handing Hyprland a new ICC does not move the gamma ramps.
Changing only a monitor rule's `icc` field compares as a soft mismatch, and
`CMonitor::updateVCGTRamps()` is called from exactly one place — the *hard*
`applyMonitorRule()` path. So a live preview built on monitor rules parses
the profile, reports its errors, and changes nothing on screen.

wlr-gamma-control is the protocol actually meant for this. It hands the
compositor a table of ramps directly, takes effect on the next frame, and
writes the same KMS LUT the VCGT path writes, so the two cannot double up.

The catch, and it is inherent to the protocol: the compositor drops the ramps
when the client disconnects. That makes this exactly right for a live preview
and useless for persistence, which is what the ICC is for.

Implemented against the raw wire format to keep the tool dependency-free.
Messages are: uint32 object id, uint32 (size << 16 | opcode), then arguments.
"""

from __future__ import annotations

import array
import os
import socket
import struct

WL_DISPLAY = 1
WL_DISPLAY_SYNC = 0
WL_DISPLAY_GET_REGISTRY = 1
WL_DISPLAY_ERROR = 0

WL_REGISTRY_BIND = 0
WL_REGISTRY_GLOBAL = 0

WL_CALLBACK_DONE = 0

WL_OUTPUT_NAME = 4

GAMMA_MANAGER_GET_GAMMA_CONTROL = 0
GAMMA_CONTROL_SET_GAMMA = 0
GAMMA_CONTROL_DESTROY = 1
GAMMA_CONTROL_GAMMA_SIZE = 0
GAMMA_CONTROL_FAILED = 1


class GammaError(RuntimeError):
    pass


def _pad4(n: int) -> int:
    return (n + 3) & ~3


class _Connection:
    def __init__(self) -> None:
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        display = os.environ.get("WAYLAND_DISPLAY", "wayland-0")
        if not runtime:
            raise GammaError("XDG_RUNTIME_DIR is not set")
        path = display if display.startswith("/") else os.path.join(runtime, display)

        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.connect(path)
        self._buf = b""
        self._next_id = 2

    def close(self) -> None:
        self._sock.close()

    def new_id(self) -> int:
        ident = self._next_id
        self._next_id += 1
        return ident

    # -- sending --------------------------------------------------------

    def send(self, obj: int, opcode: int, payload: bytes = b"", fd: int | None = None) -> None:
        header = struct.pack("<II", obj, ((8 + len(payload)) << 16) | opcode)
        message = header + payload
        if fd is None:
            self._sock.sendall(message)
        else:
            self._sock.sendmsg(
                [message],
                [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))],
            )

    @staticmethod
    def string(text: str) -> bytes:
        raw = text.encode() + b"\0"
        return struct.pack("<I", len(raw)) + raw + b"\0" * (_pad4(len(raw)) - len(raw))

    # -- receiving ------------------------------------------------------

    def _fill(self) -> None:
        chunk = self._sock.recv(4096)
        if not chunk:
            raise GammaError("compositor closed the connection")
        self._buf += chunk

    def read_message(self) -> tuple[int, int, bytes]:
        while len(self._buf) < 8:
            self._fill()
        obj, second = struct.unpack("<II", self._buf[:8])
        size, opcode = second >> 16, second & 0xFFFF
        while len(self._buf) < size:
            self._fill()
        body = self._buf[8:size]
        self._buf = self._buf[size:]

        if obj == WL_DISPLAY and opcode == WL_DISPLAY_ERROR:
            _, code = struct.unpack("<II", body[:8])
            length = struct.unpack("<I", body[8:12])[0]
            text = body[12 : 12 + length - 1].decode(errors="replace")
            raise GammaError(f"protocol error {code}: {text}")

        return obj, opcode, body

    def roundtrip(self) -> int:
        """Send wl_display.sync and return the callback id that ends it."""
        callback = self.new_id()
        self.send(WL_DISPLAY, WL_DISPLAY_SYNC, struct.pack("<I", callback))
        return callback


class GammaControl:
    """Holds the ramps for one output. They persist only while this is open."""

    def __init__(self, output_name: str) -> None:
        self._conn = _Connection()
        self._output_name = output_name
        self.size = 0
        self._control = 0
        self._setup()

    # -- lifecycle ------------------------------------------------------

    def _setup(self) -> None:
        conn = self._conn
        registry = conn.new_id()
        conn.send(WL_DISPLAY, WL_DISPLAY_GET_REGISTRY, struct.pack("<I", registry))
        done = conn.roundtrip()

        outputs: dict[int, int] = {}   # global name -> bound id
        manager = 0
        pending: list[tuple[int, int]] = []

        while True:
            obj, opcode, body = conn.read_message()
            if obj == done and opcode == WL_CALLBACK_DONE:
                break
            if obj != registry or opcode != WL_REGISTRY_GLOBAL:
                continue

            name = struct.unpack("<I", body[:4])[0]
            length = struct.unpack("<I", body[4:8])[0]
            interface = body[8 : 8 + length - 1].decode()
            version = struct.unpack("<I", body[8 + _pad4(length) : 12 + _pad4(length)])[0]

            if interface == "wl_output":
                # Version 4 is where wl_output gained the `name` event, which
                # is the only reliable way to tell which output is which.
                bind_version = min(version, 4)
                ident = conn.new_id()
                conn.send(
                    registry,
                    WL_REGISTRY_BIND,
                    struct.pack("<I", name)
                    + _Connection.string(interface)
                    + struct.pack("<II", bind_version, ident),
                )
                outputs[ident] = name
                pending.append((ident, name))
            elif interface == "zwlr_gamma_control_manager_v1":
                manager = conn.new_id()
                conn.send(
                    registry,
                    WL_REGISTRY_BIND,
                    struct.pack("<I", name)
                    + _Connection.string(interface)
                    + struct.pack("<II", min(version, 1), manager),
                )

        if not manager:
            raise GammaError("compositor does not offer zwlr_gamma_control_manager_v1")
        if not outputs:
            raise GammaError("no wl_output found")

        # Collect each output's name so we can pick the one asked for.
        done = conn.roundtrip()
        names: dict[int, str] = {}
        while True:
            obj, opcode, body = conn.read_message()
            if obj == done and opcode == WL_CALLBACK_DONE:
                break
            if obj in outputs and opcode == WL_OUTPUT_NAME:
                length = struct.unpack("<I", body[:4])[0]
                names[obj] = body[4 : 4 + length - 1].decode()

        target = next((oid for oid, nm in names.items() if nm == self._output_name), 0)
        if not target:
            target = next(iter(outputs))

        self._control = conn.new_id()
        conn.send(
            manager,
            GAMMA_MANAGER_GET_GAMMA_CONTROL,
            struct.pack("<II", self._control, target),
        )

        done = conn.roundtrip()
        while True:
            obj, opcode, body = conn.read_message()
            if obj == self._control and opcode == GAMMA_CONTROL_GAMMA_SIZE:
                self.size = struct.unpack("<I", body[:4])[0]
            elif obj == self._control and opcode == GAMMA_CONTROL_FAILED:
                # The compositor does not say which of its reasons applied:
                # no monitor, a controller already registered for it, or the
                # output reporting no gamma table at all.
                raise GammaError(
                    "compositor refused gamma control for this output. Another "
                    "client may hold it (gammastep, wl-gammarelay, hyprsunset), "
                    "or a stale controller may be registered — which on Hyprland "
                    "only a compositor restart clears"
                )
            elif obj == done and opcode == WL_CALLBACK_DONE:
                break

        if self.size == 0:
            raise GammaError("compositor reported a zero-length gamma ramp")

    def close(self) -> None:
        """Release the control explicitly, and wait for the compositor to say so.

        Do not rely on process exit for this. Hyprland allows one gamma
        controller per monitor, and a controller that loses that race is
        rejected in the constructor *before* its destroy handlers are
        installed — so it stays registered for the life of the compositor and
        poisons every later attempt. Destroying politely, and confirming the
        round trip, keeps us from ever queuing up behind ourselves.
        """
        try:
            self._conn.send(self._control, GAMMA_CONTROL_DESTROY)
            done = self._conn.roundtrip()
            while True:
                obj, opcode, _ = self._conn.read_message()
                if obj == done and opcode == WL_CALLBACK_DONE:
                    break
        except (GammaError, OSError):
            pass
        finally:
            self._conn.close()

    def __enter__(self) -> "GammaControl":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- the actual point -----------------------------------------------

    def set(self, ramps: tuple[list[int], list[int], list[int]], *, verify: bool = False) -> None:
        """Push ramps, resampled to whatever table size the hardware wants.

        The protocol wants the three channels one after another, not
        interleaved; Hyprland re-interleaves them itself.

        `verify` costs a round trip but catches the compositor answering
        `failed` — which it does, silently, whenever an ICC profile already
        owns the monitor's gamma ramps.
        """
        table = bytearray()
        for ramp in ramps:
            table += struct.pack(f"<{self.size}H", *_resample(ramp, self.size))

        fd = os.memfd_create("greycard-gamma", 0)
        try:
            os.write(fd, bytes(table))
            os.lseek(fd, 0, os.SEEK_SET)
            self._conn.send(self._control, GAMMA_CONTROL_SET_GAMMA, b"", fd=fd)
        finally:
            os.close(fd)

        if verify:
            self._drain(blocking=True)

    def _drain(self, *, blocking: bool) -> None:
        done = self._conn.roundtrip() if blocking else 0
        while True:
            obj, opcode, _ = self._conn.read_message()
            if obj == self._control and opcode == GAMMA_CONTROL_FAILED:
                raise GammaError(
                    "compositor refused the gamma ramps — an ICC profile still owns "
                    "this monitor's gamma (Hyprland locks out gamma control while a "
                    "VCGT is loaded)"
                )
            if obj == done and opcode == WL_CALLBACK_DONE:
                return


def _resample(ramp: list[int], size: int) -> list[int]:
    if len(ramp) == size:
        return ramp
    last = len(ramp) - 1
    out = []
    for i in range(size):
        pos = i / (size - 1) * last
        low = int(pos)
        high = min(low + 1, last)
        frac = pos - low
        out.append(round(ramp[low] * (1 - frac) + ramp[high] * frac))
    return out
