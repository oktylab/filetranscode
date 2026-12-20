"""Expand battery: the empty space an expand puts around a video's picture, on the ffmpeg engine (pyav and moviepy refuse
it). A preset fits the expanded box, not the clip; the fill takes the color matrix players read the output with; a
chunked export lays every chunk out like the single pass.

Clips are generated locally (testsrc2), nothing is downloaded, each as small as its case allows: 320x180 for the plan;
720p and three frames for the fill, an untagged HD output players read as BT.709; 640x360 for the chunks, since
at 320x180 their own encode noise (a mean difference of 1.16 on the last frame) is over the case's limit of 1.

Run: .venv/bin/python develop/videotests/expand.py <workdir>
"""
import asyncio
import os
import subprocess
import sys

import numpy as np

from filetranscode import VideoPipeline
from filetranscode.exceptions import UnsatisfiableError

PASSED = []
FAILED = []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(f"{name}{': ' + detail if detail and not condition else ''}")
    print(("  ok " if condition else "  FAIL ") + name + (f": {detail}" if detail else ""))


def sh(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=True)


def clip(path: str, size: str, seconds: float) -> str:
    # a keyframe every half second, so a chunked export can cut on them
    if not os.path.exists(path):
        sh(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30:duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
            "-g", "15", "-pix_fmt", "yuv420p", path])
    return path


def yuv(path: str, index: int = 0) -> np.ndarray:
    width, height = (int(value) for value in sh(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height", "-of", "csv=p=0", path]).stdout.strip().split(","))
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", f"select=eq(n\\,{index})", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "yuv444p", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(3, height, width)


async def main_async(workdir: str) -> None:
    pipe = VideoPipeline()

    print("== a preset fits the expanded box to its size and shape")
    # a 320x180 clip expanded to 9:16 under tiktok's preset: the box keeps the clip's whole width, scaled up to the preset's
    # 360 pixel minimum (the clip's 180 rows land on 202.5, snapped to 202)
    source = clip(os.path.join(workdir, "small.mp4"), "320x180", 3)
    e = (320 * 16 / 9 / 180 - 1) / 2
    plan = await pipe.plan(input=source, config={"preset": "tiktok_video", "edits": {"expand": {"x1": 0, "y1": -e, "x2": 1, "y2": 1 + e}, "fill": {"color": "#000000", "blur": 0.05}}})
    check("box size, no crop", (plan.width, plan.height, plan.crop) == (360, 640, None), f"{plan.width}x{plan.height} crop {plan.crop}")
    placed = plan.place.rect(plan.width, plan.height, 2)
    check("picture in the middle", placed == (0, 218, 360, 202), str(placed))
    try:
        await pipe.plan(input=source, config={"preset": "facebook_reel", "edits": {"expand": {"x1": -0.1, "y1": 0, "x2": 1.1, "y2": 1}}})
        check("a box outside the preset's shapes refused", False, "no error raised")
    except UnsatisfiableError as error:
        check("a box outside the preset's shapes refused", "expand 384x180 is not allowed" in str(error), str(error))

    print("== a video fill takes the matrix players read an untagged output with")
    # an untagged 720p source: players read the output as BT.709, whose red is 63/102/240 (BT.601's is 81/90/240)
    source = clip(os.path.join(workdir, "hd.mp4"), "1280x720", 0.1)
    out = os.path.join(workdir, "hd_filled.mp4")
    await pipe.export(input=source, output=out, config={"edits": {"expand": {"x1": -0.25, "y1": 0, "x2": 1.25, "y2": 1}, "fill": {"color": "#ff0000"}}})
    filled, before = yuv(out), yuv(source)
    check("box size", filled.shape == (3, 720, 1920), str(filled.shape))
    if filled.shape == (3, 720, 1920):
        check("bt.709 red on both sides", tuple(filled[:, 360, 100]) == (63, 102, 240) and tuple(filled[:, 360, 1820]) == (63, 102, 240),
              f"{filled[:, 360, 100].tolist()} {filled[:, 360, 1820].tolist()}")
        difference = np.abs(filled[0, :, 320:1600].astype(int) - before[0].astype(int)).mean()
        check("the picture in between", difference < 1, f"{difference:.3f}")

    print("== a chunked export lays every chunk out like the single pass")
    source = clip(os.path.join(workdir, "chunks.mp4"), "640x360", 2)
    config = {"video_constraints": {"codecs": ["h264"]}, "edits": {"crop": {"x1": 0.1, "y1": 0, "x2": 0.9, "y2": 1}, "expand": {"x1": -0.25, "y1": -0.1, "x2": 1.1, "y2": 1.2},
                                                                   "fill": {"color": "#2050a0", "blur": 0.05}, "trim_start": 0.5}}
    single, chunked = os.path.join(workdir, "chunks_single.mp4"), os.path.join(workdir, "chunks_fanout.mp4")
    await pipe.export(input=source, output=single, config=config)
    await pipe.fanout(input=source, output=chunked, config=config, chunk_seconds=0.5)
    # the first frame and the last of the 45 the trim leaves
    for index in (0, 44):
        one, many = yuv(single, index), yuv(chunked, index)
        check(f"frame {index} same size", one.shape == many.shape, f"{one.shape} vs {many.shape}")
        if one.shape == many.shape:
            difference = np.abs(one.astype(int) - many.astype(int)).mean()
            check(f"frame {index} same layout", difference < 1, f"{difference:.3f}")


def main() -> int:
    workdir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.getcwd(), "videotests_expand")
    os.makedirs(workdir, exist_ok=True)
    asyncio.run(main_async(workdir))
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    for failure in FAILED:
        print("  FAIL", failure)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
