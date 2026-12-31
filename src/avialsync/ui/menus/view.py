"""Build the View menu from live actions."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtGui import QAction, QActionGroup, QKeySequence
from PySide6.QtWidgets import QMenu, QMenuBar

from avialsync.core.commands import SetOverlayVisibleCommand
from avialsync.core.settings_schema import setting_for
from avialsync.ui import stimulus_blinker
from avialsync.ui.controllers import calibration_controller, gap_view
from avialsync.ui.i18n import tr
from avialsync.ui.overlay_registry import all_layers, layer_for
from avialsync.ui.time_format import TimeDisplayMode

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

Register = Callable[[QAction, str], QAction]


def apply_overlay_state(window: MainWindow) -> None:
    """Push registered visibility to video, 3D, and live action followers."""
    window.video_grid.set_overlay_visibility(window.overlay_state.visibility_for)
    canvas = window.tracking_3d_pane.canvas
    canvas.set_point_labels_visible(window.overlay_state.is_visible("tracking.3d_point_labels"))
    canvas.set_wheel_visible(
        window.overlay_state.is_visible("tracking.wheel"),
        window.overlay_state.is_visible("tracking.wheel_hidden"),
    )
    canvas.set_props_visible(window.overlay_state.is_visible("tracking.props"))
    canvas.set_physical_form_visible(window.overlay_state.is_visible("tracking.physical_form"))
    # Action followers must hear undo as well as clicks. The toggled echo is
    # harmless: _on_overlay_toggled ignores visibility already held.
    for overlay_id, action in getattr(window, "_overlay_actions", {}).items():
        action.setChecked(window.overlay_state.is_visible(overlay_id))


def build_overlays_menu(window: MainWindow, register: Register) -> None:
    """Generate View -> Overlays from the registry, grouped."""
    window.__dict__["_overlay_register"] = register
    window._overlay_actions = {}
    _populate_overlays_menu_items(window, register, existing={})
    window._apply_overlay_state()


def rebuild_overlays_menu(window: MainWindow) -> None:
    """Refresh View -> Overlays after dynamic plugin overlay layers are registered."""
    overlays_menu = getattr(window, "_overlays_menu", None)
    register = window.__dict__.get("_overlay_register")
    if overlays_menu is None or not callable(register):
        return
    window.overlay_state.sync_registered_layers()
    existing = dict(getattr(window, "_overlay_actions", {}))
    overlays_menu.clear()
    _populate_overlays_menu_items(window, register, existing=existing)
    window._apply_overlay_state()


def _populate_overlays_menu_items(
    window: MainWindow, register: Register, *, existing: dict[str, QAction]
) -> None:
    current_group = ""
    for layer in all_layers():
        if current_group and layer.group != current_group:
            window._overlays_menu.addSeparator()
        current_group = layer.group

        prev = existing.get(layer.overlay_id)
        if prev is not None:
            window._overlays_menu.addAction(prev)
            prev.setChecked(window.overlay_state.is_visible(layer.overlay_id))
            window._overlay_actions[layer.overlay_id] = prev
            continue

        action = QAction(tr(layer.label).replace("&", "&&"), window)
        window._overlays_menu.addAction(action)
        action.setCheckable(True)
        action.setChecked(window.overlay_state.is_visible(layer.overlay_id))
        action.setToolTip(tr(layer.description))
        if layer.locked:
            action.setEnabled(False)
        else:
            action.toggled.connect(
                lambda checked, oid=layer.overlay_id: window._on_overlay_toggled(oid, checked)
            )
        register(action, "View")
        window._overlay_actions[layer.overlay_id] = action

    window._overlays_menu.addSeparator()
    blinker_menu = _attach_menu(
        window,
        window._overlays_menu,
        QMenu(tr("Stimulus Blinker Channels"), window._overlays_menu),
    )
    blinker_menu.aboutToShow.connect(
        lambda m=blinker_menu: stimulus_blinker.populate_blinker_menu(window, m)
    )
    window._overlays_menu.addSeparator()
    _add_show_hide_all_actions(window, register)


def _add_show_hide_all_actions(window: MainWindow, register: Register) -> None:
    prev_show = window.__dict__.get("_act_overlays_show_all")
    prev_hide = window.__dict__.get("_act_overlays_hide_all")
    if isinstance(prev_show, QAction) and isinstance(prev_hide, QAction):
        window._overlays_menu.addAction(prev_show)
        window._overlays_menu.addAction(prev_hide)
        return
    show_all = QAction(tr("Show All"), window)
    window._overlays_menu.addAction(show_all)
    show_all.setToolTip(tr("Turn on every switchable video and 3D overlay layer"))
    show_all.triggered.connect(lambda: window._set_all_overlays(True))
    register(show_all, "View")
    window.__dict__["_act_overlays_show_all"] = show_all
    hide_all = QAction(tr("Hide All"), window)
    window._overlays_menu.addAction(hide_all)
    hide_all.setToolTip(tr("Turn off every switchable video and 3D overlay layer"))
    hide_all.triggered.connect(lambda: window._set_all_overlays(False))
    register(hide_all, "View")
    window.__dict__["_act_overlays_hide_all"] = hide_all


def overlay_toggled(
    window: MainWindow, overlay_id: str, visible: bool, camera: str | None = None
) -> None:
    """Apply an overlay change and record it as undoable."""
    prior_overrides = window.overlay_state.camera_overrides(camera) if camera is not None else {}
    before_override = prior_overrides.get(overlay_id) if camera is not None else None
    if not window.overlay_state.set_visible(overlay_id, visible, camera):
        return
    layer = layer_for(overlay_id)
    window._record(
        SetOverlayVisibleCommand(
            overlay_id=overlay_id,
            visible=visible,
            camera=camera,
            display_name=layer.label if layer else overlay_id,
            before_override=before_override,
            has_before_override=camera is not None,
        )
    )
    window._apply_overlay_state()
    if overlay_id in (
        calibration_controller.REPROJECTION_OVERLAY,
        calibration_controller.REPROJECTION_SKELETON_OVERLAY,
    ):
        # Draws with the calibration in force, or offers to find one; never
        # a dialog in front of a checkbox or Show All.
        calibration_controller.reprojection_toggled(window, visible)


def set_all_overlays(window: MainWindow, visible: bool) -> None:
    """Show or hide every overlay that is not locked."""
    for layer in all_layers():
        if not layer.locked:
            window._on_overlay_toggled(layer.overlay_id, visible)


def _attach_menu(window: MainWindow, parent: QMenuBar | QMenu, sub: QMenu) -> QMenu:
    """Add *sub* to *parent* and retain a Python reference on *window*."""
    sub.setToolTipsVisible(True)
    parent.addMenu(sub)
    window.__dict__.setdefault("_menus", []).append(sub)
    return sub


def build_view_menu(window: MainWindow, menu: QMenuBar, _reg: Register) -> QMenu:
    """Create View actions without duplicating their QAction identity."""
    view_menu = _attach_menu(window, menu, QMenu(tr("View"), menu))
    _view_modes(window, view_menu, _reg)
    _view_overlays(window, view_menu, _reg)
    _view_panels(window, view_menu, _reg)
    _view_inspector(window, view_menu, _reg)
    _view_navigation(window, view_menu, _reg)
    return view_menu


def _view_modes(window: MainWindow, view_menu: QMenu, _reg: Register) -> None:
    """Offer appearance and time display modes."""
    theme_menu = _attach_menu(window, view_menu, QMenu(tr("Theme"), view_menu))
    window._theme_group = QActionGroup(window)
    theme_tips = {
        "system": tr("Follow the operating system's light or dark appearance and accent colour"),
        "dark": tr("Use AvialSync's dark surface palette while keeping the system accent colour"),
        "light": tr("Use AvialSync's light surface palette while keeping the system accent colour"),
    }
    for label, key in [(tr("System"), "system"), (tr("Dark"), "dark"), (tr("Light"), "light")]:
        ta = theme_menu.addAction(label)
        ta.setCheckable(True)
        ta.setData(key)
        ta.setToolTip(theme_tips[key])
        window._theme_group.addAction(ta)
        _reg(ta, "View")
    window._theme_group.triggered.connect(window._on_theme_selected)
    window._sync_theme_menu()

    font_menu = _attach_menu(window, view_menu, QMenu(tr("Font Size"), view_menu))
    window._font_size_group = QActionGroup(window)
    # The same choices and names as Preferences: one authority (rule 15).
    font_setting = setting_for("font/preference")
    assert font_setting is not None
    for key, label in zip(font_setting.choices, font_setting.choice_labels, strict=True):
        fa = font_menu.addAction(tr(label))
        fa.setCheckable(True)
        fa.setData(key)
        fa.setToolTip(tr("Scale interface text to {size}").format(size=tr(label)))
        window._font_size_group.addAction(fa)
        _reg(fa, "View")
    window._font_size_group.triggered.connect(window._on_font_size_selected)
    window._sync_font_size_menu()

    time_menu = _attach_menu(window, view_menu, QMenu(tr("Time Display"), view_menu))
    window._time_mode_group = QActionGroup(window)
    time_tips = {
        TimeDisplayMode.RELATIVE: tr("Show elapsed time since master-clock zero (HH:MM:SS.fff)"),
        TimeDisplayMode.UTC: tr("Show UTC wall-clock time when session epoch is known"),
        TimeDisplayMode.LOCAL_TOD: tr("Show timestamps in local wall-clock time of day"),
    }
    for label, mode in [
        (tr("Relative (HH:MM:SS)"), TimeDisplayMode.RELATIVE),
        (tr("UTC"), TimeDisplayMode.UTC),
        (tr("Local time of day"), TimeDisplayMode.LOCAL_TOD),
    ]:
        ta = time_menu.addAction(label)
        ta.setCheckable(True)
        ta.setData(mode)
        ta.setToolTip(time_tips[mode])
        ta.setChecked(mode == TimeDisplayMode.RELATIVE)
        window._time_mode_group.addAction(ta)
        _reg(ta, "View")
    window._time_mode_group.triggered.connect(lambda a: window._set_time_mode(a.data()))

    view_menu.addSeparator()


def _view_overlays(window: MainWindow, view_menu: QMenu, _reg: Register) -> None:
    """Offer registered overlays and original tracker."""
    # Reset Plot Zoom — single authority; QShortcut removed from _setup_shortcuts
    # Overlays: one checkbox per registered layer, generated from the
    # registry so a new overlay cannot ship without one.
    window._overlays_menu = _attach_menu(window, view_menu, QMenu(tr("Overlays"), view_menu))
    window._build_overlays_menu(_reg)
    window.tracking_3d_pane.install_reprojection_action(
        window._overlay_actions[calibration_controller.REPROJECTION_OVERLAY]
    )
    window.tracking_3d_pane.install_point_labels_action(
        window._overlay_actions["tracking.3d_point_labels"]
    )
    window.wheel_tab.install_overlay_actions(
        window._overlay_actions["tracking.wheel"], window._overlay_actions["tracking.wheel_hidden"]
    )
    window.view_toolbar.install_tracking_points_action(window._overlay_actions["tracking.points"])
    window._act_show_original_tracker = view_menu.addAction(tr("Show Original Tracking"))
    window._act_show_original_tracker.setCheckable(True)
    window._act_show_original_tracker.toggled.connect(window._set_show_original_tracker)
    _reg(window._act_show_original_tracker, "View")
    window._act_show_original_tracker.setToolTip(
        tr("Draw the tracking the model predicted, ignoring accepted identity swaps")
    )
    window.view_toolbar.install_original_tracker_action(window._act_show_original_tracker)
    window._require(
        window._act_show_original_tracker,
        lambda: bool(window._pose_schemas),
        tr("Import a pose source before comparing the original tracker."),
    )


def _sync_workspace_actions(window: MainWindow, _reg: Register) -> None:
    """Expose View -> Workspace commands to CommandPalette without leaking stale entries."""
    window._all_actions[:] = [
        act for act in window._all_actions if not act.property("av_workspace_dynamic")
    ]
    for act in window._workspace_menu.actions():
        if act.isSeparator() or not act.text():
            continue
        sub = act.menu()
        if sub is not None:
            continue
        act.setProperty("av_workspace_dynamic", True)
        _reg(act, "View")


def _view_panels(window: MainWindow, view_menu: QMenu, _reg: Register) -> None:
    """Offer detachable panes and saved workspaces."""
    window._act_detach_plots = view_menu.addAction(tr("Detach Plots"))
    window._act_detach_plots.setCheckable(True)
    window._act_detach_plots.setToolTip(
        tr("Show the plot pane in a separate window for another display")
    )
    window._act_detach_plots.toggled.connect(window._set_plots_detached)
    _reg(window._act_detach_plots, "View")

    window._act_detach_3d = view_menu.addAction(tr("Detach 3D View"))
    window._act_detach_3d.setCheckable(True)
    window._act_detach_3d.setToolTip(
        tr("Show the 3D tracking view in a separate window for another display")
    )
    window._act_detach_3d.toggled.connect(window.panel_detachment.set_tracking_3d_detached)
    _reg(window._act_detach_3d, "View")

    window._act_detach_imaging = view_menu.addAction(tr("Detach Imaging"))
    window._act_detach_imaging.setCheckable(True)
    window._act_detach_imaging.setToolTip(
        tr("Show the two-photon imaging pane in a separate window for another display")
    )
    window._act_detach_imaging.toggled.connect(window.panel_detachment.set_imaging_detached)
    _reg(window._act_detach_imaging, "View")
    window._require(
        window._act_detach_imaging,
        lambda: (
            bool(window.imaging_pane.source_paths()) or window.panel_detachment.imaging_detached
        ),
        tr("Load an imaging stack before detaching the imaging pane."),
    )

    window._act_panels_back = view_menu.addAction(tr("Bring Panels Back"))
    window._act_panels_back.setToolTip(
        tr("Re-dock every panel and move any stray window back onto this screen")
    )
    window._act_panels_back.triggered.connect(window._bring_panels_back)
    _reg(window._act_panels_back, "View")
    view_menu.addSeparator()

    window._workspace_menu = _attach_menu(window, view_menu, QMenu(tr("Workspace"), view_menu))
    window._rebuild_workspace_menu()
    _sync_workspace_actions(window, _reg)
    window._workspace_menu.aboutToShow.connect(lambda: _sync_workspace_actions(window, _reg))
    view_menu.addSeparator()


def _view_inspector(window: MainWindow, view_menu: QMenu, _reg: Register) -> None:
    """One action per inspector page, plus secondary pop-out windows."""
    inspector_menu = _attach_menu(window, view_menu, QMenu(tr("Inspector"), view_menu))
    inspector_menu.addAction(_reg(window.inspector_dock.toggleViewAction(), "View"))
    inspector_menu.addSeparator()
    nav = window._left_tabs
    window._inspector_actions = []
    for index in range(nav.count()):
        name = nav.tabText(index)
        action = inspector_menu.addAction(tr("Show {page}").format(page=name))
        action.setToolTip(tr("Show the {page} page in the inspector").format(page=name))
        action.triggered.connect(lambda _checked=False, i=index: nav.setCurrentIndex(i))
        window._inspector_actions.append(_reg(action, "View"))
    tasks = inspector_menu.addAction(tr("Show Tasks"))
    tasks.setToolTip(tr("Show running and recently finished background tasks"))
    tasks.triggered.connect(lambda: window.tasks_button.show_popover())
    window._inspector_actions.append(_reg(tasks, "View"))
    inspector_menu.addSeparator()
    pop_current = inspector_menu.addAction(tr("Pop Out Current Inspector Page"))
    pop_current.setToolTip(
        tr("Open the active inspector page in a separate window alongside this dock")
    )
    pop_current.triggered.connect(lambda: window.panel_detachment.pop_out_inspector_page())
    _reg(pop_current, "View")
    pop_menu = _attach_menu(window, inspector_menu, QMenu(tr("Pop Out Page"), inspector_menu))
    for index in range(nav.count()):
        name = nav.tabText(index)
        pop_act = pop_menu.addAction(tr("Pop Out {page}").format(page=name))
        pop_act.setToolTip(
            tr("Show {page} in its own window while keeping Sources open").format(page=name)
        )
        pop_act.triggered.connect(
            lambda _checked=False, i=index: window.panel_detachment.pop_out_inspector_page(i)
        )
        _reg(pop_act, "View")
    view_menu.addSeparator()


def _view_navigation(window: MainWindow, view_menu: QMenu, _reg: Register) -> None:
    """Offer plot zoom and video fitting commands."""
    window._act_reset_zoom = window.plot_pane.reset_action
    view_menu.addAction(window._act_reset_zoom)
    window._act_reset_zoom.setProperty("av_id", "view_reset_plot_zoom")
    window._act_reset_zoom.setShortcut(QKeySequence("Ctrl+0"))
    _reg(window._act_reset_zoom, "View")
    window._require(
        window._act_reset_zoom,
        lambda: bool(window.plot_pane.channels),
        tr("There are no plots to reset until data is loaded."),
    )

    window._act_fit_videos = view_menu.addAction(tr("Fit All Videos"))
    window._act_fit_videos.setShortcut(QKeySequence("Ctrl+Shift+0"))
    window._act_fit_videos.setToolTip(
        tr("Show every camera's whole frame again: zoom 1.00x, no pan (Ctrl+Shift+0)")
    )
    window._act_fit_videos.triggered.connect(window.video_grid.reset_all_views)
    _reg(window._act_fit_videos, "View")
    window._require(
        window._act_fit_videos,
        lambda: bool(window.video_grid.pane_paths()),
        tr("There are no videos to fit until one is loaded."),
    )
    window.view_toolbar.install_fit_videos_action(window._act_fit_videos)
    _view_video_tools(window, view_menu, _reg)

    window._act_collapse_gaps = view_menu.addAction(tr("Collapse Gaps Without Data"))
    window._act_collapse_gaps.setCheckable(True)
    window._act_collapse_gaps.setChecked(gap_view.collapse_enabled())
    window._act_collapse_gaps.setToolTip(
        tr(
            "Skip the time no loaded source recorded anything in, on the timeline and in "
            "playback. Timestamps are unchanged."
        )
    )
    window._act_collapse_gaps.toggled.connect(lambda on: gap_view.set_collapse(window, on))
    _reg(window._act_collapse_gaps, "View")

    window._act_fullscreen = view_menu.addAction(tr("Fullscreen"))
    window._act_fullscreen.setShortcut(QKeySequence(QKeySequence.StandardKey.FullScreen))
    window._act_fullscreen.triggered.connect(window._toggle_fullscreen)
    _reg(window._act_fullscreen, "View")
    window._act_fullscreen.setToolTip(tr("Show the selected camera alone, or every camera again"))
    window.view_toolbar.install_fullscreen_action(window._act_fullscreen)
    window._require(
        window._act_fullscreen,
        lambda: bool(window.video_grid._paths),
        tr("Load a video — fullscreen applies to a camera pane."),
    )
    _install_plot_context_actions(window)


def _view_video_tools(window: MainWindow, view_menu: QMenu, _reg: Register) -> None:
    """Install Grid View and Pan Videos as live View actions and toolbar buttons."""
    grid_act = view_menu.addAction(tr("Grid View"))
    grid_act.setCheckable(True)
    grid_act.setChecked(window.video_grid.grid_mode)
    grid_act.setToolTip(tr("Arrange camera videos in an NxN grid instead of a horizontal strip"))
    grid_act.toggled.connect(
        lambda checked: (
            window.video_grid.set_user_grid_mode(checked)
            if checked != window.video_grid.grid_mode
            else None
        )
    )
    window.video_grid.grid_mode_changed.connect(grid_act.setChecked)
    _reg(grid_act, "View")
    window.__dict__["_act_grid_view"] = grid_act
    window.view_toolbar.install_grid_view_action(grid_act)

    pan_act = view_menu.addAction(tr("Pan Videos"))
    pan_act.setCheckable(True)
    pan_act.setToolTip(
        tr("Drag magnified camera views to pan (Ctrl+left-drag and middle-drag also pan)")
    )
    pan_act.toggled.connect(lambda checked: _set_video_pan_mode(window, checked))
    window.video_grid.pan_mode_changed.connect(pan_act.setChecked)
    _reg(pan_act, "View")
    window.__dict__["_act_pan_videos"] = pan_act
    window._require(
        pan_act,
        lambda: pan_act.isChecked() or bool(window.video_grid.pane_paths()),
        tr("Load a video before panning camera views."),
    )
    window.view_toolbar.install_pan_action(pan_act)


def _set_video_pan_mode(window: MainWindow, checked: bool) -> None:
    """Apply Pan mode across camera panes, clearing conflicting drag modes and restoring clicks."""
    from avialsync.ui.prop_click_modes import has_active_place_mode

    if checked:
        if window._act_fix_tracker.isChecked():
            window._act_fix_tracker.setChecked(False)
    window.video_grid.set_pan_mode(checked)
    if not checked and has_active_place_mode(window):
        window.video_grid.set_marker_place_mode(True)


def _install_plot_context_actions(window: MainWindow) -> None:
    ctx_actions = [window._act_reset_zoom]
    mark_range = getattr(window, "_act_mark_range", None)
    if mark_range is not None:
        ctx_actions.append(mark_range)
    window.plot_pane.set_context_actions(ctx_actions)
