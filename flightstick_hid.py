#!/usr/bin/env python3
"""
flightstick_hid.py - Stock-firmware PC-mode USB HID driver & modular rumble engine
for the Turtle Beach VelocityOne Flightstick (VID 0x10F5 / PID 0x7055, stock 1.1.6).

Hardware-verified stock protocol (ZERO flashing, ZERO custom firmware required):
  - Interface 0 (MI_00, usage_page=0x0001, usage=0x0004)
  - Input Report ID 1 (51 bytes):
      [0]      = 0x01 (Report ID)
      [1..16]  = 8 x uint16 LE axes: X, Y, Z, Rx, Ry, Rz, Slider, Dial (0..65535)
      [17]     = Hat switch (1..8, 0/other = center)
      [18..20] = 24-bit little-endian button bitmask (Buttons 1..24)
      [21..50] = 30 vendor bytes
  - Output Report ID 3 (41 bytes):
      [0x03, 0x21, 0x01, level, 0...] -> Motor 1 (Base, CM32M101A TIM5 CH3, 0..250)
      [0x03, 0x21, 0x02, level, 0...] -> Motor 2 (Grip, UART5 0xC1 -> CH58x CH_PWM7, 0..254)
      NEVER sends command 0x07 (OTA flash erase) or patched-firmware commands (0x23..0x26).

Stock 1.1.6 firmware motor handling built in:
  - ERM breakaway floor mapping (default 135..250 on M1, 135..254 on M2).
  - Motor 2 UART5 rate limit (~75 ms between level changes) + 0 -> 1 -> 0 nudge-stop
    so a dropped 0xC1 frame can never leave the grip motor stuck running.
  - Fast keep-alive (default 45 ms) for held levels to seamlessly recover from the
    stock 1.1.6 ~2.5 s accumulated-drive watchdog cut without delaying M2 level changes.
"""

import ctypes
import math
import os
import struct
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


def hide_console_window(keep_flag: str = "--console") -> None:
    """Hide the Windows console window for GUI tools unless `keep_flag` is in sys.argv."""
    if os.name != "nt" or keep_flag in sys.argv:
        return
    try:
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE
    except Exception:
        pass


VID = 0x10F5
PID = 0x7055

AXIS_NAMES = ("X", "Y", "Z", "Rx", "Ry", "Rz", "Slider", "Dial")


class _HidDeviceInfo(ctypes.Structure):
    pass


_HidDeviceInfo._fields_ = [
    ("path", ctypes.c_char_p),
    ("vendor_id", ctypes.c_ushort),
    ("product_id", ctypes.c_ushort),
    ("serial_number", ctypes.c_wchar_p),
    ("release_number", ctypes.c_ushort),
    ("manufacturer_string", ctypes.c_wchar_p),
    ("product_string", ctypes.c_wchar_p),
    ("usage_page", ctypes.c_ushort),
    ("usage", ctypes.c_ushort),
    ("interface_number", ctypes.c_int),
    ("next", ctypes.POINTER(_HidDeviceInfo)),
    ("bus_type", ctypes.c_int),
]


class _HidApi:
    """Thin ctypes wrapper around hidapi.dll (zero pip dependencies)."""

    def __init__(self, dll_path: str):
        self.lib = ctypes.CDLL(dll_path)
        self.lib.hid_init.restype = ctypes.c_int
        self.lib.hid_exit.restype = ctypes.c_int
        self.lib.hid_version_str.restype = ctypes.c_char_p
        self.lib.hid_enumerate.argtypes = [ctypes.c_ushort, ctypes.c_ushort]
        self.lib.hid_enumerate.restype = ctypes.POINTER(_HidDeviceInfo)
        self.lib.hid_free_enumeration.argtypes = [ctypes.POINTER(_HidDeviceInfo)]
        self.lib.hid_open_path.argtypes = [ctypes.c_char_p]
        self.lib.hid_open_path.restype = ctypes.c_void_p
        self.lib.hid_set_nonblocking.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.lib.hid_set_nonblocking.restype = ctypes.c_int
        self.lib.hid_read_timeout.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_int,
        ]
        self.lib.hid_read_timeout.restype = ctypes.c_int
        self.lib.hid_write.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
        self.lib.hid_write.restype = ctypes.c_int
        self.lib.hid_close.argtypes = [ctypes.c_void_p]
        self.lib.hid_error.argtypes = [ctypes.c_void_p]
        self.lib.hid_error.restype = ctypes.c_wchar_p
        if self.lib.hid_init() != 0:
            raise RuntimeError("hid_init() failed")

    def enumerate(self, vid: int, pid: int) -> List[dict]:
        head = self.lib.hid_enumerate(vid, pid)
        out = []
        cur = head
        while cur:
            info = cur.contents
            out.append(
                {
                    "path": info.path,
                    "vendor_id": info.vendor_id,
                    "product_id": info.product_id,
                    "product_string": info.product_string or "",
                    "usage_page": info.usage_page,
                    "usage": info.usage,
                    "interface_number": info.interface_number,
                }
            )
            cur = info.next
        if head:
            self.lib.hid_free_enumeration(head)
        return out


@dataclass
class StickState:
    """Decoded Input Report ID 1 from the VelocityOne Flightstick."""

    axes_raw: Dict[str, int] = field(
        default_factory=lambda: {name: 32768 for name in AXIS_NAMES}
    )
    hat: int = 0
    buttons_mask: int = 0
    timestamp: float = 0.0

    def axis_signed(self, name: str) -> float:
        """Axis value mapped to -1.0 .. +1.0."""
        return (self.axes_raw.get(name, 32768) - 32767.5) / 32767.5

    def axis_unit(self, name: str) -> float:
        """Axis value mapped to 0.0 .. 1.0."""
        return self.axes_raw.get(name, 0) / 65535.0

    def button(self, btn_num: int) -> bool:
        """Return True if 1-based button (1..24) is pressed."""
        if 1 <= btn_num <= 24:
            return bool(self.buttons_mask & (1 << (btn_num - 1)))
        return False

    def pressed_buttons(self) -> List[int]:
        return [i for i in range(1, 25) if self.button(i)]


class FlightStickHID:
    """Thread-safe stock-firmware HID reader/writer for VelocityOne Flightstick (PC mode)."""

    def __init__(self, dll_path: Optional[str] = None):
        if dll_path is None:
            dll_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hidapi.dll")
        if not os.path.exists(dll_path):
            raise FileNotFoundError(f"hidapi.dll not found at {dll_path}")
        self._api = _HidApi(dll_path)
        self._handle = None
        self._io_lock = threading.Lock()
        self.connected = False
        self.interface_info = ""

    def connect(self) -> str:
        self.close()
        devs = self._api.enumerate(VID, PID)
        if not devs:
            raise RuntimeError("No VelocityOne Flightstick (10F5:7055) found. Check PC mode.")

        ordered = sorted(
            devs,
            key=lambda d: (
                0 if d.get("interface_number") == 0 else 1,
                0 if d.get("usage_page") == 0x0001 and d.get("usage") == 0x0004 else 1,
            ),
        )

        last_err = None
        for d in ordered:
            handle = self._api.lib.hid_open_path(d["path"])
            if not handle:
                last_err = self._api.lib.hid_error(None)
                continue
            # Safe stock probe: Motor 1 = 0 (never writes flash, never sends 0x07)
            probe = bytes([0x03, 0x21, 0x01, 0x00] + [0x00] * 37)
            res = self._api.lib.hid_write(handle, probe, len(probe))
            if res > 0:
                self._api.lib.hid_set_nonblocking(handle, 1)
                self._handle = handle
                self.connected = True
                self.interface_info = (
                    f"IF {d['interface_number']} "
                    f"(UP=0x{d['usage_page']:04x} U=0x{d['usage']:04x})"
                )
                return self.interface_info
            last_err = self._api.lib.hid_error(handle)
            self._api.lib.hid_close(handle)

        raise RuntimeError(f"Could not open 10F5:7055 Interface 0 for Report 3: {last_err}")

    def read_latest_state(self) -> Optional[StickState]:
        """Drain queued input reports and return the newest StickState (or None)."""
        if not self.connected or not self._handle:
            return None
        buf = ctypes.create_string_buffer(64)
        latest = None
        with self._io_lock:
            for _ in range(16):
                n = self._api.lib.hid_read_timeout(self._handle, buf, 64, 0)
                if n <= 0:
                    break
                raw = buf.raw[:n]
                if len(raw) >= 21 and raw[0] == 0x01:
                    latest = raw
        if latest is None:
            return None

        vals = struct.unpack_from("<8H", latest, 1)
        axes_raw = {name: val for name, val in zip(AXIS_NAMES, vals)}
        hat = latest[17]
        buttons_mask = latest[18] | (latest[19] << 8) | (latest[20] << 16)
        return StickState(
            axes_raw=axes_raw,
            hat=hat,
            buttons_mask=buttons_mask,
            timestamp=time.monotonic(),
        )

    def send_motor(self, motor_id: int, pwm: int) -> bool:
        """Send 41-byte Report ID 3 command 0x21 for motor 1 (base) or 2 (grip)."""
        if not self.connected or not self._handle:
            return False
        if motor_id not in (1, 2):
            raise ValueError("motor_id must be 1 or 2")
        hi = 250 if motor_id == 1 else 254
        pkt = bytearray(41)
        pkt[0] = 0x03
        pkt[1] = 0x21  # Stock motor command ONLY (NEVER 0x07!)
        pkt[2] = motor_id
        pkt[3] = max(0, min(hi, int(pwm)))
        with self._io_lock:
            res = self._api.lib.hid_write(self._handle, bytes(pkt), len(pkt))
        if res <= 0:
            # Handle likely invalidated (unplug / sleep); mark disconnected cleanly
            self.connected = False
            return False
        return True

    def stop_all(self) -> None:
        if self._handle:
            try:
                was = self.connected
                self.connected = True
                self.send_motor(1, 0)
                self.send_motor(2, 0)
                self.connected = was
            except Exception:
                pass

    def close(self) -> None:
        if self._handle:
            self.stop_all()
            with self._io_lock:
                self._api.lib.hid_close(self._handle)
                self._handle = None
        self.connected = False
        self.interface_info = ""


# ---------------------------------------------------------------------------
# Basic Motor Haptic Profiles (normalized 0.0..1.0 for Motor 1 Base, Motor 2 Grip)
# ---------------------------------------------------------------------------

MOTOR_PROFILE_NAMES = (
    "None",
    "Engine Spool",
    "Autocannon",
    "Heavy Cannon",
    "Energy Beam",
    "Shield Hit",
    "Quantum Charge",
    "Tactile Detent",
    "Dual Max",
)

MOTOR_PROFILE_DESCRIPTIONS = {
    "None": "No motor output",
    "Engine Spool": "Smooth engine ramp on Base (M1) + harmonic hum on Grip (M2)",
    "Autocannon": "Rapid ~9 Hz ballistic pulse on Grip (M2) + recoil kick on Base (M1)",
    "Heavy Cannon": "Hard initial dual-motor blast with trailing decay",
    "Energy Beam": "Steady high-frequency laser hum on Grip (M2) with subtle shimmer",
    "Shield Hit": "Sharp double-impact burst on Base (M1) + Grip (M2)",
    "Quantum Charge": "Rising warp/quantum intensity + accelerating pulse on both motors",
    "Tactile Detent": "Crisp 140 ms click tap on Grip (M2) on press",
    "Dual Max": "100% continuous power on both motors while held",
}


def eval_motor_profile(name: str, held_s: float) -> Tuple[float, float]:
    """Evaluate a basic motor profile at `held_s` seconds since press. Returns (m1, m2) in 0..1."""
    if held_s < 0.0 or name == "None":
        return 0.0, 0.0
    if name == "Engine Spool":
        spool = min(1.0, 0.35 + 0.65 * (held_s / 0.6))
        throb = 0.08 * math.sin(held_s * 18.0)
        m1 = max(0.0, min(1.0, spool + throb))
        m2 = max(0.0, min(1.0, 0.30 * spool + 0.12 * math.sin(held_s * 34.0)))
        return m1, m2
    if name == "Autocannon":
        phase = (held_s * 9.0) % 1.0
        on = 1.0 if phase < 0.45 else 0.0
        return 0.65 * on, 0.95 * on
    if name == "Heavy Cannon":
        if held_s > 0.70:
            return 0.0, 0.0
        env = math.exp(-held_s * 4.5)
        return min(1.0, 1.0 * env), min(1.0, 0.9 * env)
    if name == "Energy Beam":
        shimmer = 0.12 * math.sin(held_s * 40.0)
        return 0.18, max(0.0, min(1.0, 0.78 + shimmer))
    if name == "Shield Hit":
        if 0.0 <= held_s <= 0.14:
            return 1.0, 0.95
        if 0.22 <= held_s <= 0.38:
            return 0.75, 0.85
        return 0.0, 0.0
    if name == "Quantum Charge":
        ramp = min(1.0, held_s / 2.5)
        freq = 4.0 + 16.0 * ramp
        pulse = 0.5 + 0.5 * math.sin(held_s * freq * math.pi)
        val = (0.25 + 0.75 * ramp) * (0.55 + 0.45 * pulse)
        return min(1.0, val), min(1.0, val * 0.95)
    if name == "Tactile Detent":
        if held_s <= 0.14:
            return 0.0, 0.85
        return 0.0, 0.0
    if name == "Dual Max":
        return 1.0, 1.0
    return 0.0, 0.0


@dataclass
class RumbleTuning:
    """Fine-tunable ERM motor calibration and stock-firmware timing properties."""

    master_gain: float = 1.0
    m1_gain: float = 1.0
    m2_gain: float = 1.0
    m1_min_pwm: int = 135          # Breakaway threshold for Base ERM (0..250)
    m1_max_pwm: int = 250          # CM32M101A TIM5 ARR = 250
    m2_min_pwm: int = 135          # Breakaway threshold for Grip ERM (0..254)
    m2_max_pwm: int = 254          # CH58x CH_PWM7 = 0..255
    gamma: float = 1.0             # Response curve exponent (1.0 = linear)
    m2_rate_limit_s: float = 0.075 # Match CM32M101A ~80 ms UART5 poll cadence
    watchdog_keepalive_s: float = 0.045  # Fast re-send hides stock 1.1.6 ~2.5 s watchdog cut

    def map_pwm(self, motor_id: int, level_0_1: float) -> int:
        level = max(0.0, min(1.0, level_0_1)) * self.master_gain
        level *= self.m1_gain if motor_id == 1 else self.m2_gain
        if level <= 0.01:
            return 0
        level = min(1.0, level) ** max(0.2, self.gamma)
        lo = self.m1_min_pwm if motor_id == 1 else self.m2_min_pwm
        hi = self.m1_max_pwm if motor_id == 1 else self.m2_max_pwm
        hi = max(lo, hi)
        return int(round(lo + level * (hi - lo)))


class RumbleSource:
    """Base class for pluggable rumble sources."""

    name: str = "base"

    def evaluate(self, stick: StickState, now: float) -> Tuple[float, float]:
        return 0.0, 0.0


class RumbleRouter:
    """
    Combines RumbleSources (or direct levels), applies ERM breakaway calibration,
    rate-limits Motor 2 level changes, runs the 0 -> 1 -> 0 grip stop nudge,
    and maintains fast keep-alive to seamlessly recover from stock 1.1.6's 2.5 s watchdog.
    """

    def __init__(self, hid: FlightStickHID, tuning: Optional[RumbleTuning] = None):
        self.hid = hid
        self.tuning = tuning or RumbleTuning()
        self.sources: List[RumbleSource] = []
        self.last_m1_pwm = 0
        self.last_m2_pwm = 0
        self.last_m1_norm = 0.0
        self.last_m2_norm = 0.0
        self._last_m1_tx = 0.0
        self._last_m2_change_tx = 0.0
        self._last_m2_ka_tx = 0.0
        self._m1_zero_confirm = False
        self._m2_stop_stage = 0  # 0=idle, 1=send 1 to force CM32M101A UART5 resend, 2=send final 0

    def add_source(self, source: RumbleSource) -> None:
        self.sources.append(source)

    def apply_levels(
        self, m1_norm: float, m2_norm: float, now: Optional[float] = None
    ) -> Tuple[int, int]:
        """Drive motors directly from normalized 0.0..1.0 levels through stock-safe routing."""
        if now is None:
            now = time.monotonic()

        self.last_m1_norm = max(0.0, min(1.0, float(m1_norm)))
        self.last_m2_norm = max(0.0, min(1.0, float(m2_norm)))

        m1_pwm = self.tuning.map_pwm(1, self.last_m1_norm)
        m2_pwm = self.tuning.map_pwm(2, self.last_m2_norm)

        if self.hid.connected:
            # Motor 1 (TIM5 instant): send on change, 100 ms zero-confirm, or fast stock keep-alive
            m1_changed = m1_pwm != self.last_m1_pwm
            m1_keepalive = m1_pwm > 0 and (now - self._last_m1_tx) >= self.tuning.watchdog_keepalive_s
            m1_confirm = (
                m1_pwm == 0
                and self._m1_zero_confirm
                and (now - self._last_m1_tx) >= 0.10
            )
            if m1_changed or m1_keepalive or m1_confirm:
                if self.hid.send_motor(1, m1_pwm):
                    self._m1_zero_confirm = m1_pwm == 0 and m1_changed
                    self.last_m1_pwm = m1_pwm
                    self._last_m1_tx = now

            # Motor 2 (CH58x UART5 ~80 ms): rate-limit real level changes from _last_m2_change_tx
            # while allowing unchanged keep-alives every ~45 ms (no UART frame on stock unless
            # the watchdog zeroed the motor state, so keep-alives never delay a level change).
            m2_changed = m2_pwm != self.last_m2_pwm
            m2_due = (now - self._last_m2_change_tx) >= self.tuning.m2_rate_limit_s
            m2_keepalive = m2_pwm > 0 and (now - self._last_m2_ka_tx) >= self.tuning.watchdog_keepalive_s

            if m2_pwm > 0:
                self._m2_stop_stage = 0
                if m2_changed and m2_due:
                    if self.hid.send_motor(2, m2_pwm):
                        self.last_m2_pwm = m2_pwm
                        self._last_m2_change_tx = now
                        self._last_m2_ka_tx = now
                elif (not m2_changed) and m2_keepalive:
                    if self.hid.send_motor(2, m2_pwm):
                        self._last_m2_ka_tx = now
            else:
                if m2_changed:
                    if self.hid.send_motor(2, 0):
                        self.last_m2_pwm = 0
                        self._last_m2_change_tx = now
                        self._last_m2_ka_tx = now
                        self._m2_stop_stage = 1
                elif self._m2_stop_stage == 1 and (now - self._last_m2_change_tx) >= 0.14:
                    # 1/255 (<0.4%, silent) forces CM32M101A to transmit a fresh UART5 0xC1 frame
                    if self.hid.send_motor(2, 1):
                        self._last_m2_change_tx = now
                        self._last_m2_ka_tx = now
                        self._m2_stop_stage = 2
                elif self._m2_stop_stage == 2 and (now - self._last_m2_change_tx) >= 0.11:
                    if self.hid.send_motor(2, 0):
                        self._last_m2_change_tx = now
                        self._last_m2_ka_tx = now
                        self._m2_stop_stage = 0
        else:
            self.last_m1_pwm = m1_pwm
            self.last_m2_pwm = m2_pwm

        return m1_pwm, m2_pwm

    def update(self, stick: StickState, now: Optional[float] = None) -> Tuple[int, int]:
        if now is None:
            now = time.monotonic()

        m1_norm = 0.0
        m2_norm = 0.0
        for src in self.sources:
            s1, s2 = src.evaluate(stick, now)
            if s1 > m1_norm:
                m1_norm = s1
            if s2 > m2_norm:
                m2_norm = s2

        return self.apply_levels(m1_norm, m2_norm, now)

    def emergency_stop(self) -> None:
        self.last_m1_pwm = 0
        self.last_m2_pwm = 0
        self.last_m1_norm = 0.0
        self.last_m2_norm = 0.0
        self._m1_zero_confirm = False
        self._m2_stop_stage = 0
        self.hid.stop_all()
