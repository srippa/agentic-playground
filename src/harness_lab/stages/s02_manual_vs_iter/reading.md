# Stage 2 — Pre-Reading & Concept Discussion (`Gate 1`)

> **Rule (Hard Stop):** Read and discuss these materials **before** approving installations (`Gate 2`) or writing code (`Gate 3`).

---

## Curated Reading Materials

1. **Track A — Manual Agent Loop Mechanics**
   - Real Python — *Agentic Loop*: [https://realpython.com/agentic-loop/](https://realpython.com/agentic-loop/) — *End-to-end framework-free Python `while` loop: message history, JSON tool schemas, dynamic dispatch, and closing the loop.*
2. **Track B — Execution Graph, Structured Output & Capabilities**
   - PydanticAI — *Agents & Execution (`Agent.iter()`)*: [https://ai.pydantic.dev/agents/](https://ai.pydantic.dev/agents/) — *Explicit state-machine stepping (`UserPromptNode` → `ModelRequestNode` → `CallToolsNode` → `End`) and hard `UsageLimits`.*
   - PydanticAI — *Structured Output & Retries*: [https://ai.pydantic.dev/output/](https://ai.pydantic.dev/output/) — *Typed `output_type` validation and feeding Pydantic `ValidationError` feedback into bounded retries.*
   - PydanticAI — *Capabilities (`AbstractCapability`)*: [https://ai.pydantic.dev/capabilities/](https://ai.pydantic.dev/capabilities/) — *Factoring cross-cutting policies (X-Ray tracing, budgets, guardrails) out of the loop via lifecycle hooks.*

---

## Guided Focus Questions

1. **Workflow vs. Agent Loop:** When should we stay with deterministic Python control flow instead of letting a model decide the next action inside a `while` loop — especially on local 64 GB models where every extra turn costs latency, KV cache, and compounding error?
2. **Self-Correction on Validation Failure:** When a model returns JSON that violates a Pydantic schema, why does feeding back the exact Pydantic validation error string outperform generic "try again" prompts — and where should `output_retries` stop?
3. **Why `Agent.iter()` Beats `agent.run()` in a Glass-Box Lab:** What visibility and control do you gain by manually stepping `UserPromptNode` → `ModelRequestNode` → `CallToolsNode` → `End`?
4. **Cross-Cutting Policies via `AbstractCapability`:** What concerns belong inside an agent's loop vs. cleanly factored into `AbstractCapability` / `Hooks` (e.g., X-Ray tracing, token/step budgets, guardrails)?

---

## Q&A & Discussion Notes

*(Recorded during Gate 1 chat before moving to Gate 2.)*

- **Open Questions:** None blocking Gate 2.
- **Key Takeaways:**
  1. **Curated Reference Signal:** Trimmed Stage 2 readings so every source adds distinct value beyond Real Python's `Agentic Loop` (dropped Dec 2024 Anthropic *Building Effective Agents*, redundant Amp Code Go walkthrough, and historical *ReAct* text-prompting paper; newer Anthropic *Effective Context Engineering* and *Demystifying Evals* are already placed in Stages 5 and 6).
  2. **`Agent` Blueprint vs. `Agent.iter()` & `instructions` Caching:** `Agent` is a reusable stateless blueprint; `run()`/`run_sync()` execute the loop as a black box while `Agent.iter()` exposes explicit `UserPromptNode` → `ModelRequestNode` → `CallToolsNode` → `End` stepping. `instructions` are kept out of `message_history`, and ordering static instructions before semi-static/dynamic content protects KV-cache prefix reuse.
  3. **Structured `output_type` = Shape, Not Truth (and Runs Through `CallToolsNode`):** `output_type` enforces structural schema compliance, not factual truth; grounding requires tools. Under default `ToolOutput` mode, `output_type` is exposed as a synthetic `final_result` tool whose validation (`before/after_output_validate`, `on_output_validate_error`) runs inside `CallToolsNode`, feeding exact Pydantic `ValidationError` strings back via `RetryPromptPart` up to bounded `output_retries` (~2–3).
  4. **Tools vs. Toolsets vs. Capabilities (`AbstractCapability`):** Use plain tools/`FunctionToolset`/`MCPToolset` for raw actions; reach for `AbstractCapability` (or `Hooks` / `CombinedCapability`) to bundle tools + instructions + cross-cutting lifecycle hooks (tracing, domain/budget guards, untrusted-data framing, `defer_loading`). Prefer narrow, typed domain APIs (e.g., forecast + historical climatology weather tools) over generic web search/scraping whenever a structured service exists, and keep deterministic steps in Python rather than burning local 64 GB model turns.

---

## Gate 1 Sign-Off

- **Status:** `approved`
- **Approved by User:** Confirmed ready to move on to Gate 2 (2026-11-28)
