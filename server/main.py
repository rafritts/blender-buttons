"""Blender Buttons 2.0 MCP server entrypoint (9 focused tools)."""

import os
import sys

# Ensure repo root is importable when invoked as `.venv/bin/python server/main.py`
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from server._core import mcp  # noqa: E402

# Import tool modules so all @mcp.tool decorators register.
from server.tools import (  # noqa: F401, E402
    connect_tool,
    exec_tool,
    feel_tool,
    file_tool,
    history_tool,
    inspect_tool,
    look_tool,
    scene_tool,
    validate_tool,
)


def main():
    mcp.run()


if __name__ == "__main__":
    main()
