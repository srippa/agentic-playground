"""Project-local MCP servers for Stage 4 (strictly isolated to this repository)."""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "DEFAULT_KV_DB_NAME": ("harness_lab.mcp_servers.lab_kv_server", "DEFAULT_KV_DB_NAME"),
    "KVStore": ("harness_lab.mcp_servers.lab_kv_server", "KVStore"),
    "LOOPBACK_HOSTS": ("harness_lab.mcp_servers.lab_kv_server", "LOOPBACK_HOSTS"),
    "configure_stderr_logging": (
        "harness_lab.mcp_servers.lab_kv_server",
        "configure_stderr_logging",
    ),
    "create_lab_kv_server": ("harness_lab.mcp_servers.lab_kv_server", "create_lab_kv_server"),
    "validate_loopback_host": (
        "harness_lab.mcp_servers.lab_kv_server",
        "validate_loopback_host",
    ),
    "JsonlMcpTraceWriter": ("harness_lab.mcp_servers.raw_mcp_client", "JsonlMcpTraceWriter"),
    "McpWireFrame": ("harness_lab.mcp_servers.raw_mcp_client", "McpWireFrame"),
    "McpWireTap": ("harness_lab.mcp_servers.raw_mcp_client", "McpWireTap"),
    "RawMcpClient": ("harness_lab.mcp_servers.raw_mcp_client", "RawMcpClient"),
    "extract_resource_json": ("harness_lab.mcp_servers.raw_mcp_client", "extract_resource_json"),
    "extract_tool_json": ("harness_lab.mcp_servers.raw_mcp_client", "extract_tool_json"),
    "lab_kv_server_params": ("harness_lab.mcp_servers.raw_mcp_client", "lab_kv_server_params"),
    "mcp_tools_to_openai_schema": (
        "harness_lab.mcp_servers.raw_mcp_client",
        "mcp_tools_to_openai_schema",
    ),
    "read_mcp_trace_frames": ("harness_lab.mcp_servers.raw_mcp_client", "read_mcp_trace_frames"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = importlib.import_module(module_name)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value
