from __future__ import annotations

import re

from ..sources.screenpipe import FrameElement, FrameRecord
from .base import ParsedFrameResult, ParsedReading

ARTICLE_CUES = ("原创", "发表于", "阅读", "在看", "写留言", "赞", "喜欢此内容的人还喜欢", "mp.weixin.qq.com", "已关注", "轻触阅读原文")
MINIPROGRAM_CUES = ("小程序", "重新进入小程序", "添加到我的小程序", "关于")
DATE_LINE_RE = re.compile(r"(?:20\d{2}年\d{1,2}月\d{1,2}日|\d{4}-\d{2}-\d{2}|发表于\s*[\u4e00-\u9fff]+)")
NOISE_LINES = {"⋯", "...", "×", "-", "+", "放大", "缩小", "转发", "收藏", "在浏览器中打开", "复制链接"}


def _clean_lines(elements: list[FrameElement]) -> list[str]:
    positioned = [e for e in elements if e.text and e.text.strip()]
    positioned.sort(key=lambda e: ((e.top if e.top is not None else 1.0), (e.left if e.left is not None else 1.0)))
    out: list[str] = []
    seen: set[str] = set()
    for e in positioned:
        t = re.sub(r"[\u200b-\u200f\ufeff]+", "", e.text).strip()
        if not t or t in NOISE_LINES or len(t) <= 1:
            continue
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
    return out


class WeChatAppExProvider:
    """Parses WeChat Official Account articles and Mini Programs (WeChatAppEx windows)."""

    name = "wechat_appex"
    app_names = ("WeChatAppEx",)

    def parse_frame(self, frame: FrameRecord, *, image_fetcher=None) -> ParsedFrameResult | None:
        lines = _clean_lines(frame.elements)
        if not lines:
            return None

        joined = "\n".join(lines)
        win_title = (frame.window_name or "").strip()

        article_score = sum(1 for cue in ARTICLE_CUES if cue in joined)
        if DATE_LINE_RE.search(joined):
            article_score += 2
        if sum(len(x) for x in lines) >= 180:
            article_score += 1

        mp_score = sum(1 for cue in MINIPROGRAM_CUES if cue in joined)
        is_article = article_score >= 2 and article_score >= mp_score

        if is_article:
            # Extract article title & official account author
            title = win_title if (win_title and win_title not in ("微信", "WeChat", "WeChatAppEx")) else lines[0][:120]
            author = None
            for idx, ln in enumerate(lines[:10]):
                if ln == "原创" and idx + 1 < len(lines):
                    author = lines[idx + 1][:40]
                    break
                m = re.search(r"公众号[：:]\s*([^\s]+)", ln)
                if m:
                    author = m.group(1)
                    break
                if DATE_LINE_RE.search(ln) and idx > 0 and lines[idx - 1] != title and len(lines[idx - 1]) <= 24:
                    author = lines[idx - 1]
                    break
            url_m = re.search(r"https?://mp\.weixin\.qq\.com/[^\s]+", joined)
            url = frame.browser_url or (url_m.group(0) if url_m else None)
            return ParsedFrameResult(
                source="wechat_article",
                activity_subject=author or title,
                activity_category="news_reading",
                activity_url=url,
                reading=ParsedReading(
                    source="wechat_article",
                    title=title,
                    author_or_domain=author or "微信公众号",
                    url=url,
                    content_excerpt=joined[:3500],
                ),
            )

        # Otherwise classify as Mini Program
        mp_name = win_title if (win_title and win_title not in ("微信", "WeChat", "WeChatAppEx")) else lines[0][:60]
        return ParsedFrameResult(
            source="wechat_miniprogram",
            activity_subject=mp_name,
            activity_category="miniprogram",
            reading=ParsedReading(
                source="wechat_miniprogram",
                title=mp_name,
                author_or_domain="微信小程序",
                content_excerpt=joined[:3000],
            ),
        )
