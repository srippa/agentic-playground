# Stage 4 — Installations & Setup (`Gate 2`)

> **Rule (Hard Stop):** Review this plan and the official installation docs, ask questions, record conclusions below, and **wait for explicit user approval** before executing any install command.
> **MCP Isolation Rule:** Experimental lab servers (`lab_kv_server.py`) stay strictly inside this project's `MCPToolset` / `stdio` harness and MUST NEVER be added to `~/.gemini/config/mcp_config.json`.

---

## What Will Be Installed & Why

### Verified Already Installed in `.venv`
Because Stage 1 installed the full `pydantic-ai==2.75.0` package, the core MCP stack is already present:
1. **`pydantic-ai==2.75.0` (`pydantic_ai.mcp`):** Already provides `MCPToolset`, `StdioTransport`, `StreamableHttpTransport`, and `load_mcp_toolsets` (note: in PydanticAI v2, `MCPServerStdio` / `MCPServerStreamableHTTP` were replaced by `MCPToolset` + `StdioTransport` / `StreamableHttpTransport`).
2. **`mcp==2.3.0`:** Official MCP Python SDK v2 is already installed transitively (alongside `uvicorn==0.54.0` and `starlette==1.10.0`), including `mcp.server.mcpserver.MCPServer` (the v2 rename of `mcp.server.fastmcp.FastMCP`) for Track A's raw `stdio` client and local server.
3. **`uvx`:** Available at `/opt/homebrew/bin/uvx`.

### Not Installed & Gate 2 Decisions to Confirm
1. **Server Library (`MCPServer` from `mcp==2.3.0` vs. standalone `fastmcp`):** Standalone `fastmcp` (PrefectHQ's package) is **not** installed.
   - **Option A (Recommended — Zero new downloads):** Use `from mcp.server.mcpserver import MCPServer` from the already-installed official `mcp==2.3.0` SDK (same `@server.tool()` / `@server.resource()` / `@server.prompt()` decorator ergonomics, zero dependency conflict risk with `pydantic-ai==2.75.0`). Optionally declare `mcp>=2.3.0` explicitly in `pyproject.toml` via `uv add "mcp>=2.3.0"` (or add nothing at all).
   - **Option B (Standalone `fastmcp`):** Run `uv add --dry-run fastmcp` first to confirm compatibility with `mcp==2.3.0` and `pydantic-ai==2.75.0`, then install if clean.
2. **MCP Inspector (`npx`):** `npx` is **not** installed (`npx: not found`). We can skip installing Node/`npx` since Part 4.2 builds our own raw JSON-RPC `--xray` inspector directly in Python.

---

## Official Installation Docs

- MCP Python SDK v2 Migration (`FastMCP` → `MCPServer`): [https://py.sdk.modelcontextprotocol.io/v2/migration/#fastmcp-renamed-to-mcpserver](https://py.sdk.modelcontextprotocol.io/v2/migration/#fastmcp-renamed-to-mcpserver)
- FastMCP Documentation & Installation: [https://gofastmcp.com/getting-started/installation](https://gofastmcp.com/getting-started/installation)
- PydanticAI MCP Integration (`MCPToolset`): [https://ai.pydantic.dev/mcp/](https://ai.pydantic.dev/mcp/)
- MCP Inspector: [https://github.com/modelcontextprotocol/inspector](https://github.com/modelcontextprotocol/inspector)

---

## Proposed Commands (Pending Approval)

*(Do NOT execute until `Status: approved` below.)*

```zsh
# Option A (Recommended — already installed via mcp==2.3.0; optional explicit dependency pin):
uv add "mcp>=2.3.0"
uv run python -c "from mcp.server.mcpserver import MCPServer; from pydantic_ai.mcp import MCPToolset, StdioTransport, StreamableHttpTransport; print('mcp & pydantic_ai.mcp ready')"

# Option B (Only if user prefers standalone Prefect fastmcp — dry-run compatibility check first):
# uv add --dry-run fastmcp
# uv add fastmcp
```

---

## Q&A & Discussion Log

- **Q1:** What is the more established package (`mcp` vs. `fastmcp`) and what are the differences?
- **A1:** The official `mcp` Python SDK is the foundational standard that both `pydantic-ai` and standalone `fastmcp` depend on. Originally `fastmcp` v1's decorator API was merged into `mcp` v1 as `mcp.server.fastmcp.FastMCP`, and in `mcp` v2 (`2.3.0`) it was renamed to `mcp.server.mcpserver.MCPServer` to remove the naming collision. Standalone `fastmcp` (Prefect) builds extra batteries-included production features on top of `mcp` (server proxying/composition, OpenAPI/FastAPI auto-generation, turnkey OAuth providers, middleware) at the cost of extra dependencies and occasional v1/v2 lag. For our glass-box lab, **Option A** (`mcp==2.3.0`'s official `MCPServer`) gives us the clean `@server.tool()` / `@server.resource()` / `@server.prompt()` ergonomics with zero extra dependency or version-conflict risk against `pydantic-ai==2.75.0`.

---

## Decisions & Approval

- **Status:** `approved` (2026-12-01)
- **Selected Package:** Option A — official `mcp>=2.3.0` (`mcp.server.mcpserver.MCPServer`) alongside already-installed `pydantic-ai==2.75.0` (`MCPToolset`, `StdioTransport`, `StreamableHttpTransport`). Standalone `fastmcp` skipped for Stage 4.
- **Use MCP Inspector (`npx`)?:** No (`npx` not installed; Part 4.2 builds our own Python JSON-RPC `--xray` inspector).
- **User Explicit Approval:** Yes (`"go ahead"`).

---

## Verification Output

```text
$ uv add --offline "mcp>=2.3.0"
Resolved 102 packages in 31ms
   Building harness-lab @ file:///Users/shmuelrippa/dvlp/agentic-playground
      Built harness-lab @ file:///Users/shmuelrippa/dvlp/agentic-playground
Prepared 1 package in 12ms
Uninstalled 1 package in 1ms
Installed 1 package in 1ms
 ~ harness-lab==0.1.0 (from file:///Users/shmuelrippa/dvlp/agentic-playground)

$ uv run python -c "import importlib.metadata as m; from mcp.server.mcpserver import MCPServer; from pydantic_ai.mcp import MCPToolset, StdioTransport, StreamableHttpTransport; print('mcp:', m.version('mcp'), '| pydantic-ai:', m.version('pydantic-ai'), '| MCPServer & MCPToolset ready')" && which uvx
mcp: 2.3.0 | pydantic-ai: 2.75.0 | MCPServer & MCPToolset ready
/opt/homebrew/bin/uvx

$ uv run pytest
100 passed, 2 deselected, 25 warnings in 1.09s

$ uv run ruff check
All checks passed!
```
