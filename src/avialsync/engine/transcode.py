"""Video transcoding on PyAV — scrub proxies and clip export.

Both operations used to shell out to the ``ffmpeg`` command line, which is why
the application needed a media runtime installed beside it. They run in-process
now, against the FFmpeg that PyAV carries inside its own wheel, so nothing here
requires anything on the machine.

Headless on purpose: no PySide6 import, so the workers that drive these can run
without Qt and the functions can be called from any thread. PyAV releases
the GIL during decode and encode, so a transcode does not block the UI thread it
was started from.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from fractions import Fraction
from pathlib import Path

import av
import numpy as np

from avialsync.core.artifact_io import publish
from avialsync.core.artifact_provenance import record
from avialsync.core.errors import ExportError
from avialsync.engine.segmented_media import is_segmented

logger = logging.getLogger(__name__)

#: Proxy height. 720p is small enough to decode several times faster than
#: source footage and large enough to still see what is in the frame.
PROXY_HEIGHT = 720

#: Encoder settings for a proxy. ``gop_size=1`` makes every frame a keyframe,
#: which is the entire point: a seek never has to decode forward, so scrubbing
#: a proxy costs one frame regardless of where it lands.
PROXY_CRF = "23"
PROXY_PRESET = "fast"

ProgressCallback = Callable[[float], None]
CancelCheck = Callable[[], bool]


class TranscodeCancelled(Exception):
    """Raised inside a transcode when its caller asked it to stop."""


def _even(value: float) -> int:
    """Round down to an even number; H.264 chroma subsampling requires it."""
    return max(2, int(value) // 2 * 2)


def clip_container_suffix(media_path: Path | str) -> str:
    """Return a muxable container extension for a clip of *media_path*."""
    if is_segmented(media_path):
        from avialsync.engine.segmented_media import read_manifest

        try:
            first_ext = Path(read_manifest(media_path)[0].path).suffix.lower()
        except (OSError, ValueError, IndexError):
            first_ext = ""
        return first_ext if first_ext in {".mp4", ".mkv", ".mov", ".avi"} else ".mkv"
    suffix = Path(media_path).suffix.lower()
    return suffix if suffix else ".mp4"


def expanded_media_sources(
    source: Path | str, extra_sources: Iterable[Path | str] = ()
) -> tuple[Path, ...]:
    """Return *source*, its underlying segment files if segmented, and *extra_sources*."""
    src_path = Path(source)
    collected: list[Path] = [src_path]
    if is_segmented(src_path):
        from avialsync.engine.segmented_media import read_manifest

        try:
            collected.extend(Path(seg.path) for seg in read_manifest(src_path))
        except (OSError, ValueError):
            pass
    collected.extend(Path(item) for item in extra_sources)
    return tuple(dict.fromkeys(collected))


def remux_clip(
    source: Path | str,
    destination: Path | str,
    start: float,
    end: float,
    *,
    sources: Iterable[Path | str] = (),
    should_cancel: CancelCheck | None = None,
) -> bool:
    """Copy the packets covering ``[start, end]`` into a new container.

    A stream copy: nothing is decoded or re-encoded, so the exported clip holds
    the original pixels rather than a second generation of them. That matters
    for a tool whose output people measure.

    The cut is keyframe-aligned at the start, exactly as ``ffmpeg -c copy`` is
    and for the same reason — a clip that began mid-GOP would have no frame to
    decode from. The first retained packet is therefore at or before ``start``.

    Args:
        source: Media to copy from.
        destination: Container to write. Its suffix picks the format.
        start: First wanted instant, in source seconds.
        end: Last wanted instant, in source seconds.

    Returns:
        True when at least one packet was written.
    """
    source, destination = Path(source), Path(destination)

    class EmptyClip(Exception):
        """No packet can be committed to this clip."""

    def write(temporary: Path) -> None:
        if is_segmented(source):
            if not _clip_segments(source, temporary, start, end, should_cancel=should_cancel):
                raise EmptyClip
            return
        written = 0
        with av.open(str(source)) as input_container:
            stream = input_container.streams.video[0]
            time_base = stream.time_base
            if time_base is None:
                raise EmptyClip
            with av.open(str(temporary), mode="w") as output_container:
                output_stream = output_container.add_stream_from_template(stream)
                provenance = record("clip", (source,))
                output_container.metadata["creation_time"] = str(provenance["written"])
                seek_start = max(0.0, start)
                input_container.seek(
                    int(seek_start / time_base), stream=stream, backward=True, any_frame=False
                )
                first_pts: int | None = None
                for packet in input_container.demux(stream):
                    if should_cancel is not None and should_cancel():
                        raise TranscodeCancelled
                    if packet.pts is None:
                        continue
                    decode_ticks = packet.dts if packet.dts is not None else packet.pts
                    if (
                        float(decode_ticks * time_base) > end
                        and float(packet.pts * time_base) > end
                    ):
                        break
                    if first_pts is None:
                        first_pts = packet.pts
                        provenance["actual_start_seconds"] = float(first_pts * time_base)
                        output_container.metadata["comment"] = json.dumps(provenance)
                    packet.pts -= first_pts
                    if packet.dts is not None:
                        packet.dts -= first_pts
                    packet.stream = output_stream
                    output_container.mux(packet)
                    written += 1
        if not written:
            raise EmptyClip

    try:
        publish(
            destination,
            write,
            kind="clip",
            sources=expanded_media_sources(source, sources),
        )
    except (av.FFmpegError, OSError, IndexError, ValueError, EmptyClip):
        logger.warning("Could not trim %s to %s", source, destination, exc_info=True)
        return False
    return True


def encode_proxy(
    source: Path | str,
    destination: Path | str,
    *,
    height: int = PROXY_HEIGHT,
    progress: ProgressCallback | None = None,
    should_cancel: CancelCheck | None = None,
) -> None:
    """Re-encode ``source`` to an all-keyframe proxy at ``height``.

    Args:
        source: Media to read.
        destination: File to write.
        height: Output height; width follows the source's aspect ratio.
        progress: Called with a fraction in ``[0, 1]`` as encoding advances.
        should_cancel: Polled per frame; a true result stops the encode.

    Raises:
        TranscodeCancelled: ``should_cancel`` returned true.
        av.FFmpegError: The source could not be read or the output written.
    """
    source, destination = Path(source), Path(destination)
    if is_segmented(source):
        _proxy_segments(source, destination, height, progress, should_cancel)
        return
    with av.open(str(source)) as input_container:
        stream = input_container.streams.video[0]
        # Decode with every core; a proxy build should not take longer than it
        # has to just because it is in the background.
        stream.thread_type = "AUTO"
        codec_context = stream.codec_context
        width = _even(codec_context.width * height / max(1, codec_context.height))
        out_height = _even(height)
        time_base = stream.time_base or Fraction(1, 90_000)
        total = _duration_seconds(input_container, stream)

        with av.open(str(destination), mode="w") as output_container:
            output_stream = output_container.add_stream(
                "libx264", rate=stream.average_rate or stream.base_rate or Fraction(30, 1)
            )
            output_stream.width = width
            output_stream.height = out_height
            output_stream.pix_fmt = "yuv420p"
            output_stream.codec_context.gop_size = 1
            # Both are required; setting only the stream's makes mux() reject
            # every packet with a bare EINVAL.
            output_stream.time_base = time_base
            output_stream.codec_context.time_base = time_base
            output_stream.options = {"preset": PROXY_PRESET, "crf": PROXY_CRF}

            for frame in input_container.decode(stream):
                if should_cancel is not None and should_cancel():
                    raise TranscodeCancelled
                if frame.pts is None:
                    continue
                scaled = frame.reformat(width=width, height=out_height, format="yuv420p")
                scaled.pts = frame.pts
                scaled.time_base = time_base
                for packet in output_stream.encode(scaled):
                    output_container.mux(packet)
                if progress is not None and total > 0:
                    elapsed = float(frame.pts * time_base)
                    progress(min(1.0, max(0.0, elapsed / total)))
            for packet in output_stream.encode():
                output_container.mux(packet)
    if progress is not None:
        progress(1.0)


def _clip_segments(
    source: Path,
    destination: Path,
    start: float,
    end: float,
    *,
    should_cancel: CancelCheck | None = None,
) -> bool:
    """Stream-copy ``[start, end]`` of a joined video, file by file, onto one timeline."""
    from avialsync.engine.segmented_media import SegmentedReader

    written = 0
    with SegmentedReader(source) as reader, av.open(str(destination), mode="w") as output:
        template = reader.stream
        time_base = template.time_base
        if time_base is None:
            return False
        output_stream = output.add_stream_from_template(template)
        provenance = record("clip", (source,))
        output.metadata["creation_time"] = str(provenance["written"])
        origin: float | None = None
        last_dts: int | None = None
        for path, first, last, shift in reader.spans():
            low, high = max(start, first + shift), min(end, last + shift)
            if low > high:
                continue
            with av.open(path) as input_container:
                stream = input_container.streams.video[0]
                seg_base = stream.time_base or time_base
                input_container.seek(
                    int((low - shift) / seg_base), stream=stream, backward=True, any_frame=False
                )
                for packet in input_container.demux(stream):
                    if should_cancel is not None and should_cancel():
                        raise TranscodeCancelled
                    if packet.pts is None or not packet.size:
                        continue
                    instant = float(packet.pts * seg_base) + shift
                    if instant > high:
                        break
                    if origin is None:
                        origin = instant
                        provenance["actual_start_seconds"] = instant
                        output.metadata["comment"] = json.dumps(provenance)
                    out_pts = round((instant - origin) / time_base)
                    if packet.dts is not None:
                        dts_instant = float(packet.dts * seg_base) + shift
                        out_dts = min(out_pts, round((dts_instant - origin) / time_base))
                    else:
                        out_dts = out_pts
                    if last_dts is not None and out_dts <= last_dts:
                        out_dts = last_dts + 1
                        out_pts = max(out_pts, out_dts)
                    last_dts = out_dts
                    packet.pts = out_pts
                    packet.dts = out_dts
                    packet.stream = output_stream
                    output.mux(packet)
                    written += 1
    return written > 0


def _proxy_segments(
    source: Path,
    destination: Path,
    height: int,
    progress: ProgressCallback | None,
    should_cancel: CancelCheck | None,
) -> None:
    """:func:`encode_proxy` for a joined video: its frames in order, on its own timeline."""
    from avialsync.engine.segmented_media import SegmentedReader

    with SegmentedReader(source) as reader, av.open(str(destination), mode="w") as output:
        stream = reader.stream
        codec_context = stream.codec_context
        width = _even(codec_context.width * height / max(1, codec_context.height))
        out_height = _even(height)
        time_base = stream.time_base or Fraction(1, 90_000)
        output_stream = output.add_stream(
            "libx264", rate=stream.average_rate or stream.base_rate or Fraction(30, 1)
        )
        output_stream.width = width
        output_stream.height = out_height
        output_stream.pix_fmt = "yuv420p"
        output_stream.codec_context.gop_size = 1
        output_stream.time_base = time_base
        output_stream.codec_context.time_base = time_base
        output_stream.options = {"preset": PROXY_PRESET, "crf": PROXY_CRF}
        times = reader.frame_times
        for index in range(reader.frame_count):
            if should_cancel is not None and should_cancel():
                raise TranscodeCancelled
            scaled = reader.frame_at_index(index).reformat(
                width=width, height=out_height, format="yuv420p"
            )
            scaled.pts = round(float(times[index]) / time_base)
            scaled.time_base = time_base
            for packet in output_stream.encode(scaled):
                output.mux(packet)
            if progress is not None:
                progress((index + 1) / reader.frame_count)
        for packet in output_stream.encode():
            output.mux(packet)
    if progress is not None:
        progress(1.0)


def encode_video(
    destination: Path | str,
    frames: Iterable[tuple[np.ndarray, float]],
    *,
    rate: Fraction,
    time_base: Fraction = Fraction(1, 90_000),
    gop_size: int = 30,
    end_seconds: float | None = None,
    encoder_preset: str | None = None,
    encoder_crf: str | None = None,
    progress: ProgressCallback | None = None,
    should_cancel: CancelCheck | None = None,
    metadata: dict[str, str] | None = None,
) -> None:
    """Encode ``(rgb_frame, seconds)`` pairs into an H.264 file.

    Each frame carries its own presentation time, so a caller can write
    genuinely variable-rate media by spacing them unevenly — which is how the
    demo's VFR camera is produced, rather than by asking an encoder to drop
    frames and hoping the timestamps follow.

    Args:
        destination: File to write.
        frames: Pairs of ``(H, W, 3)`` uint8 RGB arrays and their presentation
            times in seconds.
        rate: Nominal rate written into the container.
        time_base: Timestamp resolution. The 90 kHz default is the MPEG
            convention and divides common rates without drift.
        gop_size: Frames between keyframes.
        end_seconds: End of the final frame's presentation interval, when known.
            Timed exports disable B-frames so packet order follows presentation order.
        encoder_preset: Optional libx264 speed preset for large composites.
        encoder_crf: Optional libx264 constant-quality value.
        progress: Called with the elapsed presentation time in seconds, so a
            caller that knows the intended duration can turn it into a
            percentage without this function having to know one.
        should_cancel: Polled per frame; a true result stops the encode.

    Raises:
        TranscodeCancelled: ``should_cancel`` returned true.
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    container = av.open(str(destination), mode="w")
    if metadata:
        container.metadata.update(metadata)
    try:
        stream: av.VideoStream | None = None
        last_time = 0.0
        pending_packet: av.Packet | None = None

        def write_packet(packet: av.Packet) -> None:
            nonlocal pending_packet
            if end_seconds is None:
                container.mux(packet)
                return
            if packet.pts is None:
                raise ExportError("Timed video export requires packet presentation timestamps")
            if pending_packet is not None:
                if pending_packet.pts is None:
                    raise ExportError("Timed video export requires packet presentation timestamps")
                if packet.pts <= pending_packet.pts:
                    raise ExportError("Output timestamps are too close to preserve every frame")
                pending_packet.duration = packet.pts - pending_packet.pts
                container.mux(pending_packet)
            pending_packet = packet

        for image, seconds in frames:
            if should_cancel is not None and should_cancel():
                raise TranscodeCancelled
            if stream is None:
                height, width, _ = image.shape
                stream = container.add_stream("libx264", rate=rate)
                stream.width = _even(width)
                stream.height = _even(height)
                stream.pix_fmt = "yuv420p"
                stream.codec_context.gop_size = gop_size
                encoder_options: dict[str, object] = {}
                if encoder_preset is not None:
                    encoder_options["preset"] = encoder_preset
                if encoder_crf is not None:
                    encoder_options["crf"] = encoder_crf
                if encoder_options:
                    stream.options = encoder_options
                if end_seconds is not None:
                    stream.codec_context.max_b_frames = 0
                # Both are required; setting only the stream's makes mux()
                # reject every packet with a bare EINVAL.
                stream.time_base = time_base
                stream.codec_context.time_base = time_base
            frame = av.VideoFrame.from_ndarray(image, format="rgb24")
            frame.pts = int(round(seconds / time_base))
            frame.time_base = time_base
            for packet in stream.encode(frame):
                write_packet(packet)
            last_time = seconds
            if progress is not None:
                progress(last_time)
        if stream is not None:
            for packet in stream.encode():
                write_packet(packet)
        if pending_packet is not None:
            if pending_packet.pts is None or end_seconds is None:
                raise ExportError("Timed video export requires an end and packet timestamps")
            packet_time_base = pending_packet.time_base or time_base
            end_tick = int(round(end_seconds / packet_time_base))
            if end_tick <= pending_packet.pts:
                raise ExportError("Output window is too short to preserve the final frame")
            pending_packet.duration = end_tick - pending_packet.pts
            container.mux(pending_packet)
    finally:
        container.close()


def _duration_seconds(container: av.container.InputContainer, stream: av.VideoStream) -> float:
    """Return the stream's duration in seconds, for progress reporting only.

    Falls back through the container's own duration because a stream that
    declares none is ordinary; progress then simply stays at zero rather than
    the transcode failing over a cosmetic number.
    """
    time_base = stream.time_base
    if stream.duration is not None and time_base is not None:
        return float(stream.duration * time_base)
    if container.duration is not None:
        return container.duration / 1_000_000.0
    return 0.0
