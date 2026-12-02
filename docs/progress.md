# Lab Progress (`agentic-playground`)

**Current Stage:** Stage 5 — Short- & Long-Term Memory (`Gate 1: Pre-Reading Ready`)
**Active Cursor:** `Stage 5 → Gate 1` ([s05_memory_lab/reading.md](../src/harness_lab/stages/s05_memory_lab/reading.md))
**Resume in a New Conversation:** [docs/session-handoff.md](./session-handoff.md)
**Hardware Target:** MacBook Pro Apple Silicon (64 GB Unified Memory)
**Last Updated:** 2026-12-02

## Completed
- Architecture & curriculum plan finalized in `agentic-playground-agy.md` (Hybrid Lab: Pure Harness Lab Stages 0–5 + Multi-Agent Trip-Planner Mini-Capstone & Model Arena in Stage 6).
- Interactive Antigravity 4-Gate course scaffolding created:
  - `COURSE.md` (4-Gate course hub & copy-paste starter prompts)
  - `docs/session-handoff.md` (durable conversation handoff & copy-paste new-chat resume prompt)
  - Per-stage directories `src/harness_lab/stages/s00_foundations/` through `s06_observatory/` each containing `README.md`, `reading.md`, and `installation.md`.
- Antigravity workspace safety & customizations configured:
  - `AGENTS.md`, `sandbox_data/AGENTS.md`
  - `.agents/hooks.json`, `.agents/hooks/safety_gate.py`, `.agents/hooks/post_edit_guard.py`
  - `.agents/skills/stage-runner/SKILL.md`, `.agents/skills/local-runtime-guard/SKILL.md`
  - `.gitignore`, `.env.example`
- Governance & journal scaffolding created (`docs/progress.md`, `docs/decisions/README.md`, `notes/README.md`).
- **Stage 0 — Foundations (`s00_foundations`) implemented & verified offline (`31 passed, 1 deselected`, `ruff` clean):**
  - Tooling & env: `uv 0.13.10`, Python `3.13.18`, `Ollama.app 0.40.18` (model pulls deferred), `pyproject.toml`, `models.toml`, and living [models.md](../models.md) roster rationale.
  - Core infrastructure (Track A framework-free): `config.py`, `cli.py` (`lab profiles`, `lab doctor`, `lab version`), `core/tracer.py`, `core/wire_tap.py`, `core/sandbox.py`, and `s00_foundations/run.py`.
  - Gate 4 drills & ADR: `lab profiles` (`OK` vs. `OVER BUDGET` break-it), `lab doctor --xray` (redacted `traces/*.jsonl`), live `Ollama 0.40.18` verified via `uv run lab doctor --xray` (`traces/doctor-20261125T155906Z.jsonl`), and `docs/decisions/001-runtime-and-wire-tap.md` (`Status: accepted`).
- **Stage 1 — Raw HTTP vs. PydanticAI Model (`s01_raw_vs_pydantic`) implemented & verified offline (`53 passed, 1 deselected`, `ruff` clean):**
  - Dependencies: installed full `pydantic-ai==2.75.0` meta-package (Gate 2 approved; Ollama model pulls deferred).
  - Parts `1.1`–`1.3`: `track_a_raw.py` (framework-free `/v1/chat/completions`, SSE parser, `<think>` extraction, `cached_tokens`/`reasoning_tokens` usage), `track_b_pydantic.py` (`OpenAIChatModel`, `OllamaProvider`/`OpenAIProvider`, `debounce_by=None`, `ModelRequest`/`ModelResponse` summaries), and `run.py` + `lab stage 1 --xray` comparator.
  - Gate 4 drills & ADR: `--offline --stream --xray` (`fast`) and `--temperature`/`--reasoning-effort` (`bonsai-2.5`) verified redacted `traces/s01-*.jsonl` and exposed Track A stripping `<think>` vs. Track B re-sending `ThinkingPart` on Turn 2; [002-model-config-and-thinking.md](./decisions/002-model-config-and-thinking.md) (`Status: accepted`).
- **Stage 2 — Manual ReAct vs. `Agent.iter()` (`s02_manual_vs_iter`) implemented & verified offline (`75 passed, 1 deselected`, `ruff` clean):**
  - Parts `2.1`–`2.3`: `tools.py` (safe AST `eval_math`, `zoneinfo` `get_current_time`, `lookup_kv`), `track_a_loop.py` (framework-free `while` loop, SSE tool-call fragment assembler, Pydantic `ValidationError` retries), `track_b_iter.py` (`Agent.iter()`, `ToolOutput`/`NativeOutput`/`PromptedOutput`, `HarnessObserverCapability` with `for_run()` isolation, `UsageLimits`, `sanitize_history_for_resume`), and `run.py` + `lab stage 2` comparator (`--step`, `--xray`, `multi-hop`/`self-correct`/`chaos`).
  - Gate 4 drills & ADR: verified multi-hop streaming (`traces/s02-20261129T114813Z.jsonl`, `6` redacted events), `self-correct` + `NativeOutput` (`json_schema`), `PromptedOutput` (`json_object`), and `chaos` retry exhaustion (`output_retries_exhausted`); [003-loop-and-structured-output.md](./decisions/003-loop-and-structured-output.md) (`Status: accepted`, including Stage 3+ Track B-first pivot).
- **Stage 3 — Tools, Sandboxing & HITL (`s03_tools_guardrails`) implemented & verified offline (`100 passed, 2 deselected`, `ruff` clean):**
  - Dependencies: verified stdlib `sqlite3` `ENABLE_FTS5` (`Python 3.13.18`); skipped `aiosqlite` until Stage 5.
  - Parts `3.1`–`3.4`: `tools/sandbox.py` (AST `eval_math`, resolved-path `list_files`/`read_file`/`write_note`, read-only `?mode=ro` `query_sandbox_db`/`aquery_sandbox_db`, `shell=False` allowlisted `run_readonly_cmd`), `scripts/seed_fixtures.py`, `tools/truncation.py` (3-mode truncation + `.tool_outputs/` spill, nonced framing, fail-closed permissions, `DoomLoopDetector`), `tools/wrappers.py` (`LabDeps`, `GuardrailToolset` with `for_run()` isolation, `ApprovalRequiredToolset`), `s03_tools_guardrails/run.py` + `lab stage 3`, and `TestModel`/`FunctionModel` security suite.
  - Gate 4 drills & ADR: verified 3-way `context-bomb` (`104,713` inline chars `off` vs. `2,201` chars + `104,512`-byte raw `.tool_outputs/call_bomb_1.txt` `spill`), `hitl-approve`/`hitl-deny` pause/resume, `injection` + `test_stage3_security.py` (`6 passed, 1 deselected`), and `doom-loop` tripwire; [004-tool-safety-and-hitl.md](./decisions/004-tool-safety-and-hitl.md) (`Status: accepted`).
- **Stage 4 — MCP Glass Box (`s04_mcp_glassbox`) implemented & verified offline (`113 passed, 2 deselected`, `ruff` clean):**
  - Dependencies: declared official `mcp>=2.3.0` (`mcp==2.3.0` `MCPServer` chosen over standalone `fastmcp`; `npx` Inspector skipped).
  - Parts `4.1`–`4.3`: `mcp_servers/lab_kv_server.py` (sandboxed SQLite KV server exposing 5 tools, 2 resources `kv://schema` & `kv://recent-entries`, and prompt `audit_entries`, with PEP 562 lazy init + `stderr`-only logging), `mcp_servers/raw_mcp_client.py` (framework-free `stdio` stream tap capturing `McpWireFrame` JSONL traces + OpenAI tool translation), `s04_mcp_glassbox/track_b_mcp.py` (`MCPToolset` `.prefixed("mcp")` + `.filtered(...)` + Stage 3 `ApprovalRequiredToolset(GuardrailToolset(...))` + ASGI/loopback `StreamableHttpTransport`), and `s04_mcp_glassbox/run.py` + `lab stage 4`.
  - Gate 4 drills & ADR: verified `roundtrip` (`15` JSON-RPC frames in `traces/s04-20261202T091719Z-mcp.jsonl`, Track B `stdio` `323.8 ms`), `filtered` (`9` total tools, `writes_hidden=True`), `hitl` approve/deny (`mcp_kv_set`), and `http-probe` (`44.9 ms` ASGI `streamable-http`); [005-mcp-architecture-and-transport.md](./decisions/005-mcp-architecture-and-transport.md) (`Status: accepted`).

## Stage × Gate × Parts Progress Matrix

| Stage | Directory | Gate 1 (`reading.md`) | Gate 2 (`installation.md`) | Gate 3 (Coding Parts) | Gate 4 (Drills, ADR & Progress) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Stage 0** | [s00_foundations](../src/harness_lab/stages/s00_foundations/README.md) | ✅ Done | ✅ Done (models deferred) | `0.1` ✅ `0.2` ✅ `0.3` ✅ `0.4` ✅ | `001-runtime-and-wire-tap.md` ✅ Accepted |
| **Stage 1** | [s01_raw_vs_pydantic](../src/harness_lab/stages/s01_raw_vs_pydantic/README.md) | ✅ Done | ✅ Done (models deferred) | `1.1` ✅ `1.2` ✅ `1.3` ✅ | `002-model-config-and-thinking.md` ✅ Accepted |
| **Stage 2** | [s02_manual_vs_iter](../src/harness_lab/stages/s02_manual_vs_iter/README.md) | ✅ Done | ✅ Done (models deferred) | `2.1` ✅ `2.2` ✅ `2.3` ✅ | `003-loop-and-structured-output.md` ✅ Accepted |
| **Stage 3** | [s03_tools_guardrails](../src/harness_lab/stages/s03_tools_guardrails/README.md) | ✅ Done | ✅ Done (stdlib; aiosqlite skipped) | `3.1` ✅ `3.2` ✅ `3.3` ✅ `3.4` ✅ | `004-tool-safety-and-hitl.md` ✅ Accepted |
| **Stage 4** | [s04_mcp_glassbox](../src/harness_lab/stages/s04_mcp_glassbox/README.md) | ✅ Done | ✅ Done (`mcp==2.3.0` `MCPServer`; `fastmcp`/`npx` skipped) | `4.1` ✅ `4.2` ✅ `4.3` ✅ | `005-mcp-architecture-and-transport.md` ✅ Accepted |
| **Stage 5** | [s05_memory_lab](../src/harness_lab/stages/s05_memory_lab/README.md) | ⏳ Pending | ⬜ Not started | `5.1` ⬜ `5.2` ⬜ `5.3` ⬜ | `006-memory-and-compaction.md` ⬜ |
| **Stage 6** | [s06_observatory](../src/harness_lab/stages/s06_observatory/README.md) | ⬜ Not started | ⬜ Not started | `6.1` ⬜ `6.2` ⬜ `6.3` ⬜ `6.4` ⬜ `6.5` ⬜ | `007-eval-gatekeeper-and-capstone.md` ⬜ |
| **Stage 7 (Epilogue)** | [Real Travel Agent Blueprint](../COURSE.md#stage-7-epilogue--real-travel-agent-architecture--sw-stack-blueprint) | *(Synthesizes 0–6)* | *(Separate repo)* | Blueprint & SW Stack Planning ⬜ | `008-travel-agent-sw-stack.md` ⬜ |

## Active Stage & Next Action
- **Next:** Start **Stage 5 — Gate 1** by reviewing [src/harness_lab/stages/s05_memory_lab/reading.md](../src/harness_lab/stages/s05_memory_lab/reading.md) (context engineering, KV-cache stability, compaction, SQLite FTS5 + RRF, and `mcpmemory.services` / `Hindsight` / `MemPalace` / `Mem0` / Karpathy `LLM Wiki`).

## Open Questions
- **Resolved:** Python `3.13` (`3.13.18`) chosen and pinned; `uv 0.13.10`, `Ollama.app 0.40.18`, and Stage 0 Python packages installed.
- **Deferred by User:** Local Ollama model pulls are intentionally deferred until needed (e.g., `lab doctor` in Part 0.3 / Gate 4 or Stage 1).
- Penciled in `embeddinggemma-2:270m` (`https://gemma.ai/models/embeddinggemma/`) as the preferred `embed` candidate to revisit at Stage 5 Gate 2.
- **Post-Course Epilogue (Stage 7):** Added **Stage 7 (Epilogue) — Real Travel Agent: Architecture & SW Stack Blueprint** to [COURSE.md](../COURSE.md) to collaboratively design and pick the software stack for a production Travel Agent project to be built in a separate git repository (noting [obsidianmd/obsidian-skills](https://github.com/obsidianmd/obsidian-skills) — Bases, YAML frontmatter, and Obsidian CLI/Headless — as a key Obsidian integration candidate).
- **Stage 5 / Stage 7 Memory Reference:** Added [mcpmemory.services](https://mcpmemory.services/) (`doobidoo/mcp-memory-service`), [Hindsight](https://hindsight.ai/), [MemPalace](https://github.com/MemPalace/mempalace), and Karpathy's [LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) gist alongside `mem0.ai` in [s05_memory_lab/reading.md](../src/harness_lab/stages/s05_memory_lab/reading.md) as a 5-way comparison set for Stage 5 (SQLite+FTS5+RRF vs. off-the-shelf memory layers & compiled Markdown wikis) and Stage 7's Travel Agent SW stack.
