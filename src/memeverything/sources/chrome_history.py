from __future__ import annotations

import json
import re
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..storage.db import MemoryDB, normalize_text
from ..time_utils import local_tz

CHROME_EPOCH_OFFSET_SECONDS = 11644473600
INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]+")
UNREAD_PREFIX_RE = re.compile(r"^\(\d+[^)]*\)\s*")

DEFAULT_DOMAIN_CATEGORIES: dict[str, str] = {
    # Work & Docs
    "feishu.cn": "work_docs",
    "larksuite.com": "work_docs",
    "notion.so": "work_docs",
    "docs.google.com": "work_docs",
    "drive.google.com": "work_docs",
    "mail.google.com": "work_docs",
    "calendar.google.com": "work_docs",
    "yuque.com": "work_docs",
    "shimo.im": "work_docs",
    "confluence": "work_docs",
    "jira": "work_docs",
    "linear.app": "work_docs",
    # Dev & Tech
    "github.com": "dev_tech",
    "gitlab.com": "dev_tech",
    "stackoverflow.com": "dev_tech",
    "pypi.org": "dev_tech",
    "npmjs.com": "dev_tech",
    "docs.python.org": "dev_tech",
    "developer.apple.com": "dev_tech",
    "juejin.cn": "dev_tech",
    "csdn.net": "dev_tech",
    "cnblogs.com": "dev_tech",
    "localhost": "dev_tech",
    "127.0.0.1": "dev_tech",
    # AI & Research
    "chatgpt.com": "ai_research",
    "openai.com": "ai_research",
    "claude.ai": "ai_research",
    "anthropic.com": "ai_research",
    "gemini.google.com": "ai_research",
    "aistudio.google.com": "ai_research",
    "deepseek.com": "ai_research",
    "arxiv.org": "ai_research",
    "huggingface.co": "ai_research",
    "perplexity.ai": "ai_research",
    "x.ai": "ai_research",
    # Social & Community
    "zhihu.com": "social_community",
    "x.com": "social_community",
    "twitter.com": "social_community",
    "reddit.com": "social_community",
    "xiaohongshu.com": "social_community",
    "v2ex.com": "social_community",
    "linux.do": "social_community",
    "weibo.com": "social_community",
    "news.ycombinator.com": "social_community",
    # Video & Media
    "bilibili.com": "video_media",
    "youtube.com": "video_media",
    "douyin.com": "video_media",
    "netflix.com": "video_media",
    # News & Reading
    "mp.weixin.qq.com": "news_reading",
    "medium.com": "news_reading",
    "substack.com": "news_reading",
    "36kr.com": "news_reading",
    # Search & Tools
    "google.com": "search_tools",
    "bing.com": "search_tools",
    "baidu.com": "search_tools",
    "jd.com": "shopping_life",
    "taobao.com": "shopping_life",
    "tmall.com": "shopping_life",
}


def clean_page_title(title: str | None) -> str:
    if not title:
        return ""
    s = INVISIBLE_CHARS_RE.sub("", title)
    s = re.sub(r"\s+-\s+Google Chrome$", "", s.strip())
    s = UNREAD_PREFIX_RE.sub("", s)
    return re.sub(r"\s+", " ", s).strip()


def extract_domain(url: str | None) -> str:
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


def load_domain_categories(custom_path: Path | None = None) -> dict[str, str]:
    mapping = dict(DEFAULT_DOMAIN_CATEGORIES)
    if custom_path and custom_path.is_file():
        try:
            user_map = json.loads(custom_path.read_text(encoding="utf-8"))
            if isinstance(user_map, dict):
                for k, v in user_map.items():
                    if isinstance(k, str) and isinstance(v, str):
                        mapping[k.lower()] = v
        except Exception:
            pass
    return mapping


def classify_domain(domain: str, categories: dict[str, str] | None = None) -> str:
    if not domain:
        return "other"
    d = domain.lower()
    cmap = categories or DEFAULT_DOMAIN_CATEGORIES
    if d in cmap:
        return cmap[d]
    # Suffix subdomain match (e.g. tcn7f9zqgxpm.feishu.cn -> feishu.cn)
    for pattern, cat in cmap.items():
        if d.endswith("." + pattern) or pattern in d:
            return cat
    return "other"


def chrome_time_to_iso(chrome_us: int | None) -> str | None:
    if not chrome_us or chrome_us <= 0:
        return None
    unix_secs = (chrome_us / 1_000_000.0) - CHROME_EPOCH_OFFSET_SECONDS
    if unix_secs < 946684800:  # before 2000-01-01
        return None
    dt = datetime.fromtimestamp(unix_secs, tz=timezone.utc).astimezone(local_tz())
    return dt.isoformat(timespec="seconds")


@dataclass
class ChromeVisitRecord:
    visit_id: int
    url: str
    domain: str
    title: str
    visited_at: str
    duration_seconds: int
    category: str


@dataclass
class ChromeDownloadRecord:
    download_id: int
    target_path: str
    filename: str
    ext: str
    size_bytes: int
    downloaded_at: str
    source_url: str | None


@dataclass
class ChromeSnapshot:
    visits: list[ChromeVisitRecord]
    downloads: list[ChromeDownloadRecord]
    max_visit_time: int
    max_download_time: int

    def match_url_for_title(self, raw_title: str, *, timestamp_iso: str | None = None) -> ChromeVisitRecord | None:
        cleaned = clean_page_title(raw_title)
        norm_target = normalize_text(cleaned)
        if not norm_target:
            return None

        best: ChromeVisitRecord | None = None
        best_score = 0.0
        for v in self.visits:
            v_norm = normalize_text(v.title)
            if not v_norm:
                continue
            score = 0.0
            if v_norm == norm_target:
                score = 1.0
            elif norm_target in v_norm or v_norm in norm_target:
                score = 0.85
            elif len(norm_target) >= 6 and v_norm[:10] == norm_target[:10]:
                score = 0.75
            if score > best_score:
                best_score = score
                best = v
                if score >= 1.0:
                    break
        return best


class ChromeHistoryReader:
    """Safely reads Chrome's local History & Downloads SQLite via a temporary read-only snapshot."""

    def __init__(self, history_paths: tuple[Path, ...], categories_path: Path | None = None):
        self.history_paths = history_paths
        self.categories = load_domain_categories(categories_path)

    def read_snapshot(
        self,
        *,
        after_visit_time: int = 0,
        after_download_time: int = 0,
        max_visits: int = 2000,
        max_downloads: int = 500,
    ) -> ChromeSnapshot:
        visits: list[ChromeVisitRecord] = []
        downloads: list[ChromeDownloadRecord] = []
        max_vt = after_visit_time
        max_dt = after_download_time

        for hist_path in self.history_paths:
            if not hist_path.is_file():
                continue
            with tempfile.TemporaryDirectory(prefix="memeverything_chrome_") as td:
                snap = Path(td) / "History"
                try:
                    shutil.copy2(hist_path, snap)
                except OSError:
                    continue
                # Copy WAL/SHM if present so snapshot sees recent uncommitted visits
                for suffix in ("-wal", "-shm"):
                    aux = Path(str(hist_path) + suffix)
                    if aux.is_file():
                        try:
                            shutil.copy2(aux, Path(str(snap) + suffix))
                        except OSError:
                            pass

                con = sqlite3.connect(f"file:{snap}?mode=ro", uri=True)
                con.row_factory = sqlite3.Row
                try:
                    v_rows = con.execute(
                        """
                        SELECT v.id AS visit_id, u.url, u.title, v.visit_time, v.visit_duration
                        FROM visits v
                        JOIN urls u ON u.id = v.url
                        WHERE v.visit_time > ?
                        ORDER BY v.visit_time DESC
                        LIMIT ?
                        """,
                        (after_visit_time, max_visits),
                    ).fetchall()
                    for r in v_rows:
                        vt = int(r["visit_time"] or 0)
                        if vt > max_vt:
                            max_vt = vt
                        iso = chrome_time_to_iso(vt)
                        if not iso:
                            continue
                        url = str(r["url"] or "")
                        if url.startswith(("chrome://", "chrome-extension://", "about:", "devtools://")):
                            continue
                        dom = extract_domain(url)
                        dur_us = int(r["visit_duration"] or 0)
                        dur_s = max(0, min(7200, int(round(dur_us / 1_000_000.0))))
                        visits.append(
                            ChromeVisitRecord(
                                visit_id=int(r["visit_id"]),
                                url=url,
                                domain=dom,
                                title=clean_page_title(str(r["title"] or "")),
                                visited_at=iso,
                                duration_seconds=dur_s,
                                category=classify_domain(dom, self.categories),
                            )
                        )

                    d_rows = con.execute(
                        """
                        SELECT id, target_path, total_bytes, start_time, tab_url, referrer
                        FROM downloads
                        WHERE start_time > ? AND target_path IS NOT NULL AND length(target_path) > 0
                        ORDER BY start_time DESC
                        LIMIT ?
                        """,
                        (after_download_time, max_downloads),
                    ).fetchall()
                    for r in d_rows:
                        dt_us = int(r["start_time"] or 0)
                        if dt_us > max_dt:
                            max_dt = dt_us
                        iso = chrome_time_to_iso(dt_us)
                        if not iso:
                            continue
                        tpath = str(r["target_path"])
                        p = Path(tpath)
                        src_url = str(r["tab_url"] or r["referrer"] or "").strip() or None
                        downloads.append(
                            ChromeDownloadRecord(
                                download_id=int(r["id"]),
                                target_path=tpath,
                                filename=p.name,
                                ext=p.suffix.lower().lstrip("."),
                                size_bytes=int(r["total_bytes"] or 0),
                                downloaded_at=iso,
                                source_url=src_url,
                            )
                        )
                finally:
                    con.close()

        return ChromeSnapshot(
            visits=visits,
            downloads=downloads,
            max_visit_time=max_vt,
            max_download_time=max_dt,
        )

    def sync_into(self, db: MemoryDB) -> tuple[ChromeSnapshot, int, int]:
        """Sync new Chrome History visits and Downloads into MemoryDB.

        Also keeps a recent lookup window (last 500 visits) in the returned snapshot
        for matching Screenpipe Chrome frames to exact URLs.
        """
        last_vt = int(db.get_sync_state("chrome_last_visit_time", "0") or "0")
        last_dt = int(db.get_sync_state("chrome_last_download_time", "0") or "0")

        delta = self.read_snapshot(after_visit_time=last_vt, after_download_time=last_dt)

        visits_added = 0
        for v in reversed(delta.visits):
            if not v.domain:
                continue
            db.upsert_reading(
                source="chrome",
                title=v.title or v.domain,
                author_or_domain=v.domain,
                url=v.url,
                content_excerpt="",
                seen_at=v.visited_at,
                dwell_delta_seconds=v.duration_seconds,
            )
            if v.duration_seconds > 0:
                db.record_activity(
                    source="chrome",
                    app_name="Google Chrome",
                    subject=v.domain,
                    timestamp=v.visited_at,
                    category=v.category,
                    url=v.url,
                    default_frame_seconds=v.duration_seconds,
                )
            visits_added += 1

        downloads_added = 0
        for dl in reversed(delta.downloads):
            db.upsert_local_file(
                source="chrome_download",
                abs_path=dl.target_path,
                filename=dl.filename,
                ext=dl.ext,
                size_bytes=dl.size_bytes,
                mtime=dl.downloaded_at,
                source_url=dl.source_url,
            )
            downloads_added += 1

        if delta.max_visit_time > last_vt:
            db.set_sync_state("chrome_last_visit_time", str(delta.max_visit_time))
        if delta.max_download_time > last_dt:
            db.set_sync_state("chrome_last_download_time", str(delta.max_download_time))

        # Return a fresh lookup window so Screenpipe frames can match recently visited URLs
        lookup = self.read_snapshot(after_visit_time=0, after_download_time=max(last_dt, delta.max_download_time), max_visits=500, max_downloads=0)
        return (lookup, visits_added, downloads_added)
