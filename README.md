# MemEverything

Local personal digital memory data layer & MCP server built on top of Screenpipe and local OS data sources.

## Architecture

- **Upstream (read-only)**: Screenpipe local API (`127.0.0.1:3030`), macOS WeChat local plaintext file storage (`msg/file/YYYY-MM/`), and (Phase 2) Chrome read-only `History` / `Downloads` snapshots.
- **Unified Local Store**: `~/.memeverything/memeverything.sqlite` (WAL mode) with shared layers:
  - `sessions` — unified WeChat & Feishu chats with `last_sender_role` and `has_unopened_update` signals
  - `messages` — deduplicated messages with speaker attribution (`me` / `other` / `system`)
  - `artifacts` — local files & downloads linked to chat context
  - `readings` — Feishu docs (Phase 1), web pages (Phase 2), WeChat articles & mini-programs (Phase 3)
  - `activities` — foreground dwell intervals for time & share analytics
  - `memories` — Obelisk-style durable Markdown memory registry
- **Downstream Surfaces**:
  - CLI: `memeverything` (alias `mem`)
  - MCP Server: `memeverything-mcp`

## Quick Start

```bash
uv sync --extra dev
uv run pytest
mem sync
mem overview --start today
mem chats --only-unreplied
mem history "宇航" --start today
mem files --query "白皮书"
mem bundle --start today
```
