"""Offline deterministic tests for Stage 2 Part 2.3 comparator, `--step` debugger & CLI."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from rich.console import Console

from harness_lab import cli
from harness_lab.config import load_config
from harness_lab.core.tracer import read_trace_events
from harness_lab.core.wire_tap import REDACTED_VALUE
from harness_lab.stages.s02_manual_vs_iter.run import (
    render_stage2_report,
    run_stage2,
)
from harness_lab.stages.s02_manual_vs_iter.track_a_loop import FinalAnswer

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_run_stage2_offline_multi_hop_both_tracks_and_bindings(tmp_path: Path) -> None:
    config = load_config(REPO_ROOT / "models.toml")
    report = asyncio.run(
        run_stage2(
            config,
            profile_name="workhorse",
            mode="both",
            scenario="multi-hop",
            offline=True,
            traces_dir=tmp_path,
        )
    )

    assert report.track_a is not None
    assert report.track_b is not None
    assert report.track_a.stop_reason == "completed"
    assert report.track_b.stop_reason == "completed"
    assert isinstance(report.track_a.output, FinalAnswer)
    assert isinstance(report.track_b.output, FinalAnswer)
    assert report.track_a.output.answer == "1200 USD equals 183000 JPY."
    assert report.track_b.output.answer == "1200 USD equals 183000 JPY."

    matched_ids = {(b.track, b.tool_call_id) for b in report.tool_call_bindings if b.matched}
    for track_label in ("Track A", "Track B"):
        for tc_id in ("call_budget", "call_rate", "call_math"):
            assert (track_label, tc_id) in matched_ids

    assert report.trace_path is not None
    events = read_trace_events(report.trace_path)
    assert len(events) == 6
    assert events[0].request_headers.get("authorization") == REDACTED_VALUE

    console = Console(record=True, width=120)
    render_stage2_report(report, console, xray=True)
    rendered = console.export_text()
    assert "Track A vs. Track B Summary" in rendered
    assert "call_budget" in rendered
    assert "final_result" in rendered


def test_run_stage2_offline_self_correct_and_chaos_scenarios(tmp_path: Path) -> None:
    config = load_config(REPO_ROOT / "models.toml")

    self_correct = asyncio.run(
        run_stage2(
            config,
            profile_name="fast",
            mode="both",
            scenario="self-correct",
            offline=True,
            max_steps=6,
            max_output_retries=2,
            traces_dir=tmp_path,
        )
    )
    assert self_correct.track_a is not None
    assert self_correct.track_b is not None
    assert self_correct.track_a.stop_reason == "completed"
    assert self_correct.track_b.stop_reason == "completed"
    assert self_correct.track_a.output_retries_used == 1
    assert any(
        ev.hook == "on_output_validate_error" for ev in self_correct.track_b.capability_events
    )

    chaos = asyncio.run(
        run_stage2(
            config,
            profile_name="chaos",
            mode="both",
            scenario="chaos",
            offline=True,
            max_steps=6,
            max_output_retries=1,
            traces_dir=tmp_path,
        )
    )
    assert chaos.track_a is not None
    assert chaos.track_b is not None
    assert chaos.track_a.stop_reason == "output_retries_exhausted"
    assert chaos.track_b.stop_reason == "output_retries_exhausted"
    assert chaos.track_a.output is None
    assert chaos.track_b.output is None


@pytest.mark.parametrize("output_mode", ["tool", "native", "prompted"])
def test_run_stage2_offline_streaming_and_output_modes(
    tmp_path: Path,
    output_mode: str,
) -> None:
    config = load_config(REPO_ROOT / "models.toml")
    report = asyncio.run(
        run_stage2(
            config,
            profile_name="workhorse",
            mode="both",
            scenario="multi-hop",
            output_mode=output_mode,  # type: ignore[arg-type]
            stream=True,
            offline=True,
            traces_dir=tmp_path,
        )
    )
    assert report.track_a is not None
    assert report.track_b is not None
    assert report.track_a.stop_reason == "completed"
    assert report.track_b.stop_reason == "completed"
    assert any(b.matched and b.tool_call_id == "call_math" for b in report.tool_call_bindings)


def test_run_stage2_step_debugger_inspect_and_abort(tmp_path: Path) -> None:
    config = load_config(REPO_ROOT / "models.toml")
    console = Console(record=True, width=120)
    commands = iter(["", "", "m", "w", "q"])

    report = asyncio.run(
        run_stage2(
            config,
            profile_name="workhorse",
            mode="pydantic",
            scenario="multi-hop",
            offline=True,
            step=True,
            traces_dir=tmp_path,
            console=console,
            input_fn=lambda _prompt: next(commands, "q"),
        )
    )

    assert report.track_a is None
    assert report.track_b is not None
    assert report.track_b.stop_reason == "aborted"
    assert report.track_b.output is None
    # Aborted at CallToolsNode -> safe_history strips trailing unanswered ToolCallPart response
    assert len(report.track_b.safe_history) == len(report.track_b.all_messages) - 1

    output_text = console.export_text()
    assert "[STEP #1] UserPromptNode" in output_text
    assert "Current Message History" in output_text
    assert "Latest Wire Event" in output_text


def test_cli_lab_stage_2_offline_xray_and_error_handling(tmp_path: Path) -> None:
    console = Console(record=True, width=120)
    rc = cli.main(
        [
            "stage",
            "2",
            "--config",
            str(REPO_ROOT / "models.toml"),
            "--profile",
            "workhorse",
            "--offline",
            "--xray",
            "--traces-dir",
            str(tmp_path),
        ],
        console=console,
    )
    assert rc == 0
    rendered = console.export_text()
    assert "Stage 2" in rendered
    assert "Track A vs. Track B Summary" in rendered
    assert "Redacted JSONL events written" in rendered

    bad_console = Console(record=True, width=120)
    rc_bad = cli.main(
        [
            "stage",
            "2",
            "--config",
            str(REPO_ROOT / "models.toml"),
            "--profile",
            "no-such-profile",
            "--offline",
        ],
        console=bad_console,
    )
    assert rc_bad == 2
