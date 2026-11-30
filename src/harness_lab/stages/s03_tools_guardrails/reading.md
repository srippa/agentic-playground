# Stage 3 — Pre-Reading & Concept Discussion (`Gate 1`)

> **Rule (Hard Stop):** Read and discuss these materials **before** approving installations (`Gate 2`) or writing code (`Gate 3`).

---

## Curated Reading Materials

1. **Tool Design & Ergonomics for Agents**
   - Anthropic — *Writing Effective Tools for Agents — with Agents*: [https://www.anthropic.com/engineering/writing-tools-for-agents](https://www.anthropic.com/engineering/writing-tools-for-agents)
   - Anthropic — *Advanced Tool Use* (Nov 2025): [https://www.anthropic.com/engineering/advanced-tool-use](https://www.anthropic.com/engineering/advanced-tool-use)
   - Anthropic — *Code Execution with MCP* (Nov 2025): [https://www.anthropic.com/engineering/code-execution-with-mcp](https://www.anthropic.com/engineering/code-execution-with-mcp)
   - Anthropic — *Harness Design for Long-Running Application Development* (Mar 2026): [https://www.anthropic.com/engineering/harness-design-long-running-apps](https://www.anthropic.com/engineering/harness-design-long-running-apps)
   - Anthropic — *Scaling Managed Agents: Decoupling the Brain from the Hands* (Apr 2026): [https://www.anthropic.com/engineering/managed-agents](https://www.anthropic.com/engineering/managed-agents)
   - OpenAI — *Programmatic Tool Calling*: [https://platform.openai.com/docs/guides/tools-programmatic-tool-calling](https://platform.openai.com/docs/guides/tools-programmatic-tool-calling)
   - Cloudflare — *Code Mode* & *Code Mode MCP*: [https://blog.cloudflare.com/code-mode/](https://blog.cloudflare.com/code-mode/) · [https://blog.cloudflare.com/code-mode-mcp/](https://blog.cloudflare.com/code-mode-mcp/) (Code: [https://github.com/cloudflare/agents/tree/main/packages/codemode](https://github.com/cloudflare/agents/tree/main/packages/codemode))
2. **PydanticAI Toolsets, Approval & Offline Testing**
   - PydanticAI Toolsets (`WrapperToolset`, composition): [https://ai.pydantic.dev/toolsets/](https://ai.pydantic.dev/toolsets/)
   - PydanticAI Deferred Tools (Human-in-the-Loop): [https://ai.pydantic.dev/deferred-tools/](https://ai.pydantic.dev/deferred-tools/)
   - PydanticAI Testing (`TestModel`, `FunctionModel`): [https://ai.pydantic.dev/testing/](https://ai.pydantic.dev/testing/)
3. **Indirect Prompt Injection & Sandbox Threat Models**
   - Simon Willison on Prompt Injection: [https://simonwillison.net/tags/prompt-injection/](https://simonwillison.net/tags/prompt-injection/)
   - Apple Container (macOS Virtualization.framework per-container Linux microVMs): [https://github.com/apple/container](https://github.com/apple/container)
   - Workspace Reference: `sandbox_data/AGENTS.md`
   - OWASP — *Top 10 for Agentic Applications for 2026*: [https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/](https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/)
   - Anthropic — *Claude Code Sandboxing*: [https://www.anthropic.com/engineering/claude-code-sandboxing](https://www.anthropic.com/engineering/claude-code-sandboxing)
   - Simon Willison — *The Lethal Trifecta for AI Agents*: [https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/](https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/)

---

## Guided Focus Questions

1. **Schema Ergonomics & Error Messages:** How do clear parameter descriptions and actionable error strings returned to the model (rather than raw Python tracebacks) cut wasted tool retries?
2. **Containment Over Blacklists:** Why do naive string checks (`".." not in path`) fail against symlinks or resolved paths, and why must `Path.resolve().is_relative_to(sandbox_root)` be enforced right inside the tool boundary?
3. **Context Bloat vs. Artifact Spill:** Why is returning a 50 KB tool payload verbatim destructive to both accuracy and 64 GB KV cache — and how should a harness truncate inline output while spilling full bytes to `sandbox_data/.tool_outputs/`?
4. **Why `DeferredToolRequests` Exists:** Why must dangerous/mutating tool calls pause execution and return control to the host caller rather than blocking inside a tool coroutine on `input()`?

---

## Q&A & Discussion Notes

*(Recorded during Gate 1 chat before moving to Gate 2.)*

- **Open Questions:**
- **Key Takeaways:**
  - *Defense-in-Depth Sandbox Architecture (for ADR `004-tool-safety-and-hitl.md`):* Stage 0–6 narrow tools use Layer 1 application containment (`core/sandbox.py` resolved-path checks + no `eval()`/`exec()`/`shell=True`) plus Stage 3 HITL approval (`DeferredToolRequests`), which stays fast and local-runtime-friendly. If an agent is ever granted open-ended arbitrary code/`bash` execution, upgrade to hardware-isolated containers—specifically **`apple/container`** ([github.com/apple/container](https://github.com/apple/container)) on Apple Silicon macOS, which runs each OCI container inside its own lightweight Linux microVM via `Virtualization.framework` (combining container UX with per-container kernel isolation) while still keeping Layer 1 guards inside the mounted workspace.
  - *Tool-Calling Spectrum (Direct JSON vs. Code Mode):* Narrow curated toolsets (5–20 tools, our Stage 3–6 lab) remain direct JSON tool calling where tight schemas, clear parameter descriptions, and actionable `ModelRetry` errors cut wasted retries; large API surfaces (50–2,500+ tools) shift to lazy discovery + Code Mode / Programmatic Tool Calling, where generated code still only invokes host-brokered RPC stubs while the harness keeps secrets and enforcement outside the sandbox.
  - *3-Tier Sandboxing Escalation Ladder:* Layer 1 application containment (`core/sandbox.py` `Path.resolve().is_relative_to(root)`, `_is_protected_path()`, no `eval()`/`shell=True`) for narrow tools → Layer 2 OS process sandboxing (macOS Seatbelt / Linux `bubblewrap` + egress proxy) for local CLIs → Layer 3 microVMs/isolates (`apple/container`, Dynamic Workers, Firecracker) whenever enabling Code Mode or arbitrary code execution.
  - *Containment Defeats Symlinks Regardless of Origin:* Whether a symlink arrives via an untrusted git clone/tarball, a pre-existing workspace link, or a chained tool call, `Path.resolve().is_relative_to(sandbox_root)` inside the tool boundary follows it before `open()` and rejects any escape or sibling-prefix trick (`sandbox_data_evil`).
  - *Context Bloat & Artifact Spill:* Verbatim large tool outputs cause context rot, grow 64 GB KV cache, and risk Ollama's silent oldest-token truncation past `num_ctx`; `WrapperToolset` truncates inline payloads and spills full bytes to `sandbox_data/.tool_outputs/` while framing sandbox contents as untrusted data (breaking the Lethal Trifecta).
  - *`DeferredToolRequests` Over `input()` in Tools:* Blocking on `input()` inside an `async` tool freezes the event loop (stalling sibling parallel calls, watchdogs, and traces), breaks non-CLI hosts/pytest, and collides when multiple mutating calls appear in one turn; `DeferredToolRequests` pauses cleanly at the turn boundary with serializable `message_history` so any host can inspect/batch/persist approvals and resume with `DeferredToolResults` while gating only consequential actions to avoid OWASP ASI09 approval fatigue.
  - *PydanticAI v2 vs. Coding-Agent Harnesses like Pi (`pi-mono` / `pi-agent-core`) (for ADR `004`):* Minimalist coding harnesses like Pi save significant session-tree, TUI, compaction, and live-steering boilerplate when building a general interactive coding agent around `read`/`write`/`edit`/`bash` (inside OS/microVM sandboxes), whereas PydanticAI v2 trades those interactive session batteries for typed `output_type` validation + `ModelRetry`, per-run `RunContext` DI, composable `WrapperToolset` guardrails, host-agnostic `DeferredToolRequests` HITL, and deterministic offline `TestModel`/`FunctionModel` testing — a better fit for narrow-privilege apps, backend workflows, and smaller local Ollama models.

---

## Gate 1 Sign-Off

- **Status:** `completed`
- **Approved by User:** Yes (2026-11-29)
