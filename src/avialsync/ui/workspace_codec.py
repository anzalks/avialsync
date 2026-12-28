"""QSettings JSON/QByteArray encoding helpers for named ``Workspace`` layouts."""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import QByteArray

__all__ = [
    "as_bool",
    "as_bytes",
    "as_camera_views",
    "as_int",
    "as_json_dict",
    "as_json_list",
    "as_pinned_channels",
    "decode_geometry_map",
    "decode_int_geometry_map",
    "encode_geometry_map",
]


def as_int(value: object, default: int = 0) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes"}


def as_bytes(value: object) -> QByteArray:
    return value if isinstance(value, QByteArray) else QByteArray()


def as_json_list(raw: object) -> list[str]:
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    return [str(item) for item in parsed] if isinstance(parsed, list) else []


def as_json_dict(raw: object) -> dict[str, Any]:
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def as_camera_views(raw: object) -> dict[str, dict[str, float]]:
    parsed = as_json_dict(raw)
    out: dict[str, dict[str, float]] = {}
    for path, spec in parsed.items():
        if isinstance(spec, dict):
            out[str(path)] = {
                str(k): float(v) for k, v in spec.items() if isinstance(v, (int, float))
            }
    return out


def as_pinned_channels(raw: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(raw, str) or not raw.strip():
        return ()
    try:
        parsed = json.loads(raw)
    except ValueError:
        return ()
    if not isinstance(parsed, list):
        return ()
    return tuple(
        (str(item[0]), str(item[1])) for item in parsed if isinstance(item, list) and len(item) == 2
    )


def encode_geometry_map(mapping: dict[Any, QByteArray]) -> str:
    """Encode ``{key: QByteArray}`` to hex strings in JSON."""
    payload = {str(k): bytes(geom.toHex().data()).decode("ascii") for k, geom in mapping.items()}
    return json.dumps(payload)


def decode_geometry_map(raw: object) -> dict[str, QByteArray]:
    parsed = as_json_dict(raw)
    out: dict[str, QByteArray] = {}
    for key, hex_str in parsed.items():
        if isinstance(hex_str, str):
            out[str(key)] = QByteArray.fromHex(hex_str.encode("ascii")) if hex_str else QByteArray()
    return out


def decode_int_geometry_map(raw: object) -> dict[int, QByteArray]:
    out: dict[int, QByteArray] = {}
    for key, geom in decode_geometry_map(raw).items():
        try:
            out[int(key)] = geom
        except ValueError:
            continue
    return out
