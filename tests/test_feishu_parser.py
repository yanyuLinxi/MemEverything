from __future__ import annotations

from memeverything.providers.feishu import FeishuProvider
from memeverything.sources.screenpipe import FrameElement, FrameRecord


def _ax(eid: int, role: str, text: str, left: float, top: float, right: float, height: float = 0.016) -> FrameElement:
    return FrameElement(
        id=eid,
        frame_id=17,
        source="accessibility",
        role=role,
        text=text,
        left=left,
        top=top,
        width=max(0.001, right - left),
        height=height,
        confidence=1.0,
        sort_order=eid,
    )


def test_feishu_chat_and_sidebar_parsing():
    frame = FrameRecord(
        id=17,
        timestamp="2026-11-26T18:28:17+08:00",
        app_name="飞书",
        window_name="飞书",
        browser_url=None,
        focused=True,
        elements=[
            _ax(1, "AXStaticText", "TitleEdgeView", 0.314, 0.181, 0.860, 0.006),
            _ax(2, "AXStaticText", "消息", 0.333, 0.200, 0.351, 0.017),
            _ax(3, "AXButton", "ProfileButton", 0.198, 0.221, 0.230, 0.031),
            _ax(4, "AXButton", "搜索（⌘＋K）", 0.197, 0.264, 0.309, 0.030),
            # Sidebar
            _ax(10, "AXStaticText", "1037 项目组", 0.347, 0.306, 0.388, 0.016),
            _ax(11, "AXStaticText", "18:22", 0.522, 0.306, 0.539, 0.014),
            _ax(12, "AXStaticText", "付民康: 各个产品负责人都要做测试", 0.347, 0.328, 0.537, 0.014),
            # Right chat header
            _ax(20, "AXStaticText", "假勤", 0.582, 0.209, 0.599, 0.017),
            _ax(21, "AXStaticText", "机器人", 0.713, 0.212, 0.729, 0.011),
            # Right chat messages
            _ax(30, "AXStaticText", "18:10", 0.694, 0.255, 0.713, 0.014),
            _ax(31, "AXStaticText", "今天上班辛苦了，别忘记打下班卡哦~", 0.589, 0.275, 0.710, 0.016),
            _ax(32, "AXStaticText", "好的收到", 0.800, 0.340, 0.845, 0.016),
        ],
    )
    res = FeishuProvider().parse_frame(frame)
    assert res is not None
    assert res.chat_name == "假勤"
    assert res.chat_type == "bot"
    assert len(res.messages) == 2
    assert res.messages[0].sender_role == "other"
    assert "下班卡" in res.messages[0].content
    assert res.messages[1].sender_role == "me"
    assert res.messages[1].content == "好的收到"
    assert any(sb.chat_name == "1037 项目组" and "付民康" in (sb.preview or "") for sb in res.sidebar_items)


def test_feishu_doc_reading_view():
    frame = FrameRecord(
        id=18,
        timestamp="2026-11-26T18:35:00+08:00",
        app_name="飞书",
        window_name="1037 商业计划书 - 飞书云文档",
        browser_url=None,
        focused=True,
        elements=[
            _ax(1, "AXStaticText", "TitleEdgeView", 0.220, 0.100, 0.900, 0.006),
            _ax(2, "AXButton", "云文档", 0.120, 0.250, 0.210, 0.030),
            _ax(3, "AXStaticText", "1037 商业计划书 V5", 0.300, 0.200, 0.500, 0.025),
            _ax(4, "AXStaticText", "核心里程碑：Q4 完成内测上线", 0.300, 0.260, 0.600, 0.018),
        ],
    )
    res = FeishuProvider().parse_frame(frame)
    assert res is not None
    assert res.reading is not None
    assert res.reading.source == "feishu_doc"
    assert "商业计划书" in res.reading.title
    assert "内测上线" in res.reading.content_excerpt
