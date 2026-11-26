from __future__ import annotations

from dataclasses import dataclass

from .config import MemConfig
from .providers import ChromeProvider, FeishuProvider, WeChatAppExProvider, WeChatProvider
from .sources import ChromeHistoryReader, ScreenpipeClient, WeChatFileIndexer, match_file_candidate
from .storage import MemoryDB


@dataclass
class SyncStats:
    frames_processed: int = 0
    messages_added: int = 0
    messages_deduped: int = 0
    artifacts_linked: int = 0
    readings_updated: int = 0
    local_files_indexed: int = 0
    chrome_visits_synced: int = 0
    chrome_downloads_synced: int = 0
    last_frame_id: int = 0


def run_sync(
    config: MemConfig,
    db: MemoryDB,
    *,
    max_frames: int = 500,
    sync_files: bool = True,
    sync_chrome: bool = True,
) -> SyncStats:
    stats = SyncStats()

    # 1. Index local plaintext WeChat files (depth-1 metadata scan)
    if sync_files and config.wechat_file_roots:
        indexer = WeChatFileIndexer(config.wechat_file_roots)
        stats.local_files_indexed = indexer.sync_into(db)
        db.commit()

    # 2. Read-only snapshot sync of Chrome History & Downloads
    chrome_snapshot = None
    if sync_chrome and config.chrome_history_paths:
        chrome_reader = ChromeHistoryReader(config.chrome_history_paths, config.categories_path)
        chrome_snapshot, v_cnt, dl_cnt = chrome_reader.sync_into(db)
        stats.chrome_visits_synced = v_cnt
        stats.chrome_downloads_synced = dl_cnt
        db.commit()

    local_files = db.get_all_local_files(source="wechat_file")

    # 3. Prepare all providers (WeChat + Feishu + Chrome + WeChatAppEx)
    wechat_provider = WeChatProvider(enable_pixel_fallback=config.enable_pixel_color_fallback)
    appex_provider = WeChatAppExProvider()
    feishu_provider = FeishuProvider()
    chrome_provider = ChromeProvider(categories_path=config.categories_path, snapshot=chrome_snapshot)

    providers = [wechat_provider, appex_provider, feishu_provider, chrome_provider]
    provider_by_app = {}
    all_apps: list[str] = []
    for p in providers:
        for app in p.app_names:
            provider_by_app[app] = p
            all_apps.append(app)

    last_id = int(db.get_sync_state("screenpipe_last_frame_id", "0") or "0")
    stats.last_frame_id = last_id

    try:
        with ScreenpipeClient(config.screenpipe_url, config.screenpipe_api_key) as client:
            remaining = max_frames
            while remaining > 0:
                batch_size = min(remaining, 100)
                frames = client.fetch_frames_since(
                    after_frame_id=last_id,
                    app_names=tuple(all_apps),
                    limit=batch_size,
                )
                if not frames:
                    break

                for frame in frames:
                    last_id = max(last_id, frame.id)
                    provider = provider_by_app.get(frame.app_name)
                    if provider is None:
                        continue

                    parsed = provider.parse_frame(
                        frame,
                        image_fetcher=client.fetch_frame_image if config.enable_pixel_color_fallback else None,
                    )
                    # Fallback: embedded WeChat Official Account / Mini-Program window under app_name='微信'
                    if parsed is None and frame.app_name in wechat_provider.app_names and frame.window_name not in ("", "微信", "WeChat"):
                        parsed = appex_provider.parse_frame(frame)

                    stats.frames_processed += 1
                    if parsed is None:
                        continue

                    # Record foreground dwell activity
                    if parsed.activity_subject:
                        db.record_activity(
                            source=parsed.source,
                            app_name=frame.app_name,
                            subject=parsed.activity_subject,
                            timestamp=frame.timestamp,
                            category=parsed.activity_category,
                            url=parsed.activity_url,
                            frame_id=frame.id,
                        )

                    # Upsert sidebar previews (detect unopened active chats)
                    for sb in parsed.sidebar_items:
                        if parsed.chat_name and sb.chat_name == parsed.chat_name:
                            continue
                        db.upsert_session(
                            source=parsed.source,
                            chat_name=sb.chat_name,
                            chat_type=sb.chat_type,
                            sidebar_preview=sb.preview,
                            sidebar_time=sb.time_hint,
                            sidebar_seen_at=frame.timestamp,
                        )

                    # Upsert active chat session + messages + file artifacts
                    if parsed.chat_name:
                        sid = db.upsert_session(
                            source=parsed.source,
                            chat_name=parsed.chat_name,
                            chat_type=parsed.chat_type,
                            opened_at=frame.timestamp,
                        )
                        for msg in parsed.messages:
                            mid, is_new = db.upsert_message(
                                source=parsed.source,
                                session_id=sid,
                                sender_role=msg.sender_role,
                                sender_name=msg.sender_name,
                                content=msg.content,
                                msg_type=msg.msg_type,
                                observed_at=frame.timestamp,
                                chat_time_hint=msg.chat_time_hint,
                                source_frame_id=frame.id,
                            )
                            if mid > 0:
                                if is_new:
                                    stats.messages_added += 1
                                else:
                                    stats.messages_deduped += 1

                                if msg.msg_type == "file" and msg.file_display_name:
                                    matched, conf = match_file_candidate(
                                        display_name=msg.file_display_name,
                                        size_hint=msg.file_size_hint,
                                        observed_at=frame.timestamp,
                                        local_files=local_files,
                                    )
                                    ext = (
                                        matched["ext"]
                                        if matched
                                        else (
                                            msg.file_display_name.rsplit(".", 1)[-1].lower()
                                            if "." in msg.file_display_name
                                            else ""
                                        )
                                    )
                                    db.upsert_artifact(
                                        source=parsed.source,
                                        session_id=sid,
                                        message_id=mid,
                                        display_name=msg.file_display_name,
                                        size_hint=msg.file_size_hint,
                                        local_path=matched["abs_path"] if matched else None,
                                        source_url=None,
                                        ext=ext,
                                        size_bytes=matched["size_bytes"] if matched else None,
                                        file_mtime=matched["mtime"] if matched else None,
                                        status="matched" if matched else "not_downloaded_locally",
                                        match_confidence=conf,
                                        observed_at=frame.timestamp,
                                    )
                                    stats.artifacts_linked += 1

                    # Upsert reading (Chrome page, Feishu doc, WeChat article, Mini Program)
                    if parsed.reading:
                        db.upsert_reading(
                            source=parsed.reading.source,
                            title=parsed.reading.title,
                            author_or_domain=parsed.reading.author_or_domain,
                            url=parsed.reading.url,
                            content_excerpt=parsed.reading.content_excerpt,
                            seen_at=frame.timestamp,
                            dwell_delta_seconds=5,
                            source_frame_id=frame.id,
                        )
                        stats.readings_updated += 1

                db.set_sync_state("screenpipe_last_frame_id", str(last_id))
                db.commit()
                remaining -= len(frames)
                if len(frames) < batch_size:
                    break
    except Exception:
        db.commit()
        raise

    stats.last_frame_id = last_id
    return stats
