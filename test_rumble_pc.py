#!/usr/bin/env python3
"""
test_rumble_pc.py - Safe stock-firmware (1.1.6) PC-mode USB HID rumble test
for the Turtle Beach VelocityOne Flightstick (VID 0x10F5 / PID 0x7055).

Uses undocumented USB HID Output Report ID 3, command 0x21 (verified at 0x08017484):
  [0x03, 0x21, 0x01, level, 0x00...]  -> Motor 1 (base, CM32M101A TIM5 CH3 PWM, 0..250)
  [0x03, 0x21, 0x02, level, 0x00...]  -> Motor 2 (grip, UART5 0xC1 -> CH58x CH_PWM7, 0..255)

Both motors support full 0..250/255 range on stock 1.1.6 (hardware-verified at 200 and 254).
Note: ARM Thumb-2 smulbb multiplies signed 16-bit halfwords, so zero-extended 0..255 bytes
never overflow. Below ~120 (~48% duty), the ERM motors may sit below breakaway friction.

ZERO flash writes. Never sends command 0x07.
Uses tools/hidapi.dll directly via ctypes (no pip packages required).
"""

import argparse
import ctypes
import os
import sys
import time

VID = 0x10F5
PID = 0x7055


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


class CtypesHidApi:
    """Thin ctypes wrapper around tools/hidapi.dll."""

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
        self.lib.hid_write.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
        self.lib.hid_write.restype = ctypes.c_int
        self.lib.hid_close.argtypes = [ctypes.c_void_p]
        self.lib.hid_error.argtypes = [ctypes.c_void_p]
        self.lib.hid_error.restype = ctypes.c_wchar_p
        if self.lib.hid_init() != 0:
            raise RuntimeError("hid_init() failed")

    def enumerate(self, vid: int, pid: int):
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

    def open_path(self, path: bytes):
        handle = self.lib.hid_open_path(path)
        if not handle:
            err = self.lib.hid_error(None)
            raise OSError(f"hid_open_path failed: {err}")
        return _CtypesHidDevice(self.lib, handle)


class _CtypesHidDevice:
    def __init__(self, lib, handle):
        self.lib = lib
        self.handle = handle

    def write(self, data: bytes) -> int:
        res = self.lib.hid_write(self.handle, data, len(data))
        if res < 0:
            err = self.lib.hid_error(self.handle)
            raise OSError(f"hid_write returned {res}: {err}")
        return res

    def close(self):
        if self.handle:
            self.lib.hid_close(self.handle)
            self.handle = None


def load_hid_backend():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    dll_path = os.path.join(script_dir, "hidapi.dll")
    if os.path.exists(dll_path):
        api = CtypesHidApi(dll_path)
        ver = api.lib.hid_version_str().decode(errors="replace")
        print(f"Using {dll_path} (hidapi {ver})")
        return api

    # Fallback to installed Python hidapi package if tools/hidapi.dll is absent
    try:
        import hid
        return hid
    except ImportError:
        print(f"Error: neither {dll_path} nor Python 'hidapi' package was found.", file=sys.stderr)
        sys.exit(1)


def open_stick(backend):
    devs = backend.enumerate(VID, PID)
    if not devs:
        raise RuntimeError(
            "No VelocityOne Flightstick (VID 10F5 / PID 7055) HID device found.\n"
            "Check:\n"
            "  1. Stick is plugged in directly via USB-C.\n"
            "  2. Stick FMD menu -> Input Mode is set to PC (not Xbox)."
        )

    print("Found HID endpoints for 10F5:7055:")
    for idx, d in enumerate(devs):
        print(
            f"  [{idx}] if={d.get('interface_number')} "
            f"usage_page=0x{d.get('usage_page', 0):04x} "
            f"usage=0x{d.get('usage', 0):04x} "
            f"product={d.get('product_string')!r} "
            f"path={d['path']}"
        )

    # Prefer interface 0 (173-byte Joystick/Vendor report descriptor owning Report ID 3)
    ordered = sorted(
        devs,
        key=lambda d: (
            0 if d.get("interface_number") == 0 else 1,
            0 if d.get("usage_page") in (0x0001, 0xFF00) else 1,
        ),
    )

    last_err = None
    for d in ordered:
        dev = None
        try:
            if isinstance(backend, CtypesHidApi):
                dev = backend.open_path(d["path"])
            else:
                dev = backend.device()
                dev.open_path(d["path"])
            # Probe with safe motor-off packet (Motor 1 = 0)
            probe = bytes([0x03, 0x21, 0x01, 0x00] + [0x00] * 37)
            res = dev.write(probe)
            if res > 0:
                print(
                    f"\nOpened interface {d.get('interface_number')} "
                    f"(usage_page=0x{d.get('usage_page', 0):04x}) — probe write returned {res} bytes."
                )
                return dev
            dev.close()
        except Exception as exc:
            last_err = exc
            if dev is not None:
                try:
                    dev.close()
                except Exception:
                    pass

    raise RuntimeError(
        f"Could not write Report ID 3 to any 10F5:7055 HID interface (last error: {last_err}).\n"
        "Try closing Turtle Beach Control Center / Steam Input, or running PowerShell as Administrator."
    )


def send_motor(dev, motor_id: int, intensity: int):
    """Send 41-byte HID Output Report ID 3 command 0x21."""
    if motor_id not in (1, 2):
        raise ValueError("motor_id must be 1 (base) or 2 (grip)")
    pkt = bytearray(41)
    pkt[0] = 0x03          # Report ID 3
    pkt[1] = 0x21          # Motor command (NEVER 0x07!)
    pkt[2] = motor_id      # 1 = Base (TIM5 CH3), 2 = Grip (UART5 0xC1 -> CH58x CH_PWM7)
    pkt[3] = intensity & 0xFF
    written = dev.write(bytes(pkt))
    print(f"  -> motor={motor_id} level={intensity:3d}  (wrote {written} bytes)")
    return written


def stop_all(dev):
    try:
        send_motor(dev, 1, 0)
        send_motor(dev, 2, 0)
    except Exception:
        pass


def run_suite(dev):
    print("\n[Test 1] Motor 1 (Base) ramp: 150 -> 200 -> 250 -> 0")
    for val in (150, 200, 250):
        send_motor(dev, 1, val)
        time.sleep(0.8)
    send_motor(dev, 1, 0)
    time.sleep(0.5)

    print("\n[Test 2] Motor 2 (Grip) ramp: 150 -> 200 -> 250 -> 0")
    for val in (150, 200, 250):
        send_motor(dev, 2, val)
        time.sleep(0.8)
    send_motor(dev, 2, 0)
    time.sleep(0.5)

    print("\n[Test 3] Both motors simultaneously at 200 for 1.5s")
    send_motor(dev, 1, 200)
    send_motor(dev, 2, 200)
    time.sleep(1.5)
    send_motor(dev, 1, 0)
    send_motor(dev, 2, 0)
    time.sleep(0.5)

    print("\n[Test 4] Auto-off watchdog timing (Motor 1 at 200, sent once)")
    t0 = time.monotonic()
    send_motor(dev, 1, 200)
    input("  Press Enter as soon as vibration stops on its own (or after ~10s)... ")
    print(f"  Elapsed: {time.monotonic() - t0:.2f}s")
    send_motor(dev, 1, 0)


def main():
    p = argparse.ArgumentParser(
        description="Safe PC-mode USB HID Report ID 3 rumble test for VelocityOne Flightstick"
    )
    p.add_argument("--motor", type=int, choices=[1, 2], help="Test a single motor (1=base, 2=grip)")
    p.add_argument(
        "--level",
        type=int,
        default=200,
        help="Intensity 0..254 (default 200; Motor 1 TIM5 ARR=250, Motor 2 CH58x PWM7=0..255)",
    )
    p.add_argument("--duration", type=float, default=1.0, help="Seconds for single-motor test (default 1.0)")
    args = p.parse_args()

    backend = load_hid_backend()
    dev = open_stick(backend)
    try:
        if args.motor is not None:
            print(f"\nRunning motor {args.motor} at level {args.level} for {args.duration}s...")
            send_motor(dev, args.motor, args.level)
            time.sleep(args.duration)
            send_motor(dev, args.motor, 0)
        else:
            run_suite(dev)
    except KeyboardInterrupt:
        print("\nInterrupted — stopping motors.")
    finally:
        stop_all(dev)
        dev.close()
        print("\nDone (both motors set to 0).")


if __name__ == "__main__":
    main()
