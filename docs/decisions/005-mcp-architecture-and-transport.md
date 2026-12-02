# 005: MCP Architecture, Transport Choice & Harness Guardrail Composition
Date: 2026-12-02 · Stage: 4 · Status: accepted

## Context
Stage 4 (`s04_mcp_glassbox`) exposes a local KV & notes store over MCP while keeping the project strictly repo-local (never modifying `~/.gemini/config/mcp_config.json`), preserving framework-free JSON-RPC 2.0 visibility in Track A, and integrating MCP tools into Stage 3's sandbox, truncation, untrusted-data framing, and HITL guardrails on 64 GB Apple Silicon.

## Options
1. **Server SDK (`mcp==2.3.0` `MCPServer` vs. standalone `fastmcp`):**
   - *Official `mcp>=2.3.0` (`mcp.server.mcpserver.MCPServer`):* Already transitive via `pydantic-ai==2.75.0`, zero extra deps or v1/v2 drift, supports `@server.tool`/`@server.resource`/`@server.prompt` and both `stdio` and Streamable HTTP.
   - *Standalone Prefect `fastmcp`:* Adds OAuth/proxying/OpenAPI extras unnecessary for a local glass-box lab.
2. **Transport (`stdio` vs. Loopback `Streamable HTTP`):**
   - *`stdio` (`1 client = 1 subprocess`):* Zero open ports or auth config, OS-reaped lifecycle, requires strict `stderr`-only logging (`stdout` is the JSON-RPC wire).
   - *Streamable HTTP (`/mcp`):* Required for remote or shared multi-client daemons; loopback TCP `connect()` is blocked inside the Seatbelt terminal sandbox (`PermissionError`), whereas `httpx2.ASGITransport` runs the exact ASGI `/mcp` stack in-process offline.
3. **Tool Integration (Direct Python vs. Unfiltered `MCPToolset` vs. Guarded/Filtered `MCPToolset`):**
   - High-frequency primitives (`read_file`, `eval_math`) perform best as direct in-process Python tools (`tools/sandbox.py`); external/shared boundaries fit MCP, but server-side quality does not replace harness-side filtering, prefixing, untrusted framing, or HITL gates.

## Decision
- **Use official `mcp>=2.3.0` (`MCPServer` + Track A `RawMcpClient`):** Build `lab_kv_server.py` (`SQLite` confined inside `sandbox_data/` via `sandbox_db_path`, PEP 562 lazy package init to prevent `runpy` `stderr` warnings) and framework-free `raw_mcp_client.py` (`stdio_client` stream tap capturing `McpWireFrame` JSONL traces).
- **Split Primitives & Wrap `MCPToolset`:** Keep native `FunctionToolset[LabDeps]` for core local tools; use MCP for **Hot Push Resources** (`kv://schema`, `kv://recent-entries`), **Cold Pull Tools** (`mcp_kv_*`), and **User Prompts** (`audit_entries`). Always wrap `MCPToolset` in `.prefixed("mcp")` (which joins with `_`), optional `.filtered(...)` for read-only subsets, and Stage 3's `ApprovalRequiredToolset(GuardrailToolset(...))`.
- **Default to `stdio`, Keep `Streamable HTTP` Loopback-Only:** Default local connections to `stdio`; restrict live HTTP serving to loopback (`127.0.0.1`, `localhost`, `::1`) and use `httpx2.ASGITransport` + `server.session_manager.run()` for deterministic offline HTTP probes.

## Why
- **Wire & Latency Evidence (`uv run lab stage 4 --offline --xray`):**
  - Track A (`traces/s04-20261202T091719Z-mcp.jsonl`) captured all `15` JSON-RPC 2.0 frames (`397.7 ms`) from `initialize` → `notifications/initialized` → `tools/list` → `tools/call` → `resources/read` → `prompts/get` and translated the 5 MCP schemas into standard OpenAI `tools` JSON, proving the LLM sees ordinary functions.
  - Track B `stdio` (`323.8 ms`) vs. warm in-process `streamable-http` (`44.9 ms`) quantified the subprocess startup tax (~`7x` faster warm ASGI HTTP).
- **Guardrail Composition Drills:**
  - `filtered` (`345.6 ms`) reduced the unified tool surface to `9` tools (`6` native + `3` read-only `mcp_kv_get`/`mcp_kv_search`/`mcp_kv_stats`, `writes_hidden=True`).
  - `hitl` paused `mcp_kv_set` via `DeferredToolRequests`: `--hitl approve` (`346.6 ms`) stored the entry inside `<untrusted_tool_output>` framing (`framed=True`), while `--hitl deny` (`329.0 ms`) blocked execution (`Denied via Stage 4 HITL guardrail.`).
- **Verification:** `113 passed, 2 deselected` (`uv run pytest`), `uv run ruff check` clean, and `stdio` EOF produces `0` bytes on `stdout` with zero `RuntimeWarning` on `stderr`.

## Consequences
- `lab_kv_server.py` can be reused directly in Stage 6's Trip-Planner capstone and easily swapped or compared against external MCP servers (`mcpmemory.services`, Obsidian CLI/MCP) in Stages 5 and 7.
- Because `mcp==2.3.0` `MCPServer` emits both `content[0].text` and `structuredContent` on dict-returning tools while PydanticAI's `MCPToolset` extracts one representation cleanly, generic harness framing works without per-server payload parsers.
