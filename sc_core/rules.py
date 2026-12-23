"""rules.py — Typed Star Citizen telemetry condition engine & profile arbitration.

Supports all telemetry field types:
  - bool:           eq, neq, rising_edge, falling_edge
  - int / float /
    gauge:          eq, neq, lt, lte, gt, gte, in_range, delta_drop, delta_rise, changed
  - enum:           eq, neq, in_list, changed_to
  - string:         eq, neq, contains, starts_with, regex, changed
  - repeated_float: min_lt, max_gt, any_lt, any_gt
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional, Tuple

from .catalog import coerce_numeric, get_nested_value
from .led_model import LED_COUNT, RGB, eval_led_profile, is_led_profile_finished
from .motor_model import GRIP_COMFORT_CAP_PCT, eval_motor_profile, is_motor_profile_finished

OPERATORS_BY_TYPE: Dict[str, List[str]] = {
    "bool": ["eq", "neq", "rising_edge", "falling_edge"],
    "int": ["eq", "neq", "lt", "lte", "gt", "gte", "in_range", "changed"],
    "float": ["lt", "lte", "gt", "gte", "in_range", "delta_drop", "delta_rise", "eq"],
    "gauge": ["lt", "lte", "gt", "gte", "in_range", "delta_drop", "delta_rise"],
    "enum": ["eq", "neq", "in_list", "changed_to"],
    "string": ["eq", "neq", "contains", "starts_with", "regex", "changed"],
    "repeated_float": ["min_lt", "max_gt", "any_lt", "any_gt"],
}

OP_LABELS: Dict[str, str] = {
    "eq": "==",
    "neq": "!=",
    "lt": "<",
    "lte": "<=",
    "gt": ">",
    "gte": ">=",
    "in_range": "in range",
    "rising_edge": "turned ON (↑)",
    "falling_edge": "turned OFF (↓)",
    "changed": "changed",
    "changed_to": "changed to",
    "delta_drop": "dropped by ≥",
    "delta_rise": "rose by ≥",
    "in_list": "in list",
    "contains": "contains",
    "starts_with": "starts with",
    "regex": "matches regex",
    "min_lt": "min <",
    "max_gt": "max >",
    "any_lt": "any <",
    "any_gt": "any >",
}


def make_condition(
    field: str = "vehicle.state.master_mode.mode",
    op: str = "eq",
    value: Any = "SCM",
    value2: Any = None,
) -> Dict[str, Any]:
    cond: Dict[str, Any] = {"field": field, "op": op, "value": value}
    if value2 is not None:
        cond["value2"] = value2
    return cond


def make_rule(
    rule_id: str,
    name: str,
    conditions: Optional[List[Dict[str, Any]]] = None,
    led_profile_id: str = "",
    motor_profile_id: str = "",
    oled_profile_id: str = "",
    priority: int = 2,
    logic: str = "AND",
    trigger_mode: str = "while_true",
    hysteresis_ms: int = 0,
    cooldown_ms: int = 0,
    enabled: bool = True,
    ship_filter: str = "",
) -> Dict[str, Any]:
    return {
        "id": rule_id,
        "name": name,
        "enabled": bool(enabled),
        "priority": max(0, min(3, int(priority))),
        "logic": "OR" if logic == "OR" else "AND",
        "trigger_mode": "one_shot" if trigger_mode == "one_shot" else "while_true",
        "hysteresis_ms": max(0, int(hysteresis_ms)),
        "cooldown_ms": max(0, int(cooldown_ms)),
        "conditions": conditions if conditions is not None else [],
        "actions": {
            "led_profile_id": led_profile_id,
            "motor_profile_id": motor_profile_id,
            "oled_profile_id": oled_profile_id,
            "ship_filter": ship_filter,
        },
    }


def format_condition_summary(cond: Dict[str, Any]) -> str:
    f = cond.get("field", "?")
    op = cond.get("op", "eq")
    v = cond.get("value", "")
    v2 = cond.get("value2", "")
    op_str = OP_LABELS.get(op, op)
    if op == "in_range":
        return f"{f} {op_str} [{v}, {v2}]"
    if op in ("rising_edge", "falling_edge", "changed"):
        return f"{f} {op_str}"
    return f"{f} {op_str} {v}"


def _resolve_with_proto3_bool(snapshot: Dict[str, Any], field_path: str, cond: Dict[str, Any]) -> Any:
    """Resolve field_path; if parent message exists and leaf is omitted in proto3,
    default to False for boolean comparisons (e.g., vehicle.state.power.engines == False)."""
    val = get_nested_value(snapshot, field_path)
    if val is not None:
        return val
    op = cond.get("op", "eq")
    target = cond.get("value")
    is_bool_cond = (
        op in ("rising_edge", "falling_edge")
        or isinstance(target, bool)
        or (isinstance(target, str) and target.lower() in ("true", "false"))
    )
    if not is_bool_cond or "." not in field_path:
        return None
    parent_path = field_path.rsplit(".", 1)[0]
    parent = get_nested_value(snapshot, parent_path)
    if isinstance(parent, dict):
        return False
    # Also check grandparent for sub-messages omitted when all bools are False (e.g. vehicle.state.power)
    if "." in parent_path:
        gp_path = parent_path.rsplit(".", 1)[0]
        if isinstance(get_nested_value(snapshot, gp_path), dict):
            return False
    return None


def _eval_condition(cond: Dict[str, Any], cur_val: Any, prev_val: Any) -> bool:
    op = cond.get("op", "eq")
    target = cond.get("value")
    target2 = cond.get("value2")

    if cur_val is None:
        return False

    if op == "rising_edge":
        return bool(cur_val) and not bool(prev_val)
    if op == "falling_edge":
        return (not bool(cur_val)) and bool(prev_val)
    if op == "changed":
        return prev_val is not None and cur_val != prev_val
    if op == "changed_to":
        return cur_val == target and prev_val != target

    if isinstance(cur_val, list):
        nums = [float(x) for x in cur_val if isinstance(x, (int, float))]
        if not nums:
            return False
        t_num = coerce_numeric(target)
        if t_num is None:
            return False
        if op == "min_lt":
            return min(nums) < t_num
        if op == "max_gt":
            return max(nums) > t_num
        if op == "any_lt":
            return any(x < t_num for x in nums)
        if op == "any_gt":
            return any(x > t_num for x in nums)
        return False

    if op in ("contains", "starts_with", "regex"):
        s = str(cur_val)
        t = str(target or "")
        if op == "contains":
            return t.lower() in s.lower()
        if op == "starts_with":
            return s.lower().startswith(t.lower())
        try:
            return re.search(t, s, re.IGNORECASE) is not None
        except re.error:
            return False

    if op == "in_list":
        if isinstance(target, list):
            return cur_val in target or str(cur_val) in [str(x) for x in target]
        items = [x.strip() for x in str(target or "").split(",") if x.strip()]
        return str(cur_val) in items

    if op == "eq":
        if isinstance(cur_val, bool):
            if isinstance(target, str):
                return cur_val == (target.lower() in ("true", "1", "yes", "on"))
            return cur_val == bool(target)
        return cur_val == target or str(cur_val).lower() == str(target).lower()
    if op == "neq":
        return not _eval_condition({**cond, "op": "eq"}, cur_val, prev_val)

    c_num = coerce_numeric(cur_val)
    p_num = coerce_numeric(prev_val) if prev_val is not None else None
    t_num = coerce_numeric(target)
    if c_num is None or t_num is None:
        return False

    if op == "lt":
        return c_num < t_num
    if op == "lte":
        return c_num <= t_num
    if op == "gt":
        return c_num > t_num
    if op == "gte":
        return c_num >= t_num
    if op == "in_range":
        t2_num = coerce_numeric(target2)
        if t2_num is None:
            return False
        lo, hi = min(t_num, t2_num), max(t_num, t2_num)
        return lo <= c_num <= hi
    if op == "delta_drop":
        return p_num is not None and (p_num - c_num) >= t_num
    if op == "delta_rise":
        return p_num is not None and (c_num - p_num) >= t_num

    return False


class _RuleState:
    __slots__ = ("active", "matched_since_ms", "triggered_at_ms", "last_fire_ms")

    def __init__(self) -> None:
        self.active = False
        self.matched_since_ms: Optional[float] = None
        self.triggered_at_ms: Optional[float] = None
        self.last_fire_ms: float = -1e12


class RuleEngine:
    """Evaluates sc_rules.json against telemetry snapshots & renders LEDs + motors."""

    def __init__(
        self,
        rules: List[Dict[str, Any]],
        led_profiles: List[Dict[str, Any]],
        motor_profiles: List[Dict[str, Any]],
    ) -> None:
        self.rules: List[Dict[str, Any]] = []
        self.led_by_id: Dict[str, Dict[str, Any]] = {}
        self.motor_by_id: Dict[str, Dict[str, Any]] = {}
        self._states: Dict[str, _RuleState] = {}
        self._prev_snapshot: Dict[str, Any] = {}
        self.last_active_rule_ids: List[str] = []
        self.last_oled_profile_id: str = ""
        self.update_data(rules, led_profiles, motor_profiles)

    def update_data(
        self,
        rules: List[Dict[str, Any]],
        led_profiles: List[Dict[str, Any]],
        motor_profiles: List[Dict[str, Any]],
    ) -> None:
        self.rules = sorted(rules, key=lambda r: int(r.get("priority", 2)), reverse=True)
        self.led_by_id = {p["id"]: p for p in led_profiles}
        self.motor_by_id = {p["id"]: p for p in motor_profiles}

    def reset_state(self) -> None:
        self._states.clear()
        self._prev_snapshot = {}
        self.last_active_rule_ids = []
        self.last_oled_profile_id = ""

    def step(
        self,
        snapshot: Dict[str, Any],
        now_ms: Optional[float] = None,
        global_brightness_pct: float = 100.0,
        grip_cap_pct: float = GRIP_COMFORT_CAP_PCT,
    ) -> Tuple[List[RGB], Tuple[float, float], List[str]]:
        if now_ms is None:
            now_ms = time.monotonic() * 1000.0

        ship_name = str(get_nested_value(snapshot, "vehicle.state.name", "") or "").lower()
        ship_class = str(get_nested_value(snapshot, "vehicle.state.class_name", "") or "").lower()

        active_rules: List[Tuple[Dict[str, Any], float]] = []

        for rule in self.rules:
            if not rule.get("enabled", True):
                continue
            rid = rule["id"]
            st = self._states.setdefault(rid, _RuleState())

            ship_flt = str(rule.get("actions", {}).get("ship_filter", "") or "").strip().lower()
            if ship_flt and ship_flt not in ship_name and ship_flt not in ship_class:
                st.active = False
                st.matched_since_ms = None
                continue

            conds = rule.get("conditions", [])
            if not conds:
                matched = True
            else:
                results = [
                    _eval_condition(
                        c,
                        _resolve_with_proto3_bool(snapshot, c["field"], c),
                        _resolve_with_proto3_bool(self._prev_snapshot, c["field"], c),
                    )
                    for c in conds
                ]
                matched = any(results) if rule.get("logic") == "OR" else all(results)

            hyst = float(rule.get("hysteresis_ms", 0))
            cooldown = float(rule.get("cooldown_ms", 0))
            tmode = rule.get("trigger_mode", "while_true")

            if tmode == "one_shot":
                if matched and (now_ms - st.last_fire_ms) >= cooldown:
                    st.active = True
                    st.triggered_at_ms = now_ms
                    st.last_fire_ms = now_ms
                if st.active and st.triggered_at_ms is not None:
                    elapsed = now_ms - st.triggered_at_ms
                    act = rule.get("actions", {})
                    lp = self.led_by_id.get(act.get("led_profile_id", ""))
                    mp = self.motor_by_id.get(act.get("motor_profile_id", ""))
                    if lp is None:
                        led_done = True
                    elif lp.get("loop_mode") == "continuous":
                        led_done = elapsed >= max(100, sum(max(10, int(s.get("duration_ms", 100))) for s in lp.get("steps", [])))
                    else:
                        led_done = is_led_profile_finished(lp, elapsed)
                    if mp is None:
                        mot_done = True
                    elif mp.get("loop_mode") == "continuous":
                        mot_done = elapsed >= max(100.0, float(mp.get("duration_ms", 1000)))
                    else:
                        mot_done = is_motor_profile_finished(mp, elapsed)
                    if led_done and mot_done:
                        st.active = False
                    else:
                        active_rules.append((rule, elapsed))
            else:
                if matched:
                    if st.matched_since_ms is None:
                        st.matched_since_ms = now_ms
                    if (now_ms - st.matched_since_ms) >= hyst:
                        if not st.active:
                            st.active = True
                            st.triggered_at_ms = now_ms
                        elapsed = now_ms - (st.triggered_at_ms or now_ms)
                        active_rules.append((rule, elapsed))
                else:
                    st.active = False
                    st.matched_since_ms = None
                    st.triggered_at_ms = None

        # Composite LEDs: self.rules is sorted P3 (lowest) -> P0 (highest)
        led_frame: List[RGB] = [(0, 0, 0)] * LED_COUNT
        motor_out: Tuple[float, float] = (0.0, 0.0)
        motor_best_prio = 99
        oled_profile_id = ""
        oled_best_prio = 99

        for rule, elapsed in active_rules:
            act = rule.get("actions", {})
            prio = int(rule.get("priority", 2))
            lp = self.led_by_id.get(act.get("led_profile_id", ""))
            if lp is not None:
                layer = eval_led_profile(
                    lp,
                    elapsed,
                    global_brightness_pct=global_brightness_pct,
                    snapshot=snapshot,
                )
                for i in range(LED_COUNT):
                    if layer[i] is not None:
                        led_frame[i] = layer[i]  # type: ignore[assignment]

            mp = self.motor_by_id.get(act.get("motor_profile_id", ""))
            if mp is not None:
                if prio <= motor_best_prio:
                    m1, m2 = eval_motor_profile(mp, elapsed, grip_cap_pct=grip_cap_pct)
                    if m1 > 0.0 or m2 > 0.0 or prio < motor_best_prio:
                        motor_out = (m1, m2)
                        motor_best_prio = prio

            rule_oled_id = str(act.get("oled_profile_id", "") or "").strip()
            if rule_oled_id and prio <= oled_best_prio:
                oled_profile_id = rule_oled_id
                oled_best_prio = prio

        self._prev_snapshot = snapshot
        self.last_active_rule_ids = [r["id"] for r, _e in active_rules]
        self.last_oled_profile_id = oled_profile_id
        return led_frame, motor_out, self.last_active_rule_ids


def default_rules() -> List[Dict[str, Any]]:
    return [
        make_rule(
            "rule_mode_scm",
            "Master Mode: SCM",
            conditions=[make_condition("vehicle.state.master_mode.mode", "eq", "SCM")],
            led_profile_id="sc_mode_scm",
            oled_profile_id="oled_cockpit",
            priority=3,
        ),
        make_rule(
            "rule_mode_nav",
            "Master Mode: NAV",
            conditions=[make_condition("vehicle.state.master_mode.mode", "eq", "NAVIGATION")],
            led_profile_id="sc_mode_nav",
            oled_profile_id="oled_cockpit",
            priority=3,
        ),
        make_rule(
            "rule_mode_stealth",
            "Master Mode: STEALTH",
            conditions=[make_condition("vehicle.state.master_mode.mode", "eq", "STEALTH")],
            led_profile_id="sc_mode_stealth",
            oled_profile_id="oled_cockpit",
            priority=3,
        ),
        make_rule(
            "rule_gear_down",
            "Landing Gear Deployed",
            conditions=[make_condition("vehicle.state.flight.state.gear", "eq", "DEPLOYED")],
            led_profile_id="sc_gear_down",
            priority=2,
        ),
        make_rule(
            "rule_touchdown",
            "Touchdown Impact",
            conditions=[make_condition("vehicle.state.flight.state.is_landed", "rising_edge", True)],
            motor_profile_id="sc_touchdown_curve",
            priority=0,
            trigger_mode="one_shot",
            cooldown_ms=600,
        ),
        make_rule(
            "rule_shield_low",
            "Shields Low (<25%)",
            conditions=[
                make_condition("vehicle.state.shields.level", "lt", 0.25),
                make_condition("vehicle.state.master_mode.mode", "eq", "SCM"),
            ],
            led_profile_id="sc_shield_low",
            priority=1,
            hysteresis_ms=100,
        ),
        make_rule(
            "rule_shield_hit",
            "Shield Hit Alert",
            conditions=[make_condition("vehicle.state.annunciators.hit", "changed_to", "MAJOR_FLASHING")],
            led_profile_id="sc_shield_hit",
            motor_profile_id="sc_shield_hit_curve",
            priority=0,
            trigger_mode="one_shot",
            cooldown_ms=250,
        ),
        make_rule(
            "rule_qt_spooling",
            "Quantum Spooling",
            conditions=[
                make_condition("vehicle.state.quantum_travel.state", "eq", "ALIGNING"),
                make_condition("vehicle.state.quantum_travel.spool_ratio", "gt", 0.01),
                make_condition("vehicle.state.quantum_travel.calibration_ratio", "lt", 0.99),
            ],
            led_profile_id="sc_qt_spooling",
            motor_profile_id="sc_qt_spool_curve",
            oled_profile_id="oled_quantum",
            priority=2,
        ),
        make_rule(
            "rule_qt_aligned",
            "Quantum Aligned (Ready)",
            conditions=[
                make_condition("vehicle.state.quantum_travel.state", "eq", "ALIGNING"),
                make_condition("vehicle.state.quantum_travel.calibration_ratio", "gte", 0.99),
            ],
            led_profile_id="sc_qt_aligned",
            motor_profile_id="sc_qt_aligned_curve",
            oled_profile_id="oled_quantum",
            priority=1,
        ),
        make_rule(
            "rule_qt_travel",
            "Quantum Travel",
            conditions=[make_condition("vehicle.state.quantum_travel.state", "eq", "TRAVELING")],
            led_profile_id="sc_qt_chase",
            motor_profile_id="sc_qt_travel_curve",
            oled_profile_id="oled_quantum",
            priority=1,
        ),
        make_rule(
            "rule_boost_active",
            "Boost Engaged",
            conditions=[make_condition("vehicle.state.flight.instruments.boost.engaged", "eq", True)],
            motor_profile_id="sc_boost_kick",
            priority=2,
        ),
        make_rule(
            "rule_high_g",
            "High-G Heartbeat (>6.5G)",
            conditions=[make_condition("vehicle.state.flight.instruments.g_meter.current", "gt", 6.5)],
            motor_profile_id="sc_gforce_pulse",
            priority=1,
            hysteresis_ms=250,
        ),
    ]
