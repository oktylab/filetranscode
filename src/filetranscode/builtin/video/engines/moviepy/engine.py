import math
import os
import re
import subprocess

from moviepy import VideoFileClip, afx, concatenate_videoclips, vfx
from moviepy.config import FFMPEG_BINARY
from moviepy.video.io.ffmpeg_reader import ffmpeg_parse_infos

from .....exceptions import ProbeError, UnsatisfiableError
from ....toolkit.engine import Engine, operation, probing
from ....toolkit.output_resolve import OutputData
from ...formats import audio_codec_of, format_for_extension, format_of, segment_format
from ...models import AudioMetadata, ChunkFile, VideoMetadata
from ...css import transform
from ...rate import traits_of
from ..ffmpeg.rate import rate_args
from ..encoders import pick_encoder


###########################################################################################################
###########################################################################################################
SAR = re.compile(r"Video: .*?\bSAR (\d+):(\d+)")


def _sar(path: str) -> float:
    # moviepy's parser leaves the pixel aspect out; ffmpeg prints it on the video stream line
    match = SAR.search(subprocess.run([FFMPEG_BINARY, "-hide_banner", "-i", path], capture_output=True, text=True).stderr)
    numerator, denominator = (int(match.group(1)), int(match.group(2))) if match else (1, 1)
    return numerator / denominator if numerator and denominator else 1.0


###########################################################################################################
###########################################################################################################
class MoviePyEngine(Engine):
    #####################################################
    #####################################################
    @operation
    async def probe(self, ctx):
        datas, sink = probing(ctx)
        for data in datas:
            sink.append(self._probe(data))
        return ctx

    def _probe(self, data) -> VideoMetadata:
        path = data.path
        try:
            infos = ffmpeg_parse_infos(path)
        except (OSError, ValueError, KeyError) as error:
            raise ProbeError(path, str(error))
        if not infos.get("video_found"):
            raise ProbeError(path, "no video stream")
        # VideoFileClip decodes the displayed picture (ffmpeg turns it upright), so a quarter turn swaps the stored size
        rotation = int(infos.get("video_rotation") or 0) % 360
        sar = _sar(path)
        width, height = infos["video_size"]
        if sar != 1.0:
            width = 2 * round(width * sar / 2)
        if rotation % 180 == 90:
            width, height = height, width
        extension = os.path.splitext(str(data.raw_path or ""))[1].lstrip(".").lower()
        return VideoMetadata(
            size=data.size,
            codec=infos.get("video_codec_name") or "unknown",
            container=format_for_extension(extension),
            width=width,
            height=height,
            rotation=rotation,
            sar=sar,
            fps=infos.get("video_fps"),
            duration=infos.get("video_duration") or infos.get("duration"),
            frame_count=infos.get("video_n_frames") or None,
            bitrate=(infos.get("video_bitrate") or 0) * 1000 or None,
            audio=AudioMetadata(
                codec=infos.get("audio_codec_name") or "unknown",
                bitrate=(infos.get("audio_bitrate") or 0) * 1000 or None,
                sample_rate=infos.get("audio_fps") if isinstance(infos.get("audio_fps"), int) else None,
            ) if infos.get("audio_found") else None,
        )

    #####################################################
    #####################################################
    @operation
    async def encode(self, ctx):
        plan, metadata = ctx.plan, ctx.metadata.before[0]
        if plan.frame_image:
            raise UnsatisfiableError("frame_image needs the ffmpeg engine")
        if plan.place:
            raise UnsatisfiableError("a crop reaching past the frame needs the ffmpeg engine")
        with VideoFileClip(ctx.input[0].path) as clip:
            out = clip
            if plan.trim_start is not None or plan.trim_end is not None:
                out = out.subclipped(plan.trim_start or 0, plan.trim_end or clip.duration)
            if metadata.sar != 1.0:
                # VideoFileClip decodes the stored pixels: they take the displayed shape first, as in the ffmpeg engine
                out = out.resized((metadata.width, metadata.height))
            if plan.crop:
                out = out.cropped(x1=plan.crop.x, y1=plan.crop.y, width=plan.crop.width, height=plan.crop.height)
            if plan.speed != 1.0:
                out = out.with_effects([vfx.MultiplySpeed(factor=plan.speed)])
            if plan.volume != 1.0 and out.audio is not None:
                out = out.with_effects([afx.MultiplyVolume(plan.volume)])
            if (plan.width, plan.height) != (metadata.width, metadata.height):
                out = out.resized((plan.width, plan.height))
            if plan.fps and plan.fps != metadata.fps:
                out = out.with_fps(plan.fps)
            if plan.color and not plan.color.identity():
                out = out.image_transform(transform(plan.color))
            delivered = OutputData()
            path = delivered.temp(suffix=f".{format_of(plan.format).extension}")
            out.write_videofile(path, logger=None, **self._write_kwargs(delivered, plan, metadata))
        delivered.path = path
        ctx.output.append(delivered)
        return ctx

    #####################################################
    #####################################################
    @operation
    async def split(self, ctx):
        metadata = ctx.metadata.before[0]
        format, extension = segment_format(metadata.container)
        seconds = ctx.params.chunk_seconds
        encoder = pick_encoder(FFMPEG_BINARY, traits_of(metadata.codec).encoders)
        chunks: list[ChunkFile] = []
        with VideoFileClip(ctx.input[0].path) as clip:
            count = max(1, math.ceil(clip.duration / seconds))
            # the cuts are exact times, so each chunk covers exactly its section
            for index in range(count):
                data = ChunkFile(duration=min((index + 1) * seconds, clip.duration) - index * seconds)
                path = data.temp(suffix=f".{extension}")
                section = clip.subclipped(index * seconds, min((index + 1) * seconds, clip.duration))
                if metadata.sar != 1.0:
                    # chunks carry square pixels at the displayed size, which the plan's crop and size are measured on
                    section = section.resized((metadata.width, metadata.height))
                section.write_videofile(path, codec=encoder, logger=None)
                data.path = path
                chunks.append(data)
        ctx.output += chunks
        return ctx

    #####################################################
    #####################################################
    @operation
    async def merge(self, ctx):
        chunks = ctx.output
        infos = ffmpeg_parse_infos(chunks[0].path)
        extension = os.path.splitext(str(chunks[0].raw_path or ""))[1].lstrip(".").lower()
        format = format_for_extension(extension) or "mp4"
        encoder = pick_encoder(FFMPEG_BINARY, traits_of(infos.get("video_codec_name") or "h264").encoders)
        clips = [VideoFileClip(data.path) for data in chunks]
        # placed by the length each plan gives, as in the ffmpeg engine
        merged = concatenate_videoclips([clip.with_duration(data.plan.length) if data.plan is not None else clip for clip, data in zip(clips, chunks)])
        delivered = OutputData()
        path = delivered.temp(suffix=f".{format_of(format).extension}")
        merged.write_videofile(path, codec=encoder, logger=None)
        for clip in clips:
            clip.close()
        delivered.path = path
        for chunk in ctx.output:
            chunk.cleanup()
        ctx.output = [delivered]
        return ctx

    #####################################################
    #####################################################
    def _write_kwargs(self, delivered, plan, metadata) -> dict:
        encoder = pick_encoder(FFMPEG_BINARY, plan.encoders)
        params = ["-pix_fmt", plan.pix_fmt]
        for key, value in plan.options.get(encoder, {}).items():
            params += [f"-{key}", value]
        if format_of(plan.format).faststart:
            params += ["-movflags", "+faststart"]
        params += rate_args(plan, encoder)
        kwargs = {"codec": encoder, "ffmpeg_params": params}
        if metadata.audio is None:
            kwargs["audio"] = False
            return kwargs
        audio = plan.audio
        if audio and audio.encoders:
            traits = audio_codec_of(audio.codec or metadata.audio.codec)
            kwargs["audio_codec"] = pick_encoder(FFMPEG_BINARY, audio.encoders)
            kwargs["temp_audiofile"] = delivered.temp(suffix=f".{traits.extension}")
            if audio.bitrate:
                kwargs["audio_bitrate"] = str(audio.bitrate)
            if audio.sample_rate:
                kwargs["audio_fps"] = audio.sample_rate
        else:
            traits = audio_codec_of(metadata.audio.codec)
            kwargs["audio_codec"] = pick_encoder(FFMPEG_BINARY, traits.encoders)
            kwargs["temp_audiofile"] = delivered.temp(suffix=f".{traits.extension}")
        return kwargs
