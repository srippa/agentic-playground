"""Track A framework-free raw JSON-RPC 2.0 `stdio` MCP client (Stage 4 Part 4.2).

Built strictly on stdlib, `pydantic`, and the official `mcp` Python SDK with
zero `pydantic_ai` imports. Tees every `SessionMessage` crossing the `stdio`
transport so `--xray` can inspect the exact MCP JSON-RPC 2.0 wire frames.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Sequence
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import anyio
import mcp.types as mcp_types
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.shared.message import SessionMessage
from pydantic import BaseModel, ConfigDict, Field

from harness_lab.mcp_servers.lab_kv_server import DEFAULT_KV_DB_NAME


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class McpWireFrame(BaseModel):
    """Single JSON-RPC 2.0 frame captured across the MCP `stdio` transport."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int = Field(ge=1)
    run_id: str = Field(min_length=1)
    timestamp_utc: str = Field(min_length=1)
    direction: Literal["client->server", "server->client"]
    kind: Literal["request", "response", "notification", "error"]
    rpc_id: int | str | None = None
    method: str | None = None
    payload: dict[str, Any]


class JsonlMcpTraceWriter:
    """Thread-safe append-only JSONL writer for `McpWireFrame` records."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self.frames_written = 0

    @classmethod
    def for_run(
        cls,
        run_id: str,
        traces_dir: Path | str = Path("traces"),
    ) -> JsonlMcpTraceWriter:
        """Create a writer targeting `<traces_dir>/<run_id>-mcp.jsonl`."""
        return cls(Path(traces_dir) / f"{run_id}-mcp.jsonl")

    def write(self, frame: McpWireFrame) -> None:
        """Append one validated MCP wire frame as a single JSON line."""
        line = frame.model_dump_json() + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)
            self.frames_written += 1


def read_mcp_trace_frames(path: Path | str) -> list[McpWireFrame]:
    """Load and validate all `McpWireFrame` lines from a JSONL trace file."""
    trace_path = Path(path)
    if not trace_path.is_file():
        return []
    frames: list[McpWireFrame] = []
    with trace_path.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line:
                continue
            frames.append(McpWireFrame.model_validate_json(line))
    return frames


class McpWireTap:
    """Thread-safe in-memory and optional JSONL collector for MCP JSON-RPC frames."""

    def __init__(
        self,
        run_id: str = "mcp-raw",
        *,
        writer: JsonlMcpTraceWriter | None = None,
    ) -> None:
        self.run_id = run_id
        self.writer = writer
        self.frames: list[McpWireFrame] = []
        self._lock = threading.Lock()
        self._seq = 0

    def record(
        self,
        direction: Literal["client->server", "server->client"],
        item: SessionMessage | Exception,
    ) -> McpWireFrame | None:
        """Capture a `SessionMessage` frame without mutating or delaying it."""
        if not isinstance(item, SessionMessage):
            return None

        msg = item.message
        payload = msg.model_dump(mode="json", by_alias=True, exclude_none=True)

        if isinstance(msg, mcp_types.JSONRPCRequest):
            kind: Literal["request", "response", "notification", "error"] = "request"
            rpc_id: int | str | None = msg.id
            method: str | None = msg.method
        elif isinstance(msg, mcp_types.JSONRPCNotification):
            kind = "notification"
            rpc_id = None
            method = msg.method
        elif isinstance(msg, mcp_types.JSONRPCResponse):
            kind = "response"
            rpc_id = msg.id
            method = None
        else:
            kind = "error"
            rpc_id = getattr(msg, "id", None)
            method = None

        with self._lock:
            self._seq += 1
            frame = McpWireFrame(
                seq=self._seq,
                run_id=self.run_id,
                timestamp_utc=_utc_now_iso(),
                direction=direction,
                kind=kind,
                rpc_id=rpc_id,
                method=method,
                payload=payload,
            )
            self.frames.append(frame)

        if self.writer is not None:
            self.writer.write(frame)
        return frame


class _TappedWriteStream:
    """Transparent `WriteStream` proxy recording outgoing `client->server` frames."""

    def __init__(self, inner: Any, tap: McpWireTap) -> None:
        self._inner = inner
        self._tap = tap

    async def send(self, item: SessionMessage) -> None:
        self._tap.record("client->server", item)
        await self._inner.send(item)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def __aenter__(self) -> _TappedWriteStream:
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return await self._inner.__aexit__(exc_type, exc, tb)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class _TappedReadStream:
    """Transparent `ReadStream` proxy recording incoming `server->client` frames."""

    def __init__(self, inner: Any, tap: McpWireTap) -> None:
        self._inner = inner
        self._tap = tap

    async def receive(self) -> SessionMessage | Exception:
        item = await self._inner.receive()
        self._tap.record("server->client", item)
        return item

    def __aiter__(self) -> _TappedReadStream:
        return self

    async def __anext__(self) -> SessionMessage | Exception:
        try:
            return await self.receive()
        except anyio.EndOfStream as exc:
            raise StopAsyncIteration from exc

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def __aenter__(self) -> _TappedReadStream:
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return await self._inner.__aexit__(exc_type, exc, tb)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def lab_kv_server_params(
    *,
    db_name: str = DEFAULT_KV_DB_NAME,
    sandbox_root: Path | str | None = None,
) -> StdioServerParameters:
    """Build project-local `StdioServerParameters` for `lab_kv_server.py`."""
    args = [
        "-m",
        "harness_lab.mcp_servers.lab_kv_server",
        "--transport",
        "stdio",
        "--db-name",
        db_name,
    ]
    if sandbox_root is not None:
        args.extend(["--sandbox-dir", str(sandbox_root)])
    return StdioServerParameters(command=sys.executable, args=args)


def mcp_tools_to_openai_schema(
    tools: Sequence[mcp_types.Tool],
    *,
    prefix: str = "",
) -> list[dict[str, Any]]:
    """Translate MCP `tools/list` schemas into standard OpenAI `tools` JSON."""
    translated: list[dict[str, Any]] = []
    for tool in tools:
        translated.append(
            {
                "type": "function",
                "function": {
                    "name": f"{prefix}{tool.name}",
                    "description": tool.description or "",
                    "parameters": dict(tool.input_schema),
                },
            }
        )
    return translated


def extract_tool_json(result: mcp_types.CallToolResult) -> Any:
    """Parse JSON from the first text block of a `CallToolResult` if valid JSON."""
    if not result.content:
        return None
    first = result.content[0]
    text = getattr(first, "text", None)
    if not isinstance(text, str):
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def extract_resource_json(result: mcp_types.ReadResourceResult) -> Any:
    """Parse JSON from the first content item of a `ReadResourceResult`."""
    if not result.contents:
        return None
    first = result.contents[0]
    text = getattr(first, "text", None)
    if not isinstance(text, str):
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


class RawMcpClient:
    """Framework-free `stdio` MCP client capturing raw JSON-RPC 2.0 frames."""

    def __init__(
        self,
        server_params: StdioServerParameters,
        *,
        run_id: str = "mcp-raw",
        trace_path: Path | str | None = None,
    ) -> None:
        self.server_params = server_params
        writer = JsonlMcpTraceWriter(trace_path) if trace_path is not None else None
        self.tap = McpWireTap(run_id=run_id, writer=writer)
        self.initialize_result: mcp_types.InitializeResult | None = None
        self._stack: AsyncExitStack | None = None
        self._session: ClientSession | None = None

    async def __aenter__(self) -> RawMcpClient:
        stack = AsyncExitStack()
        try:
            read_stream, write_stream = await stack.enter_async_context(
                stdio_client(self.server_params)
            )
            tapped_read = _TappedReadStream(read_stream, self.tap)
            tapped_write = _TappedWriteStream(write_stream, self.tap)
            session = await stack.enter_async_context(
                ClientSession(tapped_read, tapped_write)
            )
            self.initialize_result = await session.initialize()
            self._stack = stack
            self._session = session
            return self
        except BaseException:
            await stack.aclose()
            raise

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        stack = self._stack
        self._stack = None
        self._session = None
        if stack is not None:
            await stack.__aexit__(exc_type, exc, tb)

    def _require_session(self) -> ClientSession:
        if self._session is None:
            raise RuntimeError("RawMcpClient must be entered with `async with` before use.")
        return self._session

    @property
    def frames(self) -> list[McpWireFrame]:
        """Return a shallow copy of all captured JSON-RPC 2.0 frames."""
        return list(self.tap.frames)

    async def list_tools(self) -> list[mcp_types.Tool]:
        """Execute `tools/list` over the tapped `stdio` session."""
        result = await self._require_session().list_tools()
        return list(result.tools)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> mcp_types.CallToolResult:
        """Execute `tools/call` for a named MCP tool."""
        result = await self._require_session().call_tool(name, arguments or {})
        if not isinstance(result, mcp_types.CallToolResult):
            raise TypeError(f"Unexpected call_tool result type: {type(result).__name__}")
        return result

    async def list_resources(self) -> list[mcp_types.Resource]:
        """Execute `resources/list` over the tapped `stdio` session."""
        result = await self._require_session().list_resources()
        return list(result.resources)

    async def read_resource(self, uri: str) -> mcp_types.ReadResourceResult:
        """Execute `resources/read` for an MCP resource URI."""
        result = await self._require_session().read_resource(uri)
        if not isinstance(result, mcp_types.ReadResourceResult):
            raise TypeError(f"Unexpected read_resource result type: {type(result).__name__}")
        return result

    async def list_prompts(self) -> list[mcp_types.Prompt]:
        """Execute `prompts/list` over the tapped `stdio` session."""
        result = await self._require_session().list_prompts()
        return list(result.prompts)

    async def get_prompt(
        self,
        name: str,
        arguments: dict[str, str] | None = None,
    ) -> mcp_types.GetPromptResult:
        """Execute `prompts/get` for a named MCP prompt template."""
        result = await self._require_session().get_prompt(name, arguments or {})
        if not isinstance(result, mcp_types.GetPromptResult):
            raise TypeError(f"Unexpected get_prompt result type: {type(result).__name__}")
        return result
