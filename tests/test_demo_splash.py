"""Tests for the non-modal Demo Mode workspace guide popup."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QRectF, Qt
from PySide6.QtGui import QImage, QMouseEvent, QPixmap
from PySide6.QtWidgets import QAbstractButton, QApplication
from shiboken6 import isValid

from avialsync import demo
from avialsync.ui import demo_splash, theme
from avialsync.ui.about import project_urls
from avialsync.ui.accessibility import unnamed_widgets
from avialsync.ui.app_settings import app_settings
from avialsync.ui.demo_splash import (
    DemoModeBadge,
    DemoSplashDialog,
    documentation_url,
    show_demo_splash,
)
from avialsync.ui.demo_splash_layout import (
    DemoRegion,
    capture_demo_regions,
    demo_workspace_ready,
    plan_demo_canvas,
)
from avialsync.ui.design_tokens import ControlRole, role_of
from avialsync.ui.i18n import untranslated_calls
from avialsync.ui.main_window import MainWindow

_GEOMETRY_SETTINGS_KEYS = (
    "window/geometry",
    "window/dock_state",
    "inspector/page",
    "splitter/horizontal",
    "splitter/vertical",
    "splitter/content",
    "splitter/media",
    "splitter/right_media",
    "splitter/proportions_v2",
    "splitter/proportions_v3",
)


@pytest.fixture(autouse=True)
def _preserve_geometry_settings():
    settings = app_settings()
    saved = {k: settings.value(k) for k in _GEOMETRY_SETTINGS_KEYS if settings.contains(k)}
    yield
    for key in _GEOMETRY_SETTINGS_KEYS:
        if key in saved:
            settings.setValue(key, saved[key])
        else:
            settings.remove(key)


@pytest.fixture
def window(qapp: QApplication, qtbot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    win.resize(1280, 820)
    win.show()
    qtbot.waitExposed(win)
    qtbot.waitUntil(lambda: not win._job_manager.jobs(), timeout=5000)
    yield win
    if isValid(win):
        win.close()
        qapp.processEvents()


def _sample_regions() -> tuple[DemoRegion, ...]:
    return (
        DemoRegion("side_menu", "top", "Side Menu", "Rail.", (0.01, 0.01, 0.21, 0.95), 0.50),
        DemoRegion("video_pane", "top", "Video Panes", "Cameras.", (0.22, 0.01, 0.73, 0.29), 0.50),
        DemoRegion("pose_3d", "top", "3D Pose View", "3D view.", (0.74, 0.01, 0.99, 0.33), 0.50),
        DemoRegion("marks_tools", "left", "Marks", "Flag Frame.", (0.22, 0.30, 0.73, 0.34), 0.50),
        DemoRegion("plotting_area", "right", "Plots", "Traces.", (0.30, 0.35, 0.99, 0.75), 0.42),
        DemoRegion("scales", "left", "Scales", "Y-axis units.", (0.22, 0.35, 0.29, 0.75), 0.55),
        DemoRegion("span_modes", "right", "Time Span", "X span.", (0.22, 0.76, 0.99, 0.81), 0.50),
        DemoRegion("data_streams", "right", "Streams", "Gaps.", (0.22, 0.82, 0.99, 0.89), 0.50),
        DemoRegion("status_bar", "bottom", "Status", "Ready.", (0.01, 0.965, 0.82, 0.995), 0.22),
        DemoRegion("scrubber", "bottom", "Scrubber", "Timeline.", (0.22, 0.90, 0.99, 0.955), 0.52),
        DemoRegion("cache_tasks", "bottom", "Cache", "Jobs.", (0.83, 0.965, 0.99, 0.995), 0.62),
    )


def test_normal_window_launch_never_opens_demo_splash(window: MainWindow) -> None:
    """Only opening the demo may present the Demo Mode popup."""
    assert window.findChildren(DemoSplashDialog) == []


@pytest.mark.parametrize("canvas_size", [(1140.0, 740.0), (760.0, 500.0)])
def test_canvas_plan_keeps_cards_separate_and_arrows_anchored(
    canvas_size: tuple[float, float],
) -> None:
    """Cards never overlap the screenshot or each other, and arrows stay monotonic."""
    regions = _sample_regions()
    canvas = QRectF(0.0, 0.0, canvas_size[0], canvas_size[1])
    plan = plan_demo_canvas(canvas, 1280.0 / 820.0, regions, line_height=15.0)

    assert len(plan.callouts) == len(regions)
    assert canvas.contains(plan.image_rect)

    for idx, callout in enumerate(plan.callouts):
        assert canvas.contains(callout.card_rect.adjusted(1.0, 1.0, -1.0, -1.0))
        assert not callout.card_rect.intersects(plan.image_rect)
        for other in plan.callouts[idx + 1 :]:
            assert not callout.card_rect.intersects(other.card_rect)
        # Arrow start sits on card edge and arrow end sits on target box edge.
        assert callout.card_rect.adjusted(-1.0, -1.0, 1.0, 1.0).contains(callout.arrow_start)
        assert callout.box_rect.adjusted(-1.0, -1.0, 1.0, 1.0).contains(callout.arrow_end)

    for side in ("left", "right"):
        side_items = [c for c in plan.callouts if c.region.side == side]
        starts = [c.arrow_start.y() for c in side_items]
        ends = [c.arrow_end.y() for c in side_items]
        assert starts == sorted(starts)
        assert ends == sorted(ends)

    for side in ("top", "bottom"):
        side_items = [c for c in plan.callouts if c.region.side == side]
        starts = [c.arrow_start.x() for c in side_items]
        ends = [c.arrow_end.x() for c in side_items]
        assert starts == sorted(starts)
        assert ends == sorted(ends)


def test_demo_splash_dialog_shows_demo_mode_docs_link_roles_and_a11y(
    window: MainWindow, qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The popup declares Demo Mode, opens Read the Docs, and passes all UI gates."""
    pixmap = QPixmap(640, 400)
    pixmap.fill(Qt.GlobalColor.darkGray)
    dialog = DemoSplashDialog(pixmap, _sample_regions(), parent=window)
    qtbot.addWidget(dialog)
    dialog.resize(1040, 680)
    dialog.show()
    qtbot.waitExposed(dialog)

    assert dialog.isModal() is False
    assert dialog.findChildren(DemoModeBadge) == []
    assert "Welcome to Demo Mode" in dialog.title_label.text()
    assert "Demo Mode" in dialog.subtitle_label.text()

    # Accessibility and ControlRole invariants (AGENTS rules 15 & 17).
    assert unnamed_widgets(dialog) == []
    buttons = dialog.findChildren(QAbstractButton)
    assert all(btn.property("av_role") for btn in buttons)
    assert sum(role_of(btn) is ControlRole.PRIMARY for btn in buttons) == 1

    # Clicking the Read the Docs button opens the declared Documentation URL.
    opened_urls: list[str] = []
    monkeypatch.setattr(
        demo_splash.QDesktopServices,
        "openUrl",
        lambda url: opened_urls.append(url.toString()) or True,
    )
    dialog.docs_button.click()
    assert opened_urls == [documentation_url()]
    assert opened_urls[0] == project_urls()["Documentation"]
    assert "readthedocs" in opened_urls[0]

    # Hovering a callout card and pressing arrow keys spotlight regions cleanly.
    dialog.canvas.setFocus()
    plan = dialog.canvas.last_plan or dialog.canvas._compute_plan()
    first_center = plan.callouts[0].card_rect.center()
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        first_center,
        dialog.canvas.mapToGlobal(first_center.toPoint()),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(dialog.canvas, move)
    assert dialog.canvas.active_index == 0

    QApplication.sendEvent(dialog.canvas, QEvent(QEvent.Type.Leave))
    assert dialog.canvas.active_index is None

    dialog.activateWindow()
    dialog.canvas.setFocus()
    qtbot.waitUntil(dialog.canvas.hasFocus)
    qtbot.keyClick(dialog.canvas, Qt.Key.Key_Right)
    assert dialog.canvas.active_index == 0
    qtbot.keyClick(dialog.canvas, Qt.Key.Key_Right)
    assert dialog.canvas.active_index == 1
    qtbot.keyClick(dialog.canvas, Qt.Key.Key_Left)
    assert dialog.canvas.active_index == 0

    # Primary Explore button dismisses the non-modal guide.
    dialog.explore_button.click()
    assert not dialog.isVisible()


def test_demo_splash_repaints_across_dark_and_light_themes_without_qss(
    qapp: QApplication, window: MainWindow, qtbot
) -> None:
    """No stylesheet pins colours; switching Dark/Light updates the dialog and canvas."""
    pixmap = QPixmap(640, 400)
    pixmap.fill(Qt.GlobalColor.black)
    dialog = DemoSplashDialog(pixmap, _sample_regions(), parent=window)
    qtbot.addWidget(dialog)
    dialog.resize(960, 620)
    dialog.show()
    qtbot.waitExposed(dialog)

    for widget in (dialog, *dialog.findChildren(QAbstractButton), dialog.canvas):
        assert widget.styleSheet() == ""

    entry_palette = qapp.palette()
    entry_dark = qapp.property("avialsync_theme_dark")
    entry_native = qapp.property("avialsync_theme_native")
    try:
        theme._apply(qapp, theme.THEME_DARK, persist=False)
        qapp.processEvents()
        dark_img: QImage = dialog.grab().toImage()

        theme._apply(qapp, theme.THEME_LIGHT, persist=False)
        qapp.processEvents()
        light_img: QImage = dialog.grab().toImage()

        assert dark_img != light_img
    finally:
        qapp.setPalette(entry_palette)
        qapp.setProperty("avialsync_theme_dark", entry_dark)
        qapp.setProperty("avialsync_theme_native", entry_native)


def test_demo_splash_modules_have_zero_untranslated_literals() -> None:
    """Every user-facing string in the demo splash modules is wrapped with tr()."""
    for rel in (
        "src/avialsync/ui/demo_splash.py",
        "src/avialsync/ui/demo_splash_canvas.py",
        "src/avialsync/ui/demo_splash_layout.py",
        "src/avialsync/demo.py",
    ):
        assert untranslated_calls(Path(rel)) == [], f"Unwrapped text in {rel}"


def test_capture_demo_regions_frames_status_bar_and_cache_tasks_cleanly(
    window: MainWindow,
) -> None:
    """Live window capture frames Status Bar and Cache & Tasks without overlaps."""
    regions = capture_demo_regions(window)
    bottom_keys = [r.key for r in regions if r.side == "bottom"]
    assert bottom_keys == ["status_bar", "scrubber", "cache_tasks"]

    by_title = {r.key: r.title for r in regions}
    assert by_title["status_bar"] == "Status Bar"
    assert by_title["cache_tasks"] == "Cache & Tasks"

    by_key = {
        r.key: QRectF(
            r.norm_rect[0],
            r.norm_rect[1],
            r.norm_rect[2] - r.norm_rect[0],
            r.norm_rect[3] - r.norm_rect[1],
        )
        for r in regions
    }
    assert not by_key["status_bar"].intersects(by_key["cache_tasks"])
    assert not by_key["scrubber"].intersects(by_key["status_bar"])
    assert not by_key["scrubber"].intersects(by_key["cache_tasks"])
    assert not by_key["side_menu"].intersects(by_key["status_bar"])

    aspect = window.width() / max(1, window.height())
    for w, h in ((1140.0, 740.0), (760.0, 500.0)):
        canvas = QRectF(0.0, 0.0, w, h)
        plan = plan_demo_canvas(canvas, aspect, regions, line_height=15.0)
        bottom_items = [c for c in plan.callouts if c.region.side == "bottom"]
        assert len(bottom_items) == 3
        starts = [c.arrow_start.x() for c in bottom_items]
        ends = [c.arrow_end.x() for c in bottom_items]
        assert starts == sorted(starts)
        assert ends == sorted(ends)
        for idx, item in enumerate(plan.callouts):
            assert canvas.contains(item.card_rect.adjusted(1.0, 1.0, -1.0, -1.0))
            assert not item.card_rect.intersects(plan.image_rect)
            for other in plan.callouts[idx + 1 :]:
                assert not item.card_rect.intersects(other.card_rect)


def test_demo_workspace_ready_waits_for_async_3d_pose_preparation(window: MainWindow) -> None:
    """When 3D pose sources exist, readiness waits until 3D points are installed."""
    from types import SimpleNamespace

    window.video_grid.panes = [
        SimpleNamespace(_media_loaded=True, surface=SimpleNamespace(_buffer=True))
    ]
    window.plot_pane.channels = [object()]  # type: ignore[list-item]
    window.plot_pane._last_installed_generation = 1
    window._pose_3d_sources["pose.csv"] = [object()]
    try:
        assert window.tracking_3d_pane.canvas.point_count == 0
        assert demo_workspace_ready(window, 1, 1) is False
        window._pose_3d_sources.clear()
        assert demo_workspace_ready(window, 1, 1) is True
    finally:
        window._pose_3d_sources.clear()
        window.video_grid.panes = []
        window.plot_pane.channels = []


def test_reset_session_and_shutdown_close_open_demo_splash(window: MainWindow, qtbot) -> None:
    """Resetting the session or shutting down DemoLaunch dismisses any open splash."""
    launcher = demo.DemoLaunch(window, show_splash=True)
    launcher._present_splash()
    assert launcher._splash_dialog is not None
    assert launcher._splash_dialog.isVisible()

    window._act_reset_session.trigger()
    assert launcher._splash_dialog is None

    launcher._present_splash()
    assert launcher._splash_dialog is not None
    launcher.shutdown()
    assert launcher._splash_dialog is None


def test_demo_launch_maps_all_live_regions_and_smoke_suppresses_splash(
    window: MainWindow, qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Launching the demo populates the workspace, maps all 9 regions, and honours smoke mode."""
    monkeypatch.setattr(demo, "demo_data_dir", lambda: tmp_path)
    monkeypatch.setattr(demo, "DEMO_VIDEO_SECONDS", 0.3)

    # Smoke mode suppresses the splash popup so automated bundle checks exit immediately.
    smoke_launch = demo.DemoLaunch(window, show_splash=False)
    smoke_launch.start()
    qtbot.waitUntil(
        lambda: demo.demo_workspace_ready(window, demo.DEMO_VIDEO_COUNT, demo.DEMO_CHANNEL_COUNT),
        timeout=60_000,
    )
    smoke_launch._thread.wait(5_000)
    qtbot.waitUntil(lambda: not window._job_manager.jobs(), timeout=10_000)
    assert window.findChildren(DemoSplashDialog) == []

    # Regions captured from the live populated demo cover every major surface cleanly.
    regions = capture_demo_regions(window)
    keys = {r.key for r in regions}
    assert keys == {
        "side_menu",
        "video_pane",
        "pose_3d",
        "marks_tools",
        "plotting_area",
        "scales",
        "span_modes",
        "data_streams",
        "status_bar",
        "scrubber",
        "cache_tasks",
    }
    by_key = {
        r.key: QRectF(
            r.norm_rect[0],
            r.norm_rect[1],
            r.norm_rect[2] - r.norm_rect[0],
            r.norm_rect[3] - r.norm_rect[1],
        )
        for r in regions
    }
    assert not by_key["scales"].intersects(by_key["plotting_area"])
    assert not by_key["video_pane"].intersects(by_key["marks_tools"])
    assert not by_key["span_modes"].intersects(by_key["data_streams"])
    assert not by_key["data_streams"].intersects(by_key["scrubber"])
    assert not by_key["status_bar"].intersects(by_key["cache_tasks"])
    assert not by_key["scrubber"].intersects(by_key["status_bar"])
    assert not by_key["scrubber"].intersects(by_key["cache_tasks"])
    assert not by_key["side_menu"].intersects(by_key["status_bar"])

    shown = show_demo_splash(window)
    assert shown is not None and shown.isVisible()
    shown.close()
    smoke_launch.shutdown()


def test_empty_state_demo_button_presents_splash_automatically(
    window: MainWindow, qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clicking 'Try the demo session' on the empty state opens the Demo Mode guide."""
    monkeypatch.setattr(demo, "demo_data_dir", lambda: tmp_path)
    monkeypatch.setattr(demo, "DEMO_VIDEO_SECONDS", 0.3)

    assert window.empty_state.isVisible()
    assert window.findChildren(DemoSplashDialog) == []

    window.empty_state.demo_requested.emit()
    qtbot.waitUntil(
        lambda: any(dlg.isVisible() for dlg in window.findChildren(DemoSplashDialog)),
        timeout=60_000,
    )
    qtbot.waitUntil(lambda: not window._job_manager.jobs(), timeout=10_000)
    dialogs = window.findChildren(DemoSplashDialog)
    assert len(dialogs) == 1
    assert len(dialogs[0].canvas.regions) == 11
    dialogs[0].close()
