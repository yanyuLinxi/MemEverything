from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .storage.db import MemoryDB
from .time_utils import now_iso


def _slugify(title: str) -> str:
    clean = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", title.strip()).strip("-").lower()
    if not clean:
        clean = "memory"
    short = clean[:48]
    digest = hashlib.sha1(title.encode("utf-8")).hexdigest()[:6]
    return f"{short}-{digest}"


def save_markdown_memory(
    *,
    db: MemoryDB,
    memories_dir: Path,
    title: str,
    content: str,
    summary: str = "",
    tags: list[str] | None = None,
    evidence_refs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Obelisk-style durable Markdown memory layer: write .md file and register in SQLite."""
    memories_dir.mkdir(parents=True, exist_ok=True)
    slug = _slugify(title)
    md_path = memories_dir / f"{slug}.md"
    ts = now_iso()
    tag_list = [t.strip() for t in (tags or []) if t and t.strip()]
    refs = evidence_refs or []

    frontmatter = [
        "---",
        f"title: {json.dumps(title, ensure_ascii=False)}",
        f"updated_at: {ts}",
        f"tags: {json.dumps(tag_list, ensure_ascii=False)}",
        f"evidence_refs: {json.dumps(refs, ensure_ascii=False)}",
        "---",
        "",
        f"# {title}",
        "",
        content.strip(),
        "",
    ]
    md_path.write_text("\n".join(frontmatter), encoding="utf-8")

    effective_summary = summary.strip() or content.strip()[:300]
    mem_id = db.upsert_memory(
        title=title,
        file_path=str(md_path),
        summary=effective_summary,
        tags=tag_list,
        evidence_refs=refs,
    )
    db.commit()
    return {
        "id": mem_id,
        "title": title,
        "file_path": str(md_path),
        "summary": effective_summary,
        "tags": tag_list,
        "evidence_refs": refs,
        "updated_at": ts,
    }
