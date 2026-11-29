# 003: Agent Loop, Structured Output Modes, Capabilities & Stage 3+ Track B Pivot
Date: 2026-11-29 · Stage: 2 · Status: accepted

## Context
Stage 2 compares a framework-free manual ReAct loop (`track_a_loop.py`) against PydanticAI v2's `Agent.iter()`, typed `output_type`, `UsageLimits`, and `AbstractCapability` (`track_b_iter.py`) while local Ollama model pulls remain deferred. We needed explicit step/retry circuit breakers, clean interrupt/abort safety without orphaned `ToolCallPart`s, clear tool-error vs. code-bug boundaries, and a decision on whether to maintain parallel Track A loops across Stages 3–6.

## Options
1. **Loop State Machine & Interrupt Safety:**
   - *Option A:* Run `agent.run()` as a black box and rely on `max_steps` alone.
   - *Option B (Chosen):* Drive `async with agent.iter(...)` node-by-node (`UserPromptNode` → `ModelRequestNode` → `CallToolsNode` → `End`) with `UsageLimits(request_limit=...)`, `retries=AgentRetries(output=..., tools=2)`, interactive `--step` inspection (`Enter` / `w` / `m` / `q`), and `sanitize_history_for_resume()` stripping any trailing `ModelResponse` containing unanswered `ToolCallPart`s on early abort.
2. **Structured Output Enforcement:**
   - *Option A:* Support only `ToolOutput` (`final_result` synthetic tool).
   - *Option B (Chosen):* Expose all three PydanticAI modes via `wrap_output_type()` (`ToolOutput`, `NativeOutput`, `PromptedOutput`) alongside Track A's prompt-embedded JSON schema + exact Pydantic `ValidationError` feedback loop so `--xray` reveals wire-protocol differences directly.
3. **Middleware Hooks & Tool Error Boundary:**
   - *Option A:* Embed tracing inside the loop body and catch `Exception` broadly in tool wrappers.
   - *Option B (Chosen):* Factor observation into `HarnessObserverCapability(AbstractCapability)` using `for_run()` per-run state isolation and an `event_sink` callback (avoiding `on_event`, which overrides `AbstractCapability.on_event` and forces streaming mode in `pydantic-ai==2.75.0`), while converting only recoverable model-input errors (`ValueError`, `KeyError`, `ZeroDivisionError`, `OverflowError`) into `ModelRetry` and letting unexpected code bugs fail loudly.
4. **Dual-Track Scope for Stages 3–6:**
   - *Option A:* Re-implement every future toolset, HITL gate, memory compactor, and multi-agent capstone twice (Track A + Track B).
   - *Option B (Chosen):* Keep Stages 0–2.1 as permanent framework-free glass-box baselines and build Stages 3–6 PydanticAI v2-first, relying on Stage 0 `WireTapTransport` (`--xray`) for wire transparency (with pure Python/SQLite engines where natural and an optional raw JSON-RPC peek in Stage 4).

## Decision
- Implemented Track A (`tools.py` with safe AST `eval_math`, `zoneinfo` `get_current_time`, `lookup_kv`; `track_a_loop.py` with SSE fragment assembly by `index` and bounded `ValidationError` retries), Track B (`track_b_iter.py` with `Agent.iter()`, `HarnessObserverCapability`, 3 output modes, and `sanitize_history_for_resume()`), and `run.py` + `lab stage 2` CLI (`--mode`, `--output-mode`, `--scenario`, `--step`, `--xray`).
- Retire parallel Track A agent loops starting in Stage 3 while preserving zero-`pydantic_ai` isolation in Stages 0–2.1.

## Why
Gate 4 offline verification and drills confirm every design invariant:
- `uv run pytest && uv run ruff check` passed `75 passed, 1 deselected in 0.76s` with zero lint issues (including AST check confirming zero `pydantic_ai` imports in `tools.py`, `track_a_loop.py`, and `__init__.py`).
- `uv run lab stage 2 --offline --stream --xray --profile workhorse` matched Track A (`3 steps`, `245/66` tokens) and Track B (`8 nodes`, `13 hooks`, `245/66` tokens) across parallel `call_budget`/`call_rate` + `call_math` bindings, exposing `ToolOutput`'s synthetic `final_result` tool in `tools[]`; `traces/s02-20261129T114813Z.jsonl` logged `6` events with `"authorization": "[REDACTED]"`.
- `uv run lab stage 2 --offline --xray --scenario self-correct --output-mode native --max-steps 6` recovered from both a missing KV key (`ModelRetry`) and `confidence=1.8` (`on_output_validate_error` → `RetryPromptPart`), sending `response_format={'type': 'json_schema', ...}`.
- `uv run lab stage 2 --offline --xray --mode pydantic --output-mode prompted` revealed `PromptedOutput` sending `response_format={'type': 'json_object'}` alongside the schema in instructions.
- `uv run lab stage 2 --offline --xray --profile chaos --scenario chaos --max-retries 1` terminated cleanly with `output_retries_exhausted` on both tracks (`70/24` tokens).

## Consequences
- **Easier later:** Stages 3–6 focus directly on production harness mechanics (`WrapperToolset`, `DeferredToolRequests` HITL, `MCPToolset`, `ProcessHistory` compaction, OTel, and Stage 6 capstone) without duplicating boilerplate loops.
- **Watch-outs:** Local Ollama silently truncates oldest tokens past `num_ctx` rather than erroring (addressed in Stage 3 `WrapperToolset` truncation and Stage 5 compaction); subclassing `AbstractCapability` must avoid colliding with `on_event`; live local-model `--xray` drills remain deferred until models are pulled.
