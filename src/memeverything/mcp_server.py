from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

try:
    from mcp.server.mcpserver import MCPServer as _MCPServer
except ImportError:  # mcp 1.x fallback
    from mcp.server.fastmcp import FastMCP as _MCPServer  # type: ignore

from .config import load_config
from .memory_layer import save_markdown_memory
from .storage import MemoryDB
from .sync import run_sync

mcp = _MCPServer("memeverything")


def _with_db(auto_sync: bool = True):
    cfg = load_config()
    db = MemoryDB(cfg.db_path)
    if auto_sync:
        try:
            run_sync(cfg, db, max_frames=200, sync_files=True)
        except Exception:
            # Degrade gracefully to existing SQLite data if Screenpipe is momentarily restarting
            pass
    return db


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


@mcp.tool()
def sync_now(max_frames: int = 500, sync_files: bool = True, sync_chrome: bool = True) -> str:
    """Manually trigger an incremental sync from Screenpipe, local WeChat files, and Chrome History/Downloads."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        stats = run_sync(cfg, db, max_frames=max_frames, sync_files=sync_files, sync_chrome=sync_chrome)
    return _dumps(asdict(stats))


@mcp.tool()
def overview(
    start_time: str = "today",
    end_time: str | None = None,
    sources: list[str] | None = None,
    auto_sync: bool = True,
) -> str:
    """Get a cross-platform activity overview (active chats, messages, unreplied/unopened counts, files, dwell time)."""
    with _with_db(auto_sync=auto_sync) as db:
        return _dumps(db.overview(start_time=start_time, end_time=end_time, sources=sources))


@mcp.tool()
def list_chats(
    source: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    query: str | None = None,
    only_unreplied: bool = False,
    only_unopened: bool = False,
    sort_by: str = "recent",
    limit: int = 30,
    auto_sync: bool = True,
) -> str:
    """List structured WeChat/Feishu chat sessions with recent snippets & aliases. Supports sort_by ('recent' | 'frequency' | 'dwell' | 'pinyin'), exact-first then fuzzy-pinyin query, unreplied, and unopened filters."""
    with _with_db(auto_sync=auto_sync) as db:
        return _dumps(
            db.list_chats(
                source=source,
                start_time=start_time,
                end_time=end_time,
                query=query,
                only_unreplied=only_unreplied,
                only_unopened=only_unopened,
                sort_by=sort_by,
                limit=limit,
            )
        )


@mcp.tool()
def get_chat_history(
    person: str | None = None,
    session_id: int | None = None,
    source: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    sender_role: str | None = None,
    allow_multiple: bool = False,
    limit: int = 100,
    auto_sync: bool = True,
) -> str:
    """Fetch deduplicated, speaker-attributed chat messages by person (strict exact-first -> pinyin -> fuzzy-pinyin like 周雅怡->邹雅毅) or exact session_id. Returns status='ambiguous' with disambiguation candidates when multiple same-name sessions match."""
    with _with_db(auto_sync=auto_sync) as db:
        return _dumps(
            db.get_chat_history(
                person=person,
                session_id=session_id,
                source=source,
                start_time=start_time,
                end_time=end_time,
                sender_role=sender_role,
                allow_multiple=allow_multiple,
                limit=limit,
            )
        )


@mcp.tool()
def set_session_alias(
    session_id: int,
    aliases: list[str],
    replace: bool = False,
) -> str:
    """Bind permanent aliases/nicknames to a session_id so same-name or nicknamed contacts match uniquely on exact tier."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        res = db.set_session_alias(session_id=session_id, aliases=aliases, replace=replace)
    return _dumps(res or {"error": f"session {session_id} not found"})


@mcp.tool()
def search_memory(
    query: str | None = None,
    queries: list[str] | None = None,
    source: str | None = None,
    person: str | None = None,
    kind: str = "all",
    start_time: str | None = None,
    end_time: str | None = None,
    limit: int = 30,
    auto_sync: bool = True,
) -> str:
    """Strict exact-first search across messages, readings, files, and memories. Supports multi-keyword OR expansion (`queries`) for topic recall (e.g. ['精力', '专注', '疲劳', '睡眠']) and automatic pinyin/fuzzy-pinyin fallback only when exact search returns 0 hits."""
    with _with_db(auto_sync=auto_sync) as db:
        return _dumps(
            db.search_memory(
                query=query,
                queries=queries,
                source=source,
                person=person,
                kind=kind,
                start_time=start_time,
                end_time=end_time,
                limit=limit,
            )
        )


@mcp.tool()
def find_files(
    query: str | None = None,
    source: str | None = None,
    person: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    ext: str | None = None,
    include_unlinked: bool = True,
    limit: int = 30,
    auto_sync: bool = True,
) -> str:
    """Locate real local file paths for files shared in WeChat/Feishu or stored in WeChat's plaintext msg/file directory."""
    with _with_db(auto_sync=auto_sync) as db:
        return _dumps(
            db.find_files(
                query=query,
                source=source,
                person=person,
                start_time=start_time,
                end_time=end_time,
                ext=ext,
                include_unlinked=include_unlinked,
                limit=limit,
            )
        )


@mcp.tool()
def get_period_bundle(
    start_time: str = "today",
    end_time: str | None = None,
    sources: list[str] | None = None,
    since_message_id: int | None = None,
    include_unopened_alerts: bool = True,
    auto_sync: bool = True,
) -> str:
    """Return a structured bundle for downstream summary/task agents: grouped conversations, linked files, unreplied chats, unopened sidebar alerts, readings, and incremental next_message_id cursor."""
    with _with_db(auto_sync=auto_sync) as db:
        return _dumps(
            db.get_period_bundle(
                start_time=start_time,
                end_time=end_time,
                sources=sources,
                since_message_id=since_message_id,
                include_unopened_alerts=include_unopened_alerts,
            )
        )


@mcp.tool()
def get_time_stats(
    start_time: str = "today",
    end_time: str | None = None,
    source: str | None = None,
    group_by: str = "subject",
    auto_sync: bool = True,
) -> str:
    """Get foreground dwell duration and percentage share grouped by 'app', 'source', 'subject', 'category', or 'hour'."""
    with _with_db(auto_sync=auto_sync) as db:
        return _dumps(
            db.get_time_stats(
                start_time=start_time,
                end_time=end_time,
                source=source,
                group_by=group_by,
            )
        )


@mcp.tool()
def list_readings(
    source: str | None = None,
    start_time: str | None = None,
    end_time: str | None = None,
    query: str | None = None,
    queries: list[str] | None = None,
    compact: bool = False,
    limit: int = 30,
    auto_sync: bool = True,
) -> str:
    """List captured readings across Chrome web pages, Feishu docs, WeChat Official Account articles, and Mini Programs. Set compact=True for lightweight title/domain/url/snippet scans, or pass `queries` for OR-ranked topic recall."""
    with _with_db(auto_sync=auto_sync) as db:
        return _dumps(
            db.list_readings(
                source=source,
                start_time=start_time,
                end_time=end_time,
                query=query,
                queries=queries,
                compact=compact,
                limit=limit,
            )
        )


@mcp.tool()
def get_browser_stats(
    start_time: str = "today",
    end_time: str | None = None,
    group_by: str = "domain",
    limit: int = 30,
    auto_sync: bool = True,
) -> str:
    """Get Chrome browsing time & percentage share breakdown grouped by 'domain', 'category', 'page', or 'hour', plus top pages."""
    with _with_db(auto_sync=auto_sync) as db:
        return _dumps(
            db.get_browser_stats(
                start_time=start_time,
                end_time=end_time,
                group_by=group_by,
                limit=limit,
            )
        )


@mcp.tool()
def save_memory(
    title: str,
    content: str,
    summary: str = "",
    tags: list[str] | None = None,
    evidence_refs: list[dict[str, Any]] | None = None,
) -> str:
    """Save an Obelisk-style durable Markdown memory into ~/.memeverything/memories/ and register it with evidence references."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        return _dumps(
            save_markdown_memory(
                db=db,
                memories_dir=cfg.memories_dir,
                title=title,
                content=content,
                summary=summary,
                tags=tags,
                evidence_refs=evidence_refs,
            )
        )


@mcp.tool()
def list_memories(
    tag: str | None = None,
    query: str | None = None,
    limit: int = 30,
) -> str:
    """List or fuzzy-search registered durable Markdown memories."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        return _dumps(db.list_memories(tag=tag, query=query, limit=limit))


@mcp.tool()
def delete_memory(memory_id: int) -> str:
    """Delete a durable memory entry and its Markdown file by ID."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        return _dumps({"deleted": db.delete_memory(memory_id), "id": memory_id})


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
