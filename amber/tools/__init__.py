from __future__ import annotations

from ..world import World
from .base import ToolRegistry, ToolSpec
from .control import CONTROL_TOOLS, REPORT_SCHEMA, make_control_tools
from .procurement import make_procurement_tools
from .specialists import make_specialist_tools, validate_specialist_output


def build_registry(world: World) -> ToolRegistry:
    return ToolRegistry(make_procurement_tools(world) + make_specialist_tools(world) + make_control_tools())


__all__ = ["ToolRegistry", "ToolSpec", "build_registry", "CONTROL_TOOLS", "REPORT_SCHEMA",
           "validate_specialist_output"]
