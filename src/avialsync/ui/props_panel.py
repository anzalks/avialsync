"""Non-modal editor for individually clicked physical-prop steps."""

from __future__ import annotations

import math

from PySide6.QtCore import QSize, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.arena_props import ArenaProp
from avialsync.core.physical_props import (
    BallProp,
    BeltProp,
    Ladder,
    LadderPoint,
    LadderSupport,
    Point3,
    PropStore,
    StepIrregularity,
)
from avialsync.core.prop_file import prop_kind
from avialsync.ui.about import docs_url
from avialsync.ui.action_button import ActionButton
from avialsync.ui.arena_prop_controls import ArenaPropControls
from avialsync.ui.ball_placement_controls import BallPlacementControls
from avialsync.ui.belt_placement_controls import BeltPlacementControls
from avialsync.ui.empty_note import WRAP_WIDTH_PX, EmptyNote
from avialsync.ui.i18n import tr
from avialsync.ui.ladder_pattern_controls import LadderPatternControls
from avialsync.ui.optical_prop_controls import OpticalPropControls
from avialsync.ui.prop_record_controls import PropRecordActions
from avialsync.ui.step_panel import StepPanel


def support_text(support: LadderSupport) -> str:
    """The translated name of a ladder support layout."""
    return {
        "none": tr("No support bars"),
        "side_rails": tr("Side rails at rung ends"),
        "centre_beam": tr("Centre beam under rungs"),
    }[support]


def irregular_text(tag: StepIrregularity) -> str:
    """The translated name of a step's irregularity tag; empty when regular."""
    return {
        "": "",
        "missing": tr("missing rung"),
        "raised": tr("raised"),
        "lowered": tr("lowered"),
        "shifted": tr("shifted sideways"),
        "other": tr("irregular"),
    }[tag]


class _NarrowList(QListWidget):
    """A list that prefers the page's wrap width, not Qt's 256 px default.

    Preferred, not Expanding, vertically: an empty step list took every spare
    pixel of the page, so the controls below it sat under a screen of nothing.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def sizeHint(self) -> QSize:  # noqa: N802
        hint = super().sizeHint()
        hint.setWidth(min(hint.width(), WRAP_WIDTH_PX))
        hint.setHeight(min(hint.height(), _LIST_ROWS * max(1, self.sizeHintForRow(0), 20)))
        return hint


#: Rows a list shows before it scrolls; more is a page of empty rows when new.
_LIST_ROWS = 4


class _CurrentPageStack(QWidget):
    """Editor pages where only the page on show takes space.

    A ``QStackedWidget`` sizes to its tallest page, and its layout answers the
    parent's height-for-width with every page's wrapped text: the belt editor
    is twice the ladder editor's height, so the ladder page carried the belt's
    height as a screen of empty list. Hidden widgets take no part in a box
    layout, so showing one page at a time sizes the stack to that page.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._pages: list[QWidget] = []

    def addWidget(self, page: QWidget) -> int:  # noqa: N802 -- QStackedWidget's name
        self._pages.append(page)
        self._layout.addWidget(page)
        page.setVisible(len(self._pages) == 1)
        return len(self._pages) - 1

    def setCurrentWidget(self, page: QWidget) -> None:  # noqa: N802
        for candidate in self._pages:
            candidate.setVisible(candidate is page)

    def currentWidget(self) -> QWidget | None:  # noqa: N802
        return next((page for page in self._pages if not page.isHidden()), None)


class PropsPanel(QWidget):
    """Kind-specific controls for physical props in the shared inspector."""

    create_requested = Signal(str, bool)
    place_requested = Signal(str, str, bool)
    previous_point_requested = Signal()
    next_point_requested = Signal()
    undo_click_requested = Signal()
    calibration_requested = Signal()
    save_step_requested = Signal()
    save_next_step_requested = Signal()
    ladder_support_requested = Signal(str, str)
    step_irregular_requested = Signal(str, str, str)
    belt_placement_requested = Signal(str)
    rung_count_requested = Signal(str, int, bool)
    cancel_step_requested = Signal()
    remove_step_requested = Signal(str, str)
    reclick_step_requested = Signal(str, str)
    relabel_step_requested = Signal(str, str, str)
    move_step_requested = Signal(str, str, int)
    save_record_requested = Signal(str, str)
    belt_bind_requested = Signal()
    ball_bind_requested = Signal()
    visual_track_requested = Signal(str, str)
    visual_clear_requested = Signal(str, str)
    visual_lap_requested = Signal(str)
    motion_check_requested = Signal(str, str)
    motion_fit_requested = Signal(str, str)
    motion_apply_requested = Signal(str, str)
    prop_selected = Signal(str, str)
    remove_prop_requested = Signal(str, str)
    new_prop_requested = Signal()
    rename_prop_requested = Signal(str, str)

    def __init__(self, store: PropStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._store = store
        self._motion_proposals: dict[str, str] = {}
        # Whether clicks are being collected (a step, a placement), and whether
        # anything at all is in progress that Cancel could discard.
        self._drafting = False
        self._busy = False
        self._can_previous = False
        self._can_undo_click = False
        self._saving_available = False
        self._draft_new_record = False
        self._arena_anchors_ready = False
        self.setAccessibleName(tr("Physical props inspector"))
        root_layout = QVBoxLayout(self)
        self.kind = QComboBox(self)
        self.kind.addItem(tr("Horizontal ladder"), "ladder")
        self.kind.addItem(tr("Wheel"), "wheel")
        self.kind.addItem(tr("Belt"), "belt")
        self.kind.addItem(tr("Ball"), "ball")
        self.kind.addItem(tr("Arena / Apparatus"), "arena")
        self.kind.setAccessibleName(tr("Physical prop kind"))
        self.kind.setAccessibleDescription(tr("Choose the apparatus to add."))
        self.name = QLineEdit(self)
        self.name.setPlaceholderText(tr("Prop name"))
        self.name.setAccessibleName(tr("Physical prop name"))
        self.name.setAccessibleDescription(tr("A unique name for this recording."))
        self.create_button = QPushButton(tr("Add ladder"), self)
        self.create_button.setAccessibleName(self.create_button.text())
        self.create_button.clicked.connect(
            lambda checked: self.create_requested.emit(self.name.text().strip(), checked)
        )
        self.name_row = QWidget(self)
        name_row = QHBoxLayout(self.name_row)
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.addWidget(self.name)
        name_row.addWidget(self.create_button)
        self.ladders = QComboBox(self)
        self.ladders.setAccessibleName(tr("Saved props of this kind"))
        self.ladders.setAccessibleDescription(tr("Select a saved prop of the selected kind."))
        self.ladders.currentIndexChanged.connect(self._on_saved_combo_changed)
        self.new_prop_button = QPushButton(tr("New"), self)
        self.new_prop_button.setAccessibleName(tr("Start a new prop draft"))
        self.new_prop_button.setAccessibleDescription(
            tr("Clear selection to enter a new prop without overwriting the saved one.")
        )
        self.new_prop_button.clicked.connect(self.new_prop_requested)
        self.rename_prop_button = QPushButton(tr("Rename…"), self)
        self.rename_prop_button.setAccessibleName(tr("Rename selected saved prop"))
        self.rename_prop_button.setAccessibleDescription(
            tr("Rename the currently selected physical prop (undoable).")
        )
        self.rename_prop_button.clicked.connect(
            lambda: self.rename_prop_requested.emit(
                str(self.kind.currentData()), self.current_prop()
            )
        )
        # Labelled, in the order they are used: what kind, which saved one,
        # or a name for a new one.
        self._header_form = header = QFormLayout()
        header.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        header.addRow(tr("Kind"), self.kind)
        header.addRow(tr("Saved"), self.ladders)
        header.addRow(tr("Name"), self.name_row)
        root_layout.addLayout(header)
        self.records = PropRecordActions(self)
        record_row = QFormLayout()
        record_row.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        record_row.addRow(self.records.save_button, self.records.remove_button)
        record_row.addRow(self.new_prop_button, self.rename_prop_button)
        root_layout.addLayout(record_row)
        self.records.save_requested.connect(
            lambda: self.save_record_requested.emit(
                str(self.kind.currentData()), self.current_prop()
            )
        )
        self.records.remove_requested.connect(
            lambda: self.remove_prop_requested.emit(
                str(self.kind.currentData()), self.current_prop()
            )
        )
        self.calibrate_button = QPushButton(tr("Choose Calibration…"), self)
        self.calibrate_button.setAccessibleName(tr("Choose camera calibration"))
        self.calibrate_button.setAccessibleDescription(
            tr("Import or compute a multi-camera calibration for 3D physical props.")
        )
        self.calibrate_button.clicked.connect(self.calibration_requested)
        self.calibrate_button.hide()
        root_layout.addWidget(self.calibrate_button)
        self.pick_features_button = ActionButton(self)
        root_layout.addWidget(self.pick_features_button)
        self.calibrate_roi_button = ActionButton(self)
        root_layout.addWidget(self.calibrate_roi_button)
        self.map_physical_pose_button = ActionButton(self)
        root_layout.addWidget(self.map_physical_pose_button)
        self.empty_note = EmptyNote(
            tr("No props yet. Choose a kind, type a name, and press Add to place one."), self
        )
        root_layout.addWidget(self.empty_note)
        self.editor_stack = _CurrentPageStack(self)
        root_layout.addWidget(self.editor_stack)
        self.ladder_editor = QWidget(self.editor_stack)
        layout = QVBoxLayout(self.ladder_editor)
        # The panel already has the outer margin; a second one inside each page
        # put the belt and ball editors a few pixels past a 280 px sidebar.
        layout.setContentsMargins(0, 0, 0, 0)
        self.steps = _NarrowList(self)
        self.steps.setAccessibleName(tr("Clicked ladder steps"))
        self.steps.setAccessibleDescription(
            tr("Steps stay in the order placed; each preserves its own camera clicks.")
        )
        layout.addWidget(self.steps)
        support_form = QFormLayout()
        self.ladder_support = QComboBox(self)
        for support in ("none", "side_rails", "centre_beam"):
            self.ladder_support.addItem(support_text(support), support)
        self.ladder_support.setAccessibleName(tr("Ladder support bars"))
        self.ladder_support.setAccessibleDescription(
            tr("Draw a rail through each rung end, or one beam under the rung middles.")
        )
        self.ladder_support.activated.connect(self._support_chosen)
        support_form.addRow(tr("Support"), self.ladder_support)
        layout.addLayout(support_form)
        self.pattern_controls = LadderPatternControls(self.ladder_editor)
        self.rung_count = self.pattern_controls.count
        self.rung_mode = self.pattern_controls.mode
        self.extrapolate = self.pattern_controls.apply
        self.pattern_controls.requested.connect(
            lambda count, between: self.rung_count_requested.emit(
                self.current_prop(), count, between
            )
        )
        layout.addWidget(self.pattern_controls)
        form = QFormLayout()
        self.step_label = QLineEdit(self)
        self.step_label.setAccessibleName(tr("Step label"))
        self.step_label.setAccessibleDescription(tr("Name the next foothold, rung, or outline."))
        form.addRow(tr("Step label"), self.step_label)
        self.closed = QCheckBox(tr("Close outline"), self)
        self.closed.setAccessibleName(self.closed.text())
        self.closed.setAccessibleDescription(tr("Join the last clicked point to the first."))
        form.addRow(self.closed)
        self.step_irregular = QComboBox(self)
        self.step_irregular.addItem(tr("Regular"), "")
        for tag in ("missing", "raised", "lowered", "shifted", "other"):
            self.step_irregular.addItem(irregular_text(tag).capitalize(), tag)
        self.step_irregular.setAccessibleName(tr("Step regularity"))
        self.step_irregular.setAccessibleDescription(
            tr("Tag a place where the ladder departs from its regular pattern.")
        )
        form.addRow(tr("Regularity"), self.step_irregular)
        layout.addLayout(form)
        self.add_point = QPushButton(tr("Click foothold"), self)
        self.add_rung = QPushButton(tr("Click rung ends"), self)
        self.previous_point = QPushButton(tr("Previous point"), self)
        self.next_point = QPushButton(tr("Next point"), self)
        self.undo_click = QPushButton(tr("Undo click"), self)
        self.save_step = QPushButton(tr("Save step"), self)
        self.save_next_step = QPushButton(tr("Save and next step"), self)
        self.save_next_step.setAccessibleDescription(
            tr("Save this step and start clicking the next one of the same kind.")
        )
        self.previous_point.setAccessibleDescription(
            tr("Return to the previous point on this step to add or adjust a camera click.")
        )
        self.undo_click.setAccessibleDescription(
            tr("Remove the most recent camera click from this step.")
        )
        self.tag_step = QPushButton(tr("Set selected step's regularity"), self)
        self.cancel_step = QPushButton(tr("Cancel clicks"), self)
        self.remove_step = QPushButton(tr("Remove step"), self)
        self.reclick_step = QPushButton(tr("Re-click selected step"), self)
        self.relabel_step = QPushButton(tr("Rename selected step"), self)
        self.up = QPushButton(tr("Move step up"), self)
        self.down = QPushButton(tr("Move step down"), self)
        for button in (
            self.add_point,
            self.add_rung,
            self.previous_point,
            self.next_point,
            self.undo_click,
            self.save_step,
            self.save_next_step,
            self.cancel_step,
            self.reclick_step,
            self.relabel_step,
            self.tag_step,
            self.remove_step,
            self.up,
            self.down,
        ):
            button.setAccessibleName(button.text())
        self.status = QLabel(tr("Click each point in the cameras where it is visible."), self)
        # Saving and removing a whole prop stay visible for every kind.
        self.ladder_steps = StepPanel(tr("Ladder steps"), self.ladder_editor)
        self.ladder_steps.use_instruction_label(self.status)
        self.ladder_steps.set_primary(self.save_next_step)
        self.ladder_steps.add_secondary(
            [
                self.add_point,
                self.add_rung,
                self.previous_point,
                self.next_point,
                self.undo_click,
                self.save_step,
            ]
        )
        for button in (
            self.cancel_step,
            self.reclick_step,
            self.relabel_step,
            self.tag_step,
            self.up,
            self.down,
        ):
            self.ladder_steps.add_overflow(button)
        self.ladder_steps.add_overflow(self.remove_step, destructive=True)
        self.ladder_steps.set_learn_more(docs_url("user-guide/index.html#physical-props"))
        layout.addWidget(self.ladder_steps)
        self.add_point.clicked.connect(lambda: self._place(False))
        self.add_rung.clicked.connect(lambda: self._place(True))
        self.previous_point.clicked.connect(self.previous_point_requested)
        self.next_point.clicked.connect(self.next_point_requested)
        self.undo_click.clicked.connect(self.undo_click_requested)
        self.save_step.clicked.connect(self.save_step_requested)
        self.save_next_step.clicked.connect(self.save_next_step_requested)
        self.tag_step.clicked.connect(self._tag_selected_step)
        self.steps.currentRowChanged.connect(self._show_step_tag)
        self.steps.currentRowChanged.connect(lambda _row: self._update_step_enablement())
        self.step_label.textChanged.connect(lambda _text: self._update_step_enablement())
        self.cancel_step.clicked.connect(self.cancel_step_requested)
        self.remove_step.clicked.connect(self._remove_selected_step)
        self.reclick_step.clicked.connect(self._reclick_selected_step)
        self.relabel_step.clicked.connect(self._relabel_selected_step)
        self.up.clicked.connect(lambda: self._move_selected_step(-1))
        self.down.clicked.connect(lambda: self._move_selected_step(1))
        self.editor_stack.addWidget(self.ladder_editor)
        self._build_belt_editor()
        self._build_ball_editor()
        # Labels such as "Distance per reading unit" beside a six-decimal spin
        # box needed 327 px in a 280 px sidebar. A row that does not fit puts
        # its label above its field instead of forcing the panel wider.
        for form in self.findChildren(QFormLayout):
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        for spin in self.findChildren(QDoubleSpinBox):
            spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            spin.setMinimumWidth(88)
        self.kind.currentIndexChanged.connect(self._kind_changed)
        self._kind_changed()
        self.refresh()

    @staticmethod
    def _coordinate(parent: QWidget, name: str) -> QDoubleSpinBox:
        field = QDoubleSpinBox(parent)
        field.setRange(-1_000_000_000.0, 1_000_000_000.0)
        field.setDecimals(4)
        field.setKeyboardTracking(False)
        field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        field.setMinimumWidth(88)
        field.setAccessibleName(name)
        return field

    @staticmethod
    def _point(fields: list[QDoubleSpinBox]) -> Point3:
        return (float(fields[0].value()), float(fields[1].value()), float(fields[2].value()))

    @staticmethod
    def _units(parent: QWidget) -> QComboBox:
        combo = QComboBox(parent)
        combo.addItem(tr("Calibration units"), "")
        for unit in ("mm", "cm", "m"):
            combo.addItem(unit, unit)
        combo.setAccessibleName(tr("Prop geometry units"))
        return combo

    def _build_belt_editor(self) -> None:
        self.belt_editor = QWidget(self.editor_stack)
        layout = QVBoxLayout(self.belt_editor)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        self.belt_geometry_mode = QComboBox(self.belt_editor)
        self.belt_geometry_mode.addItem(tr("Two rollers placed in 3D"), "rollers")
        self.belt_geometry_mode.addItem(tr("Two rollers in one camera view"), "side")
        self.belt_geometry_mode.addItem(tr("Legacy point path"), "path")
        self.belt_geometry_mode.setAccessibleName(tr("Belt geometry model"))
        self.belt_geometry_mode.setAccessibleDescription(
            tr(
                "Place measured rollers from calibrated cameras, or in one camera's "
                "side view without calibration."
            )
        )
        form.addRow(tr("Geometry"), self.belt_geometry_mode)
        self.belt_units = self._units(self.belt_editor)
        self.belt_closed = QCheckBox(tr("Closed return path"), self.belt_editor)
        self.belt_closed.setAccessibleName(self.belt_closed.text())
        form.addRow(tr("Units"), self.belt_units)
        form.addRow(self.belt_closed)
        layout.addLayout(form)
        measure_form = QFormLayout()
        self.belt_centre_distance = QDoubleSpinBox(self.belt_editor)
        self.belt_centre_distance.setRange(0.0, 1_000_000_000.0)
        self.belt_centre_distance.setDecimals(4)
        self.belt_centre_distance.setSpecialValueText(tr("From clicks"))
        self.belt_centre_distance.setAccessibleName(tr("Measured roller centre distance"))
        self.belt_centre_distance.setAccessibleDescription(
            tr("Distance between the two roller axles, measured on the apparatus.")
        )
        measure_form.addRow(tr("Centre distance"), self.belt_centre_distance)
        self.belt_radius = QDoubleSpinBox(self.belt_editor)
        self.belt_radius.setRange(0.0, 1_000_000_000.0)
        self.belt_radius.setDecimals(4)
        self.belt_radius.setAccessibleName(tr("Measured roller radius"))
        measure_form.addRow(tr("Roller radius"), self.belt_radius)
        self.belt_measure_controls = QWidget(self.belt_editor)
        self.belt_measure_controls.setLayout(measure_form)
        layout.addWidget(self.belt_measure_controls)
        self.belt_placement = BeltPlacementControls(self.belt_editor)
        self.belt_placement.start.clicked.connect(
            lambda: self.belt_placement_requested.emit(
                str(self.belt_geometry_mode.currentData() or "")
            )
        )
        self.belt_placement.previous_point.clicked.connect(self.previous_point_requested)
        self.belt_placement.next_point.clicked.connect(self.next_point_requested)
        self.belt_placement.undo_click.clicked.connect(self.undo_click_requested)
        self.belt_placement.place.clicked.connect(self.save_step_requested)
        self.belt_placement.cancel.clicked.connect(self.cancel_step_requested)
        layout.addWidget(self.belt_placement)
        roller_form = QFormLayout()
        self.belt_first_fields = [
            self._coordinate(self.belt_editor, tr("First roller centre {axis}").format(axis=axis))
            for axis in ("X", "Y", "Z")
        ]
        self.belt_second_fields = [
            self._coordinate(self.belt_editor, tr("Second roller centre {axis}").format(axis=axis))
            for axis in ("X", "Y", "Z")
        ]
        for axis, first, second in zip(
            ("X", "Y", "Z"), self.belt_first_fields, self.belt_second_fields, strict=True
        ):
            roller_form.addRow(tr("First centre {axis}").format(axis=axis), first)
            roller_form.addRow(tr("Second centre {axis}").format(axis=axis), second)
        self.belt_roller_controls = QWidget(self.belt_editor)
        self.belt_roller_controls.setLayout(roller_form)
        layout.addWidget(self.belt_roller_controls)
        self.belt_geometry_mode.currentIndexChanged.connect(self._update_belt_geometry_mode)
        self.belt_vertices = _NarrowList(self.belt_editor)
        self.belt_vertices.setAccessibleName(tr("Belt support path vertices"))
        self.belt_vertices.setAccessibleDescription(
            tr("Declared points in order along the fixed belt support path.")
        )
        self.belt_vertices.setMinimumHeight(72)
        layout.addWidget(self.belt_vertices)
        point_form = QFormLayout()
        self.belt_point_fields = [
            self._coordinate(self.belt_editor, tr("Belt point X")),
            self._coordinate(self.belt_editor, tr("Belt point Y")),
            self._coordinate(self.belt_editor, tr("Belt point Z")),
        ]
        for axis, field in zip(("X", "Y", "Z"), self.belt_point_fields, strict=True):
            point_form.addRow(tr("Point {axis}").format(axis=axis), field)
        layout.addLayout(point_form)
        # Rows, not fields, are what geometry mode hides: hiding the fields alone
        # left "Point X / Y / Z" labels standing beside nothing.
        self._belt_point_form = point_form
        # One per line, as every other action in this panel: three of these
        # side by side needed 435 px in a 280 px sidebar.
        point_buttons = QVBoxLayout()
        self.belt_add_vertex = QPushButton(tr("Add path point"), self.belt_editor)
        self.belt_update_vertex = QPushButton(tr("Update selected point"), self.belt_editor)
        self.belt_remove_vertex = QPushButton(tr("Remove selected point"), self.belt_editor)
        for button in (self.belt_add_vertex, self.belt_update_vertex, self.belt_remove_vertex):
            button.setAccessibleName(button.text())
            point_buttons.addWidget(button)
        layout.addLayout(point_buttons)
        self.belt_path_controls = (
            self.belt_closed,
            self.belt_vertices,
            *self.belt_point_fields,
            self.belt_add_vertex,
            self.belt_update_vertex,
            self.belt_remove_vertex,
        )
        surface_form = QFormLayout()
        self.belt_width = QDoubleSpinBox(self.belt_editor)
        self.belt_width.setRange(0.0, 1_000_000_000.0)
        self.belt_width.setDecimals(4)
        self.belt_width.setSpecialValueText(tr("No surface mesh"))
        self.belt_width.setAccessibleName(tr("Measured belt surface width"))
        self.belt_width.setAccessibleDescription(
            tr("Width across the belt path, in the selected calibration units.")
        )
        surface_form.addRow(tr("Surface width"), self.belt_width)
        self.belt_normal_fields = [
            self._coordinate(self.belt_editor, tr("Belt surface normal X")),
            self._coordinate(self.belt_editor, tr("Belt surface normal Y")),
            self._coordinate(self.belt_editor, tr("Belt surface normal Z")),
        ]
        self.belt_normal_controls = QWidget(self.belt_editor)
        normal_form = QFormLayout(self.belt_normal_controls)
        normal_form.setContentsMargins(0, 0, 0, 0)
        for axis, field in zip(("X", "Y", "Z"), self.belt_normal_fields, strict=True):
            normal_form.addRow(tr("Surface normal {axis}").format(axis=axis), field)
        layout.addLayout(surface_form)
        layout.addWidget(self.belt_normal_controls)
        self._update_belt_geometry_mode()
        direction_form = QFormLayout()
        self.belt_direction_fields = [
            self._coordinate(self.belt_editor, tr("Belt travel direction X")),
            self._coordinate(self.belt_editor, tr("Belt travel direction Y")),
            self._coordinate(self.belt_editor, tr("Belt travel direction Z")),
        ]
        for axis, field in zip(("X", "Y", "Z"), self.belt_direction_fields, strict=True):
            direction_form.addRow(tr("Travel direction {axis}").format(axis=axis), field)
        layout.addLayout(direction_form)
        self.belt_motion_status = QLabel(
            tr("Surface motion is unknown until displacement evidence is bound."),
            self.belt_editor,
        )
        self.belt_motion_status.setWordWrap(True)
        layout.addWidget(self.belt_motion_status)
        motion_form = QFormLayout()
        self.belt_channel = QComboBox(self.belt_editor)
        self.belt_channel.setAccessibleName(tr("Belt displacement channel"))
        self.belt_channel.setAccessibleDescription(
            tr("Choose the loaded channel that measures signed belt travel.")
        )
        motion_form.addRow(tr("Displacement channel"), self.belt_channel)
        self.belt_reference_distance = self._coordinate(
            self.belt_editor, tr("Belt mark distance along path on reference frame")
        )
        motion_form.addRow(tr("Mark distance along path"), self.belt_reference_distance)
        self.belt_scale = QDoubleSpinBox(self.belt_editor)
        self.belt_scale.setRange(0.000001, 1_000_000_000.0)
        self.belt_scale.setDecimals(6)
        self.belt_scale.setValue(1.0)
        self.belt_scale.setAccessibleName(tr("Belt distance per channel unit"))
        self.belt_scale.setAccessibleDescription(
            tr("Enter path distance moved for one unit of displacement reading.")
        )
        motion_form.addRow(tr("Distance per reading unit"), self.belt_scale)
        layout.addLayout(motion_form)
        self.bind_belt = QPushButton(tr("Bind displacement at current frame"), self.belt_editor)
        self.bind_belt.setAccessibleName(self.bind_belt.text())
        self.bind_belt.setAccessibleDescription(
            tr("Use the displayed frame as the reference for belt displacement.")
        )
        self.bind_belt.clicked.connect(self.belt_bind_requested)
        self.check_belt = QPushButton(tr("Check belt mark on later frame"), self.belt_editor)
        self.check_belt.setAccessibleName(self.check_belt.text())
        self.check_belt.setAccessibleDescription(
            tr("Click the identified mark on a later displayed frame to measure prediction error.")
        )
        self.check_belt.clicked.connect(
            lambda: self.motion_check_requested.emit("belt", self.current_prop())
        )
        self.fit_belt_motion = QPushButton(tr("Fit belt motion to video"), self.belt_editor)
        self.fit_belt_motion.setAccessibleName(self.fit_belt_motion.text())
        self.fit_belt_motion.setAccessibleDescription(
            tr("Propose belt displacement phase and scale from saved video checks.")
        )
        self.fit_belt_motion.clicked.connect(
            lambda: self.motion_fit_requested.emit("belt", self.current_prop())
        )
        self.apply_belt_motion = QPushButton(tr("Apply proposed belt fit"), self.belt_editor)
        self.apply_belt_motion.setAccessibleName(self.apply_belt_motion.text())
        self.apply_belt_motion.setAccessibleDescription(
            tr("Accept the reviewed belt motion correction as one undoable edit.")
        )
        self.apply_belt_motion.clicked.connect(
            lambda: self.motion_apply_requested.emit("belt", self.current_prop())
        )
        self.track_belt = QPushButton(tr("Track belt mark from camera clicks"), self.belt_editor)
        self.track_belt.setAccessibleName(self.track_belt.text())
        self.track_belt.setAccessibleDescription(
            tr("Click the same material mark in two calibrated cameras on each observed frame.")
        )
        self.track_belt.clicked.connect(
            lambda: self.visual_track_requested.emit("belt", self.current_prop())
        )
        lap_form = QFormLayout()
        self.belt_lap = QSpinBox(self.belt_editor)
        self.belt_lap.setRange(-1_000_000, 1_000_000)
        self.belt_lap.setAccessibleName(tr("Belt visual lap count"))
        self.belt_lap.setAccessibleDescription(
            tr("Whole laps of the identified mark since the visual reference frame.")
        )
        self.set_belt_lap = QPushButton(tr("Set lap count on current frame"), self.belt_editor)
        self.set_belt_lap.setAccessibleName(self.set_belt_lap.text())
        self.set_belt_lap.clicked.connect(
            lambda: self.visual_lap_requested.emit(self.current_prop())
        )
        lap_form.addRow(tr("Laps"), self.belt_lap)
        layout.addLayout(lap_form)
        self.clear_belt_visual = QPushButton(tr("Clear belt visual track"), self.belt_editor)
        self.clear_belt_visual.setAccessibleName(self.clear_belt_visual.text())
        self.clear_belt_visual.clicked.connect(
            lambda: self.visual_clear_requested.emit("belt", self.current_prop())
        )
        self.belt_steps = StepPanel(tr("Belt"), self.belt_editor)
        self.belt_steps.set_instruction(
            tr("Save the belt's path, then bind or track how its surface moves.")
        )
        self.belt_steps.set_primary(self.track_belt)
        self.belt_steps.add_secondary(
            [
                self.bind_belt,
                self.check_belt,
                self.fit_belt_motion,
                self.apply_belt_motion,
                self.set_belt_lap,
            ]
        )
        self.belt_steps.add_overflow(self.clear_belt_visual, destructive=True)
        self.belt_steps.set_learn_more(docs_url("user-guide/index.html#physical-props"))
        layout.addWidget(self.belt_steps)
        self.belt_add_vertex.clicked.connect(self._append_belt_vertex)
        self.belt_update_vertex.clicked.connect(self._replace_belt_vertex)
        self.belt_remove_vertex.clicked.connect(self._remove_belt_vertex)
        self.belt_vertices.currentRowChanged.connect(self._show_belt_vertex)
        self.belt_channel.currentIndexChanged.connect(self._update_motion_enablement)
        self.editor_stack.addWidget(self.belt_editor)

    def _build_ball_editor(self) -> None:
        self.ball_editor = QWidget(self.editor_stack)
        layout = QVBoxLayout(self.ball_editor)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        self.ball_units = self._units(self.ball_editor)
        self.ball_centre_fields = [
            self._coordinate(self.ball_editor, tr("Ball centre X")),
            self._coordinate(self.ball_editor, tr("Ball centre Y")),
            self._coordinate(self.ball_editor, tr("Ball centre Z")),
        ]
        for axis, field in zip(("X", "Y", "Z"), self.ball_centre_fields, strict=True):
            form.addRow(tr("Centre {axis}").format(axis=axis), field)
        self.ball_radius = QDoubleSpinBox(self.ball_editor)
        self.ball_radius.setRange(0.0001, 1_000_000_000.0)
        self.ball_radius.setDecimals(4)
        self.ball_radius.setKeyboardTracking(False)
        self.ball_radius.setAccessibleName(tr("Ball radius"))
        form.addRow(tr("Radius"), self.ball_radius)
        form.addRow(tr("Units"), self.ball_units)
        layout.addLayout(form)
        self.ball_placement = BallPlacementControls(self.ball_editor)
        layout.addWidget(self.ball_placement)
        self.ball_motion_status = QLabel(
            tr("Orientation is unknown until surface landmarks or orientation evidence are bound."),
            self.ball_editor,
        )
        self.ball_motion_status.setWordWrap(True)
        layout.addWidget(self.ball_motion_status)
        motion_form = QFormLayout()
        self.ball_channels = [QComboBox(self.ball_editor) for _ in range(4)]
        for component, combo in zip(("w", "x", "y", "z"), self.ball_channels, strict=True):
            combo.setAccessibleName(
                tr("Ball quaternion {component} channel").format(component=component)
            )
            combo.setAccessibleDescription(
                tr("Choose one component of a synchronized orientation quaternion.")
            )
            motion_form.addRow(tr("Orientation {component}").format(component=component), combo)
        self.ball_mark_fields = [
            self._coordinate(self.ball_editor, tr("Ball surface mark {axis}").format(axis=axis))
            for axis in ("X", "Y", "Z")
        ]
        for field in self.ball_mark_fields:
            field.setAccessibleDescription(
                tr("World direction of the identified mark on the reference frame.")
            )
        self.ball_mark_fields[0].setValue(1.0)
        for axis, field in zip(("X", "Y", "Z"), self.ball_mark_fields, strict=True):
            motion_form.addRow(tr("Mark direction {axis}").format(axis=axis), field)
        self.ball_invert_quaternion = QCheckBox(
            tr("Invert orientation quaternion"), self.ball_editor
        )
        self.ball_invert_quaternion.setAccessibleName(self.ball_invert_quaternion.text())
        self.ball_invert_quaternion.setAccessibleDescription(
            tr("Invert body-frame sensor quaternions before rotating the surface mark.")
        )
        motion_form.addRow(self.ball_invert_quaternion)
        layout.addLayout(motion_form)
        self.bind_ball = QPushButton(tr("Bind orientation at current frame"), self.ball_editor)
        self.bind_ball.setAccessibleName(self.bind_ball.text())
        self.bind_ball.setAccessibleDescription(
            tr("Use four synchronized orientation readings on the displayed frame.")
        )
        self.bind_ball.clicked.connect(self.ball_bind_requested)
        self.check_ball = QPushButton(tr("Check ball mark on later frame"), self.ball_editor)
        self.check_ball.setAccessibleName(self.check_ball.text())
        self.check_ball.setAccessibleDescription(
            tr("Click the identified ball mark on a later frame to measure prediction error.")
        )
        self.check_ball.clicked.connect(
            lambda: self.motion_check_requested.emit("ball", self.current_prop())
        )
        self.fit_ball_motion = QPushButton(tr("Fit ball motion to video"), self.ball_editor)
        self.fit_ball_motion.setAccessibleName(self.fit_ball_motion.text())
        self.fit_ball_motion.setAccessibleDescription(
            tr("Propose a fixed sensor-axis correction from saved video checks.")
        )
        self.fit_ball_motion.clicked.connect(
            lambda: self.motion_fit_requested.emit("ball", self.current_prop())
        )
        self.apply_ball_motion = QPushButton(tr("Apply proposed ball fit"), self.ball_editor)
        self.apply_ball_motion.setAccessibleName(self.apply_ball_motion.text())
        self.apply_ball_motion.setAccessibleDescription(
            tr("Accept the reviewed ball motion correction as one undoable edit.")
        )
        self.apply_ball_motion.clicked.connect(
            lambda: self.motion_apply_requested.emit("ball", self.current_prop())
        )
        self.ball_visual_mark = QComboBox(self.ball_editor)
        for index, label in enumerate(("A", "B", "C")):
            self.ball_visual_mark.addItem(tr("Surface mark {label}").format(label=label), index)
        self.ball_visual_mark.setAccessibleName(tr("Ball visual landmark identity"))
        self.ball_visual_mark.setAccessibleDescription(
            tr("Choose the same surface mark identity at the reference and later frames.")
        )
        layout.addWidget(self.ball_visual_mark)
        self.track_ball = QPushButton(tr("Track ball mark from camera clicks"), self.ball_editor)
        self.track_ball.setAccessibleName(self.track_ball.text())
        self.track_ball.setAccessibleDescription(
            tr("Click each of three named marks in two calibrated cameras per observed frame.")
        )
        self.track_ball.clicked.connect(
            lambda: self.visual_track_requested.emit("ball", self.current_prop())
        )
        self.clear_ball_visual = QPushButton(tr("Clear ball visual track"), self.ball_editor)
        self.clear_ball_visual.setAccessibleName(self.clear_ball_visual.text())
        self.clear_ball_visual.clicked.connect(
            lambda: self.visual_clear_requested.emit("ball", self.current_prop())
        )
        self.ball_steps = StepPanel(tr("Ball"), self.ball_editor)
        self.ball_steps.set_instruction(
            tr("Save the ball's geometry, then bind or track how it turns.")
        )
        self.ball_steps.set_primary(self.track_ball)
        self.ball_steps.add_secondary(
            [
                self.bind_ball,
                self.check_ball,
                self.fit_ball_motion,
                self.apply_ball_motion,
            ]
        )
        self.ball_steps.add_overflow(self.clear_ball_visual, destructive=True)
        self.ball_steps.set_learn_more(docs_url("user-guide/index.html#physical-props"))
        layout.addWidget(self.ball_steps)
        # The stack is sized for the longer belt page. Keep the ball controls
        # together at the top instead of distributing the surplus between forms.
        layout.addStretch()
        self.editor_stack.addWidget(self.ball_editor)
        self.arena_editor = ArenaPropControls(self.editor_stack)
        self.editor_stack.addWidget(self.arena_editor)
        self.optical_controls = OpticalPropControls(self)
        panel_layout = self.layout()
        if panel_layout is not None:
            panel_layout.addWidget(self.optical_controls)
        for combo in self.ball_channels:
            combo.currentIndexChanged.connect(self._update_motion_enablement)

    def _append_belt_vertex(self) -> None:
        point = tuple(float(field.value()) for field in self.belt_point_fields)
        self.belt_vertices.addItem(", ".join(f"{value:g}" for value in point))
        self.belt_vertices.setCurrentRow(self.belt_vertices.count() - 1)

    def _update_belt_geometry_mode(self) -> None:
        mode = self.belt_geometry_mode.currentData()
        self.belt_roller_controls.setVisible(mode == "rollers")
        self.belt_measure_controls.setVisible(mode in ("rollers", "side"))
        self.belt_placement.set_mode(str(mode))
        self.belt_normal_controls.setVisible(mode != "side")
        for widget in self.belt_path_controls:
            widget.setVisible(mode == "path")
        for field in self.belt_point_fields:
            self._belt_point_form.setRowVisible(field, mode == "path")

    def _replace_belt_vertex(self) -> None:
        row = self.belt_vertices.currentRow()
        if row < 0:
            return
        point = tuple(float(field.value()) for field in self.belt_point_fields)
        self.belt_vertices.item(row).setText(", ".join(f"{value:g}" for value in point))

    def _remove_belt_vertex(self) -> None:
        row = self.belt_vertices.currentRow()
        if row >= 0:
            self.belt_vertices.takeItem(row)

    def _show_belt_vertex(self, row: int) -> None:
        if 0 <= row < self.belt_vertices.count():
            values = [float(value) for value in self.belt_vertices.item(row).text().split(", ")]
            for field, value in zip(self.belt_point_fields, values, strict=True):
                field.setValue(value)

    def belt_values(
        self,
    ) -> tuple[
        tuple[tuple[float, float, float], ...],
        bool,
        str,
        Point3 | None,
        float | None,
        Point3 | None,
        tuple[Point3, Point3, float] | None,
    ]:
        vertices: tuple[Point3, ...] = tuple(
            (
                float(values[0]),
                float(values[1]),
                float(values[2]),
            )
            for row in range(self.belt_vertices.count())
            for values in (self.belt_vertices.item(row).text().split(", "),)
        )
        direction_values: Point3 = (
            float(self.belt_direction_fields[0].value()),
            float(self.belt_direction_fields[1].value()),
            float(self.belt_direction_fields[2].value()),
        )
        direction = None if all(value == 0.0 for value in direction_values) else direction_values
        width = float(self.belt_width.value()) or None
        normal = self._point(self.belt_normal_fields) if width else None
        mode = self.belt_geometry_mode.currentData()
        rollers: tuple[Point3, Point3, float] | None = None
        if mode == "rollers":
            rollers = (
                self._point(self.belt_first_fields),
                self._point(self.belt_second_fields),
                float(self.belt_radius.value()),
            )
        elif mode == "side":
            # A one-camera belt lives in its own side plane: x from hub 1 to
            # hub 2, y up. Only the measurements give it size.
            rollers = (
                (0.0, 0.0, 0.0),
                (float(self.belt_centre_distance.value()), 0.0, 0.0),
                float(self.belt_radius.value()),
            )
            normal = (0.0, 1.0, 0.0) if width else None
        return (
            vertices,
            self.belt_closed.isChecked(),
            str(self.belt_units.currentData() or ""),
            direction,
            width,
            normal,
            rollers,
        )

    def set_belt_fields(self, belt: BeltProp) -> None:
        mode = (
            "side"
            if belt.side_view is not None
            else "rollers"
            if belt.rollers is not None
            else "path"
        )
        self.belt_geometry_mode.setCurrentIndex(self.belt_geometry_mode.findData(mode))
        if belt.rollers is not None:
            self.belt_centre_distance.setValue(belt.rollers.run_length)
            for fields, values in (
                (self.belt_first_fields, belt.rollers.first),
                (self.belt_second_fields, belt.rollers.second),
            ):
                for field, value in zip(fields, values, strict=True):
                    field.setValue(value)
            self.belt_radius.setValue(belt.rollers.radius)
        self.belt_vertices.clear()
        for vertex in belt.track.vertices:
            self.belt_vertices.addItem(", ".join(f"{value:g}" for value in vertex))
        self.belt_closed.setChecked(belt.track.closed)
        self.belt_units.setCurrentIndex(max(0, self.belt_units.findData(belt.units)))
        direction = belt.travel_direction or (0.0, 0.0, 0.0)
        for field, value in zip(self.belt_direction_fields, direction, strict=True):
            field.setValue(value)
        self.belt_width.setValue(belt.surface_width or 0.0)
        self.belt_placement.show_saved(belt)
        for field, value in zip(
            self.belt_normal_fields, belt.surface_normal or (0.0, 0.0, 0.0), strict=True
        ):
            field.setValue(value)
        binding = belt.binding
        self.belt_reference_distance.setValue(binding.reference_distance if binding else 0.0)
        self.belt_scale.setValue(binding.units_per_reading if binding else 1.0)
        if binding is not None:
            self.select_channel(self.belt_channel, (binding.source_id, binding.channel))
        if belt.visual_frames:
            solved = sum(len(frame.point.clicks) >= 2 for frame in belt.visual_frames)
            self.belt_motion_status.setText(
                tr("Visual belt track: {solved}/{total} frames have two camera clicks.").format(
                    solved=solved, total=len(belt.visual_frames)
                )
            )
        elif binding and binding.checks:
            last = binding.checks[-1]
            self.belt_motion_status.setText(
                tr("Bound; {count} checks. Last: {residual:.1f} px (frame {frame}).").format(
                    count=len(binding.checks), residual=last.residual_px, frame=last.frame
                )
            )
        elif binding:
            self.belt_motion_status.setText(tr("Displacement bound; no later-frame checks yet."))
        else:
            self.belt_motion_status.setText(
                tr("Surface motion is unknown until displacement evidence is bound.")
            )
        self.check_belt.setEnabled(binding is not None)
        self._update_motion_enablement()

    def ball_values(self) -> tuple[tuple[float, float, float], float, str]:
        centre = (
            float(self.ball_centre_fields[0].value()),
            float(self.ball_centre_fields[1].value()),
            float(self.ball_centre_fields[2].value()),
        )
        return centre, float(self.ball_radius.value()), str(self.ball_units.currentData() or "")

    def set_ball_fields(self, ball: BallProp) -> None:
        for field, value in zip(self.ball_centre_fields, ball.surface.centre, strict=True):
            field.setValue(value)
        self.ball_radius.setValue(ball.surface.radius)
        self.ball_units.setCurrentIndex(max(0, self.ball_units.findData(ball.units)))
        mark = ball.surface_marks[0] if ball.surface_marks else (1.0, 0.0, 0.0)
        for field, value in zip(self.ball_mark_fields, mark, strict=True):
            field.setValue(value)
        binding = ball.binding
        self.ball_invert_quaternion.setChecked(
            bool(getattr(binding, "invert_quaternion", False)) if binding is not None else False
        )
        if binding is not None:
            for combo, channel in zip(self.ball_channels, binding.channels, strict=True):
                self.select_channel(combo, (binding.source_id, channel))
        if ball.visual_frames:
            solved = sum(
                all(len(mark.clicks) >= 2 for mark in frame.marks) for frame in ball.visual_frames
            )
            self.ball_motion_status.setText(
                tr("Visual ball track: {solved}/{total} frames have three stereo marks.").format(
                    solved=solved, total=len(ball.visual_frames)
                )
            )
        elif binding and binding.checks:
            last = binding.checks[-1]
            self.ball_motion_status.setText(
                tr("Bound; {count} checks. Last: {residual:.1f} px (frame {frame}).").format(
                    count=len(binding.checks), residual=last.residual_px, frame=last.frame
                )
            )
        elif binding:
            self.ball_motion_status.setText(tr("Orientation bound; no later-frame checks yet."))
        else:
            self.ball_motion_status.setText(
                tr("Orientation is unknown until four orientation channels are bound.")
            )
        self.check_ball.setEnabled(binding is not None)
        self._update_motion_enablement()

    def set_motion_channels(self, channels: list[tuple[str, str, str]]) -> None:
        """Populate binding choices from live plot readers, retaining selections."""
        for combo in (self.belt_channel, *self.ball_channels):
            current = combo.currentData()
            combo.clear()
            combo.addItem(tr("Choose channel"), None)
            for source, channel, label in channels:
                combo.addItem(label, (source, channel))
            self.select_channel(combo, current)
        self._update_motion_enablement()

    def set_motion_proposal(self, name: str, description: str | None) -> None:
        """Show whether the selected prop has a reviewable video-motion proposal."""
        if description is None:
            self._motion_proposals.pop(name, None)
        else:
            self._motion_proposals[name] = description
        if name == self.current_prop():
            selected = self._store.get(name)
            if isinstance(selected, BeltProp):
                self.belt_motion_status.setText(description or self.belt_motion_status.text())
            elif isinstance(selected, BallProp):
                self.ball_motion_status.setText(description or self.ball_motion_status.text())
        self._update_motion_enablement()

    def _update_motion_enablement(self) -> None:
        """Expose missing binding inputs before an unavailable gesture."""
        selected = self._store.get(self.current_prop())
        belt_ready = isinstance(selected, BeltProp) and self.belt_channel.currentData() is not None
        self.bind_belt.setEnabled(belt_ready)
        self.bind_belt.setToolTip(
            "" if belt_ready else tr("Save a belt and choose a displacement channel first.")
        )
        visual_belt_ready = isinstance(selected, BeltProp) and selected.travel_direction is not None
        if visual_belt_ready and isinstance(selected, BeltProp):
            assert selected.travel_direction is not None
            tangent = tuple(
                b - a
                for a, b in zip(selected.track.vertices[0], selected.track.vertices[1], strict=True)
            )
            alignment = sum(a * b for a, b in zip(tangent, selected.travel_direction, strict=True))
            visual_belt_ready = abs(alignment) >= 1e-9 * math.hypot(*tangent)
        self.track_belt.setEnabled(visual_belt_ready)
        self.track_belt.setToolTip(
            "" if visual_belt_ready else tr("Save a belt with a path travel direction first.")
        )
        belt_binding = selected.binding if isinstance(selected, BeltProp) else None
        belt_checked = belt_binding is not None
        self.check_belt.setEnabled(belt_checked)
        self.check_belt.setToolTip(
            "" if belt_checked else tr("Bind belt displacement before checking a later frame.")
        )
        belt_fit_ready = belt_binding is not None and len(belt_binding.checks) >= 3
        self.fit_belt_motion.setEnabled(belt_fit_ready)
        self.fit_belt_motion.setToolTip(
            ""
            if belt_fit_ready
            else tr("Save at least three belt video checks before fitting motion.")
        )
        proposed = bool(self._motion_proposals.get(self.current_prop()))
        self.apply_belt_motion.setEnabled(belt_checked and proposed)
        self.apply_belt_motion.setToolTip(
            "" if proposed else tr("Fit belt motion to video before applying a proposal.")
        )
        keys = [combo.currentData() for combo in self.ball_channels]
        chosen = [key for key in keys if key is not None]
        ball_ready = (
            isinstance(selected, BallProp)
            and len(chosen) == 4
            and len({key[0] for key in chosen}) == 1
            and len({key[1] for key in chosen}) == 4
        )
        self.bind_ball.setEnabled(ball_ready)
        self.bind_ball.setToolTip(
            "" if ball_ready else tr("Save a ball and choose four channels from one source first.")
        )
        self.track_ball.setEnabled(isinstance(selected, BallProp))
        ball_binding = selected.binding if isinstance(selected, BallProp) else None
        ball_checked = ball_binding is not None
        self.check_ball.setEnabled(ball_checked)
        self.check_ball.setToolTip(
            "" if ball_checked else tr("Bind ball orientation before checking a later frame.")
        )
        ball_fit_ready = ball_binding is not None and len(ball_binding.checks) >= 3
        self.fit_ball_motion.setEnabled(ball_fit_ready)
        self.fit_ball_motion.setToolTip(
            ""
            if ball_fit_ready
            else tr("Save at least three ball video checks before fitting motion.")
        )
        self.apply_ball_motion.setEnabled(ball_checked and proposed)
        self.apply_ball_motion.setToolTip(
            "" if proposed else tr("Fit ball motion to video before applying a proposal.")
        )
        # Decided here, from the selection, rather than only when a prop's
        # fields are loaded: with none selected they stayed enabled and did nothing.
        belt_tracked = isinstance(selected, BeltProp) and bool(selected.visual_frames)
        self.clear_belt_visual.setEnabled(belt_tracked)
        self.set_belt_lap.setEnabled(
            belt_tracked and isinstance(selected, BeltProp) and selected.track.closed
        )
        self.clear_ball_visual.setEnabled(
            isinstance(selected, BallProp) and bool(selected.visual_frames)
        )

    @staticmethod
    def select_channel(combo: QComboBox, key: tuple[str, str] | None) -> None:
        """Select a tuple key without QVariant's unreliable tuple comparison."""
        for index in range(combo.count()):
            if combo.itemData(index) == key:
                combo.setCurrentIndex(index)
                return
        combo.setCurrentIndex(0)

    def set_wheel_placing(self, placing: bool) -> None:
        """Reflect wheel placement state on the kind-sensitive Add button."""
        blocked = self.create_button.blockSignals(True)
        try:
            self.create_button.setChecked(placing)
        finally:
            self.create_button.blockSignals(blocked)
        self.kind.setEnabled(not placing)
        self._update_create_button()

    def _update_create_button(self) -> None:
        kind = str(self.kind.currentData() or "ladder")
        if kind == "wheel":
            text = (
                tr("Cancel wheel placement") if self.create_button.isChecked() else tr("Add wheel")
            )
            description = tr("Start or cancel wheel placement in the video panes")
        else:
            text = tr("Add ladder")
            description = tr("Add a horizontal ladder to this recording")
        self.create_button.setText(text)
        self.create_button.setAccessibleName(text)
        self.create_button.setAccessibleDescription(description)

    def _refresh_empty_note(self) -> None:
        """Say what fills the page while it is empty; wheels have their own page."""
        kind = str(self.kind.currentData() or "ladder")
        if kind == "arena":
            msg = tr("Name the arena, click anchors in the camera view(s), then Place.")
        elif kind in ("belt", "ball"):
            msg = tr("Enter a name and geometry, then choose Save.")
        else:
            msg = tr("Name a ladder and choose Add ladder, then click its steps.")
        self.empty_note.setText(msg)
        self.empty_note.setVisible(kind != "wheel" and not any(True for _ in self._store))

    def _kind_changed(self) -> None:
        self._draft_new_record = False
        kind = str(self.kind.currentData() or "ladder")
        self.name.clear()
        self.name.setVisible(kind != "wheel")
        name_label = self._header_form.labelForField(self.name_row)
        if name_label is not None:
            name_label.setVisible(kind != "wheel")
        self._refresh_empty_note()
        self.editor_stack.setVisible(kind != "wheel")
        self.create_button.setVisible(kind in {"ladder", "wheel"})
        self.create_button.setCheckable(kind == "wheel")
        self._update_create_button()
        page = {
            "ladder": self.ladder_editor,
            "belt": self.belt_editor,
            "ball": self.ball_editor,
            "arena": self.arena_editor,
        }
        if kind in page:
            self.editor_stack.setCurrentWidget(page[kind])
            for widget in page.values():
                policy = (
                    QSizePolicy.Policy.Preferred
                    if widget is page[kind]
                    else QSizePolicy.Policy.Ignored
                )
                widget.setSizePolicy(policy, policy)
            self.editor_stack.adjustSize()
        self.refresh()

    def _place(self, rung: bool) -> None:
        name = self.current_prop()
        if name:
            self.place_requested.emit(name, self.step_label.text().strip(), rung)

    def current_prop(self) -> str:
        """The selected saved prop's stable name."""
        return str(self.ladders.currentData() or "")

    def _selected_step(self) -> str:
        item = self.steps.currentItem()
        return str(item.data(0x0100) or "") if item is not None else ""

    def _remove_selected_step(self) -> None:
        if self.current_prop() and self._selected_step():
            self.remove_step_requested.emit(self.current_prop(), self._selected_step())

    def _reclick_selected_step(self) -> None:
        if self.current_prop() and self._selected_step():
            self.reclick_step_requested.emit(self.current_prop(), self._selected_step())

    def _relabel_selected_step(self) -> None:
        if self.current_prop() and self._selected_step() and self.step_label.text().strip():
            self.relabel_step_requested.emit(
                self.current_prop(), self._selected_step(), self.step_label.text().strip()
            )

    def _tag_selected_step(self) -> None:
        if self.current_prop() and self._selected_step():
            self.step_irregular_requested.emit(
                self.current_prop(),
                self._selected_step(),
                str(self.step_irregular.currentData() or ""),
            )

    def _show_step_tag(self, _row: int) -> None:
        """Show the selected step's own label and tag so editing starts from it."""
        prop = self._store.get(self.current_prop())
        step_id = self._selected_step()
        if not isinstance(prop, Ladder) or not step_id:
            return
        step = next((item for item in prop.steps if item.step_id == step_id), None)
        if step is not None:
            if not self._drafting:
                self.step_label.setText(step.label)
            self.step_irregular.setCurrentIndex(
                max(0, self.step_irregular.findData(step.irregular))
            )

    def _support_chosen(self, _index: int) -> None:
        if self.current_prop():
            self.ladder_support_requested.emit(
                self.current_prop(), str(self.ladder_support.currentData() or "none")
            )

    def _move_selected_step(self, offset: int) -> None:
        if self.current_prop() and self._selected_step():
            self.move_step_requested.emit(self.current_prop(), self._selected_step(), offset)

    def begin_new_prop_draft(self) -> None:
        """Unselect saved props so edits configure a brand-new prop record."""
        self._draft_new_record = True
        self.ladders.blockSignals(True)
        self.ladders.setCurrentIndex(-1)
        self.ladders.blockSignals(False)
        self.name.clear()
        if self.kind.currentData() != "wheel":
            self.name.setFocus()
        self._refresh_steps()
        self._update_record_availability()
        self._update_step_enablement()
        self._update_motion_enablement()

    def refresh(self) -> None:
        """Reflect the accepted store, preserving the current selection or new-prop draft."""
        selected = self.current_prop()
        kind = str(self.kind.currentData() or "ladder")
        self.ladders.blockSignals(True)
        self.ladders.clear()
        for prop in self._store:
            if prop_kind(prop) == kind:
                self.ladders.addItem(prop.name, prop.name)
        if self._draft_new_record:
            self.ladders.setCurrentIndex(-1)
        else:
            at = self.ladders.findData(selected)
            self.ladders.setCurrentIndex(at if at >= 0 else (0 if self.ladders.count() else -1))
        self.ladders.blockSignals(False)
        self._refresh_empty_note()
        self._update_record_availability()
        self._refresh_steps()
        self._update_step_enablement()
        if not self._draft_new_record and not self._drafting:
            self._selection_changed()
        self._update_motion_enablement()

    def select(self, name: str) -> None:
        """Select a saved prop in the current kind page."""
        self._draft_new_record = False
        index = self.ladders.findData(name)
        if index >= 0:
            if self.ladders.currentIndex() == index:
                self._selection_changed()
            else:
                self.ladders.setCurrentIndex(index)

    def select_prop(self, name: str, kind: str) -> None:
        """Switch to and select one newly accepted prop."""
        self._draft_new_record = False
        index = self.kind.findData(kind)
        if index >= 0 and index != self.kind.currentIndex():
            self.kind.setCurrentIndex(index)
        self.select(name)

    def _on_saved_combo_changed(self, index: int) -> None:
        if index >= 0:
            self._draft_new_record = False
        self._selection_changed()

    def _selection_changed(self) -> None:
        kind = str(self.kind.currentData() or "")
        name = str(self.ladders.currentData() or "")
        self.prop_selected.emit(kind, name)
        self._update_record_availability()

    def install_prop_features_action(self, action: QAction) -> None:
        """Bind the live Pick Prop Tracking Features action directly in Props (Rule 15)."""
        self.pick_features_button.set_action(action)
        self.pick_features_button.setAccessibleName(
            action.text().replace("&", "").rstrip("…").strip()
        )
        self.pick_features_button.setAccessibleDescription(action.toolTip())

    def install_roi_calibration_action(self, action: QAction) -> None:
        """Bind the live Calibrate Physical Space from ROI action directly in Props (Rule 15)."""
        self.calibrate_roi_button.set_action(action)
        self.calibrate_roi_button.setAccessibleName(
            action.text().replace("&", "").rstrip("…").strip()
        )
        self.calibrate_roi_button.setAccessibleDescription(action.toolTip())

    def install_physical_pose_action(self, action: QAction) -> None:
        """Bind the live Map Tracking to Physical Space action directly in Props (Rule 15)."""
        self.map_physical_pose_button.set_action(action)
        self.map_physical_pose_button.setAccessibleName(
            action.text().replace("&", "").rstrip("…").strip()
        )
        self.map_physical_pose_button.setAccessibleDescription(action.toolTip())

    def set_calibration_needed(self, needed: bool) -> None:
        """Show a calibration button when >= 2 cameras are open without calibration."""
        self.calibrate_button.setVisible(bool(needed))

    def show_status(self, message: str) -> None:
        """Surface status feedback on the active prop page as well as the step label."""
        self.status.setText(message)
        kind = str(self.kind.currentData() or "ladder")
        if kind == "belt":
            self.belt_steps.set_instruction(message)
        elif kind == "ball":
            self.ball_steps.set_instruction(message)
        elif kind == "arena":
            self.arena_editor.step_panel.set_instruction(message)

    def set_activity(
        self,
        drafting: bool,
        busy: bool,
        *,
        can_previous: bool = False,
        can_undo_click: bool = False,
    ) -> None:
        """Say whether clicks are being collected, and whether anything is in progress.

        *drafting* is a step or a belt placement taking clicks; *busy* also
        covers a motion check or a visual track, which Cancel discards too.
        """
        self._drafting = drafting
        self._busy = busy or drafting
        self._can_previous = bool(can_previous)
        self._can_undo_click = bool(can_undo_click)
        self._update_step_enablement()

    def set_arena_anchors_ready(self, ready: bool) -> None:
        """Enable top Save for an unplaced Arena only once >= 2 anchors are clicked."""
        self._arena_anchors_ready = bool(ready)
        self._update_record_availability()

    def set_saving_available(self, available: bool) -> None:
        """Offer explicit saving only after a recording folder is available."""
        self._saving_available = available
        self._update_record_availability()

    def _update_record_availability(self) -> None:
        kind = str(self.kind.currentData() or "ladder")
        selected = None if self._draft_new_record else self._store.get(self.current_prop())
        exists = selected is not None and prop_kind(selected) == kind
        self.rename_prop_button.setEnabled(exists)
        self.rename_prop_button.setToolTip(
            self.rename_prop_button.accessibleDescription()
            if exists
            else tr("Select a saved prop first.")
        )
        can_new = (
            self.create_button.isEnabled()
            if kind == "wheel"
            else (self.ladders.count() > 0 and not self._draft_new_record)
        )
        self.new_prop_button.setEnabled(can_new)
        self.new_prop_button.setToolTip(
            self.new_prop_button.accessibleDescription()
            if can_new
            else tr("Already configuring a new prop.")
            if self._draft_new_record
            else tr("No saved props yet; enter details below to add the first one.")
        )
        if kind == "arena":
            placed_arena = isinstance(selected, ArenaProp) and bool(
                selected.clicks or selected.points_3d
            )
            can_save = self._saving_available and (placed_arena or self._arena_anchors_ready)
            save_reason = (
                tr("Open a camera video or 3D tracking recording before saving a prop.")
                if not self._saving_available
                else tr("Click arena anchors in the camera view(s) before saving.")
            )
        else:
            can_save = self._saving_available and (exists or kind in ("belt", "ball"))
            save_reason = (
                tr("Open a camera video or 3D tracking recording before saving a prop.")
                if not self._saving_available
                else tr("Select a saved prop first.")
            )
        self.records.set_available(
            can_save=can_save,
            can_remove=exists,
            save_reason=save_reason,
        )

    def set_pattern_draft(self, pending: tuple[LadderPoint, ...], *, blocked: bool = False) -> None:
        """Preview complete pending clicks without adopting them as saved evidence."""
        ladder = self._store.get(self.current_prop())
        self.pattern_controls.set_context(
            ladder if isinstance(ladder, Ladder) else None, pending, blocked=blocked
        )

    def _update_step_enablement(self) -> None:
        """Offer each step command only when it has something to act on (D-107).

        The ladder editor is on show before any ladder exists, and each of these
        used to accept the click and then do nothing, without saying why.
        """
        prop_obj = self._store.get(self.current_prop())
        has_ladder = isinstance(prop_obj, Ladder)
        sel_step_id = self._selected_step()
        cur_step = (
            next((s for s in prop_obj.steps if s.step_id == sel_step_id), None)
            if isinstance(prop_obj, Ladder) and sel_step_id
            else None
        )
        has_step = cur_step is not None
        typed_label = self.step_label.text().strip()
        can_relabel = bool(cur_step is not None and typed_label and typed_label != cur_step.label)
        row = self.steps.currentRow()
        no_ladder = tr("Add a ladder first.")
        no_step = tr("Select a saved step first.")
        no_clicks = tr("Start clicking a step first.")
        offers = (
            (self.add_point, has_ladder, no_ladder),
            (self.add_rung, has_ladder, no_ladder),
            (self.reclick_step, has_step, no_step),
            (self.tag_step, has_step, no_step),
            (self.remove_step, has_step, no_step),
            (
                self.relabel_step,
                can_relabel,
                tr("Select a saved step and type its new label first."),
            ),
            (self.up, has_step and row > 0, no_step),
            (self.down, has_step and 0 <= row < self.steps.count() - 1, no_step),
            (
                self.previous_point,
                self._drafting and self._can_previous,
                tr("Already on the first point.") if self._drafting else no_clicks,
            ),
            (self.next_point, self._drafting, no_clicks),
            (
                self.undo_click,
                self._drafting and self._can_undo_click,
                tr("No clicks to undo yet.") if self._drafting else no_clicks,
            ),
            (self.save_step, self._drafting, no_clicks),
            (self.save_next_step, self._drafting, no_clicks),
            (self.cancel_step, self._busy, tr("Nothing is being clicked.")),
            (
                self.belt_placement.previous_point,
                self._drafting and self._can_previous,
                tr("Already on the first placement point.")
                if self._drafting
                else tr("Start placement clicks first."),
            ),
            (self.belt_placement.next_point, self._drafting, tr("Start placement clicks first.")),
            (
                self.belt_placement.undo_click,
                self._drafting and self._can_undo_click,
                tr("No placement clicks to undo yet.")
                if self._drafting
                else tr("Start placement clicks first."),
            ),
            (self.belt_placement.place, self._drafting, tr("Start placement clicks first.")),
            (self.belt_placement.cancel, self._busy, tr("Nothing is being clicked.")),
            (
                self.arena_editor.previous_point,
                self._drafting and self._can_previous,
                tr("Already on the first anchor.") if self._drafting else no_clicks,
            ),
            (self.arena_editor.next_point, self._drafting, no_clicks),
            (
                self.arena_editor.undo_click,
                self._drafting and self._can_undo_click,
                tr("No clicks to undo yet.") if self._drafting else no_clicks,
            ),
            (self.arena_editor.place_button, self._drafting, no_clicks),
            (self.arena_editor.cancel_button, self._busy, tr("Nothing is being clicked.")),
            (
                self.ball_placement.previous_point,
                self._drafting and self._can_previous,
                tr("Already on the first ball point.") if self._drafting else no_clicks,
            ),
            (self.ball_placement.next_point, self._drafting, no_clicks),
            (
                self.ball_placement.undo_click,
                self._drafting and self._can_undo_click,
                tr("No clicks to undo yet.") if self._drafting else no_clicks,
            ),
            (self.ball_placement.place, self._drafting, no_clicks),
            (self.ball_placement.cancel, self._busy, tr("Nothing is being clicked.")),
        )
        for button, ready, reason in offers:
            button.setEnabled(ready)
            button.setToolTip(button.accessibleDescription() if ready else reason)

    def _refresh_steps(self) -> None:
        selected = self._selected_step()
        prop = self._store.get(self.current_prop())
        self.steps.clear()
        for control in (self.ladder_support, self.pattern_controls):
            control.setEnabled(isinstance(prop, Ladder))
        self.pattern_controls.set_context(prop if isinstance(prop, Ladder) else None)
        if not isinstance(prop, Ladder):
            return
        blocked = self.ladder_support.blockSignals(True)
        self.ladder_support.setCurrentIndex(max(0, self.ladder_support.findData(prop.support)))
        self.ladder_support.blockSignals(blocked)
        for step in prop.steps:
            clicks = sum(len(point.clicks) for point in step.points)
            solved = sum(point.xyz is not None for point in step.points)
            text = tr("{label} — {clicks} clicks; {solved}/{points} points in 3D").format(
                label=step.label, clicks=clicks, solved=solved, points=len(step.points)
            )
            if step.irregular:
                text = tr("{step} · {tag}").format(step=text, tag=irregular_text(step.irregular))
            self.steps.addItem(text)
            item = self.steps.item(self.steps.count() - 1)
            item.setData(0x0100, step.step_id)
            if solved < len(step.points):
                item.setToolTip(
                    tr(
                        "Unsolved points stay in their clicked cameras until more "
                        "calibrated views are clicked."
                    )
                )
            else:
                worst = max(point.error_px or 0.0 for point in step.points)
                item.setToolTip(
                    tr(
                        "All points located in 3D; largest reprojection error {error:.1f} px."
                    ).format(error=worst)
                )
        for index in range(self.steps.count()):
            if self.steps.item(index).data(0x0100) == selected:
                self.steps.setCurrentRow(index)
                break


class PropsTab(QScrollArea):
    """Keep the inspector usable in the compact 640×480 workspace."""

    def __init__(
        self,
        panel: PropsPanel,
        wheel_tab: QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        content = QWidget(self)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(panel)
        if wheel_tab is not None:
            layout.addWidget(wheel_tab)
            wheel_tab.setVisible(panel.kind.currentData() == "wheel")
            panel.kind.currentIndexChanged.connect(
                lambda _index: wheel_tab.setVisible(panel.kind.currentData() == "wheel")
            )
        # Spare height goes below the controls, never into them.
        layout.addStretch(1)
        self.setWidget(content)
        self.setAccessibleName(tr("Props"))
        self.setAccessibleDescription(tr("Inspect and edit physical apparatus in this recording."))
