"""HDR battery: gain map JPEGs (iPhone MPO, Ultra HDR, Apple's pre ISO 21496-1 XMP) and PQ PNGs, kept or dropped as
photo_constraints.hdr says, the gain map laid out like the edited base. Every input is built here at 320x240 or less,
decoded back with libultrahdr and libpng to compare light, not only pixels.

Run: .venv/bin/python develop/phototests/hdr.py <workdir>
"""
import asyncio
import io
import os
import sys
import tempfile

import imagecodecs
import numpy as np
from PIL import Image, ImageCms

from filetranscode import PhotoPipeline

PASSED = []
FAILED = []

# the presets of the platforms crosspost posts photos to, each taking a JPEG
PHOTO_PRESETS = ["facebook_photo", "instagram_photo", "linkedin_photo", "pinterest_photo", "threads_photo", "tiktok_photo", "twitter_photo"]


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(f"{name}{': ' + detail if detail and not condition else ''}")
    print(("  ok " if condition else "  FAIL ") + name + (f": {detail}" if detail else ""))


def iphone_mpo(path: str) -> None:
    # iPhone JPEGs carry their HDR gain map as a second MPO image, which pillow reports as is_animated
    photo, gain_map = Image.new("RGB", (320, 240), "orange"), Image.new("L", (80, 60), 128)
    photo.save(path, format="MPO", save_all=True, append_images=[gain_map])


def ultra_hdr_jpeg(path: str, orientation: int) -> None:
    # linear light, 1.0 is SDR white: the left third of the stored pixels glows at 4x, the rest sits at 0.5x
    hdr = np.full((240, 320, 4), 0.5, dtype=np.float16)
    hdr[:, :107, :3], hdr[..., 3] = 4.0, 1.0
    base, gain_map, settings = imagecodecs.ultrahdr_decode_jpeg(imagecodecs.ultrahdr_encode(hdr, gamut=imagecodecs.ULTRAHDR.CG.BT_709))
    exif = Image.Exif()
    exif[0x0112] = orientation
    tagged = io.BytesIO()
    with Image.open(io.BytesIO(base)) as opened:
        opened.save(tagged, format="JPEG", quality=95, exif=exif, icc_profile=opened.info.get("icc_profile"))
    with open(path, "wb") as handle:
        handle.write(imagecodecs.ultrahdr_encode_jpeg(tagged.getvalue(), gain_map, **settings))


def pq_png(path: str) -> np.ndarray:
    # 16-bit BT.2020 PQ: a ramp from black to a 1000 nit white
    ramp = np.repeat(np.tile(np.linspace(0, 0.75, 320), (160, 1))[..., None], 3, axis=2)
    pixels = np.round(ramp * 65535).astype(np.uint16)
    with open(path, "wb") as handle:
        handle.write(imagecodecs.png_encode(pixels, primaries=9, transfer=16))
    return pixels


def pre_iso_iphone_jpeg(path: str) -> None:
    # an iPhone gain map from before ISO 21496-1: described only by Apple's HDRGainMap XMP and carrying no ICC profile;
    # libultrahdr reads a headroom of 2 as 2 stops, so the left half of this gray photo glows at 4x
    xmp = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:apdi="http://ns.apple.com/pixeldatainfo/1.0/" xmlns:HDRGainMap="http://ns.apple.com/HDRGainMap/1.0/">'
        "<apdi:AuxiliaryImageType>urn:com:apple:photo:2020:aux:hdrgainmap</apdi:AuxiliaryImageType>"
        "<HDRGainMap:HDRGainMapVersion>131072</HDRGainMap:HDRGainMapVersion><HDRGainMap:HDRGainMapHeadroom>2.0</HDRGainMap:HDRGainMapHeadroom>"
        "</rdf:Description></rdf:RDF></x:xmpmeta>"
    )
    photo, gain_map = Image.new("RGB", (320, 240), (128, 128, 128)), Image.new("L", (160, 120), 0)
    gain_map.paste(255, (0, 0, 80, 120))
    # an appended MPO frame takes the primary's save options unless its own encoderinfo overrides them
    gain_map.encoderinfo = {"xmp": xmp.encode(), "icc_profile": None}
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    photo.save(path, format="MPO", save_all=True, append_images=[gain_map], icc_profile=srgb)


async def main_async(workdir: str) -> None:
    pipe = PhotoPipeline()

    print("== an iphone mpo exports as one jpeg under every platform preset")
    source = os.path.join(workdir, "iphone.jpg")
    iphone_mpo(source)
    for preset in PHOTO_PRESETS:
        out = os.path.join(workdir, f"iphone_{preset}.jpg")
        # the 4:5 crop crosspost sends for a 4:5 aspect: the middle 192 of the 320 columns
        await pipe.export(input=source, output=out, config={"preset": preset, "edits": {"crop": {"x1": 0.2, "y1": 0, "x2": 0.8, "y2": 1}}})
        with Image.open(out) as exported:
            got = (exported.format, getattr(exported, "n_frames", 1))
        check(f"{preset} one jpeg", got == ("JPEG", 1), str(got))

    print("== an ultra hdr jpeg keeps its gain map turned and cropped like the base")
    # orientation 6 turns the stored left edge to the top, so the glowing third is the top of the 240x320 upright picture;
    # the 4:5 crop keeps its rows 10 to 310
    source = os.path.join(workdir, "hdr_turned.jpg")
    ultra_hdr_jpeg(source, orientation=6)
    out = os.path.join(workdir, "hdr_turned_out.jpg")
    metadata = (await pipe.probe(input=source))[0]
    await pipe.export(input=source, output=out, config={"photo_constraints": {"formats": ["jpeg"], "hdr": True}, "edits": {"crop": {"x1": 0, "y1": 0.03125, "x2": 1, "y2": 0.96875}}})
    light = imagecodecs.ultrahdr_decode(open(out, "rb").read())[..., 1].astype(np.float32)
    check("probed as a gain map jpeg", (metadata.format, metadata.hdr) == ("jpeg", "gain_map"), f"{metadata.format} {metadata.hdr}")
    check("turned and cropped shape", light.shape == (300, 240), str(light.shape))
    check("the glow is on top", light[:60].mean() > 3.5 and light[150:].mean() < 0.6, f"top {light[:60].mean():.2f} bottom {light[150:].mean():.2f}")

    print("== without hdr an ultra hdr jpeg exports its sdr base only")
    # no edit and nothing over the limits: dropping the gain map alone must make it an encode, a copy would keep it
    source = os.path.join(workdir, "hdr.jpg")
    ultra_hdr_jpeg(source, orientation=1)
    out = os.path.join(workdir, "hdr_sdr.jpg")
    config = {"photo_constraints": {"formats": ["jpeg"], "hdr": False}}
    plan = await pipe.plan(input=source, config=config)
    await pipe.export(input=source, output=out, config=config)
    check("dropping the gain map is an encode", (plan.action, plan.reasons) == ("encode", ["gain_map"]), f"{plan.action} {plan.reasons}")
    check("no gain map left", not imagecodecs.ultrahdr_check(open(out, "rb").read()))

    print("== a pq png keeps its own pixels in a png and becomes ultra hdr in a jpeg")
    source = os.path.join(workdir, "pq.png")
    pixels = pq_png(source)
    as_png, as_jpeg = os.path.join(workdir, "pq_out.png"), os.path.join(workdir, "pq_out.jpg")
    # the 1:1 crop keeps the middle 160 of the 320 columns
    await pipe.export(input=source, output=as_png, config={"photo_constraints": {"formats": ["jpeg", "png"], "hdr": True}, "edits": {"crop": {"x1": 0.25, "y1": 0, "x2": 0.75, "y2": 1}}})
    await pipe.export(input=source, output=as_jpeg, config={"photo_constraints": {"formats": ["jpeg"], "hdr": True}})
    png = open(as_png, "rb").read()
    info = imagecodecs.png_info(png)
    got = (info["bitspersample"], int(info["primaries"]), int(info["transfer"]))
    check("png keeps 16-bit bt.2020 pq", got == (16, 9, 16), str(got))
    check("png keeps the cropped pixels exactly", np.array_equal(imagecodecs.png_decode(png), pixels[:, 80:240]))
    check("jpeg is ultra hdr", imagecodecs.ultrahdr_check(open(as_jpeg, "rb").read()))

    print("== without hdr a pq png is tone mapped to an sdr png")
    out = os.path.join(workdir, "pq_sdr.png")
    config = {"photo_constraints": {"formats": ["png"], "hdr": False}}
    plan = await pipe.plan(input=source, config=config)
    await pipe.export(input=source, output=out, config=config)
    exported = open(out, "rb").read()
    info, sdr = imagecodecs.png_info(exported), imagecodecs.png_decode(exported)
    check("tone map reason", plan.reasons == ["tonemap"], str(plan.reasons))
    check("8-bit untagged", (info["bitspersample"], int(info["transfer"] or 0)) == (8, 0), f"{info['bitspersample']} {info['transfer']}")
    # the 1000 nit end lands near SDR white, where the raw pq values read as sRGB would stop at 191
    check("black stays black, 1000 nits near white", sdr[:, :5].max() < 10 and sdr[:, -5:].min() > 220, f"{sdr[:, :5].max()} {sdr[:, -5:].min()}")

    print("== an iphone gain map from before iso 21496 keeps its hdr")
    source = os.path.join(workdir, "pre_iso.jpg")
    pre_iso_iphone_jpeg(source)
    out = os.path.join(workdir, "pre_iso_out.jpg")
    metadata = (await pipe.probe(input=source))[0]
    # the 4:5 crop keeps the middle 192 of the 320 columns, the gain map's edge falls on column 96
    await pipe.export(input=source, output=out, config={"photo_constraints": {"formats": ["jpeg"], "hdr": True}, "edits": {"crop": {"x1": 0.2, "y1": 0, "x2": 0.8, "y2": 1}}})
    before = imagecodecs.ultrahdr_decode(open(source, "rb").read())[:, 64:256, 1].astype(np.float32)
    light = imagecodecs.ultrahdr_decode(open(out, "rb").read())[..., 1].astype(np.float32)
    check("probed as a gain map jpeg", (metadata.format, metadata.hdr) == ("jpeg", "gain_map"), f"{metadata.format} {metadata.hdr}")
    check("cropped shape", light.shape == before.shape, f"{light.shape} vs {before.shape}")
    check("the source glows on its left", before[:, :75].mean() > 3.5 * before[:, 125:].mean(), f"{before[:, :75].mean():.2f} vs {before[:, 125:].mean():.2f}")
    if light.shape == before.shape:
        for columns in (slice(0, 75), slice(125, 192)):
            ratio = light[:, columns].mean() / before[:, columns].mean()
            check(f"columns {columns.start}-{columns.stop} keep their light", abs(ratio - 1) < 0.02, f"{ratio:.4f}")

    print("== the empty space of an ultra hdr jpeg has no boost")
    # the gain map takes the value meaning a gain of 1 there, which depends on its smallest and largest boost and gamma
    source = os.path.join(workdir, "hdr.jpg")
    out = os.path.join(workdir, "hdr_expanded.jpg")
    await pipe.export(input=source, output=out, config={"photo_constraints": {"formats": ["jpeg"], "hdr": True}, "edits": {"expand": {"x1": -0.5, "y1": 0, "x2": 1.5, "y2": 1}, "fill": {"color": "#808080"}}})
    exported = open(out, "rb").read()
    light = imagecodecs.ultrahdr_decode(exported)[..., 1].astype(np.float64)
    sdr = np.asarray(Image.open(io.BytesIO(exported)).convert("RGB"))[..., 1].astype(np.float64) / 255
    gain = light / np.maximum(np.where(sdr <= 0.04045, sdr / 12.92, ((sdr + 0.055) / 1.055) ** 2.4), 1e-4)
    width = light.shape[1]
    left, right, glow = gain[:, 10:width // 4 - 10].mean(), gain[:, -width // 4 + 10:-10].mean(), gain[:, width // 4 + 10:width // 4 + 60].mean()
    check("no boost in the empty space", abs(left - 1) < 0.02 and abs(right - 1) < 0.02, f"left {left:.4f} right {right:.4f}")
    check("the picture keeps its boost", glow > 3, f"{glow:.2f}")


def main() -> int:
    workdir = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp()
    os.makedirs(workdir, exist_ok=True)
    asyncio.run(main_async(workdir))
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAIL", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
