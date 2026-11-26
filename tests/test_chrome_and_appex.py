from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from memeverything.memory_layer import save_markdown_memory
from memeverything.providers.chrome import ChromeProvider
from memeverything.providers.wechat_appex import WeChatAppExProvider
from memeverything.sources.chrome_history import (
    CHROME_EPOCH_OFFSET_SECONDS,
    ChromeHistoryReader,
    classify_domain,
    clean_page_title,
    extract_domain,
)
from memeverything.sources.screenpipe import FrameElement, FrameRecord
from memeverything.storage import MemoryDB


def _to_chrome_us(iso_str: str) -> int:
    dt = datetime.fromisoformat(iso_str).astimezone(timezone.utc)
    return int((dt.timestamp() + CHROME_EPOCH_OFFSET_SECONDS) * 1_000_000)


def _create_fake_chrome_history(path: Path) -> Path:
    con = sqlite3.connect(str(path))
    con.executescript(
        """
        CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER);
        CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER, visit_duration INTEGER);
        CREATE TABLE downloads (id INTEGER PRIMARY KEY, target_path TEXT, total_bytes INTEGER, start_time INTEGER, tab_url TEXT, referrer TEXT);
        """
    )
    t1 = _to_chrome_us("2026-11-26T14:00:00+08:00")
    t2 = _to_chrome_us("2026-11-26T14:30:00+08:00")
    t3 = _to_chrome_us("2026-11-26T15:00:00+08:00")
    t4 = _to_chrome_us("2026-11-26T15:10:00+08:00")
    con.execute("INSERT INTO urls VALUES (1, 'https://github.com/mediar-ai/screenpipe', 'mediar-ai/screenpipe · GitHub', 5, ?)", (t1,))
    con.execute("INSERT INTO urls VALUES (2, 'https://tcn7f9zqgxpm.feishu.cn/sheets/abc', '\u200b\ufeff藤元画册跟踪表 - 飞书云文档', 3, ?)", (t2,))
    con.execute("INSERT INTO urls VALUES (3, 'https://www.zhihu.com/question/123', '(12 封私信) 如何评价 AI Agent 记忆架构 - 知乎', 1, ?)", (t3,))
    con.execute("INSERT INTO urls VALUES (4, 'chrome://settings', 'Settings', 1, ?)", (t4,))

    con.execute("INSERT INTO visits VALUES (10, 1, ?, ?)", (t1, 600 * 1_000_000))   # 10 min dev_tech
    con.execute("INSERT INTO visits VALUES (11, 2, ?, ?)", (t2, 300 * 1_000_000))   # 5 min work_docs
    con.execute("INSERT INTO visits VALUES (12, 3, ?, ?)", (t3, 100 * 1_000_000))   # 100s social_community
    con.execute("INSERT INTO visits VALUES (13, 4, ?, ?)", (t4, 50 * 1_000_000))    # internal chrome:// ignored

    con.execute(
        "INSERT INTO downloads VALUES (1, '/Users/linxi/Downloads/安全研究员JD.pdf', 355161, ?, 'https://tcn7f9zqgxpm.feishu.cn/docx/B2rm', '')",
        (t2,),
    )
    con.commit()
    con.close()
    return path


def test_chrome_history_snapshot_stats_and_downloads(tmp_path: Path):
    hist = _create_fake_chrome_history(tmp_path / "History")
    cat_file = tmp_path / "categories.json"
    cat_file.write_text(json.dumps({"custom.internal.org": "work_docs"}), encoding="utf-8")

    assert clean_page_title("\u200b\ufeff(78 封私信) 首页 - 知乎 - Google Chrome") == "首页 - 知乎"
    assert extract_domain("https://www.zhihu.com/question/123") == "zhihu.com"
    assert classify_domain("tcn7f9zqgxpm.feishu.cn") == "work_docs"

    with MemoryDB(tmp_path / "mem.sqlite") as db:
        reader = ChromeHistoryReader((hist,), categories_path=cat_file)
        snap, v_cnt, dl_cnt = reader.sync_into(db)
        db.commit()

        assert v_cnt == 3  # chrome://settings excluded
        assert dl_cnt == 1

        # Domain share breakdown
        dom_stats = db.get_browser_stats(start_time="2026-11-26", group_by="domain")
        assert dom_stats["total_seconds"] == 1000
        assert dom_stats["items"][0]["key"] == "github.com"
        assert dom_stats["items"][0]["share_percent"] == 60.0
        assert len(dom_stats["top_pages"]) == 3

        # Category share breakdown
        cat_stats = db.get_browser_stats(start_time="2026-11-26", group_by="category")
        shares = {i["key"]: i["share_percent"] for i in cat_stats["items"]}
        assert shares == {"dev_tech": 60.0, "work_docs": 30.0, "social_community": 10.0}

        # Download provenance linked to source_url
        files = db.find_files(source="chrome", query="安全研究员")
        assert len(files) == 1
        assert files[0]["local_path"] == "/Users/linxi/Downloads/安全研究员JD.pdf"
        assert "feishu.cn/docx/B2rm" in files[0]["source_url"]

        # Screenpipe Chrome frame enrichment via snapshot URL match + tab-strip filtering
        frame = FrameRecord(
            id=501,
            timestamp="2026-11-26T14:35:00+08:00",
            app_name="Google Chrome",
            window_name="藤元画册跟踪表 - 飞书云文档 - Google Chrome",
            browser_url=None,
            focused=True,
            elements=[
                # Top tab strip (y <= 0.105) -> MUST BE FILTERED OUT
                FrameElement(1, 501, "accessibility", "AXRadioButton", "固定标签 - 内存 1.0 GB", 0.05, 0.02, 0.10, 0.02, 1.0, 0),
                # Page body content
                FrameElement(2, 501, "accessibility", "AXStaticText", "藤元安全一体机画册第三轮修改意见汇总", 0.15, 0.22, 0.40, 0.02, 1.0, 1),
            ],
        )
        parsed = ChromeProvider(categories_path=cat_file, snapshot=snap).parse_frame(frame)
        assert parsed is not None
        assert parsed.activity_subject == "tcn7f9zqgxpm.feishu.cn"
        assert parsed.activity_category == "work_docs"
        assert parsed.reading is not None
        assert parsed.reading.url == "https://tcn7f9zqgxpm.feishu.cn/sheets/abc"
        assert "内存 1.0 GB" not in parsed.reading.content_excerpt
        assert "第三轮修改意见" in parsed.reading.content_excerpt


def test_wechat_appex_article_and_miniprogram_parsing():
    provider = WeChatAppExProvider()

    # 1. Official Account article frame
    art_frame = FrameRecord(
        id=601,
        timestamp="2026-11-26T19:00:00+08:00",
        app_name="WeChatAppEx",
        window_name="深度拆解 2026 AI Agent 长期记忆架构",
        browser_url=None,
        focused=True,
        elements=[
            FrameElement(1, 601, "ocr", "block", "深度拆解 2026 AI Agent 长期记忆架构", 0.20, 0.12, 0.40, 0.02, 0.9, 1),
            FrameElement(2, 601, "ocr", "block", "原创", 0.20, 0.16, 0.03, 0.015, 0.9, 2),
            FrameElement(3, 601, "ocr", "block", "算法爱好者", 0.24, 0.16, 0.08, 0.015, 0.9, 3),
            FrameElement(4, 601, "ocr", "block", "2026年11月26日 18:26", 0.34, 0.16, 0.12, 0.015, 0.9, 4),
            FrameElement(5, 601, "ocr", "block", "核心结论：原始证据层必须与沉淀记忆层解耦，才能同时兼顾可追溯性与低噪声召回。", 0.20, 0.24, 0.50, 0.04, 0.9, 5),
            FrameElement(6, 601, "ocr", "block", "阅读 10万+ 赞 320 在看 88", 0.20, 0.85, 0.20, 0.015, 0.9, 6),
        ],
    )
    res_art = provider.parse_frame(art_frame)
    assert res_art is not None
    assert res_art.source == "wechat_article"
    assert res_art.activity_category == "news_reading"
    assert res_art.reading is not None
    assert res_art.reading.author_or_domain == "算法爱好者"
    assert "原始证据层" in res_art.reading.content_excerpt

    # 2. Mini Program frame
    mp_frame = FrameRecord(
        id=602,
        timestamp="2026-11-26T19:05:00+08:00",
        app_name="WeChatAppEx",
        window_name="铁路12306",
        browser_url=None,
        focused=True,
        elements=[
            FrameElement(1, 602, "ocr", "block", "小程序", 0.15, 0.05, 0.04, 0.015, 0.9, 1),
            FrameElement(2, 602, "ocr", "block", "武汉 -> 北京西 G520 二等座 ¥520.5", 0.20, 0.30, 0.30, 0.02, 0.9, 2),
        ],
    )
    res_mp = provider.parse_frame(mp_frame)
    assert res_mp is not None
    assert res_mp.source == "wechat_miniprogram"
    assert res_mp.activity_category == "miniprogram"
    assert res_mp.reading is not None
    assert res_mp.reading.title == "铁路12306"
    assert "G520" in res_mp.reading.content_excerpt


def test_durable_memory_layer_and_homophone_recall(tmp_path: Path):
    mem_dir = tmp_path / "memories"
    with MemoryDB(tmp_path / "mem.sqlite") as db:
        saved = save_markdown_memory(
            db=db,
            memories_dir=mem_dir,
            title="公宇航2026年底离职与述职背景",
            content="公宇航所在风控团队计划裁人，他决定明年离职，12月中旬有述职需要写文档。",
            tags=["person:公宇航", "topic:职业变动"],
            evidence_refs=[{"source": "wechat", "session": "公宇航京东风控", "frame_id": 386}],
        )
        assert Path(saved["file_path"]).is_file()
        assert "公宇航" in Path(saved["file_path"]).read_text(encoding="utf-8")

        # Homophone recall ('龚宇航' finds '公宇航' memory!)
        by_homophone = db.list_memories(query="龚宇航")
        assert len(by_homophone) == 1
        assert by_homophone[0]["evidence_refs"][0]["frame_id"] == 386

        # Search memory across kind='memory'
        srch = db.search_memory(query="述职", kind="memory")
        assert len(srch["memories"]) == 1

        # Tag filter
        by_tag = db.list_memories(tag="职业变动")
        assert len(by_tag) == 1

        # Delete cleans both DB row and markdown file
        assert db.delete_memory(saved["id"]) is True
        assert not Path(saved["file_path"]).exists()
        assert db.list_memories() == []
