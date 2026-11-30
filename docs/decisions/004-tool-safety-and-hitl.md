# 004: Tool Sandboxing, `WrapperToolset` Guardrails & HITL Approval
Date: 2026-11-30 · Stage: 3 · Status: accepted

## Context
Stage 3 introduces real local tools (AST math, filesystem reads/writes, SQLite queries, and read-only subprocesses) alongside indirect prompt-injection, context-bloat, doom-loop, and human-in-the-loop (HITL) risks—including future RAG/Obsidian-vault workflows where notes contain untrusted clipped content or external links (Simon Willison's *Lethal Trifecta*). We needed defense-in-depth enforcement in Python infrastructure rather than system-prompt rules, composable middleware across future `MCPToolset` (Stage 4) and memory tools (Stage 5), and a clean choice between PydanticAI v2 and coding-agent harnesses such as Pi (`pi-mono` / `pi-agent-core`).

## Options
1. **3-Tier Sandboxing Ladder (Narrow Tools vs. Open Code Execution):**
   - *Option A:* Run all tools inside heavy per-call Linux VMs immediately, or rely on string blacklists (`".." not in path`) in prompts/tools.
   - *Option B (Chosen):* Enforce **Layer 1 application containment** (`core/sandbox.py` `Path.resolve().is_relative_to(sandbox_root)`, `_is_protected_path()`, whitelisted AST `eval_math`, SQLite `?mode=ro` + `PRAGMA query_only = ON`, `create_subprocess_exec(..., shell=False)`) for Stages 0–6 narrow tools, escalating to **Layer 2 OS sandboxing** (macOS Seatbelt / Linux `bubblewrap` + egress proxy) for local CLIs and **Layer 3 microVMs/isolates** (`apple/container` on Apple Silicon macOS, Dynamic Workers, Firecracker) if enabling Code Mode or arbitrary `python`/`bash` execution.
2. **Middleware & HITL Composition (`WrapperToolset` + `DeferredToolRequests`):**
   - *Option A:* Block inside tool coroutines on `input()`, hardcode checks inside each tool, and skip `WrapperToolset` ordering.
   - *Option B (Chosen):* Keep framework-free primitives in `tools/sandbox.py` and `tools/truncation.py`, and compose `ApprovalRequiredToolset` **outside** `GuardrailToolset(WrapperToolset)` (`for_run()` isolated `DoomLoopDetector`, `head+tail` truncation + `.tool_outputs/<safe_call_id>.txt` spill, nonced `<untrusted_tool_output>` framing, `ToolAuditEvent`), pausing mutating/unknown tools fail-closed via `DeferredToolRequests` / `DeferredToolResults` (`ToolDenied`).
3. **Tool-Level Abuse Guards & External Links:**
   - *Option A:* Rely on tool docstrings alone to forbid SSRF or exfiltration.
   - *Option B (Chosen):* Layer narrow parameter types (`Literal[...]`), `@toolset.tool(args_validator=...)`, argument-aware `approval_required_func`, and—when combining private vaults with external URLs—stateless zero-tool fetchers + HITL/URL provenance (breaking the Lethal Trifecta).
4. **Harness SDK Boundary (PydanticAI v2 vs. Pi):**
   - *Option A:* Switch to a `bash`-centric coding-agent harness like Pi (`pi-agent-core` / `pi-coding-agent`).
   - *Option B (Chosen):* Keep **PydanticAI v2** for typed `output_type` + `ModelRetry`, `RunContext[LabDeps]` DI, composable `WrapperToolset`, host-agnostic `DeferredToolRequests`, and deterministic `TestModel`/`FunctionModel` testing (accepting that we build session compaction/UI ourselves in Stage 5–6).

## Decision
- Implemented pure-Python `tools/sandbox.py`, `tools/truncation.py`, and `scripts/seed_fixtures.py` (zero `pydantic_ai` imports; `aiosqlite` skipped for Stage 3 in favor of stdlib `sqlite3` + `asyncio.to_thread` with `ENABLE_FTS5` verified).
- Implemented `tools/wrappers.py` (`LabDeps`, `GuardrailToolset`, fail-closed `ApprovalRequiredToolset` stacking) and `s03_tools_guardrails/run.py` + `lab stage 3` CLI pause/resume loop.

## Why
Gate 4 offline drills and security suites verify every invariant (`100 passed, 2 deselected` in `uv run pytest`; `uv run ruff check` clean):
- **Context Bomb (`--scenario context-bomb --max-inline-chars 2000`):** `off` sent `104,713` inline chars (`8,620/23` tokens), whereas `hard` and `spill` capped inline payloads to `2,201` chars (`312/23` and `313/26` tokens, >95% reduction) while preserving `TAIL-SENTINEL-42`; `spill` saved exact `104,512` raw bytes to `.tool_outputs/call_bomb_1.txt` (unframed).
- **HITL Pause/Resume & Fail-Closed Gating (`hitl-approve` / `hitl-deny` / `TestModel`):** Read-only `read_file` ran immediately (`0.3 ms`); mutating `write_note` and unregistered tools paused via `DeferredToolRequests`, wrote `43 bytes` to `notes/summary.md` only on approval, and left `0` disk/audit executions on `--hitl deny` (`2` rounds).
- **Prompt Injection, SSRF & Doom-Loop (`tests/test_stage3_security.py` + `doom-loop` drill):** Hijacked `FunctionModel` attempts (`../outside/secret.txt`, symlink `escape_link.txt`, `grep -f`, `DROP TABLE experiments`, `__import__('os')`, `ls -a ../`, `wc -l escape_link.txt`) all failed via `ModelRetry` (`status="retry"`); `args_validator` blocked `127.0.0.1` SSRF before HITL; `GuardrailToolset` tripped on the 3rd identical `read_file` call (`doom_loop_blocked`).

## Consequences
- **Easier later:** Stage 4 `MCPToolset` and Stage 5 RAG/memory tools plug directly inside `build_guarded_toolset()` with uniform spill, framing, doom-loop, and HITL protection.
- **Watch-outs:** In `pydantic-ai==2.75.0`, tool-raised `ModelRetry` arrives in `ToolReturnPart(outcome='retried')` (not `RetryPromptPart`), and `result.usage` is a property; Layer 1 path checks do not isolate untrusted arbitrary code execution, which requires Layer 2/3 (`Seatbelt` / `apple/container`).
