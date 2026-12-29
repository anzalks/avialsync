"""Parameter fields, non-destructive merging, and anchor prompts for ArenaProp UI."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from PySide6.QtWidgets import QDoubleSpinBox, QFormLayout, QSpinBox, QWidget

from avialsync.core.arena_props import ArenaProp, arena_expected_clicks
from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.arena_prop_controls import ArenaPropControls

__all__ = [
    "arena_anchor_prompt",
    "build_arena_param_fields",
    "collect_arena_params",
    "merge_arena_params",
    "populate_arena_fields",
    "update_arena_field_visibility",
]

_MAZE_SHAPES = ("y_maze", "t_maze", "plus_maze", "radial_arm")


def _dim_spin(
    parent: QWidget,
    default: float,
    name: str,
    *,
    minimum: float = 0.0,
    maximum: float = 100000.0,
) -> QDoubleSpinBox:
    spin = QDoubleSpinBox(parent)
    spin.setRange(minimum, maximum)
    spin.setDecimals(2)
    spin.setValue(default)
    spin.setAccessibleName(name)
    spin.setAccessibleDescription(name)
    return spin


def _int_spin(
    parent: QWidget,
    default: int,
    minimum: int,
    maximum: int,
    name: str,
    desc: str,
) -> QSpinBox:
    spin = QSpinBox(parent)
    spin.setRange(minimum, maximum)
    spin.setValue(default)
    spin.setAccessibleName(name)
    spin.setAccessibleDescription(desc)
    return spin


def _create_arena_spins(host: ArenaPropControls) -> None:
    host.width_spin = _dim_spin(host, 400.0, tr("Arena, beam, or lever width"))
    host.length_spin = _dim_spin(host, 400.0, tr("Arena, beam, rod, or pendulum length"))
    host.radius_spin = _dim_spin(host, 250.0, tr("Arena, pool, rod, or object radius"))
    host.arm_length_spin = _dim_spin(host, 200.0, tr("Maze arm length"))
    host.arm_width_spin = _dim_spin(host, 50.0, tr("Maze arm width"))
    host.hub_radius_spin = _dim_spin(host, 50.0, tr("Maze central hub radius"))
    host.arm_count_spin = _int_spin(
        host, 8, 3, 32, tr("Radial-arm maze arm count"), tr("Number of radiating arms.")
    )
    host.wall_spin = _dim_spin(host, 0.0, tr("Optional 3D wall height"), minimum=0.0)
    host.border_spin = QDoubleSpinBox(host)
    host.border_spin.setRange(0.05, 0.45)
    host.border_spin.setSingleStep(0.05)
    host.border_spin.setDecimals(2)
    host.border_spin.setValue(0.20)
    host.border_spin.setAccessibleName(tr("Border / thigmotaxis fraction"))
    host.border_spin.setAccessibleDescription(
        tr("Outer rim fraction separating border and center.")
    )
    host.hole_count_spin = _int_spin(
        host, 20, 3, 64, tr("Barnes hole count"), tr("Total perimeter holes on Barnes maze.")
    )
    host.target_hole_spin = _int_spin(
        host, 0, 0, 63, tr("Barnes target hole index"), tr("Zero-based index of the escape hole.")
    )
    host.hole_radius_spin = _dim_spin(host, 25.0, tr("Barnes hole radius"))
    host.hole_ring_spin = _dim_spin(host, 380.0, tr("Barnes hole ring radius"))
    host.platform_u_spin = _dim_spin(host, 150.0, tr("Water-maze platform U"), minimum=-5000.0)
    host.platform_v_spin = _dim_spin(host, 150.0, tr("Water-maze platform V"), minimum=-5000.0)
    host.platform_r_spin = _dim_spin(host, 50.0, tr("Water-maze platform radius"))
    host.fault_drop_spin = _dim_spin(host, 15.0, tr("Beam foot-fault drop threshold"))
    host.interaction_margin_spin = _dim_spin(host, 30.0, tr("Object interaction zone margin"))
    host.rpm0_spin = _dim_spin(host, 4.0, tr("Rotarod initial RPM"), minimum=0.0)
    host.accel_spin = _dim_spin(host, 0.2, tr("Rotarod acceleration (RPM/s)"), minimum=0.0)
    host.bob_radius_spin = _dim_spin(host, 15.0, tr("Pendulum bob radius"))
    host.amplitude_spin = _dim_spin(host, 30.0, tr("Pendulum swing amplitude (deg)"), maximum=179.0)
    host.freq_spin = _dim_spin(host, 0.0, tr("Pendulum frequency override (Hz)"), maximum=100.0)
    host.phase_spin = _dim_spin(
        host, 0.0, tr("Pendulum initial phase (deg)"), minimum=-360.0, maximum=360.0
    )
    host.start_t_spin = _dim_spin(host, 0.0, tr("Motion start time (s)"), minimum=0.0)
    host.rows_spin = _int_spin(
        host, 4, 1, 64, tr("Multi-well plate rows"), tr("Number of well rows on the plate.")
    )
    host.cols_spin = _int_spin(
        host, 6, 1, 64, tr("Multi-well plate columns"), tr("Number of well columns on the plate.")
    )
    host.well_radius_spin = _dim_spin(host, 8.0, tr("Individual well radius"))
    host.pitch_spin = _dim_spin(host, 20.0, tr("Center-to-center well pitch"))


def build_arena_param_fields(host: ArenaPropControls, form: QFormLayout) -> None:
    """Attach all shape-specific dimension and dynamics spinboxes to *host* and *form*."""
    _create_arena_spins(host)

    for label, widget in (
        (tr("Width"), host.width_spin),
        (tr("Length"), host.length_spin),
        (tr("Radius"), host.radius_spin),
        (tr("Arm length"), host.arm_length_spin),
        (tr("Arm width"), host.arm_width_spin),
        (tr("Hub radius"), host.hub_radius_spin),
        (tr("Arm count"), host.arm_count_spin),
        (tr("Wall height"), host.wall_spin),
        (tr("Border fraction"), host.border_spin),
        (tr("Hole count"), host.hole_count_spin),
        (tr("Target hole"), host.target_hole_spin),
        (tr("Hole radius"), host.hole_radius_spin),
        (tr("Hole ring radius"), host.hole_ring_spin),
        (tr("Platform U"), host.platform_u_spin),
        (tr("Platform V"), host.platform_v_spin),
        (tr("Platform radius"), host.platform_r_spin),
        (tr("Fault drop"), host.fault_drop_spin),
        (tr("Interaction margin"), host.interaction_margin_spin),
        (tr("Initial RPM"), host.rpm0_spin),
        (tr("Accel (RPM/s)"), host.accel_spin),
        (tr("Bob radius"), host.bob_radius_spin),
        (tr("Amplitude (deg)"), host.amplitude_spin),
        (tr("Frequency (Hz)"), host.freq_spin),
        (tr("Phase (deg)"), host.phase_spin),
        (tr("Start time (s)"), host.start_t_spin),
        (tr("Rows"), host.rows_spin),
        (tr("Columns"), host.cols_spin),
        (tr("Well radius"), host.well_radius_spin),
        (tr("Well pitch"), host.pitch_spin),
    ):
        form.addRow(label, widget)


def update_arena_field_visibility(host: ArenaPropControls, form: QFormLayout, shape: str) -> None:
    """Show only the dimension and dynamics rows relevant to *shape*."""
    is_maze = shape in _MAZE_SHAPES
    is_barnes = shape == "barnes"
    is_water = shape == "water_maze"
    is_pendulum = shape == "pendulum"
    is_well = shape == "multi_well"
    pairs = (
        (host.width_spin, shape in ("open_field_box", "beam", "operant_lever")),
        (host.length_spin, shape in ("open_field_box", "beam", "rotarod", "pendulum")),
        (
            host.radius_spin,
            shape in ("circular_arena", "barnes", "water_maze", "rotarod", "zone_object"),
        ),
        (host.arm_length_spin, is_maze),
        (host.arm_width_spin, is_maze),
        (host.hub_radius_spin, is_maze),
        (host.arm_count_spin, shape == "radial_arm"),
        (host.wall_spin, shape in ("open_field_box", "circular_arena", "water_maze", "plus_maze")),
        (host.border_spin, shape in ("open_field_box", "circular_arena")),
        (host.hole_count_spin, is_barnes),
        (host.target_hole_spin, is_barnes),
        (host.hole_radius_spin, is_barnes),
        (host.hole_ring_spin, is_barnes),
        (host.platform_u_spin, is_water),
        (host.platform_v_spin, is_water),
        (host.platform_r_spin, is_water),
        (host.fault_drop_spin, shape == "beam"),
        (host.interaction_margin_spin, shape == "zone_object"),
        (host.rpm0_spin, shape == "rotarod"),
        (host.accel_spin, shape == "rotarod"),
        (host.bob_radius_spin, is_pendulum),
        (host.amplitude_spin, is_pendulum),
        (host.freq_spin, is_pendulum),
        (host.phase_spin, is_pendulum),
        (host.start_t_spin, shape in ("rotarod", "pendulum")),
        (host.rows_spin, is_well),
        (host.cols_spin, is_well),
        (host.well_radius_spin, is_well),
        (host.pitch_spin, is_well),
    )
    for widget, visible in pairs:
        form.setRowVisible(widget, visible)


def collect_arena_params(host: ArenaPropControls, shape: str) -> tuple[tuple[str, float], ...]:
    """Return active *shape* parameters from *host*'s spinboxes."""
    params: list[tuple[str, float]] = []
    add = params.append
    if shape in ("open_field_box", "beam", "operant_lever"):
        add(("width", float(host.width_spin.value())))
    if shape in ("open_field_box", "beam", "rotarod", "pendulum"):
        add(("length", float(host.length_spin.value())))
    if shape in ("circular_arena", "barnes", "water_maze", "rotarod", "zone_object"):
        add(("radius", float(host.radius_spin.value())))
    if shape in _MAZE_SHAPES:
        add(("arm_length", float(host.arm_length_spin.value())))
        add(("arm_width", float(host.arm_width_spin.value())))
        add(("hub_radius", float(host.hub_radius_spin.value())))
    if shape == "radial_arm":
        add(("arm_count", float(host.arm_count_spin.value())))
    if shape in ("open_field_box", "circular_arena", "water_maze", "plus_maze"):
        add(("wall_height", float(host.wall_spin.value())))
    if shape in ("open_field_box", "circular_arena"):
        add(("border_fraction", float(host.border_spin.value())))
    if shape == "barnes":
        add(("hole_count", float(host.hole_count_spin.value())))
        add(("target_hole_index", float(host.target_hole_spin.value())))
        add(("hole_radius", float(host.hole_radius_spin.value())))
        add(("hole_ring_radius", float(host.hole_ring_spin.value())))
    if shape == "water_maze":
        add(("platform_u", float(host.platform_u_spin.value())))
        add(("platform_v", float(host.platform_v_spin.value())))
        add(("platform_radius", float(host.platform_r_spin.value())))
    if shape == "beam":
        add(("fault_drop", float(host.fault_drop_spin.value())))
    if shape == "zone_object":
        add(("interaction_margin", float(host.interaction_margin_spin.value())))
    if shape == "rotarod":
        add(("rpm_0", float(host.rpm0_spin.value())))
        add(("accel_rpm_s", float(host.accel_spin.value())))
    if shape == "pendulum":
        add(("bob_radius", float(host.bob_radius_spin.value())))
        add(("amplitude_deg", float(host.amplitude_spin.value())))
        add(("freq_hz", float(host.freq_spin.value())))
        add(("phase_deg", float(host.phase_spin.value())))
    if shape in ("rotarod", "pendulum"):
        add(("start_time_s", float(host.start_t_spin.value())))
    if shape == "multi_well":
        add(("rows", float(host.rows_spin.value())))
        add(("cols", float(host.cols_spin.value())))
        add(("well_radius", float(host.well_radius_spin.value())))
        add(("pitch", float(host.pitch_spin.value())))
    return tuple(params)


def merge_arena_params(
    existing: Sequence[tuple[str, float]],
    active_params: Sequence[tuple[str, float]],
) -> tuple[tuple[str, float], ...]:
    """Overlay *active_params* onto *existing* TOML keys without dropping custom keys."""
    merged = {str(k): float(v) for k, v in existing}
    for k, v in active_params:
        merged[str(k)] = float(v)
    return tuple(merged.items())


def populate_arena_fields(host: ArenaPropControls, prop: ArenaProp) -> None:
    """Populate *host* spinboxes from a saved :class:`ArenaProp`."""
    host.width_spin.setValue(prop.param("width", host.width_spin.value()))
    host.length_spin.setValue(prop.param("length", host.length_spin.value()))
    host.radius_spin.setValue(prop.param("radius", host.radius_spin.value()))
    host.arm_length_spin.setValue(prop.param("arm_length", 200.0))
    host.arm_width_spin.setValue(prop.param("arm_width", 50.0))
    host.hub_radius_spin.setValue(prop.param("hub_radius", 50.0))
    host.arm_count_spin.setValue(max(3, int(round(prop.param("arm_count", 8.0)))))
    host.wall_spin.setValue(prop.param("wall_height", 0.0))
    host.border_spin.setValue(prop.param("border_fraction", 0.20))
    host.hole_count_spin.setValue(int(round(prop.param("hole_count", 20.0))))
    host.target_hole_spin.setValue(int(round(prop.param("target_hole_index", 0.0))))
    host.hole_radius_spin.setValue(prop.param("hole_radius", 25.0))
    host.hole_ring_spin.setValue(prop.param("hole_ring_radius", 380.0))
    host.platform_u_spin.setValue(prop.param("platform_u", 150.0))
    host.platform_v_spin.setValue(prop.param("platform_v", 150.0))
    host.platform_r_spin.setValue(prop.param("platform_radius", 50.0))
    host.fault_drop_spin.setValue(prop.param("fault_drop", 15.0))
    host.interaction_margin_spin.setValue(prop.param("interaction_margin", 30.0))
    host.rpm0_spin.setValue(prop.param("rpm_0", 4.0))
    host.accel_spin.setValue(prop.param("accel_rpm_s", 0.2))
    host.bob_radius_spin.setValue(prop.param("bob_radius", 15.0))
    host.amplitude_spin.setValue(prop.param("amplitude_deg", 30.0))
    host.freq_spin.setValue(prop.param("freq_hz", 0.0))
    host.phase_spin.setValue(prop.param("phase_deg", 0.0))
    host.start_t_spin.setValue(prop.param("start_time_s", 0.0))
    host.rows_spin.setValue(max(1, int(round(prop.param("rows", 4.0)))))
    host.cols_spin.setValue(max(1, int(round(prop.param("cols", 6.0)))))
    host.well_radius_spin.setValue(prop.param("well_radius", 8.0))
    host.pitch_spin.setValue(prop.param("pitch", 20.0))


def _anchor_role(shape: str, step: int) -> str:
    roles: dict[str, tuple[str, ...]] = {
        "y_maze": (tr("central hub"), tr("arm 1 tip"), tr("arm 2 tip"), tr("arm 3 tip")),
        "t_maze": (
            tr("junction hub"),
            tr("stem tip"),
            tr("right arm tip"),
            tr("left arm tip"),
        ),
        "plus_maze": (
            tr("open arm 1 tip"),
            tr("closed arm 1 tip"),
            tr("open arm 2 tip"),
            tr("closed arm 2 tip"),
        ),
        "beam": (tr("beam start"), tr("beam end")),
        "rotarod": (tr("axle end A"), tr("axle end B")),
        "pendulum": (tr("top pivot"), tr("rest bob")),
        "operant_lever": (tr("closed/retracted position"), tr("open/extended position")),
        "multi_well": (
            tr("top-left plate corner"),
            tr("top-right plate corner"),
            tr("bottom-left plate corner"),
            tr("bottom-right plate corner"),
        ),
    }
    seq = roles.get(shape)
    if seq and 0 <= step < len(seq):
        return seq[step]
    return tr("anchor {n}").format(n=step + 1)


def arena_anchor_prompt(shape: str, step: int, is_3d: bool) -> str:
    """Human-readable shape-aware prompt for active arena anchor *step*."""
    total = 2 if shape == "operant_lever" else arena_expected_clicks(shape)
    clamped = min(max(step, 0), max(total - 1, 0))
    role = _anchor_role(shape, clamped)
    where = tr("in >= 2 calibrated cameras") if is_3d else tr("in the camera view")
    return tr("Click {role} ({step}/{total}) {where}, then Next point or Place.").format(
        role=role, step=clamped + 1, total=total, where=where
    )
