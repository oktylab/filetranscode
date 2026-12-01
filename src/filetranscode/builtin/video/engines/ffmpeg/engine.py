import asyncio
import csv
import json
import os
import shutil
import subprocess
import tempfile
from fractions import Fraction
from glob import glob
from urllib.parse import urlsplit

from .....exceptions import EngineError, ProbeError
from ....toolkit.engine import Engine, operation, probing
from ....toolkit.output_resolve import OutputData
from ...formats import format_of, segment_format
from ...models import AudioMetadata, ChunkFile, VideoMetadata
from ..encoders import pick_encoder
from .filters import audio_filters, frame_image_graph, output_fps, video_filters
from .rate import rate_args

BINARY = "ffmpeg"
PROBE_BINARY = "ffprobe"


###########################################################################################################
###########################################################################################################
async def _run(args: list[str]) -> None:
    result = await asyncio.to_thread(subprocess.run, args, capture_output=True, text=True)
    if result.returncode:
        lines = [line for line in result.stderr.splitlines() if line.strip()]
        raise EngineError(f"{args[0]}: " + (" | ".join(lines[-3:]) if lines else f"exit {result.returncode}"))


###########################################################################################################
###########################################################################################################
def _sar(text: str | None) -> float:
    if not text or ":" not in text:
        return 1.0
    numerator, denominator = text.split(":")
    return float(numerator) / float(denominator) if int(denominator or 0) and int(numerator or 0) else 1.0


def _display(width: int, height: int, sar_text: str | None, rotation: int) -> tuple[int, int]:
    width = 2 * round(width * _sar(sar_text) / 2)
    if rotation % 180 == 90:
        return height, width
    return width, height


###########################################################################################################
###########################################################################################################
async def _stream_indexes(path: str) -> list[str]:
    result = await asyncio.to_thread(subprocess.run, [PROBE_BINARY, "-v", "error", "-show_entries", "stream=index", "-of", "csv=p=0", *_input_args(path), path], capture_output=True, text=True)
    return [line for line in result.stdout.split() if line.isdigit()]


async def _first_packet(path: str, stream: str) -> tuple[float, float]:
    # the stream's first packet: its presentation and decode times on the source's timeline
    result = await asyncio.to_thread(
        subprocess.run,
        [PROBE_BINARY, "-v", "error", "-select_streams", stream, "-show_entries", "packet=pts_time,dts_time", "-of", "csv=p=0", "-read_intervals", "%+#1", *_input_args(path), path],
        capture_output=True, text=True,
    )
    pts, dts = result.stdout.split()[0].split(",")[:2]
    return float(pts), float(dts)


###########################################################################################################
###########################################################################################################
NETWORK_INPUT_ARGS = ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_on_network_error", "1", "-reconnect_delay_max", "5", "-rw_timeout", "30000000"]


def _input_args(path: str) -> list[str]:
    return list(NETWORK_INPUT_ARGS) if urlsplit(path).scheme in ("http", "https") else []


###########################################################################################################
###########################################################################################################
class FfmpegEngine(Engine):
    #####################################################
    #####################################################
    @operation
    async def probe(self, ctx):
        datas, sink = probing(ctx)
        for data in datas:
            sink.append(await self._probe(data))
        return ctx

    async def _measured_tail(self, path: str, video_index: int) -> tuple[float | None, float | None]:
        # one read of the packets after the last keyframe: where the last packet of any stream ends, and the
        # presentation time of the last video frame (the highest video pts, as B-frames reorder)
        result = await asyncio.to_thread(
            subprocess.run,
            [PROBE_BINARY, "-v", "error", "-read_intervals", "99999999%", "-show_entries", "packet=stream_index,pts_time,duration_time", "-of", "csv=p=0", *_input_args(path), path],
            capture_output=True, text=True,
        )
        ends, frames = [], []
        for line in result.stdout.splitlines():
            index, pts, duration = (line.split(",") + ["", ""])[:3]
            try:
                start = float(pts)
                ends.append(start + (float(duration) if duration and duration != "N/A" else 0.0))
            except ValueError:
                continue
            if index == str(video_index):
                frames.append(start)
        return (max(ends) if ends else None), (max(frames) if frames else None)

    async def _measured_audio_bps(self, path: str, duration: float) -> int | None:
        result = await asyncio.to_thread(
            subprocess.run,
            [PROBE_BINARY, "-v", "error", "-select_streams", "a", "-show_entries", "packet=size", "-of", "csv=p=0", *_input_args(path), path],
            capture_output=True, text=True,
        )
        total = sum(int(line) for line in result.stdout.splitlines() if line.isdigit())
        return int(total * 8 / duration) if total and duration else None

    async def _probe(self, source) -> VideoMetadata:
        result = await asyncio.to_thread(
            subprocess.run,
            [PROBE_BINARY, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", "-show_entries", "stream_side_data_list", *_input_args(source.path), source.path],
            capture_output=True, text=True,
        )
        if result.returncode:
            raise ProbeError(source.path, result.stderr.strip())
        data = json.loads(result.stdout)
        streams = data.get("streams", [])
        videos = [s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]
        if not videos:
            raise ProbeError(source.path, "no video stream")
        video = videos[0]
        audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
        container = data.get("format", {})
        declared, average = (int(n) / int(d) if int(d) else None for n, d in (video.get(key, "0/0").split("/") for key in ("r_frame_rate", "avg_frame_rate")))
        rotation = next((int(float(side.get("rotation", 0))) for side in video.get("side_data_list", []) if "rotation" in side), 0) % 360
        width, height = _display(video["width"], video["height"], video.get("sample_aspect_ratio"), rotation)
        metadata = VideoMetadata(
            size=source.size,
            codec=video.get("codec_name", "unknown"),
            container=container.get("format_name"),
            width=width,
            height=height,
            rotation=rotation,
            sar=_sar(video.get("sample_aspect_ratio")),
            fps=declared or average,
            average_fps=average,
            duration=float(video.get("duration") or container.get("duration") or 0) or None,
            frame_count=int(video["nb_frames"]) if str(video.get("nb_frames", "")).isdigit() else None,
            bitrate=int(video.get("bit_rate") or container.get("bit_rate") or 0) or None,
            pix_fmt=video.get("pix_fmt"),
            color_space=video.get("color_space"),
            color_range=video.get("color_range"),
            audio=AudioMetadata(
                codec=audio.get("codec_name", "unknown"),
                bitrate=int(audio.get("bit_rate") or 0) or None,
                channels=audio.get("channels"),
                sample_rate=int(audio["sample_rate"]) if audio.get("sample_rate") else None,
            ) if audio else None,
        )
        # The packet scan refines coarse or missing header durations (matroska rounds to ms) but must not exceed the
        # container's presentation length: an MP4 edit list trims the last AAC frame's padding, which packets still carry.
        measured, last_frame = await self._measured_tail(source.path, video.get("index", 0))
        declared = float(container.get("duration") or 0) or None
        if measured:
            metadata = metadata.model_copy(update={"duration": min(measured, declared) if declared else measured})
        if last_frame is not None:
            metadata = metadata.model_copy(update={"last_frame_time": max(last_frame - float(container.get("start_time") or 0), 0.0)})
        if metadata.audio and metadata.audio.bitrate is None and metadata.duration:
            bps = await self._measured_audio_bps(source.path, metadata.duration)
            if bps:
                metadata = metadata.model_copy(update={"audio": metadata.audio.model_copy(update={"bitrate": bps})})
        return metadata

    #####################################################
    #####################################################
    @operation
    async def encode(self, ctx):
        plan, metadata = ctx.plan, ctx.metadata.before[0]
        args = [BINARY, "-y"]
        if plan.trim_start:
            args += ["-ss", f"{plan.trim_start:g}"]
        args += [*_input_args(ctx.input[0].path), "-i", ctx.input[0].path]
        if plan.frame_image:
            # looped at the output rate, a frame more than it replaces (the graph keeps exactly that many), so swapping them in keeps the video's length
            rate = Fraction(output_fps(plan, metadata)).limit_denominator(1001)
            args += ["-loop", "1", "-framerate", str(rate), "-t", f"{(plan.frame_image_frames + 1) / rate:.6f}", *_input_args(plan.frame_image), "-i", plan.frame_image]
        if plan.trim_end is not None:
            args += ["-t", f"{(plan.trim_end - (plan.trim_start or 0)) / plan.speed:g}"]
        filters = video_filters(plan, metadata)
        if plan.frame_image:
            args += ["-filter_complex", frame_image_graph(plan, metadata, filters), "-map", "[video]", "-map", "0:a:0?"]
        elif filters:
            args += ["-vf", ",".join(filters)]
        encoder = pick_encoder(BINARY, plan.encoders)
        args += ["-c:v", encoder, "-pix_fmt", plan.pix_fmt]
        if plan.length is not None:
            # a fanout chunk keeps its input's time base: every chunk of one split shares it, and merge's concat
            # copies the packets on the first chunk's time base (one picked from each chunk's own measured rate
            # stretched a variable rate source's merged timeline 8 times)
            args += ["-enc_time_base:v", "demux"]
        for key, value in plan.options.get(encoder, {}).items():
            args += [f"-{key}", value]
        args += rate_args(plan, encoder)
        args += self._audio_args(plan, metadata)
        if format_of(plan.format).faststart:
            args += ["-movflags", "+faststart"]
        delivered = OutputData()
        args += ["-f", plan.format, delivered.path]
        await _run(args)
        ctx.output.append(delivered)
        return ctx

    #####################################################
    #####################################################
    @operation
    async def remux(self, ctx):
        plan, metadata = ctx.plan, ctx.metadata.before[0]
        args = [BINARY, "-y", *_input_args(ctx.input[0].path), "-i", ctx.input[0].path, "-map", "0:v:0", "-c:v", "copy"]
        if metadata.audio:
            args += ["-map", "0:a:0"]
        args += self._audio_args(plan, metadata)
        if format_of(plan.format).faststart:
            args += ["-movflags", "+faststart"]
        delivered = OutputData()
        args += ["-f", plan.format, delivered.path]
        await _run(args)
        ctx.output.append(delivered)
        return ctx

    #####################################################
    #####################################################
    @operation
    async def split(self, ctx):
        format, extension = segment_format(ctx.metadata.before[0].container)
        workdir = tempfile.mkdtemp()
        try:
            pattern = os.path.join(workdir, f"chunk_%03d.{extension}")
            listing = os.path.join(workdir, "chunks.csv")
            # chunks cut for an export plan carry video only: merge restores the soundtrack from the source. The list
            # gives each chunk's start and end on the source's timeline, where the next chunk's first frame sits.
            # The video's timecode tag is dropped: an mp4 or mov chunk writes it as a timecode track starting at 0, which
            # sets the chunk's start (read below for the first chunk, and the one merge's concat places each chunk by) to
            # 0 instead of the video's own start a decode delay later, so the merged video lands that late on the soundtrack
            # (a 24 fps clip with a timecode track ran 0.208 s behind its audio on Facebook, Instagram and TikTok, 2026-11-30)
            await _run([
                BINARY, "-y", *_input_args(ctx.input[0].path), "-i", ctx.input[0].path, "-map", "0:v:0" if ctx.plan else "0", "-c", "copy",
                "-metadata:s:v:0", "timecode=", "-f", "segment", "-segment_time", str(ctx.params.chunk_seconds), "-segment_list", listing, "-segment_list_type", "csv",
                "-segment_format", format, "-reset_timestamps", "1", pattern,
            ])
            with open(listing) as handle:
                bounds = [(float(start), float(stop)) for _, start, stop in csv.reader(handle)]
            # the list's later starts are their cut frames' times on the muxer's timeline: the source's, moved so the
            # earliest first dts of the streams it cuts is 0 (a B-frame stream's first dts sits a decode delay before its
            # first frame, an mpegts timeline starts at 1.4 s). The first one is written as 0, so it is the source's first
            # video frame on that timeline. Read off the first chunk instead, it carried the chunk's own rounding of that
            # move (0.65 ms on a 30 fps B-frame clip, 22 ms with its audio, 1.4 s on an mpegts source), which gave a trim
            # starting at a cut a sliver of the chunk before it, holding no frame.
            source = ctx.input[0].path
            video = await _first_packet(source, "v:0")
            cut = [video] if ctx.plan else [await _first_packet(source, index) for index in await _stream_indexes(source)]
            moved = min(dts for _, dts in cut)
            starts = [video[0] - moved, *(start for start, _ in bounds[1:])]
            spans = [following - start for start, following in zip(starts, [*starts[1:], bounds[-1][1]])]
            chunks = []
            for path, duration in zip(sorted(glob(os.path.join(workdir, f"chunk_*.{extension}"))), spans, strict=True):
                data = ChunkFile(duration=duration)
                target = data.temp(suffix=f".{extension}")
                os.replace(path, target)
                data.path = target
                chunks.append(data)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        ctx.output += chunks
        return ctx

    #####################################################
    #####################################################
    @operation
    async def merge(self, ctx):
        chunks = ctx.output
        sniff = await asyncio.to_thread(subprocess.run, [PROBE_BINARY, "-v", "error", "-show_entries", "format=format_name", "-of", "csv=p=0", *_input_args(chunks[0].path), chunks[0].path], capture_output=True, text=True)
        format, _ = segment_format(sniff.stdout.strip())
        delivered = OutputData()
        listing = delivered.temp(suffix=".txt")
        with open(listing, "w") as handle:
            for data in chunks:
                handle.write(f"file '{data.path}'\n")
                if data.plan is not None:
                    # placed by the length its plan gives: a chunk file ends at its last frame, short of the next chunk's start
                    handle.write(f"duration {data.plan.length:.6f}\n")
        # the concat demuxer refuses non-file protocols in its listed entries unless
        # explicitly whitelisted, so a remote-URL resolver (e.g. a presigned S3 GET)
        # needs this even though ffmpeg allows the same URL directly as a top-level -i
        args = [BINARY, "-y", "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
                "-f", "concat", "-safe", "0", "-i", listing]
        plan, metadata = ctx.plan, ctx.metadata.before[0] if ctx.metadata.before else None
        if plan and metadata and metadata.audio:
            # keyframe cuts leave each chunk's audio long or short of its frames by up to an audio frame, so fanout
            # chunks carry video only and the soundtrack is cut, stretched and encoded once here, from the source
            source = ctx.input[0]
            if plan.trim_start:
                args += ["-ss", f"{plan.trim_start:g}"]
            args += [*_input_args(source.path), "-i", source.path]
            if plan.trim_end is not None:
                args += ["-t", f"{(plan.trim_end - (plan.trim_start or 0)) / plan.speed:g}"]
            args += ["-map", "0:v:0", "-c:v", "copy", "-map", "1:a:0", *self._audio_args(plan, metadata)]
        else:
            args += ["-c", "copy"]
        if format_of(format).faststart:
            args += ["-movflags", "+faststart"]
        args += ["-f", format, delivered.path]
        await _run(args)
        for chunk in ctx.output:
            chunk.cleanup()
        ctx.output = [delivered]
        return ctx

    #####################################################
    #####################################################
    def _audio_args(self, plan, metadata) -> list[str]:
        if metadata.audio is None:
            return ["-an"]
        if plan.audio is None or plan.audio.encoders is None:
            return ["-c:a", "copy"]
        audio = plan.audio
        args = ["-c:a", pick_encoder(BINARY, audio.encoders)]
        tempo = audio_filters(plan)
        if tempo:
            args += ["-af", ",".join(tempo)]
        if audio.bitrate:
            args += ["-b:a", str(audio.bitrate)]
        if audio.channels:
            args += ["-ac", str(audio.channels)]
        if audio.sample_rate:
            args += ["-ar", str(audio.sample_rate)]
        return args
