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
)
from avialsync.core.calibration import CameraModel
from avialsync.ui.about import docs_url
from avialsync.ui.arena_param_fields import (
    arena_anchor_prompt,
    build_arena_param_fields,
    collect_arena_params,
    merge_arena_params,
    populate_arena_fields,
    update_arena_field_visibility,
)
from avialsync.ui.i18n import tr
from avialsync.ui.prop_overlay import UNNAMED, PropDrawing, PropPixel
from avialsync.ui.step_panel import StepPanel

__all__ = [
    "ArenaPropControls",
    "SceneStep",
    "arena_camera_drawings",
    "arena_placement_prompt",
    "arena_scene_steps",
    "merge_arena_params",
]


class SceneStep(tuple[str, tuple[np.ndarray | None, ...], bool]):
    """A 3-tuple ``(label, positions, closed)`` carrying ``is_solid`` style for 3D."""

    is_solid: bool

    def __new__(
        cls,
        label: str,
        positions: tuple[np.ndarray | None, ...],
        closed: bool,
        *,
        is_solid: bool = True,
    ) -> SceneStep:
        obj = super().__new__(cls, (label, positions, closed))
        obj.is_solid = bool(is_solid)
        return obj


class ArenaPropControls(QWidget):
    """Configure behavioural arena, maze, beam, rotarod, object, and pendulum geometry."""

    start_clicks_requested = Signal()
    previous_point_requested = Signal()
    next_point_requested = Signal()
    undo_click_requested = Signal()
    place_requested = Signal()
    cancel_requested = Signal()

    width_spin: QDoubleSpinBox
    length_spin: QDoubleSpinBox
    radius_spin: QDoubleSpinBox
    arm_length_spin: QDoubleSpinBox
    arm_width_spin: QDoubleSpinBox
    hub_radius_spin: QDoubleSpinBox
    arm_count_spin: QSpinBox
    wall_spin: QDoubleSpinBox
    border_spin: QDoubleSpinBox
    hole_count_spin: QSpinBox
    target_hole_spin: QSpinBox
    hole_radius_spin: QDoubleSpinBox
    hole_ring_spin: QDoubleSpinBox
    platform_u_spin: QDoubleSpinBox
    platform_v_spin: QDoubleSpinBox
    platform_r_spin: QDoubleSpinBox
    fault_drop_spin: QDoubleSpinBox
    interaction_margin_spin: QDoubleSpinBox
    rpm0_spin: QDoubleSpinBox
    accel_spin: QDoubleSpinBox
    bob_radius_spin: QDoubleSpinBox
    amplitude_spin: QDoubleSpinBox
    freq_spin: QDoubleSpinBox
    phase_spin: QDoubleSpinBox
    start_t_spin: QDoubleSpinBox
    rows_spin: QSpinBox
    cols_spin: QSpinBox
    well_radius_spin: QDoubleSpinBox
    pitch_spin: QDoubleSpinBox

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
        build_arena_param_fields(self, form)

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
        update_arena_field_visibility(self, self._form, shape)

    def current_shape(self) -> str:
        return str(self.shape.currentData() or "open_field_box")

    def current_units(self) -> str:
        return str(self.units.currentData() or "")

    def is_3d_mode(self) -> bool:
        return bool(self.placement_mode.currentData() == "calibrated_3d")

    def current_params(self) -> tuple[tuple[str, float], ...]:
        return collect_arena_params(self, self.current_shape())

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
        populate_arena_fields(self, prop)
        self._update_field_visibility()


def arena_placement_prompt(shape: str, step: int, is_3d: bool) -> str:
    """Human-readable prompt for active arena anchor *step*."""
    return arena_anchor_prompt(shape, step, is_3d)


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
        steps.append(SceneStep(lbl, pts, False, is_solid=bool(is_solid)))
    return steps
