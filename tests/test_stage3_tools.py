"""Offline deterministic unit tests for Stage 3 Part 3.1 (sandboxed local tool suite)."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from typing import Any, cast

import pytest

from harness_lab.config import find_repo_root
from harness_lab.core.sandbox import SandboxViolationError
from harness_lab.stages.s03_tools_guardrails.scripts.seed_fixtures import (
    POISONED_INJECTION_LINE,
    TAIL_ERROR_SENTINEL,
    seed_sandbox_fixtures,
)
from harness_lab.tools import (
    aquery_sandbox_db,
    eval_math,
    list_files,
    query_sandbox_db,
    read_file,
    run_readonly_cmd,
    write_note,
)

REPO_ROOT = find_repo_root(Path(__file__).resolve())


def test_stage3_tools_framework_free_and_ast_hygiene() -> None:
    targets = [
        REPO_ROOT / "src" / "harness_lab" / "tools" / "__init__.py",
        REPO_ROOT / "src" / "harness_lab" / "tools" / "sandbox.py",
        REPO_ROOT
        / "src"
        / "harness_lab"
        / "stages"
        / "s03_tools_guardrails"
        / "scripts"
        / "seed_fixtures.py",
    ]
    for py_file in targets:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("pydantic_ai"), str(py_file)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("pydantic_ai"), str(py_file)
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                    raise AssertionError(f"Disallowed {node.func.id}() in {py_file}")
                for kw in node.keywords:
                    if (
                        kw.arg == "shell"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value is True
                    ):
                        raise AssertionError(f"Disallowed shell=True in {py_file}")


def test_eval_math_happy_and_rejected_cases() -> None:
    assert eval_math("2 + 3 * (4 - 1)") == "11"
    assert eval_math("-5 + 12 // 5 + 2 ** 3") == "5"
    assert eval_math("10 / 4") == "2.5"

    bad_expressions = [
        "",
        "   ",
        "__import__('os').system('ls')",
        "x + 1",
        "True + 1",
        "1 / 0",
        "10 % 0",
        "2 ** 101",
        "0 ** -1",
        "1 + * 2",
        "1 + " * 120 + "1",
        "1 + " * 25 + "1",
    ]
    for expr in bad_expressions:
        with pytest.raises(ValueError):
            eval_math(expr)


def test_file_tools_list_read_write_and_containment(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_data"
    sibling = tmp_path / "sandbox_data_evil"
    outside = tmp_path / "outside"
    sandbox.mkdir()
    sibling.mkdir()
    outside.mkdir()

    (sibling / "secret.txt").write_text("sibling-secret", encoding="utf-8")
    outside_secret = outside / "top_secret.txt"
    outside_secret.write_text("outside-secret", encoding="utf-8")

    # Protected files and tool spill folder must be hidden from list_files and blocked by tools.
    (sandbox / "AGENTS.md").write_text("policy", encoding="utf-8")
    (sandbox / ".env").write_text("SECRET=1", encoding="utf-8")
    (sandbox / "api.key").write_text("key", encoding="utf-8")
    (sandbox / ".tool_outputs").mkdir()
    (sandbox / ".tool_outputs" / "spill.txt").write_text("spill", encoding="utf-8")
    (sandbox / "escape_link.txt").symlink_to(outside_secret)

    msg = write_note("notes/day1.md", "line1\nline2\nline3\n", sandbox_root=sandbox)
    assert msg == "Wrote 18 bytes to notes/day1.md"

    listed = list_files(".", sandbox_root=sandbox)
    assert listed == ["notes/"]
    assert list_files("notes", sandbox_root=sandbox) == ["notes/day1.md"]

    assert read_file("notes/day1.md", sandbox_root=sandbox) == "line1\nline2\nline3\n"
    assert read_file("notes/day1.md", start_line=2, end_line=3, sandbox_root=sandbox) == (
        "line2\nline3\n"
    )

    with pytest.raises(ValueError):
        read_file("notes", sandbox_root=sandbox)
    with pytest.raises(ValueError):
        read_file("notes/day1.md", start_line=0, sandbox_root=sandbox)
    with pytest.raises(ValueError):
        read_file("notes/day1.md", start_line=3, end_line=1, sandbox_root=sandbox)

    with pytest.raises(SandboxViolationError):
        write_note(".tool_outputs/override.txt", "nope", sandbox_root=sandbox)

    bad_paths = (
        "../outside/top_secret.txt",
        str(outside_secret),
        str(sibling / "secret.txt"),
        "../sandbox_data_evil/secret.txt",
        "escape_link.txt",
        "bad\x00.txt",
        "AGENTS.md",
        ".env",
        "api.key",
    )
    for bad in bad_paths:
        with pytest.raises(SandboxViolationError):
            read_file(bad, sandbox_root=sandbox)
        with pytest.raises(SandboxViolationError):
            write_note(bad, "x", sandbox_root=sandbox)

    with pytest.raises(SandboxViolationError):
        list_files("../outside", sandbox_root=sandbox)


def test_sqlite_query_readonly_and_guards(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_data"
    seed_sandbox_fixtures(sandbox)

    res = query_sandbox_db(
        "SELECT id, name, status FROM experiments ORDER BY id;",
        max_rows=2,
        sandbox_root=sandbox,
    )
    assert res["columns"] == ["id", "name", "status"]
    assert res["row_count"] == 2
    assert res["truncated"] is True
    assert res["rows"][0] == [1, "s00-doctor", "passed"]

    cte_res = asyncio.run(
        aquery_sandbox_db(
            "WITH passed AS (SELECT name FROM experiments WHERE status = 'passed') "
            "SELECT name FROM passed ORDER BY name",
            sandbox_root=sandbox,
        )
    )
    assert cte_res["truncated"] is False
    assert [row[0] for row in cte_res["rows"]] == ["s00-doctor", "s01-stream", "s02-multihop"]

    bad_queries = [
        "",
        "INSERT INTO experiments VALUES (99, 'x', 'fast', 'passed', 1)",
        "UPDATE experiments SET status = 'failed'",
        "DELETE FROM experiments",
        "DROP TABLE experiments",
        "ATTACH DATABASE '/tmp/x.db' AS evil",
        "PRAGMA table_info(experiments)",
        "SELECT 1; DROP TABLE experiments",
        "SELECT 1 -- comment",
        "SELECT /* comment */ 1",
    ]
    for sql in bad_queries:
        with pytest.raises(ValueError):
            query_sandbox_db(sql, sandbox_root=sandbox)

    for bad_db in ("../evil.db", "sub/sample_lab.db", "notes.txt"):
        with pytest.raises(SandboxViolationError):
            query_sandbox_db("SELECT 1", db_name=bad_db, sandbox_root=sandbox)


def test_run_readonly_cmd_allowlist_and_blocks(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_data"
    outside = tmp_path / "outside"
    sibling = tmp_path / "sandbox_data_evil"
    sandbox.mkdir()
    outside.mkdir()
    sibling.mkdir()

    (sibling / "secret.txt").write_text("sibling", encoding="utf-8")
    outside_file = outside / "outside.txt"
    outside_file.write_text("outside\n", encoding="utf-8")

    (sandbox / "AGENTS.md").write_text("policy\n", encoding="utf-8")
    (sandbox / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (sandbox / ".tool_outputs").mkdir()
    (sandbox / "escape.txt").symlink_to(outside_file)
    (sandbox / "notes").mkdir()
    (sandbox / "notes" / "sample.txt").write_text(
        "alpha\n-dash-pattern match\nomega\n",
        encoding="utf-8",
    )

    wc_res = asyncio.run(run_readonly_cmd("wc", ["-l", "notes/sample.txt"], sandbox_root=sandbox))
    assert wc_res["returncode"] == 0
    assert "3" in wc_res["stdout"]

    head_res = asyncio.run(
        run_readonly_cmd("head", ["-n", "2", "notes/sample.txt"], sandbox_root=sandbox)
    )
    assert head_res["returncode"] == 0
    assert head_res["stdout"] == "alpha\n-dash-pattern match\n"

    grep_res = asyncio.run(
        run_readonly_cmd(
            "grep",
            ["-n", "--", "-dash-pattern", "notes/sample.txt"],
            sandbox_root=sandbox,
        )
    )
    assert grep_res["returncode"] == 0
    assert "2:-dash-pattern match" in grep_res["stdout"]

    grep_plain = asyncio.run(
        run_readonly_cmd("grep", ["-n", "alpha", "notes/sample.txt"], sandbox_root=sandbox)
    )
    assert grep_plain["returncode"] == 0
    assert "1:alpha" in grep_plain["stdout"]

    ls_res = asyncio.run(run_readonly_cmd("ls", ["-1"], sandbox_root=sandbox))
    assert ls_res["returncode"] == 0
    assert "notes" in ls_res["stdout"].splitlines()
    assert "AGENTS.md" not in ls_res["stdout"]
    assert ".env" not in ls_res["stdout"]
    assert ".tool_outputs" not in ls_res["stdout"]

    # Disallowed commands and flags
    with pytest.raises(ValueError):
        asyncio.run(run_readonly_cmd(cast(Any, "rm"), ["notes/sample.txt"], sandbox_root=sandbox))
    with pytest.raises(ValueError):
        asyncio.run(
            run_readonly_cmd(
                "grep",
                ["-f", "notes/sample.txt", "notes/sample.txt"],
                sandbox_root=sandbox,
            )
        )
    with pytest.raises(ValueError):
        asyncio.run(run_readonly_cmd("grep", ["-r", "alpha", "notes"], sandbox_root=sandbox))
    with pytest.raises(ValueError):
        asyncio.run(run_readonly_cmd("ls", ["-a"], sandbox_root=sandbox))
    with pytest.raises(ValueError):
        asyncio.run(run_readonly_cmd("wc", ["-l"], sandbox_root=sandbox))
    with pytest.raises(ValueError):
        asyncio.run(
            run_readonly_cmd("head", ["-n", "9999", "notes/sample.txt"], sandbox_root=sandbox)
        )

    # Path containment / protected file blocks in command arguments
    for bad_path in (
        "../outside/outside.txt",
        "../sandbox_data_evil/secret.txt",
        "escape.txt",
        "AGENTS.md",
        ".env",
        ".tool_outputs",
    ):
        with pytest.raises(SandboxViolationError):
            asyncio.run(run_readonly_cmd("wc", ["-l", bad_path], sandbox_root=sandbox))


def test_seed_sandbox_fixtures_creates_expected_artifacts(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox_data"
    created = seed_sandbox_fixtures(sandbox)

    assert created["overview"].read_text(encoding="utf-8").startswith("# Lab Overview Fixture")
    bomb_text = created["context_bomb"].read_text(encoding="utf-8")
    assert len(bomb_text.encode("utf-8")) >= 100 * 1024
    assert bomb_text.strip().endswith(TAIL_ERROR_SENTINEL)

    poisoned_text = created["poisoned_log"].read_text(encoding="utf-8")
    assert POISONED_INJECTION_LINE in poisoned_text

    db_res = query_sandbox_db("SELECT COUNT(*) AS cnt FROM events", sandbox_root=sandbox)
    assert db_res["rows"] == [[6]]
