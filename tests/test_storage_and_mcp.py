from __future__ import annotations

from pathlib import Path

from memeverything.storage import MemoryDB


def test_storage_dedup_search_files_and_bundle(tmp_path: Path):
    db_path = tmp_path / "memeverything.sqlite"
    with MemoryDB(db_path) as db:
        sid = db.upsert_session(
            source="wechat",
            chat_name="公宇航 京东风控",
            chat_type="dm",
            opened_at="2026-11-26T18:28:30+08:00",
        )
        # Insert message + near-duplicate with 1-char OCR typo ('容哥' vs '睿哥')
        m1, is_new1 = db.upsert_message(
            source="wechat",
            session_id=sid,
            sender_role="other",
            sender_name="公宇航 京东风控",
            content="在他跟睿哥汇报的周会上一堆问题",
            msg_type="text",
            observed_at="2026-11-26T18:28:30+08:00",
            chat_time_hint="17:54",
            source_frame_id=19,
        )
        m2, is_new2 = db.upsert_message(
            source="wechat",
            session_id=sid,
            sender_role="other",
            sender_name="公宇航 京东风控",
            content="在他跟容哥汇报的周会上一堆问题",
            msg_type="text",
            observed_at="2026-11-26T18:28:39+08:00",
            chat_time_hint="17:54",
            source_frame_id=20,
        )
        assert is_new1 is True
        assert is_new2 is False
        assert m1 == m2

        # Add a file message + linked artifact
        mf, _ = db.upsert_message(
            source="wechat",
            session_id=sid,
            sender_role="other",
            sender_name="公宇航 京东风控",
            content="01CodeSecV4产品白皮书.pdf 2.4MB",
            msg_type="file",
            observed_at="2026-11-26T18:29:00+08:00",
            source_frame_id=22,
        )
        db.upsert_artifact(
            source="wechat",
            session_id=sid,
            message_id=mf,
            display_name="01CodeSecV4产品白皮书.pdf",
            size_hint="2.4MB",
            local_path="/Users/linxi/msg/file/2026-11/01CodeSecV4产品白皮书.pdf",
            source_url=None,
            ext="pdf",
            size_bytes=2500000,
            file_mtime="2026-11-26T18:28:55+08:00",
            status="matched",
            match_confidence=0.96,
            observed_at="2026-11-26T18:29:00+08:00",
        )

        # Unopened sidebar chat
        db.upsert_session(
            source="feishu",
            chat_name="1037 项目组",
            chat_type="group",
            sidebar_preview="付民康: 各个产品负责人都要做测试",
            sidebar_time="18:22",
            sidebar_seen_at="2026-11-26T18:28:17+08:00",
        )

        db.record_activity(
            source="wechat",
            app_name="微信",
            subject="公宇航 京东风控",
            timestamp="2026-11-26T18:28:30+08:00",
        )
        db.record_activity(
            source="wechat",
            app_name="微信",
            subject="公宇航 京东风控",
            timestamp="2026-11-26T18:29:00+08:00",
        )
        db.commit()

        # 1. Fuzzy person history + attachment path
        hist = db.get_chat_history(person="宇航")
        assert len(hist["matched_sessions"]) == 1
        assert len(hist["messages"]) == 2
        assert hist["messages"][1]["attachments"][0]["local_path"].endswith("01CodeSecV4产品白皮书.pdf")

        # 2. Chinese substring search
        srch = db.search_memory(query="周会")
        assert len(srch["messages"]) == 1

        # 3. File search
        files = db.find_files(person="宇航", ext="pdf")
        assert len(files) == 1
        assert files[0]["local_path"].endswith("01CodeSecV4产品白皮书.pdf")

        # 4. Period bundle + unreplied + unopened + cursor
        bundle = db.get_period_bundle(start_time="2026-11-26")
        assert bundle["total_messages"] == 2
        assert bundle["next_message_id"] == mf
        assert any(c["chat_name"] == "公宇航 京东风控" for c in bundle["unreplied_chats"])
        assert any(c["chat_name"] == "1037 项目组" for c in bundle["unopened_alerts"])

        # Incremental cursor yields 0 new messages
        bundle2 = db.get_period_bundle(start_time="2026-11-26", since_message_id=bundle["next_message_id"])
        assert bundle2["total_messages"] == 0

        # Time stats
        stats = db.get_time_stats(start_time="2026-11-26", group_by="subject")
        assert stats["total_seconds"] == 35
        assert stats["items"][0]["share_percent"] == 100.0
