"""Inspector controls and 2D/3D wireframe adapters for :class:`ArenaProp` (Phase B3)."""

from __future__ import annotations

import numpy as np
from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.arena_props import (
    ARENA_SHAPE_LABELS,
    ARENA_SHAPES,
    ArenaProp,
    arena_expected_clicks,
)
from avialsync.core.calibration import CameraModel
from avialsync.ui.about import docs_url
from avialsync.ui.i18n import tr
from avialsync.ui.prop_overlay import UNNAMED, PropDrawing, PropPixel
from avialsync.ui.step_panel import StepPanel

__all__ = [
    "ArenaPropControls",
    "arena_camera_drawings",
    "arena_placement_prompt",
    "arena_scene_steps",
]


class ArenaPropControls(QWidget):
    """Configure behavioural arena, maze, beam, rotarod, object, and pendulum geometry."""

    start_clicks_requested = Signal()
    previous_point_requested = Signal()
    next_point_requested = Signal()
    undo_click_requested = Signal()
    place_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAccessibleName(tr("Arena and apparatus editor"))
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        self._form = form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)

        self.shape = QComboBox(self)
        for key in ARENA_SHAPES:
            self.shape.addItem(tr(ARENA_SHAPE_LABELS[key]), key)
        self.shape.setAccessibleName(tr("Arena apparatus shape"))
        self.shape.setAccessibleDescription(
            tr("Choose the standardized behavioural arena, maze, beam, or rotarod shape.")
        )
        form.addRow(tr("Shape"), self.shape)

        self.placement_mode = QComboBox(self)
        self.placement_mode.addItem(tr("Single-camera plane view"), "plane_2d")
        self.placement_mode.addItem(tr("Calibrated multi-camera 3D"), "calibrated_3d")
        self.placement_mode.setAccessibleName(tr("Arena placement mode"))
        self.placement_mode.setAccessibleDescription(
            tr("Place in one camera via perspective homography or in 3D across calibrated views.")
        )
        form.addRow(tr("Placement"), self.placement_mode)

        self.units = QComboBox(self)
        for unit in ("mm", "cm", "m", ""):
            self.units.addItem(unit or tr("Unitless"), unit)
        self.units.setAccessibleName(tr("Arena physical units"))
        self.units.setAccessibleDescription(tr("Physical units for dimensions and derived speeds."))
        form.addRow(tr("Units"), self.units)

        self._build_param_fields(form)
        root.addLayout(form)

        self._build_step_panel(root)
        self.shape.currentIndexChanged.connect(self._update_field_visibility)
        self._update_field_visibility()

    def _build_param_fields(self, form: QFormLayout) -> None:
        self.width_spin = self._dim_spin(400.0, tr("Arena or beam width"))
        self.length_spin = self._dim_spin(400.0, tr("Arena, beam, rod, or pendulum length"))
        self.radius_spin = self._dim_spin(250.0, tr("Arena, pool, rod, or object radius"))
        self.wall_spin = self._dim_spin(0.0, tr("Optional 3D wall height"), minimum=0.0)
        self.border_spin = QDoubleSpinBox(self)
        self.border_spin.setRange(0.05, 0.45)
        self.border_spin.setSingleStep(0.05)
        self.border_spin.setDecimals(2)
        self.border_spin.setValue(0.20)
        self.border_spin.setAccessibleName(tr("Border / thigmotaxis fraction"))
        self.border_spin.setAccessibleDescription(
            tr("Outer rim fraction separating border/rim from center zone.")
        )

        self.hole_count_spin = QSpinBox(self)
        self.hole_count_spin.setRange(3, 64)
        self.hole_count_spin.setValue(20)
        self.hole_count_spin.setAccessibleName(tr("Barnes hole count"))
        self.hole_count_spin.setAccessibleDescription(tr("Total perimeter holes on Barnes maze."))

        self.target_hole_spin = QSpinBox(self)
        self.target_hole_spin.setRange(0, 63)
        self.target_hole_spin.setValue(0)
        self.target_hole_spin.setAccessibleName(tr("Barnes target hole index"))
        self.target_hole_spin.setAccessibleDescription(tr("Zero-based index of the escape hole."))

        self.platform_u_spin = self._dim_spin(150.0, tr("Water-maze platform U"), minimum=-5000.0)
        self.platform_v_spin = self._dim_spin(150.0, tr("Water-maze platform V"), minimum=-5000.0)
        self.platform_r_spin = self._dim_spin(50.0, tr("Water-maze platform radius"))
        self.fault_drop_spin = self._dim_spin(15.0, tr("Beam foot-fault drop threshold"))
        self.rpm0_spin = self._dim_spin(4.0, tr("Rotarod initial RPM"), minimum=0.0)
        self.accel_spin = self._dim_spin(0.2, tr("Rotarod acceleration (RPM/s)"), minimum=0.0)
        self.start_t_spin = self._dim_spin(0.0, tr("Motion start time (s)"), minimum=0.0)

        form.addRow(tr("Width"), self.width_spin)
        form.addRow(tr("Length"), self.length_spin)
        form.addRow(tr("Radius"), self.radius_spin)
        form.addRow(tr("Wall height"), self.wall_spin)
        form.addRow(tr("Border fraction"), self.border_spin)
        form.addRow(tr("Hole count"), self.hole_count_spin)
        form.addRow(tr("Target hole"), self.target_hole_spin)
        form.addRow(tr("Platform U"), self.platform_u_spin)
        form.addRow(tr("Platform V"), self.platform_v_spin)
        form.addRow(tr("Platform radius"), self.platform_r_spin)
        form.addRow(tr("Fault drop"), self.fault_drop_spin)
        form.addRow(tr("Initial RPM"), self.rpm0_spin)
        form.addRow(tr("Accel (RPM/s)"), self.accel_spin)
        form.addRow(tr("Start time (s)"), self.start_t_spin)

    def _dim_spin(self, default: float, name: str, *, minimum: float = 0.0) -> QDoubleSpinBox:
        spin = QDoubleSpinBox(self)
        spin.setRange(minimum, 100000.0)
        spin.setDecimals(2)
        spin.setValue(default)
        spin.setAccessibleName(name)
        spin.setAccessibleDescription(name)
        return spin

    def _build_step_panel(self, root: QVBoxLayout) -> None:
        self.instruction = QLabel(
            tr("Click arena anchors in the camera view(s), then Place arena from clicks."), self
        )
        self.start_clicks = QPushButton(tr("Click arena anchors"), self)
        self.previous_point = QPushButton(tr("Previous point"), self)
        self.next_point = QPushButton(tr("Next point"), self)
        self.undo_click = QPushButton(tr("Undo click"), self)
        self.place_button = QPushButton(tr("Place arena from clicks"), self)
        self.cancel_button = QPushButton(tr("Cancel clicks"), self)
        for btn, desc in (
            (self.start_clicks, tr("Start clicking anchor points for this arena.")),
            (self.previous_point, tr("Return to the previous arena anchor point.")),
            (self.next_point, tr("Advance to the next arena anchor point.")),
            (self.undo_click, tr("Undo the most recent arena anchor click.")),
            (self.place_button, tr("Accept clicked anchors and save the arena geometry.")),
            (self.cancel_button, tr("Discard unfinished arena clicks.")),
        ):
            btn.setAccessibleName(btn.text())
            btn.setAccessibleDescription(desc)

        self.step_panel = StepPanel(tr("Arena placement"), self)
        self.step_panel.use_instruction_label(self.instruction)
        self.step_panel.set_primary(self.place_button)
        self.step_panel.add_secondary(
            [self.start_clicks, self.previous_point, self.next_point, self.undo_click]
        )
        self.step_panel.add_overflow(self.cancel_button)
        self.step_panel.set_learn_more(docs_url("user-guide/index.html#physical-props"))
        root.addWidget(self.step_panel)

        self.start_clicks.clicked.connect(self.start_clicks_requested)
        self.previous_point.clicked.connect(self.previous_point_requested)
        self.next_point.clicked.connect(self.next_point_requested)
        self.undo_click.clicked.connect(self.undo_click_requested)
        self.place_button.clicked.connect(self.place_requested)
        self.cancel_button.clicked.connect(self.cancel_requested)

    def _update_field_visibility(self) -> None:
        shape = str(self.shape.currentData() or "open_field_box")
        show_w = shape in ("open_field_box", "beam")
        show_l = shape in ("open_field_box", "beam", "rotarod", "pendulum")
        show_r = shape in (
            "circular_arena",
            "barnes",
            "water_maze",
            "rotarod",
            "zone_object",
        )
        show_wall = shape in ("open_field_box", "circular_arena", "water_maze")
        show_border = shape in ("open_field_box", "circular_arena")
        show_barnes = shape == "barnes"
        show_water = shape == "water_maze"
        show_beam = shape == "beam"
        show_rota = shape == "rotarod"
        show_start = shape in ("rotarod", "pendulum")
        pairs = (
            (self.width_spin, show_w),
            (self.length_spin, show_l),
            (self.radius_spin, show_r),
            (self.wall_spin, show_wall),
            (self.border_spin, show_border),
            (self.hole_count_spin, show_barnes),
            (self.target_hole_spin, show_barnes),
            (self.platform_u_spin, show_water),
            (self.platform_v_spin, show_water),
            (self.platform_r_spin, show_water),
            (self.fault_drop_spin, show_beam),
            (self.rpm0_spin, show_rota),
            (self.accel_spin, show_rota),
            (self.start_t_spin, show_start),
        )
        for widget, vis in pairs:
            self._form.setRowVisible(widget, vis)

    def current_shape(self) -> str:
        return str(self.shape.currentData() or "open_field_box")

    def current_units(self) -> str:
        return str(self.units.currentData() or "")

    def is_3d_mode(self) -> bool:
        return bool(self.placement_mode.currentData() == "calibrated_3d")

    def current_params(self) -> tuple[tuple[str, float], ...]:
        shape = self.current_shape()
        params: list[tuple[str, float]] = []
        if shape in ("open_field_box", "beam"):
            params.append(("width", float(self.width_spin.value())))
        if shape in ("open_field_box", "beam", "rotarod", "pendulum"):
            params.append(("length", float(self.length_spin.value())))
        if shape in ("circular_arena", "barnes", "water_maze", "rotarod", "zone_object"):
            params.append(("radius", float(self.radius_spin.value())))
        if shape in ("open_field_box", "circular_arena", "water_maze"):
            params.append(("wall_height", float(self.wall_spin.value())))
        if shape in ("open_field_box", "circular_arena"):
            params.append(("border_fraction", float(self.border_spin.value())))
        if shape == "barnes":
            params.append(("hole_count", float(self.hole_count_spin.value())))
            params.append(("target_hole_index", float(self.target_hole_spin.value())))
        if shape == "water_maze":
            params.append(("platform_u", float(self.platform_u_spin.value())))
            params.append(("platform_v", float(self.platform_v_spin.value())))
            params.append(("platform_radius", float(self.platform_r_spin.value())))
        if shape == "beam":
            params.append(("fault_drop", float(self.fault_drop_spin.value())))
        if shape == "rotarod":
            params.append(("rpm_0", float(self.rpm0_spin.value())))
            params.append(("accel_rpm_s", float(self.accel_spin.value())))
        if shape in ("rotarod", "pendulum"):
            params.append(("start_time_s", float(self.start_t_spin.value())))
        return tuple(params)

    def set_fields(self, prop: ArenaProp) -> None:
        idx = self.shape.findData(prop.shape)
        if idx >= 0:
            self.shape.setCurrentIndex(idx)
        mode_idx = self.placement_mode.findData("calibrated_3d" if prop.has_3d() else "plane_2d")
        if mode_idx >= 0:
            self.placement_mode.setCurrentIndex(mode_idx)
        u_idx = self.units.findData(prop.units)
        if u_idx >= 0:
            self.units.setCurrentIndex(u_idx)
        self.width_spin.setValue(prop.param("width", self.width_spin.value()))
        self.length_spin.setValue(prop.param("length", self.length_spin.value()))
        self.radius_spin.setValue(prop.param("radius", self.radius_spin.value()))
        self.wall_spin.setValue(prop.param("wall_height", 0.0))
        self.border_spin.setValue(prop.param("border_fraction", 0.20))
        self.hole_count_spin.setValue(int(round(prop.param("hole_count", 20.0))))
        self.target_hole_spin.setValue(int(round(prop.param("target_hole_index", 0.0))))
        self.platform_u_spin.setValue(prop.param("platform_u", 150.0))
        self.platform_v_spin.setValue(prop.param("platform_v", 150.0))
        self.platform_r_spin.setValue(prop.param("platform_radius", 50.0))
        self.fault_drop_spin.setValue(prop.param("fault_drop", 15.0))
        self.rpm0_spin.setValue(prop.param("rpm_0", 4.0))
        self.accel_spin.setValue(prop.param("accel_rpm_s", 0.2))
        self.start_t_spin.setValue(prop.param("start_time_s", 0.0))
        self._update_field_visibility()


def arena_placement_prompt(shape: str, step: int, is_3d: bool) -> str:
    """Human-readable prompt for active arena anchor *step*."""
    total = arena_expected_clicks(shape)
    mode_hint = tr("in >= 2 calibrated cameras") if is_3d else tr("in the camera view")
    return tr("Click arena anchor {step}/{total} {where}, then Next point or Place.").format(
        step=min(step + 1, total), total=total, where=mode_hint
    )


def arena_camera_drawings(
    prop: ArenaProp,
    camera_name: str,
    camera_model: CameraModel | None,
    time_s: float,
) -> list[PropDrawing]:
    """Convert :meth:`ArenaProp.wireframe_2d` and clicked anchors into :data:`PropDrawing` items."""
    drawings: list[PropDrawing] = []
    short = prop.name if len(prop.name) <= 12 else prop.name[:11] + "…"
    named_once = False
    for polyline, is_solid in prop.wireframe_2d(
        camera_name, camera_model=camera_model, time_s=time_s
    ):
        pixels: tuple[PropPixel, ...] = tuple(
            (float(px), float(py), bool(is_solid)) for px, py in polyline
        )
        lbl = short if (is_solid and not named_once) else ""
        if lbl:
            named_once = True
        drawings.append((lbl, pixels, False))
    cam_clicks = [c for c in prop.clicks if c.camera == camera_name]
    if cam_clicks:
        click_pixels: tuple[PropPixel, ...] = tuple((c.x, c.y, True) for c in cam_clicks)
        drawings.append((UNNAMED if named_once else short, click_pixels, False))
    return drawings


def arena_scene_steps(
    prop: ArenaProp, time_s: float
) -> list[tuple[str, tuple[np.ndarray | None, ...], bool]]:
    """Convert :meth:`ArenaProp.wireframe_3d` into 3D view steps."""
    if not prop.has_3d():
        return []
    short = prop.name if len(prop.name) <= 12 else prop.name[:11] + "…"
    steps: list[tuple[str, tuple[np.ndarray | None, ...], bool]] = []
    named_once = False
    for polyline, is_solid in prop.wireframe_3d(time_s=time_s):
        lbl = short if (is_solid and not named_once) else ""
        if lbl:
            named_once = True
        pts = tuple(np.asarray(pt, dtype=np.float64) for pt in polyline)
        steps.append((lbl, pts, False))
    return steps
