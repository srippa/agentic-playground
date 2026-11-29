# Stage 2 — Installations & Setup (`Gate 2`)

> **Rule (Hard Stop):** Review this plan and the official setup notes, ask questions, record conclusions below, and **wait for explicit user approval** before executing any install or model pull command.

---

## What Will Be Installed & Why

1. **No Mandatory Core Framework Installs:** Stage 2 builds directly on Stage 1's installed `pydantic-ai==2.75.0` full package and Track A's `httpx` + `pydantic`.
2. **Optional `tzdata` Package:** macOS already includes system `/usr/share/zoneinfo`, so `tzdata` is only needed if you want portable cross-platform IANA timezone data bundled inside the venv for timezone-aware scheduling/clock tools.
3. **Verify `pydantic-ai` v2 Loop & Capability Symbols:** Confirm `Agent.iter`, `AbstractCapability`, `Hooks`, and `UsageLimits` exist in the installed `pydantic-ai` version before authoring Track B.
4. **Optional Local `chaos` Model Tag (Ollama / LM Studio):** Our configured `chaos` profile in `models.toml` is `qwen3:4b` (~3.5 GB), an intentionally tiny/weaker local model used *only* for testing JSON schema retry exhaustion and malformed tool-call stress drills (optional/deferrable — never loaded concurrently with large models without checking our 64 GB memory budget).

---

## Official Installation Docs

- PydanticAI Agents & `Agent.iter()`: [https://ai.pydantic.dev/agents/](https://ai.pydantic.dev/agents/)
- PydanticAI Capabilities: [https://ai.pydantic.dev/capabilities/](https://ai.pydantic.dev/capabilities/)
- Ollama Library / Model Tags: [https://docs.ollama.com](https://docs.ollama.com)

---

## Proposed Commands (Pending Approval)

*(Do NOT execute until `Status: approved` below.)*

```zsh
# 1. Verify pydantic-ai v2 symbols already installed from Stage 1
uv run python -c "import pydantic_ai; from pydantic_ai import Agent, UsageLimits; from pydantic_ai.capabilities import AbstractCapability, Hooks; print(pydantic_ai.__version__, Agent.iter, AbstractCapability, Hooks, UsageLimits)"

# 2. Optional: add tzdata if needed for portable cross-platform timezone-aware tools
# uv add tzdata

# 3. Optional: pull configured chaos model tag (`qwen3:4b`, ~3.5 GB) for live retry/chaos drills (deferrable)
# ollama pull qwen3:4b
```

---

## Q&A & Discussion Log

- **Q1:** Should we install optional `tzdata` or pull the local `chaos` model (`qwen3:4b`) now?
- **A1:** Run the `pydantic-ai` v2 symbol check only; skip `tzdata` until actually needed (macOS already ships `/usr/share/zoneinfo`); defer pulling `qwen3:4b` until the stage where we load local models.

---

## Decisions & Approval

- **Status:** `approved`
- **Install `tzdata`?:** No (deferred unless needed; macOS provides system zoneinfo)
- **Chaos Model Tag Approved (if any):** Deferred to live-model stage (`qwen3:4b` remains configured in `models.toml`)
- **User Explicit Approval:** Approved symbol check only; skipped `tzdata` and deferred `qwen3:4b` pull (2026-11-29)

---

## Verification Output

```zsh
$ uv run python -c "import pydantic_ai; from pydantic_ai import Agent, UsageLimits; from pydantic_ai.capabilities import AbstractCapability, Hooks; print(pydantic_ai.__version__, Agent.iter, AbstractCapability, Hooks, UsageLimits)"
2.75.0 <function Agent.iter at 0x10d69bce0> <class 'pydantic_ai.capabilities.abstract.AbstractCapability'> <class 'pydantic_ai.capabilities.hooks.Hooks'> <class 'pydantic_ai.usage.UsageLimits'>
```
