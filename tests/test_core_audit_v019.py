"""Comprehensive unit and branch tests for v0.1.19 Wave 1 core and trigger CSV updates."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np
import pytest

from avialsync.core import annotation_io, artifact_io, commands, ux_commands
from avialsync.core.document import Document, MarkerRecord, MutationTarget
from avialsync.core.errors import ExportError, FileUnreadableError, SyncEvidenceError
from avialsync.core.session import (
    SESSION_SCHEMA_VERSION,
    MarkerEntry,
    SessionState,
    TriggerEntry,
    VideoEntry,
)
from avialsync.core.session_io import (
    _normalize_trigger_config,
    parse_ethogram_slots,
    parse_marker_entries,
    parse_nonnegative_int,
    parse_physical_pose_mappings,
    parse_session_bool,
    parse_session_str,
    parse_trigger_entries,
)
from avialsync.core.triggers import (
    TrainSpec,
    TriggerKind,
    extract_pulses,
    locate_drops,
    reconcile_with_frames,
)
from avialsync.loaders import trigger_csv
from avialsync.loaders.trigger_csv import (
    _UNIT_SCALE,
    LEVEL,
    TIMESTAMPS,
    TriggerCSVSource,
    _infer_time_unit,
    _is_time_column,
    _rate_from_times,
    describe_config,
    preview_trigger_counts,
)
from tests.test_document import FakeTarget


def test_marker_columns_and_bout_csv_export(tmp_path: Path) -> None:
    expected = (
        "label",
        "comment",
        "t_master",
        "video_path",
        "frame_index",
        "media_timestamp",
        "t_end",
        "duration_s",
    )
    assert annotation_io.MARKER_COLUMNS == expected
    assert annotation_io.MARKER_COLUMNS[:6] == expected[:6]

    src = tmp_path / "cam0.mp4"
    src.write_bytes(b"fake")
    out = tmp_path / "annotations.csv"
    rows = [
        ["groom", "clean bout", 1.25, str(src), 37, 1.25, 3.75, 2.5],
        ["cue", "", 5.0, "", "", "", "", ""],
    ]
    annotation_io.write_marker_rows(out, rows, sources=(src,), session=tmp_path / "s.avv")
    with out.open(encoding="utf-8", newline="") as handle:
        parsed = list(csv.reader(handle))
    assert parsed[0] == list(expected)
    assert parsed[1] == ["groom", "clean bout", "1.25", str(src), "37", "1.25", "3.75", "2.5"]
    assert parsed[2] == ["cue", "", "5.0", "", "", "", "", ""]
    with pytest.raises(ExportError, match="loaded source"):
        annotation_io.write_marker_rows(src, rows, sources=(src,))


def test_marker_entry_comment_roundtrips_and_defaults(tmp_path: Path) -> None:
    assert MarkerEntry(t_start=1.0).comment == ""
    state = SessionState(
        markers=[
            MarkerEntry(t_start=1.0, t_end=3.5, label="Freeze", comment="verified"),
            MarkerEntry(t_start=4.0, label="Poke"),
        ]
    )
    encoded = state.to_dict()
    assert encoded["markers"][0]["comment"] == "verified"
    assert encoded["markers"][1]["comment"] == ""

    session_file = tmp_path / "markers.avv"
    state.save(session_file)
    reloaded = SessionState.load(session_file)
    assert reloaded.markers[0].comment == "verified"
    assert reloaded.markers[0].t_end == pytest.approx(3.5)
    assert reloaded.markers[1].comment == ""

    legacy = parse_marker_entries(
        {"markers": [{"t_start": 0.5}, {"t_start": 1.5, "t_end": 2.0, "comment": None}]},
        MarkerEntry,
    )
    assert (legacy[0].comment, legacy[1].comment) == ("", "")


def test_session_state_v15_new_fields_roundtrip(tmp_path: Path) -> None:
    assert SESSION_SCHEMA_VERSION == 15
    empty = SessionState()
    assert (empty.physical_pose_mappings, empty.ethogram_slots) == ({}, [])
    assert (empty.grid_view, empty.plot_row_height) == (False, 0)
    assert (empty.bone_mode, empty.bone_thickness) == ("", 0)

    populated = SessionState(
        videos=[VideoEntry(path="/rig/cam0.mp4")],
        triggers=[
            TriggerEntry(
                path="/rig/daq.csv",
                config={"time_column": "t", "trains": [{"id": "c0", "active_low": True}]},
                offset=0.25,
                drift_ms_per_hour=1.5,
                active_low=True,
            )
        ],
        physical_pose_mappings={"/rig/pose.csv": {"authority": "roi", "units": "mm"}},
        ethogram_slots=[{"slot": 1, "label": "Freeze", "kind": "range"}],
        grid_view=True,
        plot_row_height=72,
        bone_mode="detected",
        bone_thickness=3,
    )
    avv_path = tmp_path / "v15_extended.avv"
    populated.save(avv_path)
    loaded = SessionState.load(avv_path)
    assert loaded.physical_pose_mappings == populated.physical_pose_mappings
    assert loaded.ethogram_slots == populated.ethogram_slots
    assert (loaded.grid_view, loaded.plot_row_height) == (True, 72)
    assert (loaded.bone_mode, loaded.bone_thickness) == ("detected", 3)
    assert loaded.triggers[0].active_low is True
    assert loaded.triggers[0].config["trains"][0]["active_low"] is True


def test_session_from_dict_missing_and_malformed_top_level_fields() -> None:
    minimal = SessionState.from_dict({"version": 15})
    assert (minimal.physical_pose_mappings, minimal.ethogram_slots) == ({}, [])
    assert (minimal.grid_view, minimal.plot_row_height) == (False, 0)
    assert (minimal.bone_mode, minimal.bone_thickness) == ("", 0)

    malformed = SessionState.from_dict(
        {
            "version": 15,
            "physical_pose_mappings": ["not_a_dict"],
            "ethogram_slots": "not_a_list",
            "grid_view": "false",
            "plot_row_height": True,
            "bone_mode": 999,
            "bone_thickness": -12,
        }
    )
    assert (malformed.physical_pose_mappings, malformed.ethogram_slots) == ({}, [])
    assert (malformed.grid_view, malformed.plot_row_height) == (False, 0)
    assert (malformed.bone_mode, malformed.bone_thickness) == ("", 0)


def test_session_io_primitive_and_collection_parsers_all_branches() -> None:
    assert parse_physical_pose_mappings(None) == {}
    assert parse_physical_pose_mappings({}) == {}
    assert parse_physical_pose_mappings(
        {"": {"a": 1}, "bad": "not_dict", "ok.csv": {"units": "cm"}}
    ) == {"ok.csv": {"units": "cm"}}

    assert (parse_ethogram_slots(None), parse_ethogram_slots([])) == ([], [])
    assert parse_ethogram_slots(({"slot": 1}, "skip", 42)) == [{"slot": 1}]
    assert (parse_session_bool(True), parse_session_bool(False)) == (True, False)
    assert (parse_session_bool(1, True), parse_session_bool("true", False)) == (True, False)
    assert (parse_nonnegative_int(0), parse_nonnegative_int(64.9)) == (0, 64)
    for bad in (True, "64", -1, float("nan"), float("inf")):
        assert parse_nonnegative_int(bad, default=5) == 5
    assert (parse_session_str("declared"), parse_session_str("")) == ("declared", "")
    assert (parse_session_str(None, default="auto"), parse_session_str(123)) == ("auto", "")
    assert _normalize_trigger_config("not_a_dict") == {}
    assert _normalize_trigger_config({"strobe_col": "ttl"}) == {"strobe_col": "ttl"}
    raw_trains = [{"id": "a", "active_low": True}, {"id": "b", "active_low": "x"}, {"id": "c"}, 7]
    assert _normalize_trigger_config({"trains": raw_trains})["trains"] == [
        {"id": "a", "active_low": True},
        {"id": "b", "active_low": False},
        {"id": "c"},
    ]
    entries = parse_trigger_entries(
        {"triggers": [{"path": "/a.csv", "config": "bad", "active_low": "x"}, {"path": "/b.csv"}]},
        TriggerEntry,
    )
    assert (entries[0].active_low, entries[0].config, entries[1].active_low) == (False, {}, False)


def test_batch_command_order_reversal_no_merge_and_release() -> None:
    assert commands.BatchCommand is ux_commands.BatchCommand
    assert isinstance(FakeTarget(), MutationTarget)
    order_log: list[str] = []

    class _Step:
        command_id = "step"

        def __init__(self, name: str) -> None:
            self.label = name
            self.released_count = 0

        def apply(self, _target: MutationTarget) -> None:
            order_log.append(f"apply:{self.label}")

        def revert(self, _target: MutationTarget) -> None:
            order_log.append(f"revert:{self.label}")

        def release(self) -> None:
            self.released_count += 1

    s1, s2 = _Step("first"), _Step("second")
    batch = commands.BatchCommand(commands=(s1, s2), label="Two-step")
    empty_batch = commands.BatchCommand(commands=(), label="Empty")
    assert (batch.command_id, batch.merge(empty_batch), batch.merge_with(empty_batch)) == (
        "batch",
        False,
        None,
    )

    target = FakeTarget()
    doc = Document(max_log_entries=2)
    doc.execute(batch, target)
    doc.execute(empty_batch, target)
    assert len(doc) == 2
    assert doc.undo(target) and doc.undo(target)
    assert order_log == ["apply:first", "apply:second", "revert:second", "revert:first"]

    doc.redo(target)
    doc.execute(empty_batch, target)
    doc.execute(commands.AddMarkerCommand(MarkerRecord(1.0, None, "m", 0)), target)
    assert (s1.released_count, s2.released_count) == (1, 1)


def test_physical_pose_plot_view_and_ethogram_commands() -> None:
    assert commands.SetPhysicalPoseMappingCommand is ux_commands.SetPhysicalPoseMappingCommand
    assert commands.SetPlotViewStateCommand is ux_commands.SetPlotViewStateCommand
    assert commands.SetEthogramSlotsCommand is ux_commands.SetEthogramSlotsCommand
    target = FakeTarget()
    doc = Document()

    pose = commands.SetPhysicalPoseMappingCommand("pose.csv", None, {"units": "mm"})
    doc.execute(pose, target)
    assert target.physical_pose_mappings == {"pose.csv": {"units": "mm"}}
    doc.execute(commands.SetPhysicalPoseMappingCommand("pose.csv", {"units": "mm"}, None), target)
    assert target.physical_pose_mappings == {}
    doc.undo(target)
    assert target.physical_pose_mappings == {"pose.csv": {"units": "mm"}}
    doc.undo(target)
    assert target.physical_pose_mappings == {}

    plot = commands.SetPlotViewStateCommand("stacked", "heatmap", (("s", "c1"),), (("s", "c2"),))
    doc.execute(plot, target)
    assert (target.plot_view_mode, target.plot_view_pins) == ("heatmap", (("s", "c2"),))
    doc.undo(target)
    assert (target.plot_view_mode, target.plot_view_pins) == ("stacked", (("s", "c1"),))

    etho = commands.SetEthogramSlotsCommand(({"slot": 1},), ({"slot": 1}, {"slot": 2}))
    doc.execute(etho, target)
    assert len(target.ethogram_slots) == 2
    doc.undo(target)
    assert target.ethogram_slots == ({"slot": 1},)


def test_train_spec_and_active_low_pulse_extraction() -> None:
    assert TrainSpec("cam0").active_low is False
    assert TrainSpec("cam0").effective_id == "cam0"
    spec = TrainSpec(
        column="dio1",
        kind=TriggerKind.FRAME_STROBE,
        threshold=2.5,
        min_interval=0.002,
        target="/rig/side.mp4",
        train_id="side_cam",
        active_low=True,
    )
    assert TrainSpec.from_dict(spec.to_dict()) == spec
    assert TrainSpec.from_dict({"column": "ch0"}).active_low is False

    times = np.arange(0.0, 0.4, 0.001)
    values = np.full_like(times, 5.0)
    starts = [0.05, 0.15, 0.25]
    for s in starts:
        values[(times >= s) & (times < s + 0.010)] = 0.0

    trig = extract_pulses(
        [(times, values)],
        source_id="daq:dio1",
        kind=TriggerKind.FRAME_TRIGGER,
        threshold=2.5,
        active_low=True,
    )
    np.testing.assert_allclose(trig.times, starts, atol=1e-4)
    strobe = extract_pulses(
        [(times, values)],
        source_id="daq:dio1",
        kind=TriggerKind.FRAME_STROBE,
        threshold=2.5,
        active_low=True,
    )
    np.testing.assert_allclose(strobe.times, [s + 0.005 for s in starts], atol=5e-4)
    assert reconcile_with_frames(strobe, 3).exact_mapping_is_safe
    assert locate_drops(strobe.times) == ()

    partial = extract_pulses(
        [(np.array([0.0, 0.01, 0.02, 0.03, 0.04, 0.05]), np.array([0, 0, 5, 5, 0, 0]))],
        source_id="daq:int",
        kind=TriggerKind.SYNC_TRAIN,
        threshold=2.5,
        active_low=True,
    )
    assert (partial.count, partial.incomplete_count, partial.incomplete_indices) == (1, 2, (0,))


def test_time_column_recognition_units_and_daq_suggestions(tmp_path: Path) -> None:
    assert _UNIT_SCALE == {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9}
    for col in (
        "time",
        "timestamp",
        "timestamps",
        "t",
        "seconds",
        "sec",
        "time_s",
        "time_ms",
        "time_us",
        "time_ns",
        "sample_time",
        " Time (s) ",
        "Time(ms)",
        "Timestamp (us)",
        "TIMESTAMP(ns)",
    ):
        assert _is_time_column(col) is True
    for col in ("cam0", "din0", "dio1", "gpio0", "ch0", "stim_time", "exposure_time", "frame"):
        assert _is_time_column(col) is False
    assert (_infer_time_unit("Time (ns)"), _infer_time_unit("t [us]")) == ("ns", "us")
    assert (_infer_time_unit("time ms"), _infer_time_unit("sample_time")) == ("ms", "s")

    empty = tmp_path / "empty.csv"
    empty.write_text("", encoding="utf-8")
    assert TriggerCSVSource.suggest_trains(empty) == []
    assert TriggerCSVSource.suggest_trains(tmp_path / "missing.csv") == []

    mixed = tmp_path / "daq_mixed.csv"
    mixed.write_text(
        '"Time (ns)",cam0,din0,dio1,gpio0,ch0,sync_ttl,stim_time\n0,0,1,0,0,0,0,0\n',
        encoding="utf-8",
    )
    suggestions = TriggerCSVSource.suggest_trains(mixed)
    assert (suggestions[0]["time_column"], suggestions[0]["time_unit"]) == ("Time (ns)", "ns")
    assert [t["column"] for t in suggestions[0]["trains"]] == [
        "sync_ttl",
        "cam0",
        "din0",
        "dio1",
        "gpio0",
        "ch0",
        "stim_time",
    ]
    single_ts = tmp_path / "events.csv"
    single_ts.write_text("time_ns\n100000000\n200000000\n", encoding="utf-8")
    assert TriggerCSVSource.suggest_trains(single_ts)[0]["trains"][0]["mode"] == TIMESTAMPS
    no_time = tmp_path / "notime.csv"
    no_time.write_text("stim_onset\n1.0\n2.0\n", encoding="utf-8")
    assert TriggerCSVSource.suggest_trains(no_time)[0]["time_column"] == ""


def test_trigger_csv_source_nanoseconds_and_active_low_streaming(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert describe_config({}) == "no trigger trains configured"
    assert "c0 = sync_train" in describe_config(
        {"trains": [{"id": "c0", "kind": "sync_train", "column": "cam0"}]}
    )
    assert TriggerCSVSource.display_name() == "Trigger / TTL (CSV)"
    assert len(TriggerCSVSource.display_aliases()) == 2
    monkeypatch.setattr(trigger_csv, "_CSV_BATCH_ROWS", 64)

    rows = ["time_ns\tcam0_low\tstim_ns"]
    for idx in range(200):
        t_ns = idx * 1_000_000
        t_s = t_ns * 1e-9
        val = 0.0 if any(s <= t_s < s + 0.005 for s in (0.01, 0.06, 0.11, 0.16)) else 5.0
        rows.append(f"{t_ns}\t{val}\t{50_000_000 if idx < 100 else 25_000_000}")
    tsv_path = tmp_path / "daq_ns.tsv"
    tsv_path.write_text("\n".join(rows), encoding="utf-8")

    src = TriggerCSVSource()
    with pytest.raises(FileUnreadableError, match="No trigger file"):
        src.read_train("c0")
    with pytest.raises(FileUnreadableError, match="No trigger file"):
        src._require_column("c0")

    src.open(
        tsv_path,
        {
            "time_column": "time_ns",
            "time_unit": "ns",
            "trains": [
                {
                    "id": "cam0",
                    "column": "cam0_low",
                    "kind": "frame_trigger",
                    "mode": LEVEL,
                    "threshold": 2.5,
                    "active_low": True,
                },
                {"id": "stim", "column": "stim_ns", "kind": "sparse_events", "mode": TIMESTAMPS},
            ],
        },
    )
    cam_times, _ = src.read_train("cam0")
    np.testing.assert_allclose(cam_times, [0.01, 0.06, 0.11, 0.16], atol=1e-4)
    assert (src.time_resolution("cam0") > 0, src.incomplete_count("cam0")) == (True, 0)
    stim_times, stim_durs = src.read_train("stim")
    np.testing.assert_allclose(stim_times, [0.025, 0.050], atol=1e-6)
    assert stim_durs is None


def test_trigger_csv_validation_and_preview_counts(tmp_path: Path) -> None:
    csv_path = tmp_path / "preview.csv"
    lines = ["time_ms,active_hi,active_lo,single_hi,flat_text,event_ms"]
    for idx in range(400):
        hi = 1.0 if (idx >= 10 and (idx - 10) % 50 < 5) else 0.0
        lo = 0.0 if (idx >= 20 and (idx - 20) % 100 < 5) else 3.3
        single = 1.0 if 50 <= idx < 55 else 0.0
        ev = "" if idx not in (100, 200, 300) else str(float(400 - idx))
        lines.append(f"{float(idx)},{hi},{lo},{single},note_{idx},{ev}")
    csv_path.write_text("\n".join(lines), encoding="utf-8")

    bad_unit = TriggerCSVSource()
    bad_unit.open(
        csv_path,
        {
            "time_column": "time_ms",
            "time_unit": "fortnights",
            "trains": [{"id": "c0", "column": "active_hi", "kind": "sync_train"}],
        },
    )
    with pytest.raises(FileUnreadableError, match="nanoseconds"):
        bad_unit.read_train("c0")
    with pytest.raises(FileUnreadableError, match="needs an id"):
        TriggerCSVSource().open(
            csv_path, {"time_column": "time_ms", "trains": [{"id": "", "column": "active_hi"}]}
        )

    assert preview_trigger_counts(csv_path, "time_ms", "ms", ()) == {}
    with pytest.raises(FileUnreadableError, match="nanoseconds"):
        preview_trigger_counts(csv_path, "time_ms", "bad", (TrainSpec("active_hi"),))

    specs = (
        TrainSpec("active_hi", threshold=0.5),
        TrainSpec("active_lo", threshold=1.5, active_low=True),
        TrainSpec("single_hi", threshold=0.5),
        TrainSpec("flat_text", threshold=0.5),
        TrainSpec("event_ms", mode=TIMESTAMPS, kind=TriggerKind.SPARSE_EVENTS),
        TrainSpec("missing_col", threshold=0.5),
    )
    counts = preview_trigger_counts(csv_path, "time_ms", "ms", specs)
    assert (counts["active_hi"][0], counts["active_lo"][0]) == (8, 4)
    assert counts["active_hi"][1] == pytest.approx(20.0, rel=1e-3)
    assert counts["active_lo"][1] == pytest.approx(10.0, rel=1e-3)
    assert (counts["single_hi"], counts["flat_text"]) == ((1, None), (0, None))
    assert (counts["event_ms"][0], counts["missing_col"]) == (3, (0, None))
    assert preview_trigger_counts(csv_path, "time_ms", "ms", (specs[0],), max_rows=100) == {
        "active_hi": (2, pytest.approx(20.0, rel=1e-3))
    }


def test_preview_trigger_counts_defensive_fallbacks(tmp_path: Path) -> None:
    spec = (TrainSpec("cam0"),)
    valid = tmp_path / "ok.csv"
    valid.write_text("t,cam0\n0.0,0\n0.1,1\n", encoding="utf-8")
    assert preview_trigger_counts(valid, "t", "s", spec, max_rows=0) == {"cam0": (0, None)}
    assert preview_trigger_counts(tmp_path / "absent.csv", "t", "s", spec) == {"cam0": (0, None)}
    assert preview_trigger_counts(valid, "missing_time", "s", spec) == {"cam0": (0, None)}
    unordered = tmp_path / "unordered.csv"
    unordered.write_text("t,cam0\n0.2,0\n0.1,1\n", encoding="utf-8")
    assert preview_trigger_counts(unordered, "t", "s", spec) == {"cam0": (0, None)}
    corrupt = tmp_path / "corrupt.csv"
    corrupt.write_bytes(b'\xff\xfe\x00"unterminated')
    assert preview_trigger_counts(corrupt, "t", "s", spec) == {"cam0": (0, None)}
    assert _rate_from_times(np.array([1.0, 1.0])) == (2, None)
    assert isinstance(SyncEvidenceError("x"), Exception)
    assert json.loads(json.dumps(_UNIT_SCALE))["ns"] == pytest.approx(1e-9)


def test_replace_atomic_retries_transient_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows Defender file-lock races retry through artifact_io.replace_atomic."""
    src = tmp_path / "export.part.mp4"
    dst = tmp_path / "export.mp4"
    src.write_bytes(b"mp4data")
    real_replace = Path.replace
    attempts: list[int] = []
    monkeypatch.setattr(artifact_io.time, "sleep", lambda _d: None)

    def _flaky_replace(self_path: Path, target_path: Path) -> Path:
        attempts.append(1)
        if len(attempts) < 3:
            raise PermissionError("WinError 5: Access is denied")
        return real_replace(self_path, target_path)

    monkeypatch.setattr(Path, "replace", _flaky_replace)
    artifact_io.replace_atomic(src, dst)
    assert len(attempts) == 3 and dst.read_bytes() == b"mp4data" and not src.exists()
