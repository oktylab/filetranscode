import inspect
from pathlib import Path
from typing import Any, get_origin

from pydantic import BaseModel

from ....core.core import Node, Registry
from .context import WebContext
from .forms import form_data

TEMPLATES = Path(__file__).parent / "templates"
STATIC = Path(__file__).parent / "static"

_env = None


def _environment():
    global _env
    if _env is None:
        from jinja2 import Environment, FileSystemLoader, select_autoescape
        _env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html"]))
    return _env


def asset_version() -> int:
    return int(max(path.stat().st_mtime for path in STATIC.iterdir()))


###########################################################################################################
###########################################################################################################
def render(template: str, **context: Any) -> str:
    return _environment().get_template(template).render(**context)


###########################################################################################################
###########################################################################################################
class JsonPage(Node):
    def __init__(self, pipeline_cls: type, op_name: str, input_model: type[BaseModel], registry: Registry, icon: str | None = None) -> None:
        self.pipeline_cls = pipeline_cls
        self.icon = icon
        self.op_name = op_name
        self.input_model = input_model
        self.registry = registry
        self.help = f"{op_name} form with json result"

    async def __call__(self, ctx: WebContext) -> WebContext:
        form = form_data(self.pipeline_cls, self.input_model, self.registry, ctx.group)
        ctx.html = render("json.html", group=ctx.group, op=self.op_name, api=f"/api/{ctx.group}/{self.op_name}?trace=1", media="", **form)
        return ctx


###########################################################################################################
###########################################################################################################
class ExportPage(Node):
    def __init__(self, pipeline_cls: type, op_name: str, input_model: type[BaseModel], registry: Registry, media: str | None = None, multiout: bool = False, icon: str | None = None) -> None:
        self.pipeline_cls = pipeline_cls
        self.icon = icon
        self.op_name = op_name
        self.input_model = input_model
        self.registry = registry
        self.media = media
        self.multiout = multiout
        self.help = f"{op_name} with original/result compare"

    async def __call__(self, ctx: WebContext) -> WebContext:
        form = form_data(self.pipeline_cls, self.input_model, self.registry, ctx.group)
        roles = self.input_model.roles
        ctx.html = render(
            "export.html", group=ctx.group, op=self.op_name, api=f"/api/{ctx.group}/{self.op_name}?trace=1",
            media=self.media or getattr(self.pipeline_cls, "media", "file"),
            has_original="input" in roles or "inputs" in roles,
            multiple="inputs" in roles, multiout=self.multiout, **form,
        )
        return ctx


###########################################################################################################
###########################################################################################################
class DiagramPage(Node):
    icon = "graph"

    def __init__(self, pipeline_cls: type, registry: Registry) -> None:
        self.pipeline_cls = pipeline_cls
        self.group = pipeline_cls.name
        self.registry = registry
        self.help = f"{self.group} pipeline graph"

    async def __call__(self, ctx: WebContext) -> WebContext:
        ops = [name.rsplit(".", 1)[1] for name in self.registry.names(f"cli.{self.group}.")]
        ctx.html = render("diagram.html", group=self.group, ops=ops)
        return ctx


###########################################################################################################
###########################################################################################################
def page_for(pipeline_cls: type, fn, op_name: str, input_model: type[BaseModel], registry: Registry) -> Node:
    annotation = inspect.signature(fn).return_annotation
    roles = input_model.roles
    if "output" in roles or "inputs" in roles:
        return ExportPage(pipeline_cls, op_name, input_model, registry, multiout=get_origin(annotation) is list, icon=fn._node_icon)
    return JsonPage(pipeline_cls, op_name, input_model, registry, icon=fn._node_icon)


###########################################################################################################
###########################################################################################################
def layout(registry: Registry, group: str, page: str, content: str) -> str:
    groups: dict[str, list[dict[str, str]]] = {}
    for name in registry.names("web."):
        _, entry_group, entry_page = name.split(".", 2)
        # a page registered without a symbol (a plugin's, say) gets the generic one
        groups.setdefault(entry_group, []).append({"name": entry_page, "icon": getattr(registry.get(name), "icon", None) or "operation"})
    # each pipeline's symbol, from any of its pages (every page holds its pipeline)
    icons = {name.split(".")[1]: getattr(registry.get(name).pipeline_cls, "icon", "operation") for name in registry.names("web.")}
    sidebar = [{"name": entry_group, "icon": icons[entry_group], "pages": groups[entry_group]} for entry_group in sorted(groups)]
    return render("layout.html", groups=sidebar, active_group=group, active_page=page, content=content, version=asset_version())
