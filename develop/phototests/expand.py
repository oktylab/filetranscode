"""Expand battery: a crop keeps its part of the photo as the picture, an expand puts empty space around that picture,
which the fill paints, and the box they give is the output's shape. Every input is built here at 320x240 and exported
to PNG unless the case is about the format, so the pixels compare exactly.

Run: .venv/bin/python develop/phototests/expand.py
"""
import asyncio
import io
import sys

import numpy as np
from PIL import Image

from filetranscode import PhotoPipeline
from filetranscode.builtin.toolkit.output_resolve import AsBytes

PASSED = []
FAILED = []

# a quarter of the picture's width on each side, half its height above and below: 320x240 becomes 480x480
EXPAND = {"x1": -0.25, "y1": -0.5, "x2": 1.25, "y2": 1.5}


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(f"{name}{': ' + detail if detail and not condition else ''}")
    print(("  ok " if condition else "  FAIL ") + name + (f": {detail}" if detail else ""))


def png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


async def main_async() -> None:
    pipe = PhotoPipeline()

    print("== the picture lands where the box puts it on the fill color")
    picture = Image.new("RGB", (320, 240), (0, 200, 0))
    for left in range(0, 320, 32):
        picture.paste((0, 0, 255), (left, 0, left + 8, 240))
    exported = await pipe.export(input=png(picture), output=AsBytes(), config={"photo_constraints": {"formats": ["png"]}, "edits": {"expand": EXPAND, "fill": {"color": "#ff0000"}}})
    pixels = np.asarray(Image.open(io.BytesIO(exported)).convert("RGB"))
    check("box size", pixels.shape == (480, 480, 3), str(pixels.shape))
    if pixels.shape == (480, 480, 3):
        check("picture placed exactly", (pixels[120:360, 80:400] == np.asarray(picture)).all())
        for row, column in ((119, 79), (240, 400), (360, 240), (0, 0)):
            check(f"fill at {row},{column}", tuple(pixels[row, column]) == (255, 0, 0), str(pixels[row, column].tolist()))

    print("== a crop then an expand puts the empty space past the cropped edges")
    # the right half of the picture, with half its width of empty space on its left, where the media's left half was
    picture = Image.new("RGB", (320, 240), (0, 200, 0))
    picture.paste((0, 0, 255), (160, 0, 320, 240))
    config = {"photo_constraints": {"formats": ["png"]}, "edits": {"crop": {"x1": 0.5, "y1": 0, "x2": 1, "y2": 1}, "expand": {"x1": -0.5, "y1": 0, "x2": 1, "y2": 1}, "fill": {"color": "#ff0000"}}}
    exported = await pipe.export(input=png(picture), output=AsBytes(), config=config)
    pixels = np.asarray(Image.open(io.BytesIO(exported)).convert("RGB"))
    check("box size", pixels.shape == (240, 240, 3), str(pixels.shape))
    check("fill left of the kept half", pixels.shape == (240, 240, 3) and (pixels[:, :80] == (255, 0, 0)).all() and (pixels[:, 80:] == (0, 0, 255)).all())

    print("== a transparent picture shows the fill through its transparent parts")
    # as CSS draws an image over what lies behind it; the output is opaque, so a transparent webp going where only jpeg
    # and png are allowed goes to jpeg rather than to png for a transparency it no longer has
    picture = Image.new("RGBA", (320, 240), (0, 0, 255, 0))
    picture.paste((0, 0, 255, 255), (80, 60, 240, 180))
    webp = io.BytesIO()
    picture.save(webp, format="WEBP", lossless=True)
    config = {"photo_constraints": {"formats": ["jpeg", "png"]}, "edits": {"expand": EXPAND, "fill": {"color": "#ffff00"}}}
    plan = await pipe.plan(input=webp.getvalue(), config=config)
    exported = await pipe.export(input=png(picture), output=AsBytes(), config={**config, "photo_constraints": {"formats": ["png"]}})
    pixels = np.asarray(Image.open(io.BytesIO(exported)).convert("RGBA"))
    check("an opaque result goes to jpeg", plan.format == "jpeg", plan.format)
    check("fill in the empty space and behind the transparent parts", tuple(pixels[5, 5]) == (255, 255, 0, 255) and tuple(pixels[155, 105]) == (255, 255, 0, 255),
          f"{pixels[5, 5].tolist()} {pixels[155, 105].tolist()}")
    check("the opaque part stays", tuple(pixels[240, 240]) == (0, 0, 255, 255), str(pixels[240, 240].tolist()))

    print("== a transparent picture shows its backdrop or else the fill")
    # background is the picture's own backdrop, drawn under it before it is placed; without one its transparent parts show
    # the fill, never the white a jpeg would otherwise need; a half transparent blue mixes half and half with either
    picture = Image.new("RGBA", (320, 240), (0, 0, 0, 0))
    picture.paste((0, 0, 255, 255), (80, 60, 240, 180))
    picture.paste((0, 0, 255, 128), (240, 60, 272, 180))
    for label, background, inside, half in (("its backdrop", "#ff0000", (255, 0, 0), (127, 0, 128)), ("the fill", None, (0, 255, 0), (0, 127, 128))):
        edits = {"expand": {"x1": 0, "y1": -0.25, "x2": 1, "y2": 1.25}, "fill": {"color": "#00ff00"}, **({"background": background} if background else {})}
        exported = await pipe.export(input=png(picture), output=AsBytes(), config={"photo_constraints": {"formats": ["png"] if background else ["jpeg"]}, "edits": edits})
        pixels = np.asarray(Image.open(io.BytesIO(exported)).convert("RGB")).astype(int)
        check(f"{label} box size", pixels.shape == (360, 320, 3), str(pixels.shape))
        if pixels.shape == (360, 320, 3):
            check(f"{label} behind the transparent part", np.abs(pixels[95, 20] - inside).max() <= 2, str(pixels[95, 20].tolist()))
            check(f"{label} mixed half and half", np.abs(pixels[180, 256] - half).max() <= 2, str(pixels[180, 256].tolist()))
            check(f"{label} fill in the empty space", np.abs(pixels[5, 160] - (0, 255, 0)).max() <= 2, str(pixels[5, 160].tolist()))


def main() -> int:
    asyncio.run(main_async())
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAIL", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
