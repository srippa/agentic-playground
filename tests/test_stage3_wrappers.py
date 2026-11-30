"""Offline deterministic tests for Stage 3 Part 3.3 (`WrapperToolset` & HITL)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic_ai import DeferredToolRequests, DeferredToolResults, ToolDenied
from rich.console import Console

from harness_lab import cli
from harness_lab.config import load_config
from harness_lab.stages.s03_tools_guardrails.run import (
    build_offline_stage3_model,
    build_stage3_agent,
    make_cli_approval_handler,
    run_stage3,
)
from harness_lab.stages.s03_tools_guardrails.scripts.seed_fixtures import TAIL_ERROR_SENTINEL
from harness_lab.tools.truncation import TruncationPolicy
from harness_lab.tools.wrappers import LabDeps

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_guardrail_toolset_for_run_isolates_doom_loop_state(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_data"
    sandbox.mkdir()
    (sandbox / "notes").mkdir()
    (sandbox / "notes" / "lab_overview.md").write_text("line1\nline2\nline3\n", encoding="utf-8")

    agent = build_stage3_agent(build_offline_stage3_model("doom-loop"), max_identical_calls=3)

    deps1 = LabDeps(sandbox_root=sandbox)
    res1 = asyncio.run(agent.run("loop 1", deps=deps1))
    assert "doom-loop ModelRetry" in str(res1.output)
    assert any(ev.status == "doom_loop_blocked" for ev in deps1.audit_log)

    # Fresh run on the exact same Agent/GuardrailToolset gets an isolated DoomLoopDetector.
    deps2 = LabDeps(sandbox_root=sandbox)
    res2 = asyncio.run(agent.run("loop 2", deps=deps2))
    assert "doom-loop ModelRetry" in str(res2.output)
    ok_calls = [ev for ev in deps2.audit_log if ev.status == "ok"]
    blocked_calls = [ev for ev in deps2.audit_log if ev.status == "doom_loop_blocked"]
    assert len(ok_calls) == 2
    assert len(blocked_calls) == 1


@pytest.mark.parametrize("truncation_mode", ["spill", "hard", "off"])
def test_stage3_context_bomb_three_truncation_modes(
    tmp_path: Path,
    truncation_mode: str,
) -> None:
    config = load_config(REPO_ROOT / "models.toml")
    sandbox = tmp_path / f"sandbox_{truncation_mode}"

    report = asyncio.run(
        run_stage3(
            config,
            scenario="context-bomb",
            offline=True,
            truncation_mode=truncation_mode,  # type: ignore[arg-type]
            max_inline_chars=2_000,
            sandbox_root=sandbox,
            traces_dir=tmp_path / "traces",
        )
    )

    assert report.stop_reason == "completed"
    assert TAIL_ERROR_SENTINEL in report.output
    assert len(report.audit_log) == 1
    ev = report.audit_log[0]
    assert ev.tool_name == "read_file"
    assert ev.framed is True

    if truncation_mode == "off":
        assert ev.truncated is False
        assert ev.spill_path is None
    elif truncation_mode == "hard":
        assert ev.truncated is True
        assert ev.spill_path is None
    else:
        assert ev.truncated is True
        assert ev.spill_path == ".tool_outputs/call_bomb_1.txt"
        assert (sandbox / ".tool_outputs" / "call_bomb_1.txt").is_file()


def test_stage3_hitl_approve_pauses_only_mutating_write_note(tmp_path: Path) -> None:
    config = load_config(REPO_ROOT / "models.toml")
    sandbox = tmp_path / "sandbox_approve"

    report = asyncio.run(
        run_stage3(
            config,
            scenario="hitl-approve",
            offline=True,
            hitl_mode="approve",
            sandbox_root=sandbox,
            traces_dir=tmp_path / "traces",
        )
    )

    assert report.stop_reason == "completed"
    assert report.approval_rounds == 1
    assert len(report.decisions) == 1
    assert report.decisions[0].tool_name == "write_note"
    assert report.decisions[0].approved is True
    assert (sandbox / "notes" / "summary.md").read_text(encoding="utf-8").startswith(
        "Approved summary"
    )
    assert [ev.tool_name for ev in report.audit_log] == ["read_file", "write_note"]


def test_stage3_hitl_deny_triggers_model_adaptation_and_blocks_original_write(
    tmp_path: Path,
) -> None:
    config = load_config(REPO_ROOT / "models.toml")
    sandbox = tmp_path / "sandbox_deny"

    def _selective_handler(requests: DeferredToolRequests) -> DeferredToolResults:
        approvals: dict[str, bool | ToolDenied] = {}
        for call in requests.approvals:
            args = call.args_as_dict()
            if args.get("filename") == "notes/draft.md":
                approvals[call.tool_call_id] = ToolDenied(
                    "Use filename notes/summary_v2.md instead."
                )
            else:
                approvals[call.tool_call_id] = True
        return DeferredToolResults(approvals=approvals)

    report = asyncio.run(
        run_stage3(
            config,
            scenario="hitl-deny",
            offline=True,
            approval_handler=_selective_handler,
            sandbox_root=sandbox,
            traces_dir=tmp_path / "traces",
        )
    )

    assert report.stop_reason == "completed"
    assert report.approval_rounds == 2
    assert report.decisions[0].approved is False
    assert report.decisions[0].reason == "Use filename notes/summary_v2.md instead."
    assert report.decisions[1].approved is True
    assert not (sandbox / "notes" / "draft.md").exists()
    assert (sandbox / "notes" / "summary_v2.md").is_file()


def test_cli_stage3_offline_and_interactive_inspect_prompt(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_cli"
    console = Console(record=True, width=120)
    rc = cli.main(
        [
            "stage",
            "3",
            "--config",
            str(REPO_ROOT / "models.toml"),
            "--offline",
            "--scenario",
            "hitl-approve",
            "--hitl",
            "approve",
            "--sandbox-dir",
            str(sandbox),
        ],
        console=console,
    )
    assert rc == 0
    rendered = console.export_text()
    assert "Stage 3" in rendered
    assert "GuardrailToolset Audit Log" in rendered
    assert "DeferredToolRequests HITL Decisions" in rendered

    # Interactive handler supports Inspect -> Approve
    prompt_console = Console(record=True, width=120)
    inputs = iter(["i", "a"])
    handler = make_cli_approval_handler(prompt_console, input_fn=lambda _p: next(inputs))
    agent = build_stage3_agent(build_offline_stage3_model("hitl-approve"))
    deps = LabDeps(sandbox_root=sandbox, truncation_policy=TruncationPolicy(mode="spill"))
    paused = asyncio.run(agent.run("pause", deps=deps))
    assert isinstance(paused.output, DeferredToolRequests)
    res = handler(paused.output)
    assert list(res.approvals.values()) == [True]
    assert "write_note" in prompt_console.export_text()
