"""connect — discover, attach, detach, and launch Blender 5.x instances."""

from typing import Literal

from server import instances
from server._core import mcp
from ._common import tag, unknown

_OPS = ["list", "current", "attach", "detach", "launch"]


@mcp.tool(name="connect")
def connect_tool(
    op: Literal["list", "current", "attach", "detach", "launch"] = "list",
    port: tag(int, "[attach] port number.") = None,
    label: tag(str, "[attach] instance label substring.") = "",
    file: tag(str, "[attach] .blend substring; [launch] optional .blend path.") = "",
    blender: tag(str, "[launch] optional Blender executable path.") = "",
) -> str:
    """
    Discover, attach to, or launch Blender instances (auto-detects Flatpak org.blender.Blender).
    """
    o = op.lower().strip()
    if o in ("list", "instances"):
        return instances.list_instances()
    if o == "current":
        return instances.current()
    if o == "attach":
        return instances.attach(port=port, label=label, file=file)
    if o == "detach":
        return instances.detach()
    if o == "launch":
        return instances.launch(file=file, blender=blender)
    return unknown("connect", "op", op, _OPS)
