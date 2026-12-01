from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..toolkit.web import ui


###########################################################################################################
###########################################################################################################
class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


###########################################################################################################
###########################################################################################################
class PhotoMetadata(Model):
    format: str
    width: int
    height: int
    mode: str | None = None
    orientation: int = 1
    animated: bool = False
    frames: int = 1
    duration: float | None = None
    alpha: bool = False
    icc: str | None = None
    size: int | None = None
    # how the source carries HDR: "gain_map" (a JPEG with an Ultra HDR / ISO 21496-1 gain map), "pq" or "hlg" (a PNG whose cICP
    # chunk names that transfer); None for an SDR source
    hdr: Literal["gain_map", "pq", "hlg"] | None = None


###########################################################################################################
###########################################################################################################
class PhotoConstraints(Model):
    formats: list[str] = Field(default=["jpeg"], min_length=1)
    min_width: int | None = Field(default=None, json_schema_extra=ui(widget="range", low=0, high=8192, step=2))
    max_width: int | None = Field(default=None, json_schema_extra=ui(widget="range", low=0, high=8192, step=2))
    min_height: int | None = Field(default=None, json_schema_extra=ui(widget="range", low=0, high=8192, step=2))
    max_height: int | None = Field(default=None, json_schema_extra=ui(widget="range", low=0, high=8192, step=2))
    # bounds on the shorter and longer side whatever the orientation ("max 1080p" is max_short_side=1080, max_long_side=1920)
    min_short_side: int | None = Field(default=None, json_schema_extra=ui(widget="range", low=0, high=8192, step=2))
    max_short_side: int | None = Field(default=None, json_schema_extra=ui(widget="range", low=0, high=8192, step=2))
    min_long_side: int | None = Field(default=None, json_schema_extra=ui(widget="range", low=0, high=8192, step=2))
    max_long_side: int | None = Field(default=None, json_schema_extra=ui(widget="range", low=0, high=8192, step=2))
    min_aspect: float | None = None
    max_aspect: float | None = None
    aspects: list[str] | None = None
    max_pixels: int | None = Field(default=None, json_schema_extra=ui(widget="range", low=0, high=100_000_000, step=1_000_000))
    max_bytes: int | None = Field(default=None, json_schema_extra=ui(widget="range", low=0, high=25_000_000, step=250_000))
    srgb: bool = False
    # the destination shows HDR photos, so an HDR source keeps its HDR in any format that can carry it
    hdr: bool = False


###########################################################################################################
###########################################################################################################
class Filters(Model):
    brightness: float = Field(default=1.0, ge=0, json_schema_extra=ui(css="brightness({})", widget="range", low=0, high=3, step=0.05))
    contrast: float = Field(default=1.0, ge=0, json_schema_extra=ui(css="contrast({})", widget="range", low=0, high=3, step=0.05))
    saturation: float = Field(default=1.0, ge=0, json_schema_extra=ui(css="saturate({})", widget="range", low=0, high=3, step=0.05))
    hue: float = Field(default=0.0, json_schema_extra=ui(css="hue-rotate({}deg)", widget="range", low=-180, high=180, step=1))
    grayscale: float = Field(default=0.0, ge=0, le=1, json_schema_extra=ui(css="grayscale({})", widget="range", low=0, high=1, step=0.01))
    sepia: float = Field(default=0.0, ge=0, le=1, json_schema_extra=ui(css="sepia({})", widget="range", low=0, high=1, step=0.01))
    invert: float = Field(default=0.0, ge=0, le=1, json_schema_extra=ui(css="invert({})", widget="range", low=0, high=1, step=0.01))


###########################################################################################################
###########################################################################################################
class Crop(Model):
    # the kept rectangle of the displayed image: left and right edges as fractions of its width, top and bottom of its height
    x1: float = Field(ge=0, le=1)
    y1: float = Field(ge=0, le=1)
    x2: float = Field(ge=0, le=1)
    y2: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> "Crop":
        if self.x2 <= self.x1 or self.y2 <= self.y1:
            raise ValueError(f"crop ({self.x1:g}, {self.y1:g}) to ({self.x2:g}, {self.y2:g}) is empty; x1 < x2 and y1 < y2 are required")
        return self


###########################################################################################################
###########################################################################################################
class Expand(Model):
    # the output's box around the picture (what the crop keeps, or the whole image): its left and right edges as fractions of
    # the picture's width, top and bottom of its height, at or past the picture's own (x1 and y1 at most 0, x2 and y2 at
    # least 1); what it holds past the picture is empty space, which the fill paints
    x1: float = Field(le=0, allow_inf_nan=False)
    y1: float = Field(le=0, allow_inf_nan=False)
    x2: float = Field(ge=1, allow_inf_nan=False)
    y2: float = Field(ge=1, allow_inf_nan=False)


###########################################################################################################
###########################################################################################################
class Fill(Model):
    """What paints the empty space an expand leaves around the picture: its color, or with blur the picture itself, scaled to
    cover the output (times zoom), placed by x and y the way CSS object-position percentages place an image (0 its left or
    top edge on the output's, 1 its right or bottom edge on the output's) and blurred like CSS blur(), whose standard
    deviation blur gives as a fraction of the output's shorter side. Past its own edges the blurred picture is transparent
    over the color, as a CSS blur is over what lies behind it."""
    color: str = Field(default="#000000", pattern=r"^#[0-9a-fA-F]{6}$", json_schema_extra=ui(widget="color", tab="color"))
    blur: float | None = Field(default=None, gt=0, allow_inf_nan=False, json_schema_extra=ui(widget="range", low=0.001, high=0.2, step=0.001, start=0.03, tab="blur"))
    zoom: float = Field(default=1.0, ge=1, allow_inf_nan=False, json_schema_extra=ui(widget="range", low=1, high=4, step=0.05, tab="blur"))
    x: float = Field(default=0.5, ge=0, le=1, json_schema_extra=ui(widget="range", low=0, high=1, step=0.01, tab="blur"))
    y: float = Field(default=0.5, ge=0, le=1, json_schema_extra=ui(widget="range", low=0, high=1, step=0.01, tab="blur"))


###########################################################################################################
###########################################################################################################
class Edits(Model):
    # a crop or an expand wins over aspect, which is then ignored
    # drawn as boxes on the media (ui widget "box"): the expand's is measured around the crop's
    crop: Crop | None = Field(default=None, json_schema_extra=ui(widget="box", icon="crop"))
    expand: Expand | None = Field(default=None, json_schema_extra=ui(widget="box", icon="frame", around="crop"))
    fill: Fill = Fill()
    aspect: str | None = Field(default=None, json_schema_extra=ui(widget="aspect", choices=["9:16", "16:9", "1:1", "4:5", "2:3"]))
    background: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    still: bool = False


###########################################################################################################
###########################################################################################################
class CropPlan(Model):
    x: int
    y: int
    width: int
    height: int


###########################################################################################################
###########################################################################################################
class PlacePlan(Model):
    """Where the picture lands on an output an expand gives empty space, as fractions of the output's
    width and height (so the output's size can change after it is planned, as a byte cap shrinks it); rect gives it in
    pixels."""
    x: float
    y: float
    width: float
    height: float

    def rect(self, width: int, height: int) -> tuple[int, int, int, int]:
        w, h = max(1, min(round(self.width * width), width)), max(1, min(round(self.height * height), height))
        return min(round(self.x * width), width - w), min(round(self.y * height), height - h), w, h


class FillPlan(Model):
    color: str = "#000000"
    blur: float | None = None
    zoom: float = 1.0
    x: float = 0.5
    y: float = 0.5

    def background(self, picture: tuple[int, int], output: tuple[int, int]) -> tuple[int, int, float, float, float]:
        """The blurred picture on an output of that size: its size (the picture scaled to cover the output, times zoom), its
        left and top edges on the output (CSS object-position: the free room times x and y) and the blur's standard
        deviation, all in output pixels."""
        scale = max(output[0] / picture[0], output[1] / picture[1]) * self.zoom
        width, height = max(1, round(picture[0] * scale)), max(1, round(picture[1] * scale))
        return width, height, (output[0] - width) * self.x, (output[1] - height) * self.y, (self.blur or 0.0) * min(output)


###########################################################################################################
###########################################################################################################
def aspect_of(text: str) -> float:
    numerator, _, denominator = text.partition(":")
    try:
        ratio = float(numerator) / float(denominator) if denominator else float(numerator)
    except (ValueError, ZeroDivisionError):
        raise ValueError(f"invalid aspect ratio {text!r}; use W:H like 9:16")
    if ratio <= 0:
        raise ValueError(f"invalid aspect ratio {text!r}; must be positive")
    return ratio


###########################################################################################################
###########################################################################################################
class ColorPlan(Model):
    brightness: float = Field(default=1.0, ge=0)
    contrast: float = Field(default=1.0, ge=0)
    saturation: float = Field(default=1.0, ge=0)
    hue: float = 0.0
    grayscale: float = Field(default=0.0, ge=0, le=1)
    sepia: float = Field(default=0.0, ge=0, le=1)
    invert: float = Field(default=0.0, ge=0, le=1)

    def identity(self) -> bool:
        return self == ColorPlan()


###########################################################################################################
###########################################################################################################
class QualityPlan(Model):
    quality: int | None = None
    lossless: bool = False
    estimated_bytes: int | None = None


###########################################################################################################
###########################################################################################################
class FormatTraits(Model):
    format: str
    pillow: str
    extension: str
    lossy: bool = False
    alpha: bool = False
    animation: bool = False
    # the kinds of source HDR (PhotoMetadata.hdr) this format delivers
    hdr: tuple[str, ...] = ()
    icc: bool = True
    exif: bool = True
    quality: int | None = None
    floor: int = 30
    bpp: float = 1.0
    floor_bpp: float = 0.0
    fitted_bpp: float = 0.0
    transfer: float = 1.0
    resample: float = 0.0
    resample_content: float = 0.0
    landing: float = 2.0
    options: dict[str, Any] = {}


###########################################################################################################
###########################################################################################################
class ExportPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["copy", "encode"] = "encode"
    reasons: list[str] = []
    format: str = ""
    width: int = 0
    height: int = 0
    # the part of the source image the picture shows; with place, where the picture lands on the output and fill what
    # paints the rest
    crop: CropPlan | None = None
    place: PlacePlan | None = None
    fill: FillPlan | None = None
    color: ColorPlan | None = None
    quality: QualityPlan | None = None
    background: str | None = None
    srgb: bool = False
    still: bool = False
    hdr: bool = False
    options: dict[str, Any] = {}


###########################################################################################################
###########################################################################################################
class PhotoPreset(Model):
    photo_constraints: PhotoConstraints | None = None
