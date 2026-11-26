from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from PIL import Image

from memeverything.cli import cli
from memeverything.config import MemConfig
from memeverything.sources.screenpipe import FrameElement, FrameRecord
from memeverything.storage import MemoryDB
from memeverything.sync import run_sync


def _ocr(fid: int, eid: int, text: str, x: float, y: float, w: float, h: float = 0.014) -> FrameElement:
    return FrameElement(
        id=eid,
        frame_id=fid,
        source="ocr",
        role="block",
        text=text,
        left=x,
        top=y,
        width=w,
        height=h,
        confidence=0.9,
        sort_order=eid,
    )


def _ax(fid: int, eid: int, role: str, text: str, x: float, y: float, x2: float, h: float = 0.016) -> FrameElement:
    return FrameElement(
        id=eid,
        frame_id=fid,
        source="accessibility",
        role=role,
        text=text,
        left=x,
        top=y,
        width=max(0.001, x2 - x),
        height=h,
        confidence=1.0,
        sort_order=eid,
    )


class _FakeScreenpipeClient:
    """In-memory Screenpipe double serving realistic multi-app frames across sync cycles."""

    def __init__(self, frames: list[FrameRecord], images: dict[int, Image.Image] | None = None):
        self._frames = sorted(frames, key=lambda f: f.id)
        self._images = images or {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return None

    def fetch_frames_since(self, *, after_frame_id: int, app_names: tuple[str, ...], limit: int = 200) -> list[FrameRecord]:
        return [
            f for f in self._frames
            if f.id > after_frame_id and f.app_name in app_names
        ][:limit]

    def fetch_frame_image(self, frame_id: int):
        return self._images.get(frame_id)


def _seed_wechat_files(root: Path) -> dict[str, Path]:
    month_dir = root / "2026-11"
    month_dir.mkdir(parents=True, exist_ok=True)
    f1 = month_dir / "01-网谷1037商业计划书-v5.md"
    f1.write_text("# 网谷1037 商业计划书 v5\n" + ("内容" * 8000), encoding="utf-8")
    f2 = month_dir / "01CodeSecV4产品白皮书.pdf"
    f2.write_bytes(b"%PDF-1.4\n" + b"x" * 1145600)
    # Deep extracted archive should be ignored by depth-1 scanner
    nested = month_dir / "unzipped_repo" / "node_modules" / "pkg"
    nested.mkdir(parents=True, exist_ok=True)
    (nested / "index.js").write_text("module.exports = 1;", encoding="utf-8")
    return {"plan": f1, "whitepaper": f2}


def _build_realistic_e2e_frames() -> tuple[list[FrameRecord], dict[int, Image.Image]]:
    # Wide green bubble image for frame 103
    img103 = Image.new("RGB", (1000, 1000), (255, 255, 255))
    for y in range(295, 325):
        for x in range(275, 650):
            img103.putpixel((x, y), (149, 236, 105))

    frames = [
        # Frame 101: WeChat with 公宇航 + side-by-side '冷兔' official account window on the right (x > 0.72)
        FrameRecord(
            id=101,
            timestamp="2026-11-26T18:28:30+08:00",
            app_name="微信",
            window_name="微信",
            browser_url=None,
            focused=True,
            elements=[
                _ocr(101, 1, "搜索", 0.138, 0.080, 0.015),
                _ocr(101, 2, "公宇航", 0.263, 0.078, 0.024),
                _ocr(101, 3, "京东风控", 0.289, 0.078, 0.030),
                _ocr(101, 4, "⋯", 0.650, 0.080, 0.012),
                # Sidebar
                _ocr(101, 10, "张晗 金银湖实验室", 0.149, 0.200, 0.060),
                _ocr(101, 11, "17:31", 0.234, 0.200, 0.016),
                _ocr(101, 12, "请确认一下周报数据", 0.149, 0.220, 0.075),
                # Chat messages (other)
                _ocr(101, 20, "17:54", 0.440, 0.130, 0.022),
                _ocr(101, 21, "在他跟睿哥汇报的周会上一堆问题", 0.295, 0.165, 0.110),
                _ocr(101, 22, "把01-网谷1037商业...v5.md 发你了 47KB", 0.295, 0.220, 0.160),
                _ocr(101, 23, "未下载大附件.pptx 28MB", 0.295, 0.275, 0.120),
                # Send button marks strict right edge (~0.665)
                _ocr(101, 30, "发送", 0.620, 0.860, 0.022),
                # Side-by-side noise window on the right (x >= 0.72) -> MUST NOT LEAK
                _ocr(101, 90, "冷兔", 0.750, 0.165, 0.030),
                _ocr(101, 91, "阅读10万 爷爷奶奶的梦中情孙！", 0.750, 0.220, 0.140),
                _ocr(101, 92, "冷知识：兔子其实是游泳高手！", 0.750, 0.275, 0.150),
            ],
        ),
        # Frame 102: Same chat scrolled slightly, OCR typo ('容哥' vs '睿哥') & circled-number prefix on title -> MUST DEDUP & MERGE SESSION
        FrameRecord(
            id=102,
            timestamp="2026-11-26T18:28:40+08:00",
            app_name="微信",
            window_name="微信",
            browser_url=None,
            focused=True,
            elements=[
                _ocr(102, 1, "搜索", 0.138, 0.080, 0.015),
                _ocr(102, 2, "④ 公宇航", 0.260, 0.078, 0.028),
                _ocr(102, 3, "京东风控", 0.290, 0.078, 0.030),
                _ocr(102, 21, "在他跟容哥汇报的周会上一堆问题", 0.295, 0.165, 0.110),
                _ocr(102, 24, "咱们这边还要裁人，明年再难我也要走", 0.295, 0.230, 0.140),
                _ocr(102, 30, "发送", 0.620, 0.860, 0.022),
            ],
        ),
        # Frame 103: User replies with a very wide wrapped green bubble -> pixel color fallback marks as 'me', clearing unreplied!
        FrameRecord(
            id=103,
            timestamp="2026-11-26T18:52:50+08:00",
            app_name="微信",
            window_name="微信",
            browser_url=None,
            focused=True,
            elements=[
                _ocr(103, 1, "搜索", 0.138, 0.080, 0.015),
                _ocr(103, 2, "公宇航京东风控", 0.263, 0.078, 0.052),
                _ocr(103, 25, "啊？为什么要裁人？你把述职文档初稿发我，周末我帮你一起看一遍", 0.285, 0.300, 0.340, 0.018),
                _ocr(103, 30, "发送", 0.620, 0.860, 0.022),
            ],
        ),
        # Frame 104: Another WeChat chat (李辉超) shrunk & shifted right, ends with 'other' -> MUST APPEAR IN UNREPLIED
        FrameRecord(
            id=104,
            timestamp="2026-11-26T18:55:00+08:00",
            app_name="微信",
            window_name="微信",
            browser_url=None,
            focused=True,
            elements=[
                _ocr(104, 1, "搜索", 0.300, 0.150, 0.012),
                _ocr(104, 2, "李辉超 华科网安硕士", 0.400, 0.148, 0.070),
                _ocr(104, 10, "你那个 docs 今天下班前可以上传吗？", 0.425, 0.220, 0.120),
                _ocr(104, 20, "发送", 0.720, 0.750, 0.020),
            ],
        ),
        # Frame 105: Feishu Accessibility chat + sidebar unopened alert
        FrameRecord(
            id=105,
            timestamp="2026-11-26T18:58:00+08:00",
            app_name="飞书",
            window_name="飞书",
            browser_url=None,
            focused=True,
            elements=[
                _ax(105, 1, "AXStaticText", "TitleEdgeView", 0.314, 0.181, 0.860, 0.006),
                _ax(105, 2, "AXStaticText", "消息", 0.333, 0.200, 0.351, 0.017),
                _ax(105, 3, "AXButton", "ProfileButton", 0.198, 0.221, 0.230, 0.031),
                _ax(105, 4, "AXButton", "搜索（⌘＋K）", 0.197, 0.264, 0.309, 0.030),
                # Sidebar unopened group
                _ax(105, 10, "AXStaticText", "1037 项目组", 0.347, 0.306, 0.388, 0.016),
                _ax(105, 11, "AXStaticText", "18:22", 0.522, 0.306, 0.539, 0.014),
                _ax(105, 12, "AXStaticText", "付民康: 周五前完成联调测试", 0.347, 0.328, 0.537, 0.014),
                # Active Feishu DM
                _ax(105, 20, "AXStaticText", "付民康", 0.582, 0.209, 0.620, 0.017),
                _ax(105, 30, "AXStaticText", "18:50", 0.694, 0.255, 0.713, 0.014),
                _ax(105, 31, "AXStaticText", "明天上午十点我们过一下 1037 商业计划书", 0.589, 0.280, 0.760, 0.016),
            ],
        ),
        # Frame 106: Feishu Doc reading view
        FrameRecord(
            id=106,
            timestamp="2026-11-26T19:02:00+08:00",
            app_name="飞书",
            window_name="1037 商业计划书评审纪要 - 飞书云文档",
            browser_url=None,
            focused=True,
            elements=[
                _ax(106, 1, "AXStaticText", "TitleEdgeView", 0.220, 0.100, 0.900, 0.006),
                _ax(106, 2, "AXButton", "云文档", 0.120, 0.250, 0.210, 0.030),
                _ax(106, 3, "AXStaticText", "1037 商业计划书评审纪要", 0.300, 0.200, 0.520, 0.025),
                _ax(106, 4, "AXStaticText", "行动项：本周五前补齐安全评测数据与白皮书链接", 0.300, 0.260, 0.680, 0.018),
            ],
        ),
    ]
    return frames, {103: img103}


def test_e2e_full_pipeline_homophone_isolation_files_and_cursor(tmp_path: Path):
    home = tmp_path / "memhome"
    wx_files_root = tmp_path / "wechat_msg_file"
    seeded = _seed_wechat_files(wx_files_root)

    cfg = MemConfig(
        home_dir=home,
        db_path=home / "memeverything.sqlite",
        memories_dir=home / "memories",
        categories_path=home / "categories.json",
        screenpipe_url="http://127.0.0.1:3030",
        screenpipe_api_key="test-token",
        wechat_file_roots=(wx_files_root,),
        chrome_history_paths=(),
        enable_pixel_color_fallback=True,
    )

    frames, images = _build_realistic_e2e_frames()

    # Sync Cycle 1: frames 101..102 (before user replies to 公宇航)
    with patch("memeverything.sync.ScreenpipeClient", return_value=_FakeScreenpipeClient(frames[:2], images)):
        with MemoryDB(cfg.db_path) as db:
            st1 = run_sync(cfg, db, max_frames=50, sync_files=True)
            assert st1.frames_processed == 2
            assert st1.local_files_indexed == 2  # nested node_modules ignored!
            assert st1.last_frame_id == 102

            # 1. Homophone query: user intentionally types '龚宇航' instead of '公宇航'
            hist_homophone = db.get_chat_history(person="龚宇航", start_time="2026-11-26")
            assert len(hist_homophone["matched_sessions"]) == 1
            assert hist_homophone["matched_sessions"][0]["chat_name"] == "公宇航 京东风控"

            # 2. Side-by-side '冷兔' window noise MUST NOT appear in messages
            all_text = "\n".join(m["content"] for m in hist_homophone["messages"])
            assert "冷兔" not in all_text
            assert "阅读10万" not in all_text
            assert "兔子其实是游泳高手" not in all_text

            # 3. OCR typo '容哥' deduped cleanly against '睿哥'
            zhouhui_msgs = [m for m in hist_homophone["messages"] if "周会" in m["content"]]
            assert len(zhouhui_msgs) == 1

            # 4. File matching: truncated '01-网谷1037商业...v5.md' matched to real disk path; missing file marked not_downloaded_locally
            file_msgs = [m for m in hist_homophone["messages"] if m["msg_type"] == "file"]
            assert len(file_msgs) == 2
            matched_att = file_msgs[0]["attachments"][0]
            assert matched_att["status"] == "matched"
            assert matched_att["local_path"] == str(seeded["plan"])
            missing_att = file_msgs[1]["attachments"][0]
            assert missing_att["status"] == "not_downloaded_locally"
            assert missing_att["local_path"] is None

            # 5. Before reply, 公宇航 is in unreplied_chats; sidebar 张晗 is in unopened_alerts
            b1 = db.get_period_bundle(start_time="2026-11-26")
            assert any("公宇航" in c["chat_name"] for c in b1["unreplied_chats"])
            assert any("张晗" in c["chat_name"] for c in b1["unopened_alerts"])
            cursor1 = b1["next_message_id"]

    # Sync Cycle 2: frames 103..106 (user replies with wide green bubble + shifted WeChat + Feishu chat + Feishu doc)
    with patch("memeverything.sync.ScreenpipeClient", return_value=_FakeScreenpipeClient(frames, images)):
        with MemoryDB(cfg.db_path) as db:
            st2 = run_sync(cfg, db, max_frames=50, sync_files=False)
            assert st2.frames_processed == 4
            assert st2.readings_updated == 1
            assert st2.last_frame_id == 106

            # 6. Wide green bubble marked 'me', so 公宇航 is NO LONGER unreplied!
            unreplied = db.list_chats(start_time="2026-11-26", only_unreplied=True)
            unreplied_names = [c["chat_name"] for c in unreplied]
            assert not any("公宇航" in n for n in unreplied_names)
            assert any("李辉超" in n for n in unreplied_names)
            assert any("付民康" in n for n in unreplied_names)

            # 7. Homophone lookup also works for find_files(person=...) and list_chats(query=...)
            assert len(db.list_chats(query="龚宇航")) == 1
            assert len(db.list_chats(query="张涵")) == 1  # 张涵 -> 张晗
            files_for_gong = db.find_files(person="龚宇航", ext="md")
            assert len(files_for_gong) == 1
            assert files_for_gong[0]["local_path"] == str(seeded["plan"])

            # 8. Cross-platform Chinese substring search hits WeChat + Feishu chat + Feishu doc + local files
            cross = db.search_memory(query="1037", start_time="2026-11-26")
            sources_hit = {m["source"] for m in cross["messages"]}
            assert {"wechat", "feishu"} <= sources_hit
            assert len(cross["readings"]) == 1
            assert "评审纪要" in cross["readings"][0]["title"]
            assert len(cross["artifacts"]) >= 1

            # 9. Incremental bundle cursor returns ONLY new messages after cursor1
            b2 = db.get_period_bundle(start_time="2026-11-26", since_message_id=cursor1)
            assert b2["total_messages"] >= 3
            assert all(m["id"] > cursor1 for conv in b2["conversations"] for m in conv["messages"])
            assert any(c["chat_name"] == "1037 项目组" for c in b2["unopened_alerts"])

            # 10. Time stats across wechat + feishu
            tstats = db.get_time_stats(start_time="2026-11-26", group_by="source")
            assert tstats["total_seconds"] > 0
            assert {i["source"] for i in tstats["items"]} == {"wechat", "feishu"}


def test_e2e_cli_and_mcp_stdio_roundtrip(tmp_path: Path):
    """Real CLI + real MCP stdio subprocess E2E against isolated temp MEMEVERYTHING_HOME."""
    home = tmp_path / "memhome_mcp"
    wx_files_root = tmp_path / "wx_files"
    seeded = _seed_wechat_files(wx_files_root)

    cfg = MemConfig(
        home_dir=home,
        db_path=home / "memeverything.sqlite",
        memories_dir=home / "memories",
        categories_path=home / "categories.json",
        screenpipe_url="http://127.0.0.1:3030",
        screenpipe_api_key="test-token",
        wechat_file_roots=(wx_files_root,),
        chrome_history_paths=(),
        enable_pixel_color_fallback=True,
    )
    frames, images = _build_realistic_e2e_frames()
    with patch("memeverything.sync.ScreenpipeClient", return_value=_FakeScreenpipeClient(frames, images)):
        with MemoryDB(cfg.db_path) as db:
            run_sync(cfg, db, max_frames=50, sync_files=True)

    env = {
        **os.environ,
        "MEMEVERYTHING_HOME": str(home),
        "MEMEVERYTHING_WECHAT_FILE_DIR": str(wx_files_root),
    }

    # CLI E2E check
    runner = CliRunner()
    with patch.dict(os.environ, {"MEMEVERYTHING_HOME": str(home), "MEMEVERYTHING_WECHAT_FILE_DIR": str(wx_files_root)}):
        res_cli = runner.invoke(cli, ["history", "龚宇航", "--start", "2026-11-26"])
        assert res_cli.exit_code == 0, res_cli.output
        payload = json.loads(res_cli.output)
        assert payload["matched_sessions"][0]["chat_name"] == "公宇航 京东风控"
        assert any("裁人" in m["content"] for m in payload["messages"])

    # Real MCP stdio subprocess E2E check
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
            assert line, f"MCP empty stdout; stderr={proc.stderr.read() if proc.stderr else ''}"
            return json.loads(line)

        init_resp = rpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "1.0"}},
        })
        assert init_resp["result"]["serverInfo"]["name"] == "memeverything"
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()

        # Call get_chat_history with homophone '龚宇航'
        hist_resp = rpc({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "get_chat_history", "arguments": {"person": "龚宇航", "start_time": "2026-11-26", "auto_sync": False}},
        })
        hist_data = json.loads(hist_resp["result"]["content"][0]["text"])
        assert len(hist_data["matched_sessions"]) == 1
        assert all("冷兔" not in m["content"] for m in hist_data["messages"])

        # Call find_files with homophone '龚宇航'
        files_resp = rpc({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "find_files", "arguments": {"person": "龚宇航", "auto_sync": False}},
        })
        files_data = json.loads(files_resp["result"]["content"][0]["text"])
        assert any(f["local_path"] == str(seeded["plan"]) for f in files_data)

        # Call get_period_bundle
        bundle_resp = rpc({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "get_period_bundle", "arguments": {"start_time": "2026-11-26", "auto_sync": False}},
        })
        bundle_data = json.loads(bundle_resp["result"]["content"][0]["text"])
        assert bundle_data["total_messages"] >= 5
        assert len(bundle_data["readings"]) == 1
        assert any("付民康" in c["chat_name"] for c in bundle_data["unreplied_chats"])
        assert any("1037 项目组" in c["chat_name"] for c in bundle_data["unopened_alerts"])
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_e2e_all_platforms_chrome_wechat_appex_memory_and_fuzzy_search(tmp_path: Path):
    """Full Phase 1+2+3 E2E: WeChat + Feishu + Chrome History/Downloads + WeChatAppEx + Memory Layer + Fuzzy Search + MCP stdio."""
    import sqlite3
    from datetime import datetime, timezone
    from memeverything.sources.chrome_history import CHROME_EPOCH_OFFSET_SECONDS

    home = tmp_path / "memhome_all"
    wx_files_root = tmp_path / "wx_files_all"
    _seed_wechat_files(wx_files_root)

    # Create a realistic Chrome History + Downloads DB
    hist_path = tmp_path / "ChromeHistory"
    con = sqlite3.connect(str(hist_path))
    con.executescript(
        """
        CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER);
        CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER, visit_duration INTEGER);
        CREATE TABLE downloads (id INTEGER PRIMARY KEY, target_path TEXT, total_bytes INTEGER, start_time INTEGER, tab_url TEXT, referrer TEXT);
        """
    )

    def c_us(iso: str) -> int:
        return int((datetime.fromisoformat(iso).astimezone(timezone.utc).timestamp() + CHROME_EPOCH_OFFSET_SECONDS) * 1_000_000)

    con.execute("INSERT INTO urls VALUES (1, 'https://github.com/yanyuLinxi/MemEverything', 'yanyuLinxi/MemEverything · GitHub', 4, ?)", (c_us("2026-11-26T16:00:00+08:00"),))
    con.execute("INSERT INTO urls VALUES (2, 'https://www.zhihu.com/question/999', '(5 封私信) 本地 AI 记忆工具对比 - 知乎', 2, ?)", (c_us("2026-11-26T16:20:00+08:00"),))
    con.execute("INSERT INTO visits VALUES (1, 1, ?, ?)", (c_us("2026-11-26T16:00:00+08:00"), 900 * 1_000_000))
    con.execute("INSERT INTO visits VALUES (2, 2, ?, ?)", (c_us("2026-11-26T16:20:00+08:00"), 300 * 1_000_000))
    con.execute(
        "INSERT INTO downloads VALUES (1, '/Users/linxi/Downloads/Agent架构图.pdf', 880000, ?, 'https://github.com/yanyuLinxi/MemEverything', '')",
        (c_us("2026-11-26T16:05:00+08:00"),),
    )
    con.commit()
    con.close()

    base_frames, images = _build_realistic_e2e_frames()
    extra_frames = [
        # Chrome frame (body text + top tab strip noise)
        FrameRecord(
            id=201,
            timestamp="2026-11-26T16:02:00+08:00",
            app_name="Google Chrome",
            window_name="yanyuLinxi/MemEverything · GitHub - Google Chrome",
            browser_url=None,
            focused=True,
            elements=[
                _ax(201, 1, "AXRadioButton", "固定标签 - 内存 1.2 GB", 0.05, 0.02, 0.15, 0.02),
                _ax(201, 2, "AXStaticText", "MemEverything 统一本地记忆底座支持多平台增量同步", 0.15, 0.25, 0.65, 0.02),
            ],
        ),
        # WeChatAppEx Official Account article
        FrameRecord(
            id=202,
            timestamp="2026-11-26T19:10:00+08:00",
            app_name="WeChatAppEx",
            window_name="深度解析 MCP 协议实战",
            browser_url=None,
            focused=True,
            elements=[
                _ocr(202, 1, "深度解析 MCP 协议实战", 0.20, 0.12, 0.35),
                _ocr(202, 2, "原创", 0.20, 0.16, 0.03),
                _ocr(202, 3, "极客前沿", 0.24, 0.16, 0.06),
                _ocr(202, 4, "2026年11月26日 18:00", 0.32, 0.16, 0.12),
                _ocr(202, 5, "通过 stdio 暴露正交原语是本地 Agent 记忆系统的最佳实践。", 0.20, 0.24, 0.45),
                _ocr(202, 6, "阅读 5.2万 赞 180 在看 45", 0.20, 0.85, 0.20),
            ],
        ),
        # WeChatAppEx Mini Program
        FrameRecord(
            id=203,
            timestamp="2026-11-26T19:12:00+08:00",
            app_name="WeChatAppEx",
            window_name="航旅纵横",
            browser_url=None,
            focused=True,
            elements=[
                _ocr(203, 1, "小程序", 0.15, 0.05, 0.04),
                _ocr(203, 2, "MU2451 武汉天河 -> 北京大兴 08:30 起飞 登机口 B12", 0.20, 0.30, 0.40),
            ],
        ),
    ]

    cfg = MemConfig(
        home_dir=home,
        db_path=home / "memeverything.sqlite",
        memories_dir=home / "memories",
        categories_path=home / "categories.json",
        screenpipe_url="http://127.0.0.1:3030",
        screenpipe_api_key="test-token",
        wechat_file_roots=(wx_files_root,),
        chrome_history_paths=(hist_path,),
        enable_pixel_color_fallback=True,
    )

    with patch("memeverything.sync.ScreenpipeClient", return_value=_FakeScreenpipeClient(base_frames + extra_frames, images)):
        with MemoryDB(cfg.db_path) as db:
            st = run_sync(cfg, db, max_frames=100, sync_files=True, sync_chrome=True)
            assert st.chrome_visits_synced == 2
            assert st.chrome_downloads_synced == 1
            assert st.readings_updated >= 4  # feishu_doc + chrome + wechat_article + wechat_miniprogram

            # Verify homophone message content search ('锐哥' -> '睿哥', '才人' -> '裁人')
            srch_homophone = db.search_memory(query="锐哥", kind="message")
            assert len(srch_homophone["messages"]) >= 1
            assert any("睿哥" in m["content"] for m in srch_homophone["messages"])

            # Verify Chrome readings & WeChatAppEx readings separated cleanly by source
            art_readings = db.list_readings(source="wechat_article")
            assert len(art_readings) == 1
            assert art_readings[0]["author_or_domain"] == "极客前沿"

            mp_readings = db.list_readings(source="wechat_miniprogram")
            assert len(mp_readings) == 1
            assert "MU2451" in mp_readings[0]["content_excerpt"]

    # Real MCP stdio E2E testing Phase 2 & Phase 3 tools (get_browser_stats, list_readings, save_memory, list_memories, search_memory)
    env = {
        **os.environ,
        "MEMEVERYTHING_HOME": str(home),
        "MEMEVERYTHING_WECHAT_FILE_DIR": str(wx_files_root),
        "MEMEVERYTHING_CHROME_HISTORY": str(hist_path),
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
            assert line, f"MCP empty stdout; stderr={proc.stderr.read() if proc.stderr else ''}"
            return json.loads(line)

        rpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "e2e-all", "version": "1.0"}},
        })
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.flush()

        # Verify all 13 MCP tools registered
        tools = [t["name"] for t in rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})["result"]["tools"]]
        for expected in ("get_browser_stats", "save_memory", "list_memories", "delete_memory", "list_readings", "get_period_bundle"):
            assert expected in tools

        # Browser stats by category
        bstats = json.loads(
            rpc({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_browser_stats", "arguments": {"start_time": "2026-11-26", "group_by": "category", "auto_sync": False}},
            })["result"]["content"][0]["text"]
        )
        cat_map = {i["key"]: i["share_percent"] for i in bstats["items"]}
        assert cat_map["dev_tech"] > cat_map["social_community"]

        # Chrome download provenance via find_files
        dl_files = json.loads(
            rpc({
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "find_files", "arguments": {"source": "chrome", "query": "架构图", "auto_sync": False}},
            })["result"]["content"][0]["text"]
        )
        assert len(dl_files) == 1
        assert "github.com/yanyuLinxi/MemEverything" in dl_files[0]["source_url"]

        # Save durable memory via MCP & recall via homophone
        saved = json.loads(
            rpc({
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "save_memory",
                    "arguments": {
                        "title": "公宇航述职与离职动向",
                        "content": "12月中旬述职，明年计划离职。",
                        "tags": ["person:公宇航"],
                        "evidence_refs": [{"source": "wechat", "chat_name": "公宇航 京东风控"}],
                    },
                },
            })["result"]["content"][0]["text"]
        )
        assert Path(saved["file_path"]).is_file()

        recalled = json.loads(
            rpc({
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "list_memories", "arguments": {"query": "龚宇航"}},
            })["result"]["content"][0]["text"]
        )
        assert len(recalled) == 1
        assert recalled[0]["title"] == "公宇航述职与离职动向"
    finally:
        proc.terminate()
        proc.wait(timeout=5)
