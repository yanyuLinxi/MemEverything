from __future__ import annotations

import re

from ..sources.screenpipe import FrameElement, FrameRecord
from .base import ParsedFrameResult, ParsedMessage, ParsedReading, ParsedSidebarItem

FEISHU_NAV_LABELS = {
    "ProfileButton",
    "我的头像",
    "搜索（⌘＋K）",
    "消息",
    "知识问答",
    "日历",
    "云文档",
    "多维表格",
    "任务",
    "工作台",
    "通讯录",
    "邮件",
    "视频会议",
    "收藏",
    "知识库",
    "创建",
    "关闭",
}

FEISHU_TIME_RE = re.compile(
    r"^(?:\d{1,2}:\d{2}|昨天|前天|星期[一二三四五六日天]|\d{1,2}月\d{1,2}日(?:\s*\d{1,2}:\d{2})?)$"
)

FEISHU_CHROME_NOISE = {
    "TitleEdgeView",
    "机器人",
    "置顶",
    "展开",
    "收起",
    "更多",
    "发送",
    "去打卡",
    "详情",
    "已读",
}


def _clean_text(s: str) -> str:
    return re.sub(r"[\u200b-\u200d\ufeff]+", "", s or "").strip()


class FeishuProvider:
    name = "feishu"
    app_names = ("飞书", "Feishu", "Lark")

    def parse_frame(self, frame: FrameRecord, *, image_fetcher=None) -> ParsedFrameResult | None:
        # Prefer accessibility tree (zero OCR error on Feishu Electron app)
        ax_elems = [
            e for e in frame.elements
            if e.source == "accessibility"
            and e.left is not None
            and e.top is not None
            and e.right is not None
            and e.height is not None
            and e.height >= 0.004
            and _clean_text(e.text)
        ]
        elems = ax_elems if len(ax_elems) >= 3 else [
            e for e in frame.elements
            if e.left is not None and e.top is not None and e.right is not None and _clean_text(e.text)
        ]
        if not elems:
            return None

        # 1. Dynamic window bounds (TitleEdgeView spans the content area on Feishu macOS)
        title_edge = next((e for e in elems if _clean_text(e.text) == "TitleEdgeView"), None)
        win_right = (title_edge.right if title_edge and title_edge.right else max(e.right or 0.0 for e in elems))
        top_y = (title_edge.top if title_edge and title_edge.top is not None else min(e.top or 0.0 for e in elems))

        # 2. Left Navigation Rail right edge
        nav_btns = [
            e for e in elems
            if _clean_text(e.text) in ("ProfileButton", "搜索（⌘＋K）", "知识问答", "云文档", "多维表格", "日历")
        ]
        nav_right = max((e.right or 0.0) for e in nav_btns) if nav_btns else (title_edge.left if title_edge and title_edge.left else 0.25)

        # 3. Detect if we are in Messenger view (has a session list column with timestamps)
        # Session list timestamps sit between nav_right and ~60% of the content width
        content_width = max(win_right - nav_right, 0.20)
        mid_split_max = nav_right + 0.55 * content_width

        session_time_elems = [
            e for e in elems
            if nav_right + 0.12 * content_width <= (e.left or 0.0) <= mid_split_max
            and (e.top or 0.0) > top_y + 0.06
            and FEISHU_TIME_RE.match(_clean_text(e.text))
        ]

        # Also check "消息" column header near top-left of content area
        msg_header = next(
            (
                e for e in elems
                if _clean_text(e.text) == "消息"
                and (e.left or 0.0) >= nav_right - 0.01
                and (e.left or 0.0) <= nav_right + 0.15 * content_width
                and abs((e.top or 0.0) - top_y) <= 0.06
            ),
            None,
        )

        if not session_time_elems and not msg_header:
            # Likely Feishu Docs / Wiki / Bitable reading view
            return self._parse_doc_view(elems, nav_right, win_right, top_y, frame.window_name)

        session_list_right = (
            max((e.right or 0.0) for e in session_time_elems) + 0.015
            if session_time_elems
            else nav_right + 0.42 * content_width
        )

        sidebar_elems = [
            e for e in elems
            if nav_right <= (e.left or 0.0) <= session_list_right
            and (e.top or 0.0) > top_y + 0.05
        ]
        chat_elems = [
            e for e in elems
            if (e.left or 0.0) > session_list_right
            and (e.right or 0.0) <= win_right + 0.02
        ]

        # 4. Extract chat header from top of right pane
        header_elems = [
            e for e in chat_elems
            if (e.top or 0.0) <= top_y + 0.055
            and _clean_text(e.text) not in FEISHU_NAV_LABELS
            and _clean_text(e.text) != "TitleEdgeView"
        ]
        header_elems.sort(key=lambda e: (e.top or 0.0, e.left or 0.0))

        chat_type = "dm"
        title_parts: list[str] = []
        for he in header_elems:
            t = _clean_text(he.text)
            if t == "机器人":
                chat_type = "bot"
                continue
            if he.role == "AXButton" and len(t) > 12:
                # Subtitle description button like "原「打卡」应用，实现高效考勤管理"
                continue
            if t and t not in FEISHU_CHROME_NOISE:
                title_parts.append(t)
                if len(title_parts) >= 2:
                    break

        chat_name = " ".join(title_parts).strip() or frame.window_name or "飞书会话"
        if re.search(r"(群|项目组|团队|小组|\(\d+\))", chat_name):
            chat_type = "group"

        # 5. Extract messages from right pane body
        body_elems = [
            e for e in chat_elems
            if (e.top or 0.0) > top_y + 0.055
            and e.role == "AXStaticText"
        ]
        body_elems.sort(key=lambda e: (e.top or 0.0, e.left or 0.0))

        chat_left = session_list_right
        chat_width = max(win_right - chat_left, 0.15)
        messages: list[ParsedMessage] = []
        current_time: str | None = None

        # Group body elements by close vertical proximity (cards / multi-line bubbles)
        cur_group: list[FrameElement] = []
        cur_role: str | None = None

        def flush_group():
            nonlocal cur_group, cur_role
            if not cur_group or not cur_role:
                return
            texts = [_clean_text(x.text) for x in cur_group if _clean_text(x.text) not in FEISHU_CHROME_NOISE]
            content = "\n".join(texts).strip()
            if content:
                messages.append(
                    ParsedMessage(
                        sender_role=cur_role,
                        sender_name=chat_name if cur_role == "other" else "我",
                        content=content,
                        msg_type="card" if chat_type == "bot" else "text",
                        chat_time_hint=current_time,
                    )
                )
            cur_group = []
            cur_role = None

        for el in body_elems:
            t = _clean_text(el.text)
            if not t or t in FEISHU_CHROME_NOISE:
                continue
            if FEISHU_TIME_RE.match(t):
                flush_group()
                current_time = t
                continue

            rel_left = ((el.left or 0.0) - chat_left) / chat_width
            rel_right = ((el.right or 0.0) - chat_left) / chat_width
            role = "me" if (rel_right >= 0.82 and rel_left >= 0.25) else "other"

            if cur_group and cur_role == role and ((el.top or 0.0) - (cur_group[-1].bottom or 0.0)) <= 0.030:
                cur_group.append(el)
            else:
                flush_group()
                cur_role = role
                cur_group = [el]
        flush_group()

        sidebar_items = self._parse_sidebar(sidebar_elems, session_time_elems)

        return ParsedFrameResult(
            source=self.name,
            chat_name=chat_name,
            chat_type=chat_type,
            activity_subject=chat_name,
            activity_category="communication",
            messages=messages,
            sidebar_items=sidebar_items,
        )

    def _parse_sidebar(
        self,
        sidebar_elems: list[FrameElement],
        time_elems: list[FrameElement],
    ) -> list[ParsedSidebarItem]:
        items: list[ParsedSidebarItem] = []
        time_elems_sorted = sorted(time_elems, key=lambda e: e.top or 0.0)
        for te in time_elems_sorted:
            ty = te.top or 0.0
            # Title sits on the same horizontal band as timestamp (left of timestamp)
            same_row = [
                e for e in sidebar_elems
                if e.id != te.id
                and abs((e.top or 0.0) - ty) <= 0.012
                and (e.right or 0.0) <= (te.left or 1.0)
                and _clean_text(e.text) not in FEISHU_NAV_LABELS
            ]
            same_row.sort(key=lambda e: e.left or 0.0)
            title = " ".join(_clean_text(e.text) for e in same_row if _clean_text(e.text) != "机器人").strip()
            if not title or len(title) < 2:
                continue

            # Preview sits just below the title row
            preview_row = [
                e for e in sidebar_elems
                if 0.012 < ((e.top or 0.0) - ty) <= 0.036
                and (e.left or 0.0) < (te.right or 1.0)
                and _clean_text(e.text) not in FEISHU_NAV_LABELS
                and _clean_text(e.text) != "机器人"
            ]
            preview_row.sort(key=lambda e: e.left or 0.0)
            preview = "".join(_clean_text(e.text) for e in preview_row).strip() or None
            ctype = "bot" if any(_clean_text(e.text) == "机器人" for e in same_row) else ("group" if "群" in title or "项目组" in title else "dm")
            items.append(
                ParsedSidebarItem(
                    chat_name=title,
                    preview=preview,
                    time_hint=_clean_text(te.text),
                    chat_type=ctype,
                )
            )
        return items

    def _parse_doc_view(
        self,
        elems: list[FrameElement],
        nav_right: float,
        win_right: float,
        top_y: float,
        window_name: str,
    ) -> ParsedFrameResult | None:
        doc_elems = [
            e for e in elems
            if (e.left or 0.0) >= nav_right
            and (e.right or 0.0) <= win_right + 0.02
            and e.role == "AXStaticText"
            and _clean_text(e.text) not in FEISHU_NAV_LABELS
            and _clean_text(e.text) != "TitleEdgeView"
        ]
        doc_elems.sort(key=lambda e: (e.top or 0.0, e.left or 0.0))
        texts = [_clean_text(e.text) for e in doc_elems if _clean_text(e.text)]
        if not texts:
            return None
        title = texts[0][:120] if window_name in ("", "飞书", "Feishu", "Lark") else window_name
        excerpt = "\n".join(texts[:60])
        return ParsedFrameResult(
            source=self.name,
            activity_subject=title,
            activity_category="docs",
            reading=ParsedReading(
                source="feishu_doc",
                title=title,
                author_or_domain="feishu",
                content_excerpt=excerpt,
            ),
        )
