import io
import math
import struct

import imagecodecs
import numpy as np
from PIL import Image

from ...core.core import Node
from ..toolkit.input_resolve import InputData
from ..toolkit.output_resolve import OutputData
from .css import filled

GAIN_MAP = "gain_map"
ORIENTATION_TAG = 0x0112
# the table ImageOps.exif_transpose applies, so a gain map or HDR pixels turn exactly like the base the engine delivers
TRANSPOSES = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
# cICP codes (ITU-T H.273) of the HDR pngs read and written here: the transfers, and the primaries libultrahdr knows
PNG_TRANSFERS = {16: "pq", 18: "hlg"}
PNG_GAMUTS = {1: imagecodecs.ULTRAHDR.CG.BT_709, 9: imagecodecs.ULTRAHDR.CG.BT_2100, 12: imagecodecs.ULTRAHDR.CG.DISPLAY_P3}
UHDR_TRANSFERS = {"pq": imagecodecs.ULTRAHDR.CT.PQ, "hlg": imagecodecs.ULTRAHDR.CT.HLG}
PNG_RGB = 2


###########################################################################################################
###########################################################################################################
def png_cicp(stream) -> tuple[int, int, int] | None:
    """(color type, primaries, transfer) from the IHDR and cICP chunks, which come before the image data; read here so an SDR png
    never goes through a second decoder."""
    if stream.read(8) != b"\x89PNG\r\n\x1a\n":
        return None
    color_type = None
    while True:
        head = stream.read(8)
        if len(head) < 8:
            return None
        size, kind = struct.unpack(">I4s", head)
        if kind in (b"IDAT", b"IEND"):
            return None
        body = stream.read(size)
        stream.seek(4, io.SEEK_CUR)
        if kind == b"IHDR":
            color_type = body[9]
        elif kind == b"cICP":
            return color_type, body[0], body[1]


###########################################################################################################
###########################################################################################################
def hdr_of(data, format: str) -> str | None:
    if format == "jpeg":
        return GAIN_MAP if imagecodecs.ultrahdr_check(data.bytes_) else None
    if format == "png":
        found = png_cicp(data.stream)
        # an HDR png with alpha or in gray is out of reach of libultrahdr and stays an SDR source
        if found and found[0] == PNG_RGB and found[1] in PNG_GAMUTS and found[2] in PNG_TRANSFERS:
            return PNG_TRANSFERS[found[2]]
    return None


###########################################################################################################
###########################################################################################################
def _oriented(img: Image.Image, orientation: int) -> Image.Image:
    return img.transpose(TRANSPOSES[orientation]) if orientation in TRANSPOSES else img.copy()


def _laid_out(img: Image.Image, plan, scale_x: float, scale_y: float, fill: int = 0) -> Image.Image:
    """The plan's crop, size and place applied to an upright image covering the source at scale_x by scale_y of its pixels;
    the empty space a place leaves takes fill in every channel."""
    if plan.crop:
        crop = plan.crop
        img = img.crop((round(crop.x * scale_x), round(crop.y * scale_y), round((crop.x + crop.width) * scale_x), round((crop.y + crop.height) * scale_y)))
    width, height = max(1, round(plan.width * scale_x)), max(1, round(plan.height * scale_y))
    x, y, w, h = plan.place.rect(width, height) if plan.place else (0, 0, width, height)
    if img.size != (w, h):
        img = img.resize((w, h), Image.LANCZOS)
    if not plan.place:
        return img
    bands = len(img.getbands())
    return filled(img, plan.fill, (width, height), x, y, (fill,) * bands if bands > 1 else fill)


def _neutral(settings: dict) -> int:
    """The gain map value that leaves the base as it is (gain 1): it encodes t^gamma of the way from the smallest boost to
    the largest on a log2 scale (measured on libultrahdr: 0, 85 and 28 for min/max/gamma 1/4/1, 0.5/4/1 and 0.5/4/2)."""
    low, high = math.log2(settings["boostmin"]), math.log2(settings["boostmax"])
    t = min(max(-low / (high - low), 0.0), 1.0) if high > low else 0.0
    return round(255 * t ** settings["gainmap_gamma"])


def _channels(pixels: np.ndarray) -> list[Image.Image]:
    # 32-bit float images hold 16-bit values exactly and take every transpose, crop and resize
    return [Image.fromarray(pixels[..., channel].astype(np.float32)) for channel in range(pixels.shape[-1])]


def _stacked(channels: list[Image.Image], dtype) -> np.ndarray:
    return np.clip(np.round(np.stack([np.asarray(channel) for channel in channels], axis=-1)), 0, np.iinfo(dtype).max).astype(dtype)


###########################################################################################################
###########################################################################################################
class HdrSource(Node):
    """Turns a pq or hlg png into an Ultra HDR JPEG (libultrahdr tone-maps its SDR base and derives the gain map), so the engine
    edits a true SDR picture instead of pq or hlg values read as sRGB. The png stays behind it as input[1]."""

    async def __call__(self, ctx):
        metadata = ctx.metadata.before[0]
        if metadata.hdr not in UHDR_TRANSFERS:
            return ctx
        source = ctx.input[0]
        raw = source.bytes_
        _, primaries, _ = png_cicp(io.BytesIO(raw))
        pixels = imagecodecs.png_decode(raw)
        upright = _stacked([_oriented(channel, metadata.orientation) for channel in _channels(pixels)], pixels.dtype)
        ten = np.round(upright.astype(np.float32) * (1023 / np.iinfo(upright.dtype).max)).astype(np.uint32)
        packed = ten[..., 0] | (ten[..., 1] << 10) | (ten[..., 2] << 20) | (np.uint32(3) << 30)
        # the base is an intermediate the engine re-encodes, so it is kept at full quality
        uhdr = imagecodecs.ultrahdr_encode(packed, 100, transfer=UHDR_TRANSFERS[metadata.hdr], gamut=PNG_GAMUTS[primaries])
        ctx.input = [InputData(raw_bytes=uhdr), source]
        return ctx


###########################################################################################################
###########################################################################################################
class HdrOutput(Node):
    """Puts the source's HDR into what the engine delivered: next to a JPEG base, the source's gain map laid out like that base
    (libultrahdr writes the container); for a png, the source's own pq or hlg pixels laid out the same way."""

    async def __call__(self, ctx):
        if not ctx.plan.hdr:
            return ctx
        base = ctx.output.pop()
        data = self._png(ctx) if ctx.plan.format == "png" else self._jpeg(ctx, base.bytes_)
        base.cleanup()
        delivered = OutputData()
        with open(delivered.path, "wb") as sink:
            sink.write(data)
        ctx.output.append(delivered)
        return ctx

    #####################################################
    #####################################################
    def _jpeg(self, ctx, base: bytes) -> bytes:
        plan, metadata, source = ctx.plan, ctx.metadata.before[0], ctx.input[0].bytes_
        _, gain_map, settings = imagecodecs.ultrahdr_decode_jpeg(source)
        with Image.open(io.BytesIO(source)) as primary:
            orientation = int(primary.getexif().get(ORIENTATION_TAG, 1) or 1)
        with Image.open(io.BytesIO(gain_map)) as opened:
            # the gain map's ICC profile names the color space it applies in when that is the HDR image's (use_base_cg false);
            # a gain map without one (Apple's from before ISO 21496-1, which libultrahdr reports as use_base_cg false) applies in
            # the base's, and libultrahdr refuses to write use_base_cg false without that profile
            icc = opened.info.get("icc_profile")
            settings["use_base_cg"] = settings["use_base_cg"] or not icc
            img = _oriented(opened, orientation)
        img = _laid_out(img, plan, img.width / metadata.width, img.height / metadata.height, _neutral(settings))
        encoded = io.BytesIO()
        img.save(encoded, format="JPEG", quality=plan.quality.quality, icc_profile=icc)
        with Image.open(io.BytesIO(base)) as delivered:
            tagged = "icc_profile" in delivered.info
        # libultrahdr reads the base's gamut from its ICC profile; a base without one (converted to sRGB, or never tagged) is sRGB
        gamut = None if tagged else imagecodecs.ULTRAHDR.CG.BT_709
        return imagecodecs.ultrahdr_encode_jpeg(base, encoded.getvalue(), gamut=gamut, **settings)

    #####################################################
    #####################################################
    def _png(self, ctx) -> bytes:
        plan, metadata, raw = ctx.plan, ctx.metadata.before[0], ctx.input[1].bytes_
        _, primaries, transfer = png_cicp(io.BytesIO(raw))
        pixels = imagecodecs.png_decode(raw)
        channels = [_laid_out(_oriented(channel, metadata.orientation), plan, 1.0, 1.0) for channel in _channels(pixels)]
        return imagecodecs.png_encode(_stacked(channels, pixels.dtype), primaries=primaries, transfer=transfer)
