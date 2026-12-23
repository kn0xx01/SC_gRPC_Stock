"""led_model.py — Step-by-step LED macro profile model & sequential player.

Each LED profile is a plain ordered list of steps (like a keyboard macro):
  - duration_ms: how long the step lasts
  - transition:  "cut" (instant hold) or "fade" (linear RGB lerp to next step)
  - unselected:  "off" (paint [0,0,0]) or "inherit" (leave lower layer intact)
  - leds:        dict mapping LED index string ("0".."23") -> [r, g, b]
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

RGB = Tuple[int, int, int]
LED_COUNT = 24

LED_TRANSITIONS = ("cut", "fade")
LED_LOOP_MODES = ("off", "count", "duration", "continuous")
LED_UNSELECTED_MODES = ("inherit", "off")

LED_ZONES: Dict[str, List[int]] = {
    "Stick Top (0..7)": list(range(0, 8)),
    "Left Side (8..11)": list(range(8, 12)),
    "Base Ring (12..19)": list(range(12, 20)),
    "Right / Rear (20..23)": list(range(20, 24)),
    "All (0..23)": list(range(LED_COUNT)),
}


def make_step(
    leds: Optional[Dict[str, List[int]]] = None,
    duration_ms: int = 250,
    transition: str = "cut",
    unselected: str = "inherit",
) -> Dict[str, Any]:
    return {
        "duration_ms": max(10, int(duration_ms)),
        "transition": transition if transition in LED_TRANSITIONS else "cut",
        "unselected": unselected if unselected in LED_UNSELECTED_MODES else "inherit",
        "leds": {str(k): [int(c) for c in v[:3]] for k, v in (leds or {}).items()},
    }


def make_led_profile(
    profile_id: str,
    name: str,
    steps: Optional[List[Dict[str, Any]]] = None,
    loop_mode: str = "continuous",
    loop_count: int = 1,
    loop_duration_ms: int = 2000,
    brightness_pct: int = 100,
    description: str = "",
) -> Dict[str, Any]:
    return {
        "id": profile_id,
        "name": name,
        "description": description,
        "loop_mode": loop_mode if loop_mode in LED_LOOP_MODES else "continuous",
        "loop_count": max(1, int(loop_count)),
        "loop_duration_ms": max(50, int(loop_duration_ms)),
        "brightness_pct": max(0, min(100, int(brightness_pct))),
        "steps": steps if steps is not None else [make_step(duration_ms=500)],
    }


def profile_total_ms(profile: Dict[str, Any]) -> int:
    return sum(max(10, int(s.get("duration_ms", 100))) for s in profile.get("steps", []))


def is_led_profile_finished(profile: Dict[str, Any], elapsed_ms: float) -> bool:
    mode = profile.get("loop_mode", "continuous")
    total = max(1, profile_total_ms(profile))
    if mode == "continuous":
        return False
    if mode == "off":
        return elapsed_ms >= total
    if mode == "count":
        cnt = max(1, int(profile.get("loop_count", 1)))
        return elapsed_ms >= total * cnt
    if mode == "duration":
        return elapsed_ms >= max(10, int(profile.get("loop_duration_ms", 2000)))
    return False


def _clamp_rgb(c: List[int] | Tuple[int, int, int], scale: float) -> RGB:
    return (
        max(0, min(255, int(round(c[0] * scale)))),
        max(0, min(255, int(round(c[1] * scale)))),
        max(0, min(255, int(round(c[2] * scale)))),
    )


def eval_led_step_index(profile: Dict[str, Any], elapsed_ms: float) -> Tuple[int, float]:
    """Return (step_index, progress_0_to_1_within_step)."""
    steps = profile.get("steps", [])
    if not steps:
        return 0, 0.0
    total = max(1, profile_total_ms(profile))
    mode = profile.get("loop_mode", "continuous")
    if mode == "off" and elapsed_ms >= total:
        return len(steps) - 1, 1.0
    if mode == "count":
        max_ms = total * max(1, int(profile.get("loop_count", 1)))
        if elapsed_ms >= max_ms:
            return len(steps) - 1, 1.0
    t = elapsed_ms % total
    acc = 0.0
    for idx, step in enumerate(steps):
        dur = max(10.0, float(step.get("duration_ms", 100)))
        if t < acc + dur:
            return idx, (t - acc) / dur
        acc += dur
    return len(steps) - 1, 1.0


def eval_led_profile(
    profile: Dict[str, Any],
    elapsed_ms: float,
    base_frame: Optional[List[RGB]] = None,
    global_brightness_pct: float = 100.0,
    snapshot: Optional[Dict[str, Any]] = None,
) -> List[Optional[RGB]]:
    """Evaluate a step-based LED profile at elapsed_ms.

    Returns a 24-element list where each entry is RGB or None (inherit lower layer).
    If `profile` defines `bar_fields` + `bar_leds` (ordered bottom-to-top), masks the
    bar LEDs proportionally to the live telemetry ratio (0.0..1.0).
    """
    out: List[Optional[RGB]] = (
        list(base_frame) if base_frame is not None else [None] * LED_COUNT
    )
    steps = profile.get("steps", [])
    if not steps:
        return out

    idx, prog = eval_led_step_index(profile, elapsed_ms)
    step = steps[idx]
    next_step = steps[(idx + 1) % len(steps)]
    scale = (
        max(0.0, min(100.0, float(profile.get("brightness_pct", 100)))) / 100.0
        * max(0.0, min(100.0, float(global_brightness_pct))) / 100.0
    )
    do_fade = step.get("transition") == "fade" and len(steps) > 1
    unselected = step.get("unselected", "inherit")
    leds_map = step.get("leds", {})
    next_map = next_step.get("leds", {})

    for i in range(LED_COUNT):
        key = str(i)
        if key in leds_map:
            c1 = leds_map[key]
            if do_fade:
                c2 = next_map.get(key, [0, 0, 0])
                blended = (
                    c1[0] + (c2[0] - c1[0]) * prog,
                    c1[1] + (c2[1] - c1[1]) * prog,
                    c1[2] + (c2[2] - c1[2]) * prog,
                )
                out[i] = _clamp_rgb(blended, scale)
            else:
                out[i] = _clamp_rgb(c1, scale)
        elif unselected == "off":
            out[i] = (0, 0, 0)

    # Optional live gauge bar-meter masking (e.g. Health 23->20, Thirst/Hunger 11->8)
    bar_fields = profile.get("bar_fields")
    bar_leds = profile.get("bar_leds")
    if bar_fields and bar_leds and snapshot is not None:
        from .catalog import coerce_numeric, get_nested_value
        ratios: List[float] = []
        for fpath in bar_fields:
            raw = get_nested_value(snapshot, fpath)
            num = coerce_numeric(raw)
            if num is not None:
                ratios.append(max(0.0, min(1.0, num / 100.0 if num > 1.0 else num)))
        if ratios:
            ratio = min(ratios)
            n_bar = len(bar_leds)
            # e.g. 4 LEDs: >0.75 -> 4, >0.50 -> 3, >0.25 -> 2, >0.0 -> 1, 0.0 -> 0
            lit_count = 0 if ratio <= 0.001 else min(n_bar, int((ratio - 1e-6) * n_bar) + 1)
            warn_col = None
            if ratio <= 0.25:
                warn_col = _clamp_rgb((255, 25, 10), scale)
            elif ratio <= 0.50:
                warn_col = _clamp_rgb((255, 150, 0), scale)
            for pos, led_idx in enumerate(bar_leds):
                if 0 <= int(led_idx) < LED_COUNT:
                    if pos >= lit_count:
                        out[int(led_idx)] = (0, 0, 0)
                    elif warn_col is not None:
                        out[int(led_idx)] = warn_col

    return out


def default_led_profiles() -> List[Dict[str, Any]]:
    all_ring = {str(i): [0, 180, 255] for i in range(12, 20)}
    all_dim = {str(i): [20, 40, 80] for i in range(LED_COUNT)}
    all_amber = {str(i): [255, 140, 0] for i in range(12, 20)}
    all_green = {str(i): [0, 200, 80] for i in range(12, 20)}
    all_red = {str(i): [255, 30, 10] for i in range(LED_COUNT)}

    # Simple ring chase (8 crisp steps)
    chase_steps = []
    for k in range(8):
        led_map = {str(12 + j): ([0, 220, 255] if j == k else [0, 25, 45]) for j in range(8)}
        chase_steps.append(make_step(led_map, duration_ms=90, transition="cut", unselected="inherit"))

    return [
        make_led_profile(
            "sc_idle_blue",
            "Idle / Standby Blue",
            steps=[make_step(all_dim, duration_ms=1000, transition="cut", unselected="off")],
            loop_mode="continuous",
            description="Subtle blue standby across all 24 LEDs.",
        ),
        make_led_profile(
            "sc_mode_scm",
            "Master Mode: SCM",
            steps=[make_step(all_ring, duration_ms=1000, transition="cut", unselected="inherit")],
            loop_mode="continuous",
            description="Cyan base ring while in SCM master mode.",
        ),
        make_led_profile(
            "sc_mode_nav",
            "Master Mode: NAV",
            steps=[make_step(all_green, duration_ms=1000, transition="cut", unselected="inherit")],
            loop_mode="continuous",
            description="Emerald base ring while in NAV master mode.",
        ),
        make_led_profile(
            "sc_mode_stealth",
            "Master Mode: STEALTH",
            steps=[
                make_step({str(i): [80, 20, 140] for i in range(12, 20)}, duration_ms=900, transition="fade"),
                make_step({str(i): [18, 4, 32] for i in range(12, 20)}, duration_ms=900, transition="fade"),
            ],
            loop_mode="continuous",
            description="Slow violet stealth breathe.",
        ),
        make_led_profile(
            "sc_shield_low",
            "Shield Low Alert",
            steps=[
                make_step({str(i): [255, 20, 0] for i in range(8, 12)}, duration_ms=180, transition="cut"),
                make_step({str(i): [40, 0, 0] for i in range(8, 12)}, duration_ms=180, transition="cut"),
            ],
            loop_mode="continuous",
            description="Red flashing side strip when shields are below 25%.",
        ),
        make_led_profile(
            "sc_shield_hit",
            "Shield Hit Flash (3x)",
            steps=[
                make_step(all_red, duration_ms=70, transition="cut", unselected="off"),
                make_step({str(i): [0, 0, 0] for i in range(LED_COUNT)}, duration_ms=80, transition="fade", unselected="off"),
            ],
            loop_mode="count",
            loop_count=3,
            description="Three fast red impact flashes.",
        ),
        make_led_profile(
            "sc_qt_spooling",
            "Quantum Spooling",
            steps=[
                make_step({str(i): [0, 120, 255] for i in range(12, 20)}, duration_ms=320, transition="fade", unselected="inherit"),
                make_step({str(i): [0, 22, 60] for i in range(12, 20)}, duration_ms=320, transition="fade", unselected="inherit"),
            ],
            loop_mode="continuous",
            description="Pulsing blue base ring while Quantum Drive is spooling.",
        ),
        make_led_profile(
            "sc_qt_aligned",
            "Quantum Aligned (Ready)",
            steps=[
                make_step({str(i): [0, 255, 160] for i in range(12, 20)}, duration_ms=140, transition="cut", unselected="inherit"),
                make_step({str(i): [0, 90, 60] for i in range(12, 20)}, duration_ms=140, transition="cut", unselected="inherit"),
            ],
            loop_mode="continuous",
            description="Fast teal/green ready strobe when Quantum Drive is fully aligned & calibrated.",
        ),
        make_led_profile(
            "sc_qt_chase",
            "Quantum Travel Chase",
            steps=chase_steps,
            loop_mode="continuous",
            description="Rotating cyan base ring chase during Quantum Travel.",
        ),
        make_led_profile(
            "sc_gear_down",
            "Landing Gear Down",
            steps=[make_step(all_amber, duration_ms=600, transition="cut", unselected="inherit")],
            loop_mode="continuous",
            description="Solid amber base ring indicator for landing gear deployed.",
        ),
    ]


def clone_profile(profile: Dict[str, Any], new_id: str, new_name: str) -> Dict[str, Any]:
    p = copy.deepcopy(profile)
    p["id"] = new_id
    p["name"] = new_name
    return p
