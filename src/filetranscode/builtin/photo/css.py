import math

import numpy as np
from PIL import Image, ImageColor

from .models import ColorPlan

LUMA = (0.213, 0.715, 0.072)
GRAY_LUMA = (0.2126, 0.7152, 0.0722)
SEPIA_FULL = ((0.393, 0.769, 0.189), (0.349, 0.686, 0.168), (0.272, 0.534, 0.131))
MIXER_LIMIT = 2.0

Matrix = tuple[tuple[float, float, float], ...]


###########################################################################################################
###########################################################################################################
def saturate_matrix(amount: float) -> Matrix:
    r, g, b = LUMA
    return (
        (r + (1 - r) * amount, g - g * amount, b - b * amount),
        (r - r * amount, g + (1 - g) * amount, b - b * amount),
        (r - r * amount, g - g * amount, b + (1 - b) * amount),
    )


def hue_matrix(degrees: float) -> Matrix:
    cos, sin = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return (
        (0.213 + cos * 0.787 - sin * 0.213, 0.715 - cos * 0.715 - sin * 0.715, 0.072 - cos * 0.072 + sin * 0.928),
        (0.213 - cos * 0.213 + sin * 0.143, 0.715 + cos * 0.285 + sin * 0.140, 0.072 - cos * 0.072 - sin * 0.283),
        (0.213 - cos * 0.213 - sin * 0.787, 0.715 - cos * 0.715 + sin * 0.715, 0.072 + cos * 0.928 + sin * 0.072),
    )


def grayscale_matrix(amount: float) -> Matrix:
    keep = 1 - min(amount, 1.0)
    r, g, b = GRAY_LUMA
    return (
        (r + (1 - r) * keep, g - g * keep, b - b * keep),
        (r - r * keep, g + (1 - g) * keep, b - b * keep),
        (r - r * keep, g - g * keep, b + (1 - b) * keep),
    )


def sepia_matrix(amount: float) -> Matrix:
    keep = 1 - min(amount, 1.0)
    identity = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    return tuple(
        tuple(full + (one - full) * keep for full, one in zip(full_row, identity_row))
        for full_row, identity_row in zip(SEPIA_FULL, identity)
    )


###########################################################################################################
###########################################################################################################
def stages(color: ColorPlan) -> list[tuple[str, object]]:
    ops: list[tuple[str, object]] = []
    if color.brightness != 1.0:
        ops.append(("lut", (color.brightness, 0.0)))
    if color.contrast != 1.0:
        ops.append(("lut", (color.contrast, 0.5 - 0.5 * color.contrast)))
    if color.saturation != 1.0:
        amount = color.saturation
        while amount > MIXER_LIMIT:
            ops.append(("mix", saturate_matrix(MIXER_LIMIT)))
            amount /= MIXER_LIMIT
        ops.append(("mix", saturate_matrix(amount)))
    if color.hue:
        ops.append(("mix", hue_matrix(color.hue)))
    if color.grayscale:
        ops.append(("mix", grayscale_matrix(color.grayscale)))
    if color.sepia:
        ops.append(("mix", sepia_matrix(color.sepia)))
    if color.invert:
        amount = min(color.invert, 1.0)
        ops.append(("lut", (1 - 2 * amount, amount)))
    return ops


###########################################################################################################
###########################################################################################################
def transform(color: ColorPlan):
    ops = stages(color)
    matrices = {index: np.array(value).T for index, (kind, value) in enumerate(ops) if kind == "mix"}

    def apply(frame: np.ndarray) -> np.ndarray:
        pixels = frame.astype(np.float64) / 255.0
        for index, (kind, value) in enumerate(ops):
            if kind == "lut":
                slope, intercept = value
                pixels = np.clip(pixels * slope + intercept, 0.0, 1.0)
            else:
                pixels = np.clip(pixels @ matrices[index], 0.0, 1.0)
        return (pixels * 255.0).round().astype(np.uint8)

    return apply


###########################################################################################################
###########################################################################################################
def filled(picture: Image.Image, fill, size: tuple[int, int], x: int, y: int, color) -> Image.Image:
    """The output painted by the fill with the picture drawn over it at x, y, as CSS draws an image over what lies behind it
    (its transparent parts show the fill). The fill is color (a color in the picture's mode), or with fill.blur the picture
    itself as FillPlan.background lays it out, blurred like CSS blur() over color: Chromium's blur of the element, transparent
    past its edges, drawn over what lies behind it (css_blur, over)."""
    behind = Image.new(picture.mode, size, color)
    if fill.blur:
        wide, tall, left, top, sigma = fill.background(picture.size, size)
        behind = _blurred_behind(picture.resize((wide, tall), Image.LANCZOS), size, round(left), round(top), sigma, color)
    behind.paste(picture, (x, y), picture if "A" in picture.getbands() else None)
    return behind


def _blurred_behind(element: Image.Image, size: tuple[int, int], left: int, top: int, sigma: float, color) -> Image.Image:
    # the element, premultiplied with Skia's SkMulDiv255Round, blurred over the output and drawn over the color
    bands = len(element.getbands())
    rgba = np.asarray(element.convert("RGBA") if bands > 1 else element.convert("L"), dtype=np.uint8)
    if rgba.ndim == 2:
        rgba = np.dstack([rgba, np.full(rgba.shape, 255, np.uint8)])
    product = rgba[..., :-1].astype(np.uint32) * rgba[..., -1:] + 128
    premultiplied = np.dstack([((product + (product >> 8)) >> 8).astype(np.uint8), rgba[..., -1:]])
    values = ImageColor.getrgb(color) if isinstance(color, str) else color if isinstance(color, (tuple, list)) else (color,)
    behind = css_blur(premultiplied, left, top, sigma, size, np.array(values, np.uint32)[:premultiplied.shape[2] - 1])
    if bands == 1:
        return Image.fromarray(behind[..., 0], mode=element.mode)
    return Image.fromarray(behind, mode="RGB").convert(element.mode)


# Skia's raster blur engine blurs at most this sigma; a larger one it blurs on a downscaled copy (SkBlurEngine.cpp,
# SkImageFilterTypes.cpp FilterResult::Builder::blur)
MAX_SIGMA = 135.0
# rows a box pass sums at once, so its 64-bit running sums stay a few MB whatever the image's size
STRIP = 256


def css_blur_window(sigma: float) -> int:
    """The box size of CSS blur(sigma) as Chromium computes it (Skia SkBlurEngine.h, in float32): floor(sigma*3*sqrt(2*pi)/4
    + 0.5), at least 1 (no blur)."""
    f = np.float32
    return max(1, int(math.floor(f(f(f(sigma) * f(3)) * np.sqrt(f(2) * f(np.pi))) / f(4) + f(0.5))))


def css_blur_boxes(d: int) -> tuple[list[tuple[int, int]], int]:
    """The three boxes (first and last tap offsets) and their product's divisor: three centred boxes of d for an odd d, for an
    even d two boxes of d shifted half a pixel either way and one of d + 1 (Filter Effects 1, feGaussianBlur; Skia)."""
    if d % 2:
        r = (d - 1) // 2
        return [(-r, r)] * 3, d ** 3
    h = d // 2
    return [(-h, h - 1), (-(h - 1), h), (-h, h)], d * d * (d + 1)


def css_blur(premultiplied: np.ndarray, left: int, top: int, sigma: float, size: tuple[int, int], color: np.ndarray) -> np.ndarray:
    """The output (size) showing premultiplied (HxWxC uint8, its last channel alpha) at left, top through CSS blur(sigma),
    transparent past its edges, drawn over the opaque color, as Chromium's software renderer draws it. Up to MAX_SIGMA that
    is Skia's ThreeBoxApproxPass: per axis, X then Y with the X result kept as 8 bits, the three boxes summed exactly and
    divided once with Skia's rounding, ((sum + (D+1)/2) * round(2^32/D)) >> 32, then drawn over the color (over); it matched
    Chromium 156 bit for bit from sigma 0.25 to 100 px. Above, Skia blurs a downscaled copy (_rescaled_blur)."""
    if sigma > MAX_SIGMA:
        return _rescaled_blur(premultiplied, left, top, sigma, size, color)
    d = css_blur_window(sigma)
    boxes, divisor = css_blur_boxes(d)
    reach = sum(max(-low, high) for low, high in boxes) if d > 1 else 0
    canvas = _placed(premultiplied, left, top, (-reach, -reach, size[0] + reach, size[1] + reach))
    if d > 1:
        blurred = np.empty((size[1], size[0], canvas.shape[2]), np.uint8)
        for channel in range(canvas.shape[2]):
            # X over the rows the Y pass reads, kept to the output's columns; then Y kept to the output's rows
            across = _box_pass(canvas[..., channel], boxes, divisor, reach, size[0])
            blurred[..., channel] = _box_pass(across.T, boxes, divisor, reach, size[1]).T
        canvas = blurred
    return over(canvas, color)


def _placed(image: np.ndarray, left: int, top: int, bounds: tuple[int, int, int, int]) -> np.ndarray:
    # the bounds (left, top, right, bottom) of a transparent plane with image drawn at left, top
    canvas = np.zeros((bounds[3] - bounds[1], bounds[2] - bounds[0], image.shape[2]), image.dtype)
    x0, y0, x1, y1 = max(left, bounds[0]), max(top, bounds[1]), min(left + image.shape[1], bounds[2]), min(top + image.shape[0], bounds[3])
    if x0 < x1 and y0 < y1:
        canvas[y0 - bounds[1]:y1 - bounds[1], x0 - bounds[0]:x1 - bounds[0]] = image[y0 - top:y1 - top, x0 - left:x1 - left]
    return canvas


def _box_pass(plane: np.ndarray, boxes, divisor: int, start: int, count: int) -> np.ndarray:
    """Each row of plane (2-D uint8) through the three boxes, zero past its ends, kept from column start for count columns."""
    factor, half = int(round((1.0 / divisor) * (1 << 32))), (divisor + 1) >> 1
    width = plane.shape[1]
    positions = np.arange(width)
    out = np.empty((plane.shape[0], count), np.uint8)
    for first in range(0, plane.shape[0], STRIP):
        sums = plane[first:first + STRIP].astype(np.int64)
        for low, high in boxes:
            running = np.concatenate([np.zeros((sums.shape[0], 1), np.int64), np.cumsum(sums, axis=1)], axis=1)
            sums = running[:, np.clip(positions + high + 1, 0, width)] - running[:, np.clip(positions + low, 0, width)]
        out[first:first + STRIP] = (((sums[:, start:start + count] + half) * factor) >> 32).astype(np.uint8)
    return out


def _rescaled_blur(premultiplied: np.ndarray, left: int, top: int, sigma: float, size: tuple[int, int], color: np.ndarray) -> np.ndarray:
    """CSS blur(sigma) above MAX_SIGMA as Skia draws it (SkImageFilterTypes.cpp, FilterResult::Builder::blur and rescale, in
    float32): the element's pixels the output can read, downscaled by MAX_SIGMA / sigma about their center in bilinear
    steps (halves, then one between a half and 1), each step stored as 8 bits; blurred there by the three boxes at sigma
    times the scale reached; then sampled bilinearly back up and drawn over the color. Past each image is transparent."""
    f = np.float32
    radius = math.ceil(f(3) * f(sigma))
    height, width = premultiplied.shape[:2]
    # what of the output the blur can paint, then what of the element that reads (Builder::blur, relevantSubset)
    out = (max(0, left - radius), max(0, top - radius), min(size[0], left + width + radius), min(size[1], top + height + radius))
    source = (max(left, out[0] - radius), max(top, out[1] - radius), min(left + width, out[2] + radius), min(top + height, out[3] + radius))
    if out[0] >= out[2] or out[1] >= out[3] or source[0] >= source[2] or source[1] >= source[3]:
        return np.broadcast_to(color.astype(np.uint8), (size[1], size[0], len(color))).copy()
    scale = f(MAX_SIGMA) / f(sigma)
    across, (xk, xt, xfirst) = _rescale_steps(source[0], source[2], scale)
    down, (yk, yt, yfirst) = _rescale_steps(source[1], source[3], scale)
    # each axis blurs at its low resolution sigma (Builder::blur: sigma over the scale reached, at most the maximum)
    blurs = [css_blur_boxes(css_blur_window(min(f(f(sigma) * (f(1) / k)), f(MAX_SIGMA)))) for k in (xk, yk)]
    reaches = [sum(max(-a, b) for a, b in boxes) + 1 for boxes, _ in blurs]
    drawn = np.empty((size[1], size[0], premultiplied.shape[2]), f)
    for channel in range(premultiplied.shape[2]):
        image = premultiplied[source[1] - top:source[3] - top, source[0] - left:source[2] - left, channel].astype(f) / f(255)
        for x_centers, y_centers in zip(across, down):
            image = np.floor(_bilinear(_bilinear(image, 1, x_centers), 0, y_centers) * f(255) + f(0.5)).astype(np.uint8)
            image = image.astype(f) / f(255)
        plane = np.pad(np.round(image * f(255)).astype(np.uint8), ((reaches[1], reaches[1]), (reaches[0], reaches[0])))
        (xboxes, xdivisor), (yboxes, ydivisor) = blurs
        plane = _box_pass(plane, xboxes, xdivisor, 0, plane.shape[1])
        plane = _box_pass(plane.T, yboxes, ydivisor, 0, plane.shape[0]).T
        # the output's pixel centers on the low resolution grid (rescale's last RectToRect, back onto the source rect)
        up = plane.astype(f) / f(255)
        up = _bilinear(up, 1, (np.arange(size[0], dtype=f) + f(0.5)) * (f(1) / xk) - xt / xk - f(xfirst - reaches[0]))
        drawn[..., channel] = _bilinear(up, 0, (np.arange(size[1], dtype=f) + f(0.5)) * (f(1) / yk) - yt / yk - f(yfirst - reaches[1]))
    alpha = drawn[..., -1:]
    composed = drawn[..., :-1] + color.astype(f) / f(255) * (f(1) - alpha)
    return np.floor(np.clip(composed, 0, 1) * f(255) + f(0.5)).astype(np.uint8)


def _rescale_steps(start: int, end: int, scale) -> tuple[list[np.ndarray], tuple]:
    """rescale's steps along one axis of the source pixels start to end: at each step the centers of its pixels on the
    previous step's pixel grid, then how the last grid maps onto the source's coordinates (source = low * k + t) and its
    first pixel's coordinate. The steps: as many halves as downscale_step_count gives, the last one scaling to exactly
    scale, the image's bounds kept in float32 and scaled about their center, each step's pixels its bounds rounded out."""
    f = np.float32
    steps = max(0, math.ceil(math.log2(math.ceil(f(1) / scale))))
    if steps > 0 and f(scale * f(1 << (steps - 1))) >= (f(1) - f(1e-3) if steps == 1 else f(0.9)):
        steps -= 1
    low, high, first = f(start), f(end), start
    centers = []
    while True:
        s = f(1)
        if steps > 0:
            s = f(0.5) if steps > 1 else f(f(f(end - start) * scale) / f(high - low))
            steps -= 1
        middle = f(0) if s == f(1) else f(f(f(0.5) * low) + f(f(0.5) * high))
        next_low, next_high = f(f(low - middle) * s), f(f(high - middle) * s)
        k = f(f(next_high - next_low) / f(high - low))
        t = f(next_low - f(low * k))
        pixels = np.arange(math.floor(next_low), math.ceil(next_high), dtype=f) + f(0.5)
        centers.append(pixels * (f(1) / k) - t / k - f(first))
        low, high, first = next_low, next_high, math.floor(next_low)
        if steps == 0:
            break
    k = f(f(end - start) / f(high - low))
    return centers, (k, f(f(start) - f(low * k)), first)


def _bilinear(image: np.ndarray, axis: int, centers: np.ndarray) -> np.ndarray:
    # image (2-D) sampled along axis at centers (pixel coordinates, pixel i spanning i to i + 1): each the mix of the two
    # pixels around it, transparent past the image's ends
    position = centers - np.float32(0.5)
    below = np.floor(position).astype(np.int64)
    weight = (position - below).astype(np.float32)
    count = image.shape[axis]
    shape = (-1, 1) if axis == 0 else (1, -1)

    def taken(index):
        return np.take(image, np.clip(index, 0, count - 1), axis=axis) * ((index >= 0) & (index < count)).reshape(shape)

    return taken(below) * (np.float32(1) - weight).reshape(shape) + taken(below + 1) * weight.reshape(shape)


def over(premultiplied: np.ndarray, color: np.ndarray) -> np.ndarray:
    # Skia's source over an opaque color (SkBlitRow): min(255, s + ((color * (256 - a)) >> 8)), dropping the alpha
    alpha = premultiplied[..., -1:].astype(np.uint32)
    return np.minimum(255, premultiplied[..., :-1].astype(np.uint32) + ((color * (256 - alpha)) >> 8)).astype(np.uint8)
