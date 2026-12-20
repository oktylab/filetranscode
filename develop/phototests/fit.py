"""Size limit battery: under max_bytes a lossy export gets the highest quality that fits, picked from measured sizes, on
the content the size estimate overshoots most. The input is built here at 320x240.

Run: .venv/bin/python develop/phototests/fit.py <workdir>
"""
import asyncio
import os
import sys
import tempfile

import numpy as np
from PIL import Image

from filetranscode import PhotoPipeline

PASSED = []
FAILED = []


def check(name: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(f"{name}{': ' + detail if detail and not condition else ''}")
    print(("  ok " if condition else "  FAIL ") + name + (f": {detail}" if detail else ""))


def smooth_jpeg(path: str) -> None:
    # smooth gradients with a little grain, like a phone photo: the content the size estimate overshoots most
    y, x = np.mgrid[0:240, 0:320]
    base = np.stack([x / 320 * 255, y / 240 * 255, (x + y) / 560 * 255], axis=-1)
    pixels = np.clip(base + np.random.default_rng(7).normal(0, 3, base.shape), 0, 255).astype(np.uint8)
    Image.fromarray(pixels).save(path, format="JPEG", quality=95)


async def main_async(workdir: str) -> None:
    pipe = PhotoPipeline()

    print("== a size limit gets the highest quality that fits from measured sizes")
    source, free, tight = (os.path.join(workdir, name) for name in ("smooth.jpg", "free.jpg", "tight.jpg"))
    smooth_jpeg(source)
    # the 1:1 crop keeps the middle 240 of the 320 columns
    edits = {"crop": {"x1": 0.125, "y1": 0, "x2": 0.875, "y2": 1}}
    await pipe.export(input=source, output=free, config={"photo_constraints": {"formats": ["jpeg"]}, "edits": edits})
    limit = int(os.path.getsize(free) * 0.6)
    await pipe.export(input=source, output=tight, config={"photo_constraints": {"formats": ["jpeg"], "max_bytes": limit}, "edits": edits})
    landed = os.path.getsize(tight)
    # a quality picked from the estimate alone fills a fraction of the limit
    check("fills the limit without passing it", limit * 0.9 < landed <= limit, f"{landed} of {limit} bytes")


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
