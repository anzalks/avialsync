"""Changing a placed wheel from Props: its numbers, encoder, or removal.

Split from :mod:`avialsync.ui.controllers.wheel_controller`, which places and
verifies wheels. Every change here is one
:class:`~avialsync.core.commands.SetWheelCommand`, and a changed bar
count, unit or radius re-fits from the wheel's own clicks -- never new ones --
in the background, like placing one.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from PySide6.QtCore import QThread

from avialsync.core.commands import SetWheelCommand
from avialsync.core.errors import WheelFitError
from avialsync.core.wheel import WheelSpec
from avialsync.core.wheel_fit import LabelledFit
from avialsync.engine.wheel_fit_worker import WheelFitWorker
from avialsync.ui import prop_context, prop_motion
from avialsync.ui.controllers import wheel_display as display
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

__all__ = [
    "edit_bar_diameter",
    "edit_binding",
    "edit_encoder_offset",
    "edit_spec",
    "preview_bar_diameter",
    "remove",
    "spec_from",
]


def spec_from(name: str, bars: int, units: str, radius: float) -> WheelSpec:
    """The spec the tab's fields describe; a radius without units is "from the clicks"."""
    return WheelSpec(name, int(bars), radius if units and radius > 0 else None, units)


def edit_spec(window: MainWindow, name: str, bars: int, units: str, radius: float) -> None:
    """Re-fit *name* from its own clicks with a changed bar count, units or radius.

    The fit runs in the background. Edits faster than the fit
    are not queued: the latest spec asked for is the one applied.
    """
    wheel = window.wheels.get(name)
    if wheel is None:
        return
    spec = spec_from(name, bars, units, radius)
    if spec == wheel.spec:
        return
    # A proposal's clicks were interpreted against the old wheel geometry.
    window.wheel_state.motion_proposals.pop(name, None)
    cameras = prop_context.models(window, wheel)
    window.wheel_state.refits[name] = spec
    worker = WheelFitWorker(spec, wheel.clicks, cameras, wheel.flipped)

    def done(labelled: LabelledFit | None, problem: str = "") -> None:
        if window.wheel_state.refits.get(name) != spec:
            return
        del window.wheel_state.refits[name]
        current = window.wheels.get(name)
        if current is None:
            return
        if labelled is None:
            window.report_failure(
                WheelFitError(problem), doing=tr("Wheel {name} was not re-fitted").format(name=name)
            )
            display.refresh(window)
            return
        binding = current.binding
        if binding is not None and binding.checks:
            binding = prop_motion.settle_wheel_binding_on_live_timemap(
                window,
                labelled.fit.geometry,
                binding,
                cameras,
                wheel=current,
            )[0]
        changed = dataclasses.replace(current, spec=spec, fit=labelled.fit, binding=binding)
        window.document.execute(SetWheelCommand(name, current, changed), window._mutations)

    def wire(thread: QThread) -> None:
        worker.finished.connect(on_ui_thread(done, window))
        worker.error.connect(on_ui_thread(lambda message: done(None, message), window))
        worker.finished.connect(thread.quit)
        worker.error.connect(thread.quit)

    window._run_job(worker, label=tr("Re-fitting wheel {name}").format(name=name), configure=wire)


def edit_binding(window: MainWindow, name: str, sign: float, ratio: float) -> None:
    """A direction or ratio typed by hand: used as given, and no longer "measured"."""
    wheel = window.wheels.get(name)
    if wheel is None or wheel.binding is None:
        return
    binding = wheel.binding
    if (sign, ratio) == (binding.sign, binding.ratio):
        return
    motion_model = (
        None
        if binding.motion_model is None
        else dataclasses.replace(binding.motion_model, gain=ratio)
    )
    changed = dataclasses.replace(
        binding,
        sign=sign,
        ratio=ratio,
        measured=False,
        motion_model=motion_model,
    )
    window.wheel_state.motion_proposals.pop(name, None)
    window.document.execute(
        SetWheelCommand(name, wheel, dataclasses.replace(wheel, binding=changed)),
        window._mutations,
    )


def edit_encoder_offset(window: MainWindow, name: str, offset: float) -> None:
    """Move *name*'s encoder source against the video, exactly as its Sources row does.

    One authority for a source's timing: the offset typed here is the
    encoder's own, applied and undone through the same path, so the encoder's
    plots and the wheel it turns cannot disagree about the latency.
    """
    wheel = window.wheels.get(name)
    binding = wheel.binding if wheel is not None else None
    if binding is None or window.sidebar.sensor_widget(binding.source_id) is None:
        return
    current, drift = window.sidebar.sensor_mapping(binding.source_id)
    if offset == current:
        return
    window.sidebar.set_sensor_mapping(binding.source_id, offset, drift)
    window._on_sensor_mapping_changed(binding.source_id, offset, drift)


def preview_bar_diameter(window: MainWindow, name: str, diameter: float) -> None:
    """Draw *name*'s bars at *diameter* while its slider is dragged; record nothing."""
    window.wheel_state.diameter_preview[name] = diameter
    display.refresh(window)


def edit_bar_diameter(window: MainWindow, name: str, diameter: float) -> None:
    """Keep *diameter* for *name*'s bars (0 clears it), as one undo step.

    Held arrow keys arrive as a run of values; ``SetWheelCommand`` merges a run
    of diameter-only changes, so the run is one step.
    """
    window.wheel_state.diameter_preview.pop(name, None)
    wheel = window.wheels.get(name)
    value = diameter if diameter > 0 else None
    if wheel is None or wheel.bar_diameter == value:
        display.refresh(window)
        return
    changed = dataclasses.replace(wheel, bar_diameter=value)
    window.document.execute(SetWheelCommand(name, wheel, changed), window._mutations)


def remove(window: MainWindow, name: str) -> None:
    """Take *name* out of the session; its file is marked removed, never deleted."""
    wheel = window.wheels.get(name)
    if wheel is None:
        return
    before_sel = window.prop_tracking_selection.snapshot()
    after_sel = {k: v for k, v in before_sel.items() if k != name}
    changed_sel = before_sel != after_sel
    window.document.execute(
        SetWheelCommand(
            name,
            wheel,
            None,
            before_prop_selection=before_sel if changed_sel else None,
            after_prop_selection=after_sel if changed_sel else None,
        ),
        window._mutations,
    )
