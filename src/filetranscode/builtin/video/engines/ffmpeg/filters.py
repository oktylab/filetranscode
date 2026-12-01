from fractions import Fraction

from ...css import MAX_SIGMA, avfilter_stages, css_blur_kernel, css_blur_window, source_matrix
from ...models import atempo_factors, resamples


###########################################################################################################
###########################################################################################################
def video_filters(plan, metadata) -> list[str]:
    steps = []
    if metadata.sar != 1.0:
        steps += [f"scale={metadata.width}:{metadata.height}", "setsar=1"]
    if plan.crop:
        steps.append(f"crop={plan.crop.width}:{plan.crop.height}:{plan.crop.x}:{plan.crop.y}")
    base = (plan.crop.width, plan.crop.height) if plan.crop else (metadata.width, metadata.height)
    x, y, width, height = plan.place.rect(plan.width, plan.height, 2) if plan.place else (0, 0, plan.width, plan.height)
    if (width, height) != base:
        # the sizes here are square pixel ones; scale keeps the shape of a frame whose rounding nudges its aspect by giving
        # its pixels another shape (a background scaled to cover came out 43696:43695, which concat with a cover refuses)
        steps += [f"scale={width}:{height}", "setsar=1"]
    if plan.speed != 1.0:
        steps.append(f"setpts=PTS/{plan.speed:g}")
    if resamples(plan):
        # an exact rate (60000/1001, not the 59.9401 :g prints), so every fanout chunk gets the same time base
        rate = Fraction(plan.fps).limit_denominator(1001)
        if plan.frames is None:
            steps.append(f"fps={rate}")
        else:
            # a fanout chunk takes its share of the whole output's grid: the grid's phase at its start, then exactly its
            # frame count. Its file ends at its last frame, short of the next chunk's start, so the last frame is passed
            # on at the end instead of rounded away, and cloned until the count is reached (a variable rate gap there
            # can span several grid points)
            steps += [f"fps={rate}:start_time={plan.first_frame_at:.6f}:eof_action=pass", "tpad=stop_mode=clone:stop=-1", f"trim=end_frame={plan.frames}", "setpts=PTS-STARTPTS"]
    stages = avfilter_stages(plan.color, plan.height, plan.pix_fmt, metadata)
    steps += [f"{name}={escape(args)}" for name, args in stages]
    if plan.place:
        steps += _fill(plan, metadata, (x, y, width, height), graded=bool(stages))
    return steps


def _fill(plan, metadata, picture: tuple[int, int, int, int], graded: bool) -> list[str]:
    """The output frame painted by the fill with the picture at its place. pad converts the color with the frames' own
    matrix and range tags, untagged frames as BT.601 limited range, while players read an untagged output by its height
    (BT.709 above 576 lines): an untagged 1080p red came out as 81/90/240, BT.601's, instead of BT.709's 63/102/240. So
    untagged frames take the tags the output is read with first; graded frames already carry them (avfilter_stages)."""
    tags = []
    if not graded and metadata.color_space is None:
        tags.append(f"colorspace={'bt709' if plan.height > 576 else 'bt470bg'}")
    if not graded and metadata.color_range is None:
        tags.append(f"range={'pc' if (metadata.pix_fmt or '').startswith('yuvj') else 'tv'}")
    steps = [f"setparams={':'.join(tags)}"] if tags else []
    x, y, width, height = picture
    color = f"0x{plan.fill.color[1:]}"
    if plan.fill.blur is None:
        return [*steps, f"pad={plan.width}:{plan.height}:{x}:{y}:color={color}"]
    # the blurred picture, as CSS draws a blurred element over what lies behind it: the picture scaled to cover the output
    # (times zoom) and placed (FillPlan.background), its part within the blur's reach of the output on a transparent canvas
    # that much wider on every side (black here: premultiplied, transparent is zero), blurred like Chromium (_css_blur) in
    # R'G'B' (a blur of the 4:2:0 planes blurs the color twice as much), then drawn over the color with Skia's formula,
    # min(255, s + ((color * (256 - a)) >> 8)), whose term needs a, the element's own blurred outline (zero for black).
    # Above MAX_SIGMA, as Skia, all of it at MAX_SIGMA / sigma of the size, blurred at MAX_SIGMA, then scaled back up
    wide, tall, left, top, sigma = plan.fill.background((width, height), (plan.width, plan.height))
    scale = min(1.0, MAX_SIGMA / sigma)
    blur, reach = _css_blur(sigma * scale)
    low = (max(1, round(plan.width * scale)), max(1, round(plan.height * scale)))
    wide, tall, left, top = max(1, round(wide * scale)), max(1, round(tall * scale)), round(left * scale) + reach, round(top * scale) + reach
    canvas = (low[0] + 2 * reach, low[1] + 2 * reach)
    x0, y0, x1, y1 = max(0, -left), max(0, -top), min(wide, canvas[0] - left), min(tall, canvas[1] - top)
    placed = f"scale={wide}:{tall},setsar=1,crop={x1 - x0}:{y1 - y0}:{x0}:{y0},pad={canvas[0]}:{canvas[1]}:{left + x0}:{top + y0}:color=black"
    cut = f"crop={low[0]}:{low[1]}:{reach}:{reach}"
    if scale < 1:
        cut += f",scale={plan.width}:{plan.height}:flags=bilinear,setsar=1"
    matrix, range_, pix_fmt = _frames(plan, metadata, graded)
    to_rgb = f"scale=in_color_matrix={matrix}:in_range={range_}:flags=accurate_rnd+full_chroma_int,format=gbrp"
    to_yuv = f"scale=out_color_matrix={matrix}:out_range={range_}:flags=accurate_rnd+full_chroma_int,format={pix_fmt}"
    color = tuple(int(plan.fill.color[index:index + 2], 16) for index in (1, 3, 5))
    background = f"[fill_background]{to_rgb},{placed},{blur},{cut}"
    if color == (0, 0, 0):
        graph = f"split[fill_picture][fill_background];{background},{to_yuv}[fill_blurred]"
    else:
        term = ":".join(f"{channel}='trunc({value}*(256-val)/256)'" for channel, value in zip("rgb", color))
        # the outline converts with its own scale like the background: a bare format=gbrp after split makes ffmpeg convert
        # the frames before split, so the picture went through RGB and back with the wrong matrix (10 of 255 off on average)
        outline = f"[fill_outline]{to_rgb},lutrgb=r=255:g=255:b=255,{placed},{blur},{cut},lutrgb={term}[fill_term]"
        graph = (f"split=3[fill_picture][fill_background][fill_outline];{background}[fill_blur];{outline};"
                 f"[fill_blur][fill_term]blend=all_mode=addition,{to_yuv}[fill_blurred]")
    return [*steps, f"{graph};[fill_blurred][fill_picture]overlay={x}:{y}"]


def _frames(plan, metadata, graded: bool) -> tuple[str, str, str]:
    # the matrix, range and pixel format the picture's frames are in at the fill: graded ones as avfilter_stages leaves them
    if graded:
        return ("bt709" if plan.height > 576 else "bt601"), "tv", plan.pix_fmt
    full = metadata.color_range == "pc" or (metadata.color_range is None and (metadata.pix_fmt or "").startswith("yuvj"))
    return source_matrix(metadata, metadata.height), ("pc" if full else "tv"), (metadata.pix_fmt or plan.pix_fmt)


def _css_blur(sigma: float) -> tuple[str, int]:
    """CSS blur(sigma) on gbrp frames, and how far past the output it reads. Chromium blurs with three box blurs summed exactly
    and divided once per axis (Skia, see the photo css.css_blur): convolution reproduces that bit for bit with the whole
    kernel in one pass per axis, for kernels up to its 49 taps (sigma under 9.31 px), its rounding matched by a bias
    (through a negate when the bias is negative). A wider kernel has no exact stock filter: boxblur's passes of the same
    boxes round each pass, within 1 to 2 of 255 of Chromium (measured, sigma 12 to 64)."""
    d = css_blur_window(sigma)
    if d <= 1:
        return "null", 0
    kernel, divisor = css_blur_kernel(d)
    if len(kernel) <= 49:
        factor = int(round((1.0 / divisor) * (1 << 32)))
        bias = (((divisor + 1) >> 1) - (1 if factor * divisor < (1 << 32) else 0) + 0.5) / divisor - 0.5
        taps = " ".join(map(str, kernel))

        def axis(mode: str) -> str:
            planes = ":".join(f"{plane}m='{taps}':{plane}rdiv={1.0 / divisor:.12g}:{plane}bias={abs(bias):.12g}:{plane}mode={mode}" for plane in range(3))
            return f"negate,convolution={planes},negate" if bias < 0 else f"convolution={planes}"

        return f"{axis('row')},{axis('column')}", len(kernel) // 2
    # the reach is the passes' radii summed: past it the canvas is black, so the edges boxblur mirrors never reach the output
    if d % 2:
        r = (d - 1) // 2
        return f"boxblur=lr={r}:lp=3:cr={r}:cp=3:ar={r}:ap=3", 3 * r
    a, b = (d - 2) // 2, d // 2
    return f"boxblur=lr={a}:lp=1:cr={a}:cp=1:ar={a}:ap=1,boxblur=lr={b}:lp=2:cr={b}:cp=2:ar={b}:ap=2", a + 2 * b


###########################################################################################################
###########################################################################################################
def output_fps(plan, metadata) -> float:
    return plan.fps or metadata.fps or 30.0


def frame_image_graph(plan, metadata, filters: list[str]) -> str:
    """The video filters, then the image (input 1, frame_image_frames frames each lasting one output frame) swapped in
    for the first or last that many frames. The last ones are dropped without knowing when the video ends: a copy that
    many frames ahead, shrunk to an invisible 2x2 overlay, runs out that many frames early and overlay=shortest stops
    the video there."""
    image = (f"[1:v]trim=end_frame={plan.frame_image_frames},scale={plan.width}:{plan.height}:force_original_aspect_ratio=increase,"
             f"crop={plan.width}:{plan.height},setsar=1,format={plan.pix_fmt},setpts=PTS-STARTPTS[image]")
    video = f"[0:v]{','.join(filters) or 'null'},setpts=PTS-STARTPTS"
    if plan.trim_end is not None:
        # the output's -t cut, made inside the graph so the swapped frame is the last one -t keeps
        video += f",trim=end={(plan.trim_end - (plan.trim_start or 0)) / plan.speed:.6f}"
    frames = plan.frame_image_frames
    if plan.frame_image_at == "first":
        return f"{video},trim=start_frame={frames},setpts=PTS-STARTPTS[rest];{image};[image][rest]concat=n=2:v=1:a=0[video]"
    return (f"{video},split[full][ahead];"
            f"[ahead]trim=start_frame={frames},setpts=PTS-STARTPTS,scale=2:2,format=yuva420p,colorchannelmixer=aa=0[mask];"
            f"[full][mask]overlay=shortest=1:format=auto[rest];{image};[rest][image]concat=n=2:v=1:a=0[video]")


###########################################################################################################
###########################################################################################################
def escape(args: str) -> str:
    return args.replace(",", "\\,")


###########################################################################################################
###########################################################################################################
def audio_filters(plan) -> list[str]:
    steps = []
    if plan.volume != 1.0:
        steps.append(f"volume={plan.volume:g}")
    if plan.speed != 1.0:
        steps += [f"atempo={factor:g}" for factor in atempo_factors(plan.speed)]
    return steps
