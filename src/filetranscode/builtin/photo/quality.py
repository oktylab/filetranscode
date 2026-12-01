import math

from ...core.core import Node, NodeDescription
from ...core.trace import traced
from ...exceptions import UnsatisfiableError
from ..toolkit.introspect import param
from .formats import bytes_scale_exponent, density_of, format_of
from .models import FormatTraits, QualityPlan
from .planner import MIN_DIMENSION, SIZE_MARGIN

SQUEEZE_EXPONENT = 0.6


###########################################################################################################
###########################################################################################################
class FormatQuality(Node):
    def __init__(self, traits: FormatTraits | None = None) -> None:
        self.traits = traits

    async def __call__(self, ctx):
        plan, limits, metadata = ctx.plan, param(ctx, "config").photo_constraints, ctx.metadata.before[0]
        traits = self.traits or format_of(plan.format)
        count = metadata.frames if metadata.animated and not plan.still else 1
        source_width = plan.crop.width if plan.crop else metadata.width
        shown = plan.place.rect(plan.width, plan.height)[2] if plan.place else plan.width
        scale = min(shown / source_width, 1.0) if source_width else 1.0
        estimated = int(density_of(plan.format, metadata, scale=scale) * plan.width * plan.height * count)
        if traits.quality is None:
            plan.quality = QualityPlan(lossless=True, estimated_bytes=estimated)
            return ctx
        quality = traits.quality
        if limits.max_bytes and estimated > limits.max_bytes:
            quality = max(traits.floor, int(quality * (limits.max_bytes / estimated) ** SQUEEZE_EXPONENT))
        plan.quality = QualityPlan(quality=quality, estimated_bytes=int(estimated * (quality / traits.quality) ** (1 / SQUEEZE_EXPONENT)))
        return ctx


###########################################################################################################
###########################################################################################################
class SizeRetry(Node):
    """Delivers within max_bytes from measured sizes, never estimated ones. A lossy format gets the highest quality whose real
    encode fits, found by bisection from the planned quality towards the format's own quality (when the planned encode fits)
    or towards its floor (when it does not). Only when the floor is still over does the picture shrink, and the search runs
    again at the smaller size."""

    def __init__(self, node: Node, attempts: int = 3) -> None:
        self.node = node
        self.attempts = attempts

    async def __call__(self, ctx):
        config = param(ctx, "config")
        limit = config.photo_constraints.max_bytes if config else None
        source = list(ctx.input)
        for attempt in range(self.attempts):
            ctx = await self._encode(ctx, source, f"size {attempt + 1}" if attempt else "")
            if not limit or ctx.plan.quality is None:
                return ctx
            if not ctx.plan.quality.lossless:
                ctx = await self._best_quality(ctx, source, limit)
            produced = ctx.output[-1].size
            if produced <= limit:
                return ctx
            ctx.output.pop().cleanup()
            scale = min(limit * SIZE_MARGIN / produced, 1.0) ** (1 / bytes_scale_exponent(ctx.plan.format, ctx.metadata.before[0]))
            width, height = round(ctx.plan.width * scale), round(ctx.plan.height * scale)
            limits = config.photo_constraints
            if min(width, height) < MIN_DIMENSION or (limits.min_width and width < limits.min_width) or (limits.min_height and height < limits.min_height) \
                    or (limits.min_short_side and min(width, height) < limits.min_short_side) or (limits.min_long_side and max(width, height) < limits.min_long_side):
                raise UnsatisfiableError(
                    f"{ctx.plan.format} produced {produced} bytes at {ctx.plan.width}x{ctx.plan.height}, over max_bytes={limit}, "
                    f"and cannot shrink below the minimum size to fit"
                )
            ctx.plan = ctx.plan.model_copy(update={"width": width, "height": height})
        raise UnsatisfiableError(f"output stayed over max_bytes={limit} after {self.attempts} attempts")

    #####################################################
    #####################################################
    async def _encode(self, ctx, source: list, label: str):
        ctx.input = list(source)
        return await traced(self.node, ctx, label=label)

    #####################################################
    #####################################################
    async def _best_quality(self, ctx, source: list, limit: int):
        traits, planned = format_of(ctx.plan.format), ctx.plan.quality.quality
        outputs = {planned: ctx.output.pop()}
        fits = outputs[planned].size <= limit
        # lo is the highest quality known to fit (floor - 1: none yet), hi the lowest known not to (own quality + 1: none)
        lo, hi = (planned, traits.quality + 1) if fits else (traits.floor - 1, planned)
        while hi - lo > 1:
            middle = (lo + hi) // 2
            ctx.plan = ctx.plan.model_copy(update={"quality": ctx.plan.quality.model_copy(update={"quality": middle})})
            ctx = await self._encode(ctx, source, f"quality {middle}")
            outputs[middle] = ctx.output.pop()
            lo, hi = (middle, hi) if outputs[middle].size <= limit else (lo, middle)
        # nothing fits: the floor's encode stays, over max_bytes, for the shrink to size from
        chosen = lo if lo >= traits.floor else hi
        for quality, output in outputs.items():
            if quality != chosen:
                output.cleanup()
        ctx.plan = ctx.plan.model_copy(update={"quality": ctx.plan.quality.model_copy(update={"quality": chosen})})
        ctx.output.append(outputs[chosen])
        return ctx

    def describe(self):
        return NodeDescription(kind="SizeRetry", children=[self.node.describe()])
