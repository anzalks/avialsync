"""TOML sidecar serialization and parsing for :class:`~avialsync.core.arena_props.ArenaProp`."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from avialsync.core.arena_props import ARENA_SHAPES, ArenaProp
from avialsync.core.errors import PropModelError
from avialsync.core.physical_props import Point3, StepClick
from avialsync.core.toml_format import toml_value

__all__ = ["arena_sections", "parse_arena_document"]


def _table(header: str, fields: list[tuple[str, object | None]]) -> list[str]:
    return [
        "",
        header,
        *(f"{key} = {toml_value(value)}" for key, value in fields if value is not None),
    ]


def arena_sections(arena: ArenaProp) -> list[str]:
    """Serialize an :class:`ArenaProp` body under ``PROP_VERSION = 3``."""
    lines = _table(
        "[arena]",
        [
            ("shape", arena.shape),
            ("units", arena.units),
            ("camera", arena.camera or None),
        ],
    )
    for key, value in arena.params:
        lines += _table("[[arena.param]]", [("key", key), ("value", value)])
    for pt in arena.points_3d:
        lines += _table("[[arena.point_3d]]", [("xyz", pt)])
    groups = arena.grouped_anchor_clicks()
    write_anchor = bool(arena.anchor_clicks) or any(len(g) >= 2 for g in groups)
    if write_anchor:
        for anchor_idx, group in enumerate(groups):
            for click in group:
                lines += _table(
                    "[[arena.click]]",
                    [
                        ("anchor", anchor_idx),
                        ("camera", click.camera),
                        ("frame", click.frame),
                        ("x", click.x),
                        ("y", click.y),
                    ],
                )
    else:
        for click in arena.clicks:
            lines += _table(
                "[[arena.click]]",
                [
                    ("camera", click.camera),
                    ("frame", click.frame),
                    ("x", click.x),
                    ("y", click.y),
                ],
            )
    return lines


def _mapping(value: object) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise PropModelError("An arena prop table must be a TOML mapping.")
    return value


def _records(value: object) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        raise PropModelError("An arena prop list must be a TOML array of tables.")
    return [_mapping(item) for item in value]


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise PropModelError("An arena text field must be a string.")
    return value


def _integer(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PropModelError("An arena frame must be an integer.")
    return value


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PropModelError("An arena numeric field must be a number.")
    result = float(value)
    if not math.isfinite(result):
        raise PropModelError("An arena numeric field must be finite.")
    return result


def _point3(value: object) -> Point3:
    if not isinstance(value, list) or len(value) != 3:
        raise PropModelError("An arena 3D point needs three coordinates.")
    return (_number(value[0]), _number(value[1]), _number(value[2]))


def parse_arena_document(head: Mapping[str, Any], document: Mapping[str, Any]) -> ArenaProp:
    """Parse an :class:`ArenaProp` from a parsed TOML prop document."""
    table = _mapping(document["arena"])
    shape = _text(table["shape"])
    if shape not in ARENA_SHAPES:
        raise PropModelError(f"Unsupported arena shape {shape!r}.")
    params = tuple(
        (_text(row["key"]), _number(row["value"])) for row in _records(table.get("param", []))
    )
    points_3d = tuple(_point3(row["xyz"]) for row in _records(table.get("point_3d", [])))
    click_rows = _records(table.get("click", []))
    clicks: list[StepClick] = []
    by_anchor: dict[int, list[StepClick]] = {}
    for row in click_rows:
        ck = StepClick(
            _text(row["camera"]),
            _integer(row["frame"]),
            _number(row["x"]),
            _number(row["y"]),
        )
        clicks.append(ck)
        if "anchor" in row:
            anc = _integer(row["anchor"])
            if anc < 0:
                raise PropModelError("An arena click anchor index cannot be negative.")
            by_anchor.setdefault(anc, []).append(ck)
    anchor_clicks = tuple(tuple(by_anchor[idx]) for idx in sorted(by_anchor)) if by_anchor else ()
    return ArenaProp(
        name=_text(head["name"]),
        shape=shape,
        clicks=tuple(clicks),
        points_3d=points_3d,
        params=params,
        units=_text(table.get("units", "mm")),
        camera=_text(table.get("camera", "")),
        anchor_clicks=anchor_clicks,
    )
