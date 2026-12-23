"""catalog.py — Typed Star Citizen telemetry field catalog & dot-path lookup."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
SC_GRPC_DIR = os.path.dirname(HERE)
DEFAULT_CATALOG_PATH = os.path.join(SC_GRPC_DIR, "sdk_schema", "sc_telemetry_catalog.json")


@dataclass(frozen=True)
class FieldDef:
    path: str
    label: str
    category: str
    type: str  # bool | int | float | gauge | enum | string | repeated_float
    unit: str = ""
    enum_name: str = ""
    enum_values: List[str] = field(default_factory=list)
    description: str = ""
    source: str = "bridge_schema"

    @property
    def base_type(self) -> str:
        if self.type in ("int", "uint"):
            return "int"
        if self.type in ("float", "double"):
            return "float"
        return self.type


def get_nested_value(snapshot: Dict[str, Any], path: str, default: Any = None) -> Any:
    """Resolve dot-separated path (supports gauge auto-ratio when accessing gauge dict)."""
    cur: Any = snapshot
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur


def coerce_numeric(val: Any) -> Optional[float]:
    """Convert raw telemetry value (number or gauge dict) to float."""
    if isinstance(val, bool):
        return 1.0 if val else 0.0
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dict) and "current" in val:
        cur = val.get("current")
        mx = val.get("max")
        if isinstance(cur, (int, float)):
            if isinstance(mx, (int, float)) and mx > 0:
                return float(cur) / float(mx)
            return float(cur)
    return None


class TelemetryCatalog:
    def __init__(self, path: str = DEFAULT_CATALOG_PATH) -> None:
        self.path = path
        self.source: str = ""
        self.fields: List[FieldDef] = []
        self._by_path: Dict[str, FieldDef] = {}
        self.enums: Dict[str, List[str]] = {}
        self.reload()

    def reload(self) -> None:
        self.fields.clear()
        self._by_path.clear()
        if not os.path.exists(self.path):
            self.source = "missing"
            return
        with open(self.path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.source = data.get("source", "")
        self.enums = data.get("enums", {})
        for raw in data.get("fields", []):
            fd = FieldDef(
                path=raw["path"],
                label=raw.get("label", raw["path"]),
                category=raw.get("category", "Other"),
                type=raw.get("type", "string"),
                unit=raw.get("unit", ""),
                enum_name=raw.get("enum_name", ""),
                enum_values=list(raw.get("enum_values", [])),
                description=raw.get("description", ""),
                source=raw.get("source", ""),
            )
            self.fields.append(fd)
            self._by_path[fd.path] = fd

    def get(self, path: str) -> Optional[FieldDef]:
        return self._by_path.get(path)

    def categories(self) -> List[str]:
        return sorted({f.category for f in self.fields})

    def search(self, query: str = "", category: str = "", ftype: str = "") -> List[FieldDef]:
        q = query.strip().lower()
        out: List[FieldDef] = []
        for f in self.fields:
            if category and category != "All" and f.category != category:
                continue
            if ftype and ftype != "All" and f.base_type != ftype:
                continue
            if q and q not in f.path.lower() and q not in f.label.lower() and q not in f.category.lower():
                continue
            out.append(f)
        return out
