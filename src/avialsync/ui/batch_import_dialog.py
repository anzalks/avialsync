"""Dialog for verifying and categorizing batch drag-and-drop imports."""

import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from avialsync.core.registry import LoaderRegistry
from avialsync.core.rig_naming import match_label
from avialsync.core.source import ImagingSource, TimeSeriesSource, VideoSource
from avialsync.engine.drop_worker import TIED_KEY
from avialsync.ui.design_tokens import spacing
from avialsync.ui.elided_label import ElidedLabel
from avialsync.ui.i18n import tr
from avialsync.ui.tables import ThemedTable

logger = logging.getLogger(__name__)
SourceLoader = type[TimeSeriesSource | VideoSource | ImagingSource]


def _disambiguated_video_names(video_paths: Sequence[str]) -> dict[str, str]:
    """Return short labels for *video_paths*, adding parent segments only on collision."""
    labels: dict[str, str] = {}
    remaining = list(dict.fromkeys(video_paths))
    segments = {
        video: [part for part in Path(video).parts if part != Path(video).anchor]
        for video in remaining
    }
    max_depth = max((len(parts) for parts in segments.values()), default=1)
    for depth in range(1, max_depth + 1):
        if not remaining:
            break
        candidates = {
            video: "/".join(segments[video][-depth:]) if segments[video] else video
            for video in remaining
        }
        counts = Counter(candidates.values())
        still_ambiguous: list[str] = []
        for video in remaining:
            if counts[candidates[video]] == 1:
                labels[video] = candidates[video]
            else:
                still_ambiguous.append(video)
        remaining = still_ambiguous
    for video in remaining:
        labels[video] = video
    return labels


class BatchImportDialog(QDialog):
    """Presents dropped files to the user for type verification before loading."""

    def __init__(
        self,
        candidates: Sequence[tuple[Path, SourceLoader | None, dict | None]],
        parent: QWidget | None = None,
        labels: Mapping[str, str] | None = None,
        kinds: Mapping[str, str] | None = None,
        video_paths: Sequence[str] = (),
        registry: LoaderRegistry | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("Review Import Candidates"))
        # Wide enough that a lab filename keeps both ends after elision.
        self.setMinimumSize(920, 400)

        #: Row names a session supplied, by path. A recording's streams are all
        #: read by the same loader and all live under directories named after
        #: the acquisition board, so filename and type together still did not
        #: say which row was the 32-channel 30 kHz one — the only row whose
        #: import costs minutes and gigabytes.
        self._labels: Mapping[str, str] = labels or {}

        #: The kind of data a session declared for a path. One loader reads many
        #: kinds — every stream of a recording goes through the same reader — so
        #: without this an 18-channel IMU was typed "Electrophysiology Data"
        #: purely because neo is what reads it.
        self._kinds: Mapping[str, str] = kinds or {}

        # Group by detected type, then by the name actually shown, so a session's
        # rows sort the way they are read rather than by a path the user cannot see.
        def sort_key(
            item: tuple[Path, SourceLoader | None, dict | None],
        ) -> tuple[str, str]:
            path, loader_cls, _config = item
            type_name = loader_cls.__name__ if loader_cls else "zzz_none"
            return (type_name, self._row_name(path).lower())

        self._candidates = sorted(candidates, key=sort_key)
        self._calibration_paths = sorted(
            {path for path, _loader, _config in self._candidates if path.suffix.lower() == ".xcp"}
            | {
                path.with_suffix(".xcp")
                for path, _loader, _config in self._candidates
                if path.suffix.lower() == ".c3d" and path.with_suffix(".xcp").is_file()
            },
            key=lambda path: str(path).lower(),
        )
        self._calibration_set = set(self._calibration_paths)
        self._registry = registry if registry is not None else LoaderRegistry()
        self._build_category_map()
        self._video_paths = list(
            dict.fromkeys(
                [
                    *video_paths,
                    *(
                        str(path)
                        for path, loader, _ in self._candidates
                        if loader is not None and issubclass(loader, VideoSource)
                    ),
                    *(
                        str(config["overlay_video"])
                        for _, _, config in self._candidates
                        if config and config.get("overlay_video")
                    ),
                ]
            )
        )
        self._video_labels = _disambiguated_video_names(self._video_paths)

        layout = QVBoxLayout(self)

        batch_row = QHBoxLayout()
        self.select_all_button = QPushButton(tr("Load All"), self)
        self.select_all_button.setAccessibleName(tr("Load all detected files"))
        self.select_all_button.setToolTip(
            tr("Restore the detected format for every non-ambiguous file")
        )
        self.select_all_button.clicked.connect(self.select_all)
        self.clear_all_button = QPushButton(tr("Skip All"), self)
        self.clear_all_button.setAccessibleName(tr("Skip all files"))
        self.clear_all_button.setToolTip(tr("Set every file to Skip / Do Not Load"))
        self.clear_all_button.clicked.connect(self.clear_all)
        self._conflict_notice = QLabel("", self)
        self._conflict_notice.setWordWrap(True)
        self._conflict_notice.setVisible(False)
        batch_row.addWidget(self.select_all_button)
        batch_row.addWidget(self.clear_all_button)
        batch_row.addWidget(self._conflict_notice, 1)
        layout.addLayout(batch_row)

        self._table = ThemedTable(len(self._candidates), 4)
        self._table.setHorizontalHeaderLabels(
            [tr("File / Group"), tr("Detected Type"), tr("Use as"), tr("Calibration (XCP)")]
        )
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._table.setWordWrap(False)
        self._table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self._table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._table.verticalHeader().hide()
        layout.addWidget(self._table)

        self._combos: list[QComboBox] = []
        self._default_combo_indices: list[int] = []
        self._tied_rows: set[int] = set()
        self._exclusive_groups: dict[str, list[QComboBox]] = {}
        self._role_combos: list[QComboBox] = []
        self._calibration_combos: list[QComboBox] = []
        self._calibration_previous_indices: list[int] = []

        self._table.setUpdatesEnabled(False)
        try:
            for row, (path, default_loader, _config) in enumerate(self._candidates):
                self._populate_row(row, path, default_loader, _config)
            self._table.horizontalHeader().setSectionResizeMode(
                1, QHeaderView.ResizeMode.ResizeToContents
            )
            self._refresh_optional_columns()
            self._refresh_conflict_notice()
        finally:
            self._table.setUpdatesEnabled(True)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _populate_row(
        self,
        row: int,
        path: Path,
        default_loader: SourceLoader | None,
        _config: dict | None,
    ) -> None:
        name_item = QTableWidgetItem(self._row_name(path))
        name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        name_item.setToolTip(str(path))
        # The label below draws the name; the item keeps it only for readers
        # and assistive technology. Painted too, the same text landed twice a
        # pixel or two apart and read as smeared bold.
        name_item.setForeground(QBrush(Qt.GlobalColor.transparent))
        self._table.setItem(row, 0, name_item)
        name_label = ElidedLabel(self._row_name(path), self._table)
        name_label.setToolTip(str(path))
        name_label.setContentsMargins(spacing("s"), 0, spacing("s"), 0)
        self._table.setCellWidget(row, 0, name_label)

        combo = self._build_loader_combo(row, path, default_loader, _config, name_label)
        combo.setAccessibleName(tr("Detected type for {file}").format(file=path.name))
        self._table.setCellWidget(row, 1, combo)
        self._combos.append(combo)
        role_combo = QComboBox(self._table)
        role_combo.setAccessibleName(tr("Use for {file}").format(file=path.name))
        role_combo.setAccessibleDescription(
            tr("Choose data channels, 3D pose, or 2D pose for a named camera video")
        )
        self._table.setCellWidget(row, 2, role_combo)
        self._role_combos.append(role_combo)
        combo.currentIndexChanged.connect(lambda _index, at=row: self._update_roles(at))
        combo.currentIndexChanged.connect(
            lambda index, current=combo: self._exclusive_selection_changed(current, index)
        )
        combo.currentIndexChanged.connect(lambda _index: self._refresh_conflict_notice())
        self._update_roles(row)

        calibration_combo = QComboBox(self._table)
        calibration_combo.setAccessibleName(
            tr("Calibration file for {file}").format(file=path.name)
        )
        calibration_combo.setAccessibleDescription(tr("Choose a Vicon XCP camera calibration file"))
        calibration_combo.addItem(tr("Not required"), None)
        calibration_combo.setEnabled(False)
        calibration_combo.currentIndexChanged.connect(
            lambda index, at=row: self._calibration_changed(at, index)
        )
        self._table.setCellWidget(row, 3, calibration_combo)
        self._calibration_combos.append(calibration_combo)
        self._calibration_previous_indices.append(0)
        combo.currentIndexChanged.connect(lambda _index, at=row: self._update_calibration(at))
        self._update_calibration(row)
        combo.currentIndexChanged.connect(lambda _index: self._refresh_optional_columns())

    def _build_loader_combo(
        self,
        row: int,
        path: Path,
        default_loader: SourceLoader | None,
        _config: dict | None,
        name_label: ElidedLabel,
    ) -> QComboBox:
        combo = QComboBox()
        sidecar_suffix = path.suffix.lower()
        default_index = 0
        if sidecar_suffix == ".xcp":
            combo.addItem(tr("Calibration sidecar; select it on a tracking row"), None)
            combo.setEnabled(False)
        elif sidecar_suffix == ".x2d":
            combo.addItem(tr("Unsupported Vicon camera data; not a tracking source"), None)
            combo.setEnabled(False)
        else:
            combo.addItem(tr("— Skip / Do Not Load —"), None)
            wanted_kind = self._kinds.get(str(path), "")
            declared = default_loader is not None and str(path) in self._labels
            offered = [
                (label, loader_cls)
                for label, loader_cls in self._categories
                if not declared or loader_cls is default_loader
            ]
            fallback_index = 0
            for i, (label, loader_cls) in enumerate(offered, start=1):
                combo.addItem(label, loader_cls)
                if loader_cls != default_loader:
                    continue
                if fallback_index == 0:
                    fallback_index = i
                if wanted_kind and label == wanted_kind:
                    default_index = i
            if default_index == 0:
                if wanted_kind:
                    logger.warning(
                        "%s declared kind %r, which %s does not offer; using its own name.",
                        path.name,
                        wanted_kind,
                        default_loader.__name__ if default_loader else "no loader",
                    )
                default_index = fallback_index
            combo.setCurrentIndex(default_index)
        self._default_combo_indices.append(default_index)
        tied = (_config or {}).get(TIED_KEY)
        if tied:
            self._tied_rows.add(row)
            combo.setCurrentIndex(0)
            tip = tr("Several readers claim this file: {names}. Choose one.").format(
                names=", ".join(str(name) for name in tied)
            )
            combo.setToolTip(tip)
            name_label.setText(tr("⚠ {name} (choose format)").format(name=self._row_name(path)))
            name_label.setToolTip(tip)
        exclusive_group = str((_config or {}).get("_exclusive_group", ""))
        if exclusive_group:
            combo.setCurrentIndex(0)
            self._exclusive_groups.setdefault(exclusive_group, []).append(combo)
        return combo

    def _refresh_conflict_notice(self) -> None:
        """Visibly surface ambiguous TIED_KEY files waiting on an explicit format choice."""
        unresolved = sum(
            1
            for row in self._tied_rows
            if row < len(self._combos) and self._combos[row].currentIndex() == 0
        )
        if unresolved:
            self._conflict_notice.setText(
                tr(
                    "⚠ {count} file(s) match multiple formats — choose their Detected Type "
                    "below to load them."
                ).format(count=unresolved)
            )
            self._conflict_notice.setVisible(True)
        else:
            self._conflict_notice.setText("")
            self._conflict_notice.setVisible(False)

    def select_all(self) -> None:
        """Restore detected formats across non-ambiguous, non-exclusive rows."""
        exclusive_combos = {c for grp in self._exclusive_groups.values() for c in grp}
        for row, combo in enumerate(self._combos):
            if not combo.isEnabled() or row in self._tied_rows or combo in exclusive_combos:
                continue
            target = self._default_combo_indices[row]
            if target > 0 and target < combo.count():
                combo.setCurrentIndex(target)
        self._refresh_conflict_notice()

    def clear_all(self) -> None:
        """Set every enabled row to Skip / Do Not Load."""
        for combo in self._combos:
            if combo.isEnabled() and combo.count() > 0:
                combo.setCurrentIndex(0)
        self._refresh_conflict_notice()

    def _refresh_optional_columns(self) -> None:
        """Show "Use as" and "Calibration" only while some row can use them.

        Most imports -- imaging, ephys, a microscope trial -- have no pose role
        and no Vicon calibration; two columns of greyed-out choices there only
        ask the user to wonder what they are for.
        """
        roles = any(combo.isEnabled() for combo in self._role_combos)
        calibration = any(combo.isEnabled() for combo in self._calibration_combos)
        self._table.setColumnHidden(2, not roles)
        self._table.setColumnHidden(3, not calibration)

    def _update_calibration(self, row: int) -> None:
        combo = self._calibration_combos[row]
        loader = self._combos[row].currentData()
        if getattr(loader, "calibration_suffix", None) != ".xcp":
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(tr("Not required"), None)
            combo.setCurrentIndex(0)
            combo.setEnabled(False)
            combo.blockSignals(False)
            self._calibration_previous_indices[row] = 0
            return

        path, _default_loader, config = self._candidates[row]
        config_xcp = str((config or {}).get("xcp_path", ""))
        calibration_paths = list(self._calibration_paths)
        sibling_xcp = path.with_suffix(".xcp")
        has_sibling = sibling_xcp in self._calibration_set or sibling_xcp.is_file()
        if has_sibling and sibling_xcp not in self._calibration_set:
            self._calibration_set.add(sibling_xcp)
        if has_sibling and sibling_xcp not in calibration_paths:
            calibration_paths.append(sibling_xcp)
        if config_xcp and Path(config_xcp) not in calibration_paths:
            calibration_paths.append(Path(config_xcp))

        previous_data = combo.currentData()
        calibration_values = {str(calibration_path) for calibration_path in calibration_paths}
        default_xcp = (
            previous_data
            if isinstance(previous_data, str) and previous_data in calibration_values
            else config_xcp
        )
        if not default_xcp and has_sibling:
            default_xcp = str(sibling_xcp)
        if not default_xcp and len(calibration_paths) == 1:
            default_xcp = str(calibration_paths[0])

        combo.blockSignals(True)
        combo.clear()
        combo.addItem(tr("Auto-detect matching XCP"), None)
        for calibration_path in calibration_paths:
            combo.addItem(calibration_path.name, str(calibration_path))
        combo.addItem(tr("Browse…"), "__browse_xcp__")
        selected_index = combo.findData(default_xcp) if default_xcp else 0
        combo.setCurrentIndex(selected_index if selected_index >= 0 else 0)
        combo.setEnabled(True)
        combo.blockSignals(False)
        self._calibration_previous_indices[row] = combo.currentIndex()

    def _calibration_changed(self, row: int, index: int) -> None:
        combo = self._calibration_combos[row]
        if combo.itemData(index) != "__browse_xcp__":
            self._calibration_previous_indices[row] = index
            return

        path = self._candidates[row][0]
        selected, _ = QFileDialog.getOpenFileName(
            self,
            tr("Select Vicon Calibration"),
            str(path.parent),
            tr("Vicon calibration files (*.xcp)"),
        )
        combo.blockSignals(True)
        if selected:
            selected_index = combo.findData(selected)
            if selected_index < 0:
                combo.insertItem(combo.count() - 1, Path(selected).name, selected)
                selected_index = combo.findData(selected)
            combo.setCurrentIndex(selected_index)
            self._calibration_previous_indices[row] = selected_index
        else:
            combo.setCurrentIndex(self._calibration_previous_indices[row])
        combo.blockSignals(False)

    def _row_name(self, path: Path) -> str:
        """Return what to call *path*: the session's own label, else its filename."""
        return self._labels.get(str(path)) or path.name

    def _build_category_map(self) -> None:
        """Map semantic labels to actual loader classes."""
        self._categories: list[tuple[str, SourceLoader]] = []
        available_loaders = self._registry.loaders()

        # Add predefined semantic mappings for built-in loaders
        # Every format names itself, so a new one appears here by being
        # installed. A third-party plugin is listed exactly like a built-in;
        # this dialog knows no format by name.
        for loader in available_loaders:
            self._categories.append((loader.display_name(), loader))
            for alias in loader.display_aliases():
                self._categories.append((alias, loader))

    def _update_roles(self, row: int) -> None:
        """Offer only pose uses the chosen loader declares, with a camera target."""
        combo = self._role_combos[row]
        loader = self._combos[row].currentData()
        config = self._candidates[row][2] or {}
        previous = combo.currentData()
        wanted = (
            previous
            if previous is not None
            else [
                config.get("role", ""),
                config.get("overlay_video", ""),
            ]
        )
        combo.clear()
        combo.addItem(tr("Data channels"), ["", ""])
        if isinstance(loader, type) and issubclass(loader, TimeSeriesSource):
            roles = loader.pose_roles()
            if "pose3d" in roles or config.get("role") == "pose3d":
                combo.addItem(tr("3D pose"), ["pose3d", ""])
            if "pose3d_overlay2d" in roles or config.get("role") == "pose3d_overlay2d":
                for video in self._video_paths:
                    video_label = self._video_labels.get(video, Path(video).name)
                    combo.addItem(
                        tr("3D pose and 2D overlay on {video}").format(video=video_label),
                        ["pose3d_overlay2d", video],
                    )
            if "overlay2d" in roles or config.get("role") == "overlay2d":
                for video in self._video_paths:
                    video_label = self._video_labels.get(video, Path(video).name)
                    combo.addItem(
                        tr("2D pose on {video}").format(video=video_label),
                        ["overlay2d", video],
                    )
        if wanted == ["", ""]:
            wanted = self._declared_by_the_file(row, loader) or wanted
        index = combo.findData(wanted)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.setEnabled(combo.count() > 1)

    def _exclusive_selection_changed(self, current: QComboBox, index: int) -> None:
        """Keep an experiment-folder picker to one selected trial at a time."""
        if index == 0:
            return
        for group in self._exclusive_groups.values():
            if current not in group:
                continue
            for sibling in group:
                if sibling is not current:
                    sibling.setCurrentIndex(0)
            return

    def _declared_by_the_file(self, row: int, loader: object) -> list[str] | None:
        """The pose use this file names for itself, when it names one.

        A tracking file whose name says which camera it came from has already
        answered the question the combo asks, and defaulting it to *Data
        channels* is how a pose file gets imported as eighty-one plotted
        columns. Only unambiguous single-camera or stem-matched pairings apply;
        derived-only ``*_prop_3d.csv`` files with no XYZ landmarks stay plotted.
        """
        if not isinstance(loader, type) or not issubclass(loader, TimeSeriesSource):
            return None
        path = self._candidates[row][0]
        if path.name.lower().endswith("_prop_3d.csv") and "pose3d" in loader.pose_roles():
            probe = getattr(loader, "has_3d_pose_triplets", None)
            return ["pose3d", ""] if not callable(probe) or probe(path) else ["", ""]
        if "overlay2d" not in loader.pose_roles():
            return None
        matched = self._auto_pair_video(path)
        if matched is not None:
            return ["overlay2d", matched]
        return None

    def _auto_pair_video(self, path: Path) -> str | None:
        """Pair *path* with its camera video without collapsing colliding stems."""
        stem_counts = Counter(Path(video).stem.lower() for video in self._video_paths)
        unique_stems = {
            Path(video).stem: video
            for video in self._video_paths
            if stem_counts[Path(video).stem.lower()] == 1
        }
        named = match_label(path.stem, unique_stems)
        if named is not None:
            return unique_stems[named]

        colliding = [
            video for video in self._video_paths if stem_counts[Path(video).stem.lower()] > 1
        ]
        if colliding:
            same_dir = [video for video in colliding if Path(video).parent == path.parent]
            if len(same_dir) == 1:
                return same_dir[0]
            parent_counts = Counter(
                Path(video).parent.name.lower() for video in colliding if Path(video).parent.name
            )
            unique_parents = {
                Path(video).parent.name: video
                for video in colliding
                if Path(video).parent.name and parent_counts[Path(video).parent.name.lower()] == 1
            }
            by_stem = match_label(path.stem, unique_parents)
            if by_stem is not None:
                return unique_parents[by_stem]
            by_parent = {k.lower(): v for k, v in unique_parents.items()}.get(
                path.parent.name.lower()
            )
            if by_parent is not None:
                return by_parent

        if len(self._video_paths) == 1:
            return self._video_paths[0]
        return None

    def get_selections(
        self,
    ) -> list[tuple[Path, SourceLoader, dict | None]]:
        """Return the user-approved (Path, Loader, Config) tuples."""
        results = []
        for (path, _, config), combo, role_combo, calibration_combo in zip(
            self._candidates,
            self._combos,
            self._role_combos,
            self._calibration_combos,
            strict=True,
        ):
            loader_cls = combo.currentData()
            if loader_cls is not None:
                role, video = role_combo.currentData()
                chosen = dict(config or {})
                chosen.pop("_exclusive_group", None)
                chosen.pop(TIED_KEY, None)
                chosen.pop("role", None)
                chosen.pop("overlay_video", None)
                if role:
                    chosen["role"] = role
                if video:
                    chosen["overlay_video"] = video
                calibration_path = calibration_combo.currentData()
                if isinstance(calibration_path, str):
                    chosen["xcp_path"] = calibration_path
                results.append((path, loader_cls, chosen if chosen or config is not None else None))
        return results
