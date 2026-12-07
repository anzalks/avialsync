"""Signal wiring MainWindow installs during construction.

Moved from ``MainWindow.__init__`` (WINDOW_COMPOSITION_PLAN A10) without
reordering: where two slots share a signal they still connect, and so run, in
the order written here. Every receiver is a bound method of the window, so
delivery semantics are unchanged.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from avialsync.ui import ethogram_bar, imaging_integration, stimulus_blinker

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow


def connect_annotations(window: MainWindow) -> None:
    """Keep the timeline, command availability, and undo log in step with annotations."""
    window.annotation_store.frame_resolver = lambda t: (
        ethogram_bar.frames_at(window, t) if window.video_grid.panes else None
    )
    window.annotation_store.changed.connect(window._update_timeline_annotations)
    # Export Changes is available exactly when one of these has something
    # in it, so both drive the availability pass.
    window.annotation_store.changed.connect(window._refresh_action_availability)
    window.annotation_store.marker_added.connect(window._record_marker_added)
    window.annotation_store.marker_removed.connect(window._record_marker_removed)
    window.annotation_store.marker_relabelled.connect(window._record_marker_relabelled)
    window.annotation_store.marker_moved.connect(window._record_marker_moved)


def connect_sources(window: MainWindow) -> None:
    """Route the Sources sidebar's per-source gestures to the window."""
    window.sidebar.video_offset_changed.connect(window._select_video)
    window.sidebar.video_offset_changed.connect(window._on_video_offset_changed)
    window.sidebar.video_mapping_changed.connect(window._on_video_mapping_changed)
    window.sidebar.video_badge_clicked.connect(window._select_video)
    window.sidebar.video_remove_requested.connect(window._on_video_remove_requested)
    # Persist before a removed pane's media client is torn down: that
    # teardown can fault on Windows, and mid-session it would otherwise
    # cost everything since the last autosave.
    window.video_grid.pane_detached.connect(window._write_session_snapshot)
    window.sidebar.video_visibility_changed.connect(window._on_video_visibility_changed)
    imaging_integration.connect_sidebar(window)
    window.sidebar.sensor_remove_requested.connect(window._on_sensor_remove_requested)
    window.sidebar.sensor_mapping_changed.connect(window._on_sensor_mapping_changed)
    window.sidebar.channel_remove_requested.connect(window._on_channel_remove_requested)
    window.sidebar.channel_visibility_changed.connect(window._on_channel_visibility_changed)
    window.sidebar.channel_group_visibility_changed.connect(
        window._on_channel_group_visibility_changed
    )
    window.sidebar.tracking_visibility_changed.connect(window._on_tracking_visibility_changed)
    window.plot_pane.channel_close_requested.connect(window._on_plot_channel_close_requested)
    window.sidebar.video_badge_clicked.connect(window._show_video_properties)
    window.sidebar.sensor_badge_clicked.connect(window._show_sensor_properties)
    window.sidebar.sensor_report_requested.connect(window._show_import_report)


def connect_transport_and_panes(window: MainWindow) -> None:
    """Route transport, toolbar, camera-pane and plot gestures to the window."""
    syncing_ab = False

    def _from_transport(t_in: float | None, t_out: float | None) -> None:
        nonlocal syncing_ab
        window._on_ab_loop_changed(t_in, t_out)
        if syncing_ab:
            return
        syncing_ab = True
        try:
            window.plot_pane.set_measure_pins(t_in, t_out, emit_pins=False)
        finally:
            syncing_ab = False

    def _from_plot(t_a: float | None, t_b: float | None) -> None:
        nonlocal syncing_ab
        if syncing_ab:
            return
        syncing_ab = True
        try:
            window.transport.set_ab_points(t_a, t_b, emit=True)
        finally:
            syncing_ab = False

    window.transport.ab_loop_changed.connect(_from_transport)
    window.plot_pane.measure_pins_changed.connect(_from_plot)
    window.view_toolbar.flag_requested.connect(window._on_annotate_requested)
    window.transport.jump_requested.connect(window._on_jump_requested)

    # Camera selection, detachment sync, and the picture’s context menu.
    window.video_grid.pane_activated.connect(window._select_video)
    window.video_grid.pane_right_clicked.connect(window._on_pane_right_clicked)
    window.video_grid.detached_fullscreen_requested.connect(
        window.panel_detachment.toggle_detached_camera_fullscreen
    )
    window.video_grid.detached_visibility_changed.connect(
        window.panel_detachment.sync_detached_camera_visibility
    )
    window._left_tabs.popped_page_activated.connect(
        window.panel_detachment.activate_popped_inspector_page
    )

    # Plot annotate-at, visible readout sync, and timeline marker dragging
    window.stimulus_blinkers.observe(lambda: stimulus_blinker.sync_blinker_source(window))
    stimulus_blinker.sync_blinker_source(window)
    window.plot_pane.set_blinker_predicate(window.stimulus_blinkers.is_selected)
    window.plot_pane.blinker_toggle_requested.connect(
        lambda key: stimulus_blinker.toggle_channel_blinker(window, key)
    )
    window.plot_pane.annotate_at_requested.connect(window._on_annotate_at_requested)
    window.plot_pane.measure_cleared.connect(window.readout_panel.clear_delta)
    window.plot_pane.visible_sources_changed.connect(
        lambda readers: window.readout_panel.update_sources(readers, window._channel_units)
    )
    window.transport.marker_move_requested.connect(window.annotation_store.set_span)
    window.changes_panel.ethogram_bar.slot_activated.connect(
        lambda digit: ethogram_bar.trigger_ethogram_slot(window, digit)
    )
