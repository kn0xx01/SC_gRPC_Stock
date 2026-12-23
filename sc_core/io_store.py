"""io_store.py — Versioned JSON persistence for SC_gRPC_Stock/profiles/*.json."""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List

from .motor_model import default_motor_profiles
from .rules import default_rules

HERE = os.path.dirname(os.path.abspath(__file__))
SC_GRPC_DIR = os.path.dirname(HERE)
PROFILES_DIR = os.path.join(SC_GRPC_DIR, "profiles")

MOTOR_PROFILES_PATH = os.path.join(PROFILES_DIR, "motor_profiles.json")
SC_RULES_PATH = os.path.join(PROFILES_DIR, "sc_rules.json")


def _ensure_dir() -> None:
    os.makedirs(PROFILES_DIR, exist_ok=True)


def _read_json(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _write_json(path: str, payload: Dict[str, Any]) -> None:
    _ensure_dir()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, path)


def load_motor_profiles(path: str = MOTOR_PROFILES_PATH) -> List[Dict[str, Any]]:
    if not os.path.exists(path):
        data = default_motor_profiles()
        save_motor_profiles(data, path)
        return data
    raw = _read_json(path)
    return list(raw.get("profiles", raw if isinstance(raw, list) else []))


def save_motor_profiles(profiles: List[Dict[str, Any]], path: str = MOTOR_PROFILES_PATH) -> None:
    _write_json(path, {"version": 2, "profiles": profiles})


def load_rules(path: str = SC_RULES_PATH) -> List[Dict[str, Any]]:
    if not os.path.exists(path):
        data = [
            r for r in default_rules()
            if (r.get("actions") or {}).get("motor_profile_id")
        ]
        save_rules(data, path)
        return data
    raw = _read_json(path)
    return list(raw.get("rules", raw if isinstance(raw, list) else []))


def save_rules(rules: List[Dict[str, Any]], path: str = SC_RULES_PATH) -> None:
    _write_json(path, {"version": 2, "rules": rules})
