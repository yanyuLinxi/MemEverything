from __future__ import annotations

from PIL import Image

from memeverything.providers.wechat import WeChatProvider
from memeverything.sources.screenpipe import FrameElement, FrameRecord
from memeverything.sources.wechat_files import match_file_candidate


def _el(eid: int, text: str, left: float, top: float, width: float, height: float = 0.015) -> FrameElement:
    return FrameElement(
        id=eid,
        frame_id=1,
        source="ocr",
        role="block",
        text=text,
        left=left,
        top=top,
        width=width,
        height=height,
        confidence=0.9,
        sort_order=eid,
    )


def _build_wechat_frame(dx: float = 0.0, dy: float = 0.0, scale: float = 1.0) -> FrameRecord:
    """Build a synthetic WeChat frame shifted by (dx, dy) and scaled by `scale` to verify dynamic invariance."""
    def m(eid, text, x, y, w, h=0.014):
        return _el(eid, text, dx + x * scale, dy + y * scale, w * scale, h * scale)

    elements = [
        # Top bar anchors
        m(1, "搜索", 0.138, 0.080, 0.015),
        m(2, "公宇航", 0.263, 0.078, 0.024),
        m(3, "京东风控", 0.289, 0.078, 0.030),
        m(4, "⋯", 0.670, 0.080, 0.012),
        # Sidebar items
        m(10, "李辉超", 0.150, 0.200, 0.030),
        m(11, "17:47", 0.234, 0.200, 0.016),
        m(12, "你那个 docs 可以上传", 0.150, 0.220, 0.080),
        # Chat pane: other (left-aligned)
        m(20, "17:54", 0.450, 0.120, 0.022),
        m(21, "昨天给我气的在厕所嗷嗷哭", 0.297, 0.150, 0.085),
        m(22, "把01CodeSecV4产品白皮书.pdf 发你了 2.4MB", 0.297, 0.220, 0.150),
        # Chat pane: me (right-aligned)
        m(30, "收到，我今晚看下回复你", 0.560, 0.300, 0.110),
        # Bottom Send button anchor
        m(40, "发送", 0.640, 0.860, 0.024),
    ]
    return FrameRecord(
        id=1,
        timestamp="2026-11-26T18:28:42+08:00",
        app_name="微信",
        window_name="微信",
        browser_url=None,
        focused=True,
        elements=elements,
    )


def test_wechat_dynamic_window_resize_and_move():
    provider = WeChatProvider(enable_pixel_fallback=False)

    # Normal window vs moved & shrunk window
    for dx, dy, scale in [(0.0, 0.0, 1.0), (0.20, 0.10, 0.70), (-0.05, 0.02, 1.15)]:
        frame = _build_wechat_frame(dx=dx, dy=dy, scale=scale)
        res = provider.parse_frame(frame)
        assert res is not None
        assert res.chat_name == "公宇航 京东风控"
        assert len(res.messages) == 3

        assert res.messages[0].sender_role == "other"
        assert "厕所嗷嗷哭" in res.messages[0].content
        assert res.messages[0].chat_time_hint == "17:54"

        assert res.messages[1].sender_role == "other"
        assert res.messages[1].msg_type == "file"
        assert res.messages[1].file_display_name == "01CodeSecV4产品白皮书.pdf"
        assert res.messages[1].file_size_hint == "2.4MB"

        assert res.messages[2].sender_role == "me"
        assert "今晚看下" in res.messages[2].content

        # Sidebar cleanly separated
        assert any(sb.chat_name == "李辉超" and sb.time_hint == "17:47" for sb in res.sidebar_items)


def test_wechat_context_menu_filtered():
    frame = _build_wechat_frame()
    # Inject open context menu items in chat area
    for idx, word in enumerate(["复制", "放大阅读", "翻译", "转发", "收藏", "删除"], start=100):
        frame.elements.append(_el(idx, word, 0.38, 0.20 + idx * 0.001, 0.03))
    res = WeChatProvider(enable_pixel_fallback=False).parse_frame(frame)
    assert res is not None
    assert res.messages == []


def test_wechat_pixel_color_fallback_for_wide_message():
    # Create a 1000x1000 white image with a WeChat green band at y=200..220
    img = Image.new("RGB", (1000, 1000), (255, 255, 255))
    for y in range(195, 225):
        for x in range(280, 680):
            img.putpixel((x, y), (149, 236, 105))  # WeChat green

    frame = FrameRecord(
        id=99,
        timestamp="2026-11-26T18:30:00+08:00",
        app_name="微信",
        window_name="微信",
        browser_url=None,
        focused=True,
        elements=[
            _el(1, "搜索", 0.138, 0.080, 0.015),
            _el(2, "张三", 0.263, 0.078, 0.025),
            # Very wide wrapped line spanning rel_left ~0.07 to rel_right ~0.92
            _el(3, "这是一条非常非常长占满整行宽度的回复消息用来测试像素颜色兜底机制", 0.290, 0.200, 0.360, 0.018),
            _el(4, "发送", 0.650, 0.860, 0.024),
        ],
    )
    res = WeChatProvider(enable_pixel_fallback=True).parse_frame(frame, image_fetcher=lambda _fid: img)
    assert res is not None
    assert len(res.messages) == 1
    assert res.messages[0].sender_role == "me"


def test_truncated_filename_fuzzy_matching():
    local_files = [
        {
            "filename": "01-网谷1037商业计划书-v5.md",
            "normalized_name": "01网谷1037商业计划书v5md",
            "ext": "md",
            "size_bytes": 48000,
            "mtime": "2026-11-26T15:00:00+08:00",
            "abs_path": "/tmp/msg/file/2026-11/01-网谷1037商业计划书-v5.md",
        },
        {
            "filename": "01CodeSecV4产品白皮书.pdf",
            "normalized_name": "01codesecv4产品白皮书pdf",
            "ext": "pdf",
            "size_bytes": 2500000,
            "mtime": "2026-11-25T10:00:00+08:00",
            "abs_path": "/tmp/msg/file/2026-11/01CodeSecV4产品白皮书.pdf",
        },
    ]
    matched, conf = match_file_candidate(
        display_name="01-网谷1037商业...v5.md",
        size_hint="47KB",
        observed_at="2026-11-26T15:30:00+08:00",
        local_files=local_files,
    )
    assert matched is not None
    assert matched["abs_path"].endswith("01-网谷1037商业计划书-v5.md")
    assert conf >= 0.85


def test_wechat_tight_right_boundary_excludes_adjacent_pdf_counter():
    """Regression test: adjacent PDF viewer page counter ('1/8' at x=0.701..0.720) right next to
    WeChat Send button (x=0.662..0.675) must NEVER leak into chat messages."""
    frame = FrameRecord(
        id=478,
        timestamp="2026-11-26T19:59:03+08:00",
        app_name="微信",
        window_name="微信",
        browser_url=None,
        focused=True,
        elements=[
            _el(1, "搜索", 0.138, 0.079, 0.015),
            _el(2, "邹雅毅", 0.286, 0.079, 0.040),
            # Adjacent PDF viewer right next to WeChat border (just 0.026 right of Send!)
            _el(3, "1/8", 0.701, 0.119, 0.019),
            _el(4, "WANGGU1033", 0.861, 0.200, 0.032),
            _el(5, "藤元•安全一体机", 0.841, 0.215, 0.052),
            # Real chat messages
            _el(10, "太好笑了", 0.296, 0.161, 0.030),
            _el(11, "这个舞", 0.296, 0.215, 0.024),
            _el(12, "我已经能想象了", 0.598, 0.530, 0.049),
            _el(20, "发送", 0.662, 0.856, 0.013),
        ],
    )
    res = WeChatProvider(enable_pixel_fallback=False).parse_frame(frame)
    assert res is not None
    texts = [m.content for m in res.messages]
    assert texts == ["太好笑了", "这个舞", "我已经能想象了"]
    assert all("1/8" not in t and "藤元" not in t and "WANGGU" not in t for t in texts)
