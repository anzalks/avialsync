"""Host active VideoAnalyzerPlugin runs, auto-imports, dynamic overlays, and Rule 8 review."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from PySide6.QtCore import QThread

from avialsync.core.analyzer_api import (
    AnalyzerContext,
    AnalyzerResult,
    CameraAnalyzerInput,
    GeneratedTrackArtifact,
    PluginFrameOverlay,
    PropMotionProposal,
    VideoAnalyzerPlugin,
)
from avialsync.core.calibration import Calibration
from avialsync.core.commands import SetPhysicalPropCommand, SetWheelCommand
from avialsync.core.physical_props import BallBinding, BallProp, BeltProp, UnitQuaternion
from avialsync.core.timeline import TimeMap
from avialsync.core.triggers import TriggerKind, extract_pulses
from avialsync.core.wheel import EncoderBinding, Wheel
from avialsync.core.wheel_check import settle_sign
from avialsync.engine.analyzer_worker import VideoAnalyzerWorker
from avialsync.ui import prop_context
from avialsync.ui.analyzer_dialog import PropProposalReviewDialog, VideoAnalyzerDialog
from avialsync.ui.controllers import import_controller, rig_paths, wheel_display
from avialsync.ui.i18n import tr
from avialsync.ui.job_manager import on_ui_thread
from avialsync.ui.menus.view import rebuild_overlays_menu
from avialsync.ui.optical_prop_staging import (
    ball_quaternion_columns,
    cleanup_all_staged_optical_csvs,
    discard_staged_optical_csv,
    publish_accepted_optical_csv,
    updated_belt_for_proposal,
)
from avialsync.ui.overlay_registry import register_plugin_layers

if TYPE_CHECKING:
    from avialsync.ui.main_window import MainWindow

logger = logging.getLogger(__name__)

__all__ = ["AnalyzerHost"]


class AnalyzerHost:
    """Manage background VideoAnalyzerPlugin jobs, dynamic overlays, and proposal review."""

    def __init__(self, window: MainWindow) -> None:
        self.window = window
        self._overlays: dict[str, dict[str, dict[int, PluginFrameOverlay]]] = {}
        self.dialog: VideoAnalyzerDialog | None = None
        self.proposal_dialog: PropProposalReviewDialog | None = None
        window.video_grid.set_plugin_overlay_source(self.overlays_for_pane)
        window.video_grid.pane_attached.connect(self._on_sources_changed)
        window.video_grid.pane_detached.connect(self._on_sources_changed)

    def _on_sources_changed(self, _path: str = "") -> None:
        if self.dialog is not None and self.dialog.isVisible():
            self.dialog.refresh()

    def open_dialog(self) -> VideoAnalyzerDialog:
        """Open or raise the non-modal Run Video Tracker / Analyzer dialog."""
        if self.dialog is None:
            self.dialog = VideoAnalyzerDialog(self, self.window)
        self.dialog.refresh()
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
        return self.dialog

    def overlays_for_pane(self, video_path: str, t_master: float) -> list[PluginFrameOverlay]:
        """Return visible plugin overlays for *video_path* at its presented frame index."""
        if not self._overlays:
            return []
        paths = self.window.video_grid.pane_paths()
        if video_path not in paths:
            return []
        idx = paths.index(video_path)
        if idx >= len(self.window.video_grid.panes):
            return []
        frame_index = int(self.window.video_grid.panes[idx].frame_record_at(t_master)[0])
        cam_short = rig_paths.camera_name(video_path)
        visible_items: list[PluginFrameOverlay] = []
        for overlay_id, by_camera in self._overlays.items():
            if not self.window.overlay_state.is_visible(overlay_id, video_path):
                continue
            frames = by_camera.get(video_path) or by_camera.get(cam_short)
            if frames is not None and frame_index in frames:
                visible_items.append(frames[frame_index])
        return visible_items

    def build_context(
        self,
        cameras: Sequence[str],
        *,
        use_ab_range: bool = False,
        settings: dict[str, object] | None = None,
    ) -> AnalyzerContext:
        """Snapshot headless :class:`AnalyzerContext` from the open cameras and props."""
        cal_state = self.window._calibration_state
        cam_inputs: list[CameraAnalyzerInput] = []
        for cam_path in cameras:
            media = Path(self.window.video_grid.media_path_for(cam_path))
            raw_times = self.window._video_frame_times.get(cam_path)
            ft = (
                np.asarray(raw_times, dtype=np.float64)
                if raw_times is not None
                else np.empty(0, dtype=np.float64)
            )
            tmap = self.window.video_grid.time_map_for(cam_path) or TimeMap()
            cam_inputs.append(
                CameraAnalyzerInput(
                    camera_id=cam_path,
                    label=rig_paths.camera_name(cam_path),
                    media_path=media,
                    frame_times=ft,
                    time_map=tmap,
                    rois=self.window.roi_store.for_camera(cam_path),
                    camera_model=cal_state.cameras.get(cam_path) if cal_state else None,
                )
            )
        calibration = (
            Calibration(cameras=tuple(cal_state.cameras.values()))
            if cal_state is not None and cal_state.cameras
            else None
        )
        ab = self.window.transport.ab_range() if use_ab_range else None
        out_dir = Path(cameras[0]).parent if cameras else None
        return AnalyzerContext(
            cameras=tuple(cam_inputs),
            calibration=calibration,
            props=tuple(self.window.props_app.store),
            ab_range=ab,
            output_dir=out_dir,
            settings=dict(settings or {}),
        )

    def start_analysis(
        self,
        plugin_cls: type[VideoAnalyzerPlugin],
        *,
        cameras: Sequence[str],
        use_ab_range: bool = False,
        settings: dict[str, object] | None = None,
    ) -> QThread | None:
        """Launch *plugin_cls* on a registered background worker via ``_run_job``."""
        if not cameras:
            return None
        clean_settings = dict(settings or {})
        plugin_cls.configure(clean_settings)
        context = self.build_context(cameras, use_ab_range=use_ab_range, settings=clean_settings)
        worker = VideoAnalyzerWorker(plugin_cls, context)
        plugin_name = tr(plugin_cls.display_name())
        self.window.activity_bar.begin(tr("Running {name}").format(name=plugin_name))
        self.window._active_cancel = worker.cancel
        generation = self.window.session_runtime.generation
        return self.window._run_job(
            worker,
            label=tr("Running {name}").format(name=plugin_name),
            configure=lambda thread: self._wire_analysis_worker(
                thread, worker, plugin_cls, plugin_name, generation
            ),
        )

    def _wire_analysis_worker(
        self,
        thread: QThread,
        worker: VideoAnalyzerWorker,
        plugin_cls: type[VideoAnalyzerPlugin],
        plugin_name: str,
        generation: int,
    ) -> None:
        def on_progress(pct: int, msg: str) -> None:
            self.window.activity_bar.set_progress(pct)
            if msg and self.dialog is not None:
                self.dialog.status_label.setText(msg)

        def on_finished(result: object) -> None:
            self.window.activity_bar.end()
            self.window._active_cancel = None
            if generation == self.window.session_runtime.generation and isinstance(
                result, AnalyzerResult
            ):
                self.handle_result(plugin_cls, result)

        def on_error(exc: object) -> None:
            self.window.activity_bar.end()
            self.window._active_cancel = None
            if generation == self.window.session_runtime.generation:
                err = exc if isinstance(exc, BaseException) else RuntimeError(str(exc))
                self.window.report_failure(err, doing=tr("Running {name}").format(name=plugin_name))

        def on_cancelled() -> None:
            self.window.activity_bar.end()
            self.window._active_cancel = None
            self.window.transport.set_status(
                tr("Cancelled {name}.").format(name=plugin_name), "info"
            )

        worker.progress.connect(on_ui_thread(on_progress, self.window))
        worker.finished.connect(on_ui_thread(on_finished, self.window))
        worker.error.connect(on_ui_thread(on_error, self.window))
        worker.cancelled.connect(on_ui_thread(on_cancelled, self.window))
        worker.finished.connect(thread.quit)
        worker.error.connect(thread.quit)
        worker.cancelled.connect(thread.quit)

    def handle_result(self, plugin_cls: type[VideoAnalyzerPlugin], result: AnalyzerResult) -> None:
        """Mount overlays, auto-import generated CSVs, and offer Rule 8 proposals."""
        specs = plugin_cls.overlay_layers()
        if specs:
            register_plugin_layers(specs)
            self.window.overlay_state.sync_registered_layers()
            rebuild_overlays_menu(self.window)
        for oid, by_cam in result.overlays.items():
            target = self._overlays.setdefault(oid, {})
            for cam_id, by_frame in by_cam.items():
                target.setdefault(cam_id, {}).update(by_frame)
        self.window._apply_overlay_state()
        self.window.video_grid.refresh_point_edits()

        for artifact in result.artifacts:
            self._import_artifact(artifact)

        summary = result.summary or tr("{name} finished.").format(
            name=tr(plugin_cls.display_name())
        )
        if result.warnings:
            self.window.notifications.show_warning(summary, details="\n".join(result.warnings))
        else:
            self.window.notifications.show_success(summary)
        if self.dialog is not None:
            self.dialog.status_label.setText(summary)

        if result.prop_proposals:
            self.review_prop_proposals(result.prop_proposals)

    def _resolve_camera_path(self, camera_id: str | None) -> str:
        paths = self.window.video_grid.pane_paths()
        if not camera_id:
            return paths[0] if paths else ""
        if camera_id in paths:
            return camera_id
        for p in paths:
            if rig_paths.camera_name(p) == camera_id or Path(p).name == camera_id:
                return p
        return camera_id

    def _import_artifact(self, artifact: GeneratedTrackArtifact) -> None:
        path = Path(artifact.path)
        if not path.is_file():
            return
        role = artifact.role
        if role == "overlay2d":
            target_cam = self._resolve_camera_path(artifact.camera_id)
            config: dict[str, Any] = {
                "auto_resolved": True,
                "role": "overlay2d",
                "overlay_video": target_cam,
                "overlay_label": artifact.label or path.stem,
            }
            import_controller.start_data_import(self.window, path, pre_config=config)
        elif role == "pose3d":
            import_controller.start_data_import(
                self.window, path, pre_config={"auto_resolved": True, "role": "pose3d"}
            )
        else:
            import_controller.start_data_import(
                self.window, path, pre_config={"auto_resolved": True}
            )
            if artifact.trigger_channels:
                self.register_csv_triggers(path, dict(artifact.trigger_channels))

    def register_csv_triggers(self, csv_path: Path, trigger_channels: dict[str, str]) -> None:
        """Extract synthetic TTL pulse trains from an optical/event CSV for Align."""
        try:
            import polars as pl

            df = pl.read_csv(csv_path)
        except Exception:  # noqa: BLE001
            return
        time_col = "time_s" if "time_s" in df.columns else ("time" if "time" in df.columns else "")
        if not time_col:
            return
        times = df[time_col].to_numpy().astype(np.float64)
        trains = []
        train_cfg: list[dict[str, Any]] = []
        for col, kind_name in trigger_channels.items():
            if col not in df.columns:
                continue
            vals = df[col].to_numpy().astype(np.float64)
            kind = (
                TriggerKind.SYNC_TRAIN if kind_name == "sync_train" else TriggerKind.SPARSE_EVENTS
            )
            train = extract_pulses([(times, vals)], source_id=f"{csv_path}:{col}", kind=kind)
            if train.count > 0:
                trains.append(train)
                train_cfg.append(
                    {
                        "id": col,
                        "column": col,
                        "kind": kind.value,
                        "mode": "level",
                        "threshold": 0.5,
                    }
                )
        if trains:
            key = str(csv_path)
            self.window._trigger_trains[key] = trains
            self.window._trigger_configs[key] = {
                "time_column": time_col,
                "time_unit": "s",
                "trains": train_cfg,
            }
            self.window._refresh_action_availability()

    def review_prop_proposals(
        self, proposals: Sequence[PropMotionProposal]
    ) -> PropProposalReviewDialog:
        """Show a non-modal Rule 8 review window for proposed prop motion evidence."""
        if self.proposal_dialog is not None:
            self.proposal_dialog.close()
        queued = tuple(proposals)
        applied_paths: set[Path] = set()

        def _on_accept(chosen: tuple[PropMotionProposal, ...]) -> None:
            for item in chosen:
                if item.derived_csv_path is not None:
                    applied_paths.add(Path(item.derived_csv_path).resolve())
            self.apply_prop_proposals(chosen)

        def _cleanup_unaccepted() -> None:
            for item in queued:
                if (
                    item.derived_csv_path is not None
                    and Path(item.derived_csv_path).resolve() not in applied_paths
                ):
                    discard_staged_optical_csv(item.derived_csv_path)

        dlg = PropProposalReviewDialog(queued, _on_accept, self.window)
        dlg.finished.connect(lambda _code: _cleanup_unaccepted())
        self.proposal_dialog = dlg
        dlg.show()
        dlg.raise_()
        return dlg

    def apply_prop_proposals(self, proposals: Sequence[PropMotionProposal]) -> None:
        """Commit user-accepted prop motion proposals through the command bus."""
        for proposal in proposals:
            self._apply_one_proposal(proposal)

    def _apply_one_proposal(self, proposal: PropMotionProposal) -> None:
        prop = self.window.props_app.store.get(proposal.prop_name)
        published_csv = publish_accepted_optical_csv(proposal.derived_csv_path)
        resolved_proposal = (
            dataclasses.replace(proposal, derived_csv_path=published_csv)
            if published_csv != proposal.derived_csv_path
            else proposal
        )
        if published_csv is not None and published_csv.is_file():
            import_controller.start_data_import(
                self.window,
                published_csv,
                pre_config={"auto_resolved": True},
            )
        if isinstance(prop, Wheel):
            self._apply_wheel_proposal(prop, resolved_proposal)
        elif isinstance(prop, BeltProp):
            self._apply_belt_proposal(prop, resolved_proposal)
        elif isinstance(prop, BallProp):
            self._apply_ball_proposal(prop, resolved_proposal)

    def _apply_belt_proposal(self, prop: BeltProp, proposal: PropMotionProposal) -> None:
        frames = tuple(proposal.belt_visual_frames)
        csv_sid = str(proposal.derived_csv_path) if proposal.derived_csv_path else ""
        if not frames and not csv_sid:
            return
        ref_f = int(frames[0].frame) if frames else 0
        ctx = prop_context.with_reference_frame(self.window, prop, ref_f)
        after_belt = updated_belt_for_proposal(prop, frames, csv_sid, ctx)
        self.window.document.execute(
            SetPhysicalPropCommand(prop.name, prop, after_belt, tr("Apply optical belt track")),
            self.window._mutations,
        )

    def _apply_wheel_proposal(self, wheel: Wheel, proposal: PropMotionProposal) -> None:
        csv_sid = str(proposal.derived_csv_path) if proposal.derived_csv_path else ""
        if csv_sid:
            base_binding = EncoderBinding(
                source_id=csv_sid,
                channel="turn_deg",
                reference_angle=0.0,
            )
        else:
            base_binding = wheel.binding or EncoderBinding(
                source_id="optical_wheel",
                channel="turn_deg",
                reference_angle=0.0,
            )
        obs_by_frame = {o.evidence_index: o for o in base_binding.rotation_observations}
        for obs in proposal.wheel_observations:
            obs_by_frame[obs.evidence_index] = obs
        chk_by_key = {(c.frame, c.camera): c for c in base_binding.checks}
        for chk in proposal.wheel_checks:
            chk_by_key[(chk.frame, chk.camera)] = chk
        merged = dataclasses.replace(
            base_binding,
            checks=tuple(chk_by_key.values()),
            rotation_observations=tuple(obs_by_frame.values()),
        )
        if merged.checks:
            cams = prop_context.models(self.window, wheel) or wheel_display.camera_models(
                self.window
            )
            merged, _ = settle_sign(wheel.geometry, merged, cams, merged.checks)
        after_wheel = dataclasses.replace(wheel, binding=merged)
        self.window.document.execute(
            SetWheelCommand(wheel.name, wheel, after_wheel, tr("Apply optical wheel proposal")),
            self.window._mutations,
        )

    def _apply_ball_proposal(self, ball: BallProp, proposal: PropMotionProposal) -> None:
        if proposal.ball_visual_frames:
            frames = tuple(proposal.ball_visual_frames)
            ref_f = frames[0].frame
            after_ball = dataclasses.replace(
                ball,
                binding=None,
                visual_reference_frame=ref_f,
                visual_frames=frames,
            )
        elif proposal.derived_csv_path is not None:
            csv_path = Path(proposal.derived_csv_path)
            marks = ball.surface_marks or ((1.0, 0.0, 0.0),)
            binding = BallBinding(
                str(csv_path),
                ball_quaternion_columns(csv_path),
                0,
                UnitQuaternion.identity(),
            )
            after_ball = dataclasses.replace(
                ball,
                surface_marks=marks,
                binding=binding,
                visual_reference_frame=None,
                visual_frames=(),
            )
        else:
            return
        self.window.document.execute(
            SetPhysicalPropCommand(ball.name, ball, after_ball, tr("Apply optical ball proposal")),
            self.window._mutations,
        )

    def reset(self) -> None:
        """Clear dynamic plugin frame overlays and close open analyzer dialogs."""
        self._overlays.clear()
        if self.dialog is not None:
            self.dialog.hide()
        if self.proposal_dialog is not None:
            self.proposal_dialog.close()
            self.proposal_dialog = None
        cleanup_all_staged_optical_csvs()
        self.window.video_grid.refresh_point_edits()
