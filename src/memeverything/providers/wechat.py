from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from ..sources.screenpipe import FrameElement, FrameRecord
from .base import ParsedFrameResult, ParsedMessage, ParsedSidebarItem

TIME_DIVIDER_RE = re.compile(
    r"^(?:\d{1,2}:\d{2}|"
    r"(?:昨天|前天|今天|星期[一二三四五六日天]|周[一二三四五六日天])\s*\d{0,2}:?\d{0,2}|"
    r"\d{1,2}月\d{1,2}日(?:\s*\d{1,2}:\d{2})?|"
    r"\d{2,4}[/-]\d{1,2}(?:[/-]\d{1,2})?(?:\s*\d{1,2}:\d{2})?)$"
)

FILE_EXT_RE = re.compile(
    r"([^\s\[\]()（）]+?\.(?:pdf|docx?|xlsx?|pptx?|md|txt|csv|zip|rar|7z|tar|gz|png|jpe?g|mp4|mov|json|py|sql|key|pages|numbers))\b",
    re.IGNORECASE,
)

FILE_SIZE_RE = re.compile(r"\b(\d+(?:\.\d+)?\s*(?:B|KB|K|MB|M|GB|G))\b", re.IGNORECASE)

CONTEXT_MENU_TOKENS = {"复制", "放大阅读", "翻译", "搜一搜", "转发", "收藏", "多选", "提醒", "引用", "删除"}

IGNORED_SIDEBAR_TITLES = {
    "折叠置顶聊天",
    "搜索",
    "Search",
    "公众号",
    "服务号",
    "微信支付",
    "腾讯新闻",
    "微信团队",
    "微信运动",
}

CHROME_NOISE_TOKENS = {
    "发送",
    "Send",
    "长按触控板",
    "语音输入",
    "折叠置顶聊天",
    "搜索",
    "Q",
    "⋯",
    "...",
    "••",
    "⋯••",
    "^",
}


@dataclass
class _Line:
    left: float
    right: float
    top: float
    bottom: float
    text: str
    elements: list[FrameElement]


def _group_into_lines(elements: list[FrameElement], y_tol: float = 0.012) -> list[_Line]:
    positioned = [e for e in elements if e.left is not None and e.top is not None and e.right is not None and e.bottom is not None]
    positioned.sort(key=lambda e: (e.top or 0.0, e.left or 0.0))

    groups: list[list[FrameElement]] = []
    for el in positioned:
        placed = False
        for g in reversed(groups[-5:]):
            g_top = sum(x.top or 0.0 for x in g) / len(g)
            if abs((el.top or 0.0) - g_top) <= y_tol:
                g.append(el)
                placed = True
                break
        if not placed:
            groups.append([el])

    lines: list[_Line] = []
    for g in groups:
        g.sort(key=lambda x: x.left or 0.0)
        # Split into separate segments if there is a wide horizontal gap (> 0.075),
        # preventing side-by-side windows or columns from concatenating into one line.
        segments: list[list[FrameElement]] = []
        for x in g:
            if not segments:
                segments.append([x])
            else:
                prev_r = segments[-1][-1].right or 0.0
                if (x.left or 0.0) - prev_r > 0.075:
                    segments.append([x])
                else:
                    segments[-1].append(x)

        for seg in segments:
            parts: list[str] = []
            prev_right: float | None = None
            for x in seg:
                t = x.text.strip()
                if not t:
                    continue
                if prev_right is not None and (x.left or 0.0) - prev_right > 0.004:
                    parts.append(" ")
                parts.append(t)
                prev_right = x.right
            text = re.sub(r"\s+", " ", "".join(parts)).strip()
            if not text:
                continue
            lines.append(
                _Line(
                    left=min(x.left or 0.0 for x in seg),
                    right=max(x.right or 0.0 for x in seg),
                    top=min(x.top or 0.0 for x in seg),
                    bottom=max(x.bottom or 0.0 for x in seg),
                    text=text,
                    elements=seg,
                )
            )
    lines.sort(key=lambda ln: (ln.top, ln.left))
    return lines


def _is_wechat_green(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    # Light-mode WeChat bubble (#95EC69 -> ~149,236,105) or dark-mode green (~40,180,95)
    return g >= 110 and (g - r) >= 25 and (g - b) >= 20


def _sample_bubble_role(image, line: _Line) -> str | None:
    if image is None:
        return None
    w, h = image.size
    cy = int(min(h - 1, max(0, ((line.top + line.bottom) / 2.0) * h)))
    sample_xs = [
        int(min(w - 1, max(0, (line.left - 0.004) * w))),
        int(min(w - 1, max(0, (line.right + 0.004) * w))),
        int(min(w - 1, max(0, (line.left + 0.002) * w))),
    ]
    green_hits = 0
    for sx in sample_xs:
        rgb = image.getpixel((sx, cy))
        if _is_wechat_green(rgb):
            green_hits += 1
    if green_hits >= 1:
        return "me"
    return "other"


def _clean_chat_title(title: str) -> str:
    t = re.sub(r"^[①-⑳◉◎○●•·\s]+", "", title)
    t = re.sub(r"[⋯•·…]+$", "", t).strip()
    return re.sub(r"\s+", " ", t).strip()


def _infer_chat_type(chat_name: str) -> str:
    if re.search(r"(\(\d+\)|（\d+）|群$|项目组|工作群|实验室.*群)", chat_name):
        return "group"
    if "ClawBot" in chat_name or "机器人" in chat_name or "助手" in chat_name:
        return "bot"
    return "dm"


def _detect_file_info(content: str) -> tuple[str | None, str | None]:
    m = FILE_EXT_RE.search(content)
    if not m:
        return (None, None)
    fname = re.sub(r"^(?:把|将|给|发了?|看了?|这个|那个)+(?=[A-Za-z0-9#_-])", "", m.group(1).strip())
    sm = FILE_SIZE_RE.search(content)
    size_hint = sm.group(1) if sm else None
    return (fname, size_hint)


class WeChatProvider:
    name = "wechat"
    app_names = ("微信", "WeChat")

    def __init__(self, enable_pixel_fallback: bool = True):
        self.enable_pixel_fallback = enable_pixel_fallback

    def parse_frame(
        self,
        frame: FrameRecord,
        *,
        image_fetcher: Callable[[int], object | None] | None = None,
    ) -> ParsedFrameResult | None:
        # Prefer OCR elements for WeChat 4.x (or fallback to all positioned elements)
        positioned = [e for e in frame.elements if e.left is not None and e.top is not None and e.width is not None and e.height is not None]
        if not positioned:
            return None

        ocr_elems = [e for e in positioned if e.source == "ocr"]
        elems = ocr_elems if len(ocr_elems) >= 4 else positioned

        # 1. Dynamic anchor: Search box ("搜索" / "Search")
        search_candidates = [
            e for e in elems
            if e.text.strip() in ("搜索", "Search") or (e.text.strip().startswith("搜索") and len(e.text.strip()) <= 6)
        ]
        if not search_candidates:
            return None
        search_el = min(search_candidates, key=lambda e: (e.top or 1.0, e.left or 1.0))
        top_y = search_el.top or 0.0
        search_x = search_el.left or 0.0

        # 2. Dynamic anchor: Chat header on the same horizontal band to the right of Search
        header_elems = [
            e for e in elems
            if abs((e.top or 0.0) - top_y) <= 0.028
            and (e.left or 0.0) > search_x + 0.06
            and e.text.strip() not in ("⋯", "...", "••", "⋯••", "+", "×", "-")
        ]
        if not header_elems:
            return None

        header_elems.sort(key=lambda e: e.left or 0.0)
        # Exclude far-right icons if they are separated by a huge horizontal gap from the title
        title_elems = [header_elems[0]]
        for he in header_elems[1:]:
            prev_r = title_elems[-1].right or 0.0
            if (he.left or 0.0) - prev_r <= 0.08:
                title_elems.append(he)
            else:
                break

        chat_name = _clean_chat_title(" ".join(e.text.strip() for e in title_elems))
        if not chat_name or len(chat_name) < 1:
            return None
        chat_left = max(0.0, (title_elems[0].left or 0.0) - 0.008)

        # 3. Dynamic anchor: Right boundary & bottom boundary (strictly bound to WeChat window,
        # never expanding into side-by-side windows such as Official Account readers or Feishu)
        send_candidates = [
            e for e in elems
            if e.text.strip() in ("发送", "Send")
            and (e.left or 0.0) > chat_left + 0.10
            and (e.top or 0.0) > top_y + 0.25
        ]
        top_menu_candidates = [
            e for e in elems
            if abs((e.top or 0.0) - top_y) <= 0.03
            and (e.left or 0.0) > chat_left + 0.10
            and e.text.strip() in ("⋯", "...", "••", "⋯••")
        ]

        if send_candidates:
            # Prefer the leftmost valid Send button belonging to this WeChat window.
            # Keep right margin tight (+0.012) so adjacent side-by-side windows (e.g. PDF page
            # counters just 0.025 to the right of Send) are strictly excluded.
            send_el = min(send_candidates, key=lambda e: e.left or 1.0)
            chat_right = (send_el.right or 0.0) + 0.012
            win_h = max((send_el.bottom or 0.0) - top_y, 0.25)
            # Exclude bottom composer box (~16% of window height above send button)
            chat_bottom = (send_el.top or 1.0) - 0.16 * win_h
        elif top_menu_candidates:
            menu_el = min(top_menu_candidates, key=lambda e: e.left or 1.0)
            chat_right = (menu_el.right or 0.0) + 0.010
            in_win = [e for e in elems if (e.right or 0.0) <= chat_right]
            win_bottom = max((e.bottom or 0.0) for e in in_win) if in_win else 0.9
            win_h = max(win_bottom - top_y, 0.25)
            chat_bottom = win_bottom - 0.18 * win_h
        else:
            chat_right = max((e.right or 0.0) for e in elems)
            win_bottom = max((e.bottom or 0.0) for e in elems)
            win_h = max(win_bottom - top_y, 0.25)
            chat_bottom = win_bottom - 0.18 * win_h

        chat_width = max(chat_right - chat_left, 0.15)
        header_bottom = max((e.bottom or top_y) for e in title_elems)
        chat_top = max(header_bottom + 0.004, top_y + 0.03 * win_h)

        # 4. Separate chat pane vs sidebar (strict chat_right without extra horizontal slop)
        chat_elems = [
            e for e in elems
            if (e.left or 0.0) >= chat_left - 0.005
            and (e.right or 0.0) <= chat_right
            and chat_top <= (e.top or 0.0) <= chat_bottom
        ]
        sidebar_elems = [
            e for e in elems
            if (e.right or 0.0) <= chat_left + 0.012
            and (e.top or 0.0) >= chat_top
        ]

        # Skip frames polluted by an open right-click context menu inside the chat area
        menu_hits = sum(1 for e in chat_elems if e.text.strip() in CONTEXT_MENU_TOKENS)
        if menu_hits >= 4:
            return ParsedFrameResult(
                source=self.name,
                chat_name=chat_name,
                chat_type=_infer_chat_type(chat_name),
                activity_subject=chat_name,
                sidebar_items=self._parse_sidebar(sidebar_elems, chat_left),
            )

        # 5. Group chat elements into lines & classify sender role dynamically
        chat_lines = _group_into_lines(chat_elems, y_tol=0.012)
        lazy_image = None
        image_loaded = False

        raw_entries: list[tuple[str, str | None, _Line]] = []
        current_time_hint: str | None = None

        for ln in chat_lines:
            txt = ln.text.strip()
            if not txt or txt in CHROME_NOISE_TOKENS:
                continue
            # Filter tiny bottom toolbar OCR noise (e.g. "8、e", "*、〇")
            if re.fullmatch(r"[\W_0-9a-zA-Z]{1,4}", txt) and ln.top > chat_bottom - 0.04:
                continue

            rel_left = (ln.left - chat_left) / chat_width
            rel_right = (ln.right - chat_left) / chat_width
            rel_center = (rel_left + rel_right) / 2.0

            if TIME_DIVIDER_RE.match(txt) and 0.25 <= rel_center <= 0.75 and (rel_right - rel_left) <= 0.35:
                current_time_hint = txt
                continue

            if rel_left <= 0.22 and rel_right <= 0.80:
                role = "other"
            elif rel_right >= 0.78 and rel_left >= 0.22:
                role = "me"
            else:
                # Wide wrapped line spanning most of the chat pane -> 1px bubble color fallback
                role = None
                if self.enable_pixel_fallback and image_fetcher is not None:
                    if not image_loaded:
                        try:
                            lazy_image = image_fetcher(frame.id)
                        except Exception:
                            lazy_image = None
                        image_loaded = True
                    role = _sample_bubble_role(lazy_image, ln)
                if role is None:
                    # Fallback heuristic: inherit previous bubble if vertically tight, else compare margin distances
                    if raw_entries and (ln.top - raw_entries[-1][2].bottom) <= 0.022:
                        role = raw_entries[-1][0]
                    else:
                        role = "me" if (1.0 - rel_right) < rel_left else "other"

            raw_entries.append((role, current_time_hint, ln))

        # 6. Merge multi-line bubbles of the same sender
        merged_messages: list[ParsedMessage] = []
        cur_role: str | None = None
        cur_time: str | None = None
        cur_lines: list[_Line] = []

        def flush_bubble():
            nonlocal cur_role, cur_time, cur_lines
            if not cur_lines or not cur_role:
                return
            full_text = "\n".join(x.text for x in cur_lines).strip()
            if full_text:
                fname, fsize = _detect_file_info(full_text)
                if fname:
                    mtype = "file"
                elif "[语音" in full_text or "［语音" in full_text:
                    mtype = "voice"
                elif "[链接" in full_text or "［链接" in full_text or "http://" in full_text or "https://" in full_text:
                    mtype = "link"
                else:
                    mtype = "text"
                merged_messages.append(
                    ParsedMessage(
                        sender_role=cur_role,
                        sender_name=chat_name if cur_role == "other" else "我",
                        content=full_text,
                        msg_type=mtype,
                        chat_time_hint=cur_time,
                        file_display_name=fname,
                        file_size_hint=fsize,
                    )
                )
            cur_role = None
            cur_time = None
            cur_lines = []

        for role, thint, ln in raw_entries:
            if cur_lines and cur_role == role:
                vgap = ln.top - cur_lines[-1].bottom
                # Same bubble if vertical gap is tight (< ~2% of screen height) and same horizontal edge
                aligned = (
                    abs(ln.left - cur_lines[-1].left) <= 0.025
                    if role == "other"
                    else abs(ln.right - cur_lines[-1].right) <= 0.025
                )
                if vgap <= 0.020 and aligned:
                    cur_lines.append(ln)
                    continue
            flush_bubble()
            cur_role = role
            cur_time = thint
            cur_lines = [ln]
        flush_bubble()

        sidebar_items = self._parse_sidebar(sidebar_elems, chat_left)

        return ParsedFrameResult(
            source=self.name,
            chat_name=chat_name,
            chat_type=_infer_chat_type(chat_name),
            activity_subject=chat_name,
            activity_category="communication",
            messages=merged_messages,
            sidebar_items=sidebar_items,
        )

    def _parse_sidebar(self, sidebar_elems: list[FrameElement], chat_left: float) -> list[ParsedSidebarItem]:
        lines = _group_into_lines(sidebar_elems, y_tol=0.010)
        if not lines:
            return []

        items: list[ParsedSidebarItem] = []
        i = 0
        while i < len(lines):
            ln = lines[i]
            # Extract trailing time hint if present on the title line (e.g. "公宇航 京东风控 18:28")
            m = re.search(
                r"\s+(\d{1,2}:\d{2}|\d{2}/\d{2}|昨天(?:\s*\d{1,2}:\d{2})?|星期[一二三四五六日天])$",
                ln.text,
            )
            if m:
                title = ln.text[: m.start()].strip()
                time_hint = m.group(1).strip()
                preview = None
                if i + 1 < len(lines):
                    nxt = lines[i + 1]
                    if 0.005 <= (nxt.top - ln.top) <= 0.032 and not re.search(r"\d{1,2}:\d{2}$", nxt.text):
                        preview = nxt.text.strip()
                        i += 1
                if title and title not in IGNORED_SIDEBAR_TITLES and len(title) >= 2:
                    items.append(
                        ParsedSidebarItem(
                            chat_name=_clean_chat_title(title),
                            preview=preview,
                            time_hint=time_hint,
                            chat_type=_infer_chat_type(title),
                        )
                    )
            i += 1
        return items
