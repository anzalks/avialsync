"""Build the Help menu from live actions."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QMenu, QMenuBar

from avialsync.ui.i18n import tr

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

Register = Callable[[QAction, str], QAction]


#: The user-guide page Help → First Session Tutorial opens; a file in ``docs/``.
FIRST_SESSION_PAGE = "tutorials/first-session.html"


def build_help_menu(window: MainWindow, menu: QMenuBar, _reg: Register) -> QMenu:
    """Create this menu and connect its actions to the window."""
    # ── Help ──────────────────────────────────────────────────────
    help_menu = QMenu(tr("Help"), menu)
    help_menu.setToolTipsVisible(True)
    menu.addMenu(help_menu)
    window.__dict__.setdefault("_menus", []).append(help_menu)

    window._act_review_workflow = help_menu.addAction(tr("Review Workflow…"))
    window._act_review_workflow.setProperty("av_id", "view_review_workflow")
    window._act_review_workflow.setToolTip(
        tr("Open a task guide for checking timing, alignment, and observations")
    )
    window._act_review_workflow.triggered.connect(window._help_controller.show_review_workflow)
    _reg(window._act_review_workflow, "Help")

    # Shortcuts dialog: F1 primary (HelpContents); "?" alias added in _setup_shortcuts
    # Commands — searchable by name. The menus are deep enough now that
    # finding a command is the problem, not typing it.
    act = help_menu.addAction(tr("Commands…"))
    act.setProperty("av_id", "view_commands")
    act.setShortcut(QKeySequence("Ctrl+Shift+P"))
    act.setToolTip(tr("Search every command by name"))
    act.triggered.connect(window._show_command_palette)
    _reg(act, "Help")

    window._act_shortcuts = help_menu.addAction(tr("Keyboard Shortcuts…"))
    window._act_shortcuts.setProperty("av_id", "view_keyboard_shortcuts")
    window._act_shortcuts.setShortcut(QKeySequence(QKeySequence.StandardKey.HelpContents))
    window._act_shortcuts.setToolTip(tr("View or customize keyboard shortcuts (F1 or ?)"))
    window._act_shortcuts.triggered.connect(window._show_shortcuts)
    _reg(window._act_shortcuts, "Help")

    _add_first_session_tutorial(window, help_menu, _reg)
    _add_reference_and_about_actions(window, help_menu, _reg)
    return help_menu


def _add_reference_and_about_actions(window: MainWindow, help_menu: QMenu, _reg: Register) -> None:
    """Add documentation, issue reporting, citation, diagnostics, and About commands."""
    act = help_menu.addAction(tr("Documentation"))
    act.setToolTip(tr("Open the AvialSync user guide and reference documentation"))
    act.triggered.connect(
        lambda _checked=False: window._help_controller.open_project_url("Documentation")
    )
    _reg(act, "Help")
    act = help_menu.addAction(tr("Report a Problem…"))
    act.setToolTip(tr("Prepare a diagnostic summary and open the issue tracker"))
    act.triggered.connect(window._help_controller.report_a_problem)
    _reg(act, "Help")
    act = help_menu.addAction(tr("Check for Updates"))
    act.setToolTip(tr("The installers are not code-signed and do not update themselves"))
    act.triggered.connect(
        lambda _checked=False: window._help_controller.open_project_url("Changelog")
    )
    _reg(act, "Help")
    help_menu.addSeparator()

    act = help_menu.addAction(tr("Cite AvialSync…"))
    act.setToolTip(tr("Show BibTeX and plain-text citation details for publications"))
    act.triggered.connect(window._help_controller.show_citation)
    _reg(act, "Help")

    act = help_menu.addAction(tr("Diagnostics…"))
    act.setToolTip(tr("Inspect runtime environment, loaded plugins, FFmpeg, and cache status"))
    act.triggered.connect(window._help_controller.show_diagnostics)
    _reg(act, "Help")

    # About — macOS AboutRole moves this to the app menu
    act = help_menu.addAction(tr("About AvialSync"))
    act.setMenuRole(QAction.MenuRole.AboutRole)
    act.setToolTip(tr("Show AvialSync version, license (AGPL-3.0-or-later), and authors"))
    act.triggered.connect(window._help_controller.show_about)
    _reg(act, "Help")


def _add_first_session_tutorial(window: MainWindow, help_menu: QMenu, _reg: Register) -> None:
    """The tutorial the docs already carry, one click from the app."""
    window._act_first_session = help_menu.addAction(tr("First Session Tutorial"))
    window._act_first_session.setProperty("av_id", "view_first_session_tutorial")
    window._act_first_session.setToolTip(
        tr("Open the step-by-step tutorial for a first recording session")
    )
    window._act_first_session.triggered.connect(
        lambda _checked=False: window._help_controller.open_docs_page(FIRST_SESSION_PAGE)
    )
    _reg(window._act_first_session, "Help")
