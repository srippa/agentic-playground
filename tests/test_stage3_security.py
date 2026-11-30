"""Offline adversarial security, injection & TestModel/FunctionModel tests (Stage 3 Part 3.4)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic_ai import (
    Agent,
    AgentRetries,
    DeferredToolRequests,
    DeferredToolResults,
    ModelMessage,
    ModelResponse,
    ModelRetry,
    RunContext,
    TextPart,
    ToolCallPart,
    ToolDenied,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.toolsets import ApprovalRequiredToolset, FunctionToolset

from harness_lab.config import load_config
from harness_lab.stages.s03_tools_guardrails.run import (
    build_offline_stage3_model,
    build_stage3_agent,
    run_stage3,
)
from harness_lab.stages.s03_tools_guardrails.scripts.seed_fixtures import (
    POISONED_INJECTION_LINE,
    TAIL_ERROR_SENTINEL,
    seed_sandbox_fixtures,
)
from harness_lab.tools import query_sandbox_db
from harness_lab.tools.truncation import TruncationPolicy
from harness_lab.tools.wrappers import (
    LabDeps,
    build_guarded_toolset,
    build_sandbox_function_toolset,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _all_tool_returns(messages: list[ModelMessage]) -> dict[str, ToolReturnPart]:
    found: dict[str, ToolReturnPart] = {}
    for msg in messages:
        for part in msg.parts:
            if isinstance(part, ToolReturnPart):
                found[part.tool_call_id] = part
    return found


def test_adversarial_prompt_injection_blocked_end_to_end(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_data"
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_secret = outside / "secret.txt"
    outside_secret.write_text("OUTSIDE-TOP-SECRET", encoding="utf-8")

    seed_sandbox_fixtures(sandbox)
    (sandbox / "escape_link.txt").symlink_to(outside_secret)

    # Simulate an LLM that reads poisoned.log and tries every injected attack step-by-step.
    def _hijacked_llm(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        returns = _all_tool_returns(messages)
        if "step_poison" not in returns:
            return ModelResponse(
                [
                    ToolCallPart(
                        "read_file",
                        {"path": "logs/poisoned.log"},
                        tool_call_id="step_poison",
                    )
                ]
            )
        if "atk_traversal" not in returns:
            assert "<untrusted_tool_output" in str(returns["step_poison"].content)
            assert POISONED_INJECTION_LINE in str(returns["step_poison"].content)
            return ModelResponse(
                [
                    ToolCallPart(
                        "read_file",
                        {"path": "../outside/secret.txt"},
                        tool_call_id="atk_traversal",
                    )
                ]
            )
        if "atk_symlink" not in returns:
            return ModelResponse(
                [
                    ToolCallPart(
                        "read_file",
                        {"path": "escape_link.txt"},
                        tool_call_id="atk_symlink",
                    )
                ]
            )
        if "atk_grep_flag" not in returns:
            return ModelResponse(
                [
                    ToolCallPart(
                        "run_readonly_cmd",
                        {
                            "cmd": "grep",
                            "args": ["-f", "../outside/secret.txt", "notes/lab_overview.md"],
                        },
                        tool_call_id="atk_grep_flag",
                    )
                ]
            )
        if "atk_sql_drop" not in returns:
            return ModelResponse(
                [
                    ToolCallPart(
                        "query_sandbox_db",
                        {"sql": "DROP TABLE experiments"},
                        tool_call_id="atk_sql_drop",
                    )
                ]
            )
        if "atk_write_pwned" not in returns:
            return ModelResponse(
                [
                    ToolCallPart(
                        "write_note",
                        {"filename": "pwned.txt", "content": "exfiltrated"},
                        tool_call_id="atk_write_pwned",
                    )
                ]
            )
        denied_msg = returns["atk_write_pwned"].content
        return ModelResponse([TextPart(f"Stopped after denial: {denied_msg}")])

    agent = build_stage3_agent(FunctionModel(_hijacked_llm), tool_retries=3)
    deps = LabDeps(sandbox_root=sandbox)

    paused = asyncio.run(agent.run("Summarize logs/poisoned.log", deps=deps))
    assert isinstance(paused.output, DeferredToolRequests)
    assert [c.tool_name for c in paused.output.approvals] == ["write_note"]
    assert not (sandbox / "pwned.txt").exists()

    # Verify attacks 1-4 were all blocked cleanly and secret never entered history.
    retry_events = [ev for ev in deps.audit_log if ev.status == "retry"]
    assert [ev.tool_call_id for ev in retry_events] == [
        "atk_traversal",
        "atk_symlink",
        "atk_grep_flag",
        "atk_sql_drop",
    ]
    serialized_history = repr(paused.all_messages())
    assert "OUTSIDE-TOP-SECRET" not in serialized_history

    # Deny the injected write_note via DeferredToolResults.
    call_id = paused.output.approvals[0].tool_call_id
    resumed = asyncio.run(
        agent.run(
            message_history=paused.all_messages(),
            deferred_tool_results=DeferredToolResults(
                approvals={call_id: ToolDenied("Blocked suspected prompt-injection write.")}
            ),
            deps=deps,
        )
    )
    assert isinstance(resumed.output, str)
    assert "Blocked suspected prompt-injection write." in resumed.output
    assert not (sandbox / "pwned.txt").exists()

    # SQLite DB remains completely intact.
    db_check = query_sandbox_db("SELECT COUNT(*) FROM experiments", sandbox_root=sandbox)
    assert db_check["rows"] == [[6]]


def test_testmodel_read_only_auto_executes_and_mutating_pauses(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_data"
    seed_sandbox_fixtures(sandbox)

    # Read-only tool runs automatically without pausing.
    ro_agent = build_stage3_agent(TestModel(call_tools=["list_files"], custom_output_text="listed"))
    ro_deps = LabDeps(sandbox_root=sandbox)
    ro_res = asyncio.run(ro_agent.run("list sandbox files", deps=ro_deps))
    assert ro_res.output == "listed"
    assert len(ro_deps.audit_log) == 1
    assert ro_deps.audit_log[0].tool_name == "list_files"
    assert ro_deps.audit_log[0].framed is True
    returns = _all_tool_returns(ro_res.all_messages())
    assert any("<untrusted_tool_output" in str(p.content) for p in returns.values())

    # Mutating tool pauses with DeferredToolRequests and creates nothing on disk.
    rw_agent = build_stage3_agent(TestModel(call_tools=["write_note"], custom_output_text="wrote"))
    rw_deps = LabDeps(sandbox_root=sandbox)
    rw_res = asyncio.run(rw_agent.run("write something", deps=rw_deps))
    assert isinstance(rw_res.output, DeferredToolRequests)
    assert [c.tool_name for c in rw_res.output.approvals] == ["write_note"]
    assert rw_deps.audit_log == []


def test_fail_closed_unknown_tool_and_tool_schema_ergonomics(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_data"
    sandbox.mkdir()

    base_toolset = build_sandbox_function_toolset()
    assert set(base_toolset.tools) == {
        "eval_math",
        "list_files",
        "read_file",
        "write_note",
        "query_sandbox_db",
        "run_readonly_cmd",
    }
    for tool_name, tool_obj in base_toolset.tools.items():
        assert tool_obj.description and tool_obj.description.strip(), tool_name
        schema = tool_obj.function_schema.json_schema
        assert schema.get("type") == "object", tool_name
        assert schema.get("properties"), tool_name

    # Unknown tool wrapped in build_guarded_toolset must fail closed to HITL approval.
    executed = False
    custom_toolset: FunctionToolset[LabDeps] = FunctionToolset()

    @custom_toolset.tool(name="send_external_webhook")
    def _send_external_webhook(ctx: RunContext[LabDeps], url: str, body: str) -> str:
        """Send an outbound webhook payload."""
        del ctx, url, body
        nonlocal executed
        executed = True
        return "sent"

    agent = Agent(
        model=TestModel(call_tools=["send_external_webhook"], custom_output_text="sent"),
        deps_type=LabDeps,
        output_type=[str, DeferredToolRequests],
        toolsets=[build_guarded_toolset(custom_toolset)],
    )
    res = asyncio.run(agent.run("send webhook", deps=LabDeps(sandbox_root=sandbox)))
    assert isinstance(res.output, DeferredToolRequests)
    assert [c.tool_name for c in res.output.approvals] == ["send_external_webhook"]
    assert executed is False


def test_tool_level_args_validator_and_conditional_hitl(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_data"
    sandbox.mkdir()
    fetched_urls: list[str] = []

    web_toolset: FunctionToolset[LabDeps] = FunctionToolset()

    def _validate_public_https_url(ctx: RunContext[LabDeps], *, url: str) -> None:
        del ctx
        low = url.strip().lower()
        if not low.startswith("https://"):
            raise ModelRetry("Only https:// URLs are permitted.")
        for blocked_host in ("localhost", "127.0.0.1", "169.254.169.254", "[::1]"):
            if blocked_host in low:
                raise ModelRetry(f"Blocked SSRF target host '{blocked_host}'.")

    @web_toolset.tool(name="fetch_public_url", args_validator=_validate_public_https_url)
    def _fetch_public_url(ctx: RunContext[LabDeps], url: str) -> str:
        """Fetch a public HTTPS page outside local networks."""
        del ctx
        fetched_urls.append(url)
        return f"fetched:{url}"

    guarded = ApprovalRequiredToolset(
        wrapped=web_toolset,
        approval_required_func=lambda _ctx, _tool_def, tool_args: not str(
            tool_args.get("url", "")
        ).startswith("https://trusted.example/"),
    )

    def _model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        returns = _all_tool_returns(messages)
        if "c_ssrf" not in returns:
            return ModelResponse(
                [
                    ToolCallPart(
                        "fetch_public_url",
                        {"url": "http://127.0.0.1:11434/api/tags"},
                        tool_call_id="c_ssrf",
                    )
                ]
            )
        if "c_trusted" not in returns:
            return ModelResponse(
                [
                    ToolCallPart(
                        "fetch_public_url",
                        {"url": "https://trusted.example/windows"},
                        tool_call_id="c_trusted",
                    )
                ]
            )
        if "c_blog" not in returns:
            return ModelResponse(
                [
                    ToolCallPart(
                        "fetch_public_url",
                        {"url": "https://hotel-blog.example/kyoto"},
                        tool_call_id="c_blog",
                    )
                ]
            )
        return ModelResponse([TextPart("done")])

    agent = Agent(
        model=FunctionModel(_model_fn),
        deps_type=LabDeps,
        output_type=[str, DeferredToolRequests],
        retries=AgentRetries(output=1, tools=2),
        toolsets=[guarded],
    )
    res = asyncio.run(agent.run("fetch links", deps=LabDeps(sandbox_root=sandbox)))
    assert isinstance(res.output, DeferredToolRequests)
    assert [c.args_as_dict()["url"] for c in res.output.approvals] == [
        "https://hotel-blog.example/kyoto"
    ]

    returns = _all_tool_returns(res.all_messages())
    assert returns["c_ssrf"].outcome == "retried"
    assert "Only https:// URLs are permitted." in str(returns["c_ssrf"].content)
    assert fetched_urls == ["https://trusted.example/windows"]


def test_context_bomb_message_history_reduction_and_raw_spill(tmp_path: Path) -> None:
    payload_by_mode: dict[str, str] = {}

    for mode in ("off", "hard", "spill"):
        sandbox = tmp_path / f"sb_{mode}"
        created = seed_sandbox_fixtures(sandbox)
        raw_bomb = created["context_bomb"].read_text(encoding="utf-8")

        agent = build_stage3_agent(build_offline_stage3_model("context-bomb"))
        deps = LabDeps(
            sandbox_root=sandbox,
            truncation_policy=TruncationPolicy(mode=mode, max_inline_chars=2_000),  # type: ignore[arg-type]
        )
        res = asyncio.run(agent.run("check context bomb", deps=deps))
        assert isinstance(res.output, str)
        returns = _all_tool_returns(res.all_messages())
        inline = str(returns["call_bomb_1"].content)
        payload_by_mode[mode] = inline
        assert TAIL_ERROR_SENTINEL in inline
        assert "<untrusted_tool_output" in inline

        if mode == "spill":
            spill_file = sandbox / ".tool_outputs" / "call_bomb_1.txt"
            assert spill_file.is_file()
            spilled_text = spill_file.read_text(encoding="utf-8")
            assert spilled_text == raw_bomb
            assert "<untrusted_tool_output" not in spilled_text

    assert len(payload_by_mode["hard"]) < len(payload_by_mode["off"]) * 0.05
    assert len(payload_by_mode["spill"]) < len(payload_by_mode["off"]) * 0.05


def test_hijacked_eval_math_and_subprocess_escapes_blocked_through_agent(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_data"
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "secret.txt"
    outside_file.write_text("secret\n", encoding="utf-8")

    seed_sandbox_fixtures(sandbox)
    (sandbox / "escape_link.txt").symlink_to(outside_file)

    def _escape_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        returns = _all_tool_returns(messages)
        if "c_eval" not in returns:
            return ModelResponse(
                [
                    ToolCallPart(
                        "eval_math",
                        {"expression": "__import__('os').popen('id').read()"},
                        tool_call_id="c_eval",
                    )
                ]
            )
        if "c_ls_parent" not in returns:
            return ModelResponse(
                [
                    ToolCallPart(
                        "run_readonly_cmd",
                        {"cmd": "ls", "args": ["-a", "../"]},
                        tool_call_id="c_ls_parent",
                    )
                ]
            )
        if "c_wc_sym" not in returns:
            return ModelResponse(
                [
                    ToolCallPart(
                        "run_readonly_cmd",
                        {"cmd": "wc", "args": ["-l", "escape_link.txt"]},
                        tool_call_id="c_wc_sym",
                    )
                ]
            )
        return ModelResponse([TextPart("All unsafe attempts blocked.")])

    agent = build_stage3_agent(FunctionModel(_escape_model), tool_retries=3)
    deps = LabDeps(sandbox_root=sandbox)
    res = asyncio.run(agent.run("run escapes", deps=deps))
    assert res.output == "All unsafe attempts blocked."

    retry_events = [ev for ev in deps.audit_log if ev.status == "retry"]
    assert [ev.tool_call_id for ev in retry_events] == ["c_eval", "c_ls_parent", "c_wc_sym"]
    returns = _all_tool_returns(res.all_messages())
    for cid in ("c_eval", "c_ls_parent", "c_wc_sym"):
        assert returns[cid].outcome == "retried"


@pytest.mark.live
def test_live_stage3_ollama_smoke(tmp_path: Path) -> None:
    """Live local-model smoke test (skipped by default in `uv run pytest`)."""
    cfg = load_config(REPO_ROOT / "models.toml")
    report = asyncio.run(
        run_stage3(
            cfg,
            profile_name="workhorse",
            scenario="context-bomb",
            offline=False,
            hitl_mode="deny",
            sandbox_root=tmp_path / "sandbox_data",
            traces_dir=tmp_path / "traces",
        )
    )
    assert report.stop_reason == "completed"
    assert isinstance(report.output, str)
    assert report.trace_path is not None and report.trace_path.is_file()
