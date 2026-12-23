#!/usr/bin/env python3
"""
sc_grpc_bridge.py - Star Citizen gRPC Telemetry -> VelocityOne Flightstick Dual-Motor Bridge
(Stock Firmware Edition — Direct USB HID, zero flashing, zero pip dependencies).

Connects to Star Citizen's local gRPC telemetry service:
  sc.game.telemetry.v1.GameTelemetryService on 127.0.0.1:2942 (plaintext HTTP/2 + protobuf)

Features:
  - Direct Stock-Firmware USB HID Motor Output (VID 0x10F5 / PID 0x7055, PC mode):
      Output Report ID 3 cmd 0x21 (Motor 1 Base 0..250 + Motor 2 Grip 0..254).
      Never sends 0x07 or custom-firmware LED/OLED/Profile commands.
  - Stock 1.1.6 watchdog keep-alive (~45 ms) + Motor 2 75 ms change rate limit +
    0 -> 1 -> 0 stop nudge so the grip motor never sticks.
  - Supports BOTH motor engines:
      1. Synth + Ship Profiles (motor_sequences.json + sc_motor_bindings.json):
         22 research DSP patterns, Auto/Manual ship profiles, smart G-force ranges,
         transient ducking, and 55% handle comfort cap.
      2. Curve Profiles v2 (profiles/motor_profiles.json + profiles/sc_rules.json):
         Point-and-curve dual-motor profiles evaluated by sc_core.RuleEngine.
  - Built-in Mock gRPC Telemetry Server (:2943) to test every motor event end-to-end
    without launching Star Citizen.
  - Live Star Citizen telemetry dashboard & actionmaps.xml keybind inspector.

Run:
  python sc_grpc_bridge.py
"""

import copy
import ctypes
import json
import logging
import os
import queue
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
import xml.etree.ElementTree as ET
from tkinter import filedialog, ttk
from typing import Callable, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from flightstick_hid import (  # noqa: E402
    FlightStickHID,
    RumbleRouter,
    RumbleSource,
    RumbleTuning,
    StickState,
    hide_console_window,
)
import motor_sequences as ms  # noqa: E402

LOG_PATH = os.path.join(HERE, "sc_grpc_bridge.log")
DUMP_PATH = os.path.join(HERE, "sc_grpc_dump.jsonl")
SETTINGS_PATH = os.path.join(HERE, "sc_bridge_settings.json")

DEFAULT_SETTINGS = {
    "grpc_host": "127.0.0.1",
    "grpc_port": 2942,
    "grpc_passphrase": "",
    "master_gain_pct": 76,
    "m1_gain_pct": 100,
    "m2_gain_pct": 50,
    "motor_output_enabled": True,
    "use_v2_profiles": False,
    "sidebar_open": True,
    "actionmaps_path": "",
}


def load_bridge_settings() -> dict:
    cfg = dict(DEFAULT_SETTINGS)
    if os.path.isfile(SETTINGS_PATH):
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception:
            pass
    return cfg


def save_bridge_settings(cfg: dict) -> None:
    try:
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s.%(msecs)03d %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.FileHandler(LOG_PATH, mode="w", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("sc_bridge_stock")


# ---------------------------------------------------------------------------
# Star Citizen gRPC Telemetry Client (Plaintext HTTP/2 + Protobuf)
# ---------------------------------------------------------------------------

GRPC_DEFAULT_HOST = "127.0.0.1"
GRPC_DEFAULT_PORT = 2942
GRPC_TELEMETRY_PATH = "/sc.game.telemetry.v1.GameTelemetryService/TelemetryStream"

_ENUMS = {
    "VehicleType": {1: "SPACESHIP", 2: "GROUND", 3: "GRAVLEV", 4: "BOAT"},
    "DeploymentState": {1: "RETRACTED", 2: "DEPLOYING", 3: "DEPLOYED", 4: "RETRACTING"},
    "VehicleMasterMode": {1: "NAVIGATION", 2: "SCM", 3: "STEALTH"},
    "ActorLocomotionState": {1: "ON_FOOT", 2: "EVA", 3: "SEATED"},
    "ActorCrewRole": {1: "PILOT", 2: "GUNNER", 3: "CREW"},
    "ActorOperatorMode": {
        1: "INACTIVE", 2: "FLIGHT", 3: "COMBAT", 4: "TURRET",
        5: "MISSILE", 6: "SCANNING", 7: "MINING",
        8: "QUANTUM_NAVIGATION", 9: "REFUEL", 11: "SALVAGE",
    },
    "QuantumTravelState": {1: "OFF", 2: "IDLE", 3: "ALIGNING", 4: "TRAVELING", 5: "COOLDOWN"},
    "GameState": {1: "FRONT_END", 2: "LOADING", 3: "IN_GAME"},
    "AnnunciatorState": {
        1: "NOMINAL", 2: "OFF", 3: "MINOR_FLASHING", 4: "MINOR_ON",
        5: "MAJOR_FLASHING", 6: "MAJOR_ON",
    },
}

_SCHEMA_SPEC = {
    "TelemetryStreamResponse": """
        1 header m FrameHeader
        3 vehicle m VehicleFrame
        4 weapons m WeaponsFrame
        6 actor m ActorFrame
        7 force_feedback m ForceFeedbackFrame
        9 game m GameFrame
    """,
    "FrameHeader": """
        1 sequence u
        2 game_time_unix_ms i
    """,
    "Gauge": """
        1 current f
        2 max f
    """,
    "VehicleFrame": """
        2 state m VehicleState
    """,
    "VehicleState": """
        1 name s
        2 class_name s
        3 manufacturer s
        4 type e VehicleType
        5 lights_enabled b
        7 annunciators m VehicleAnnunciator
        8 flight m VehicleFlight
        9 power m VehiclePowerState
        10 shields m VehicleShields
        11 health f
        12 master_mode m VehicleMasterModeState
        13 quantum_travel m VehicleQuantumTravel
    """,
    "VehiclePowerState": """
        1 powerplants b
        2 engines b
        3 weapons b
        4 coolers b
        5 life_support b
        6 gravity_generators b
        7 sensors b
        8 shield_generators b
        9 shield_emitters b
    """,
    "VehicleAnnunciator": """
        1 pwr e AnnunciatorState
        2 wpn e AnnunciatorState
        3 thr e AnnunciatorState
        4 shld e AnnunciatorState
        5 cool e AnnunciatorState
        6 qdrv e AnnunciatorState
        7 radr e AnnunciatorState
        8 prox e AnnunciatorState
        9 hit e AnnunciatorState
        10 misl e AnnunciatorState
    """,
    "VehicleFlight": """
        1 state m VehicleFlightState
        3 instruments m VehicleFlightInstruments
    """,
    "VehicleFlightState": """
        1 is_landed b
        2 gear e DeploymentState
        3 vtol e DeploymentState
    """,
    "VehicleFlightInstruments": """
        1 speed f
        2 hydrogen_fuel f
        3 quantum_fuel f
        4 g_meter m Gauge
        5 boost m VehicleThrusterBoost
        6 altitude f
        7 radar_altitude f
    """,
    "VehicleThrusterBoost": """
        1 engaged b
        2 output f
        3 reserves f
        4 critical b
    """,
    "VehicleShields": """
        1 level f
        2 faces rep f
    """,
    "VehicleMasterModeState": """
        1 mode e VehicleMasterMode
        2 spooled b
    """,
    "LocationName": """
        1 id s
        2 display_name s
    """,
    "VehicleQuantumTravel": """
        1 state e QuantumTravelState
        2 spool_ratio f
        3 calibration_ratio f
        4 destination m LocationName
        5 eta_seconds f
        6 remaining_distance_m d
    """,
    "WeaponsFrame": """
        2 preset_index u
        3 preset_name s
    """,
    "ForceFeedbackFrame": """
        4 gunfire f
        5 stick_shaker f
    """,
    "ActorFrame": """
        1 vitals m ActorVitals
        2 state m ActorState
        3 environment m ActorEnvironment
    """,
    "ActorVitals": """
        1 health m Gauge
        2 oxygen m Gauge
        3 hunger m Gauge
        4 thirst m Gauge
        5 body_temperature m Gauge
        7 heart_rate f
    """,
    "ActorEnvironment": """
        1 external_temperature f
        2 ambient_radiation_rate f
        3 breathable_atmosphere b
    """,
    "ActorState": """
        1 locomotion e ActorLocomotionState
        2 crew_role e ActorCrewRole
        5 operator_mode e ActorOperatorMode
        8 crime_stat u
    """,
    "GameFrame": """
        1 state e GameState
        2 menu_open b
    """,
}


def _build_schema(spec: dict) -> dict:
    schema: dict = {}
    for message, text in spec.items():
        fields: dict = {}
        for line in text.strip().splitlines():
            parts = line.split()
            if not parts:
                continue
            number, name, kind = int(parts[0]), parts[1], parts[2]
            repeated = kind == "rep"
            if repeated:
                kind = parts[3]
            arg = parts[-1] if len(parts) > 3 and parts[-1] not in ("f", "d", "s", "b", "i", "u") else None
            fields[number] = (name, kind, arg, repeated)
        schema[message] = fields
    return schema


SCHEMA = _build_schema(_SCHEMA_SPEC)


def _varint(buf: bytes, index: int) -> Tuple[int, int]:
    value = 0
    shift = 0
    while True:
        if index >= len(buf):
            raise ValueError("truncated varint")
        byte = buf[index]
        index += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, index
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def _encode_varint(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _pb_field_varint(num: int, val: int) -> bytes:
    return _encode_varint((num << 3) | 0) + _encode_varint(val)


def _pb_field_float(num: int, val: float) -> bytes:
    return _encode_varint((num << 3) | 5) + struct.pack("<f", val)


def _pb_field_bytes(num: int, raw: bytes) -> bytes:
    return _encode_varint((num << 3) | 2) + _encode_varint(len(raw)) + raw


def _pb_field_str(num: int, text: str) -> bytes:
    return _pb_field_bytes(num, text.encode("utf-8"))


def _decode_message(buf: bytes, message: str) -> dict:
    fields = SCHEMA.get(message) or {}
    out: dict = {}
    index = 0
    size = len(buf)
    while index < size:
        key, index = _varint(buf, index)
        number, wire = key >> 3, key & 7
        if wire == 0:
            raw, index = _varint(buf, index)
        elif wire == 1:
            raw, index = buf[index : index + 8], index + 8
        elif wire == 2:
            length, index = _varint(buf, index)
            raw, index = buf[index : index + length], index + length
        elif wire == 5:
            raw, index = buf[index : index + 4], index + 4
        else:
            raise ValueError(f"wire type {wire}")
        spec = fields.get(number)
        if spec is None:
            continue
        name, kind, arg, repeated = spec
        if repeated and wire == 2 and kind in ("f", "d", "i", "u", "b"):
            packed: list = []
            if kind == "f":
                packed = [struct.unpack_from("<f", raw, j)[0] for j in range(0, len(raw) - 3, 4)]
            elif kind == "b":
                packed = [bool(byte) for byte in raw]
            else:
                j = 0
                while j < len(raw):
                    value, j = _varint(raw, j)
                    packed.append(value)
            out.setdefault(name, []).extend(packed)
            continue
        if kind == "f" and wire == 5 and len(raw) == 4:
            value = struct.unpack("<f", raw)[0]
        elif kind == "d" and wire == 1 and len(raw) == 8:
            value = struct.unpack("<d", raw)[0]
        elif kind == "s" and wire == 2:
            value = raw.decode("utf-8", "replace")
        elif kind == "b" and wire == 0:
            value = bool(raw)
        elif kind == "u" and wire == 0:
            value = raw
        elif kind == "i" and wire == 0:
            value = raw - (1 << 64) if raw >= (1 << 63) else raw
        elif kind == "e" and wire == 0:
            value = _ENUMS.get(arg, {}).get(raw, raw)
        elif kind == "m" and wire == 2:
            value = _decode_message(raw, arg)
        else:
            continue
        if repeated:
            out.setdefault(name, []).append(value)
        else:
            out[name] = value
    return out


def _hpack_string(text: str) -> bytes:
    data = text.encode("ascii")
    n = len(data)
    if n < 127:
        return bytes((n,)) + data
    out = bytearray((0x7F,))
    n -= 127
    while n >= 128:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out) + data


def _hpack_request(path: str, authority: str, passphrase: str = "") -> bytes:
    block = bytearray()
    block.append(0x83)  # :method POST
    block.append(0x86)  # :scheme http
    block += b"\x04" + _hpack_string(path)
    block += b"\x01" + _hpack_string(authority)
    headers = [
        ("content-type", "application/grpc"),
        ("te", "trailers"),
        ("user-agent", "flightstick-grpc-stock"),
    ]
    token = (passphrase or "").strip()
    if token:
        headers.append(("authorization", f"Bearer {token}"))
    for name, value in headers:
        block += b"\x00" + _hpack_string(name) + _hpack_string(value)
    return bytes(block)


def _h2_frame(ftype: int, flags: int, stream: int, payload: bytes = b"") -> bytes:
    return (
        len(payload).to_bytes(3, "big")
        + bytes((ftype, flags))
        + struct.pack(">I", stream)
        + payload
    )


class GrpcTelemetryStream:
    """Plaintext HTTP/2 server-streaming gRPC client for GameTelemetryService."""

    DATA, HEADERS, RST_STREAM, SETTINGS, PING, GOAWAY, WINDOW_UPDATE = 0, 1, 3, 4, 6, 7, 8

    def __init__(self, host: str, port: int, path: str = GRPC_TELEMETRY_PATH, timeout: float = 5.0, passphrase: str = ""):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self.buf = b""
        self.pending = b""
        self.unacked = 0
        self.sock.sendall(b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n")
        self.sock.sendall(_h2_frame(self.SETTINGS, 0, 0))
        self.sock.sendall(_h2_frame(self.WINDOW_UPDATE, 0, 0, struct.pack(">I", 1 << 20)))
        self.sock.sendall(_h2_frame(self.HEADERS, 0x04, 1, _hpack_request(path, f"{host}:{port}", passphrase=passphrase)))
        self.sock.sendall(_h2_frame(self.DATA, 0, 1, b"\x00" + struct.pack(">I", 0)))

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    def _read(self, count: int) -> bytes:
        while len(self.buf) < count:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("telemetry stream closed")
            self.buf += chunk
        data, self.buf = self.buf[:count], self.buf[count:]
        return data

    def _credit(self, consumed: int) -> None:
        self.unacked += consumed
        if self.unacked < 32768:
            return
        update = struct.pack(">I", self.unacked)
        self.sock.sendall(_h2_frame(self.WINDOW_UPDATE, 0, 0, update))
        self.sock.sendall(_h2_frame(self.WINDOW_UPDATE, 0, 1, update))
        self.unacked = 0

    def _messages(self, payload: bytes):
        self.pending += payload
        while len(self.pending) >= 5:
            length = int.from_bytes(self.pending[1:5], "big")
            if len(self.pending) < 5 + length:
                return
            body = self.pending[5 : 5 + length]
            self.pending = self.pending[5 + length :]
            yield body

    def frames(self):
        while True:
            header = self._read(9)
            length = int.from_bytes(header[:3], "big")
            ftype, flags = header[3], header[4]
            payload = self._read(length) if length else b""
            if ftype == self.SETTINGS:
                if not flags & 0x01:
                    self.sock.sendall(_h2_frame(self.SETTINGS, 0x01, 0))
            elif ftype == self.PING:
                if not flags & 0x01:
                    self.sock.sendall(_h2_frame(self.PING, 0x01, 0, payload))
            elif ftype in (self.GOAWAY, self.RST_STREAM):
                raise ConnectionError("telemetry server ended the stream")
            elif ftype == self.HEADERS and flags & 0x01:
                raw_txt = payload.decode("latin-1", errors="ignore")
                low = raw_txt.lower()
                if "unauthenticated" in low or "grpc-status\x0216" in low:
                    raise PermissionError("gRPC UNAUTHENTICATED: check Game Telemetry Passphrase")
                if "unavailable" in low or "grpc-status\x0214" in low:
                    raise ConnectionError("gRPC UNAVAILABLE: set passphrase in SC Comms settings")
                if "resource_exhausted" in low or "grpc-status\x018" in low:
                    raise ConnectionError("gRPC RESOURCE_EXHAUSTED: rate limited after wrong passphrase")
                raise ConnectionError(f"telemetry stream finished (trailers={payload!r})")
            elif ftype == self.DATA:
                self._credit(len(payload))
                yield from self._messages(payload)


def _merge(into: dict, new: dict, parent_key: str = "") -> None:
    """Merge partial TelemetryStreamResponse frames while resetting leaf proto3 structs."""
    _LEAF_REPLACE = {"boost", "force_feedback", "g_meter", "shields", "master_mode", "quantum_travel", "power", "annunciators"}
    for key, value in new.items():
        is_flight_state = (parent_key == "flight" and key == "state")
        if is_flight_state or key in _LEAF_REPLACE or not (isinstance(value, dict) and isinstance(into.get(key), dict)):
            into[key] = value
        else:
            _merge(into[key], value, key)
    if parent_key == "vehicle" and "state" in new and isinstance(into.get("state"), dict):
        if "lights_enabled" not in new["state"]:
            into["state"]["lights_enabled"] = False


# ---------------------------------------------------------------------------
# Mock Star Citizen gRPC Server (for testing without launching Star Citizen)
# ---------------------------------------------------------------------------

def encode_mock_telemetry_frame(seq: int, sim: dict) -> bytes:
    """Encode a TelemetryStreamResponse protobuf matching StarCitizen.exe schema."""
    header = _pb_field_varint(1, seq) + _pb_field_varint(2, int(time.time() * 1000))

    engines_on = bool(sim.get("engines_on", True))
    ann = (
        _pb_field_varint(3, 1 if engines_on else 2)            # thr: NOMINAL or OFF
        + _pb_field_varint(4, 5 if sim["shield_hit"] else 1)   # shld
        + _pb_field_varint(8, 4 if sim.get("prox_warn") else 1)  # prox
        + _pb_field_varint(9, 6 if sim["shield_hit"] else 1)   # hit
        + _pb_field_varint(10, 5 if sim["missile_warn"] else 1)  # misl
    )
    power = (
        _pb_field_varint(1, 1)
        + _pb_field_varint(2, 1 if engines_on else 0)
    )
    gear_code = int(sim.get("gear_state", 3 if sim["gear_down"] else 1))
    flight_state = (
        _pb_field_varint(1, 1 if sim["landed"] else 0)
        + _pb_field_varint(2, gear_code)
    )
    boost = (
        _pb_field_varint(1, 1 if sim["boost"] else 0)
        + _pb_field_float(2, 1.0 if sim["boost"] else 0.0)
        + _pb_field_varint(4, 1 if sim["boost_crit"] else 0)
    )
    g_gauge = _pb_field_float(1, sim["g_force"]) + _pb_field_float(2, 10.0)
    inst = (
        _pb_field_float(1, sim["speed"])
        + _pb_field_bytes(4, g_gauge)
        + _pb_field_bytes(5, boost)
    )
    flight = _pb_field_bytes(1, flight_state) + _pb_field_bytes(3, inst)
    shields = _pb_field_float(1, sim["shield_level"])
    mm = _pb_field_varint(1, sim["master_mode"]) + _pb_field_varint(2, 1)
    qt = _pb_field_varint(1, sim["qt_state"])

    veh_state = (
        _pb_field_str(1, sim["ship_name"])
        + _pb_field_varint(4, 1)  # SPACESHIP
        + _pb_field_bytes(7, ann)
        + _pb_field_bytes(8, flight)
        + _pb_field_bytes(9, power)
        + _pb_field_bytes(10, shields)
        + _pb_field_float(11, float(sim.get("health", 1.0)))
        + _pb_field_bytes(12, mm)
        + _pb_field_bytes(13, qt)
    )
    veh_frame = _pb_field_bytes(2, veh_state)

    ffb = (
        _pb_field_float(4, sim["gunfire"])
        + _pb_field_float(5, sim["stick_shaker"])
    )
    locomotion = int(sim.get("locomotion", 3))  # 3=SEATED, 1=ON_FOOT, 2=EVA
    actor_state = (
        _pb_field_varint(1, locomotion)
        + _pb_field_varint(2, 1)  # PILOT
        + _pb_field_varint(5, sim["op_mode"])
    )
    vitals = (
        _pb_field_bytes(1, _pb_field_float(1, float(sim.get("actor_health", 100.0))) + _pb_field_float(2, 100.0))
        + _pb_field_bytes(2, _pb_field_float(1, float(sim.get("oxygen", 100.0))) + _pb_field_float(2, 100.0))
        + _pb_field_bytes(3, _pb_field_float(1, float(sim.get("hunger", 90.0))) + _pb_field_float(2, 100.0))
        + _pb_field_bytes(4, _pb_field_float(1, float(sim.get("thirst", 90.0))) + _pb_field_float(2, 100.0))
    )
    env = _pb_field_varint(3, 1 if sim.get("breathable", True) else 0)
    actor_frame = _pb_field_bytes(1, vitals) + _pb_field_bytes(2, actor_state) + _pb_field_bytes(3, env)
    game_frame = _pb_field_varint(1, 3)  # IN_GAME

    if locomotion in (1, 2):
        return (
            _pb_field_bytes(1, header)
            + _pb_field_bytes(6, actor_frame)
            + _pb_field_bytes(9, game_frame)
        )

    return (
        _pb_field_bytes(1, header)
        + _pb_field_bytes(3, veh_frame)
        + _pb_field_bytes(6, actor_frame)
        + _pb_field_bytes(7, ffb)
        + _pb_field_bytes(9, game_frame)
    )


class MockGrpcServer:
    """Minimal HTTP/2 gRPC server streaming TelemetryStreamResponse at ~18 Hz."""

    def __init__(self, host: str = "127.0.0.1", port: int = 2943):
        self.host = host
        self.port = port
        self.running = False
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.sim = {
            "ship_name": "DRAK_Cutter (Mock)",
            "master_mode": 2,  # SCM
            "op_mode": 2,      # FLIGHT
            "qt_state": 1,     # OFF
            "engines_on": True,
            "speed": 185.0,
            "g_force": 1.0,
            "boost": False,
            "boost_crit": False,
            "gear_down": False,
            "gear_state": 1,   # RETRACTED
            "landed": False,
            "shield_level": 1.0,
            "shield_hit": False,
            "health": 1.0,
            "missile_warn": False,
            "prox_warn": False,
            "locomotion": 3,
            "actor_health": 100.0,
            "oxygen": 100.0,
            "hunger": 90.0,
            "thirst": 90.0,
            "breathable": True,
            "gunfire": 0.0,
            "stick_shaker": 0.0,
        }

    def start(self):
        if self.running:
            return
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.host, self.port))
        self._sock.listen(4)
        self._sock.settimeout(0.3)
        self.running = True
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def stop(self):
        self.running = False
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _accept_loop(self):
        while self.running and self._sock:
            try:
                conn, _ = self._sock.accept()
                threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()
            except socket.timeout:
                continue
            except OSError:
                break

    def _handle_client(self, conn: socket.socket):
        try:
            conn.settimeout(2.0)
            preface = b""
            while len(preface) < 24:
                chunk = conn.recv(64)
                if not chunk:
                    return
                preface += chunk
            conn.sendall(_h2_frame(4, 0, 0))
            resp_hdr = bytes([0x88]) + b"\x00" + _hpack_string("content-type") + _hpack_string("application/grpc")
            conn.sendall(_h2_frame(1, 0x04, 1, resp_hdr))

            seq = 1
            conn.settimeout(0.05)
            while self.running:
                try:
                    _ = conn.recv(4096)
                except socket.timeout:
                    pass
                with self._lock:
                    snap = dict(self.sim)
                pb = encode_mock_telemetry_frame(seq, snap)
                grpc_msg = b"\x00" + struct.pack(">I", len(pb)) + pb
                conn.sendall(_h2_frame(0, 0, 1, grpc_msg))
                seq += 1
                time.sleep(1.0 / 18.0)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Background gRPC Telemetry Reader Thread
# ---------------------------------------------------------------------------

def is_starcitizen_running() -> bool:
    """Return True if StarCitizen.exe is currently running (Windows Toolhelp32, no subprocess)."""
    if sys.platform != "win32":
        return True
    TH32CS_SNAPPROCESS = 0x00000002

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_uint32),
            ("cntUsage", ctypes.c_uint32),
            ("th32ProcessID", ctypes.c_uint32),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", ctypes.c_uint32),
            ("cntThreads", ctypes.c_uint32),
            ("th32ParentProcessID", ctypes.c_uint32),
            ("pcPriClassBase", ctypes.c_int32),
            ("dwFlags", ctypes.c_uint32),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    k32 = ctypes.windll.kernel32
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == ctypes.c_void_p(-1).value:
        return True
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not k32.Process32FirstW(snap, ctypes.byref(entry)):
            return False
        while True:
            if entry.szExeFile.lower() == "starcitizen.exe":
                return True
            if not k32.Process32NextW(snap, ctypes.byref(entry)):
                break
        return False
    finally:
        k32.CloseHandle(snap)


class TelemetryClientThread:
    def __init__(self, on_status: Callable[[str], None]):
        self.on_status = on_status
        self.host = GRPC_DEFAULT_HOST
        self.port = GRPC_DEFAULT_PORT
        self.passphrase = ""
        self.connected = False
        self.frame_count = 0
        self.last_rx = 0.0
        self.state: dict = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._reconnect = threading.Event()
        self._dump_file = None
        self._dump_count = 0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def start_dump(self) -> str:
        with self._lock:
            if self._dump_file:
                self._dump_file.close()
            self._dump_file = open(DUMP_PATH, "w", encoding="utf-8")
            self._dump_count = 0
        return DUMP_PATH

    def stop_dump(self) -> int:
        with self._lock:
            cnt = self._dump_count
            if self._dump_file:
                self._dump_file.flush()
                self._dump_file.close()
                self._dump_file = None
        return cnt

    def set_endpoint(self, host: str, port: int, passphrase: Optional[str] = None):
        self.host = host.strip() or GRPC_DEFAULT_HOST
        self.port = int(port)
        if passphrase is not None:
            self.passphrase = passphrase.strip()
        self._reconnect.set()

    def get_snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy(self.state)

    def shutdown(self):
        self._stop.set()
        self._reconnect.set()

    def _run(self):
        while not self._stop.is_set():
            self._reconnect.clear()
            if self.host in ("127.0.0.1", "localhost") and self.port == GRPC_DEFAULT_PORT:
                if not is_starcitizen_running():
                    self.connected = False
                    self.on_status("gRPC: Waiting for SC...")
                    self._reconnect.wait(timeout=2.0)
                    continue
            stream: Optional[GrpcTelemetryStream] = None
            try:
                self.on_status(f"gRPC: Connecting :{self.port}...")
                stream = GrpcTelemetryStream(
                    self.host,
                    self.port,
                    GRPC_TELEMETRY_PATH,
                    timeout=3.0,
                    passphrase=self.passphrase,
                )
                with self._lock:
                    self.state = {}
                self.frame_count = 0
                self.connected = True
                self.on_status(f"gRPC: Streaming :{self.port}")
                for payload in stream.frames():
                    if self._stop.is_set() or self._reconnect.is_set():
                        break
                    decoded = _decode_message(payload, "TelemetryStreamResponse")
                    with self._lock:
                        _merge(self.state, decoded)
                        loco_now = str(((self.state.get("actor") or {}).get("state") or {}).get("locomotion", "") or "").upper()
                        if "vehicle" not in decoded and loco_now in ("ON_FOOT", "EVA"):
                            self.state.pop("vehicle", None)
                            self.state.pop("weapons", None)
                            self.state.pop("force_feedback", None)
                        if self._dump_file:
                            rec = {"t": round(time.time(), 3), "frame": decoded}
                            self._dump_file.write(json.dumps(rec, default=str) + "\n")
                            self._dump_count += 1
                    self.frame_count += 1
                    self.last_rx = time.monotonic()
            except PermissionError as exc:
                self.connected = False
                log.warning(f"gRPC auth failed ({self.host}:{self.port}): {exc}")
                self.on_status("gRPC: Bad/Missing Passphrase!")
            except (ConnectionRefusedError, TimeoutError, ConnectionError) as exc:
                self.connected = False
                log.debug(f"gRPC wait/retry ({self.host}:{self.port}): {exc}")
                self.on_status(f"gRPC: Waiting :{self.port}...")
            except Exception as exc:
                self.connected = False
                log.debug(f"gRPC wait/retry ({self.host}:{self.port}): {exc}")
                self.on_status(f"gRPC: Waiting :{self.port}...")
            finally:
                self.connected = False
                if stream:
                    stream.close()
            if not self._stop.is_set() and not self._reconnect.is_set():
                self._reconnect.wait(timeout=2.0)


# ---------------------------------------------------------------------------
# Star Citizen Telemetry -> Dual-Motor RumbleSource
# ---------------------------------------------------------------------------

def effective_master_mode(veh: dict) -> str:
    """Return 'NAVIGATION', 'SCM', or 'STEALTH' from master_mode or annunciators fallback."""
    mm = (veh.get("master_mode") or {}).get("mode")
    if mm:
        return str(mm)
    ann = veh.get("annunciators") or {}
    if not ann:
        return "SCM"
    qdrv = str(ann.get("qdrv", "OFF"))
    shld_ann = str(ann.get("shld", "OFF"))
    wpn_ann = str(ann.get("wpn", "OFF"))
    if qdrv != "OFF" and shld_ann == "OFF":
        return "NAVIGATION"
    if shld_ann != "OFF" or wpn_ann != "OFF":
        return "SCM"
    return "STEALTH"


class StarCitizenRumbleSource(RumbleSource):
    name = "sc_grpc"

    def __init__(self, telemetry: TelemetryClientThread):
        self.telemetry = telemetry
        self.enabled = True
        self._prev_mm: Optional[str] = None
        self._prev_landed: Optional[bool] = None
        self._prev_engines: Optional[bool] = None
        self._prev_qt_state: Optional[str] = None
        self._prev_health: Optional[float] = None
        self._prev_boost: bool = False
        self._prev_hit_major: bool = False
        self._prev_hit_minor: bool = False
        self._g_above_since: Optional[float] = None
        self._g_latched: bool = False
        self._event_t0: Dict[str, float] = {}
        self._oneshot_t0: Dict[str, float] = {}
        self._m2_owner: str = "idle"
        self._m2_cooldown_until: float = 0.0
        self._duck_until: float = 0.0
        self.active_reason: str = "idle"
        self.patterns: Dict[str, dict] = {}
        self.profiles: Dict[str, dict] = {}
        self.bindings: dict = {}
        self.profile_mode: str = "auto"
        self.manual_profile_name: str = "Drake Cutter (Light Overall)"
        self.active_profile_label: str = "Auto (waiting for ship)"
        self.active_profile_params: Dict[str, int] = dict(ms.DEFAULT_SYNTH_PARAMS)
        self._last_ship_key: Tuple[str, str] = ("", "")
        self.reload()

    def reload(self) -> Tuple[int, int]:
        lib = ms.load_library()
        pats = lib.get("patterns") or []
        self.patterns = {p["id"]: p for p in pats if "id" in p}
        self.profiles = lib.get("profiles") or ms.default_profiles()
        self.bindings = ms.load_bindings()
        self.profile_mode = str(self.bindings.get("profile_mode", "auto"))
        self.manual_profile_name = str(
            self.bindings.get("manual_profile_name")
            or lib.get("active_profile")
            or "Drake Cutter (Light Overall)"
        )
        self._resolve_profile(self._last_ship_key[0], self._last_ship_key[1], force=True)
        return len(self.patterns), len(self.bindings.get("events", {}))

    def set_profile_override(self, selection: str) -> None:
        if selection == "Auto (by Ship)":
            self.profile_mode = "auto"
        else:
            self.profile_mode = "manual"
            self.manual_profile_name = selection
        self.bindings["profile_mode"] = self.profile_mode
        self.bindings["manual_profile_name"] = self.manual_profile_name
        mp = self.profiles.get(self.manual_profile_name, {})
        if mp:
            self.bindings["manual_style"] = mp.get("style", "Overall")
            self.bindings["manual_size"] = mp.get("size", "Light")
        ms.save_bindings(self.bindings)
        self._resolve_profile(self._last_ship_key[0], self._last_ship_key[1], force=True)

    def _resolve_profile(self, ship_name: str, class_name: str, force: bool = False) -> None:
        key = (ship_name, class_name)
        if not force and key == self._last_ship_key and self.profile_mode == "auto":
            return
        self._last_ship_key = key
        if self.profile_mode == "manual":
            prof = self.profiles.get(self.manual_profile_name)
            if prof and isinstance(prof.get("params"), dict):
                self.active_profile_params = dict(prof["params"])
                self.active_profile_label = f"Manual: {self.manual_profile_name}"
            else:
                st = str(self.bindings.get("manual_style", "Overall"))
                sz = str(self.bindings.get("manual_size", "Light"))
                self.active_profile_params = ms.compute_profile_params(st, sz)
                self.active_profile_label = f"Manual: {sz} {st}"
            return
        st, sz, label = ms.detect_ship_profile(ship_name, class_name)
        if label in self.profiles and isinstance(self.profiles[label].get("params"), dict):
            self.active_profile_params = dict(self.profiles[label]["params"])
        else:
            self.active_profile_params = ms.compute_profile_params(st, sz)
        self.active_profile_label = f"Auto: {label}"

    def _get_binding(self, ev_key: str) -> Optional[Tuple[dict, str]]:
        ev = (self.bindings.get("events") or {}).get(ev_key)
        if not ev or not ev.get("enabled", True):
            return None
        pat = self.patterns.get(ev.get("pattern_id", ""))
        if not pat:
            return None
        return pat, str(ev.get("priority", "P2"))

    def evaluate(self, _stick: StickState, now: float) -> Tuple[float, float]:
        if not self.enabled or not self.telemetry.connected or (now - self.telemetry.last_rx) > 2.0:
            self._prev_mm = None
            self._prev_landed = None
            self._prev_engines = None
            self._prev_qt_state = None
            self._prev_health = None
            self._prev_boost = False
            self._g_above_since = None
            self._g_latched = False
            self._event_t0.clear()
            self._oneshot_t0.clear()
            self._m2_owner = "idle"
            self.active_reason = "offline"
            return 0.0, 0.0

        snap = self.telemetry.get_snapshot()
        ffb = snap.get("force_feedback") or {}
        actor_state = (snap.get("actor") or {}).get("state") or {}
        locomotion = str(actor_state.get("locomotion", "SEATED"))
        if locomotion in ("ON_FOOT", "EVA"):
            self._prev_mm = None
            self._prev_landed = None
            self._prev_engines = None
            self._prev_qt_state = None
            self._prev_health = None
            self._prev_boost = False
            self._g_above_since = None
            self._g_latched = False
            self.active_reason = f"actor:{locomotion}"
            return 0.0, 0.0

        veh = (snap.get("vehicle") or {}).get("state") or {}
        flight = veh.get("flight") or {}
        flight_st = flight.get("state") or {}
        inst = flight.get("instruments") or {}
        ann = veh.get("annunciators") or {}
        power = veh.get("power") or {}
        boost = inst.get("boost") or {}
        qt_obj = veh.get("quantum_travel") or {}

        if veh:
            self._resolve_profile(str(veh.get("name", "")), str(veh.get("class_name", "")))

        is_landed = bool(flight_st.get("is_landed", False))
        gunfire = float(ffb.get("gunfire", 0.0) or 0.0)
        shaker = float(ffb.get("stick_shaker", 0.0) or 0.0)
        g_cur = abs(float((inst.get("g_meter") or {}).get("current", 0.0) or 0.0))
        boost_out = float(boost.get("output", 0.0) or 0.0)
        boost_on = boost_out > 0.05
        boost_crit = bool(boost.get("critical", False)) and boost_on
        hit_state = str(ann.get("hit", ""))
        hit_warn = hit_state in ("MAJOR_ON", "MAJOR_FLASHING")
        hit_minor = hit_state in ("MINOR_ON", "MINOR_FLASHING")
        misl_warn = str(ann.get("misl", "OFF")) not in ("", "OFF", "NONE", "NOMINAL")
        overheat_warn = any(
            str(ann.get(k, "OFF")) in ("MINOR_ON", "MINOR_FLASHING", "MAJOR_ON", "MAJOR_FLASHING")
            for k in ("cool", "wpn", "thr")
        )
        qt_state = str(qt_obj.get("state", "OFF"))
        qt_spool_ratio = float(qt_obj.get("spool_ratio", 0.0) or 0.0)
        gear_state = str(flight_st.get("gear", ""))
        vtol_state = str(flight_st.get("vtol", ""))

        # Edge-triggered discrete events
        if veh:
            if power:
                eng_on = bool(power.get("engines", False))
            else:
                eng_on = str(ann.get("thr", "NOMINAL")) != "OFF"
            if self._prev_engines is not None and eng_on != self._prev_engines:
                ev_eng = "engine_start" if eng_on else "engine_off"
                log.info(f"ENGINE_CHANGE {self._prev_engines} -> {eng_on} -> {ev_eng}")
                self._oneshot_t0[ev_eng] = now
            self._prev_engines = eng_on

            cur_mm = effective_master_mode(veh)
            if self._prev_mm is not None and cur_mm != self._prev_mm:
                log.info(f"MM_CHANGE {self._prev_mm} -> {cur_mm}")
                mm_key = {"NAVIGATION": "mode_nav", "SCM": "mode_scm", "STEALTH": "mode_stealth"}.get(cur_mm)
                if mm_key and self._get_binding(mm_key):
                    self._oneshot_t0[mm_key] = now
                elif cur_mm in ("SCM", "NAVIGATION", "STEALTH"):
                    self._oneshot_t0["master_mode_change"] = now
            self._prev_mm = cur_mm

            if self._prev_landed is not None and is_landed != self._prev_landed:
                log.info(f"LANDED_CHANGE {self._prev_landed} -> {is_landed} gear={gear_state}")
                ev_l = "touchdown" if is_landed else "takeoff"
                if self._get_binding(ev_l):
                    self._oneshot_t0[ev_l] = now
                else:
                    self._oneshot_t0["landed_cue"] = now
            self._prev_landed = is_landed

            if self._prev_qt_state is not None and qt_state == "TRAVELING" and self._prev_qt_state != "TRAVELING":
                self._oneshot_t0["quantum_jump"] = now
            self._prev_qt_state = qt_state

            if "health" in veh:
                cur_hp = float(veh.get("health", 0.0) or 0.0)
                if self._prev_health is not None and cur_hp > 0.0 and self._prev_health > 0.0:
                    drop = self._prev_health - cur_hp
                    thresh = 0.005 if self._prev_health <= 1.05 else 0.5
                    if drop >= thresh:
                        self._oneshot_t0["hull_hit"] = now
                self._prev_health = cur_hp

        if boost_on and not self._prev_boost:
            self._oneshot_t0["boost_active"] = now
        self._prev_boost = boost_on

        if hit_warn and not self._prev_hit_major:
            self._oneshot_t0["shield_hit_major"] = now
        self._prev_hit_major = hit_warn

        if hit_minor and not self._prev_hit_minor:
            self._oneshot_t0["shield_hit_minor"] = now
        self._prev_hit_minor = hit_minor

        # Smart G-Force threshold + hysteresis + sustained onset delay
        g_ranges = [r for r in (self.bindings.get("g_force_ranges") or []) if r.get("enabled", True)]
        if g_ranges:
            g_thresh = min(float(r.get("min_g", 4.0)) for r in g_ranges)
        else:
            g_thresh = float(self.bindings.get("g_force_threshold", 4.0))
        g_hyst = float(self.bindings.get("g_force_hysteresis", 0.5))
        g_onset_s = max(0.0, float(self.bindings.get("g_force_onset_ms", 250)) / 1000.0)
        if is_landed or g_cur > 35.0:
            self._g_above_since = None
            self._g_latched = False
        elif not self._g_latched:
            if g_cur >= g_thresh:
                if self._g_above_since is None:
                    self._g_above_since = now
                if (now - self._g_above_since) >= g_onset_s:
                    self._g_latched = True
            else:
                self._g_above_since = None
        else:
            if g_cur < max(0.0, g_thresh - g_hyst):
                self._g_latched = False
                self._g_above_since = None

        candidates: List[Tuple[str, float, bool]] = []
        active_g_range_bind: Optional[Tuple[dict, str]] = None
        if not is_landed:
            if boost_on:
                b_bind = self._get_binding("boost_active")
                if b_bind and str(b_bind[0].get("repeat_mode", "continuous")) == "continuous":
                    candidates.append(("boost_active", max(0.4, min(1.0, boost_out)), False))
            if boost_crit:
                candidates.append(("boost_critical", 1.0, False))
            if self._g_latched:
                if g_ranges:
                    for rng in g_ranges:
                        lo, hi = float(rng.get("min_g", 0.0)), float(rng.get("max_g", 35.0))
                        if lo <= g_cur <= hi:
                            pat = self.patterns.get(rng.get("pattern_id", ""))
                            if pat:
                                active_g_range_bind = (pat, str(rng.get("priority", "P2")))
                                candidates.append(("g_force", 1.0, False))
                            break
                else:
                    g_scale = min(1.2, 0.75 + 0.45 * max(0.0, (g_cur - g_thresh) / 4.0))
                    candidates.append(("g_force", g_scale, False))
            if shaker > 0.05:
                candidates.append(("stick_shaker", min(1.0, shaker), False))
            if qt_state == "ALIGNING":
                candidates.append(("quantum_spool", max(0.35, min(1.0, qt_spool_ratio or 0.7)), False))
            elif qt_state == "TRAVELING":
                candidates.append(("quantum_travel", 1.0, False))
        if gunfire > 0.05:
            candidates.append(("gunfire", min(1.0, gunfire), False))
        if gear_state == "DEPLOYING":
            candidates.append(("gear_deploy" if self._get_binding("gear_deploy") else "gear_moving", 1.0, False))
        elif gear_state == "RETRACTING":
            candidates.append(("gear_retract" if self._get_binding("gear_retract") else "gear_moving", 1.0, False))
        if vtol_state in ("DEPLOYING", "RETRACTING"):
            candidates.append(("vtol_moving", 1.0, False))
        if misl_warn:
            candidates.append(("missile_lock", 1.0, False))
        if overheat_warn:
            candidates.append(("overheat_warn", 1.0, False))

        active_cont = {k for k, _sc, os_flag in candidates if not os_flag}
        for k in list(self._event_t0.keys()):
            if k not in active_cont:
                del self._event_t0[k]

        for os_key in list(self._oneshot_t0.keys()):
            b = self._get_binding(os_key)
            if not b:
                del self._oneshot_t0[os_key]
                continue
            pat, _prio = b
            if ms.is_pattern_finished(pat, now - self._oneshot_t0[os_key], self.active_profile_params):
                del self._oneshot_t0[os_key]
            else:
                candidates.append((os_key, 1.0, True))

        prio_rank = {"P0": 0, "P1": 1, "P2": 2}
        buckets: Dict[int, List[Tuple[str, float, float, bool]]] = {0: [], 1: [], 2: []}
        has_transient = False
        for ev_key, scale, is_os in candidates:
            b = active_g_range_bind if (ev_key == "g_force" and active_g_range_bind is not None) else self._get_binding(ev_key)
            if not b:
                continue
            pat, prio = b
            t0 = self._oneshot_t0[ev_key] if is_os else self._event_t0.setdefault(ev_key, now)
            m1, m2 = ms.eval_motor_pattern(pat, now - t0, scale, profile_params=self.active_profile_params)
            rk = prio_rank.get(prio, 2)
            if is_os and rk in (0, 1) and (m1 > 0.01 or m2 > 0.01):
                has_transient = True
            buckets[rk].append((ev_key, m1, m2, is_os))

        if has_transient:
            self._duck_until = max(self._duck_until, now + 0.12)
        duck_enabled = bool(self.bindings.get("ducking_enabled", True))
        duck_mult = (
            (1.0 - max(0.0, min(0.8, float(self.bindings.get("ducking_pct", 40)) / 100.0)))
            if (duck_enabled and now < self._duck_until)
            else 1.0
        )

        m1_owner, m1_val = "idle", 0.0
        for rk in (0, 1, 2):
            best_v, best_k = 0.0, "idle"
            for ev_key, m1, _m2, is_os in buckets[rk]:
                v = m1 * (1.0 if (rk < 2 or is_os) else duck_mult)
                if v > best_v:
                    best_v, best_k = v, ev_key
            if best_v > 0.0:
                m1_val, m1_owner = best_v, best_k
                break

        m2_owner, m2_val = "idle", 0.0
        for rk in (0, 1, 2):
            best_v, best_k = 0.0, "idle"
            for ev_key, _m1, m2, is_os in buckets[rk]:
                v = m2 * (1.0 if (rk < 2 or is_os) else duck_mult)
                if v > best_v:
                    best_v, best_k = v, ev_key
            if best_v > 0.0:
                m2_val, m2_owner = best_v, best_k
                break

        h_cap = max(0.20, min(1.0, float(self.bindings.get("handle_cap_pct", 55)) / 100.0))
        if m2_val > h_cap:
            m2_val = h_cap

        if m2_owner != self._m2_owner:
            if self._m2_owner != "idle" and m2_owner != "idle":
                self._m2_cooldown_until = now + 0.16
            self._m2_owner = m2_owner
        if now < self._m2_cooldown_until:
            m2_val = 0.0

        if m1_owner == "idle" and m2_owner == "idle":
            self.active_reason = "idle"
        elif m1_owner == m2_owner:
            self.active_reason = m1_owner
        else:
            parts = []
            if m1_owner != "idle":
                parts.append(f"M1:{m1_owner}")
            if m2_owner != "idle":
                parts.append(f"M2:{m2_owner}")
            self.active_reason = " | ".join(parts)

        return min(1.0, m1_val), min(1.0, m2_val)


# ---------------------------------------------------------------------------
# Star Citizen Keybind Inspector (actionmaps.xml)
# ---------------------------------------------------------------------------

def find_sc_actionmaps() -> Optional[str]:
    candidates = [
        r"C:\Program Files\Roberts Space Industries\StarCitizen\LIVE\user\client\0\Profiles\default\actionmaps.xml",
        r"D:\Program Files\Roberts Space Industries\StarCitizen\LIVE\user\client\0\Profiles\default\actionmaps.xml",
        r"D:\Roberts Space Industries\StarCitizen\LIVE\user\client\0\Profiles\default\actionmaps.xml",
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def parse_sc_hotas_keybinds(xml_path: str) -> Tuple[Dict[int, str], List[Tuple[str, int, int, str]]]:
    tree = ET.parse(xml_path)
    root = tree.getroot()
    devices: Dict[int, str] = {}
    for opt in root.findall(".//options"):
        if opt.attrib.get("type") == "joystick":
            inst = opt.attrib.get("instance")
            prod = opt.attrib.get("Product", "")
            if inst and inst.isdigit():
                devices[int(inst)] = prod

    btn_re = re.compile(r"^js(\d+)_button(\d+)$")
    bindings: List[Tuple[str, int, int, str]] = []
    for am in root.findall(".//actionmap"):
        am_name = am.attrib.get("name", "")
        for act in am.findall("action"):
            act_name = act.attrib.get("name", "")
            for reb in act.findall("rebind"):
                inp = reb.attrib.get("input", "").strip()
                m = btn_re.match(inp)
                if m:
                    bindings.append((act_name, int(m.group(1)), int(m.group(2)), am_name))
    return devices, bindings


# ---------------------------------------------------------------------------
# GUI Application
# ---------------------------------------------------------------------------

class ScGrpcBridgeApp:
    C_BG = "#0b0f17"
    C_CARD = "#141a24"
    C_CARD2 = "#1b2331"
    C_BORDER = "#263142"
    C_TEXT = "#e2e8f0"
    C_MUTED = "#8b98ab"
    C_ACCENT = "#38bdf8"
    C_GREEN = "#4ade80"
    C_AMBER = "#fbbf24"
    C_RED = "#f87171"
    C_M1 = "#3b82f6"
    C_M2 = "#f43f5e"

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Star Citizen gRPC -> VelocityOne Flightstick Motors (Stock Firmware)")
        self.root.geometry("1080x680")
        self.root.minsize(920, 600)
        self.root.configure(bg=self.C_BG)

        self.settings = load_bridge_settings()

        # Direct Stock-Firmware USB HID driver (Report ID 3 cmd 0x21 only)
        self.hid = FlightStickHID()
        self.router = RumbleRouter(
            self.hid,
            RumbleTuning(
                master_gain=self.settings["master_gain_pct"] / 100.0,
                m1_gain=self.settings["m1_gain_pct"] / 100.0,
                m2_gain=self.settings["m2_gain_pct"] / 100.0,
                watchdog_keepalive_s=0.045,
            ),
        )
        self._ui_messages: "queue.Queue" = queue.Queue()
        self.telemetry = TelemetryClientThread(lambda m: self._ui_messages.put(("grpc", m)))
        self.telemetry.set_endpoint(
            self.settings["grpc_host"],
            self.settings["grpc_port"],
            passphrase=str(self.settings.get("grpc_passphrase", "")),
        )
        self.sc_rumble = StarCitizenRumbleSource(self.telemetry)
        self.router.add_source(self.sc_rumble)

        self.motor_output_var = tk.BooleanVar(value=bool(self.settings.get("motor_output_enabled", True)))
        self.use_v2_profiles = bool(self.settings.get("use_v2_profiles", False))
        self._v2_engine = None
        self._init_v2_engine()

        self.mock_server: Optional[MockGrpcServer] = None
        self._last_usb_poll = 0.0
        self._prev_logged_pwm: Tuple[int, int, str] = (0, 0, "idle")

        self._build_ui()
        saved_xml = str(self.settings.get("actionmaps_path", "") or "")
        if saved_xml and os.path.isfile(saved_xml):
            self._load_sc_keybinds_from_path(saved_xml, save=False)
        self._connect_usb()
        self._tick()

    # ------------------------------------------------------------------ UI Helpers

    def _card(self, parent, title: str, accent: str = "#38bdf8"):
        outer = tk.Frame(parent, bg=self.C_CARD, highlightthickness=1, highlightbackground=self.C_BORDER)
        hdr = tk.Frame(outer, bg=self.C_CARD)
        hdr.pack(fill="x", padx=10, pady=(8, 2))
        tk.Frame(hdr, bg=accent, width=4, height=14).pack(side="left", padx=(0, 8))
        tk.Label(hdr, text=title.upper(), bg=self.C_CARD, fg=self.C_TEXT, font=("Segoe UI", 9, "bold")).pack(side="left")
        body = tk.Frame(outer, bg=self.C_CARD)
        body.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        return outer, body, hdr

    def _chip(self, parent, text: str, fg: str):
        return tk.Label(parent, text=text, bg=self.C_CARD2, fg=fg, font=("Segoe UI", 9, "bold"), padx=10, pady=4)

    def _btn(self, parent, text, cmd, bg="#263142", fg="#ffffff", **kw):
        return tk.Button(
            parent, text=text, command=cmd, bg=bg, fg=fg, activebackground=bg, activeforeground=fg,
            relief="flat", bd=0, padx=kw.pop("padx", 10), pady=kw.pop("pady", 4),
            font=kw.pop("font", ("Segoe UI", 9, "bold")), cursor="hand2", **kw,
        )

    def _build_ui(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TNotebook", background=self.C_BG, borderwidth=0)
        style.configure("TNotebook.Tab", background=self.C_CARD2, foreground=self.C_MUTED, padding=(14, 6), font=("Segoe UI", 9, "bold"), borderwidth=0)
        style.map("TNotebook.Tab", background=[("selected", self.C_CARD)], foreground=[("selected", self.C_ACCENT)])
        style.configure("Keys.Treeview", background=self.C_CARD2, fieldbackground=self.C_CARD2, foreground=self.C_TEXT,
                        rowheight=22, font=("Consolas", 9), borderwidth=0)
        style.configure("Keys.Treeview.Heading", background=self.C_BORDER, foreground=self.C_ACCENT, font=("Segoe UI", 8, "bold"), relief="flat")
        style.map("Keys.Treeview", background=[("selected", "#0369a1")])

        # ================= HEADER =================
        header = tk.Frame(self.root, bg=self.C_CARD, highlightthickness=1, highlightbackground=self.C_BORDER)
        header.pack(fill="x", padx=12, pady=(12, 6))
        hl = tk.Frame(header, bg=self.C_CARD)
        hl.pack(side="left", padx=12, pady=8)
        tk.Label(hl, text="VelocityOne  \u2194  Star Citizen", bg=self.C_CARD, fg=self.C_TEXT, font=("Segoe UI", 13, "bold")).pack(anchor="w")
        tk.Label(hl, text="Stock Firmware USB HID \u2022 Dual-Motor Haptics & gRPC Telemetry Bridge", bg=self.C_CARD, fg=self.C_MUTED, font=("Segoe UI", 8)).pack(anchor="w")

        chips = tk.Frame(header, bg=self.C_CARD)
        chips.pack(side="left", padx=16)
        self.usb_lbl = self._chip(chips, "\u25cf USB  Checking...", self.C_AMBER)
        self.usb_lbl.pack(side="left", padx=3)
        self.grpc_lbl = self._chip(chips, "\u25cf gRPC  --", self.C_ACCENT)
        self.grpc_lbl.config(width=24, anchor="w")
        self.grpc_lbl.pack(side="left", padx=3)

        hr = tk.Frame(header, bg=self.C_CARD)
        hr.pack(side="right", padx=10)
        tk.Checkbutton(
            hr, text="Motor Output (USB)", variable=self.motor_output_var, command=self._on_motor_output_toggle,
            bg=self.C_CARD, fg=self.C_GREEN, selectcolor=self.C_BG, activebackground=self.C_CARD,
            activeforeground=self.C_GREEN, font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(0, 8))
        self._btn(hr, "Reconnect USB", self._connect_usb, bg="#0284c7").pack(side="left", padx=3)
        self._btn(hr, "Motor Editor", self._launch_motor_editor, bg="#6d28d9").pack(side="left", padx=3)
        self._btn(hr, "STOP MOTORS", self._stop_motors_now, bg="#dc2626").pack(side="left", padx=3)

        # ================= TOOLBAR =================
        tb = tk.Frame(self.root, bg=self.C_BG)
        tb.pack(fill="x", padx=12, pady=(0, 6))
        tk.Label(tb, text="Endpoint", bg=self.C_BG, fg=self.C_MUTED, font=("Segoe UI", 8, "bold")).pack(side="left")
        self.host_var = tk.StringVar(value=str(self.settings["grpc_host"]))
        self.port_var = tk.IntVar(value=int(self.settings["grpc_port"]))
        tk.Entry(tb, textvariable=self.host_var, width=13, bg=self.C_CARD2, fg=self.C_TEXT, insertbackground=self.C_TEXT, relief="flat").pack(side="left", padx=(6, 3), ipady=3)
        tk.Entry(tb, textvariable=self.port_var, width=6, bg=self.C_CARD2, fg=self.C_TEXT, insertbackground=self.C_TEXT, relief="flat").pack(side="left", padx=3, ipady=3)
        tk.Label(tb, text="Passphrase", bg=self.C_BG, fg=self.C_MUTED, font=("Segoe UI", 8, "bold")).pack(side="left", padx=(8, 0))
        self.passphrase_var = tk.StringVar(value=str(self.settings.get("grpc_passphrase", "")))
        tk.Entry(tb, textvariable=self.passphrase_var, width=16, bg=self.C_CARD2, fg=self.C_TEXT, insertbackground=self.C_TEXT, relief="flat").pack(side="left", padx=(6, 3), ipady=3)
        self._btn(tb, "Connect", self._apply_endpoint, bg="#2563eb").pack(side="left", padx=6)

        self.mock_btn = self._btn(tb, "\u25b6 Mock SC Server (:2943)", self._toggle_mock, bg="#047857")
        self.mock_btn.pack(side="right", padx=3)
        self.dump_btn = self._btn(tb, "\u25cf Start Dump", self._toggle_dump, bg="#334155")
        self.dump_btn.pack(side="right", padx=3)
        self._btn(tb, "\u21bb Reload Profiles", self._reload_profiles, bg="#0369a1").pack(side="right", padx=3)
        self.v2_mode_btn = self._btn(
            tb,
            "Engine: Curve Profiles (v2)" if self.use_v2_profiles else "Engine: Synth + Profiles",
            self._toggle_v2_profiles,
            bg="#0f766e" if self.use_v2_profiles else "#475569",
        )
        self.v2_mode_btn.pack(side="right", padx=3)
        self.sidebar_open = True
        self.sidebar_btn = self._btn(tb, "Hide Panel \u25b6", self._toggle_sidebar, bg="#1e293b")
        self.sidebar_btn.pack(side="right", padx=(3, 8))

        # ================= BODY =================
        self.body = tk.Frame(self.root, bg=self.C_BG)
        self.body.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        self.body.columnconfigure(0, weight=1)
        self.body.columnconfigure(1, weight=0, minsize=360)
        self.body.rowconfigure(0, weight=1)

        self.left_pane = tk.Frame(self.body, bg=self.C_BG)
        self.left_pane.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        left = self.left_pane
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=0)
        left.rowconfigure(1, weight=1)

        # ---- Telemetry tiles card
        tcard, tbody, thdr = self._card(left, "Live Star Citizen Telemetry", self.C_ACCENT)
        tcard.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
        self.state_badge = tk.Label(thdr, text="OFFLINE", bg="#3f1d1d", fg=self.C_RED, font=("Segoe UI", 8, "bold"), padx=6, pady=1)
        self.state_badge.pack(side="right")
        self.frames_lbl = tk.Label(thdr, text="0 frames", bg=self.C_CARD, fg=self.C_MUTED, font=("Segoe UI", 8))
        self.frames_lbl.pack(side="right", padx=6)

        self._tiles: Dict[str, Tuple[tk.Label, tk.Label]] = {}
        tile_defs = [
            ("actor", "ACTOR"), ("ship", "SHIP"), ("mm", "MASTER MODE"), ("qt", "QUANTUM"),
            ("speed", "SPEED"), ("g", "G-FORCE"), ("boost", "BOOST"), ("shields", "SHIELDS"),
            ("gear", "GEAR / LANDED"), ("ann", "ALERTS"), ("ffb", "SC FFB"), ("vitals", "VITALS"),
        ]
        for i, (key, cap) in enumerate(tile_defs):
            r, c = divmod(i, 4)
            tile = tk.Frame(tbody, bg=self.C_CARD2, padx=8, pady=5)
            tile.grid(row=r, column=c, sticky="nsew", padx=3, pady=3)
            tk.Label(tile, text=cap, bg=self.C_CARD2, fg=self.C_MUTED, font=("Segoe UI", 7, "bold")).pack(anchor="w")
            val = tk.Label(tile, text="--", bg=self.C_CARD2, fg=self.C_TEXT, font=("Segoe UI", 10, "bold"), anchor="w")
            val.pack(anchor="w", fill="x")
            sub = tk.Label(tile, text="", bg=self.C_CARD2, fg=self.C_MUTED, font=("Segoe UI", 7), anchor="w")
            sub.pack(anchor="w", fill="x")
            self._tiles[key] = (val, sub)
        for c in range(4):
            tbody.columnconfigure(c, weight=1, uniform="tiles")

        # ---- Dual-Motor Haptics Output card
        hcard, hbody, hhdr = self._card(left, "Dual-Motor Haptics Output (Stock USB 0x21)", self.C_M2)
        hcard.grid(row=1, column=0, sticky="nsew")
        self.engine_badge = tk.Label(
            hhdr,
            text="CURVE PROFILES V2" if self.use_v2_profiles else "SYNTH + SHIP PROFILES",
            bg="#1e293b", fg=self.C_ACCENT, font=("Consolas", 8, "bold"), padx=6, pady=1,
        )
        self.engine_badge.pack(side="right")

        self._motor_bars: Dict[int, Tuple[tk.Canvas, tk.Label]] = {}
        for mid, name, col in [(1, "M1  BASE  (Large ERM, TIM5 0..250)", self.C_M1), (2, "M2  GRIP  (Small ERM, CH58x 0..254)", self.C_M2)]:
            row = tk.Frame(hbody, bg=self.C_CARD)
            row.pack(fill="x", pady=(6, 8))
            top_r = tk.Frame(row, bg=self.C_CARD)
            top_r.pack(fill="x")
            tk.Label(top_r, text=name, bg=self.C_CARD, fg=col, font=("Segoe UI", 9, "bold")).pack(side="left")
            val = tk.Label(top_r, text="PWM 0  \u2022  0%", bg=self.C_CARD, fg=self.C_TEXT, font=("Consolas", 9, "bold"))
            val.pack(side="right")
            cv = tk.Canvas(row, height=22, bg=self.C_CARD2, highlightthickness=0)
            cv.pack(fill="x", pady=(4, 0))
            self._motor_bars[mid] = (cv, val)

        self.reason_lbl = tk.Label(hbody, text="Active Event: idle", bg=self.C_CARD, fg=self.C_ACCENT, font=("Segoe UI", 9, "bold"), anchor="w")
        self.reason_lbl.pack(fill="x", pady=(2, 8))

        # Ship Haptic Profile Switcher
        prof_row = tk.Frame(hbody, bg=self.C_CARD)
        prof_row.pack(fill="x", pady=(0, 4))
        tk.Label(prof_row, text="Ship Profile", bg=self.C_CARD, fg=self.C_ACCENT, font=("Segoe UI", 9, "bold"), width=11, anchor="w").pack(side="left")
        prof_choices = ["Auto (by Ship)"] + list(self.sc_rumble.profiles.keys())
        init_prof = "Auto (by Ship)" if self.sc_rumble.profile_mode == "auto" else self.sc_rumble.manual_profile_name
        self.haptic_profile_var = tk.StringVar(value=init_prof)
        self.haptic_profile_cb = ttk.Combobox(prof_row, textvariable=self.haptic_profile_var, values=prof_choices, state="readonly", width=32)
        self.haptic_profile_cb.pack(side="left", fill="x", expand=True)
        self.haptic_profile_cb.bind("<<ComboboxSelected>>", self._on_haptic_profile_change)

        self.haptic_prof_lbl = tk.Label(hbody, text=f"Active Profile: {self.sc_rumble.active_profile_label}", bg=self.C_CARD, fg=self.C_MUTED, font=("Segoe UI", 8), anchor="w")
        self.haptic_prof_lbl.pack(fill="x", pady=(0, 10))

        gain_box = tk.Frame(hbody, bg=self.C_CARD)
        gain_box.pack(fill="x", side="bottom")
        self.master_gain_var = tk.IntVar(value=int(self.settings["master_gain_pct"]))
        self.m1_gain_var = tk.IntVar(value=int(self.settings["m1_gain_pct"]))
        self.m2_gain_var = tk.IntVar(value=int(self.settings["m2_gain_pct"]))
        for r, (lbl, var, attr, col) in enumerate([
            ("Master Gain", self.master_gain_var, "master_gain", self.C_TEXT),
            ("M1 Base", self.m1_gain_var, "m1_gain", self.C_M1),
            ("M2 Grip", self.m2_gain_var, "m2_gain", self.C_M2),
        ]):
            tk.Label(gain_box, text=lbl, bg=self.C_CARD, fg=col, font=("Segoe UI", 8, "bold"), width=11, anchor="w").grid(row=r, column=0, sticky="w", pady=3)
            self._make_slider(
                gain_box, var, 0, 100, col, "%",
                lambda v, a=attr: self._on_gain_change(a, int(v)),
            ).grid(row=r, column=1, sticky="ew", pady=3)
        gain_box.columnconfigure(1, weight=1)

        # ================= RIGHT SIDEBAR =================
        self.sidebar_nb = ttk.Notebook(self.body, width=360)
        self.sidebar_nb.grid(row=0, column=1, sticky="nsew")
        tab_mock = tk.Frame(self.sidebar_nb, bg=self.C_CARD)
        tab_keys = tk.Frame(self.sidebar_nb, bg=self.C_CARD)
        self.sidebar_nb.add(tab_mock, text="  Mock Events  ")
        self.sidebar_nb.add(tab_keys, text="  SC Keybinds  ")

        # ---- Mock events grouped
        mf = tk.Frame(tab_mock, bg=self.C_CARD, padx=10, pady=8)
        mf.pack(fill="both", expand=True)
        groups = [
            ("COMBAT", "#f43f5e", [
                ("Gunfire", self._mock_gunfire), ("Shield Hit", self._mock_hit),
                ("Hull Hit", self._mock_hull_hit), ("Stick Shaker", self._mock_shaker),
            ]),
            ("FLIGHT & SHIP", "#38bdf8", [
                ("Boost", self._mock_boost), ("Gear Cycle", self._mock_gear),
                ("Land / Takeoff", self._mock_landed), ("Engines On/Off", self._mock_engines),
                ("Missile Lock", self._mock_missile), ("Quantum Jump", lambda: self._set_mm(1, 4)),
            ]),
            ("MASTER MODE", "#a78bfa", [
                ("SCM", lambda: self._set_mm(2, 1)), ("NAV", lambda: self._set_mm(1, 1)),
                ("STEALTH", lambda: self._set_mm(3, 1)),
            ]),
            ("ACTOR STATE", "#4ade80", [
                ("On-Foot / Seated", self._mock_onfoot), ("Low Vitals", self._mock_low_vitals),
            ]),
        ]
        for gname, gcol, items in groups:
            gh = tk.Frame(mf, bg=self.C_CARD)
            gh.pack(fill="x", pady=(6, 3))
            tk.Frame(gh, bg=gcol, width=3, height=12).pack(side="left", padx=(0, 6))
            tk.Label(gh, text=gname, bg=self.C_CARD, fg=self.C_MUTED, font=("Segoe UI", 7, "bold")).pack(side="left")
            grid = tk.Frame(mf, bg=self.C_CARD)
            grid.pack(fill="x")
            ncols = 3 if len(items) % 3 == 0 else 2
            for i, (lbl, fn) in enumerate(items):
                r, c = divmod(i, ncols)
                self._btn(
                    grid, lbl, fn, bg=self.C_CARD2, fg=self.C_TEXT, pady=6,
                    font=("Segoe UI", 8, "bold"),
                ).grid(row=r, column=c, sticky="ew", padx=2, pady=2)
            for c in range(ncols):
                grid.columnconfigure(c, weight=1, uniform=gname)

        gh = tk.Frame(mf, bg=self.C_CARD)
        gh.pack(fill="x", pady=(10, 0))
        tk.Frame(gh, bg="#fbbf24", width=3, height=12).pack(side="left", padx=(0, 6))
        tk.Label(gh, text="G-FORCE", bg=self.C_CARD, fg=self.C_MUTED, font=("Segoe UI", 7, "bold")).pack(side="left")
        self.mock_g_var = tk.DoubleVar(value=1.0)
        self._g_ramp_running = False
        self._g_ramp_t0 = 0.0
        self._make_slider(
            mf, self.mock_g_var, -6.0, 12.0, "#fbbf24", "G",
            lambda v: self._with_mock(lambda s: s.__setitem__("g_force", float(v))),
            step=0.5,
        ).pack(fill="x", pady=(4, 0))
        self.g_ramp_btn = self._btn(mf, "\u25b6 G-Force Ramp (0 \u2192 9 \u2192 12 \u2192 1G)", self._toggle_g_ramp, bg="#92400e", pady=5)
        self.g_ramp_btn.pack(fill="x", pady=(4, 0))
        self._btn(mf, "Clear Alerts / Nominal", self._mock_clear, bg="#334155", pady=6).pack(fill="x", pady=(8, 0))

        # ---- Keybinds tab
        kf = tk.Frame(tab_keys, bg=self.C_CARD, padx=10, pady=8)
        kf.pack(fill="both", expand=True)
        self._btn(kf, "Read SC Keybinds (actionmaps.xml)", self._read_sc_keybinds, bg="#0369a1", pady=6).pack(fill="x")
        self.keybind_status_lbl = tk.Label(
            kf, text="Load actionmaps.xml to inspect VelocityOne button bindings",
            bg=self.C_CARD, fg=self.C_MUTED, font=("Segoe UI", 8), anchor="w", wraplength=330, justify="left",
        )
        self.keybind_status_lbl.pack(fill="x", pady=(6, 6))

        tree_wrap = tk.Frame(kf, bg=self.C_CARD)
        tree_wrap.pack(fill="both", expand=True)
        self.keybind_tree = ttk.Treeview(tree_wrap, columns=("btn", "action", "map"), show="headings", style="Keys.Treeview")
        self.keybind_tree.heading("btn", text="BUTTON")
        self.keybind_tree.heading("action", text="ACTION")
        self.keybind_tree.heading("map", text="MAP")
        self.keybind_tree.column("btn", width=72, anchor="w", stretch=False)
        self.keybind_tree.column("action", width=170, anchor="w")
        self.keybind_tree.column("map", width=90, anchor="w")
        self.keybind_tree.tag_configure("dev", foreground=self.C_ACCENT)
        ksb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.keybind_tree.yview)
        self.keybind_tree.configure(yscrollcommand=ksb.set)
        self.keybind_tree.pack(side="left", fill="both", expand=True)
        ksb.pack(side="right", fill="y")

        # ================= FOOTER =================
        self.footer = tk.Label(self.root, text="Ready (Stock Firmware Direct USB)", bg=self.C_CARD, fg=self.C_MUTED, anchor="w", padx=12, pady=5, font=("Consolas", 8))
        self.footer.pack(fill="x", side="bottom")
        if not bool(self.settings.get("sidebar_open", True)):
            self._toggle_sidebar(save=False)

    def _toggle_sidebar(self, save: bool = True):
        self.sidebar_open = not self.sidebar_open
        if self.sidebar_open:
            self.body.columnconfigure(1, minsize=360)
            self.left_pane.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
            self.sidebar_nb.grid(row=0, column=1, sticky="nsew")
            self.sidebar_btn.config(text="Hide Panel \u25b6")
        else:
            self.sidebar_nb.grid_forget()
            self.body.columnconfigure(1, minsize=0)
            self.left_pane.grid(row=0, column=0, sticky="nsew", padx=(0, 0))
            self.sidebar_btn.config(text="\u25c0 Show Panel")
        if save:
            self._save_settings()

    def _make_slider(self, parent, var, lo: float, hi: float, accent: str, suffix: str, on_change, step: float = 1.0):
        wrap = tk.Frame(parent, bg=self.C_CARD)
        cv = tk.Canvas(wrap, height=24, bg=self.C_CARD, highlightthickness=0, cursor="hand2")
        cv.pack(side="left", fill="x", expand=True)
        lbl = tk.Label(wrap, text="", bg=self.C_CARD, fg=self.C_TEXT, font=("Consolas", 8, "bold"), width=5, anchor="e")
        lbl.pack(side="right", padx=(6, 0))

        def fmt(val):
            return f"{val:.1f}{suffix}" if step < 1.0 else f"{int(round(val))}{suffix}"

        def redraw(_evt=None):
            cv.delete("all")
            w = max(80, cv.winfo_width())
            h = 24
            pad = 9
            cy = h // 2
            val = float(var.get())
            frac = max(0.0, min(1.0, (val - lo) / max(1e-6, hi - lo)))
            tx = int(pad + frac * (w - 2 * pad))
            cv.create_rectangle(pad, cy - 3, w - pad, cy + 3, fill=self.C_CARD2, outline=self.C_BORDER, width=1)
            if tx > pad:
                cv.create_rectangle(pad, cy - 3, tx, cy + 3, fill=accent, outline="")
            cv.create_rectangle(tx - 7, cy - 9, tx + 7, cy + 9, fill="#243044", outline="#94a3b8", width=1)
            cv.create_line(tx, cy - 6, tx, cy + 6, fill="#f8fafc", width=2)
            lbl.config(text=fmt(val))

        def set_from_x(x: int):
            w = max(80, cv.winfo_width())
            pad = 9
            frac = max(0.0, min(1.0, (x - pad) / max(1, w - 2 * pad)))
            raw = lo + frac * (hi - lo)
            snapped = round(raw / step) * step
            snapped = max(lo, min(hi, snapped))
            var.set(snapped if step < 1.0 else int(round(snapped)))
            redraw()
            on_change(var.get())

        cv.bind("<Configure>", redraw)
        cv.bind("<Button-1>", lambda e: set_from_x(e.x))
        cv.bind("<B1-Motion>", lambda e: set_from_x(e.x))
        var.trace_add("write", lambda *_a: redraw())
        redraw()
        return wrap

    def _set_tile(self, key: str, value: str, sub: str = "", color: Optional[str] = None):
        val_lbl, sub_lbl = self._tiles[key]
        val_lbl.config(text=value, fg=color or self.C_TEXT)
        sub_lbl.config(text=sub)

    def _draw_motor_bar(self, mid: int, pwm: int, norm: float):
        cv, val = self._motor_bars[mid]
        col = self.C_M1 if mid == 1 else self.C_M2
        cv.delete("all")
        w = max(50, cv.winfo_width())
        h = 22
        for f in (0.25, 0.5, 0.75):
            x = int(w * f)
            cv.create_line(x, 0, x, h, fill="#2a3446")
        fill_w = int(w * max(0.0, min(1.0, norm)))
        if fill_w > 0:
            cv.create_rectangle(0, 0, fill_w, h, fill=col, outline="")
            cv.create_rectangle(0, 0, fill_w, 5, fill="#ffffff", outline="", stipple="gray25")
        val.config(text=f"PWM {pwm:3d}  \u2022  {int(norm * 100):3d}%")

    # ------------------------------------------------------------------ USB & Engine Actions

    def _connect_usb(self):
        try:
            info = self.hid.connect()
            self.usb_lbl.config(text=f"\u25cf USB HID  {info}", fg=self.C_GREEN)
            log.info(f"Connected VelocityOne Flightstick over USB HID: {info}")
        except Exception as exc:
            self.usb_lbl.config(text="\u25cf USB  Stick offline", fg=self.C_RED)
            log.info(f"USB HID connect failed: {exc}")

    def _on_motor_output_toggle(self):
        self._save_settings()
        if not self.motor_output_var.get():
            self.router.emergency_stop()

    def _stop_motors_now(self):
        self.router.emergency_stop()
        self.footer.config(text="Emergency stop sent: M1=0, M2=0.")

    def _launch_motor_editor(self):
        editor_py = os.path.join(HERE, "motor_editor.py")
        if not os.path.isfile(editor_py):
            return
        exe = sys.executable
        if os.name == "nt" and exe.lower().endswith("python.exe"):
            pw = exe[:-10] + "pythonw.exe"
            if os.path.isfile(pw):
                exe = pw
        try:
            subprocess.Popen([exe, editor_py], cwd=HERE)
        except Exception as exc:
            log.warning(f"Could not launch motor_editor.py: {exc}")

    def _save_settings(self):
        self.settings.update({
            "grpc_host": self.host_var.get().strip() or GRPC_DEFAULT_HOST,
            "grpc_port": int(self.port_var.get()) if self.port_var.get() != 2943 else self.settings.get("grpc_port", GRPC_DEFAULT_PORT),
            "grpc_passphrase": self.passphrase_var.get().strip(),
            "master_gain_pct": int(self.master_gain_var.get()),
            "m1_gain_pct": int(self.m1_gain_var.get()),
            "m2_gain_pct": int(self.m2_gain_var.get()),
            "motor_output_enabled": bool(self.motor_output_var.get()),
            "use_v2_profiles": bool(self.use_v2_profiles),
            "sidebar_open": bool(self.sidebar_open),
        })
        save_bridge_settings(self.settings)

    def _init_v2_engine(self) -> Tuple[int, int]:
        try:
            import sc_core
            rules = sc_core.load_rules()
            motors = sc_core.load_motor_profiles()
            self._v2_engine = sc_core.RuleEngine(rules, [], motors)
            return len(motors), len(rules)
        except Exception as exc:
            log.warning("Curve Profiles v2 engine unavailable (using Synth + Profiles): %s", exc)
            self._v2_engine = None
            return 0, 0

    def _toggle_v2_profiles(self):
        self.use_v2_profiles = not self.use_v2_profiles
        if self.use_v2_profiles and self._v2_engine is None:
            self._init_v2_engine()
            if self._v2_engine is None:
                self.use_v2_profiles = False
        self.router.emergency_stop()
        self._save_settings()
        self.v2_mode_btn.config(
            text="Engine: Curve Profiles (v2)" if self.use_v2_profiles else "Engine: Synth + Profiles",
            bg="#0f766e" if self.use_v2_profiles else "#475569",
        )
        self.engine_badge.config(
            text="CURVE PROFILES V2" if self.use_v2_profiles else "SYNTH + SHIP PROFILES"
        )

    def _reload_profiles(self):
        n_pat, n_mbind = self.sc_rumble.reload()
        n_v2m, n_v2r = self._init_v2_engine()
        if hasattr(self, "haptic_profile_cb"):
            self.haptic_profile_cb["values"] = ["Auto (by Ship)"] + list(self.sc_rumble.profiles.keys())
            cur_sel = "Auto (by Ship)" if self.sc_rumble.profile_mode == "auto" else self.sc_rumble.manual_profile_name
            self.haptic_profile_var.set(cur_sel)
            self.haptic_prof_lbl.config(text=f"Active Profile: {self.sc_rumble.active_profile_label}")
        self.footer.config(
            text=f"Reloaded {n_pat} synth patterns ({n_mbind} SC bindings) + {n_v2m} v2 curve profiles ({n_v2r} rules)."
        )

    def _on_haptic_profile_change(self, _evt=None):
        sel = self.haptic_profile_var.get()
        self.sc_rumble.set_profile_override(sel)
        self.haptic_prof_lbl.config(text=f"Active Profile: {self.sc_rumble.active_profile_label}")

    def _on_gain_change(self, attr: str, pct: int):
        setattr(self.router.tuning, attr, pct / 100.0)
        self._save_settings()

    def _apply_endpoint(self):
        self.telemetry.set_endpoint(
            self.host_var.get(),
            self.port_var.get(),
            passphrase=self.passphrase_var.get(),
        )
        self._save_settings()

    def _toggle_dump(self):
        if self.telemetry._dump_file is not None:
            cnt = self.telemetry.stop_dump()
            self.dump_btn.config(text="\u25cf Start Dump", bg="#334155")
            self.footer.config(text=f"Dump saved: {cnt} frames -> sc_grpc_dump.jsonl")
            log.info(f"DUMP_SAVED frames={cnt} path={DUMP_PATH}")
        else:
            path = self.telemetry.start_dump()
            self.dump_btn.config(text="\u25a0 Stop Dump", bg="#b91c1c")
            self.footer.config(text="Recording gRPC frames...")
            log.info(f"DUMP_STARTED path={path}")

    def _read_sc_keybinds(self):
        path = find_sc_actionmaps()
        if not path:
            path = filedialog.askopenfilename(title="Select Star Citizen actionmaps.xml", filetypes=[("XML", "*.xml")])
        if not path:
            self.keybind_status_lbl.config(text="Cancelled / actionmaps.xml not found", fg=self.C_RED)
            return
        self._load_sc_keybinds_from_path(path, save=True)

    def _load_sc_keybinds_from_path(self, path: str, save: bool = True):
        try:
            devices, bindings = parse_sc_hotas_keybinds(path)
        except Exception as exc:
            self.keybind_status_lbl.config(text=f"Parse error: {exc}", fg=self.C_RED)
            return
        fs_js: Optional[int] = None
        for js_id, prod in devices.items():
            if "flightstick" in prod.lower() or "velocityone" in prod.lower():
                fs_js = js_id
                break
        tree = self.keybind_tree
        tree.delete(*tree.get_children())
        for js_id, prod in sorted(devices.items()):
            if not prod:
                continue
            short = prod.split("{")[0].strip()
            tag = " \u2605" if js_id == fs_js else ""
            tree.insert("", "end", values=(f"js{js_id}", f"{short}{tag}", "device"), tags=("dev",))
        for act, js_num, btn_num, am_name in sorted(bindings, key=lambda b: (b[1], b[2])):
            tree.insert("", "end", values=(f"js{js_num}_b{btn_num}", act.replace("v_", "", 1), am_name.replace("spaceship_", "")))
        self.keybind_status_lbl.config(text=f"\u2714 Loaded {len(bindings)} bindings from actionmaps.xml", fg=self.C_GREEN)
        if save:
            self.settings["actionmaps_path"] = path
            self._save_settings()

    # ------------------------------------------------------------------ Mock SC Server Actions

    def _toggle_mock(self):
        if self.mock_server and self.mock_server.running:
            self.mock_server.stop()
            self.mock_server = None
            self.mock_btn.config(text="\u25b6 Mock SC Server (:2943)", bg="#047857")
            self.host_var.set("127.0.0.1")
            self.port_var.set(2942)
            self._apply_endpoint()
        else:
            self.mock_server = MockGrpcServer("127.0.0.1", 2943)
            self.mock_server.start()
            self.mock_btn.config(text="\u25a0 Stop Mock Server", bg="#b91c1c")
            self.host_var.set("127.0.0.1")
            self.port_var.set(2943)
            self._apply_endpoint()

    def _with_mock(self, fn):
        if not self.mock_server or not self.mock_server.running:
            self._toggle_mock()
        assert self.mock_server is not None
        with self.mock_server._lock:
            fn(self.mock_server.sim)

    def _mock_gunfire(self):
        self._with_mock(lambda s: s.__setitem__("gunfire", 0.9))
        self.root.after(450, lambda: self.mock_server and self._with_mock(lambda s: s.__setitem__("gunfire", 0.0)))

    def _mock_shaker(self):
        self._with_mock(lambda s: s.__setitem__("stick_shaker", 0.85))
        self.root.after(700, lambda: self.mock_server and self._with_mock(lambda s: s.__setitem__("stick_shaker", 0.0)))

    def _mock_hit(self):
        def _do(s):
            s["shield_hit"] = True
            s["shield_level"] = 0.25
        self._with_mock(_do)
        self.root.after(500, lambda: self.mock_server and self._with_mock(lambda s: s.__setitem__("shield_hit", False)))

    def _mock_hull_hit(self):
        def _do(s):
            hp = float(s.get("health", 1.0))
            s["health"] = 1.0 if hp <= 0.2 else round(hp - 0.15, 2)
        self._with_mock(_do)

    def _mock_boost(self):
        self._with_mock(lambda s: s.__setitem__("boost", not s["boost"]))

    def _mock_gear(self):
        def _start(s):
            if s["gear_down"]:
                s["gear_down"] = False
                s["gear_state"] = 4  # RETRACTING
            else:
                s["gear_down"] = True
                s["gear_state"] = 2  # DEPLOYING
        self._with_mock(_start)
        def _finish():
            if self.mock_server:
                self._with_mock(lambda s: s.__setitem__("gear_state", 3 if s["gear_down"] else 1))
        self.root.after(1200, _finish)

    def _mock_landed(self):
        self._with_mock(lambda s: s.__setitem__("landed", not s["landed"]))

    def _mock_engines(self):
        self._with_mock(lambda s: s.__setitem__("engines_on", not s.get("engines_on", True)))

    def _mock_missile(self):
        self._with_mock(lambda s: s.__setitem__("missile_warn", not s["missile_warn"]))

    def _mock_onfoot(self):
        def _do(s):
            s["locomotion"] = 1 if s.get("locomotion", 3) == 3 else 3
            s["actor_health"] = 100.0
            s["thirst"] = 90.0
            s["hunger"] = 90.0
            s["oxygen"] = 100.0
            s["breathable"] = True
        self._with_mock(_do)

    def _mock_low_vitals(self):
        def _do(s):
            s["locomotion"] = 1
            s["actor_health"] = 22.0
            s["thirst"] = 18.0
            s["hunger"] = 35.0
            s["oxygen"] = 18.0
            s["breathable"] = False
        self._with_mock(_do)

    def _set_mm(self, mm: int, qt: int):
        def _do(s):
            s["master_mode"] = mm
            s["qt_state"] = qt
        self._with_mock(_do)

    def _toggle_g_ramp(self):
        if self._g_ramp_running:
            self._g_ramp_running = False
            self.g_ramp_btn.config(text="\u25b6 G-Force Ramp (0 \u2192 9 \u2192 12 \u2192 1G)", bg="#92400e")
            return
        self._g_ramp_running = True
        self._g_ramp_t0 = time.monotonic()
        self.g_ramp_btn.config(text="\u25a0 Stop G-Force Ramp", bg="#b91c1c")
        self._step_g_ramp()

    def _step_g_ramp(self):
        if not self._g_ramp_running:
            return
        dt = time.monotonic() - self._g_ramp_t0
        if dt < 4.5:
            g = round((dt / 4.5) * 9.0, 1)
        elif dt < 7.0:
            g = round(9.0 + ((dt - 4.5) / 2.5) * 3.0, 1)
        elif dt < 8.5:
            g = 12.0
        else:
            self.mock_g_var.set(1.0)
            self._with_mock(lambda s: s.__setitem__("g_force", 1.0))
            self._g_ramp_running = False
            self.g_ramp_btn.config(text="\u25b6 G-Force Ramp (0 \u2192 9 \u2192 12 \u2192 1G)", bg="#92400e")
            return
        self.mock_g_var.set(g)
        self._with_mock(lambda s: s.__setitem__("g_force", float(g)))
        self.root.after(60, self._step_g_ramp)

    def _mock_clear(self):
        def _do(s):
            s["shield_hit"] = False
            s["missile_warn"] = False
            s["shield_level"] = 1.0
            s["health"] = 1.0
            s["engines_on"] = True
            s["gunfire"] = 0.0
            s["stick_shaker"] = 0.0
            s["boost"] = False
            s["prox_warn"] = False
            s["locomotion"] = 3
            s["actor_health"] = 100.0
            s["thirst"] = 90.0
            s["hunger"] = 90.0
            s["oxygen"] = 100.0
            s["breathable"] = True
            s["qt_state"] = 1
            s["g_force"] = 1.0
        self.mock_g_var.set(1.0)
        self._with_mock(_do)

    # ------------------------------------------------------------------ 30 Hz Main Loop

    def _drain_ui_messages(self):
        while True:
            try:
                _target, text = self._ui_messages.get_nowait()
            except queue.Empty:
                return
            body = text.replace("gRPC:", "").strip()
            short = body if len(body) <= 20 else body[:17] + "..."
            col = self.C_GREEN if "Streaming" in text else (self.C_AMBER if "Waiting" in text or "Connecting" in text else self.C_ACCENT)
            self.grpc_lbl.config(text=f"\u25cf gRPC  {short}", fg=col)

    def _tick(self):
        self._drain_ui_messages()
        now = time.monotonic()

        # Auto-reconnect USB every 2.5 s when unplugged
        if not self.hid.connected and (now - self._last_usb_poll) >= 2.5:
            self._last_usb_poll = now
            try:
                info = self.hid.connect()
                self.usb_lbl.config(text=f"\u25cf USB HID  {info}", fg=self.C_GREEN)
            except Exception:
                self.usb_lbl.config(text="\u25cf USB  Stick offline", fg=self.C_RED)

        stick = self.hid.read_latest_state() or StickState()
        snap = self.telemetry.get_snapshot()
        motor_out_on = bool(self.motor_output_var.get())

        if self.use_v2_profiles and self._v2_engine is not None:
            if self.telemetry.connected and (now - self.telemetry.last_rx) <= 2.0:
                _leds, (v2_m1, v2_m2), v2_rules = self._v2_engine.step(snap, now_ms=now * 1000.0)
                r_by_id = {r["id"]: r for r in self._v2_engine.rules}
                mot_names = [
                    str((r_by_id.get(rid) or {}).get("name", rid)).replace("Motor: ", "").strip()
                    for rid in v2_rules
                    if (r_by_id.get(rid) or {}).get("actions", {}).get("motor_profile_id")
                ]
                m1_norm = max(0.0, min(1.0, v2_m1 / 100.0))
                m2_norm = max(0.0, min(1.0, v2_m2 / 100.0))
                self.sc_rumble.active_reason = " \u2022 ".join(mot_names) if (mot_names and (m1_norm > 0 or m2_norm > 0)) else "idle"
            else:
                m1_norm, m2_norm = 0.0, 0.0
                self.sc_rumble.active_reason = "offline"

            if motor_out_on:
                m1_pwm, m2_pwm = self.router.apply_levels(m1_norm, m2_norm, now)
            else:
                if self.router.last_m1_pwm != 0 or self.router.last_m2_pwm != 0:
                    self.router.emergency_stop()
                self.router.last_m1_norm = m1_norm
                self.router.last_m2_norm = m2_norm
                m1_pwm = self.router.tuning.map_pwm(1, m1_norm)
                m2_pwm = self.router.tuning.map_pwm(2, m2_norm)
        else:
            if motor_out_on:
                m1_pwm, m2_pwm = self.router.update(stick, now)
            else:
                if self.router.last_m1_pwm != 0 or self.router.last_m2_pwm != 0:
                    self.router.emergency_stop()
                s1, s2 = self.sc_rumble.evaluate(stick, now)
                self.router.last_m1_norm = s1
                self.router.last_m2_norm = s2
                m1_pwm = self.router.tuning.map_pwm(1, s1)
                m2_pwm = self.router.tuning.map_pwm(2, s2)

        cur_pwm_state = (m1_pwm, m2_pwm, self.sc_rumble.active_reason)
        if cur_pwm_state != self._prev_logged_pwm:
            log.info(f"PWM M1={m1_pwm} M2={m2_pwm} reason={self.sc_rumble.active_reason}")
            self._prev_logged_pwm = cur_pwm_state

        # Update telemetry tiles
        veh = (snap.get("vehicle") or {}).get("state") or {}
        ffb = snap.get("force_feedback") or {}
        inst = (veh.get("flight") or {}).get("instruments") or {}
        ann = veh.get("annunciators") or {}
        boost_info = inst.get("boost") or {}
        eff_mm = (veh.get("master_mode") or {}).get("mode")
        if not eff_mm:
            if str(ann.get("qdrv", "OFF")) != "OFF" and str(ann.get("shld", "OFF")) == "OFF":
                eff_mm = "NAVIGATION (ann)"
            elif str(ann.get("shld", "OFF")) != "OFF" or str(ann.get("wpn", "OFF")) != "OFF":
                eff_mm = "SCM (ann)"
            else:
                eff_mm = "--"
        eff_qt = (veh.get("quantum_travel") or {}).get("state") or ("IDLE" if str(ann.get("qdrv", "OFF")) != "OFF" else "OFF")
        actor_obj = snap.get("actor") or {}
        actor_state = actor_obj.get("state") or {}
        locomotion = str(actor_state.get("locomotion", "--"))
        flight_st = (veh.get("flight") or {}).get("state") or {}
        connected = self.telemetry.connected

        if connected:
            self.state_badge.config(text="STREAMING", bg="#14361f", fg=self.C_GREEN)
        else:
            self.state_badge.config(text="OFFLINE", bg="#3f1d1d", fg=self.C_RED)
        self.frames_lbl.config(text=f"{self.telemetry.frame_count} frames")

        self._set_tile("actor", locomotion, str(actor_state.get("crew_role", "")) + (f"  \u2022  {actor_state.get('operator_mode')}" if actor_state.get("operator_mode") else ""))
        ship_name = str(veh.get("name", "--"))
        self._set_tile("ship", ship_name.split("_")[1] if "_" in ship_name else ship_name, ship_name.split("_")[0] if "_" in ship_name else "")
        mm_col = {"SCM": self.C_GREEN, "NAVIGATION": self.C_ACCENT, "STEALTH": "#a78bfa"}.get(str(eff_mm).split(" ")[0], self.C_TEXT)
        self._set_tile("mm", str(eff_mm).replace("NAVIGATION", "NAV"), "", mm_col)
        qt_obj = veh.get("quantum_travel") or {}
        qt_spl_pct = int(round(float(qt_obj.get("spool_ratio", 0.0) or 0.0) * 100.0))
        qt_cal_pct = int(round(float(qt_obj.get("calibration_ratio", 0.0) or 0.0) * 100.0))
        self._set_tile(
            "qt", str(eff_qt), f"spl {qt_spl_pct}% cal {qt_cal_pct}%",
            self.C_ACCENT if (str(eff_qt) not in ("OFF", "IDLE", "--") or qt_spl_pct > 0 or qt_cal_pct > 0) else None,
        )
        self._set_tile("speed", f"{float(inst.get('speed', 0.0) or 0.0):.0f} m/s")
        g_now = float((inst.get("g_meter") or {}).get("current", 0.0) or 0.0)
        g_sub = "latched" if self.sc_rumble._g_latched else ""
        g_col = self.C_RED if (g_now <= -2.5 or g_now >= 7.0) else (self.C_AMBER if g_now >= 4.0 else None)
        self._set_tile("g", f"{g_now:.1f} G", g_sub, g_col)
        b_out = float(boost_info.get("output", 0.0) or 0.0)
        self._set_tile(
            "boost", f"{b_out * 100:.0f}%",
            f"res {float(boost_info.get('reserves', 0.0) or 0.0) * 100:.0f}%" + ("  CRIT" if boost_info.get("critical") else ""),
            self.C_AMBER if b_out > 0.05 else None,
        )
        sh = float((veh.get("shields") or {}).get("level", 0.0) or 0.0)
        sh_pct = sh * 100.0 if sh <= 1.0 else sh
        self._set_tile("shields", f"{sh_pct:.0f}%" if veh else "--", "", self.C_RED if veh and sh_pct <= 25 else (self.C_AMBER if veh and sh_pct < 99.5 else None))
        self._set_tile("gear", str(flight_st.get("gear", "--")), "LANDED" if flight_st.get("is_landed") else "")
        alerts = [k.upper() for k in ("hit", "misl", "prox") if str(ann.get(k, "OFF")) not in ("", "OFF", "NOMINAL", "NONE", "UNSPECIFIED")]
        self._set_tile("ann", " ".join(alerts) if alerts else "Nominal", "", self.C_RED if alerts else (self.C_GREEN if veh else None))
        self._set_tile("ffb", f"gun {float(ffb.get('gunfire', 0.0) or 0.0):.2f}", f"shaker {float(ffb.get('stick_shaker', 0.0) or 0.0):.2f}")
        vitals = actor_obj.get("vitals") or {}
        if vitals:
            def _g(k):
                g = vitals.get(k) or {}
                cur = float(g.get("current", 0.0) or 0.0)
                mx = float(g.get("max", 100.0) or 100.0)
                return max(0.0, min(100.0, (cur / mx) * 100.0)) if mx > 0.0 else cur
            hp = _g("health")
            self._set_tile(
                "vitals", f"HP {hp:.0f}%", f"O2 {_g('oxygen'):.0f}%  Th {_g('thirst'):.0f}%  Hu {_g('hunger'):.0f}%",
                self.C_RED if hp <= 25 else (self.C_AMBER if hp <= 50 else self.C_GREEN),
            )
        else:
            self._set_tile("vitals", "--", "")

        # Update motor bars & profile status
        self._draw_motor_bar(1, m1_pwm, self.router.last_m1_norm)
        self._draw_motor_bar(2, m2_pwm, self.router.last_m2_norm)
        self.reason_lbl.config(text=f"Active Event: {self.sc_rumble.active_reason}")
        if hasattr(self, "haptic_prof_lbl"):
            self.haptic_prof_lbl.config(text=f"Active Profile: {self.sc_rumble.active_profile_label}")

        usb_tag = "USB: READY" if self.hid.connected else "USB: OFFLINE"
        out_tag = "MOTORS: LIVE" if motor_out_on else "MOTORS: MUTED"
        eng_tag = "V2 Curves" if self.use_v2_profiles else "Synth+Profiles"
        self.footer.config(
            text=f"gRPC {'STREAMING' if connected else 'WAITING'}   |   {usb_tag}   |   {out_tag}   |   "
                 f"M1 {m1_pwm:3d}  M2 {m2_pwm:3d}   |   Engine: {eng_tag}"
        )
        self.root.after(33, self._tick)

    def on_close(self):
        self._save_settings()
        self.telemetry.stop_dump()
        if self.mock_server:
            self.mock_server.stop()
        self.telemetry.shutdown()
        self.router.emergency_stop()
        self.hid.close()
        self.root.destroy()


def main():
    hide_console_window()
    root = tk.Tk()
    app = ScGrpcBridgeApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
