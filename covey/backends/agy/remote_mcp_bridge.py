"""Compatibility re-export of ``covey.core.remote_mcp_bridge`` for Antigravity remote execution."""
from __future__ import annotations

import importlib.util
from pathlib import Path

try:
    from covey.core import remote_mcp_bridge as _core
except ModuleNotFoundError:
    _core_path = Path(__file__).resolve().parents[2] / "core" / "remote_mcp_bridge.py"
    _spec = importlib.util.spec_from_file_location("_covey_core_remote_mcp_bridge", _core_path)
    if _spec is None or _spec.loader is None:
        raise
    _core = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_core)

INVALID_PARAMS = _core.INVALID_PARAMS
INVALID_REQUEST = _core.INVALID_REQUEST
KeepAlivePool = _core.KeepAlivePool
McpServer = _core.McpServer
NO_METHOD = _core.NO_METHOD
PARSE_ERROR = _core.PARSE_ERROR
PROTOCOLS = _core.PROTOCOLS
READ_ONLY_TOOLS = _core.READ_ONLY_TOOLS
RelayBridge = _core.RelayBridge
SERVER_INFO = _core.SERVER_INFO
TOOLS = _core.TOOLS
TOOL_NAMES = _core.TOOL_NAMES
UncertainWriteError = _core.UncertainWriteError
WRITE_TOOLS = _core.WRITE_TOOLS
is_read_only_tool = _core.is_read_only_tool
main = _core.main
parse_config = _core.parse_config
serve_stdio = _core.serve_stdio
time = _core.time

__all__ = [
    "INVALID_PARAMS",
    "INVALID_REQUEST",
    "KeepAlivePool",
    "McpServer",
    "NO_METHOD",
    "PARSE_ERROR",
    "PROTOCOLS",
    "READ_ONLY_TOOLS",
    "RelayBridge",
    "SERVER_INFO",
    "TOOLS",
    "TOOL_NAMES",
    "UncertainWriteError",
    "WRITE_TOOLS",
    "is_read_only_tool",
    "main",
    "parse_config",
    "serve_stdio",
    "time",
]

if __name__ == "__main__":
    raise SystemExit(main())
