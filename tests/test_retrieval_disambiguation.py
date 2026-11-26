from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from memeverything.storage import MemoryDB


def _seed_contacts_and_readings(db: MemoryDB) -> dict[str, int]:
    # 1. Exact vs Fuzzy-Pinyin test pair: 邹雅毅 + 真实精确联系人
    s_zou = db.upsert_session(source="wechat", chat_name="邹雅毅", chat_type="dm", opened_at="2026-11-26T18:00:00+08:00")
    db.upsert_message(
        source="wechat",
        session_id=s_zou,
        sender_role="other",
        sender_name="邹雅毅",
        content="跳完舞再回来找我",
        msg_type="text",
        observed_at="2026-11-26T18:00:00+08:00",
    )

    # 2. Same-name contacts across WeChat and Feishu: 张伟 (微信) & 张伟 (飞书)
    s_zw_wx = db.upsert_session(source="wechat", chat_name="张伟", chat_type="dm", opened_at="2026-11-26T17:00:00+08:00")
    db.upsert_message(
        source="wechat",
        session_id=s_zw_wx,
        sender_role="other",
        sender_name="张伟",
        content="周末大学同学聚餐定在周六晚上",
        msg_type="text",
        observed_at="2026-11-26T17:00:00+08:00",
    )
    db.upsert_message(
        source="wechat",
        session_id=s_zw_wx,
        sender_role="me",
        sender_name="我",
        content="好的周六见",
        msg_type="text",
        observed_at="2026-11-26T17:05:00+08:00",
    )

    s_zw_fs = db.upsert_session(source="feishu", chat_name="张伟", chat_type="dm", opened_at="2026-11-26T18:10:00+08:00")
    db.upsert_message(
        source="feishu",
        session_id=s_zw_fs,
        sender_role="other",
        sender_name="张伟",
        content="明天架构评审会的 PPT 发你审一下",
        msg_type="text",
        observed_at="2026-11-26T18:10:00+08:00",
    )

    # 3. Frequent contact for sort_by='frequency' and 'dwell'
    s_freq = db.upsert_session(source="wechat", chat_name="公宇航 京东风控", chat_type="dm", opened_at="2026-11-26T16:00:00+08:00")
    freq_msgs = [
        "昨天给我气的在厕所嗷嗷哭",
        "他半路开会就走了",
        "咱们这边还要裁人",
        "十二月中旬还要述职了",
        "周末还得加班写文档",
    ]
    for idx, text in enumerate(freq_msgs):
        db.upsert_message(
            source="wechat",
            session_id=s_freq,
            sender_role="other",
            sender_name="公宇航 京东风控",
            content=text,
            msg_type="text",
            observed_at=f"2026-11-26T16:0{idx}:00+08:00",
        )
    db.record_activity(source="wechat", app_name="微信", subject="公宇航 京东风控", timestamp="2026-11-26T16:00:00+08:00", default_frame_seconds=420)
    db.record_activity(source="wechat", app_name="微信", subject="邹雅毅", timestamp="2026-11-26T18:00:00+08:00", default_frame_seconds=30)

    # 4. Readings for pure-SQLite topic recall ("精力提高" -> no literal "精力提高" in text!)
    db.upsert_reading(
        source="chrome",
        title="如何通过昼夜节律与午休对抗下午犯困",
        author_or_domain="zhihu.com",
        url="https://www.zhihu.com/question/energy-1",
        content_excerpt="科学提升日间专注力与体能恢复：固定起床时间、上午接触自然光、20分钟短午休消除疲劳。",
        seen_at="2026-11-24T21:00:00+08:00",
        dwell_delta_seconds=240,
    )
    db.upsert_reading(
        source="wechat_article",
        title="深度睡眠与脑力恢复的 5 个习惯",
        author_or_domain="神经科学笔记",
        url=None,
        content_excerpt="高质量睡眠直接决定第二天的工作效率与精力水平，减少咖啡因依赖。",
        seen_at="2026-11-25T22:15:00+08:00",
        dwell_delta_seconds=180,
    )
    db.upsert_reading(
        source="chrome",
        title="SQLite WAL 模式原理解析",
        author_or_domain="github.com",
        url="https://github.com/sqlite/wal",
        content_excerpt="Write-Ahead Logging allows concurrent readers during writes.",
        seen_at="2026-11-26T10:00:00+08:00",
        dwell_delta_seconds=120,
    )
    db.commit()
    return {"zou": s_zou, "zw_wx": s_zw_wx, "zw_fs": s_zw_fs, "freq": s_freq}


def test_strict_exact_first_and_fuzzy_pinyin_zhou_to_zou(tmp_path: Path):
    with MemoryDB(tmp_path / "mem.sqlite") as db:
        _seed_contacts_and_readings(db)

        # 1. Exact match short-circuits and never returns fuzzy noise
        res_exact = db.get_chat_history(person="邹雅毅")
        assert res_exact["status"] == "ok"
        assert res_exact["match_mode"] == "exact"
        assert len(res_exact["matched_sessions"]) == 1
        assert res_exact["messages"][0]["content"] == "跳完舞再回来找我"

        # 2. Tier-2 standard pinyin match: 龚宇航 -> 公宇航 京东风控
        res_py = db.get_chat_history(person="龚宇航")
        assert res_py["status"] == "fuzzy_matched"
        assert res_py["match_mode"] == "pinyin"
        assert res_py["matched_sessions"][0]["chat_name"] == "公宇航 京东风控"

        # 3. Tier-3 fuzzy pinyin match (zh/z flat-retroflex): 周雅怡 -> 邹雅毅
        res_fpy = db.get_chat_history(person="周雅怡")
        assert res_fpy["status"] == "fuzzy_matched"
        assert res_fpy["match_mode"] == "fuzzy_pinyin"
        assert res_fpy["match_score"] >= 0.85
        assert res_fpy["matched_sessions"][0]["chat_name"] == "邹雅毅"
        assert res_fpy["messages"][0]["content"] == "跳完舞再回来找我"

        # 4. If an exact '周雅怡' ALSO exists, exact MUST win exclusively over '邹雅毅'
        s_zhou = db.upsert_session(source="wechat", chat_name="周雅怡", chat_type="dm", opened_at="2026-11-26T19:00:00+08:00")
        db.upsert_message(
            source="wechat",
            session_id=s_zhou,
            sender_role="other",
            sender_name="周雅怡",
            content="我是真正的周雅怡",
            msg_type="text",
            observed_at="2026-11-26T19:00:00+08:00",
        )
        db.commit()
        res_exact_zhou = db.get_chat_history(person="周雅怡")
        assert res_exact_zhou["status"] == "ok"
        assert res_exact_zhou["match_mode"] == "exact"
        assert len(res_exact_zhou["matched_sessions"]) == 1
        assert res_exact_zhou["messages"][0]["content"] == "我是真正的周雅怡"


def test_same_name_disambiguation_session_id_and_alias(tmp_path: Path):
    with MemoryDB(tmp_path / "mem.sqlite") as db:
        ids = _seed_contacts_and_readings(db)

        # Same-name '张伟' exists in BOTH WeChat & Feishu -> MUST return ambiguous with rich snippets, NOT mix messages
        amb = db.get_chat_history(person="张伟")
        assert amb["status"] == "ambiguous"
        assert amb["messages"] == []
        assert len(amb["candidates"]) == 2
        by_src = {c["source"]: c for c in amb["candidates"]}
        assert any("同学聚餐" in s for s in by_src["wechat"]["recent_snippets"])
        assert any("架构评审" in s for s in by_src["feishu"]["recent_snippets"])

        # Disambiguate by explicit session_id
        exact_fs = db.get_chat_history(session_id=ids["zw_fs"])
        assert exact_fs["status"] == "ok"
        assert exact_fs["match_mode"] == "session_id"
        assert len(exact_fs["messages"]) == 1
        assert "架构评审" in exact_fs["messages"][0]["content"]

        # Disambiguate by source filter
        exact_wx = db.get_chat_history(person="张伟", source="wechat")
        assert exact_wx["status"] == "ok"
        assert len(exact_wx["messages"]) == 2

        # Bind permanent alias -> exact tier unique hit forever
        updated = db.set_session_alias(session_id=ids["zw_wx"], aliases=["大学同学张伟", "大伟"])
        assert updated is not None
        assert "大伟" in updated["aliases"]
        by_alias = db.get_chat_history(person="大伟")
        assert by_alias["status"] == "ok"
        assert by_alias["match_mode"] == "exact"
        assert by_alias["matched_sessions"][0]["id"] == ids["zw_wx"]


def test_contact_browsing_sorting_and_pure_sqlite_topic_recall(tmp_path: Path):
    with MemoryDB(tmp_path / "mem.sqlite") as db:
        _seed_contacts_and_readings(db)

        # Contact browsing sorts
        by_freq = db.list_chats(sort_by="frequency")
        assert by_freq[0]["chat_name"] == "公宇航 京东风控"
        assert by_freq[0]["message_count"] == 5
        assert by_freq[0]["last_message_snippet"] is not None

        by_dwell = db.list_chats(sort_by="dwell")
        assert by_dwell[0]["chat_name"] == "公宇航 京东风控"
        assert by_dwell[0]["dwell_seconds"] == 420

        by_py = db.list_chats(sort_by="pinyin")
        names_py = [c["chat_name"] for c in by_py]
        assert names_py[0] == "公宇航 京东风控"  # g comes before z (张伟 / 邹雅毅)

        # Pure-SQLite multi-keyword OR recall for vague topic "精力提高"
        recalled = db.list_readings(
            start_time="2026-11-20",
            queries=["精力", "疲劳", "专注", "睡眠", "午休"],
            compact=True,
        )
        assert len(recalled) == 2  # SQLite WAL article excluded
        assert all("snippet" in r and "content_excerpt" not in r for r in recalled)
        # First item matches more terms (专注, 午休, 疲劳) -> ranked highest!
        assert "昼夜节律" in recalled[0]["title"]
        assert len(recalled[0]["matched_terms"]) >= 3

        # Also works via search_memory(queries=..., kind='reading')
        srch = db.search_memory(queries=["精力", "疲劳", "睡眠"], kind="reading", start_time="2026-11-20")
        assert len(srch["readings"]) == 2

        # Compact full catalog scan over last 7 days (no keywords needed)
        catalog = db.list_readings(start_time="2026-11-20", compact=True)
        assert len(catalog) == 3


def test_e2e_mcp_disambiguation_fuzzy_zhou_and_topic_recall(tmp_path: Path):
    """End-to-end MCP stdio test for 周雅怡->邹雅毅, same-name 张伟 disambiguation, alias binding, and OR topic recall."""
    home = tmp_path / "memhome_disambig"
    home.mkdir(parents=True, exist_ok=True)
    with MemoryDB(home / "memeverything.sqlite") as db:
        ids = _seed_contacts_and_readings(db)

    env = {
        **os.environ,
        "MEMEVERYTHING_HOME": str(home),
        "MEMEVERYTHING_CHROME_HISTORY": "",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "memeverything.mcp_server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        def rpc(msg: dict) -> dict:
            assert proc.stdin and proc.stdout
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline().strip()
            assert line, f"Empty stdout; stderr={proc.stderr.read() if proc.stderr else ''}"
            return json.loads(line)

        rpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "e2e-disambig", "version": "1.0"}},
        })
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()

        # 1. 周雅怡 -> 邹雅毅 via MCP
        r1 = json.loads(
            rpc({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_chat_history", "arguments": {"person": "周雅怡", "auto_sync": False}},
            })["result"]["content"][0]["text"]
        )
        assert r1["status"] == "fuzzy_matched"
        assert r1["match_mode"] == "fuzzy_pinyin"
        assert r1["matched_sessions"][0]["chat_name"] == "邹雅毅"

        # 2. Same-name 张伟 -> ambiguous candidates -> pick session_id
        r2 = json.loads(
            rpc({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_chat_history", "arguments": {"person": "张伟", "auto_sync": False}},
            })["result"]["content"][0]["text"]
        )
        assert r2["status"] == "ambiguous"
        assert len(r2["candidates"]) == 2

        # 3. Bind alias via set_session_alias MCP tool & re-query
        rpc({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "set_session_alias", "arguments": {"session_id": ids["zw_fs"], "aliases": ["架构张伟"]}},
        })
        r3 = json.loads(
            rpc({
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "get_chat_history", "arguments": {"person": "架构张伟", "auto_sync": False}},
            })["result"]["content"][0]["text"]
        )
        assert r3["status"] == "ok"
        assert r3["match_mode"] == "exact"
        assert "架构评审" in r3["messages"][0]["content"]

        # 4. Multi-keyword compact reading recall for "精力提高"
        r4 = json.loads(
            rpc({
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "list_readings",
                    "arguments": {
                        "start_time": "2026-11-20",
                        "queries": ["精力", "疲劳", "专注", "睡眠", "午休"],
                        "compact": True,
                        "auto_sync": False,
                    },
                },
            })["result"]["content"][0]["text"]
        )
        assert len(r4) == 2
        assert "昼夜节律" in r4[0]["title"]
    finally:
        proc.terminate()
        proc.wait(timeout=5)
