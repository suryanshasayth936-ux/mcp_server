"""Comprehensive unit and integration tests for the read-only dev-utils MCP server."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

import server
from server import (
    MAX_SNIPPET_LINES,
    PathSecurityError,
    ToolInputError,
    list_files,
    mcp,
    read_file_snippet,
    search_todos,
)


@pytest.fixture
def sample_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a sample workspace and point server.PROJECT_ROOT at it."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    # Regular source and documentation files
    (workspace / "README.md").write_text(
        "# Sample Project\n\nTODO: Add architecture diagram\n",
        encoding="utf-8",
    )
    src_dir = workspace / "src"
    src_dir.mkdir()
    (src_dir / "app.py").write_text(
        "\n".join(
            [
                "def greet(name: str) -> str:",
                "    # TODO: support localization",
                '    return f"Hello, {name}"',
                "",
                "def divide(a: int, b: int) -> float:",
                "    # FIXME: handle ZeroDivisionError explicitly",
                "    return a / b",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (src_dir / "empty.txt").write_text("", encoding="utf-8")

    docs_dir = workspace / "docs"
    docs_dir.mkdir()
    (docs_dir / "notes.md").write_text("Nothing actionable here.\n", encoding="utf-8")

    empty_dir = workspace / "empty_dir"
    empty_dir.mkdir()

    # Noisy directories that must be ignored
    for noisy in (".git", ".venv", "__pycache__"):
        noisy_dir = workspace / noisy
        noisy_dir.mkdir()
        (noisy_dir / "ignored.py").write_text("# TODO: should never appear\n", encoding="utf-8")

    # Binary and non-UTF-8 files
    (workspace / "logo.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    (workspace / "bad_utf8.txt").write_bytes(b"\xff\xfe\xfd\x80")

    monkeypatch.delenv("MCP_ROOT", raising=False)
    monkeypatch.setattr(server, "PROJECT_ROOT", workspace)
    return workspace


# ---------------------------------------------------------------------------
# list_files tests
# ---------------------------------------------------------------------------


def test_list_files_ignores_noisy_directories(sample_workspace: Path) -> None:
    result = list_files(".")
    paths = [entry.path for entry in result.entries]

    assert result.directory == "."
    assert "README.md" in paths
    assert "src" in paths
    assert "src/app.py" in paths
    assert "docs/notes.md" in paths
    assert "empty_dir" in paths

    for ignored_prefix in (".git", ".venv", "__pycache__"):
        assert not any(p == ignored_prefix or p.startswith(f"{ignored_prefix}/") for p in paths)

    assert result.total_directories == 3  # docs, empty_dir, src
    assert result.total_files == 6


def test_list_files_subdirectory_returns_root_relative_paths(sample_workspace: Path) -> None:
    result = list_files("src")
    assert result.directory == "src"
    assert [entry.path for entry in result.entries] == ["src/app.py", "src/empty.txt"]
    assert result.total_files == 2
    assert result.total_directories == 0


def test_list_files_empty_directory(sample_workspace: Path) -> None:
    result = list_files("empty_dir")
    assert result.directory == "empty_dir"
    assert result.entries == []
    assert result.total_files == 0
    assert result.total_directories == 0


def test_list_files_missing_or_file_target(sample_workspace: Path) -> None:
    with pytest.raises(ToolInputError, match="does not exist"):
        list_files("nonexistent")

    with pytest.raises(ToolInputError, match="not a directory"):
        list_files("README.md")


# ---------------------------------------------------------------------------
# read_file_snippet tests
# ---------------------------------------------------------------------------


def test_read_file_snippet_full_and_paginated(sample_workspace: Path) -> None:
    full = read_file_snippet("src/app.py", start_line=1, max_lines=50)
    assert full.path == "src/app.py"
    assert full.start_line == 1
    assert full.end_line == 7
    assert full.total_lines == 7
    assert full.lines_returned == 7
    assert full.truncated is False
    assert full.lines[0].line_number == 1
    assert "1: def greet(name: str) -> str:" in full.content

    page = read_file_snippet("src/app.py", start_line=2, max_lines=3)
    assert page.start_line == 2
    assert page.end_line == 4
    assert page.lines_returned == 3
    assert page.truncated is True
    assert [line.line_number for line in page.lines] == [2, 3, 4]


def test_read_file_snippet_empty_file(sample_workspace: Path) -> None:
    result = read_file_snippet("src/empty.txt", start_line=1, max_lines=10)
    assert result.total_lines == 0
    assert result.lines_returned == 0
    assert result.end_line == 0
    assert result.truncated is False
    assert result.lines == []
    assert result.content == ""

    with pytest.raises(ToolInputError, match="empty file"):
        read_file_snippet("src/empty.txt", start_line=2, max_lines=10)


def test_read_file_snippet_missing_directory_and_binary_files(sample_workspace: Path) -> None:
    with pytest.raises(ToolInputError, match="does not exist"):
        read_file_snippet("missing.py")

    with pytest.raises(ToolInputError, match="is a directory"):
        read_file_snippet("src")

    with pytest.raises(ToolInputError, match="binary"):
        read_file_snippet("logo.bin")

    with pytest.raises(ToolInputError, match="valid UTF-8"):
        read_file_snippet("bad_utf8.txt")


@pytest.mark.parametrize(
    ("start_line", "max_lines", "expected_msg"),
    [
        (0, 10, "start_line"),
        (-3, 10, "start_line"),
        (True, 10, "start_line"),
        (1, 0, "max_lines"),
        (1, -1, "max_lines"),
        (1, MAX_SNIPPET_LINES + 1, "max_lines"),
        (1, False, "max_lines"),
        (99, 10, "exceeds total lines"),
    ],
)
def test_read_file_snippet_invalid_line_ranges(
    sample_workspace: Path,
    start_line: int,
    max_lines: int,
    expected_msg: str,
) -> None:
    with pytest.raises(ToolInputError, match=expected_msg):
        read_file_snippet("src/app.py", start_line=start_line, max_lines=max_lines)


# ---------------------------------------------------------------------------
# search_todos tests
# ---------------------------------------------------------------------------


def test_search_todos_finds_todo_and_fixme_and_skips_ignored(sample_workspace: Path) -> None:
    result = search_todos(".")
    assert result.directory == "."
    assert result.total_matches == 3

    matches_by_key = {(m.file, m.line, m.tag): m.text for m in result.matches}
    assert ("README.md", 3, "TODO") in matches_by_key
    assert ("src/app.py", 2, "TODO") in matches_by_key
    assert ("src/app.py", 6, "FIXME") in matches_by_key
    assert not any(m.file.startswith((".git/", ".venv/", "__pycache__/")) for m in result.matches)


def test_search_todos_empty_or_no_matches(sample_workspace: Path) -> None:
    empty_res = search_todos("empty_dir")
    assert empty_res.files_scanned == 0
    assert empty_res.total_matches == 0
    assert empty_res.matches == []

    docs_res = search_todos("docs")
    assert docs_res.files_scanned == 1
    assert docs_res.total_matches == 0


def test_search_todos_invalid_directory(sample_workspace: Path) -> None:
    with pytest.raises(ToolInputError, match="does not exist"):
        search_todos("missing_dir")

    with pytest.raises(ToolInputError, match="not a directory"):
        search_todos("README.md")


# ---------------------------------------------------------------------------
# Path traversal & symlink security tests
# ---------------------------------------------------------------------------


def test_rejects_relative_and_absolute_path_traversal(
    tmp_path: Path, sample_workspace: Path
) -> None:
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.txt"
    outside_file.write_text("# TODO: secret outside workspace\n", encoding="utf-8")

    traversal_inputs = [
        "../outside/secret.txt",
        "src/../../outside/secret.txt",
        str(outside_file),
        str(outside_dir),
        "/etc/passwd",
        "../outside",
    ]

    for bad_path in traversal_inputs:
        with pytest.raises(PathSecurityError, match="outside the project root"):
            list_files(bad_path)
        with pytest.raises(PathSecurityError, match="outside the project root"):
            read_file_snippet(bad_path)
        with pytest.raises(PathSecurityError, match="outside the project root"):
            search_todos(bad_path)


def test_rejects_and_skips_symlinks_escaping_root(
    tmp_path: Path, sample_workspace: Path
) -> None:
    outside_dir = tmp_path / "outside_target"
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.txt"
    outside_file.write_text("# FIXME: leaked via symlink\n", encoding="utf-8")

    file_link = sample_workspace / "escape_file.txt"
    file_link.symlink_to(outside_file)

    dir_link = sample_workspace / "escape_dir"
    dir_link.symlink_to(outside_dir)

    with pytest.raises(PathSecurityError, match="outside the project root"):
        read_file_snippet("escape_file.txt")

    with pytest.raises(PathSecurityError, match="outside the project root"):
        list_files("escape_dir")

    with pytest.raises(PathSecurityError, match="outside the project root"):
        search_todos("escape_dir")

    # Root listing and scanning must skip escaping symlinks without leaking contents
    listed_paths = [entry.path for entry in list_files(".").entries]
    assert "escape_file.txt" not in listed_paths
    assert "escape_dir" not in listed_paths

    todo_files = [match.file for match in search_todos(".").matches]
    assert "escape_file.txt" not in todo_files
    assert not any(path.startswith("escape_dir/") for path in todo_files)


def test_rejects_empty_and_null_byte_paths(sample_workspace: Path) -> None:
    with pytest.raises(ToolInputError, match="non-empty"):
        list_files("   ")

    with pytest.raises(PathSecurityError, match="null bytes"):
        read_file_snippet("README.md\x00.txt")


# ---------------------------------------------------------------------------
# MCPServer protocol-level verification
# ---------------------------------------------------------------------------


def test_mcp_server_registers_read_only_tools_and_executes(sample_workspace: Path) -> None:
    async def _run() -> None:
        tools = await mcp.list_tools()
        by_name = {tool.name: tool for tool in tools}
        assert set(by_name) == {"list_files", "read_file_snippet", "search_todos"}
        for tool in by_name.values():
            assert tool.annotations is not None
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.destructive_hint is False

        res = await mcp.call_tool("read_file_snippet", {"path": "README.md", "max_lines": 5})
        assert res.is_error is False
        assert res.structured_content is not None
        assert res.structured_content["path"] == "README.md"
        assert res.structured_content["total_lines"] == 3

        with pytest.raises(ToolError, match="outside the project root"):
            await mcp.call_tool("read_file_snippet", {"path": "../secret.txt"})

    asyncio.run(_run())


def test_mcp_root_env_var_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom_root = tmp_path / "custom_repo"
    custom_root.mkdir()
    (custom_root / "hello.py").write_text("# TODO: verify MCP_ROOT\n", encoding="utf-8")

    monkeypatch.setenv("MCP_ROOT", str(custom_root))
    listed = list_files(".")
    assert [entry.path for entry in listed.entries] == ["hello.py"]
    todos = search_todos(".")
    assert todos.total_matches == 1
    assert todos.matches[0].file == "hello.py"

    monkeypatch.setenv("MCP_ROOT", str(tmp_path / "does_not_exist"))
    with pytest.raises(ToolInputError, match="Configured project root"):
        list_files(".")
