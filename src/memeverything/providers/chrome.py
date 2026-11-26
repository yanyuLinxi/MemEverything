from __future__ import annotations

import re

from ..sources.chrome_history import (
    ChromeSnapshot,
    classify_domain,
    clean_page_title,
    extract_domain,
    load_domain_categories,
)
from ..sources.screenpipe import FrameElement, FrameRecord
from .base import ParsedFrameResult, ParsedReading

URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
IGNORED_CHROME_TITLES = {"新标签页", "New Tab", "Chrome", "Google Chrome", ""}


def _extract_page_excerpt(elements: list[FrameElement]) -> tuple[str, str | None]:
    """Extract clean page body text from Chrome frames, filtering out the top tab strip & toolbar."""
    url_hint: str | None = None
    body_lines: list[str] = []
    seen: set[str] = set()

    # Prefer accessibility text when available, else OCR
    ax = [e for e in elements if e.source == "accessibility" and e.role != "AXRadioButton"]
    pool = ax if len(ax) >= 5 else elements

    for el in pool:
        txt = re.sub(r"[\u200b-\u200f\ufeff]+", "", el.text or "").strip()
        if not txt:
            continue
        # Capture URL from address bar near top if present
        if (el.top is not None and el.top <= 0.12) or el.role in ("AXTextField", "AXComboBox"):
            m = URL_RE.search(txt)
            if m and not url_hint:
                url_hint = m.group(0)
            continue
        # Filter tab strip / Chrome chrome UI above y=0.105
        if el.top is not None and el.top <= 0.105:
            continue
        if len(txt) <= 1:
            continue
        if txt in seen:
            continue
        seen.add(txt)
        body_lines.append(txt)
        if len(body_lines) >= 80:
            break

    return ("\n".join(body_lines)[:3500], url_hint)


class ChromeProvider:
    name = "chrome"
    app_names = ("Google Chrome", "Chrome")

    def __init__(self, categories_path=None, snapshot: ChromeSnapshot | None = None):
        self.categories = load_domain_categories(categories_path)
        self.snapshot = snapshot

    def set_snapshot(self, snapshot: ChromeSnapshot | None) -> None:
        self.snapshot = snapshot

    def parse_frame(self, frame: FrameRecord, *, image_fetcher=None) -> ParsedFrameResult | None:
        title = clean_page_title(frame.window_name)
        if title in IGNORED_CHROME_TITLES and not frame.browser_url:
            return None

        excerpt, bar_url = _extract_page_excerpt(frame.elements)
        url = frame.browser_url or bar_url
        domain = extract_domain(url) if url else ""

        # Enrich with Chrome History snapshot for exact URL & domain
        if (not url or not domain) and self.snapshot is not None and title:
            matched = self.snapshot.match_url_for_title(title, timestamp_iso=frame.timestamp)
            if matched is not None:
                url = matched.url
                domain = matched.domain

        # Fallback: infer domain/site from page title suffix (e.g. "... - 知乎", "... · GitHub")
        if not domain and title:
            low = title.lower()
            if "知乎" in title:
                domain = "zhihu.com"
            elif "飞书" in title:
                domain = "feishu.cn"
            elif "github" in low:
                domain = "github.com"
            elif "gitlab" in low:
                domain = "gitlab.com"
            elif "bilibili" in low or "哔哩哔哩" in title:
                domain = "bilibili.com"
            elif "localhost" in low:
                domain = "localhost"

        category = classify_domain(domain, self.categories)
        subject = domain or title or "Google Chrome"

        return ParsedFrameResult(
            source=self.name,
            activity_subject=subject,
            activity_category=category,
            activity_url=url,
            reading=ParsedReading(
                source="chrome",
                title=title or subject,
                author_or_domain=domain or None,
                url=url,
                content_excerpt=excerpt,
            ),
        )
