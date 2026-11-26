from __future__ import annotations

import json
import sys
from dataclasses import asdict
from typing import Any

import click

from .config import load_config
from .memory_layer import save_markdown_memory
from .storage import MemoryDB
from .sync import run_sync


def _emit(data: Any) -> None:
    click.echo(json.dumps(data, ensure_ascii=False, indent=2))


def _maybe_sync(cfg, db: MemoryDB, sync_flag: bool) -> None:
    if not sync_flag:
        return
    try:
        run_sync(cfg, db, max_frames=200, sync_files=True)
    except Exception as exc:
        click.echo(f"[warn] incremental sync skipped: {exc}", err=True)


@click.group()
@click.version_option(package_name="memeverything")
def cli() -> None:
    """MemEverything — local personal digital memory CLI."""


@cli.command()
@click.option("--max-frames", default=500, show_default=True, help="Max Screenpipe frames to process")
@click.option("--no-files", is_flag=True, help="Skip scanning WeChat local msg/file directory")
@click.option("--no-chrome", is_flag=True, help="Skip syncing Chrome local History & Downloads")
def sync(max_frames: int, no_files: bool, no_chrome: bool) -> None:
    """Incrementally sync Screenpipe frames, WeChat files, and Chrome History/Downloads."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        stats = run_sync(cfg, db, max_frames=max_frames, sync_files=not no_files, sync_chrome=not no_chrome)
    _emit(asdict(stats))


@cli.command()
@click.option("--start", "start_time", default="today", show_default=True)
@click.option("--end", "end_time", default=None)
@click.option("--source", multiple=True, help="Filter sources (e.g. wechat, feishu)")
@click.option("--sync/--no-sync", "do_sync", default=False, help="Run incremental sync before querying")
def overview(start_time: str, end_time: str | None, source: tuple[str, ...], do_sync: bool) -> None:
    """Show activity overview across platforms."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        _maybe_sync(cfg, db, do_sync)
        res = db.overview(
            start_time=start_time,
            end_time=end_time,
            sources=list(source) if source else None,
        )
    _emit(res)


@cli.command()
@click.option("--source", default=None, help="Platform filter: wechat | feishu")
@click.option("--start", "start_time", default=None)
@click.option("--end", "end_time", default=None)
@click.option("--query", default=None, help="Exact-first then fuzzy-pinyin match chat name")
@click.option("--only-unreplied", is_flag=True, help="Only chats where last sender is 'other'")
@click.option("--only-unopened", is_flag=True, help="Only chats with unopened sidebar updates")
@click.option("--sort-by", default="recent", type=click.Choice(["recent", "frequency", "dwell", "pinyin"]), show_default=True)
@click.option("--limit", default=30, show_default=True)
@click.option("--sync/--no-sync", "do_sync", default=False)
def chats(
    source: str | None,
    start_time: str | None,
    end_time: str | None,
    query: str | None,
    only_unreplied: bool,
    only_unopened: bool,
    sort_by: str,
    limit: int,
    do_sync: bool,
) -> None:
    """List structured WeChat/Feishu sessions with sorting and recent snippets."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        _maybe_sync(cfg, db, do_sync)
        res = db.list_chats(
            source=source,
            start_time=start_time,
            end_time=end_time,
            query=query,
            only_unreplied=only_unreplied,
            only_unopened=only_unopened,
            sort_by=sort_by,
            limit=limit,
        )
    _emit(res)


@cli.command()
@click.argument("person", required=False, default=None)
@click.option("--session-id", type=int, default=None, help="Exact session ID (for disambiguating same-name contacts)")
@click.option("--source", default=None, help="Platform filter: wechat | feishu")
@click.option("--start", "start_time", default=None)
@click.option("--end", "end_time", default=None)
@click.option("--sender", "sender_role", default=None, type=click.Choice(["me", "other"]))
@click.option("--allow-multiple", is_flag=True, help="Return merged messages even if multiple sessions match")
@click.option("--limit", default=100, show_default=True)
@click.option("--sync/--no-sync", "do_sync", default=False)
def history(
    person: str | None,
    session_id: int | None,
    source: str | None,
    start_time: str | None,
    end_time: str | None,
    sender_role: str | None,
    allow_multiple: bool,
    limit: int,
    do_sync: bool,
) -> None:
    """Get structured chat history for a person, group, or exact session ID."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        _maybe_sync(cfg, db, do_sync)
        res = db.get_chat_history(
            person=person,
            session_id=session_id,
            source=source,
            start_time=start_time,
            end_time=end_time,
            sender_role=sender_role,
            allow_multiple=allow_multiple,
            limit=limit,
        )
    _emit(res)


@cli.command()
@click.argument("session_id", type=int)
@click.argument("aliases", nargs=-1, required=True)
@click.option("--replace", is_flag=True, help="Replace existing aliases instead of appending")
def alias(session_id: int, aliases: tuple[str, ...], replace: bool) -> None:
    """Bind permanent aliases/nicknames to a session ID for fast disambiguation."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        res = db.set_session_alias(session_id=session_id, aliases=list(aliases), replace=replace)
    _emit(res or {"error": f"session {session_id} not found"})


@cli.command()
@click.argument("query", required=False, default=None)
@click.option("--or", "queries", multiple=True, help="Additional OR keywords (repeatable) for topic recall")
@click.option("--source", default=None)
@click.option("--person", default=None)
@click.option("--kind", default="all", type=click.Choice(["all", "message", "reading", "artifact", "memory"]))
@click.option("--start", "start_time", default=None)
@click.option("--end", "end_time", default=None)
@click.option("--limit", default=30, show_default=True)
@click.option("--sync/--no-sync", "do_sync", default=False)
def search(
    query: str | None,
    queries: tuple[str, ...],
    source: str | None,
    person: str | None,
    kind: str,
    start_time: str | None,
    end_time: str | None,
    limit: int,
    do_sync: bool,
) -> None:
    """Exact-first search across messages, readings, files, and memories (supports OR keywords & pinyin fallback)."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        _maybe_sync(cfg, db, do_sync)
        res = db.search_memory(
            query=query,
            queries=list(queries) if queries else None,
            source=source,
            person=person,
            kind=kind,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
        )
    _emit(res)


@cli.command()
@click.option("--query", default=None, help="Filename keyword")
@click.option("--source", default=None)
@click.option("--person", default=None)
@click.option("--start", "start_time", default=None)
@click.option("--end", "end_time", default=None)
@click.option("--ext", default=None, help="File extension, e.g. pdf, md, pptx")
@click.option("--linked-only", is_flag=True, help="Only return files explicitly linked to chat messages")
@click.option("--limit", default=30, show_default=True)
@click.option("--sync/--no-sync", "do_sync", default=False)
def files(
    query: str | None,
    source: str | None,
    person: str | None,
    start_time: str | None,
    end_time: str | None,
    ext: str | None,
    linked_only: bool,
    limit: int,
    do_sync: bool,
) -> None:
    """Find local file paths from chats and WeChat plaintext file index."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        _maybe_sync(cfg, db, do_sync)
        res = db.find_files(
            query=query,
            source=source,
            person=person,
            start_time=start_time,
            end_time=end_time,
            ext=ext,
            include_unlinked=not linked_only,
            limit=limit,
        )
    _emit(res)


@cli.command()
@click.option("--start", "start_time", default="today", show_default=True)
@click.option("--end", "end_time", default=None)
@click.option("--source", multiple=True)
@click.option("--since-id", "since_message_id", type=int, default=None)
@click.option("--sync/--no-sync", "do_sync", default=False)
def bundle(
    start_time: str,
    end_time: str | None,
    source: tuple[str, ...],
    since_message_id: int | None,
    do_sync: bool,
) -> None:
    """Export a clean period bundle (conversations + files + unreplied/unopened alerts + cursor)."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        _maybe_sync(cfg, db, do_sync)
        res = db.get_period_bundle(
            start_time=start_time,
            end_time=end_time,
            sources=list(source) if source else None,
            since_message_id=since_message_id,
        )
    _emit(res)


@cli.command()
@click.option("--start", "start_time", default="today", show_default=True)
@click.option("--end", "end_time", default=None)
@click.option("--source", default=None)
@click.option("--group-by", default="subject", type=click.Choice(["app", "source", "subject", "category", "hour"]))
def stats(start_time: str, end_time: str | None, source: str | None, group_by: str) -> None:
    """Show foreground dwell time and percentage breakdown."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        res = db.get_time_stats(start_time=start_time, end_time=end_time, source=source, group_by=group_by)
    _emit(res)


@cli.command()
@click.option("--source", default=None)
@click.option("--start", "start_time", default=None)
@click.option("--end", "end_time", default=None)
@click.option("--query", default=None)
@click.option("--or", "queries", multiple=True, help="Additional OR keywords (repeatable) for topic recall")
@click.option("--compact", is_flag=True, help="Return compact catalog (title/domain/url/180-char snippet)")
@click.option("--limit", default=30, show_default=True)
def readings(
    source: str | None,
    start_time: str | None,
    end_time: str | None,
    query: str | None,
    queries: tuple[str, ...],
    compact: bool,
    limit: int,
) -> None:
    """List captured document / article readings."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        res = db.list_readings(
            source=source,
            start_time=start_time,
            end_time=end_time,
            query=query,
            queries=list(queries) if queries else None,
            compact=compact,
            limit=limit,
        )
    _emit(res)


@cli.command("browser-stats")
@click.option("--start", "start_time", default="today", show_default=True)
@click.option("--end", "end_time", default=None)
@click.option("--group-by", default="domain", type=click.Choice(["domain", "category", "page", "hour"]))
@click.option("--limit", default=30, show_default=True)
@click.option("--sync/--no-sync", "do_sync", default=False)
def browser_stats(start_time: str, end_time: str | None, group_by: str, limit: int, do_sync: bool) -> None:
    """Detailed Chrome browsing time & share breakdown (domain / category / page / hour)."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        _maybe_sync(cfg, db, do_sync)
        res = db.get_browser_stats(start_time=start_time, end_time=end_time, group_by=group_by, limit=limit)
    _emit(res)


@cli.group()
def memory() -> None:
    """Manage durable Obelisk-style Markdown memories."""


@memory.command("save")
@click.argument("title")
@click.argument("content")
@click.option("--summary", default="")
@click.option("--tag", "tags", multiple=True)
def memory_save(title: str, content: str, summary: str, tags: tuple[str, ...]) -> None:
    """Save a durable Markdown memory and register it in memeverything.sqlite."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        res = save_markdown_memory(
            db=db,
            memories_dir=cfg.memories_dir,
            title=title,
            content=content,
            summary=summary,
            tags=list(tags),
        )
    _emit(res)


@memory.command("list")
@click.option("--tag", default=None)
@click.option("--query", default=None)
@click.option("--limit", default=30, show_default=True)
def memory_list(tag: str | None, query: str | None, limit: int) -> None:
    """List registered durable memories."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        res = db.list_memories(tag=tag, query=query, limit=limit)
    _emit(res)


@memory.command("delete")
@click.argument("memory_id", type=int)
def memory_delete(memory_id: int) -> None:
    """Delete a registered memory by ID."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        ok = db.delete_memory(memory_id)
    _emit({"deleted": ok, "id": memory_id})


if __name__ == "__main__":
    sys.exit(cli())
