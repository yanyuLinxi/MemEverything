from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from ..sources.screenpipe import FrameRecord


@dataclass
class ParsedMessage:
    sender_role: str            # 'me' | 'other' | 'system'
    sender_name: str | None
    content: str
    msg_type: str = "text"      # 'text' | 'file' | 'link' | 'voice' | 'card'
    chat_time_hint: str | None = None
    file_display_name: str | None = None
    file_size_hint: str | None = None


@dataclass
class ParsedSidebarItem:
    chat_name: str
    preview: str | None = None
    time_hint: str | None = None
    chat_type: str = "unknown"


@dataclass
class ParsedReading:
    source: str                 # 'feishu_doc' | 'chrome' | 'wechat_article' | 'wechat_miniprogram'
    title: str
    author_or_domain: str | None = None
    url: str | None = None
    content_excerpt: str = ""


@dataclass
class ParsedFrameResult:
    source: str                 # 'wechat' | 'feishu' | 'chrome' | 'wechat_article' | 'wechat_miniprogram'
    chat_name: str | None = None
    chat_type: str = "unknown"
    activity_subject: str | None = None
    activity_category: str = "communication"
    activity_url: str | None = None
    messages: list[ParsedMessage] = field(default_factory=list)
    sidebar_items: list[ParsedSidebarItem] = field(default_factory=list)
    reading: ParsedReading | None = None


class FrameProvider(Protocol):
    name: str
    app_names: tuple[str, ...]

    def parse_frame(self, frame: FrameRecord, *, image_fetcher=None) -> ParsedFrameResult | None: ...
