"""sc_core — Pure-Python motor profile models, telemetry catalog, and rule engine.

Stock-firmware motor-only subset used by SC_gRPC_Stock/sc_grpc_bridge.py when
running in Studio v2 Curve Profiles mode (profiles/motor_profiles.json +
profiles/sc_rules.json). Zero GUI or custom-firmware dependencies.
"""

from .catalog import TelemetryCatalog, FieldDef, get_nested_value
from .motor_model import (
    INTERP_TYPES,
    BASE_MIN_START_PCT,
    GRIP_MIN_START_PCT,
    GRIP_COMFORT_CAP_PCT,
    eval_curve_points,
    eval_motor_profile,
    default_motor_profiles,
    bake_synth_to_points,
)
from .rules import (
    OPERATORS_BY_TYPE,
    RuleEngine,
    default_rules,
    format_condition_summary,
)
from .io_store import (
    PROFILES_DIR,
    MOTOR_PROFILES_PATH,
    SC_RULES_PATH,
    load_motor_profiles,
    save_motor_profiles,
    load_rules,
    save_rules,
)

__all__ = [
    "TelemetryCatalog",
    "FieldDef",
    "get_nested_value",
    "INTERP_TYPES",
    "BASE_MIN_START_PCT",
    "GRIP_MIN_START_PCT",
    "GRIP_COMFORT_CAP_PCT",
    "eval_curve_points",
    "eval_motor_profile",
    "default_motor_profiles",
    "bake_synth_to_points",
    "OPERATORS_BY_TYPE",
    "RuleEngine",
    "default_rules",
    "format_condition_summary",
    "PROFILES_DIR",
    "MOTOR_PROFILES_PATH",
    "SC_RULES_PATH",
    "load_motor_profiles",
    "save_motor_profiles",
    "load_rules",
    "save_rules",
]
