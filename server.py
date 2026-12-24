"""Lightweight, read-only MCP server exposing safe developer utilities."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

PROJECT_ROOT: Path = Path(__file__).resolve().parent

IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
    }
)

BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".pdf",
        ".zip",
        ".tar",
        ".gz",
        ".bz2",
        ".xz",
        ".7z",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".pyc",
        ".pyo",
        ".whl",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".mp3",
        ".mp4",
        ".wav",
        ".sqlite",
        ".db",
        ".bin",
    }
)

MAX_SNIPPET_LINES: int = 500
MAX_SCAN_FILE_BYTES: int = 2 * 1024 * 1024  # 2 MiB
BINARY_PROBE_BYTES: int = 8192
TODO_PATTERN: re.Pattern[str] = re.compile(r"\b(TODO|FIXME)\b")

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

mcp = MCPServer(
    name="dev-utils",
    instructions=(
        "Read-only developer utility tools scoped strictly to the project root: "
        "list_files, read_file_snippet, and search_todos."
    ),
)


class PathSecurityError(ToolError, ValueError):
    """Raised when a path attempts to escape the project root."""


class ToolInputError(ToolError, ValueError):
    """Raised when tool arguments or target files are invalid or unreadable."""


class FileEntry(BaseModel):
    """A single file or folder entry relative to the project root."""

    path: str = Field(description="POSIX path relative to the project root.")
    kind: Literal["file", "directory"] = Field(description="Entry type.")
    size_bytes: int | None = Field(
        default=None, description="File size in bytes, or null for directories."
    )


class ListFilesResult(BaseModel):
    """Structured response for list_files."""

    directory: str = Field(description="Target directory relative to project root.")
    total_files: int = Field(description="Number of files returned.")
    total_directories: int = Field(description="Number of directories returned.")
    entries: list[FileEntry] = Field(description="Sorted list of files and folders.")


class SnippetLine(BaseModel):
    """A single line from a file snippet."""

    line_number: int = Field(description="1-indexed line number in the file.")
    text: str = Field(description="Line text without trailing newline.")


class ReadFileSnippetResult(BaseModel):
    """Structured response for read_file_snippet."""

    path: str = Field(description="File path relative to the project root.")
    start_line: int = Field(description="1-indexed starting line of the snippet.")
    end_line: int = Field(description="1-indexed ending line of the snippet (0 if empty).")
    total_lines: int = Field(description="Total number of lines in the file.")
    lines_returned: int = Field(description="Number of lines included in the snippet.")
    truncated: bool = Field(description="True if more lines remain after end_line.")
    lines: list[SnippetLine] = Field(description="Line-numbered snippet entries.")
    content: str = Field(description="Formatted line-numbered text snippet.")


class TodoMatch(BaseModel):
    """A single TODO or FIXME match discovered by search_todos."""

    file: str = Field(description="File path relative to the project root.")
    line: int = Field(description="1-indexed line number of the match.")
    tag: Literal["TODO", "FIXME"] = Field(description="Matched comment tag.")
    text: str = Field(description="Matched line text.")


class SearchTodosResult(BaseModel):
    """Structured response for search_todos."""

    directory: str = Field(description="Scanned directory relative to project root.")
    files_scanned: int = Field(description="Number of readable text files scanned.")
    total_matches: int = Field(description="Total TODO/FIXME matches found.")
    matches: list[TodoMatch] = Field(description="Ordered list of TODO/FIXME matches.")


def get_project_root() -> Path:
    """Return the resolved project root directory (honoring MCP_ROOT if set)."""
    env_root = os.environ.get("MCP_ROOT", "").strip()
    root = Path(env_root) if env_root else PROJECT_ROOT
    resolved = root.resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise ToolInputError(f"Configured project root does not exist or is not a directory: {root}")
    return resolved


def _resolve_safe_path(raw_path: str) -> tuple[Path, Path, str]:
    """Validate and resolve a user-supplied path strictly within the project root.

    Returns a tuple of (project_root, resolved_target, relative_posix_path).
    """
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ToolInputError("Path must be a non-empty string.")
    if "\x00" in raw_path:
        raise PathSecurityError("Path contains null bytes.")

    root = get_project_root()
    candidate = Path(raw_path) if Path(raw_path).is_absolute() else root / raw_path

    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise ToolInputError(f"Unable to resolve path '{raw_path}': {exc}") from exc

    if not resolved.is_relative_to(root):
        raise PathSecurityError(
            f"Access denied: '{raw_path}' resolves outside the project root."
        )

    rel = resolved.relative_to(root)
    rel_posix = "." if rel == Path(".") else rel.as_posix()
    return root, resolved, rel_posix


def _is_within_root(path: Path, root: Path) -> bool:
    """Return True if path (following symlinks) resolves strictly inside root."""
    try:
        return path.resolve().is_relative_to(root)
    except OSError:
        return False


def _is_binary_sample(sample: bytes) -> bool:
    """Detect binary data via null bytes."""
    return b"\x00" in sample


def _has_ignored_part(rel_path: Path) -> bool:
    """Return True if any segment of rel_path is in IGNORED_DIRS."""
    return any(part in IGNORED_DIRS for part in rel_path.parts)


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS, structured_output=True)
def list_files(directory: str = ".") -> ListFilesResult:
    """List files and folders relative to the project root.

    Ignores noisy directories such as .git, .venv, and __pycache__, and rejects
    any path or symlink escaping the project root.
    """
    root, target_dir, rel_dir = _resolve_safe_path(directory)

    if not target_dir.exists():
        raise ToolInputError(f"Directory '{rel_dir}' does not exist.")
    if not target_dir.is_dir():
        raise ToolInputError(f"Path '{rel_dir}' is not a directory.")

    entries: list[FileEntry] = []
    if rel_dir != "." and _has_ignored_part(target_dir.relative_to(root)):
        return ListFilesResult(
            directory=rel_dir,
            total_files=0,
            total_directories=0,
            entries=[],
        )

    file_count = 0
    dir_count = 0

    for current_root, dirnames, filenames in os.walk(target_dir, topdown=True, followlinks=False):
        current_path = Path(current_root)

        # Prune ignored directories and symlinks escaping root before descending.
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            if dname in IGNORED_DIRS:
                continue
            child_dir = current_path / dname
            if not _is_within_root(child_dir, root):
                continue
            kept_dirs.append(dname)
            entries.append(
                FileEntry(
                    path=child_dir.relative_to(root).as_posix(),
                    kind="directory",
                    size_bytes=None,
                )
            )
            dir_count += 1
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            child_file = current_path / fname
            if not _is_within_root(child_file, root):
                continue
            if child_file.is_symlink() and child_file.resolve().is_dir():
                continue
            try:
                size = child_file.stat().st_size
            except OSError:
                continue
            entries.append(
                FileEntry(
                    path=child_file.relative_to(root).as_posix(),
                    kind="file",
                    size_bytes=size,
                )
            )
            file_count += 1

    entries.sort(key=lambda entry: entry.path)
    return ListFilesResult(
        directory=rel_dir,
        total_files=file_count,
        total_directories=dir_count,
        entries=entries,
    )


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS, structured_output=True)
def read_file_snippet(
    path: str,
    start_line: int = 1,
    max_lines: int = 50,
) -> ReadFileSnippetResult:
    """Return a bounded, line-numbered UTF-8 snippet from a file inside the project root.

    Validates line ranges, rejects binary or unreadable files, and blocks any
    path traversal or symlink escaping the project root.
    """
    if isinstance(start_line, bool) or not isinstance(start_line, int) or start_line < 1:
        raise ToolInputError("start_line must be an integer >= 1.")
    if (
        isinstance(max_lines, bool)
        or not isinstance(max_lines, int)
        or max_lines < 1
        or max_lines > MAX_SNIPPET_LINES
    ):
        raise ToolInputError(f"max_lines must be an integer between 1 and {MAX_SNIPPET_LINES}.")

    _root, target_file, rel_path = _resolve_safe_path(path)

    if not target_file.exists():
        raise ToolInputError(f"File '{rel_path}' does not exist.")
    if target_file.is_dir():
        raise ToolInputError(f"Path '{rel_path}' is a directory, not a file.")
    if not target_file.is_file():
        raise ToolInputError(f"Path '{rel_path}' is not a regular file.")

    try:
        with target_file.open("rb") as fh:
            sample = fh.read(BINARY_PROBE_BYTES)
    except OSError as exc:
        raise ToolInputError(f"Unable to read file '{rel_path}': {exc}") from exc

    if _is_binary_sample(sample):
        raise ToolInputError(f"File '{rel_path}' appears to be binary and cannot be read as text.")

    try:
        raw_text = target_file.read_text(encoding="utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ToolInputError(
            f"File '{rel_path}' is not valid UTF-8 text and cannot be read."
        ) from exc
    except OSError as exc:
        raise ToolInputError(f"Unable to read file '{rel_path}': {exc}") from exc

    all_lines = raw_text.splitlines()
    total_lines = len(all_lines)

    if total_lines == 0:
        if start_line > 1:
            raise ToolInputError(
                f"start_line ({start_line}) is out of range for empty file '{rel_path}'."
            )
        return ReadFileSnippetResult(
            path=rel_path,
            start_line=1,
            end_line=0,
            total_lines=0,
            lines_returned=0,
            truncated=False,
            lines=[],
            content="",
        )

    if start_line > total_lines:
        raise ToolInputError(
            f"start_line ({start_line}) exceeds total lines ({total_lines}) in '{rel_path}'."
        )

    selected = all_lines[start_line - 1 : start_line - 1 + max_lines]
    snippet_lines = [
        SnippetLine(line_number=idx, text=line)
        for idx, line in enumerate(selected, start=start_line)
    ]
    end_line = start_line + len(snippet_lines) - 1
    truncated = end_line < total_lines
    content = "\n".join(f"{item.line_number}: {item.text}" for item in snippet_lines)

    return ReadFileSnippetResult(
        path=rel_path,
        start_line=start_line,
        end_line=end_line,
        total_lines=total_lines,
        lines_returned=len(snippet_lines),
        truncated=truncated,
        lines=snippet_lines,
        content=content,
    )


@mcp.tool(annotations=READ_ONLY_ANNOTATIONS, structured_output=True)
def search_todos(directory: str = ".") -> SearchTodosResult:
    """Scan readable text, code, and markdown files for TODO and FIXME comments.

    Ignores noisy folders (.git, .venv, __pycache__) and binary files, and rejects
    paths escaping the project root.
    """
    root, target_dir, rel_dir = _resolve_safe_path(directory)

    if not target_dir.exists():
        raise ToolInputError(f"Directory '{rel_dir}' does not exist.")
    if not target_dir.is_dir():
        raise ToolInputError(f"Path '{rel_dir}' is not a directory.")

    if rel_dir != "." and _has_ignored_part(target_dir.relative_to(root)):
        return SearchTodosResult(
            directory=rel_dir,
            files_scanned=0,
            total_matches=0,
            matches=[],
        )

    candidate_files: list[Path] = []
    for current_root, dirnames, filenames in os.walk(target_dir, topdown=True, followlinks=False):
        current_path = Path(current_root)
        dirnames[:] = sorted(
            dname
            for dname in dirnames
            if dname not in IGNORED_DIRS and _is_within_root(current_path / dname, root)
        )
        for fname in sorted(filenames):
            child_file = current_path / fname
            if not _is_within_root(child_file, root):
                continue
            if child_file.suffix.lower() in BINARY_EXTENSIONS:
                continue
            candidate_files.append(child_file)

    candidate_files.sort(key=lambda p: p.relative_to(root).as_posix())

    files_scanned = 0
    matches: list[TodoMatch] = []

    for file_path in candidate_files:
        try:
            if not file_path.is_file() or file_path.stat().st_size > MAX_SCAN_FILE_BYTES:
                continue
            with file_path.open("rb") as fh:
                sample = fh.read(BINARY_PROBE_BYTES)
            if _is_binary_sample(sample):
                continue
            text = file_path.read_text(encoding="utf-8", errors="strict")
        except (OSError, UnicodeDecodeError):
            continue

        files_scanned += 1
        rel_file = file_path.relative_to(root).as_posix()

        for line_no, line in enumerate(text.splitlines(), start=1):
            found = TODO_PATTERN.search(line)
            if found:
                tag: Literal["TODO", "FIXME"] = (
                    "TODO" if found.group(1) == "TODO" else "FIXME"
                )
                matches.append(
                    TodoMatch(
                        file=rel_file,
                        line=line_no,
                        tag=tag,
                        text=line,
                    )
                )

    return SearchTodosResult(
        directory=rel_dir,
        files_scanned=files_scanned,
        total_matches=len(matches),
        matches=matches,
    )


def main() -> None:
    """Run the MCP server over stdio transport."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
