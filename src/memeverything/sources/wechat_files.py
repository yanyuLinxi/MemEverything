from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from ..storage.db import MemoryDB, char_ngram_jaccard, normalize_text
from ..time_utils import local_tz, parse_timestamp

SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(B|KB|K|MB|M|GB|G)\b", re.IGNORECASE)


def parse_size_hint_bytes(size_hint: str | None) -> int | None:
    if not size_hint:
        return None
    m = SIZE_RE.search(size_hint)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).upper()
    mult = {
        "B": 1,
        "K": 1024,
        "KB": 1024,
        "M": 1024**2,
        "MB": 1024**2,
        "G": 1024**3,
        "GB": 1024**3,
    }[unit]
    return int(val * mult)


class WeChatFileIndexer:
    """Read-only scanner for macOS WeChat plaintext msg/file/YYYY-MM directories."""

    def __init__(self, roots: tuple[Path, ...]):
        self.roots = roots

    def sync_into(self, db: MemoryDB) -> int:
        tz = local_tz()
        count = 0
        skip_dirs = {"node_modules", ".git", "__pycache__", ".venv", "venv", "dist", "build"}
        for root in self.roots:
            if not root.is_dir():
                continue
            root_depth = len(root.parts)
            for dirpath, dirnames, filenames in os.walk(root):
                cur = Path(dirpath)
                depth = len(cur.parts) - root_depth
                # WeChat stores received files directly in msg/file/YYYY-MM/<file> (depth 1).
                # Cap traversal at depth 1 so unzipped code archives do not bloat the index.
                dirnames[:] = [
                    d for d in dirnames
                    if depth < 1 and not d.startswith(".") and d not in skip_dirs
                ]
                for fname in filenames:
                    if fname.startswith("."):
                        continue
                    full = cur / fname
                    try:
                        st = full.stat()
                    except OSError:
                        continue
                    mtime_iso = datetime.fromtimestamp(st.st_mtime, tz=tz).isoformat(timespec="seconds")
                    ext = full.suffix.lower().lstrip(".")
                    db.upsert_local_file(
                        source="wechat_file",
                        abs_path=str(full),
                        filename=fname,
                        ext=ext,
                        size_bytes=int(st.st_size),
                        mtime=mtime_iso,
                    )
                    count += 1
        return count


def match_file_candidate(
    *,
    display_name: str,
    size_hint: str | None,
    observed_at: str,
    local_files: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, float]:
    """Multi-signal matcher for WeChat file cards (supports truncated filenames like '01-网谷...v5.md')."""
    if not display_name or not local_files:
        return (None, 0.0)

    raw = display_name.strip()
    ext_match = re.search(r"\.([A-Za-z0-9]{1,8})$", raw)
    target_ext = ext_match.group(1).lower() if ext_match else ""
    norm_target = normalize_text(raw)
    hint_bytes = parse_size_hint_bytes(size_hint)
    obs_dt = parse_timestamp(observed_at)

    # Detect ellipsis truncation ('...' or '…')
    is_truncated = ("..." in raw) or ("…" in raw)
    prefix_part, suffix_part = "", ""
    if is_truncated:
        parts = re.split(r"\.{2,}|…+", raw, maxsplit=1)
        prefix_part = normalize_text(parts[0])
        suffix_part = normalize_text(parts[1]) if len(parts) > 1 else ""

    best_file: dict[str, Any] | None = None
    best_score = 0.0

    for lf in local_files:
        lf_name = str(lf["filename"])
        lf_norm = str(lf["normalized_name"])
        lf_ext = str(lf["ext"]).lower()

        if target_ext and lf_ext and target_ext != lf_ext:
            continue

        score = 0.0
        if lf_name.lower() == raw.lower() or lf_norm == norm_target:
            score = 0.90
        elif is_truncated and prefix_part and lf_norm.startswith(prefix_part[: min(len(prefix_part), 8)]):
            score = 0.72
            if suffix_part and lf_norm.endswith(suffix_part):
                score += 0.16
        else:
            sim = char_ngram_jaccard(raw, lf_name, n=2)
            if sim >= 0.45:
                score = sim * 0.80
            elif norm_target and (norm_target in lf_norm or lf_norm in norm_target):
                score = 0.65

        if score <= 0.0:
            continue

        # Size hint bonus / penalty
        if hint_bytes is not None and lf.get("size_bytes"):
            actual = int(lf["size_bytes"])
            if actual > 0:
                ratio_diff = abs(actual - hint_bytes) / max(actual, hint_bytes)
                if ratio_diff <= 0.15:
                    score += 0.10
                elif ratio_diff > 0.50:
                    score -= 0.15

        # Time proximity bonus
        if obs_dt and lf.get("mtime"):
            fdt = parse_timestamp(str(lf["mtime"]))
            if fdt:
                days = abs((obs_dt - fdt).total_seconds()) / 86400.0
                if days <= 1.0:
                    score += 0.06
                elif days <= 7.0:
                    score += 0.03

        score = min(1.0, max(0.0, score))
        if score > best_score:
            best_score = score
            best_file = lf

    if best_file is None or best_score < 0.55:
        return (None, 0.0)
    return (best_file, round(best_score, 3))
