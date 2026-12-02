# filetranscode

A pluggable, typed pipeline engine for file processing, not just video and photo. The core (`Node`, `Sequence`, `Branch`, a shared `Registry`) knows nothing about media; it's a generic tree of typed, named, swappable steps that anything can register into. Video and photo ship as the two builtin pipelines, each exposing probe/plan/export operations, but writing a new pipeline (audio, PDF, a spreadsheet transform, anything file-shaped) is the intended way to extend this library, not an afterthought.

## Install

```sh
pip install filetranscode                 # core: video via the ffmpeg binary, photo via pillow
pip install 'filetranscode[pyav]'         # adds the pyav video engine
pip install 'filetranscode[moviepy]'      # adds the moviepy video engine
pip install 'filetranscode[cli]'          # adds the web ui served by `filetranscode server start`
```

System requirements: the video pipeline shells out to `ffmpeg`/`ffprobe`. The photo pipeline is pillow (HEIF included), with `imagecodecs` (libultrahdr, libpng) for HDR; an `imagemagick` engine registers itself automatically when the `magick` binary is present.

## Use the builtin pipelines

```python
from filetranscode import PhotoPipeline, VideoPipeline

video = VideoPipeline()
metadata = await video.probe(input="clip.mov")
plan = await video.plan(input="clip.mov", config={"preset": "instagram_reel"})
await video.export(input="clip.mov", output="reel.mp4", config={"preset": "instagram_reel"})

photo = PhotoPipeline()
await photo.export(input="shot.heic", output="post.jpg", config={"preset": "instagram_photo"})
```

Planning also works from metadata alone, no file, no probe:

```python
from filetranscode.builtin.photo.models import PhotoMetadata

meta = PhotoMetadata(format="png", width=4000, height=3000, mode="RGBA", alpha=True, size=18_000_000)
plan = await photo.plan(metadata=meta, config={"preset": "instagram_photo"})
```

`plan` returns an `ExportPlan` (action, target format/codec, geometry, quality, reasons) or raises `UnsatisfiableError` with a plain explanation of which constraint cannot be met.

Instead of a preset, pass explicit constraints: `config={"photo_constraints": {"formats": ["jpeg"], "max_bytes": 5_000_000}}`. Filters (brightness, contrast, saturation, hue, grayscale, sepia, invert) and edits (crop, expand, fill, trim, speed, volume, background, still) ride along in the same config. `crop` keeps a free rectangle, `{"x1": 0.1, "y1": 0, "x2": 0.9, "y2": 0.75}`: its edges as fractions of the displayed width and height (after rotation and pixel aspect), snapped to even pixels for video. `expand` then puts empty space around the picture (what the crop keeps, or the whole media), `{"x1": 0, "y1": -0.5, "x2": 1, "y2": 1.5}`: its edges as fractions of the picture's width and height, x1 and y1 at most 0, x2 and y2 at least 1 (half the picture's height above and below it here), snapped to even pixels for video, and `fill` paints that space, `{"color": "#000000"}` by default. With `blur` (a fraction of the output's shorter side, its standard deviation) the fill is the picture itself scaled to cover the output (times `zoom`, placed by `x` and `y` like CSS object-position), blurred like CSS `blur()` over the color: Chromium's three box blurs, bit for bit on photos up to 100 px (checked against Chromium 156), within 1/255 above 135 px where Chromium blurs a downscaled copy and so does the library; on video exact under 9.3 px and within 2/255 above. A blurred photo fill needs the pillow engine. A color fill is not graded by the filters (a blurred one is the graded picture), and a video fill takes the color matrix and range the output is read with. Empty space needs the ffmpeg engine for video (pyav and moviepy refuse it). A photo's `background` is its own backdrop, under its transparent parts before it is placed; without one they show the fill (or, with no expand, white when the format has no transparency). The box they give, empty space included, must pass the aspect constraints (without either, the media's own shape must); the resolution limits then fit that box like any output.

HDR photos: a JPEG with a gain map libultrahdr reads (Ultra HDR or ISO 21496-1 metadata) and a PNG whose cICP chunk names PQ or HLG are probed as HDR. With `photo_constraints.hdr` set, a JPEG delivery keeps the gain map, laid out like the edited base (a PQ or HLG PNG becomes an Ultra HDR JPEG), and a PNG delivery keeps the PNG's own HDR pixels. Without it the delivery is SDR, PQ and HLG tone-mapped by libultrahdr. A gain map never becomes a PNG.

## CLI and web UI

Every public operation is also a command and a web page, for any pipeline, builtin or plugin:

```sh
filetranscode photo export --input shot.heic --output post.jpg --preset instagram_photo
filetranscode video probe --input clip.mov
filetranscode server start        # needs the cli extra
```

## Writing a plugin

A plugin is a normal Python package that imports `filetranscode` and registers things into the shared registry on import, then declares itself under the `filetranscode.plugins` entry point group so `import filetranscode` picks it up automatically. There is no special plugin base class or manifest format: registering a node is the whole interface.

The builtin pipelines never hold a fixed reference to the thing they call. A `Branch` looks its child up by name at call time, so a plugin adding an entry to that branch after the pipeline is already built and running takes effect on the very next call, with zero changes to any builtin file. That one mechanism covers every extension point:

- **A new engine** for an existing pipeline: register a `Node` under `"video.engine.<name>"` and it shows up as a CLI/API/UI engine choice immediately.
- **A new codec, format, or preset**: extend the relevant `Branch` or data dict the same way.
- **A new resolver**: pipelines resolve their `input`/`output` role by URL scheme through a `Branch`, so a plugin can add e.g. `s3://` support to `video.resolve` and `video.output` without the pipeline knowing S3 exists. See [filetranscode-s3](https://github.com/oktylab/filetranscode-s3) for a real example.
- **A whole new pipeline**: subclass `Pipeline`, decorate its methods with `@node`/`@engine_node`, and it gets probe/plan/export style operations, a CLI group, an HTTP API, and a web form for free, the same machinery video and photo use.

```python
from filetranscode.registry import registry
from filetranscode.builtin.toolkit.input_resolve import InputData, InputResolver

class MyResolver(InputResolver):
    accepts = str
    async def __call__(self, ctx):
        ctx.input = [InputData(raw_bytes=fetch_it(ctx.params.input))]
        return ctx

registry.get("photo.resolve").add("myscheme", MyResolver())
```

```toml
[project.entry-points."filetranscode.plugins"]
myplugin = "my_plugin_package"
```

## License

MIT
