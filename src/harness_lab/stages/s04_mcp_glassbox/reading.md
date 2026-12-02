# Stage 4 — Pre-Reading & Concept Discussion (`Gate 1`)

> **Rule (Hard Stop):** Read and discuss these materials **before** approving installations (`Gate 2`) or writing code (`Gate 3`).

---

## Curated Reading Materials

1. **MCP Protocol Specification & Official Ecosystem**
   - Model Context Protocol Spec & Architecture: [https://modelcontextprotocol.io/](https://modelcontextprotocol.io/)
   - Official MCP Reference Servers: [https://github.com/modelcontextprotocol/servers](https://github.com/modelcontextprotocol/servers)
   - Official MCP Inspector: [https://github.com/modelcontextprotocol/inspector](https://github.com/modelcontextprotocol/inspector)
2. **Python Server & Client Tooling**
   - FastMCP Documentation: [https://gofastmcp.com/](https://gofastmcp.com/)
   - PydanticAI MCP Client Integration (`MCPToolset`): [https://ai.pydantic.dev/mcp/](https://ai.pydantic.dev/mcp/)
3. **Structured Courses**
   - DeepLearning.AI — *MCP: Build Rich-Context AI Apps with Anthropic*: [https://www.deeplearning.ai/short-courses/mcp-build-rich-context-ai-apps-with-anthropic](https://www.deeplearning.ai/short-courses/mcp-build-rich-context-ai-apps-with-anthropic)
   - Hugging Face — *MCP Course*: [https://huggingface.co/learn/mcp-course](https://huggingface.co/learn/mcp-course)

---

## Guided Focus Questions

1. **Tools vs. Direct Functions vs. CLI vs. MCP:** When does paying the MCP process/IPC boundary make architectural sense compared to plain Python tools in `tools/`?
2. **JSON-RPC 2.0 Handshake & Capabilities:** What is negotiated during `initialize` / `notifications/initialized`, and how do `tools`, `resources`, and `prompts` differ cleanly?
3. **Transport Tradeoffs (`stdio` vs. Streamable HTTP):** Why is `stdio` ideal for local sandboxed lab servers while Streamable HTTP replaces legacy HTTP+SSE for remote servers — and what stdout hygiene bug breaks `stdio` servers immediately? *(Hint: `print()` vs. `stderr`!)*
4. **Tool Name Collisions & Untrusted Schemas:** How can a malicious or bloated MCP server poison tool descriptions or bloat context, and how does `MCPToolset` prefixing + filtering defend against it?

---

## Q&A & Discussion Notes

*(Recorded during Gate 1 chat before moving to Gate 2.)*

- **Open Questions:** None blocking Gate 2.
- **Key Takeaways:**
  1. **Tools vs. Resources (and the Travel-App Hybrid):** Tools are model-controlled (`POST`/RPC); Resources are application/user-controlled (`GET` on addressable URIs). Because standard LLM APIs only expose native `tools` (not a native resource-read channel), the boundary feels blurry in practice. Strong apps use a **Hot Push + Cold Pull** split: push small, stable, high-signal context via MCP Resources at session start (KV-cache friendly) and pull volatile/filtered queries on demand via Tools.
  2. **Personal DB vs. Live Relevancy (Enrichment Pass + Dual Projections):** Separate a batch/on-demand **refresh pass** (stamping `source`, `status`, `verified_at`, keeping personal prose separate from machine-refreshed facts) from fast interactive chat. Strip raw URLs/HTML from the LLM view (`place_id` + compact facts) while preserving source URLs in the sidecar/DB for deterministic human verification (zero hallucinated URLs, smaller token/injection surface).
  3. **MCP Prompts vs. Agent Skills & Prompt Rot:** MCP Prompts are user-controlled server-generated templates (able to embed live server state); Skills (`SKILL.md`) are Git-tracked local bundles with model/user progressive disclosure. Capability-crutch prose rots across model upgrades in *both* Skills and MCP Prompts; keep prose thin/policy-only, push hard invariants into deterministic harness code, and ablation-test scaffolding on model upgrades (Stage 6 evals).
  4. **Direct Python Tools vs. MCP vs. CLI:** Direct in-process Python tools win for core high-frequency primitives like `read_file` (lowest latency, tight path containment, truncation, and nonced framing). MCP earns its IPC boundary for cross-host reuse, domain-aware storage (e.g., an Obsidian vault), or external systems — **but server-side quality does not replace harness-side guardrails** (tool subset filtering, prefixing, truncation/spill, HITL approval, and guarding against tool-description poisoning/"rug pulls"). Sandboxed CLI (`shell=False` / containers) offers the smallest context footprint for wide dev toolchains.
  5. **Transports (`stdio` vs. Streamable HTTP) & Connectors:** `stdio` (`1 client = 1 subprocess`, zero open ports, strict `stderr`-only logging because `stdout` IS the JSON-RPC wire) is the local default; Streamable HTTP (unified `/mcp` endpoint replacing legacy HTTP+SSE) is standard for remote servers *and* useful locally (`127.0.0.1`) when multiple local clients share one stateful/heavy daemon. Consumer "Connectors" are a UX/product layer (often wrapping remote MCP + managed OAuth, or proprietary native REST adapters), whereas MCP is the open wire protocol.

---

## Gate 1 Sign-Off

- **Status:** `approved` (2026-12-01)
- **Approved by User:** Yes (`"lets go to gate 2"`)
