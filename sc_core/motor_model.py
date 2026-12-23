"""motor_model.py — Point-and-curve dual-motor haptic profile model & evaluator.

Supports independent curves for:
  - Motor 1 (Base): Large ERM, low-freq body, typical min-start ~30%
  - Motor 2 (Grip): Small ERM, high-freq detail, comfort cap ~55%

Each curve is an ordered list of control points sorted by t_ms:
  { "t_ms": 0, "val": 0.0, "interp": "linear", "c1": [0.33, 0.0], "c2": [0.67, 1.0] }
  where interp is one of: step | linear | ease_in | ease_out | ease_in_out | bezier.
"""

from __future__ import annotations

import copy
import math
from typing import Any, Dict, List, Optional, Tuple

INTERP_TYPES = ("step", "linear", "ease_in", "ease_out", "ease_in_out", "bezier")
MOTOR_LOOP_MODES = ("off", "count", "duration", "continuous")

BASE_MIN_START_PCT = 30.0
GRIP_MIN_START_PCT = 12.0
GRIP_COMFORT_CAP_PCT = 55.0


def make_point(
    t_ms: float,
    val: float,
    interp: str = "linear",
    c1: Optional[List[float]] = None,
    c2: Optional[List[float]] = None,
) -> Dict[str, Any]:
    pt: Dict[str, Any] = {
        "t_ms": max(0.0, round(float(t_ms), 1)),
        "val": max(0.0, min(100.0, round(float(val), 1))),
        "interp": interp if interp in INTERP_TYPES else "linear",
    }
    if interp == "bezier":
        pt["c1"] = list(c1) if c1 and len(c1) == 2 else [0.33, 0.0]
        pt["c2"] = list(c2) if c2 and len(c2) == 2 else [0.67, 1.0]
    return pt


def make_motor_profile(
    profile_id: str,
    name: str,
    duration_ms: int = 1000,
    m1_points: Optional[List[Dict[str, Any]]] = None,
    m2_points: Optional[List[Dict[str, Any]]] = None,
    loop_mode: str = "off",
    loop_count: int = 1,
    loop_duration_ms: int = 2000,
    description: str = "",
) -> Dict[str, Any]:
    dur = max(50, int(duration_ms))
    return {
        "id": profile_id,
        "name": name,
        "description": description,
        "duration_ms": dur,
        "loop_mode": loop_mode if loop_mode in MOTOR_LOOP_MODES else "off",
        "loop_count": max(1, int(loop_count)),
        "loop_duration_ms": max(50, int(loop_duration_ms)),
        "m1_points": sorted(m1_points or [make_point(0, 0), make_point(dur, 0)], key=lambda p: p["t_ms"]),
        "m2_points": sorted(m2_points or [make_point(0, 0), make_point(dur, 0)], key=lambda p: p["t_ms"]),
    }


def _cubic_bezier_1d(u: float, p0: float, p1: float, p2: float, p3: float) -> float:
    inv = 1.0 - u
    return (inv ** 3) * p0 + 3.0 * (inv ** 2) * u * p1 + 3.0 * inv * (u ** 2) * p2 + (u ** 3) * p3


def _interp_segment(u: float, mode: str, pt: Dict[str, Any]) -> float:
    u = max(0.0, min(1.0, u))
    if mode == "step":
        return 0.0
    if mode == "ease_in":
        return u * u * u
    if mode == "ease_out":
        inv = 1.0 - u
        return 1.0 - inv * inv * inv
    if mode == "ease_in_out":
        return 3.0 * u * u - 2.0 * u * u * u
    if mode == "bezier":
        c1 = pt.get("c1", [0.33, 0.0])
        c2 = pt.get("c2", [0.67, 1.0])
        return max(0.0, min(1.0, _cubic_bezier_1d(u, 0.0, float(c1[1]), float(c2[1]), 1.0)))
    return u  # linear


def eval_curve_points(points: List[Dict[str, Any]], t_ms: float) -> float:
    """Evaluate a sorted list of curve points at t_ms -> intensity 0..100."""
    if not points:
        return 0.0
    pts = sorted(points, key=lambda p: p["t_ms"])
    if t_ms <= pts[0]["t_ms"]:
        return max(0.0, min(100.0, float(pts[0]["val"])))
    if t_ms >= pts[-1]["t_ms"]:
        return max(0.0, min(100.0, float(pts[-1]["val"])))

    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        ta, tb = float(a["t_ms"]), float(b["t_ms"])
        if ta <= t_ms <= tb:
            if tb <= ta:
                return float(b["val"])
            u = (t_ms - ta) / (tb - ta)
            w = _interp_segment(u, a.get("interp", "linear"), a)
            val = float(a["val"]) + (float(b["val"]) - float(a["val"])) * w
            return max(0.0, min(100.0, val))
    return 0.0


def is_motor_profile_finished(profile: Dict[str, Any], elapsed_ms: float) -> bool:
    dur = max(1.0, float(profile.get("duration_ms", 1000)))
    mode = profile.get("loop_mode", "off")
    if mode == "continuous":
        return False
    if mode == "off":
        return elapsed_ms >= dur
    if mode == "count":
        return elapsed_ms >= dur * max(1, int(profile.get("loop_count", 1)))
    if mode == "duration":
        return elapsed_ms >= max(10.0, float(profile.get("loop_duration_ms", 2000)))
    return False


def eval_motor_profile(
    profile: Dict[str, Any],
    elapsed_ms: float,
    grip_cap_pct: float = GRIP_COMFORT_CAP_PCT,
) -> Tuple[float, float]:
    """Return (m1_base_pct, m2_grip_pct) in 0..100 at elapsed_ms."""
    dur = max(1.0, float(profile.get("duration_ms", 1000)))
    mode = profile.get("loop_mode", "off")
    if mode == "off":
        if elapsed_ms >= dur:
            return 0.0, 0.0
        t = max(0.0, elapsed_ms)
    elif mode == "count":
        if elapsed_ms >= dur * max(1, int(profile.get("loop_count", 1))):
            return 0.0, 0.0
        t = elapsed_ms % dur
    elif mode == "duration":
        if elapsed_ms >= max(10.0, float(profile.get("loop_duration_ms", 2000))):
            return 0.0, 0.0
        t = elapsed_ms % dur
    else:
        t = elapsed_ms % dur

    m1 = eval_curve_points(profile.get("m1_points", []), t)
    m2 = min(float(grip_cap_pct), eval_curve_points(profile.get("m2_points", []), t))
    return m1, m2


def bake_synth_to_points(
    fn,
    duration_ms: int = 1200,
    samples: int = 24,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Sample a callable fn(t_sec) -> (m1_01, m2_01) into editable curve points."""
    m1_pts: List[Dict[str, Any]] = []
    m2_pts: List[Dict[str, Any]] = []
    n = max(4, int(samples))
    for i in range(n + 1):
        t_ms = (duration_ms * i) / n
        try:
            res = fn(t_ms / 1000.0)
            v1 = float(res[0]) * 100.0
            v2 = float(res[1]) * 100.0
        except Exception:
            v1, v2 = 0.0, 0.0
        m1_pts.append(make_point(t_ms, v1, "linear"))
        m2_pts.append(make_point(t_ms, v2, "linear"))
    return m1_pts, m2_pts


def default_motor_profiles() -> List[Dict[str, Any]]:
    return [
        make_motor_profile(
            "sc_touchdown_curve",
            "Heavy Touchdown",
            duration_ms=700,
            m1_points=[
                make_point(0, 0, "linear"),
                make_point(40, 96, "ease_out"),
                make_point(260, 42, "ease_in_out"),
                make_point(700, 0, "step"),
            ],
            m2_points=[
                make_point(0, 0, "linear"),
                make_point(25, 55, "ease_out"),
                make_point(180, 18, "ease_out"),
                make_point(420, 0, "step"),
            ],
            loop_mode="off",
            description="Punchy base thump with crisp grip contact buzz.",
        ),
        make_motor_profile(
            "sc_shield_hit_curve",
            "Shield Impact",
            duration_ms=420,
            m1_points=[
                make_point(0, 88, "ease_out"),
                make_point(180, 35, "linear"),
                make_point(420, 0, "step"),
            ],
            m2_points=[
                make_point(0, 55, "step"),
                make_point(90, 20, "ease_out"),
                make_point(260, 0, "step"),
            ],
            loop_mode="off",
            description="Sharp energy-shield deflect impulse.",
        ),
        make_motor_profile(
            "sc_gforce_pulse",
            "High-G Heartbeat",
            duration_ms=900,
            m1_points=[
                make_point(0, 30, "linear"),
                make_point(120, 72, "ease_out"),
                make_point(260, 32, "linear"),
                make_point(360, 58, "ease_out"),
                make_point(520, 20, "linear"),
                make_point(900, 20, "step"),
            ],
            m2_points=[
                make_point(0, 0, "linear"),
                make_point(110, 38, "ease_out"),
                make_point(260, 0, "step"),
            ],
            loop_mode="continuous",
            description="Looping physiological heartbeat rumble under sustained G.",
        ),
        make_motor_profile(
            "sc_boost_kick",
            "Boost Surge",
            duration_ms=600,
            m1_points=[
                make_point(0, 0, "ease_in"),
                make_point(120, 85, "linear"),
                make_point(600, 55, "linear"),
            ],
            m2_points=[
                make_point(0, 15, "ease_in"),
                make_point(120, 48, "linear"),
                make_point(600, 30, "linear"),
            ],
            loop_mode="continuous",
            description="Sustained thruster surge while boost is engaged.",
        ),
        make_motor_profile(
            "sc_qt_spool_curve",
            "Quantum Spool Ramp",
            duration_ms=1200,
            m1_points=[
                make_point(0, 18, "ease_in"),
                make_point(600, 46, "ease_in_out"),
                make_point(1200, 28, "ease_out"),
            ],
            m2_points=[
                make_point(0, 10, "ease_in"),
                make_point(600, 34, "ease_in_out"),
                make_point(1200, 16, "ease_out"),
            ],
            loop_mode="continuous",
            description="Rising resonant hum while the Quantum Drive is spooling.",
        ),
        make_motor_profile(
            "sc_qt_aligned_curve",
            "Quantum Aligned Lock",
            duration_ms=500,
            m1_points=[
                make_point(0, 52, "step"),
                make_point(90, 0, "step"),
                make_point(180, 58, "ease_out"),
                make_point(500, 0, "step"),
            ],
            m2_points=[
                make_point(0, 35, "step"),
                make_point(90, 0, "step"),
                make_point(180, 45, "ease_out"),
                make_point(360, 0, "step"),
            ],
            loop_mode="off",
            description="Crisp double lock-on chirp when Quantum calibration reaches 100%.",
        ),
        make_motor_profile(
            "sc_qt_travel_curve",
            "Quantum Travel Cruise",
            duration_ms=1000,
            m1_points=[
                make_point(0, 32, "linear"),
                make_point(500, 44, "ease_in_out"),
                make_point(1000, 32, "linear"),
            ],
            m2_points=[
                make_point(0, 16, "linear"),
                make_point(500, 24, "ease_in_out"),
                make_point(1000, 16, "linear"),
            ],
            loop_mode="continuous",
            description="Smooth low-amplitude quantum tunnel vibration while traveling.",
        ),
        make_motor_profile(
            "sc_gear_cycle",
            "Gear / Door Clunk",
            duration_ms=800,
            m1_points=[
                make_point(0, 0, "linear"),
                make_point(40, 62, "step"),
                make_point(160, 35, "linear"),
                make_point(580, 40, "step"),
                make_point(640, 75, "ease_out"),
                make_point(800, 0, "step"),
            ],
            m2_points=[
                make_point(0, 0, "linear"),
                make_point(50, 32, "step"),
                make_point(150, 0, "step"),
                make_point(630, 45, "ease_out"),
                make_point(780, 0, "step"),
            ],
            loop_mode="off",
            description="Double mechanical latch feel for gear or door transitions.",
        ),
    ]


def clone_motor_profile(profile: Dict[str, Any], new_id: str, new_name: str) -> Dict[str, Any]:
    p = copy.deepcopy(profile)
    p["id"] = new_id
    p["name"] = new_name
    return p
