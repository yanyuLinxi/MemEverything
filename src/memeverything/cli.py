from __future__ import annotations

import json
import sys
from dataclasses import asdict
from typing import Any

import click

from .config import load_config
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
def sync(max_frames: int, no_files: bool) -> None:
    """Incrementally sync Screenpipe frames and local files into memeverything.sqlite."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        stats = run_sync(cfg, db, max_frames=max_frames, sync_files=not no_files)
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
@click.option("--query", default=None, help="Fuzzy match chat name")
@click.option("--only-unreplied", is_flag=True, help="Only chats where last sender is 'other'")
@click.option("--only-unopened", is_flag=True, help="Only chats with unopened sidebar updates")
@click.option("--limit", default=30, show_default=True)
@click.option("--sync/--no-sync", "do_sync", default=False)
def chats(
    source: str | None,
    start_time: str | None,
    end_time: str | None,
    query: str | None,
    only_unreplied: bool,
    only_unopened: bool,
    limit: int,
    do_sync: bool,
) -> None:
    """List structured WeChat/Feishu sessions."""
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
            limit=limit,
        )
    _emit(res)


@cli.command()
@click.argument("person")
@click.option("--source", default=None, help="Platform filter: wechat | feishu")
@click.option("--start", "start_time", default=None)
@click.option("--end", "end_time", default=None)
@click.option("--sender", "sender_role", default=None, type=click.Choice(["me", "other"]))
@click.option("--limit", default=100, show_default=True)
@click.option("--sync/--no-sync", "do_sync", default=False)
def history(
    person: str,
    source: str | None,
    start_time: str | None,
    end_time: str | None,
    sender_role: str | None,
    limit: int,
    do_sync: bool,
) -> None:
    """Get structured chat history for a person or group."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        _maybe_sync(cfg, db, do_sync)
        res = db.get_chat_history(
            person=person,
            source=source,
            start_time=start_time,
            end_time=end_time,
            sender_role=sender_role,
            limit=limit,
        )
    _emit(res)


@cli.command()
@click.argument("query")
@click.option("--source", default=None)
@click.option("--person", default=None)
@click.option("--kind", default="all", type=click.Choice(["all", "message", "reading", "artifact"]))
@click.option("--start", "start_time", default=None)
@click.option("--end", "end_time", default=None)
@click.option("--limit", default=30, show_default=True)
@click.option("--sync/--no-sync", "do_sync", default=False)
def search(
    query: str,
    source: str | None,
    person: str | None,
    kind: str,
    start_time: str | None,
    end_time: str | None,
    limit: int,
    do_sync: bool,
) -> None:
    """Search across messages, readings, and files (supports Chinese substrings)."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        _maybe_sync(cfg, db, do_sync)
        res = db.search_memory(
            query=query,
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
@click.option("--limit", default=30, show_default=True)
def readings(source: str | None, start_time: str | None, end_time: str | None, query: str | None, limit: int) -> None:
    """List captured document / article readings."""
    cfg = load_config()
    with MemoryDB(cfg.db_path) as db:
        res = db.list_readings(source=source, start_time=start_time, end_time=end_time, query=query, limit=limit)
    _emit(res)


if __name__ == "__main__":
    sys.exit(cli())
