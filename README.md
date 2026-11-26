# MemEverything

Local personal digital memory data layer & MCP server built on top of Screenpipe and local OS data sources (WeChat, Feishu, Chrome, WeChat Official Accounts & Mini Programs).

## Architecture

- **Upstream (read-only)**:
  - Screenpipe local API (`127.0.0.1:3030`) for foreground frames, OCR & Accessibility coordinates
  - macOS WeChat plaintext file directory (`msg/file/YYYY-MM/`)
  - Chrome read-only snapshots of local `History` & `Downloads` databases
- **Unified Local Store (`~/.memeverything/memeverything.sqlite`, WAL mode)**:
  - `sessions` — unified WeChat & Feishu chats with `last_sender_role`, `has_unopened_update`, and pinyin/homophone fuzzy matching
  - `messages` — deduplicated messages with dynamic window parsing, side-by-side window isolation, and 1px bubble-color fallback
  - `artifacts` & `local_files` — WeChat files & Chrome downloads with exact local path & source URL provenance
  - `readings` — Chrome web pages, Feishu docs, WeChat Official Account articles, and Mini Programs
  - `activities` — foreground dwell intervals powering domain/category/app share analytics
  - `memories` — Obelisk-style durable Markdown memory registry (`~/.memeverything/memories/*.md`) with evidence links
- **Downstream Surfaces**:
  - CLI: `memeverything` (alias `mem`)
  - MCP Server: `memeverything-mcp` (13 orthogonal tools)

## Quick Start

```bash
uv sync --extra dev
uv run pytest -v

mem sync
mem overview --start today
mem chats --only-unreplied
mem history "龚宇航" --start today
mem search "睿哥"
mem files --query "白皮书"
mem browser-stats --start today --group-by category
mem readings --source wechat_article
mem bundle --start today
mem memory save "标题" "长期记忆正文" --tag "project:1037"
```
