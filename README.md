# Read-Only Developer Utilities MCP Server

A lightweight, reusable [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server in Python (`server.py`) exposing strictly typed, read-only workspace inspection tools over `stdio`.

## Tools

| Tool | Description |
| --- | --- |
| `list_files(directory=".")` | Lists files and folders relative to the project root, ignoring `.git`, `.venv`, `__pycache__`, and similar noisy directories. |
| `read_file_snippet(path, start_line=1, max_lines=50)` | Returns a bounded, line-numbered UTF-8 snippet (`max_lines` 1–500) with validation for missing files, binary files, and line ranges. |
| `search_todos(directory=".")` | Recursively scans readable text/code/markdown files for `TODO` and `FIXME` comments, returning file path, line number, tag, and matched line text. |

All tools enforce strict path confinement to the project root (defaulting to the folder containing `server.py`, or `MCP_ROOT` when set), rejecting `../` traversals, external absolute paths, and symlinks pointing outside the root.

## Setup

Requires Python 3.11+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Running Tests

```bash
.venv/bin/pytest -v
```

## Example MCP Client Configuration

Configure your MCP client (e.g., Claude Desktop, Cursor, or Antigravity) to launch `server.py` using the local `.venv` Python interpreter. Set `MCP_ROOT` to reuse the server on another repository, or omit `env` to scope it to this folder:

```json
{
  "mcpServers": {
    "dev-utils": {
      "command": "/path/to/MCP_server/.venv/bin/python",
      "args": [
        "/path/to/MCP_server/server.py"
      ],
      "env": {
        "MCP_ROOT": "/path/to/your/project"
      }
    }
  }
}
```
