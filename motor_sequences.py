#!/usr/bin/env python3
"""motor_sequences.py - Dual-Motor Haptic Synth Engine, Pattern Library & SC Bindings.

Designed for VelocityOne Flightstick USB HID Report ID 3 cmd 0x21:
  - Motor 1 (Base): Large ERM, low-frequency body (~25-65 Hz), min-start ~30%
  - Motor 2 (Grip): Small ERM, high-frequency detail (~90-200 Hz), comfort cap ~55%

Supports:
  1. Research "synth" patterns (22 dual-motor space-sim formulas with 1st-order
     crossover split, roughness, fatigue guard, gate/gamma/min-start/max-cap,
     and ERM inertia modeling).
  2. Legacy macro shapes (kick_fade, pulse, tap, ramp_up, burst, constant, custom_points).
  3. Ship Style x Size profiles (Overall, Cargo, Industrial, Combat, Military x
     Light, Medium, Large) + user-saved custom profiles + SC ship auto-detection.
  4. Persistence in SC_gRPC/motor_sequences.json & SC_gRPC/sc_motor_bindings.json.
"""

import copy
import json
import math
import os
from typing import Callable, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
SEQUENCES_PATH = os.path.join(HERE, "motor_sequences.json")
BINDINGS_PATH = os.path.join(HERE, "sc_motor_bindings.json")

TWO_PI = math.pi * 2.0

PATTERN_SHAPES = (
    "synth",
    "kick_fade",
    "pulse",
    "tap",
    "ramp_up",
    "burst",
    "constant",
    "custom_points",
)

SHAPE_LABELS = {
    "synth": "Dual-Motor Synth (Research DSP)",
    "kick_fade": "Kick + Fade (Ignition Punch)",
    "pulse": "Pulse / Heartbeat (Rhythmic)",
    "tap": "Tap (Crisp Tactile Tick)",
    "ramp_up": "Ramp Up (Build Intensity)",
    "burst": "Rapid Burst (Ballistic Rattle)",
    "constant": "Constant (Steady Drive)",
    "custom_points": "Custom Points (Graph Edit)",
}

MOTOR_TARGETS = ("both", "m1", "m2")
REPEAT_MODES = ("off", "count", "duration", "continuous")

# ---------------------------------------------------------------------------
# Synth Sliders, Ship Profiles & Auto-Detection
# ---------------------------------------------------------------------------

# (key, label, min, max, default, unit)
SYNTH_SLIDER_SPECS: List[Tuple[str, str, int, int, int, str]] = [
    ("int", "Intensity", 0, 100, 80, "%"),
    ("gb", "Base gain", 0, 150, 100, "%"),
    ("gh", "Handle gain", 0, 150, 100, "%"),
    ("fc", "Crossover", 1, 30, 6, "Hz"),
    ("tk", "Pulse length", 25, 300, 100, "%"),
    ("msb", "Base min-start", 0, 50, 30, "%"),
    ("msh", "Handle min-start", 0, 40, 12, "%"),
    ("mxb", "Base max", 30, 100, 100, "%"),
    ("mxh", "Handle max cap", 20, 100, 55, "%"),
    ("gt", "Gate (off below)", 0, 25, 8, "%"),
    ("gm", "Response gamma", 50, 200, 100, "/100"),
    ("ib", "Base inertia", 20, 300, 120, "ms"),
    ("ih", "Handle inertia", 5, 120, 35, "ms"),
    ("dl", "Handle delay", -50, 50, 0, "ms"),
    ("fg", "Fatigue guard", 0, 100, 40, "%"),
    ("ts", "Time scale", 50, 250, 100, "%"),
    ("rg", "Roughness", 0, 100, 0, "%"),
]

DEFAULT_SYNTH_PARAMS: Dict[str, int] = {k: v for k, _l, _a, _b, v, _u in SYNTH_SLIDER_SPECS}

SHIP_STYLES = ("Overall", "Cargo", "Industrial", "Combat", "Military", "Custom")
SHIP_SIZES = ("Light", "Medium", "Large")

SIZE_MODIFIERS: Dict[str, Dict[str, float]] = {
    "Light": {"gb": 0.80, "gh": 1.00, "ib": 0.60, "ih": 0.70, "tk": 0.70, "ts": 0.70, "fc": 1.40},
    "Medium": {},
    "Large": {"gb": 1.25, "gh": 0.80, "ib": 1.60, "ih": 1.30, "tk": 1.50, "ts": 1.50, "fc": 0.60},
}

STYLE_MODIFIERS: Dict[str, Optional[Dict[str, float]]] = {
    "Overall": {"rg": 0},
    "Cargo": {"gb": 1.10, "gh": 0.60, "ib": 1.20, "tk": 1.20, "rg": 0},
    "Industrial": {"gh": 1.00, "tk": 1.10, "rg": 50},
    "Combat": {"gh": 1.05, "ib": 0.80, "ih": 0.80, "tk": 0.80, "rg": 15},
    "Military": {"gh": 0.90, "ib": 0.90, "tk": 0.70, "rg": 5},
    "Custom": None,
}

STYLE_DESCRIPTIONS: Dict[str, str] = {
    "Overall": "Balanced all-rounder feel (Drake Cutter / general ships).",
    "Cargo": "Heavy, slow, smooth (Base +10%, Handle -40%, longer pulses).",
    "Industrial": "Gritty and rattling (50% roughness, +10% pulses).",
    "Combat": "Snappy and responsive (Handle +5%, -20% inertia/pulses).",
    "Military": "Tight and disciplined (-30% pulses, -10% handle/inertia).",
    "Custom": "Manual slider settings.",
}

# Known Star Citizen ship -> (style, size, display_label)
SHIP_PROFILE_RULES: List[Tuple[Tuple[str, ...], str, str, str]] = [
    # Featured light ship presets
    (("golem",), "Cargo", "Light", "Golem OX (Light Cargo)"),
    (("fortune",), "Industrial", "Light", "MISC Fortune (Light Industrial)"),
    (("cutter",), "Overall", "Light", "Drake Cutter (Light Overall)"),
    # Common SC ships (helpful fallbacks when flying rentals/other ships)
    (("gladius", "arrow", "blade", "buccaneer", "hawk", "talon", "mustang_delta"), "Military", "Light", "Light Military Fighter"),
    (("hornet", "f7", "sabre", "f8", "vanguard", "eclipse", "retaliator", "perseus", "polaris", "idris"), "Military", "Medium", "Military Combat"),
    (("avenger", "325a", "scorpius", "hurricane", "ares", "banu_defender", "santok"), "Combat", "Light", "Combat Fighter"),
    (("cutlass", "corsair", "constellation_andromeda", "redeemer"), "Combat", "Medium", "Medium Combat"),
    (("vulture", "prospector", "srv"), "Industrial", "Light", "Light Industrial"),
    (("mole", "vulcan", "crucible"), "Industrial", "Medium", "Medium Industrial"),
    (("reclaimer", "orion", "arrastra", "pioneer"), "Industrial", "Large", "Large Industrial"),
    (("hull_a", "nomad", "titan", "pisces", "aurora"), "Cargo", "Light", "Light Cargo"),
    (("hull_b", "freelancer", "raft", "zeus_cl", "c1_spirit", "taurus", "msr", "star_runner"), "Cargo", "Medium", "Medium Cargo"),
    (("hull_c", "hull_d", "hull_e", "caterpillar", "c2", "m2", "a2", "hercules", "ironclad", "starlancer"), "Cargo", "Large", "Large Cargo"),
]


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return hi if x > hi else (lo if x < lo else x)


def compute_profile_params(
    style: str = "Overall",
    size: str = "Medium",
    base: Optional[Dict[str, int]] = None,
) -> Dict[str, int]:
    """Compute synth parameters for a given Ship Style and Size."""
    out = dict(DEFAULT_SYNTH_PARAMS if base is None else base)
    st = STYLE_MODIFIERS.get(style)
    sz = SIZE_MODIFIERS.get(size, {})
    if st is None:
        return out
    for k, _lbl, lo, hi, default_v, _u in SYNTH_SLIDER_SPECS:
        if k == "rg":
            out[k] = int(_clamp(st.get("rg", 0), lo, hi))
        else:
            mult = float(sz.get(k, 1.0)) * float(st.get(k, 1.0))
            out[k] = int(_clamp(round(default_v * mult), lo, hi))
    return out


def detect_ship_profile(ship_name: str, class_name: str = "") -> Tuple[str, str, str]:
    """Return (style, size, label) auto-detected from SC vehicle.state.name/class_name."""
    hay = f"{ship_name or ''} {class_name or ''}".lower()
    if not hay.strip():
        return "Overall", "Medium", "Default (Medium Overall)"
    for tokens, style, size, label in SHIP_PROFILE_RULES:
        for tok in tokens:
            if tok in hay:
                return style, size, label
    return "Overall", "Medium", f"{ship_name or 'Unknown'} (Medium Overall)"


def default_profiles() -> Dict[str, dict]:
    """Built-in named profiles (featured ship presets + research presets)."""
    return {
        "Golem OX (Light Cargo)": {
            "style": "Cargo", "size": "Light",
            "params": compute_profile_params("Cargo", "Light"),
        },
        "MISC Fortune (Light Industrial)": {
            "style": "Industrial", "size": "Light",
            "params": compute_profile_params("Industrial", "Light"),
        },
        "Drake Cutter (Light Overall)": {
            "style": "Overall", "size": "Light",
            "params": compute_profile_params("Overall", "Light"),
        },
        "Light Combat": {
            "style": "Combat", "size": "Light",
            "params": compute_profile_params("Combat", "Light"),
        },
        "Light Military": {
            "style": "Military", "size": "Light",
            "params": compute_profile_params("Military", "Light"),
        },
        "Medium Balanced": {
            "style": "Overall", "size": "Medium",
            "params": compute_profile_params("Overall", "Medium"),
        },
        "Large Cargo": {
            "style": "Cargo", "size": "Large",
            "params": compute_profile_params("Cargo", "Large"),
        },
    }


# ---------------------------------------------------------------------------
# 22 Research Synth Formulas (ported directly from dual-motor-stick-haptics.html)
# ---------------------------------------------------------------------------

def _ex(t: float, k: float) -> float:
    if t < 0.0:
        return 0.0
    return math.exp(-t / max(1e-4, k))


def _th(t: float, t0: float, a: float, k: float) -> float:
    if t < t0:
        return 0.0
    return a * math.exp(-(t - t0) / max(1e-4, k))


def _bx(t: float, a: float, b: float, r: float = 0.1) -> float:
    return _clamp((t - a) / r) * _clamp((b - t) / r)


def _ri(t: float, f: float, d: float) -> float:
    return 1.0 - d + d * math.sin(TWO_PI * f * t)


def _rnz(t: float) -> float:
    x = math.sin(math.floor(t * 30.0) * 12.9898) * 43758.5453
    return x - math.floor(x)


# Precomputed accelerating missile lock tick timestamps
_LOCK_TICKS: List[float] = []
_t_acc, _i_acc = 0.0, 0.4
for _ in range(10):
    _LOCK_TICKS.append(_t_acc)
    _i_acc *= 0.8
    _t_acc += _i_acc


def _fn_high_g(t: float, _k: float) -> float:
    return (_clamp((t - 2.0) / 6.0) ** 1.4) * (0.78 + 0.22 * math.sin(TWO_PI * 9.0 * t))


def _fn_afterburner(t: float, k: float) -> float:
    core = max(0.9 * _ex(t, 0.06 * k), 0.55 * (1.0 - _ex(t, 0.4)))
    crackle = 0.82 + 0.18 * math.sin(TWO_PI * 16.0 * t)
    tail = 1.0 if t < 2.8 else _ex(t - 2.8, 0.15)
    return core * crackle * tail


def _fn_boost_dash(t: float, _k: float) -> float:
    if t < 0.6:
        return math.sin(math.pi * 0.5 * t / 0.6)
    if t < 1.1:
        return 1.0
    return _ex(t - 1.1, 0.1)


def _fn_gatling(t: float, k: float) -> float:
    # 12 Hz rate-capped pulse train (respects M2 ~75 ms UART5 cadence)
    return 0.9 * _ex(t % 0.085, 0.016 * k) if t < 0.8 else 0.0


def _fn_laser_pulse(t: float, k: float) -> float:
    return 0.85 * _ex(t, 0.06 * k)


def _fn_laser_beam(t: float, _k: float) -> float:
    if t < 1.4:
        return (0.45 + 0.10 * math.sin(TWO_PI * 5.0 * t)) * (1.0 - _ex(t, 0.05))
    return _ex(t - 1.4, 0.04) * 0.4


def _fn_heavy_cannon(t: float, k: float) -> float:
    return _clamp(_ex(t, 0.10 * k) + (0.35 * _ex(t - 0.2, 0.08 * k) if t > 0.2 else 0.0))


def _fn_missile_launch(t: float, k: float) -> float:
    whoosh = 0.0
    if t > 0.1:
        whoosh = 0.7 * ((t - 0.1) / 0.5 if t < 0.6 else _ex(t - 0.6, 0.5))
    return max(_ex(t, 0.06 * k), whoosh)


def _fn_missile_lock(t: float, k: float) -> float:
    m = 0.6 if t > 1.7 else 0.0
    for x in _LOCK_TICKS:
        if t >= x:
            m = max(m, _ex(t - x, 0.03 * k))
    return m


def _fn_hull_hit(t: float, k: float) -> float:
    return _clamp(_ex(t, 0.14 * k) + (0.30 * _ex(t - 0.18, 0.10 * k) if t > 0.18 else 0.0))


def _fn_shield_hit(t: float, k: float) -> float:
    return 0.70 * _ex(t, 0.04 * k)


def _fn_gear_deploy(t: float, k: float) -> float:
    return max(
        _th(t, 0.0, 0.8, 0.05 * k),
        0.35 * _bx(t, 0.3, 2.8) * _ri(t, 12.0, 0.12),
        _th(t, 3.0, 1.0, 0.07 * k),
        _th(t, 3.3, 0.45, 0.03 * k),
    )


def _fn_gear_retract(t: float, k: float) -> float:
    return max(
        _th(t, 0.0, 0.5, 0.04 * k),
        0.40 * _bx(t, 0.3, 2.6) * _ri(t, 12.0, 0.12),
        _th(t, 2.8, 0.9, 0.07 * k),
        _th(t, 3.15, 0.6, 0.05 * k),
    )


def _fn_engine_start(t: float, k: float) -> float:
    c = (0.25 + 0.25 * t / 1.2) * _ri(t, 6.0, 0.3) if t < 1.2 else 0.0
    if t < 1.4:
        sp = 0.0
    elif t < 2.6:
        sp = (0.3 + 0.4 * (t - 1.4) / 1.2) * _ri(t, 14.0, 0.12)
    else:
        sp = (0.35 + 0.35 * _ex(t - 2.6, 0.5)) * _ri(t, 14.0, 0.10)
    return max(c, _th(t, 1.3, 1.0, 0.07 * k), sp)


def _fn_engine_off(t: float, k: float) -> float:
    return max(
        _th(t, 0.0, 0.6, 0.08 * k),
        0.5 * _ex(t, 0.7) * _ri(t, 10.0, 0.15),
        _th(t, 2.2, 0.35, 0.05 * k),
    )


def _fn_mode_nav(t: float, k: float) -> float:
    return max(
        _th(t, 0.0, 0.5, 0.04 * k),
        _th(t, 0.12, 0.35, 0.04 * k),
        0.45 * _bx(t, 0.2, 1.1, 0.4) * _ri(t, 4.0, 0.1),
    )


def _fn_mode_scm(t: float, k: float) -> float:
    return max(
        _th(t, 0.0, 0.9, 0.06 * k),
        _th(t, 0.15, 0.6, 0.03 * k),
        0.30 * _bx(t, 0.4, 0.8, 0.05) * _ri(t, 20.0, 0.3),
    )


def _fn_door_open(t: float, k: float) -> float:
    return max(
        _th(t, 0.0, 0.5, 0.03 * k),
        0.30 * _bx(t, 0.15, 1.9) * _ri(t, 18.0, 0.15),
        _th(t, 2.0, 0.8, 0.08 * k),
    )


def _fn_door_close(t: float, k: float) -> float:
    return max(
        0.30 * _bx(t, 0.0, 1.7) * _ri(t, 18.0, 0.15),
        _th(t, 1.8, 0.9, 0.07 * k),
        _th(t, 2.0, 0.5, 0.03 * k),
        0.15 * _bx(t, 2.0, 2.4, 0.05),
    )


def _fn_quantum_spool_jump(t: float, k: float) -> float:
    p = _clamp(t / 4.0)
    if t < 4.2:
        return (0.1 + 0.8 * (p ** 1.5)) * _ri(t, 3.0 + 12.0 * p, 0.2)
    return _th(t, 4.2, 1.0, 0.12 * k)


def _fn_touchdown(t: float, k: float) -> float:
    return max(
        _th(t, 0.0, 0.95, 0.09 * k),
        _th(t, 0.35, 0.45, 0.08 * k),
        _th(t, 0.60, 0.20, 0.06 * k),
    )


def _fn_overheat_warning(t: float, _k: float) -> float:
    r = 4.0 + 4.0 * _clamp(t / 2.4)
    ph = (t * r) % 1.0
    return 0.6 * (1.0 - ph / 0.25) if ph < 0.25 else 0.0


# formula_key -> (display_name, category, base_duration_s, default_repeat, fn, description)
SYNTH_FORMULAS: Dict[str, Tuple[str, str, float, str, Callable[[float, float], float], str]] = {
    "high_g": ("High-G Strain", "Flight", 8.0, "continuous", _fn_high_g, "Base carrier ramps with G, 9 Hz tremble above ~6 G"),
    "afterburner": ("Afterburner", "Flight", 3.4, "continuous", _fn_afterburner, "Ignition kick + steady roar + 16 Hz crackle"),
    "boost_dash": ("Boost / Dash", "Flight", 1.6, "count", _fn_boost_dash, "0.6 s swell, hold, and release thump"),
    "gatling": ("Gatling", "Weapons", 1.0, "continuous", _fn_gatling, "Rate-capped ballistic pulses + base weight pedestal"),
    "laser_pulse": ("Laser Pulse", "Weapons", 0.4, "count", _fn_laser_pulse, "Short 60 ms crisp handle zap"),
    "laser_beam": ("Laser Beam", "Weapons", 1.6, "continuous", _fn_laser_beam, "Sustained hum with 5 Hz wobble"),
    "heavy_cannon": ("Heavy Cannon", "Weapons", 1.0, "count", _fn_heavy_cannon, "Heavy 100 ms base thump + 200 ms recoil rebound"),
    "missile_launch": ("Missile Launch", "Weapons", 1.8, "count", _fn_missile_launch, "Ignition crack + accelerating whoosh swell"),
    "missile_lock": ("Missile Lock-On", "Weapons", 2.4, "continuous", _fn_missile_lock, "Accelerating handle ticks then solid lock tone"),
    "hull_hit": ("Hull Hit", "Weapons", 0.8, "count", _fn_hull_hit, "Heavy base thud + secondary crunch"),
    "shield_hit": ("Shield Hit", "Weapons", 0.4, "count", _fn_shield_hit, "Bright crisp handle tick (clearly lighter than hull)"),
    "gear_deploy": ("Landing Gear - Deploy", "Systems", 4.0, "count", _fn_gear_deploy, "Unlock thunk, 12 Hz actuator whine, lock thump"),
    "gear_retract": ("Landing Gear - Retract", "Systems", 3.6, "count", _fn_gear_retract, "Unlock tick, 40% actuator whine, heavy lock thump"),
    "engine_start": ("Engine Start", "Systems", 4.0, "count", _fn_engine_start, "Crank wobble, ignition kick, spool to 70%, settle idle"),
    "engine_off": ("Engine Off", "Systems", 3.0, "count", _fn_engine_off, "Cut thump, 0.7 s spin-down, final clunk"),
    "mode_nav": ("Flight Mode - NAV", "Systems", 1.2, "count", _fn_mode_nav, "Soft double tick + gentle 45% swell"),
    "mode_scm": ("Flight Mode - SCM", "Systems", 1.2, "count", _fn_mode_scm, "Hard thunk + sharp snap + brief 20 Hz tremble"),
    "door_open": ("Door - Open", "Systems", 2.4, "count", _fn_door_open, "Latch click, servo whirr, end-stop thud"),
    "door_close": ("Door - Close", "Systems", 2.4, "count", _fn_door_close, "Servo whirr, heavy latch thud, seal hiss"),
    "quantum_spool_jump": ("Quantum Spool + Jump", "Systems", 5.0, "count", _fn_quantum_spool_jump, "Rising 10->90% ramp + accelerating tremble + jump thump"),
    "touchdown": ("Touchdown / Landing", "Systems", 1.2, "count", _fn_touchdown, "Main thump + two damped gear bounces + contact tick"),
    "overheat_warning": ("Overheat Warning", "Systems", 2.4, "continuous", _fn_overheat_warning, "Escalating 4->8 pulses/s handle warning"),
}

# 15-event end-to-end flight test sequence (from research HTML)
TEST_SEQUENCE_IDS: List[str] = [
    "res_engine_start",
    "res_mode_nav",
    "res_gear_retract",
    "res_door_close",
    "res_mode_scm",
    "res_gatling",
    "res_heavy_cannon",
    "res_missile_launch",
    "res_hull_hit",
    "res_overheat_warning",
    "res_quantum_spool_jump",
    "res_gear_deploy",
    "res_door_open",
    "res_touchdown",
    "res_engine_off",
]

# ---------------------------------------------------------------------------
# Star Citizen Motor Event Catalog
# ---------------------------------------------------------------------------

# (event_key, label, default_priority, description)
SC_MOTOR_CATALOG: List[Tuple[str, str, str, str]] = [
    ("engine_start", "Ship: Engine Start", "P1", "Crank wobble + ignition kick when engines power ON"),
    ("engine_off", "Ship: Engine Off", "P1", "Cut thump + spin-down when engines power OFF"),
    ("mode_nav", "Mode: Switch to NAV", "P1", "Soft double tick + gentle swell entering NAV mode"),
    ("mode_scm", "Mode: Switch to SCM", "P1", "Hard thunk + sharp snap entering SCM combat mode"),
    ("mode_stealth", "Mode: Switch to STEALTH", "P1", "Subtle tactile confirmation entering STEALTH mode"),
    ("gear_deploy", "Flight: Gear Deploying", "P1", "Unlock thunk + actuator whine + lock thump (deploy)"),
    ("gear_retract", "Flight: Gear Retracting", "P1", "Unlock tick + actuator whine + lock thump (retract)"),
    ("vtol_moving", "Flight: VTOL Moving", "P1", "Mechanical actuator feedback while VTOL rotates"),
    ("touchdown", "Event: Touchdown (Landed)", "P0", "Main thump + 2 gear bounces when touching down"),
    ("takeoff", "Event: Takeoff (Liftoff)", "P1", "Brief swell + release cue when lifting off"),
    ("boost_active", "Boost: Ignition / Active", "P2", "Boost/afterburner ignition kick or dash swell"),
    ("boost_critical", "Boost: Critical Reserves", "P1", "Warning pulse when boost reserves drop critical"),
    ("g_force", "G-Force: Sustained High-G", "P2", "Uses G-threshold, hysteresis & onset delay"),
    ("gunfire", "Weapon: Gunfire (FFB)", "P2", "Driven by Star Citizen FFB gunfire intensity"),
    ("stick_shaker", "Flight: Stick Shaker / Stall", "P2", "Driven by Star Citizen FFB stick_shaker"),
    ("hull_hit", "Event: Hull Damage Hit", "P0", "Heavy Base thud + crunch when vehicle health drops"),
    ("shield_hit_minor", "Event: Shield Hit (Minor)", "P0", "Bright Handle tick on minor shield hit"),
    ("shield_hit_major", "Event: Shield Hit (Major)", "P0", "Strong dual-motor impact on major shield hit"),
    ("missile_lock", "Warning: Missile Lock", "P1", "Accelerating Handle warning ticks on missile lock"),
    ("overheat_warn", "Warning: Overheat / Thermal", "P1", "Escalating pulse on cooler/weapon/thruster overheat"),
    ("quantum_spool", "Quantum: Spooling / Aligning", "P2", "Rising ramp while QT spools (scaled by spool_ratio)"),
    ("quantum_jump", "Quantum: Jump Engagement", "P1", "Release thump when entering Quantum Travel"),
    ("quantum_travel", "Quantum: Traveling (Cruise)", "P2", "Optional subtle warp hum during QT cruise"),
    # Legacy aliases preserved for backward compatibility
    ("gear_moving", "Legacy: Gear Moving (Any)", "P1", "Fallback if deploy/retract specific bindings disabled"),
    ("landed_cue", "Legacy: Landed/Takeoff (Any)", "P0", "Fallback if touchdown/takeoff bindings disabled"),
    ("master_mode_change", "Legacy: Master Mode (Any)", "P1", "Fallback if NAV/SCM/STEALTH bindings disabled"),
]


# ---------------------------------------------------------------------------
# Pattern Builders & Defaults
# ---------------------------------------------------------------------------

def _pat(
    pat_id: str,
    name: str,
    motors: str = "both",
    m1_pct: int = 70,
    m2_pct: int = 55,
    shape: str = "pulse",
    period_ms: int = 400,
    duty_pct: int = 40,
    repeat_mode: str = "continuous",
    repeat_count: int = 1,
    repeat_ms: int = 1000,
    description: str = "",
) -> dict:
    return {
        "id": pat_id,
        "name": name,
        "description": description,
        "motors": motors,
        "m1_pct": max(0, min(100, int(m1_pct))),
        "m2_pct": max(0, min(100, int(m2_pct))),
        "shape": shape,
        "period_ms": max(40, int(period_ms)),
        "duty_pct": max(5, min(100, int(duty_pct))),
        "repeat_mode": repeat_mode if shape != "constant" or repeat_mode != "off" else "off",
        "repeat_count": max(1, int(repeat_count)),
        "repeat_ms": max(50, int(repeat_ms)),
    }


def make_synth_pattern(
    formula_key: str,
    pat_id: Optional[str] = None,
    name: Optional[str] = None,
    synth_params: Optional[Dict[str, int]] = None,
    use_active_profile: bool = True,
) -> dict:
    meta = SYNTH_FORMULAS[formula_key]
    disp_name, cat, dur_s, def_rep, _fn, desc = meta
    return {
        "id": pat_id or f"res_{formula_key}",
        "name": name or f"Research: {disp_name}",
        "description": desc,
        "category": cat,
        "motors": "both",
        "m1_pct": 100,
        "m2_pct": 100,
        "shape": "synth",
        "synth_formula": formula_key,
        "synth_params": dict(synth_params or DEFAULT_SYNTH_PARAMS),
        "use_active_profile": bool(use_active_profile),
        "period_ms": int(round(dur_s * 1000)),
        "duty_pct": 100,
        "repeat_mode": def_rep,
        "repeat_count": 1,
        "repeat_ms": int(round(dur_s * 1000)),
    }


def research_sequences() -> List[dict]:
    """Return all 22 research-based dual-motor synth presets."""
    return [make_synth_pattern(k) for k in SYNTH_FORMULAS.keys()]


def default_sequences() -> List[dict]:
    legacy = [
        _pat("sc_boost_kick", "SC: Boost Ignition Kick", "m1", 75, 0, "kick_fade", 550, 35, "count", 1,
             description="Punchy 550ms Base kick on boost ignition, then settles silent"),
        _pat("sc_boost_crit_pulse", "SC: Boost Critical Pulse", "both", 55, 45, "pulse", 500, 30, "continuous",
             description="Gentle warning pulse when boost reserves are critical"),
        _pat("sc_gforce_heartbeat", "SC: G-Force Heartbeat", "both", 80, 31, "pulse", 480, 32, "continuous",
             description="Rhythmic Base thump for sustained high-G without numbing your hand"),
        _pat("sc_gunfire_burst", "SC: Gunfire Ballistic Burst", "both", 30, 45, "burst", 140, 55, "continuous",
             description="Crisp ~7 Hz ballistic recoil on Grip M2 + light Base M1"),
        _pat("sc_stick_shaker", "SC: Stick Shaker", "both", 85, 55, "burst", 110, 65, "continuous",
             description="Heavy aerodynamic stall buffet (Handle capped at 55%)"),
        _pat("sc_hit_minor", "SC: Shield Hit Minor", "both", 50, 45, "tap", 180, 55, "count", 1,
             description="Single crisp impact tap on minor shield hit"),
        _pat("sc_hit_major", "SC: Shield Hit Major", "both", 100, 55, "kick_fade", 350, 60, "count", 2,
             description="Heavy double impact punch on major shield hit"),
        _pat("sc_missile_warn", "SC: Missile Lock Pulse", "m2", 0, 55, "tap", 260, 45, "continuous",
             description="Urgent Grip warning tap while missile lock is active"),
        _pat("sc_qt_spool", "SC: Quantum Travel Hum", "m1", 40, 0, "ramp_up", 900, 70, "continuous",
             description="Smooth low-intensity Base spooling swell during Quantum Travel"),
        _pat("sc_gear_cycle", "SC: Landing Gear Cycle", "m1", 60, 0, "tap", 300, 40, "continuous",
             description="Mechanical Base clunk pulse while gear deploys/retracts"),
        _pat("sc_landed_3x", "SC: Touchdown (3x Tap)", "both", 75, 55, "tap", 170, 55, "count", 3,
             description="Three crisp confirmation taps on touchdown/takeoff"),
        _pat("sc_mm_2x", "SC: Master Mode (2x Tap)", "m2", 0, 55, "tap", 240, 55, "count", 2,
             description="Two crisp Grip confirmation taps on Master Mode switch"),
    ]
    return legacy + research_sequences()


def default_bindings() -> dict:
    return {
        "g_force_threshold": 6.5,
        "g_force_hysteresis": 0.4,
        "g_force_onset_ms": 400,
        "ducking_enabled": True,
        "ducking_pct": 40,
        "handle_cap_pct": 55,
        "profile_mode": "auto",        # "auto" | "manual"
        "manual_style": "Overall",
        "manual_size": "Light",
        "manual_profile_name": "Drake Cutter (Light Overall)",
        "g_force_ranges": [
            {"min_g": 6.5, "max_g": 10.5, "pattern_id": "sc_gforce_heartbeat", "enabled": True, "priority": "P2"},
            {"min_g": 10.6, "max_g": 35.0, "pattern_id": "res_high_g", "enabled": True, "priority": "P1"},
        ],
        "events": {
            "engine_start": {"pattern_id": "res_engine_start", "enabled": True, "priority": "P1"},
            "engine_off": {"pattern_id": "res_engine_off", "enabled": True, "priority": "P1"},
            "mode_nav": {"pattern_id": "res_mode_nav", "enabled": True, "priority": "P1"},
            "mode_scm": {"pattern_id": "res_mode_scm", "enabled": True, "priority": "P1"},
            "mode_stealth": {"pattern_id": "res_mode_nav", "enabled": True, "priority": "P1"},
            "gear_deploy": {"pattern_id": "res_gear_deploy", "enabled": True, "priority": "P1"},
            "gear_retract": {"pattern_id": "res_gear_retract", "enabled": True, "priority": "P1"},
            "vtol_moving": {"pattern_id": "res_door_open", "enabled": True, "priority": "P1"},
            "touchdown": {"pattern_id": "res_touchdown", "enabled": True, "priority": "P0"},
            "takeoff": {"pattern_id": "res_boost_dash", "enabled": True, "priority": "P1"},
            "boost_active": {"pattern_id": "res_afterburner", "enabled": True, "priority": "P2"},
            "boost_critical": {"pattern_id": "sc_boost_crit_pulse", "enabled": True, "priority": "P1"},
            "g_force": {"pattern_id": "res_high_g", "enabled": False, "priority": "P2"},
            "gunfire": {"pattern_id": "res_gatling", "enabled": True, "priority": "P2"},
            "stick_shaker": {"pattern_id": "sc_stick_shaker", "enabled": True, "priority": "P2"},
            "hull_hit": {"pattern_id": "res_hull_hit", "enabled": True, "priority": "P0"},
            "shield_hit_minor": {"pattern_id": "res_shield_hit", "enabled": True, "priority": "P0"},
            "shield_hit_major": {"pattern_id": "res_hull_hit", "enabled": True, "priority": "P0"},
            "missile_lock": {"pattern_id": "res_missile_lock", "enabled": True, "priority": "P1"},
            "overheat_warn": {"pattern_id": "res_overheat_warning", "enabled": True, "priority": "P1"},
            "quantum_spool": {"pattern_id": "res_quantum_spool_jump", "enabled": True, "priority": "P2"},
            "quantum_jump": {"pattern_id": "res_boost_dash", "enabled": True, "priority": "P1"},
            "quantum_travel": {"pattern_id": "sc_qt_spool", "enabled": False, "priority": "P2"},
            # Legacy fallbacks disabled when split events are enabled
            "gear_moving": {"pattern_id": "sc_gear_cycle", "enabled": False, "priority": "P1"},
            "landed_cue": {"pattern_id": "sc_landed_3x", "enabled": False, "priority": "P0"},
            "master_mode_change": {"pattern_id": "sc_mm_2x", "enabled": False, "priority": "P1"},
        },
    }


# ---------------------------------------------------------------------------
# Persistence (motor_sequences.json + sc_motor_bindings.json)
# ---------------------------------------------------------------------------

def ensure_research_presets(patterns: List[dict]) -> Tuple[List[dict], bool]:
    """Append any missing research synth presets while preserving all existing patterns."""
    existing_ids = {p.get("id") for p in patterns if isinstance(p, dict)}
    added = False
    for rpat in research_sequences():
        if rpat["id"] not in existing_ids:
            patterns.append(rpat)
            added = True
    return patterns, added


def load_library(path: str = SEQUENCES_PATH) -> dict:
    """Load full motor library: {'version': 2, 'patterns': [...], 'profiles': {...}, 'active_profile': ...}."""
    if not os.path.isfile(path):
        lib = {
            "version": 2,
            "active_profile": "Drake Cutter (Light Overall)",
            "profiles": default_profiles(),
            "patterns": default_sequences(),
        }
        save_library(lib, path)
        return lib

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if isinstance(data, list):
        patterns = data
        profiles = default_profiles()
        active_profile = "Drake Cutter (Light Overall)"
        changed = True
    elif isinstance(data, dict):
        patterns = list(data.get("patterns") or data.get("sequences") or [])
        profiles = default_profiles()
        saved_profs = data.get("profiles")
        if isinstance(saved_profs, dict):
            profiles.update(saved_profs)
        active_profile = str(data.get("active_profile") or "Drake Cutter (Light Overall)")
        changed = ("profiles" not in data) or (data.get("version", 1) < 2)
    else:
        patterns = default_sequences()
        profiles = default_profiles()
        active_profile = "Drake Cutter (Light Overall)"
        changed = True

    patterns, added = ensure_research_presets(patterns)
    lib = {
        "version": 2,
        "active_profile": active_profile,
        "profiles": profiles,
        "patterns": patterns,
    }
    if changed or added:
        save_library(lib, path)
    return lib


def save_library(lib: dict, path: str = SEQUENCES_PATH) -> None:
    payload = {
        "version": 2,
        "active_profile": lib.get("active_profile", "Drake Cutter (Light Overall)"),
        "profiles": lib.get("profiles", default_profiles()),
        "patterns": lib.get("patterns", []),
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)


def load_sequences(path: str = SEQUENCES_PATH) -> List[dict]:
    return load_library(path)["patterns"]


def save_sequences(patterns: List[dict], path: str = SEQUENCES_PATH) -> None:
    lib = load_library(path) if os.path.isfile(path) else {
        "version": 2,
        "active_profile": "Drake Cutter (Light Overall)",
        "profiles": default_profiles(),
    }
    lib["patterns"] = patterns
    save_library(lib, path)


def load_bindings(path: str = BINDINGS_PATH) -> dict:
    defs = default_bindings()
    if not os.path.isfile(path):
        save_bindings(defs, path)
        return defs
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        for k in (
            "g_force_threshold", "g_force_hysteresis", "g_force_onset_ms",
            "ducking_enabled", "ducking_pct", "handle_cap_pct",
            "profile_mode", "manual_style", "manual_size", "manual_profile_name",
        ):
            if k in data:
                defs[k] = data[k]
        if isinstance(data.get("g_force_ranges"), list):
            defs["g_force_ranges"] = data["g_force_ranges"]
        ev = data.get("events")
        if isinstance(ev, dict):
            for ek, ev_val in ev.items():
                if isinstance(ev_val, dict) and "pattern_id" in ev_val:
                    defs["events"][ek] = {
                        "pattern_id": str(ev_val["pattern_id"]),
                        "enabled": bool(ev_val.get("enabled", True)),
                        "priority": str(ev_val.get("priority", "P2")),
                    }
    return defs


def save_bindings(bindings: dict, path: str = BINDINGS_PATH) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(bindings, f, indent=2)


# ---------------------------------------------------------------------------
# Dual-Motor DSP Synthesizer & Fast Cache
# ---------------------------------------------------------------------------

_SYNTH_CACHE: Dict[Tuple, dict] = {}
_SYNTH_CACHE_MAX = 128


def _merged_params(pat: dict, profile_params: Optional[Dict[str, int]] = None) -> Dict[str, int]:
    v = dict(DEFAULT_SYNTH_PARAMS)
    pat_p = pat.get("synth_params")
    if isinstance(pat_p, dict):
        for k in v:
            if k in pat_p:
                v[k] = int(pat_p[k])
    if profile_params and pat.get("use_active_profile", True):
        for k in v:
            if k in profile_params:
                v[k] = int(profile_params[k])
    return v


def synthesize_pattern(
    pat: dict,
    profile_params: Optional[Dict[str, int]] = None,
    n_samples: int = 400,
) -> dict:
    """Run the dual-motor crossover + fatigue + ERM inertia pipeline on a synth pattern.

    Returns dict with keys:
      cb, ch (commanded 0..1 lists), ob, oh (estimated ERM output 0..1 lists),
      dt, duration_s, base_peak_pwm, base_est_hz, handle_peak_pwm, handle_est_hz,
      base_duty_pct, handle_duty_pct, fatigue_score, fatigue_level
    """
    fkey = str(pat.get("synth_formula", "engine_start"))
    if fkey not in SYNTH_FORMULAS:
        fkey = "engine_start"
    _name, _cat, base_dur, _rep, fn, _desc = SYNTH_FORMULAS[fkey]
    v = _merged_params(pat, profile_params)
    motors = str(pat.get("motors", "both")).lower()
    m1_scale = (float(pat.get("m1_pct", 100)) / 100.0) if motors in ("both", "m1") else 0.0
    m2_scale = (float(pat.get("m2_pct", 100)) / 100.0) if motors in ("both", "m2") else 0.0

    cache_key = (
        fkey, motors, round(m1_scale, 3), round(m2_scale, 3), n_samples,
        tuple(v[k] for k, *_ in SYNTH_SLIDER_SPECS),
    )
    cached = _SYNTH_CACHE.get(cache_key)
    if cached is not None:
        return cached

    ts = max(0.25, v["ts"] / 100.0)
    d = base_dur * ts
    n = max(40, int(n_samples))
    dt = d / n
    k = max(0.1, v["tk"] / 100.0)
    gamma = max(0.2, v["gm"] / 100.0)
    fc = max(0.5, float(v["fc"]))
    alpha = dt / (dt + 1.0 / (TWO_PI * fc))

    inten = v["int"] / 100.0
    rg = v["rg"] / 100.0
    gb = v["gb"] / 100.0
    gh = v["gh"] / 100.0
    fg = v["fg"] / 100.0
    gt = v["gt"] / 100.0

    lp = 0.0
    tc = 0.0
    rb: List[float] = []
    rh: List[float] = []
    for i in range(n):
        t_real = i * dt
        s = _clamp(fn(t_real / ts, k)) * inten * (1.0 - rg * 0.5 * _rnz(t_real))
        lp += alpha * (s - lp)
        b = lp * gb
        h = max(0.0, s - lp) * gh
        tc = (tc + dt) if max(b, h) > 0.15 else max(0.0, tc - 2.0 * dt)
        f = 1.0 - fg * 0.5 * (1.0 - math.exp(-tc / 3.0))
        rb.append(_clamp(b * f))
        rh.append(_clamp(h * f))

    shift = int(round((v["dl"] / 1000.0) / dt)) if dt > 0 else 0
    if shift != 0:
        rh2 = [rh[i - shift] if 0 <= (i - shift) < n else 0.0 for i in range(n)]
    else:
        rh2 = rh

    def _map_channel(raw: List[float], ms_pct: int, mx_pct: int, tau_ms: int, ch_scale: float):
        ms_v = ms_pct / 100.0
        hi_v = max(ms_v, mx_pct / 100.0)
        tau_s = max(0.005, tau_ms / 1000.0)
        cmd: List[float] = []
        est: List[float] = []
        y = 0.0
        for x in raw:
            if ch_scale <= 0.0 or x < gt:
                u = 0.0
            else:
                u = (ms_v + (hi_v - ms_v) * (x ** gamma)) * ch_scale
                u = _clamp(u)
            cmd.append(u)
            eff_tau = tau_s if u > y else tau_s * 1.6
            y += (u - y) * min(1.0, dt / eff_tau)
            est.append(y)
        return cmd, est

    cb, ob = _map_channel(rb, v["msb"], v["mxb"], v["ib"], m1_scale)
    ch, oh = _map_channel(rh2, v["msh"], v["mxh"], v["ih"], m2_scale)

    max_cb = max(cb) if cb else 0.0
    max_ob = max(ob) if ob else 0.0
    max_ch = max(ch) if ch else 0.0
    max_oh = max(oh) if oh else 0.0
    duty_b = int(round(100.0 * sum(1 for q in cb if q > 0.0) / n))
    duty_h = int(round(100.0 * sum(1 for q in ch if q > 0.0) / n))
    ex_rms = 100.0 * math.sqrt(sum(0.4 * ob[i] * ob[i] + 0.9 * oh[i] * oh[i] for i in range(n)) / n)
    f_level = "low" if ex_rms < 25.0 else ("moderate" if ex_rms < 50.0 else "high")

    result = {
        "cb": cb,
        "ch": ch,
        "ob": ob,
        "oh": oh,
        "dt": dt,
        "duration_s": d,
        "base_peak_pwm": int(round(max_cb * 255)),
        "base_est_hz": int(round(65.0 * (0.35 + 0.65 * max_ob))) if max_ob > 0.01 else 0,
        "handle_peak_pwm": int(round(max_ch * 255)),
        "handle_est_hz": int(round(200.0 * (0.45 + 0.55 * max_oh))) if max_oh > 0.01 else 0,
        "base_duty_pct": duty_b,
        "handle_duty_pct": duty_h,
        "fatigue_score": int(round(ex_rms)),
        "fatigue_level": f_level,
    }
    if len(_SYNTH_CACHE) >= _SYNTH_CACHE_MAX:
        _SYNTH_CACHE.clear()
    _SYNTH_CACHE[cache_key] = result
    return result


# ---------------------------------------------------------------------------
# Pattern Evaluator (returns normalized (m1, m2) in 0.0..1.0)
# ---------------------------------------------------------------------------

def pattern_cycle_duration_s(pat: dict, profile_params: Optional[Dict[str, int]] = None) -> float:
    if str(pat.get("shape", "")).lower() == "synth":
        fkey = str(pat.get("synth_formula", "engine_start"))
        base_dur = SYNTH_FORMULAS.get(fkey, SYNTH_FORMULAS["engine_start"])[2]
        v = _merged_params(pat, profile_params)
        return max(0.05, base_dur * max(0.25, v["ts"] / 100.0))
    return max(0.04, float(pat.get("period_ms", 400)) / 1000.0)


def is_pattern_finished(
    pat: dict,
    elapsed_s: float,
    profile_params: Optional[Dict[str, int]] = None,
) -> bool:
    rmode = str(pat.get("repeat_mode", "continuous")).lower()
    if rmode == "continuous":
        return False
    period_s = pattern_cycle_duration_s(pat, profile_params)
    if rmode == "off":
        return elapsed_s >= period_s
    if rmode == "count":
        cnt = max(1, int(pat.get("repeat_count", 1)))
        return elapsed_s >= cnt * period_s
    if rmode == "duration":
        dur_s = max(0.05, float(pat.get("repeat_ms", 1000)) / 1000.0)
        return elapsed_s >= dur_s
    return False


def _eval_points(pts: list, phase: float) -> float:
    if not pts:
        return 0.0
    s = sorted((_clamp(float(p[0])), _clamp(float(p[1]))) for p in pts)
    if phase <= s[0][0]:
        return s[0][1]
    if phase >= s[-1][0]:
        return s[-1][1]
    for i in range(len(s) - 1):
        t0, v0 = s[i]
        t1, v1 = s[i + 1]
        if t0 <= phase <= t1:
            if t1 <= t0:
                return v1
            return v0 + (v1 - v0) * ((phase - t0) / (t1 - t0))
    return s[-1][1]


def eval_motor_pattern(
    pat: dict,
    elapsed_s: float,
    intensity_scale: float = 1.0,
    profile_params: Optional[Dict[str, int]] = None,
) -> Tuple[float, float]:
    """Evaluate `pat` at `elapsed_s`. Returns (m1, m2) in 0.0..1.0."""
    if elapsed_s < 0.0 or is_pattern_finished(pat, elapsed_s, profile_params):
        return 0.0, 0.0

    shape = str(pat.get("shape", "pulse")).lower()
    sc = max(0.0, min(1.5, float(intensity_scale)))

    if shape == "synth":
        res = synthesize_pattern(pat, profile_params=profile_params)
        dur = res["duration_s"]
        if dur <= 0.0:
            return 0.0, 0.0
        local_t = elapsed_s % dur
        n = len(res["cb"])
        idx = min(n - 1, max(0, int((local_t / dur) * (n - 1))))
        return _clamp(res["cb"][idx] * sc), _clamp(res["ch"][idx] * sc)

    period_s = max(0.04, float(pat.get("period_ms", 400)) / 1000.0)
    duty = max(0.05, min(1.0, float(pat.get("duty_pct", 40)) / 100.0))
    phase = (elapsed_s % period_s) / period_s

    motors = str(pat.get("motors", "both")).lower()
    m1_base = (float(pat.get("m1_pct", 70)) / 100.0) if motors in ("both", "m1") else 0.0
    m2_base = (float(pat.get("m2_pct", 70)) / 100.0) if motors in ("both", "m2") else 0.0

    if shape == "custom_points":
        p1 = pat.get("m1_points") or [[0.0, 0.0], [0.25, 1.0], [0.6, 0.2], [1.0, 0.0]]
        p2 = pat.get("m2_points") or [[0.0, 0.0], [0.25, 0.8], [0.6, 0.1], [1.0, 0.0]]
        v1 = _eval_points(p1, phase) if motors in ("both", "m1") else 0.0
        v2 = _eval_points(p2, phase) if motors in ("both", "m2") else 0.0
        m1 = _clamp(v1 * m1_base * sc)
        m2 = _clamp(v2 * m2_base * sc)
    else:
        if shape == "constant":
            env = 1.0
        elif shape == "tap":
            env = 1.0 if phase < duty else 0.0
        elif shape == "burst":
            env = 1.0 if phase < duty else 0.20
        elif shape == "kick_fade":
            if phase < duty:
                env = 1.0
            else:
                tail = (phase - duty) / max(0.01, 1.0 - duty)
                env = max(0.0, (1.0 - tail) ** 2.2) * 0.55
        elif shape == "pulse":
            if phase < duty:
                local = phase / duty
                env = 0.5 * (1.0 - math.cos(TWO_PI * local))
            else:
                env = 0.0
        elif shape == "ramp_up":
            env = (phase / duty) if phase < duty else 0.0
        else:
            env = 1.0
        m1 = _clamp(m1_base * env * sc)
        m2 = _clamp(m2_base * env * sc)

    # Optionally apply profile Handle cap & intensity trim to legacy patterns too
    if profile_params:
        mxh = _clamp(profile_params.get("mxh", 55) / 100.0, 0.2, 1.0)
        if m2 > 0.0:
            m2 = min(m2, mxh)
    return m1, m2


if __name__ == "__main__":
    lib = load_library()
    binds = load_bindings()
    print(f"Loaded {len(lib['patterns'])} motor patterns, {len(lib['profiles'])} profiles from {SEQUENCES_PATH}")
    print(f"Loaded {len(binds['events'])} SC motor bindings from {BINDINGS_PATH}")
