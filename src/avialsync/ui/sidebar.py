"""Left Sidebar / Inspector Pane."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypeVar

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QPalette
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.inspection import SourceInspection
from avialsync.core.source import ImagingMetadata, source_display_name
from avialsync.ui.action_button import ActionButton
from avialsync.ui.channel_tree import channel_tree_paths, matches_filter
from avialsync.ui.design_tokens import ControlRole, apply_role, spacing
from avialsync.ui.drift_spin import DriftSpinBox
from avialsync.ui.elided_label import ElidedLabel
from avialsync.ui.i18n import tr
from avialsync.ui.icons import set_status_icon
from avialsync.ui.imaging_card import ImagingInfoWidget
from avialsync.ui.quality_badge import findings_for, worst_severity
from avialsync.ui.source_card import (
    TimingDisclosure,
    commit_on_edit,
    copy_to_clipboard,
    kind_glyph,
    overflow_button,
    short_path,
    show_value,
)
from avialsync.ui.source_properties import VideoPropertiesPanel
from avialsync.ui.theme import set_bold
from avialsync.ui.time_format import format_rate
from avialsync.ui.video_timing import human_file_size

_W = TypeVar("_W", bound=QWidget)


def _widgets_of(layout: QVBoxLayout, kind: type[_W]) -> "list[_W]":
    """Return the layout's direct child widgets of *kind*, skipping empty slots.

    ``QLayout.itemAt`` and ``QLayoutItem.widget`` both return None for a spacer
    or a slot that has been taken; every call site here wants "the real widgets
    of this type", so express that once.
    """
    found: list[_W] = []
    for index in range(layout.count()):
        item = layout.itemAt(index)
        if item is None:
            continue
        widget = item.widget()
        if isinstance(widget, kind):
            found.append(widget)
    return found


def _children_of(item: QTreeWidgetItem) -> list[QTreeWidgetItem]:
    """Return *item*'s direct children.

    ``QTreeWidgetItem.child`` is typed as returning None for an out-of-range
    index; walking ``range(childCount())`` never asks for one, so express that
    once here rather than guarding at each call site.
    """
    children = [item.child(index) for index in range(item.childCount())]
    return [child for child in children if child is not None]


#: Channel count above which the per-source filter is worth its own row.
_FILTER_THRESHOLD = 8

#: Group leaf count above which the tree starts collapsed so high-ROI/ephys
#: sources present their signal groups at a glance instead of hundreds of rows.
_AUTO_COLLAPSE_GROUP_SIZE = 16


def _issues_button(parent: QWidget) -> QPushButton:
    """Create the compact native-icon action for source quality details."""
    button = QPushButton(parent)
    button.setFixedSize(24, 24)
    button.setIconSize(QSize(16, 16))
    set_status_icon(button, "warning")
    button.setAccessibleName(tr("Source issues"))
    button.setAccessibleDescription(
        tr("Open details about this source's data quality and alignment.")
    )
    button.setToolTip(tr("Open source quality and alignment details"))
    return button


#: Range of the per-source offset controls, in seconds. A full day either way.
#:
#: It was +/-1 hour, which silently truncated any session whose sources carry a
#: wall-clock time base. An AOL recording is timed as seconds since midnight, so
#: a mid-morning session needs about -34500 s; the spin box clamped that to
#: -3600 and `mapping()` then reported the clamp as fact. Nothing warned, the
#: live view stayed correct because the value is applied with signals blocked,
#: and the wrong number only surfaced on save -- reopening the session put the
#: source hours away from the video. A control that cannot express a legitimate
#: value must not silently substitute one.
#:
#: A day is enough only because a source carrying wall-clock time is now placed
#: against the session zero on load (`core/session_time.py`), so what the user
#: types here is a residual correction rather than an epoch. Without that, an
#: `epoch_ms` CSV needs about 1.7e9 and this control could not express it at
#: any width -- which is the same defect one order of magnitude further out.
_OFFSET_LIMIT_S = 86_400.0


class SensorInfoWidget(QFrame):
    """Displays metadata and per-channel controls for one loaded sensor CSV."""

    filter_changed = Signal()
    remove_requested = Signal(str)  # whole sensor removed
    channel_remove_requested = Signal(str, str)  # sensor_path, channel_name
    channel_visibility_changed = Signal(str, str, bool)  # sensor_path, channel_name, is_visible
    #: sensor_path, group label, list of channel ids, is_visible. One signal
    #: for the whole group so the window can record a single undo step rather
    #: than one per channel.
    channel_group_visibility_changed = Signal(str, str, list, bool)
    #: Tracking source path, presentation surface (``overlay`` or ``plot``), visibility.
    tracking_visibility_changed = Signal(str, str, bool)
    badge_clicked = Signal(str)  # path
    report_requested = Signal(str)  # path
    # Source-to-master mapping, mirroring VideoInfoWidget.offset_changed (P3.5).
    mapping_changed = Signal(str, float, float)  # path, offset_s, drift_ms_per_hour

    def __init__(
        self,
        path: str,
        channels: list[str],
        parent: QWidget | None = None,
        channel_visibility: Mapping[str, bool] | None = None,
        channel_descriptions: Mapping[str, str] | None = None,
        label: str = "",
    ) -> None:
        super().__init__(parent)
        self.path = path
        self._display_name = label or source_display_name(path)
        self._channels = list(channels)
        self.setFrameStyle(QFrame.Shape.StyledPanel | QFrame.Shadow.Raised)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(spacing("s"), spacing("s"), spacing("s"), spacing("s"))
        layout.setSpacing(spacing("xs"))

        # ── Header: filename + badge + remove whole source ──────────
        header = QHBoxLayout()
        # The session's name for the source when it gave one ("12-33-56 — cell
        # ROI traces"), not the folder the traces happen to live in.
        name_lbl = ElidedLabel(self._display_name)
        name_lbl.setToolTip(path)
        set_bold(name_lbl)

        self._badge_btn = _issues_button(self)
        self._badge_btn.setVisible(False)
        self._badge_btn.clicked.connect(lambda: self.badge_clicked.emit(self.path))
        self.identity_count = QLabel(self)
        self.identity_count.setAccessibleName(tr("Accepted identity swaps"))
        self.identity_count.setVisible(False)

        #: Everything the badge reports comes from these three. Alignment is
        #: session state, not file state, so it arrives separately.
        self._inspection: SourceInspection | None = None
        self._alignment_summary: str = ""
        self._has_accepted_alignment: bool = True

        # One overflow, Remove last and marked; no close button of its own.
        self.more_button = overflow_button(
            self,
            tr("More actions for {name}").format(name=Path(path).name),
            [
                (tr("Properties"), lambda: self._props_panel.toggle_expanded(), False),
                (tr("Copy details"), self._copy_details, False),
                (tr("Remove entire sensor source"), self._request_remove, True),
            ],
        )

        header.addWidget(kind_glyph("data", tr("Data source"), self))
        header.addWidget(name_lbl, stretch=1)
        header.addWidget(self.identity_count)
        header.addWidget(self._badge_btn)
        header.addWidget(self.more_button)
        layout.addLayout(header)

        # Tracking overlays start enabled; high-volume plot rows stay opt-in.
        # Ordinary time-series sources keep their existing controls.
        self._tracking_controls = QWidget(self)
        tracking_row = QHBoxLayout(self._tracking_controls)
        tracking_row.setContentsMargins(0, 0, 0, 0)
        self.show_overlay = QCheckBox(tr("Show overlay"), self._tracking_controls)
        self.show_overlay.setObjectName("show_overlay")
        self.show_overlay.setAccessibleName(tr("Show tracking overlay"))
        self.show_overlay.setAccessibleDescription(
            tr("Show this tracking source on its available visual view.")
        )
        self.show_plot = QCheckBox(tr("Show plot"), self._tracking_controls)
        self.show_plot.setObjectName("show_plot")
        self.show_plot.setAccessibleName(tr("Show tracking plot"))
        self.show_plot.setAccessibleDescription(
            tr("Show this tracking source's coordinate channels in the plots.")
        )
        tracking_row.addWidget(self.show_overlay)
        tracking_row.addWidget(self.show_plot)
        tracking_row.addStretch()
        self._tracking_controls.setVisible(False)
        self.show_overlay.toggled.connect(
            lambda checked: self.tracking_visibility_changed.emit(self.path, "overlay", checked)
        )
        self.show_plot.toggled.connect(
            lambda checked: self.tracking_visibility_changed.emit(self.path, "plot", checked)
        )
        layout.addWidget(self._tracking_controls)

        # ── Metadata: path + channel count ──────────────────────────
        # A path is one unbreakable token, so wrapping it does nothing and it
        # kept reporting its full width as the panel's minimum: 491 px for a
        # real session path. Elided, its length no longer constrains anything.
        # Folder and name, not a temporary directory's full path.
        path_lbl = ElidedLabel(short_path(path))
        path_lbl.setToolTip(path)
        layout.addWidget(path_lbl)

        n_ch = len(channels)
        ch_count_lbl = QLabel(
            tr("{count} channel").format(count=n_ch)
            if n_ch == 1
            else tr("{count} channels").format(count=n_ch)
        )
        layout.addWidget(ch_count_lbl)

        # ── Sync controls: same offset/drift treatment as video (P3.5) ─
        #
        # One control per row. Measured: "Offset:" plus its spin box plus
        # "Drift:" plus its spin box want 564 px of width, in a sidebar whose
        # minimum is 180 px. Side by side they were cramped before this phase
        # and worse after raising the offset precision -- each was squeezed to
        # a fraction of the digits it has to show. A form layout gives each
        # its own line and lets the spin box use the width that is there.
        sync_form = QFormLayout()
        sync_form.setContentsMargins(0, 0, 0, 0)
        sync_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        sync_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        sync_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.offset_spin = QDoubleSpinBox()
        self.offset_spin.setRange(-_OFFSET_LIMIT_S, _OFFSET_LIMIT_S)
        # Six decimals, not three. At 230 fps one frame is 4.35 ms, which
        # millisecond precision cannot express -- a frame-accurate nudge
        # silently rounded to 4 ms and the source drifted a fraction of a
        # frame every nudge. The sync fit already reports offsets to six
        # places, so this matches what the evidence view shows.
        self.offset_spin.setDecimals(6)
        self.offset_spin.setSingleStep(0.05)
        self.offset_spin.setSuffix(" s")
        # Allowed to shrink. Six decimals over a full-day range asks for 192 px;
        # a control that refuses to go below its ideal width drags the whole
        # panel out of shape in a narrow sidebar. Widen the sidebar to read the
        # full precision.
        # `setMinimumWidth` alone does not let it shrink: Qt floors a widget at
        # its own `minimumSizeHint`, which for six decimals over a full-day
        # range is 192 px. `Ignored` tells the layout to disregard that hint and
        # give it whatever width is going, which is what stops one control
        # dragging the whole panel out of shape.
        self.offset_spin.setMinimumWidth(90)
        self.offset_spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.offset_spin.setAccessibleName(
            tr("Time offset for {name}").format(name=self._display_name)
        )
        self._offset_tip = tr(
            "Shift this source against the master clock: a positive offset shows it "
            "earlier, a negative one later. Cached samples are never rewritten."
        )
        self.offset_spin.setToolTip(self._offset_tip)
        commit_on_edit(self.offset_spin)
        self.offset_spin.valueChanged.connect(self._on_mapping_changed)
        sync_form.addRow(tr("Offset:"), self.offset_spin)

        # Clock drift in milliseconds per hour, the unit the mapping uses.
        self.drift_spin = DriftSpinBox()
        self.drift_spin.setMinimumWidth(90)
        self.drift_spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.drift_spin.setAccessibleName(
            tr("Clock drift for {name}").format(name=self._display_name)
        )
        self._drift_tip = tr(
            "Clock drift of this source relative to master time, in milliseconds per hour."
        )
        self.drift_spin.set_base_tooltip(self._drift_tip)
        commit_on_edit(self.drift_spin)
        self.drift_spin.valueChanged.connect(self._on_mapping_changed)
        sync_form.addRow(tr("Clock drift:"), self.drift_spin)
        # Behind a disclosure that shows the values inline: the
        # same spin boxes, so an offset drag is still one undo command.
        timing_body = QWidget(self)
        timing_body.setLayout(sync_form)
        self.timing = TimingDisclosure(timing_body, self.offset_spin, self.drift_spin, self)
        layout.addWidget(self.timing)

        # ── Separator ────────────────────────────────────────────────
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(sep)

        # ── Channel Tree ─────────────────────────────────────────────

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setUniformRowHeights(True)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setIndentation(12)
        self.tree.setMinimumHeight(120)
        self.tree.setMaximumHeight(250)
        self.tree.setFrameShape(QFrame.Shape.StyledPanel)
        # Filter, above the tree. A seventy-channel source is a scrolling
        # column otherwise, and the spec targets 128.
        self._filter = QLineEdit()
        self._filter.setPlaceholderText(tr("Filter channels…"))
        self._filter.setClearButtonEnabled(True)
        self._filter.setAccessibleName(
            tr("Filter the channels of {name}").format(name=Path(path).name)
        )
        self._external_filter = ""
        self._filter.textChanged.connect(self._on_local_filter_changed)
        self._filter.textChanged.connect(
            lambda txt: self._filter.setModified(False) if not txt else None
        )
        self._filter.returnPressed.connect(self._release_local_filter_focus)
        if len(channels) > _FILTER_THRESHOLD:
            layout.addWidget(self._filter)
        else:
            # A filter over six channels is furniture. It still exists so the
            # code path is uniform, it is simply not shown.
            self._filter.setVisible(False)

        layout.addWidget(self.tree)

        self._channel_items: dict[str, QTreeWidgetItem] = {}
        self._group_items: list[QTreeWidgetItem] = []
        #: Held while a group toggle is being applied, so recomputing a parent
        #: from its children does not report a second group action.
        self._applying_group = False
        #: Pre-toggle visibility snapshot for the in-flight group/bulk action.
        self.last_group_before: dict[str, bool] | None = None
        self._populate_tree(channels, channel_visibility, channel_descriptions)
        self.tree.itemChanged.connect(self._on_item_changed)

        # ── Show all / Hide all, for the whole source ────────────────
        bulk_row = QHBoxLayout()
        show_all_btn = QPushButton(tr("Show all"))
        show_all_btn.setToolTip(tr("Show every channel of this source"))
        show_all_btn.clicked.connect(lambda: self._on_bulk_visibility(True))
        hide_all_btn = QPushButton(tr("Hide all"))
        hide_all_btn.setToolTip(tr("Hide every channel of this source"))
        hide_all_btn.clicked.connect(lambda: self._on_bulk_visibility(False))
        # A push button defaults to the `Minimum` policy, which floors it at its
        # full sizeHint -- 110 px each here, so this pair alone demanded 223 px
        # and became the widest row in the panel. `Preferred` is not enough,
        # because a button reports the same minimumSizeHint as sizeHint; only
        # `Ignored` lets the layout go below it. The explicit floor is what
        # keeps them from collapsing to a sliver in the narrowest sidebar.
        #
        # `Ignored` also drops the *preferred* width to zero, so the trailing
        # stretch -- the only item the row gave a stretch factor -- claimed all
        # the free width and left both buttons a few pixels each. Each then
        # painted at its own 64 px floor from a position computed for those few
        # pixels, so "Show all" and "Hide all" landed on top of each other and
        # rendered as one unreadable "SHide all" at every sidebar width. Giving
        # the buttons a stretch factor of their own is what makes the layout
        # allocate the width they are going to paint at.
        for button in (show_all_btn, hide_all_btn):
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setMinimumWidth(64)
        bulk_row.addWidget(show_all_btn, 1)
        bulk_row.addWidget(hide_all_btn, 1)
        bulk_row.addStretch(1)
        if len(channels) > 1:
            layout.addLayout(bulk_row)

        # ── Report button + Properties panel ─────────────────────────
        report_row = QHBoxLayout()
        self._report_btn = QPushButton(tr("Report…"))
        self._report_btn.setVisible(False)
        self._report_btn.clicked.connect(lambda: self.report_requested.emit(self.path))
        report_row.addWidget(self._report_btn)
        report_row.addStretch()
        layout.addLayout(report_row)

        from avialsync.ui.source_properties import SensorPropertiesPanel

        self._props_panel = SensorPropertiesPanel(_make_empty_inspection(path), parent=self)
        layout.addWidget(self._props_panel)

    def _request_remove(self) -> None:
        self.remove_requested.emit(self.path)

    def _copy_details(self) -> None:
        n_ch = len(self._channels)
        props = self._props_panel.as_plain_text().strip()
        lines = [
            Path(self.path).name,
            self.path,
            f"{n_ch} channels",
            f"{tr('Offset and clock drift')}: {self.timing.summary()}",
        ]
        if props:
            lines.append(props)
        copy_to_clipboard("\n".join(lines))

    def set_identity_count(self, count: int) -> None:
        """Show how many accepted flips this pose source carries."""
        self.identity_count.setText(tr("Swaps: {count}").format(count=count))
        self.identity_count.setToolTip(tr("{count} accepted identity swap(s)").format(count=count))
        self.identity_count.setVisible(count > 0)

    def set_tracking_controls(
        self, role: str, *, overlay_visible: bool, plot_visible: bool
    ) -> None:
        """Show the per-source presentation controls for a routed pose source."""
        is_tracking = role in {"overlay2d", "pose3d", "pose3d_overlay2d"}
        self._tracking_controls.setVisible(is_tracking)
        if not is_tracking:
            return
        if role == "overlay2d":
            self.show_overlay.setAccessibleDescription(
                tr("Draw this 2D tracking source over its assigned camera.")
            )
        elif role == "pose3d_overlay2d":
            self.show_overlay.setAccessibleDescription(
                tr("Show this 3D tracking source and its calibrated 2D camera overlay.")
            )
        else:
            self.show_overlay.setAccessibleDescription(
                tr("Show this 3D tracking source in the 3D tracking view.")
            )
        self.show_plot.setAccessibleDescription(
            tr("Show this tracking source's coordinate channels in the plots.")
        )
        for box, visible in ((self.show_overlay, overlay_visible), (self.show_plot, plot_visible)):
            blocked = box.blockSignals(True)
            box.setChecked(visible)
            box.blockSignals(blocked)

    def set_tracking_visible(self, surface: str, visible: bool) -> None:
        """Update one tracking presentation checkbox without reporting a command."""
        box = self.show_overlay if surface == "overlay" else self.show_plot
        blocked = box.blockSignals(True)
        box.setChecked(visible)
        box.blockSignals(blocked)

    def checked_channels(self) -> list[str]:
        """Return the channels selected for this source's plot presentation."""
        return [
            channel
            for channel, item in self._channel_items.items()
            if item.checkState(0) == Qt.CheckState.Checked
        ]

    def channel_visibility(self) -> dict[str, bool]:
        """Current per-channel presentation choices for session persistence."""
        return {
            channel: item.checkState(0) == Qt.CheckState.Checked
            for channel, item in self._channel_items.items()
        }

    def _populate_tree(
        self,
        channels: Sequence[str],
        channel_visibility: Mapping[str, bool] | None,
        channel_descriptions: Mapping[str, str] | None,
    ) -> None:
        """Build group and leaf items with canonical IDs in ``UserRole``."""
        nodes: dict[str, QTreeWidgetItem] = {}
        top_items: list[QTreeWidgetItem] = []
        paths = channel_tree_paths(list(channels))
        bold_font = self.tree.font()
        bold_font.setBold(True)
        muted = self.palette().brush(QPalette.ColorGroup.Active, QPalette.ColorRole.PlaceholderText)

        for ch in channels:
            parts = paths[ch]
            parent_path = ""
            for part in parts[:-1]:
                path_key = parent_path + "/" + part if parent_path else part
                if path_key not in nodes:
                    group_item = (
                        QTreeWidgetItem(nodes[parent_path]) if parent_path else QTreeWidgetItem()
                    )
                    if not parent_path:
                        top_items.append(group_item)
                    group_item.setText(0, part)
                    group_item.setData(0, Qt.ItemDataRole.UserRole, path_key)
                    group_item.setFont(0, bold_font)
                    group_item.setTextAlignment(
                        1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                    group_item.setForeground(1, muted)
                    # Omit ItemIsAutoTristate: Qt propagates child itemChanged
                    # signals before the group item, corrupting Undo and firing
                    # O(N) signals per click. Tristate is synced explicitly.
                    group_item.setFlags(group_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    group_item.setCheckState(0, Qt.CheckState.Checked)
                    nodes[path_key] = group_item
                    self._group_items.append(group_item)
                parent_path = path_key

            item = QTreeWidgetItem(nodes[parent_path]) if parent_path else QTreeWidgetItem()
            if not parent_path:
                top_items.append(item)
            item.setText(0, parts[-1])
            item.setData(0, Qt.ItemDataRole.UserRole, ch)
            item.setToolTip(0, (channel_descriptions or {}).get(ch, ch))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                0,
                Qt.CheckState.Checked
                if (channel_visibility or {}).get(ch, True)
                else Qt.CheckState.Unchecked,
            )
            self._channel_items[ch] = item

        was_enabled = self.tree.updatesEnabled()
        self.tree.setUpdatesEnabled(False)
        try:
            self.tree.addTopLevelItems(top_items)
            self._sync_group_check_states()
            for group_item in self._group_items:
                has_subgroups = any(
                    self._leaf_channel(child) is None for child in _children_of(group_item)
                )
                leaves = self._leaf_items_under(group_item)
                any_checked = any(leaf.checkState(0) == Qt.CheckState.Checked for leaf in leaves)
                should_expand = any_checked and (
                    has_subgroups or len(leaves) <= _AUTO_COLLAPSE_GROUP_SIZE
                )
                group_item.setExpanded(should_expand)
        finally:
            self.tree.setUpdatesEnabled(was_enabled)

    def _sync_group_check_states(self) -> None:
        """Set every group's tristate and active/total badge under ``blockSignals(True)``."""
        blocked = self.tree.blockSignals(True)
        muted = self.palette().brush(QPalette.ColorGroup.Active, QPalette.ColorRole.PlaceholderText)
        try:
            for group in reversed(self._group_items):
                count = group.childCount()
                if count == 0:
                    continue
                checked = 0
                unchecked = 0
                for index in range(count):
                    child = group.child(index)
                    if child is None:
                        continue
                    state = child.checkState(0)
                    if state == Qt.CheckState.Checked:
                        checked += 1
                    elif state == Qt.CheckState.Unchecked:
                        unchecked += 1
                total = checked + unchecked
                if total == count and checked == count:
                    target = Qt.CheckState.Checked
                elif total == count and unchecked == count:
                    target = Qt.CheckState.Unchecked
                else:
                    target = Qt.CheckState.PartiallyChecked
                if group.checkState(0) != target:
                    group.setCheckState(0, target)
                leaves = self._leaf_items_under(group)
                leaf_total = len(leaves)
                leaf_checked = sum(
                    1 for leaf in leaves if leaf.checkState(0) == Qt.CheckState.Checked
                )
                badge = f"{leaf_checked}/{leaf_total}"
                if group.text(1) != badge:
                    group.setText(1, badge)
                    group.setForeground(1, muted)
        finally:
            self.tree.blockSignals(blocked)

    def _effective_filter(self) -> str:
        """Return a non-empty query when either local or external filter is active."""
        return self._filter.text().strip() or self._external_filter

    def _apply_filter(self, needle: str) -> None:
        """Show only channels matching *needle*, keeping their groups visible.

        Hiding rather than rebuilding: the check state of every channel lives
        on its item, and rebuilding the tree to filter it would either lose
        that or need it mirrored somewhere else.
        """
        was_enabled = self.tree.updatesEnabled()
        self.tree.setUpdatesEnabled(False)
        try:
            for channel, item in self._channel_items.items():
                matches_local = matches_filter(channel, needle)
                matches_external = matches_filter(channel, self._external_filter)
                item.setHidden(not (matches_local and matches_external))

            # A group whose every child is filtered out is noise; one with a
            # surviving child has to stay, and stay open, or the match is hidden
            # inside a collapsed node.
            for group in reversed(self._group_items):
                visible_children = any(not child.isHidden() for child in _children_of(group))
                group.setHidden(not visible_children)
                if visible_children and (needle or self._external_filter):
                    group.setExpanded(True)
        finally:
            self.tree.setUpdatesEnabled(was_enabled)

    def _on_local_filter_changed(self, needle: str) -> None:
        """Apply the local query, then let the sidebar update source cards."""
        self._apply_filter(needle)
        self.filter_changed.emit()

    def set_external_filter(self, needle: str) -> None:
        """Apply the inspector-wide query without changing the local filter."""
        normalized = needle.strip().lower()
        if normalized == self._external_filter:
            return
        self._external_filter = normalized
        self._apply_filter(self._filter.text())

    def visible_channel_count(self) -> int:
        """How many channels the filter currently shows."""
        return sum(1 for item in self._channel_items.values() if not item.isHidden())

    def _set_all(self, visible: bool) -> list[str]:
        """Update all visible leaf checkboxes and return their channel IDs."""
        channels = [channel for channel, item in self._channel_items.items() if not item.isHidden()]
        if not channels:
            return []
        self.last_group_before = {
            ch: self._channel_items[ch].checkState(0) == Qt.CheckState.Checked for ch in channels
        }
        state = Qt.CheckState.Checked if visible else Qt.CheckState.Unchecked
        was_enabled = self.tree.updatesEnabled()
        self.tree.setUpdatesEnabled(False)
        blocked = self.tree.blockSignals(True)
        try:
            for channel in channels:
                self._channel_items[channel].setCheckState(0, state)
            self._sync_group_check_states()
        finally:
            self.tree.blockSignals(blocked)
            self.tree.setUpdatesEnabled(was_enabled)
        return channels

    def _on_bulk_visibility(self, visible: bool) -> None:
        """Report Show all / Hide all as one action over every shown channel."""
        channels = self._set_all(visible)
        if channels:
            try:
                self.channel_group_visibility_changed.emit(
                    self.path, Path(self.path).name, channels, visible
                )
            finally:
                self.last_group_before = None

    def _release_local_filter_focus(self) -> None:
        self._filter.setModified(False)
        self._filter.clearFocus()
        self.window().setFocus(Qt.FocusReason.OtherFocusReason)

    def _leaf_channel(self, item: QTreeWidgetItem) -> str | None:
        """Return canonical channel ID when *item* is one of our leaf items."""
        ch = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(ch, str) and self._channel_items.get(ch) is item:
            return ch
        return None

    def _leaf_items_under(
        self, group: QTreeWidgetItem, *, visible_only: bool = False
    ) -> list[QTreeWidgetItem]:
        """Return leaf items beneath *group* in tree order."""
        found: list[QTreeWidgetItem] = []
        stack = list(reversed(_children_of(group)))
        while stack:
            node = stack.pop()
            children = _children_of(node)
            if children:
                stack.extend(reversed(children))
            elif self._leaf_channel(node) is not None and (not visible_only or not node.isHidden()):
                found.append(node)
        return found

    def _channels_under(self, group: QTreeWidgetItem) -> list[str]:
        """Every channel id beneath *group*, however deeply nested."""
        return [
            str(leaf.data(0, Qt.ItemDataRole.UserRole)) for leaf in self._leaf_items_under(group)
        ]

    def _on_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        channel = self._leaf_channel(item)
        if channel is not None:
            self._sync_group_check_states()
            is_visible = item.checkState(0) == Qt.CheckState.Checked
            self.channel_visibility_changed.emit(self.path, channel, is_visible)
            return

        if item.childCount() == 0 or self._applying_group:
            return
        state = item.checkState(0)
        if state == Qt.CheckState.PartiallyChecked:
            return
        is_checked = state == Qt.CheckState.Checked
        target_leaves = self._leaf_items_under(item, visible_only=bool(self._effective_filter()))
        target_channel_ids = [str(leaf.data(0, Qt.ItemDataRole.UserRole)) for leaf in target_leaves]
        self.last_group_before = {
            ch: leaf.checkState(0) == Qt.CheckState.Checked
            for ch, leaf in zip(target_channel_ids, target_leaves, strict=True)
        }
        target_state = Qt.CheckState.Checked if is_checked else Qt.CheckState.Unchecked
        was_enabled = self.tree.updatesEnabled()
        self.tree.setUpdatesEnabled(False)
        blocked = self.tree.blockSignals(True)
        try:
            for leaf in target_leaves:
                leaf.setCheckState(0, target_state)
            self._sync_group_check_states()
        finally:
            self.tree.blockSignals(blocked)
            self.tree.setUpdatesEnabled(was_enabled)
        if target_channel_ids:
            group_key = str(item.data(0, Qt.ItemDataRole.UserRole) or item.text(0))
            try:
                self.channel_group_visibility_changed.emit(
                    self.path, group_key, target_channel_ids, is_checked
                )
            finally:
                self.last_group_before = None
        else:
            self.last_group_before = None

    def set_group_visible(self, group_label: str, visible: bool) -> None:
        """Set every channel under *group_label* without re-reporting the group."""
        exact = [
            group
            for group in self._group_items
            if group.data(0, Qt.ItemDataRole.UserRole) == group_label
        ]
        matched_groups = exact or [
            group for group in self._group_items if group.text(0) == group_label
        ]
        if not matched_groups:
            return
        state = Qt.CheckState.Checked if visible else Qt.CheckState.Unchecked
        self._applying_group = True
        was_enabled = self.tree.updatesEnabled()
        self.tree.setUpdatesEnabled(False)
        blocked = self.tree.blockSignals(True)
        try:
            for group in matched_groups:
                for leaf in self._leaf_items_under(group):
                    leaf.setCheckState(0, state)
            self._sync_group_check_states()
        finally:
            self.tree.blockSignals(blocked)
            self.tree.setUpdatesEnabled(was_enabled)
            self._applying_group = False

    def set_channel_visible(self, channel: str, visible: bool) -> bool:
        """Set a channel checkbox and return whether this source owns it."""
        item = self._channel_items.get(channel)
        if item is None:
            return False
        state = Qt.CheckState.Checked if visible else Qt.CheckState.Unchecked
        item.setCheckState(0, state)
        self._sync_group_check_states()
        return True

    def set_channels_visible(self, visibility: dict[str, bool]) -> bool:
        """Set many channel checkboxes in one pass without per-row signal storms."""
        matched = [
            (self._channel_items[ch], vis)
            for ch, vis in visibility.items()
            if ch in self._channel_items
        ]
        if not matched:
            return False
        self._applying_group = True
        was_enabled = self.tree.updatesEnabled()
        self.tree.setUpdatesEnabled(False)
        blocked = self.tree.blockSignals(True)
        try:
            for item, vis in matched:
                item.setCheckState(0, Qt.CheckState.Checked if vis else Qt.CheckState.Unchecked)
            self._sync_group_check_states()
        finally:
            self.tree.blockSignals(blocked)
            self.tree.setUpdatesEnabled(was_enabled)
            self._applying_group = False
        return True

    def _on_mapping_changed(self, _value: float) -> None:
        self.mapping_changed.emit(self.path, self.offset_spin.value(), self.drift_spin.value())

    def set_mapping(self, offset: float, drift_ms_per_hour: float) -> None:
        """Show a restored mapping without re-emitting it back to the caller."""
        for spin, value in ((self.offset_spin, offset), (self.drift_spin, drift_ms_per_hour)):
            blocked = spin.blockSignals(True)
            show_value(spin, value)
            spin.blockSignals(blocked)

    def mapping(self) -> tuple[float, float]:
        """Return the displayed ``(offset_s, drift_ms_per_hour)``."""
        return self.offset_spin.value(), self.drift_spin.value()

    def set_timing_locked(self, reason: str) -> None:
        """Grey out Offset and Drift with *reason* while something else times this source.

        An empty *reason* frees them again.
        """
        for spin in (self.offset_spin, self.drift_spin):
            spin.setEnabled(not reason)
        self.offset_spin.setToolTip(reason or self._offset_tip)
        self.drift_spin.set_base_tooltip(reason or self._drift_tip)

    def set_inspection(self, inspection: SourceInspection) -> None:
        """Update badge and properties panel from a SourceInspection."""
        self._inspection = inspection
        self._report_btn.setVisible(True)
        self._props_panel.update_inspection(inspection)
        self._refresh_badge()

    def set_alignment(self, summary: str, *, accepted: bool) -> None:
        """Record how this source is aligned, for the badge to report."""
        self._alignment_summary = summary
        self._has_accepted_alignment = accepted
        self._refresh_badge()

    def _refresh_badge(self) -> None:
        """One badge, from every finding -- the file's and the session's."""
        _render_badge(
            self._badge_btn,
            self._inspection,
            has_accepted_alignment=self._has_accepted_alignment,
            alignment_summary=self._alignment_summary,
        )


def _render_badge(
    button: QPushButton,
    inspection: SourceInspection | None,
    *,
    has_accepted_alignment: bool,
    alignment_summary: str,
) -> None:
    """Drive one source's badge from every finding about it, not only the file's.

    `ui/quality_badge.py` was written to be exactly this -- including
    a "No accepted alignment" finding put there for the purpose -- and then
    nothing in `src/` ever imported it. The badge that shipped read
    `inspection.integrity_flags` instead, which is a property of the *file* and
    structurally cannot know whether the source has been aligned. So the "data
    dirty" warning and the persistent confidence badge were computed and
    thrown away.

    Alignment is passed in rather than read off the inspection because it
    belongs to the session: the same recording is aligned in one and not in
    another.
    """
    findings = findings_for(inspection, has_accepted_alignment=has_accepted_alignment)
    if not findings:
        button.setVisible(False)
        return

    severity = worst_severity(findings)
    lines = [f"{finding.summary} \u2014 {finding.detail}" for finding in findings]
    if alignment_summary:
        lines.append(alignment_summary)
    button.setToolTip("\n\n".join(lines))
    button.setAccessibleDescription(" ".join(finding.summary for finding in findings))

    set_status_icon(button, severity)
    button.setVisible(True)


class _SidebarContentLayout(QVBoxLayout):
    """Keep ``LevelsPanel`` positioned right below ``Videos`` above ``Sensor Data``."""

    def addWidget(self, widget: QWidget, *args: object) -> None:  # type: ignore[override]
        from avialsync.ui.levels_panel import LevelsPanel

        anchor = getattr(self, "_videos_group", None)
        if isinstance(widget, LevelsPanel) and anchor is not None:
            idx = self.indexOf(anchor)
            if idx >= 0:
                self.insertWidget(idx + 1, widget)
                return
        super().addWidget(widget, *args)  # type: ignore[arg-type]


def _make_empty_inspection(path: str) -> SourceInspection:

    return SourceInspection(path=path)


class VideoInfoWidget(QFrame):
    """Displays metadata and controls for a single loaded video."""

    remove_requested = Signal(str)  # Emits the file path
    offset_changed = Signal(str, float)  # Emits path, new offset
    mapping_changed = Signal(str, float, float)  # path, offset_s, drift_ms_per_hour
    visibility_changed = Signal(str, bool)  # Emits path, is_visible
    badge_clicked = Signal(str)  # path

    def __init__(
        self, path: str, metadata: dict, parent: QWidget | None = None, *, label: str = ""
    ) -> None:
        super().__init__(parent)
        self.path = path
        self._display_name = label or source_display_name(path)
        self.setFrameStyle(QFrame.Shape.StyledPanel | QFrame.Shadow.Raised)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(spacing("s"), spacing("s"), spacing("s"), spacing("s"))

        # Header: Checkbox, Name, and Close button
        from PySide6.QtWidgets import QCheckBox

        header_layout = QHBoxLayout()

        self.visibility_cb = QCheckBox()
        self.visibility_cb.setChecked(True)
        self.visibility_cb.setToolTip(tr("Show/Hide video pane"))
        self.visibility_cb.toggled.connect(
            lambda checked: self.visibility_changed.emit(self.path, checked)
        )

        name_lbl = ElidedLabel(self._display_name)
        name_lbl.setToolTip(path)
        set_bold(name_lbl)

        # One overflow, Remove last and marked; no close button of its own.
        self.more_button = overflow_button(
            self,
            tr("More actions for {name}").format(name=self._display_name),
            [
                (tr("Properties"), lambda: self._props_panel.toggle_expanded(), False),
                (tr("Copy details"), self._copy_details, False),
                (tr("Remove video source"), self._request_remove, True),
            ],
        )

        header_layout.addWidget(self.visibility_cb)
        header_layout.addWidget(kind_glyph("video", tr("Video source"), self))
        header_layout.addWidget(name_lbl, stretch=1)
        header_layout.addWidget(self.more_button)
        layout.addLayout(header_layout)

        # Metadata
        fps = metadata.get("fps", 0.0)
        codec = metadata.get("codec", "unknown")
        duration = metadata.get("duration", 0.0)
        file_size = metadata.get("file_size_bytes", 0)
        is_vfr = metadata.get("is_vfr", False)
        measured_fps = metadata.get("measured_fps", fps)

        timing = (
            f"VFR {format_rate(measured_fps)} avg (nominal {format_rate(fps)})"
            if is_vfr
            else f"CFR {format_rate(fps)}"
        )
        size = f" | {human_file_size(int(file_size))}" if file_size else ""
        self._meta_text = f"{codec.upper()} | {timing} | {duration:.1f}s{size}"
        meta_lbl = QLabel(self._meta_text)
        # Wrapped: unwrapped it wants 432 px on one line -- the widest thing in
        # a sidebar whose minimum is 180 px -- and forced everything else out
        # of alignment rather than folding.
        meta_lbl.setWordWrap(True)
        layout.addWidget(meta_lbl)

        # Sync controls, in a form row for the same width reason as the sensor
        # widget: label plus spin box want 300 px against a 180 px sidebar
        # minimum, and a stretched QHBoxLayout squeezes the digits away.
        sync_form = QFormLayout()
        sync_form.setContentsMargins(0, 0, 0, 0)
        sync_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        sync_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        sync_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.offset_spin = QDoubleSpinBox()
        self.offset_spin.setRange(-_OFFSET_LIMIT_S, _OFFSET_LIMIT_S)
        # Six decimals, not three. At 230 fps one frame is 4.35 ms, which
        # millisecond precision cannot express -- a frame-accurate nudge
        # silently rounded to 4 ms and the source drifted a frame every
        # nudge. The sync fit already reports offsets to six places.
        self.offset_spin.setDecimals(6)
        self.offset_spin.setSingleStep(0.05)
        self.offset_spin.setSuffix(" s")
        # `setMinimumWidth` alone does not let it shrink: Qt floors a widget at
        # its own `minimumSizeHint`, which for six decimals over a full-day
        # range is 192 px. `Ignored` tells the layout to disregard that hint and
        # give it whatever width is going, which is what stops one control
        # dragging the whole panel out of shape.
        self.offset_spin.setMinimumWidth(90)
        self.offset_spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.offset_spin.setAccessibleName(
            tr("Time offset for {name}").format(name=self._display_name)
        )
        self.offset_spin.setToolTip(
            tr("Shift this camera against the master clock. The recording is never rewritten.")
        )
        commit_on_edit(self.offset_spin)
        self.offset_spin.valueChanged.connect(self._on_offset_changed)
        sync_form.addRow(tr("Offset:"), self.offset_spin)

        # A camera had offset but no drift, so a rate difference could only ever
        # reach it through an accepted fit. A user watching a camera slip
        # against the sensor had to drift the *sensor* instead, which moves it
        # relative to every other camera at the same time.
        # Clock drift in milliseconds per hour, the unit the mapping uses.
        self.drift_spin = DriftSpinBox()
        self.drift_spin.setMinimumWidth(90)
        self.drift_spin.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.drift_spin.setAccessibleName(
            tr("Clock drift for {name}").format(name=self._display_name)
        )
        self.drift_spin.set_base_tooltip(
            tr("Clock drift of this camera relative to master time, in milliseconds per hour.")
        )
        if fps:
            self.drift_spin.set_sample_rate(float(fps), tr("frames"))
        commit_on_edit(self.drift_spin)
        self.drift_spin.valueChanged.connect(self._on_mapping_changed)
        sync_form.addRow(tr("Clock drift:"), self.drift_spin)
        # Behind a disclosure that shows the values inline: the
        # same spin boxes, so an offset drag is still one undo command.
        timing_body = QWidget(self)
        timing_body.setLayout(sync_form)
        self.timing = TimingDisclosure(timing_body, self.offset_spin, self.drift_spin, self)
        layout.addWidget(self.timing)

        # Badge (hidden until inspection is available)
        self._badge_btn = _issues_button(self)
        self._badge_btn.setVisible(False)
        self._badge_btn.clicked.connect(lambda: self.badge_clicked.emit(self.path))
        header_layout.insertWidget(3, self._badge_btn)  # between name and overflow

        #: Everything the badge reports comes from these three. Alignment is
        #: session state, not file state, so it arrives separately.
        self._inspection: SourceInspection | None = None
        self._alignment_summary: str = ""
        self._has_accepted_alignment: bool = True

        self._props_panel = VideoPropertiesPanel(loader=None, parent=self)
        self._loader: object = None
        layout.addWidget(self._props_panel)

    def _request_remove(self) -> None:
        self.remove_requested.emit(self.path)

    def _copy_details(self) -> None:
        copy_to_clipboard(
            f"{self._display_name}\n{self.path}\n{self._meta_text}\n"
            f"{tr('Offset and clock drift')}: {self.timing.summary()}\n\n"
            f"{self._props_panel.as_plain_text()}"
        )

    def _on_offset_changed(self, val: float) -> None:
        self.offset_changed.emit(self.path, val)
        self._on_mapping_changed(val)

    def _on_mapping_changed(self, _value: float) -> None:
        self.mapping_changed.emit(self.path, self.offset_spin.value(), self.drift_spin.value())

    def mapping(self) -> tuple[float, float]:
        """Return the displayed ``(offset_s, drift_ms_per_hour)``."""
        return self.offset_spin.value(), self.drift_spin.value()

    def set_mapping(self, offset: float, drift_ms_per_hour: float) -> None:
        """Show a mapping without re-emitting it, as :meth:`set_offset` does."""
        for spin, value in ((self.offset_spin, offset), (self.drift_spin, drift_ms_per_hour)):
            blocked = spin.blockSignals(True)
            try:
                show_value(spin, value)
            finally:
                spin.blockSignals(blocked)

    def set_offset(self, offset: float) -> None:
        """Show *offset* without re-emitting it.

        Blocked because the caller is undo or a session restore, which has
        already applied the value everywhere else; letting the spin box echo it
        back would record a second command for the same change.
        """
        blocked = self.offset_spin.blockSignals(True)
        try:
            show_value(self.offset_spin, offset)
        finally:
            self.offset_spin.blockSignals(blocked)

    def set_visible(self, visible: bool) -> None:
        """Set the visibility checkbox without re-emitting it, as above."""
        blocked = self.visibility_cb.blockSignals(True)
        try:
            self.visibility_cb.setChecked(visible)
        finally:
            self.visibility_cb.blockSignals(blocked)

    def set_loader(self, loader: object) -> None:
        """Attach the VideoStandardLoader for metadata display."""
        self._loader = loader
        from avialsync.ui.source_properties import VideoPropertiesPanel

        old = self._props_panel
        self._props_panel = VideoPropertiesPanel(loader=loader, parent=self)
        panel_layout = self.layout()
        if panel_layout is not None:
            # Replaced in place: setParent(None) would make the old panel a
            # top-level window for the moment before it is deleted.
            panel_layout.replaceWidget(old, self._props_panel)
        old.hide()
        old.deleteLater()

    def set_pane(self, pane: object) -> None:
        """Attach the VideoPane so its live decode state can be shown."""
        self._props_panel.set_pane(pane)

    def set_inspection(self, inspection: SourceInspection) -> None:
        """Update the badge from everything known about this camera."""
        self._inspection = inspection
        self._refresh_badge()

    def set_alignment(self, summary: str, *, accepted: bool) -> None:
        """Record how this source is aligned, for the badge to report."""
        self._alignment_summary = summary
        self._has_accepted_alignment = accepted
        self._refresh_badge()

    def _refresh_badge(self) -> None:
        """One badge, from every finding -- the file's and the session's."""
        _render_badge(
            self._badge_btn,
            self._inspection,
            has_accepted_alignment=self._has_accepted_alignment,
            alignment_summary=self._alignment_summary,
        )


def _wrapped_note(text: str) -> QLabel:
    """A placeholder line that folds instead of setting the sidebar's width.

    Unwrapped, "No sensor data loaded." reports 264 px as its minimum, which in
    a 200 px sidebar is the difference between a scrollbar and none.
    """
    label = QLabel(text)
    label.setWordWrap(True)
    return label


#: Measured, not guessed. The widest thing the sidebar has to hold is a source
#: panel, whose own minimum is 192 px once the header button and the
#: offset/drift spins are allowed to shrink. 180 px was below that, and the
#: 12 px difference is what pushed panel edges out of line. Larger fonts raise
#: the minimum from there (`SidebarPane._fit_minimum_to_content`).
_MINIMUM_WIDTH = 200


def _invalidate_layout_tree(layout: QLayout | None) -> None:
    """Invalidate *layout* and nested sub-layouts so cached hints drop after FontChange."""
    if layout is None:
        return
    for index in range(layout.count()):
        item = layout.itemAt(index)
        if item is None:
            continue
        child_layout = item.layout()
        if child_layout is not None:
            _invalidate_layout_tree(child_layout)
        else:
            widget = item.widget()
            if widget is not None and widget.layout() is not None:
                _invalidate_layout_tree(widget.layout())
    layout.invalidate()


class SidebarPane(QWidget):
    """The left sidebar for file management and metadata."""

    video_offset_changed = Signal(str, float)
    video_mapping_changed = Signal(str, float, float)  # path, offset_s, drift_ms_per_hour
    video_remove_requested = Signal(str)
    video_visibility_changed = Signal(str, bool)
    video_badge_clicked = Signal(str)  # path
    sensor_remove_requested = Signal(str)
    sensor_mapping_changed = Signal(str, float, float)  # path, offset_s, drift_ms_per_hour
    sensor_badge_clicked = Signal(str)  # path
    sensor_report_requested = Signal(str)  # path
    channel_remove_requested = Signal(str, str)  # sensor_path, channel_name
    channel_visibility_changed = Signal(str, str, bool)  # sensor_path, channel_name, is_visible
    channel_group_visibility_changed = Signal(str, str, list, bool)
    tracking_visibility_changed = Signal(str, str, bool)  # source_path, surface, is_visible
    grid_mode_changed = Signal(bool)  # True = NxN grid, False = strip
    imaging_mapping_changed = Signal(str, float, float)  # path, offset_s, drift_ms_per_hour
    imaging_remove_requested = Signal(str)
    imaging_properties_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(_MINIMUM_WIDTH)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)

        self._scroll_area = QScrollArea()
        self._scroll_area.setWidgetResizable(True)
        # `AlwaysOff` does not make content fit -- it makes content that does
        # not fit unreachable, cut off at the viewport edge with no way to
        # scroll to it. The minimum above is set so the bar stays hidden in
        # normal use; this is the backstop for when something outgrows it.
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        # A scrollbar is an interactive control, so it needs a name like any
        # other. Qt does not give one, and while the horizontal bar was forced
        # off it never appeared for a screen reader to trip over.
        self._scroll_area.horizontalScrollBar().setAccessibleName(tr("Scroll the sidebar sideways"))
        self._scroll_area.verticalScrollBar().setAccessibleName(tr("Scroll the sidebar"))

        scroll_content = QWidget()
        self.content_layout = _SidebarContentLayout(scroll_content)
        self.content_layout.setContentsMargins(
            spacing("s"), spacing("s"), spacing("s"), spacing("s")
        )

        # Row 1: every way to bring data in, one full-width button each, in
        # the order a session is built (the old split button hid all but
        # one). Each is the File or Align menu's own QAction;
        # the window installs them. Stacked, so the longest
        # label sets no width the sidebar cannot give. Reset Session sits apart
        # at the end, marked destructive by glyph and place.
        self._open_files_expanded = True
        self._open_files_pinned_by_user = False
        self.actions_group = QGroupBox()
        self.actions_group.setAccessibleName(tr("Open Files"))
        actions_outer = QVBoxLayout(self.actions_group)
        actions_top = QHBoxLayout()
        actions_top.setContentsMargins(0, 0, 0, 0)
        actions_title = QLabel(tr("Open Files"), self.actions_group)
        set_bold(actions_title)
        self.open_files_toggle = QPushButton(tr("Hide"), self.actions_group)
        apply_role(self.open_files_toggle, ControlRole.SECONDARY)
        self.open_files_toggle.setAccessibleName(tr("Toggle Open Files buttons"))
        self.open_files_toggle.setAccessibleDescription(
            tr("Collapse or expand the Open Files buttons to leave room for loaded sources.")
        )
        self.open_files_toggle.setToolTip(tr("Collapse or expand the Open Files buttons"))
        self.open_files_toggle.clicked.connect(self._on_open_files_toggle_clicked)
        actions_top.addWidget(actions_title)
        actions_top.addStretch()
        actions_top.addWidget(self.open_files_toggle)
        actions_outer.addLayout(actions_top)

        self._open_body = QWidget(self.actions_group)
        self._open_column = QVBoxLayout(self._open_body)
        self._open_column.setContentsMargins(0, 0, 0, 0)
        self.btn_open_video = ActionButton(self._open_body)
        self.btn_open_sensor = ActionButton(self._open_body)
        self.btn_open_imaging = ActionButton(self._open_body)
        self.btn_open_nwb = ActionButton(self._open_body)
        self.btn_open_session = ActionButton(self._open_body)
        self.btn_align = ActionButton(self._open_body)
        self.btn_reset_session = ActionButton(self._open_body)
        for button in (
            self.btn_open_video,
            self.btn_open_sensor,
            self.btn_open_imaging,
            self.btn_open_nwb,
            self.btn_open_session,
            self.btn_align,
        ):
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setMinimumWidth(120)
            self._open_column.addWidget(button)
        self._open_column.addSpacing(spacing("m", self))
        self.btn_reset_session.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.btn_reset_session.setMinimumWidth(120)
        self._open_column.addWidget(self.btn_reset_session)
        actions_outer.addWidget(self._open_body)
        self.content_layout.addWidget(self.actions_group)

        self._source_filter = QLineEdit()
        self._source_filter.setPlaceholderText(tr("Filter sources and channels…"))
        self._source_filter.setClearButtonEnabled(True)
        self._source_filter.setAccessibleName(tr("Filter loaded sources and channels"))
        self._source_filter.setAccessibleDescription(
            tr("Search source names and channel names across the inspector.")
        )
        self._source_filter.textChanged.connect(self._apply_source_filter)
        self._source_filter.textChanged.connect(
            lambda txt: self._source_filter.setModified(False) if not txt else None
        )
        self._source_filter.returnPressed.connect(self._release_source_filter_focus)
        self.content_layout.addWidget(self._source_filter)

        # Row 2: Videos (Grid View toggle lives in ViewToolbar below the videos)
        self.videos_group = QGroupBox(tr("Videos"))
        self.videos_layout = QVBoxLayout(self.videos_group)
        self.videos_layout.setContentsMargins(
            spacing("s"), spacing("s"), spacing("s"), spacing("s")
        )
        self.content_layout.addWidget(self.videos_group)
        self.content_layout._videos_group = self.videos_group  # type: ignore[attr-defined]
        self._video_widgets: dict[str, VideoInfoWidget] = {}

        # Imaging stacks: a card each, like a camera's. Hidden while
        # there are none, so a session without imaging carries no empty group.
        self.imaging_group = QGroupBox(tr("Imaging"))
        self.imaging_layout = QVBoxLayout(self.imaging_group)
        self.imaging_group.setVisible(False)
        self.content_layout.addWidget(self.imaging_group)
        self._imaging_widgets: dict[str, ImagingInfoWidget] = {}

        # Row 3: Sensors
        self.sensors_group = QGroupBox(tr("Sensor Data"))
        self.sensors_layout = QVBoxLayout(self.sensors_group)
        self.sensors_layout.addWidget(_wrapped_note("No sensor data loaded."))
        self.content_layout.addWidget(self.sensors_group)

        self.content_layout.addStretch(1)

        self._scroll_area.setWidget(scroll_content)
        main_layout.addWidget(self._scroll_area)
        self._fit_minimum_to_content()

    def changeEvent(self, event: QEvent) -> None:
        """Re-measure the minimum when the font changes (View → Font Size)."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            # Once the change has reached every child, so their hints are new.
            QTimer.singleShot(0, self, self._fit_minimum_to_content)

    def _fit_minimum_to_content(self) -> None:
        """Hold the sidebar's own chrome without a sideways scrollbar, at any font size.

        200 px fits it at the default font; Extra large needs more, and a fixed
        minimum left the horizontal scrollbar on permanently there.
        """
        content = self._scroll_area.widget()
        if content is not None:
            _invalidate_layout_tree(content.layout())
            needed = content.minimumSizeHint().width()
        else:
            needed = 0
        self.setMinimumWidth(max(_MINIMUM_WIDTH, needed))

    def is_open_files_expanded(self) -> bool:
        """Whether the ``Open Files`` button list is currently expanded."""
        return self._open_files_expanded

    def set_open_files_expanded(self, expanded: bool, *, by_user: bool = False) -> None:
        """Expand or collapse the ``Open Files`` section."""
        self._open_files_expanded = bool(expanded)
        if by_user:
            self._open_files_pinned_by_user = True
        self._open_body.setVisible(self._open_files_expanded)
        self.open_files_toggle.setText(tr("Hide") if self._open_files_expanded else tr("Show"))

    def _on_open_files_toggle_clicked(self) -> None:
        self.set_open_files_expanded(not self._open_files_expanded, by_user=True)

    def _sync_open_files_disclosure(self) -> None:
        """Re-expand ``Open Files`` automatically when all sources are cleared."""
        has_sources = bool(
            self._video_widgets
            or self._imaging_widgets
            or _widgets_of(self.sensors_layout, SensorInfoWidget)
        )
        if not has_sources:
            self._open_files_pinned_by_user = False
            self.set_open_files_expanded(True)

    def reorder_videos(self, order: Sequence[str]) -> None:
        """Arrange ``VideoInfoWidget`` cards to match *order*."""
        ordered = [p for p in order if p in self._video_widgets]
        ordered.extend(p for p in self._video_widgets if p not in ordered)
        rebuilt: dict[str, VideoInfoWidget] = {}
        for path in ordered:
            widget = self._video_widgets[path]
            self.videos_layout.removeWidget(widget)
            self.videos_layout.addWidget(widget)
            rebuilt[path] = widget
        self._video_widgets = rebuilt

    def add_video(self, path: str, metadata: dict, label: str = "") -> None:
        """Add a video info widget to the sidebar."""
        if path in self._video_widgets:
            return

        widget = VideoInfoWidget(path, metadata, label=label)
        widget.offset_changed.connect(self.video_offset_changed)
        widget.mapping_changed.connect(self.video_mapping_changed)
        widget.remove_requested.connect(self.video_remove_requested)
        widget.visibility_changed.connect(self.video_visibility_changed)
        widget.badge_clicked.connect(self.video_badge_clicked)

        self.videos_layout.addWidget(widget)
        self._video_widgets[path] = widget
        self._apply_source_filter(self._source_filter.text())
        self._sync_open_files_disclosure()

    def remove_video(self, path: str) -> None:
        """Remove a video info widget."""
        widget = self._video_widgets.pop(path, None)
        if widget:
            self.videos_layout.removeWidget(widget)
            widget.deleteLater()
        self._sync_open_files_disclosure()

    def clear_sources(self) -> None:
        """Remove every source summary from the sidebar."""
        self._source_filter.clear()
        for path in list(self._imaging_widgets):
            self.remove_imaging(path)
        for path in list(self._video_widgets):
            self.remove_video(path)
        for widget in _widgets_of(self.sensors_layout, SensorInfoWidget):
            self.remove_sensor(widget.path)
        self._sync_open_files_disclosure()

    def add_sensor(
        self,
        path: str,
        channels: list[str],
        channel_visibility: Mapping[str, bool] | None = None,
        channel_descriptions: Mapping[str, str] | None = None,
        label: str = "",
    ) -> None:
        """Add a sensor info widget to the sidebar."""
        # Remove placeholder if present
        if self.sensors_layout.count() == 1:
            for placeholder in _widgets_of(self.sensors_layout, QLabel):
                self.sensors_layout.removeWidget(placeholder)
                placeholder.deleteLater()

        widget = SensorInfoWidget(
            path,
            channels,
            channel_visibility=channel_visibility,
            channel_descriptions=channel_descriptions,
            label=label,
        )
        widget.remove_requested.connect(self.sensor_remove_requested)
        widget.channel_remove_requested.connect(self.channel_remove_requested)
        widget.channel_visibility_changed.connect(self.channel_visibility_changed)
        widget.channel_group_visibility_changed.connect(self.channel_group_visibility_changed)
        widget.tracking_visibility_changed.connect(self.tracking_visibility_changed)
        widget.badge_clicked.connect(self.sensor_badge_clicked)
        widget.report_requested.connect(self.sensor_report_requested)
        widget.mapping_changed.connect(self.sensor_mapping_changed)
        widget.filter_changed.connect(self._refresh_source_filter)
        self.sensors_layout.addWidget(widget)
        self._apply_source_filter(self._source_filter.text())
        self._sync_open_files_disclosure()

    def _refresh_source_filter(self) -> None:
        """Reevaluate source cards after a per-source filter edit."""
        self._apply_source_filter(self._source_filter.text())

    def install_open_actions(
        self,
        open_video: QAction,
        open_sensor: QAction,
        reset: QAction,
    ) -> None:
        """Show the Open Files buttons, driven by the File menu's own actions."""
        self.btn_open_video.set_action(open_video)
        self.btn_open_sensor.set_action(open_sensor)
        self.btn_reset_session.set_action(reset)
        apply_role(self.btn_open_video, ControlRole.PRIMARY, "video")
        apply_role(self.btn_open_sensor, ControlRole.SECONDARY, "data")
        apply_role(self.btn_reset_session, ControlRole.DESTRUCTIVE, "reset")

    def install_open_imaging_action(self, action: QAction) -> None:
        """Show File → Open Imaging… beside the other data sources."""
        self.btn_open_imaging.set_action(action)
        apply_role(self.btn_open_imaging, ControlRole.SECONDARY, "imaging")

    def install_open_nwb_action(self, action: QAction) -> None:
        """Show File → Open NWB… with the other ways in."""
        self.btn_open_nwb.set_action(action)
        apply_role(self.btn_open_nwb, ControlRole.SECONDARY, "data")

    def install_open_session_action(self, action: QAction) -> None:
        """Show File → Open Session… with the other ways in."""
        self.btn_open_session.set_action(action)
        apply_role(self.btn_open_session, ControlRole.SECONDARY, "open")

    def install_align_action(self, action: QAction) -> None:
        """Show Align → Synchronize beside the open buttons."""
        self.btn_align.set_action(action)
        apply_role(self.btn_align, ControlRole.SECONDARY, "align")
        self.btn_align.setAccessibleDescription(
            tr("Fit an offset from events both recordings share")
        )

    def _apply_source_filter(self, text: str) -> None:
        """Filter source cards and channel rows across the whole inspector."""
        needle = text.strip().lower()
        for path, widget in (*self._video_widgets.items(), *self._imaging_widgets.items()):
            display = str(getattr(widget, "_display_name", "")).lower()
            widget.setVisible(not needle or needle in path.lower() or needle in display)

        for sensor_widget in _widgets_of(self.sensors_layout, SensorInfoWidget):
            source_matches = bool(
                needle
                and (
                    needle in sensor_widget.path.lower()
                    or needle in sensor_widget._display_name.lower()
                )
            )
            sensor_widget.set_external_filter("" if source_matches else needle)
            sensor_widget.setVisible(
                not needle or source_matches or sensor_widget.visible_channel_count() > 0
            )

    def set_tracking_controls(
        self, path: str, role: str, *, overlay_visible: bool, plot_visible: bool
    ) -> None:
        """Configure the presentation controls for one routed tracking source."""
        widget = self.sensor_widget(path)
        if widget is not None:
            widget.set_tracking_controls(
                role, overlay_visible=overlay_visible, plot_visible=plot_visible
            )

    def set_tracking_visible(self, path: str, surface: str, visible: bool) -> None:
        """Mirror a tracking presentation change into its sidebar control."""
        widget = self.sensor_widget(path)
        if widget is not None:
            widget.set_tracking_visible(surface, visible)

    def set_channel_visible(self, channel: str, visible: bool, source_id: str = "") -> bool:
        """Mirror plot-row visibility to the owning channel checkbox.

        *source_id* disambiguates a channel name shared by several loaded files.
        Without it the first owner wins, which is only safe when the caller
        already knows the name is unique.
        """
        if source_id:
            widget = self.sensor_widget(source_id)
            if widget is not None:
                return widget.set_channel_visible(channel, visible)
            return False
        for widget in _widgets_of(self.sensors_layout, SensorInfoWidget):
            if widget.set_channel_visible(channel, visible):
                return True
        return False

    def set_channels_visible(self, visibility: dict[str, bool], source_id: str = "") -> bool:
        """Mirror batched plot-row visibility to the owning source's checkboxes."""
        if not visibility:
            return False
        if source_id:
            widget = self.sensor_widget(source_id)
            return widget.set_channels_visible(visibility) if widget is not None else False
        updated = False
        for widget in _widgets_of(self.sensors_layout, SensorInfoWidget):
            if widget.set_channels_visible(visibility):
                updated = True
        return updated

    def remove_sensor(self, path: str) -> None:
        """Remove a sensor info widget."""
        for w in _widgets_of(self.sensors_layout, SensorInfoWidget):
            if True and w.path == path:
                self.sensors_layout.removeWidget(w)
                w.deleteLater()
                break

        if self.sensors_layout.count() == 0:
            self.sensors_layout.addWidget(_wrapped_note("No sensor data loaded."))
        self._sync_open_files_disclosure()

    def set_video_loader(self, path: str, loader: object) -> None:
        """Forward loader reference to VideoInfoWidget for properties panel."""
        w = self._video_widgets.get(path)
        if w:
            w.set_loader(loader)

    def add_imaging(
        self, path: str, info: ImagingMetadata, offset: float, drift: float, label: str = ""
    ) -> None:
        """Show an imaging stack's card, or update it when the stack was reopened."""
        widget = self._imaging_widgets.get(path)
        if widget is None:
            widget = ImagingInfoWidget(path, info, label=label)
            widget.mapping_changed.connect(self.imaging_mapping_changed)
            widget.remove_requested.connect(self.imaging_remove_requested)
            widget.properties_requested.connect(self.imaging_properties_requested)
            widget.visibility_changed.connect(self._on_imaging_card_visibility)
            self.imaging_layout.addWidget(widget)
            self._imaging_widgets[path] = widget
        widget.set_info(info)
        widget.set_mapping(offset, drift)
        self.imaging_group.setVisible(True)
        self._apply_source_filter(self._source_filter.text())
        self._sync_open_files_disclosure()

    def _on_imaging_card_visibility(self, _path: str, visible: bool) -> None:
        win = self.window()
        pane = getattr(win, "imaging_pane", None)
        if pane is not None:
            any_vis = any(w.visibility_cb.isChecked() for w in self._imaging_widgets.values())
            pane.setVisible(bool(visible or any_vis))

    def set_imaging_alignment(self, path: str, summary: str, *, accepted: bool) -> None:
        """Forward alignment status to an ``ImagingInfoWidget`` badge."""
        widget = self._imaging_widgets.get(path)
        if widget is not None:
            widget.set_alignment(summary, accepted=accepted)

    def set_imaging_inspection(self, path: str, inspection: SourceInspection) -> None:
        """Forward ``SourceInspection`` to an ``ImagingInfoWidget`` badge."""
        widget = self._imaging_widgets.get(path)
        if widget is not None:
            widget.set_inspection(inspection)

    def remove_imaging(self, path: str) -> None:
        """Remove an imaging stack's card."""
        widget = self._imaging_widgets.pop(path, None)
        if widget is not None:
            self.imaging_layout.removeWidget(widget)
            widget.deleteLater()
        self.imaging_group.setVisible(bool(self._imaging_widgets))
        self._sync_open_files_disclosure()

    def imaging_widget(self, path: str) -> ImagingInfoWidget | None:
        """The card for one imaging stack, if it has one."""
        return self._imaging_widgets.get(path)

    def set_imaging_mapping(self, path: str, offset: float, drift: float) -> None:
        """Show an imaging stack's mapping without re-emitting it."""
        widget = self._imaging_widgets.get(path)
        if widget is not None:
            widget.set_mapping(offset, drift)

    def properties_text(self, path: str) -> str:
        """The source's properties panel as plain text, read now; empty if unknown."""
        if path in self._imaging_widgets:
            return self._imaging_widgets[path].properties_text()
        widget: QWidget | None = self._video_widgets.get(path) or self.sensor_widget(path)
        panel = getattr(widget, "_props_panel", None)
        if panel is None:
            return ""
        refresh = getattr(panel, "refresh_live", None)
        if callable(refresh):
            refresh()
        return str(panel.as_plain_text())

    def set_video_pane(self, path: str, pane: object) -> None:
        """Forward VideoPane reference to VideoInfoWidget for live decode state."""
        w = self._video_widgets.get(path)
        if w:
            w.set_pane(pane)

    def set_video_alignment(self, path: str, summary: str, *, accepted: bool) -> None:
        """Tell one camera's badge how it is aligned."""
        widget = self._video_widgets.get(path)
        if widget:
            widget.set_alignment(summary, accepted=accepted)

    def set_sensor_alignment(self, path: str, summary: str, *, accepted: bool) -> None:
        """Tell one sensor's badge how it is aligned."""
        for widget in _widgets_of(self.sensors_layout, SensorInfoWidget):
            if widget.path == path:
                widget.set_alignment(summary, accepted=accepted)
                return

    def set_video_inspection(self, path: str, inspection: SourceInspection) -> None:
        """Forward SourceInspection to the VideoInfoWidget badge."""
        w = self._video_widgets.get(path)
        if w:
            w.set_inspection(inspection)

    def sensor_widget(self, path: str) -> SensorInfoWidget | None:
        """Return the widget owning *path*, or None when it is not loaded."""
        for widget in _widgets_of(self.sensors_layout, SensorInfoWidget):
            if True and widget.path == path:
                return widget
        return None

    def set_sensor_identity_count(self, path: str, count: int) -> None:
        """Show the accepted flip count beside one loaded pose source."""
        widget = self.sensor_widget(path)
        if widget is not None:
            widget.set_identity_count(count)

    def set_sensor_timing_locked(self, path: str, reason: str) -> None:
        """Lock *path*'s Offset and Drift with *reason*, or free them when it is empty."""
        widget = self.sensor_widget(path)
        if widget is not None:
            widget.set_timing_locked(reason)

    def set_sensor_mapping(self, path: str, offset: float, drift_ms_per_hour: float) -> None:
        """Show a restored sensor mapping without re-emitting it."""
        widget = self.sensor_widget(path)
        if widget is not None:
            widget.set_mapping(offset, drift_ms_per_hour)

    def set_video_offset(self, path: str, offset: float) -> None:
        """Show a restored or undone video offset, mirroring the sensor path.

        Undo has to drive the control the user drove, not just the pane behind
        it: leaving the spin box on the old value would show an offset the
        session no longer has.
        """
        widget = self._video_widgets.get(path)
        if widget is not None:
            widget.set_offset(offset)

    def video_offset(self, path: str) -> float:
        """Return the displayed offset for *path*, or 0.0 when not loaded."""
        widget = self._video_widgets.get(path)
        return widget.offset_spin.value() if widget is not None else 0.0

    def set_video_mapping(self, path: str, offset: float, drift_ms_per_hour: float) -> None:
        """Show a video's offset and drift together, without re-emitting either.

        `set_video_offset` moves one control; this moves both, for the callers
        that have a whole mapping to show -- a restored session, an accepted
        fit -- and would otherwise leave the drift reading the previous one's.
        """
        widget = self._video_widgets.get(path)
        if widget is not None:
            widget.set_mapping(offset, drift_ms_per_hour)

    def video_mapping(self, path: str) -> tuple[float, float]:
        """Return the displayed ``(offset_s, drift_ms_per_hour)`` for *path*."""
        widget = self._video_widgets.get(path)
        return widget.mapping() if widget is not None else (0.0, 0.0)

    def set_video_visible(self, path: str, visible: bool) -> None:
        """Set a video's visibility checkbox without re-emitting it."""
        widget = self._video_widgets.get(path)
        if widget is not None:
            widget.set_visible(visible)

    def sensor_mapping(self, path: str) -> tuple[float, float]:
        """Return the displayed ``(offset_s, drift_ms_per_hour)`` for *path*."""
        widget = self.sensor_widget(path)
        return widget.mapping() if widget is not None else (0.0, 0.0)

    def set_sensor_inspection(self, path: str, inspection: SourceInspection) -> None:
        """Forward SourceInspection to the SensorInfoWidget badge + panel."""
        for w in _widgets_of(self.sensors_layout, SensorInfoWidget):
            if True and w.path == path:
                w.set_inspection(inspection)
                break

    def _release_source_filter_focus(self) -> None:
        self._source_filter.setModified(False)
        self._source_filter.clearFocus()
        self.window().setFocus(Qt.FocusReason.OtherFocusReason)
