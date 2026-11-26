from __future__ import annotations

import difflib
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from pypinyin import Style, lazy_pinyin

from ..time_utils import now_iso, parse_timestamp, resolve_time_bound


def to_pinyin_key(text: str) -> str:
    norm = normalize_text(text)
    if not norm:
        return ""
    return "".join(lazy_pinyin(norm, style=Style.NORMAL)).lower()


def person_matches(query: str, chat_name: str, aliases_json: str = "[]") -> float:
    """Return match score in [0, 1] supporting exact substring, homophone pinyin, and fuzzy name fallback."""
    q_raw = (query or "").strip()
    if not q_raw:
        return 1.0
    haystack = f"{chat_name} {aliases_json}"
    if q_raw.lower() in haystack.lower():
        return 1.0

    q_norm = normalize_text(q_raw)
    c_norm = normalize_text(chat_name)
    if not q_norm or not c_norm:
        return 0.0
    if q_norm in c_norm:
        return 0.98

    # Homophone / pinyin substring match (e.g. '龚宇航' -> 'gongyuhang' matches '公宇航京东风控')
    q_py = to_pinyin_key(q_norm)
    c_py = to_pinyin_key(c_norm)
    if q_py and len(q_py) >= 4 and q_py in c_py:
        return 0.92

    # Given-name suffix match for 3+ char Chinese names (e.g. '龚宇航' -> '宇航' inside '公宇航京东风控')
    if len(q_norm) >= 3 and q_norm[1:] in c_norm:
        return 0.85

    # Prefix / fuzzy similarity against name tokens
    tokens = [normalize_text(tok) for tok in re.split(r"[\s\-_/（）()]+", chat_name) if tok.strip()]
    best_sim = 0.0
    for tok in [c_norm, *tokens]:
        if not tok:
            continue
        sim = difflib.SequenceMatcher(None, q_norm, tok[: max(len(q_norm), len(tok))]).ratio()
        if sim > best_sim:
            best_sim = sim
        # Pinyin similarity on first token (handles surname + slight typo)
        t_py = to_pinyin_key(tok)
        if q_py and t_py:
            py_sim = difflib.SequenceMatcher(None, q_py, t_py[: len(q_py) + 2]).ratio()
            if py_sim > best_sim:
                best_sim = py_sim * 0.9

    return best_sim if best_sim >= 0.72 else 0.0


def normalize_text(text: str) -> str:
    s = re.sub(r"\s+", "", text or "")
    s = re.sub(r"[，。！？、：；,.!?:;\"'“”‘’（）()\[\]【】·…~～\-_①-⑳]", "", s)
    return s.lower()


def text_similarity(a: str, b: str) -> float:
    na, nb = normalize_text(a), normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    seq_ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    return max(seq_ratio, char_ngram_jaccard(a, b, n=2))


def char_ngram_jaccard(a: str, b: str, n: int = 2) -> float:
    na, nb = normalize_text(a), normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if len(na) < n or len(nb) < n:
        return 1.0 if na in nb or nb in na else 0.0
    sa = {na[i : i + n] for i in range(len(na) - n + 1)}
    sb = {nb[i : i + n] for i in range(len(nb) - n + 1)}
    union = len(sa | sb)
    return len(sa & sb) / union if union else 0.0


def content_hash(sender_role: str, content: str) -> str:
    norm = normalize_text(content)
    return hashlib.sha1(f"{sender_role}:{norm}".encode("utf-8")).hexdigest()[:16]


class MemoryDB:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        schema_path = Path(__file__).with_name("schema.sql")
        self.conn.executescript(schema_path.read_text(encoding="utf-8"))
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "MemoryDB":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ---- sync state ----
    def get_sync_state(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_sync_state(self, key: str, value: str) -> None:
        ts = now_iso()
        self.conn.execute(
            """
            INSERT INTO sync_state(key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, value, ts),
        )

    # ---- sessions ----
    def upsert_session(
        self,
        *,
        source: str,
        chat_name: str,
        chat_type: str = "unknown",
        opened_at: str | None = None,
        sidebar_preview: str | None = None,
        sidebar_time: str | None = None,
        sidebar_seen_at: str | None = None,
    ) -> int:
        clean_name = re.sub(r"\s+", " ", chat_name).strip()
        norm_name = normalize_text(clean_name)
        ts = now_iso()
        row = self.conn.execute(
            "SELECT * FROM sessions WHERE source = ? AND chat_name = ?",
            (source, clean_name),
        ).fetchone()
        if row is None and norm_name:
            candidates = self.conn.execute(
                "SELECT * FROM sessions WHERE source = ?",
                (source,),
            ).fetchall()
            for cand in candidates:
                if normalize_text(cand["chat_name"]) == norm_name:
                    row = cand
                    break
        if row is None:
            has_unopened = 1 if (sidebar_seen_at and not opened_at) else 0
            cur = self.conn.execute(
                """
                INSERT INTO sessions(
                    source, chat_name, chat_type, last_opened_at,
                    last_sidebar_preview, last_sidebar_time, last_sidebar_seen_at,
                    has_unopened_update, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source,
                    clean_name,
                    chat_type,
                    opened_at,
                    sidebar_preview,
                    sidebar_time,
                    sidebar_seen_at,
                    has_unopened,
                    ts,
                    ts,
                ),
            )
            return int(cur.lastrowid)

        sid = int(row["id"])
        new_type = chat_type if (row["chat_type"] == "unknown" and chat_type != "unknown") else row["chat_type"]
        last_opened = row["last_opened_at"]
        has_unopened = int(row["has_unopened_update"])

        if opened_at and (not last_opened or opened_at >= last_opened):
            last_opened = opened_at
            has_unopened = 0

        new_preview = row["last_sidebar_preview"]
        new_stime = row["last_sidebar_time"]
        new_sseen = row["last_sidebar_seen_at"]
        if sidebar_seen_at:
            changed = (
                (sidebar_preview and sidebar_preview != row["last_sidebar_preview"])
                or (sidebar_time and sidebar_time != row["last_sidebar_time"])
            )
            if sidebar_preview:
                new_preview = sidebar_preview
            if sidebar_time:
                new_stime = sidebar_time
            if not new_sseen or sidebar_seen_at >= new_sseen:
                new_sseen = sidebar_seen_at
            if changed and (not last_opened or sidebar_seen_at > last_opened):
                has_unopened = 1

        self.conn.execute(
            """
            UPDATE sessions
            SET chat_type = ?, last_opened_at = ?, last_sidebar_preview = ?,
                last_sidebar_time = ?, last_sidebar_seen_at = ?,
                has_unopened_update = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_type, last_opened, new_preview, new_stime, new_sseen, has_unopened, ts, sid),
        )
        return sid

    # ---- messages ----
    def upsert_message(
        self,
        *,
        source: str,
        session_id: int,
        sender_role: str,
        sender_name: str | None,
        content: str,
        msg_type: str,
        observed_at: str,
        chat_time_hint: str | None = None,
        source_frame_id: int | None = None,
    ) -> tuple[int, bool]:
        """Insert or fuzzy-deduplicate a message within recent session messages.

        Returns (message_id, is_new).
        """
        clean = content.strip()
        norm = normalize_text(clean)
        if not norm:
            return (-1, False)
        dhash = content_hash(sender_role, clean)

        # 1. Exact normalized match in recent 80 messages of this session
        recent = self.conn.execute(
            """
            SELECT id, sender_role, sender_name, content, normalized_content, seen_count, observed_at
            FROM messages
            WHERE session_id = ?
            ORDER BY id DESC
            LIMIT 80
            """,
            (session_id,),
        ).fetchall()

        matched_row = None
        for r in recent:
            if r["sender_role"] != sender_role:
                continue
            if r["normalized_content"] == norm:
                matched_row = r
                break
            sim = text_similarity(clean, r["content"])
            if sim >= 0.85:
                matched_row = r
                break

        if matched_row is not None:
            mid = int(matched_row["id"])
            seen_count = int(matched_row["seen_count"]) + 1
            # Prefer slightly cleaner / fuller content if OCR dropped trailing chars or had symbol noise
            best_content = matched_row["content"]
            if len(clean) > len(best_content) and seen_count <= 3:
                best_content = clean
            best_sender_name = matched_row["sender_name"] or sender_name
            self.conn.execute(
                """
                UPDATE messages
                SET content = ?, normalized_content = ?, sender_name = ?, seen_count = ?,
                    chat_time_hint = COALESCE(chat_time_hint, ?)
                WHERE id = ?
                """,
                (best_content, normalize_text(best_content), best_sender_name, seen_count, chat_time_hint, mid),
            )
            return (mid, False)

        cur = self.conn.execute(
            """
            INSERT INTO messages(
                source, session_id, sender_role, sender_name, content, normalized_content,
                msg_type, observed_at, chat_time_hint, source_frame_id, dedup_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source,
                session_id,
                sender_role,
                sender_name,
                clean,
                norm,
                msg_type,
                observed_at,
                chat_time_hint,
                source_frame_id,
                dhash,
            ),
        )
        mid = int(cur.lastrowid)

        # Update session latest message state (ignoring system dividers)
        if sender_role in ("me", "other"):
            self.conn.execute(
                """
                UPDATE sessions
                SET last_message_at = CASE
                        WHEN last_message_at IS NULL OR ? >= last_message_at THEN ?
                        ELSE last_message_at
                    END,
                    last_sender_role = CASE
                        WHEN last_message_at IS NULL OR ? >= last_message_at THEN ?
                        ELSE last_sender_role
                    END,
                    has_unopened_update = 0,
                    updated_at = ?
                WHERE id = ?
                """,
                (observed_at, observed_at, observed_at, sender_role, now_iso(), session_id),
            )
        return (mid, True)

    # ---- local files & artifacts ----
    def upsert_local_file(
        self,
        *,
        source: str,
        abs_path: str,
        filename: str,
        ext: str,
        size_bytes: int,
        mtime: str,
        source_url: str | None = None,
    ) -> int:
        ts = now_iso()
        norm = normalize_text(filename)
        cur = self.conn.execute(
            """
            INSERT INTO local_files(source, abs_path, filename, normalized_name, ext, size_bytes, mtime, source_url, indexed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(abs_path) DO UPDATE SET
                filename = excluded.filename,
                normalized_name = excluded.normalized_name,
                ext = excluded.ext,
                size_bytes = excluded.size_bytes,
                mtime = excluded.mtime,
                source_url = COALESCE(excluded.source_url, local_files.source_url),
                indexed_at = excluded.indexed_at
            """,
            (source, abs_path, filename, norm, ext.lower(), size_bytes, mtime, source_url, ts),
        )
        return int(cur.lastrowid)

    def get_all_local_files(self, source: str | None = None) -> list[dict[str, Any]]:
        if source:
            rows = self.conn.execute("SELECT * FROM local_files WHERE source = ? ORDER BY mtime DESC", (source,)).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM local_files ORDER BY mtime DESC").fetchall()
        return [dict(r) for r in rows]

    def upsert_artifact(
        self,
        *,
        source: str,
        session_id: int | None,
        message_id: int | None,
        display_name: str,
        size_hint: str | None,
        local_path: str | None,
        source_url: str | None,
        ext: str,
        size_bytes: int | None,
        file_mtime: str | None,
        status: str,
        match_confidence: float,
        observed_at: str,
    ) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO artifacts(
                source, session_id, message_id, display_name, size_hint,
                local_path, source_url, ext, size_bytes, file_mtime,
                status, match_confidence, observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(message_id, display_name) DO UPDATE SET
                local_path = COALESCE(excluded.local_path, artifacts.local_path),
                size_bytes = COALESCE(excluded.size_bytes, artifacts.size_bytes),
                file_mtime = COALESCE(excluded.file_mtime, artifacts.file_mtime),
                status = excluded.status,
                match_confidence = MAX(artifacts.match_confidence, excluded.match_confidence)
            """,
            (
                source,
                session_id,
                message_id,
                display_name,
                size_hint,
                local_path,
                source_url,
                ext.lower(),
                size_bytes,
                file_mtime,
                status,
                match_confidence,
                observed_at,
            ),
        )
        return int(cur.lastrowid)

    # ---- readings & activities ----
    def upsert_reading(
        self,
        *,
        source: str,
        title: str,
        author_or_domain: str | None,
        url: str | None,
        content_excerpt: str,
        seen_at: str,
        dwell_delta_seconds: int = 0,
        source_frame_id: int | None = None,
    ) -> int:
        clean_title = re.sub(r"\s+", " ", title).strip()
        dkey = hashlib.sha1(f"{source}:{url or clean_title}".encode("utf-8")).hexdigest()[:20]
        row = self.conn.execute("SELECT * FROM readings WHERE dedup_key = ?", (dkey,)).fetchone()
        if row is None:
            cur = self.conn.execute(
                """
                INSERT INTO readings(
                    source, title, author_or_domain, url, content_excerpt,
                    dwell_seconds, first_seen_at, last_seen_at, source_frame_id, dedup_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source,
                    clean_title,
                    author_or_domain,
                    url,
                    content_excerpt[:4000],
                    max(0, dwell_delta_seconds),
                    seen_at,
                    seen_at,
                    source_frame_id,
                    dkey,
                ),
            )
            return int(cur.lastrowid)

        rid = int(row["id"])
        best_excerpt = row["content_excerpt"]
        if len(content_excerpt) > len(best_excerpt):
            best_excerpt = content_excerpt[:4000]
        self.conn.execute(
            """
            UPDATE readings
            SET author_or_domain = COALESCE(author_or_domain, ?),
                url = COALESCE(url, ?),
                content_excerpt = ?,
                dwell_seconds = dwell_seconds + ?,
                last_seen_at = CASE WHEN ? > last_seen_at THEN ? ELSE last_seen_at END,
                source_frame_id = COALESCE(?, source_frame_id)
            WHERE id = ?
            """,
            (author_or_domain, url, best_excerpt, max(0, dwell_delta_seconds), seen_at, seen_at, source_frame_id, rid),
        )
        return rid

    def record_activity(
        self,
        *,
        source: str,
        app_name: str,
        subject: str,
        timestamp: str,
        category: str = "communication",
        url: str | None = None,
        frame_id: int | None = None,
        merge_gap_seconds: int = 90,
        default_frame_seconds: int = 5,
    ) -> int:
        """Merge consecutive foreground frames on the same (source, subject) into dwell intervals."""
        clean_subj = re.sub(r"\s+", " ", subject).strip() or app_name
        latest = self.conn.execute(
            "SELECT * FROM activities ORDER BY id DESC LIMIT 1"
        ).fetchone()
        cur_dt = parse_timestamp(timestamp)
        if latest and latest["source"] == source and latest["subject"] == clean_subj:
            prev_dt = parse_timestamp(latest["end_at"])
            if cur_dt and prev_dt:
                gap = (cur_dt - prev_dt).total_seconds()
                if 0 <= gap <= merge_gap_seconds:
                    added = max(1, int(round(gap))) if gap > 0 else 1
                    self.conn.execute(
                        """
                        UPDATE activities
                        SET end_at = ?, duration_seconds = duration_seconds + ?,
                            frame_count = frame_count + 1, last_frame_id = COALESCE(?, last_frame_id)
                        WHERE id = ?
                        """,
                        (timestamp, added, frame_id, latest["id"]),
                    )
                    return int(latest["id"])

        cur = self.conn.execute(
            """
            INSERT INTO activities(source, app_name, subject, category, url, start_at, end_at, duration_seconds, frame_count, last_frame_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (source, app_name, clean_subj, category, url, timestamp, timestamp, default_frame_seconds, frame_id),
        )
        return int(cur.lastrowid)

    # ---- durable memories (Obelisk-style Memory Layer) ----
    def upsert_memory(
        self,
        *,
        title: str,
        file_path: str,
        summary: str,
        tags: list[str] | None = None,
        evidence_refs: list[dict[str, Any]] | None = None,
    ) -> int:
        ts = now_iso()
        tags_json = json.dumps(tags or [], ensure_ascii=False)
        refs_json = json.dumps(evidence_refs or [], ensure_ascii=False)
        self.conn.execute(
            """
            INSERT INTO memories(title, file_path, summary, tags_json, evidence_refs_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(file_path) DO UPDATE SET
                title = excluded.title,
                summary = excluded.summary,
                tags_json = excluded.tags_json,
                evidence_refs_json = excluded.evidence_refs_json,
                updated_at = excluded.updated_at
            """,
            (title, file_path, summary, tags_json, refs_json, ts, ts),
        )
        row = self.conn.execute("SELECT id FROM memories WHERE file_path = ?", (file_path,)).fetchone()
        return int(row["id"]) if row else 0

    def list_memories(
        self,
        *,
        tag: str | None = None,
        query: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM memories ORDER BY updated_at DESC LIMIT 200").fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            tags = json.loads(r["tags_json"] or "[]")
            if tag and not any(tag.lower() == str(t).lower() or tag.lower() in str(t).lower() for t in tags):
                continue
            if query:
                blob = f"{r['title']} {r['summary']} {' '.join(str(t) for t in tags)}"
                if query.lower() not in blob.lower() and person_matches(query, blob) <= 0.0:
                    continue
            d = dict(r)
            d["tags"] = tags
            d["evidence_refs"] = json.loads(r["evidence_refs_json"] or "[]")
            out.append(d)
            if len(out) >= limit:
                break
        return out

    def delete_memory(self, memory_id: int) -> bool:
        row = self.conn.execute("SELECT file_path FROM memories WHERE id = ?", (memory_id,)).fetchone()
        if not row:
            return False
        self.conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        self.conn.commit()
        try:
            p = Path(row["file_path"])
            if p.is_file():
                p.unlink()
        except OSError:
            pass
        return True

    def commit(self) -> None:
        self.conn.commit()

    def _find_matching_session_rows(
        self,
        *,
        person: str,
        source: str | None = None,
        limit: int = 5,
    ) -> list[sqlite3.Row]:
        w = ["1=1"]
        p: list[Any] = []
        if source:
            w.append("source = ?")
            p.append(source)
        all_rows = self.conn.execute(
            f"SELECT * FROM sessions WHERE {' AND '.join(w)} ORDER BY COALESCE(last_message_at, last_opened_at, last_sidebar_seen_at) DESC",
            p,
        ).fetchall()
        scored: list[tuple[float, sqlite3.Row]] = []
        for r in all_rows:
            score = person_matches(person, str(r["chat_name"]), str(r["aliases_json"] or "[]"))
            if score > 0.0:
                scored.append((score, r))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [r for _, r in scored[:limit]]

    # =========================================================================
    # Query Surface (backing CLI & MCP primitives)
    # =========================================================================
    def list_chats(
        self,
        *,
        source: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        query: str | None = None,
        only_unreplied: bool = False,
        only_unopened: bool = False,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        st = resolve_time_bound(start_time, is_end=False)
        et = resolve_time_bound(end_time, is_end=True)

        where = ["1=1"]
        params: list[Any] = []
        if source:
            where.append("s.source = ?")
            params.append(source)
        if only_unreplied:
            where.append("s.last_sender_role = 'other'")
        if only_unopened:
            where.append("s.has_unopened_update = 1")
        if st:
            where.append("COALESCE(s.last_message_at, s.last_opened_at, s.last_sidebar_seen_at) >= ?")
            params.append(st)
        if et:
            where.append("COALESCE(s.last_message_at, s.last_opened_at, s.last_sidebar_seen_at) <= ?")
            params.append(et)

        sql = f"""
            SELECT s.*,
                   (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id
                      AND (? IS NULL OR m.observed_at >= ?)
                      AND (? IS NULL OR m.observed_at <= ?)) AS message_count,
                   (SELECT COUNT(*) FROM artifacts a WHERE a.session_id = s.id
                      AND (? IS NULL OR a.observed_at >= ?)
                      AND (? IS NULL OR a.observed_at <= ?)) AS artifact_count
            FROM sessions s
            WHERE {' AND '.join(where)}
            ORDER BY COALESCE(s.last_message_at, s.last_opened_at, s.last_sidebar_seen_at) DESC
            LIMIT ?
        """
        fetch_limit = 500 if query else limit
        full_params = [st, st, et, et, st, st, et, et, *params, fetch_limit]
        rows = self.conn.execute(sql, full_params).fetchall()
        result = []
        for r in rows:
            if query:
                score = person_matches(query, str(r["chat_name"]), str(r["aliases_json"] or "[]"))
                if score <= 0.0:
                    continue
            d = dict(r)
            d["has_unopened_update"] = bool(d["has_unopened_update"])
            result.append(d)
            if len(result) >= limit:
                break
        return result

    def get_chat_history(
        self,
        *,
        person: str,
        source: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        sender_role: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        st = resolve_time_bound(start_time, is_end=False)
        et = resolve_time_bound(end_time, is_end=True)

        sessions = self._find_matching_session_rows(person=person, source=source, limit=5)
        if not sessions:
            return {"matched_sessions": [], "messages": []}

        session_ids = [int(s["id"]) for s in sessions]
        placeholders = ",".join("?" for _ in session_ids)
        m_where = [f"m.session_id IN ({placeholders})"]
        m_params: list[Any] = [*session_ids]
        if st:
            m_where.append("m.observed_at >= ?")
            m_params.append(st)
        if et:
            m_where.append("m.observed_at <= ?")
            m_params.append(et)
        if sender_role:
            m_where.append("m.sender_role = ?")
            m_params.append(sender_role)

        rows = self.conn.execute(
            f"""
            SELECT m.*, s.chat_name
            FROM messages m
            JOIN sessions s ON s.id = m.session_id
            WHERE {' AND '.join(m_where)}
            ORDER BY m.observed_at ASC, m.id ASC
            LIMIT ?
            """,
            [*m_params, limit],
        ).fetchall()

        msg_ids = [int(r["id"]) for r in rows]
        attachments_by_msg: dict[int, list[dict[str, Any]]] = {}
        if msg_ids:
            ph = ",".join("?" for _ in msg_ids)
            for a in self.conn.execute(f"SELECT * FROM artifacts WHERE message_id IN ({ph})", msg_ids).fetchall():
                attachments_by_msg.setdefault(int(a["message_id"]), []).append(dict(a))

        messages = []
        for r in rows:
            d = dict(r)
            d["attachments"] = attachments_by_msg.get(int(r["id"]), [])
            messages.append(d)

        return {
            "matched_sessions": [dict(s) for s in sessions],
            "messages": messages,
        }

    def search_memory(
        self,
        *,
        query: str,
        source: str | None = None,
        person: str | None = None,
        kind: str = "all",
        start_time: str | None = None,
        end_time: str | None = None,
        limit: int = 30,
    ) -> dict[str, Any]:
        st = resolve_time_bound(start_time, is_end=False)
        et = resolve_time_bound(end_time, is_end=True)
        like = f"%{query}%"
        norm_like = f"%{normalize_text(query)}%"
        out: dict[str, Any] = {"query": query, "messages": [], "readings": [], "artifacts": [], "memories": []}

        if kind in ("all", "message"):
            w = ["(m.content LIKE ? OR m.normalized_content LIKE ? OR s.chat_name LIKE ?)"]
            p: list[Any] = [like, norm_like, like]
            if source:
                w.append("m.source = ?")
                p.append(source)
            if person:
                matched_sids = [int(r["id"]) for r in self._find_matching_session_rows(person=person, source=source, limit=10)]
                if not matched_sids:
                    out["messages"] = []
                    w = None
                else:
                    ph = ",".join("?" for _ in matched_sids)
                    w.append(f"m.session_id IN ({ph})")
                    p.extend(matched_sids)
            if w is not None:
                if st:
                    w.append("m.observed_at >= ?")
                    p.append(st)
                if et:
                    w.append("m.observed_at <= ?")
                    p.append(et)
                rows = self.conn.execute(
                    f"""
                    SELECT m.*, s.chat_name
                    FROM messages m JOIN sessions s ON s.id = m.session_id
                    WHERE {' AND '.join(w)}
                    ORDER BY m.observed_at DESC, m.id DESC
                    LIMIT ?
                    """,
                    [*p, limit],
                ).fetchall()
                out["messages"] = [dict(r) for r in rows]

                # Homophone / pinyin fallback when exact substring returns 0 hits
                if not out["messages"]:
                    q_py = to_pinyin_key(query)
                    if q_py and len(q_py) >= 4:
                        fw = ["1=1"]
                        fp: list[Any] = []
                        if source:
                            fw.append("m.source = ?")
                            fp.append(source)
                        if st:
                            fw.append("m.observed_at >= ?")
                            fp.append(st)
                        if et:
                            fw.append("m.observed_at <= ?")
                            fp.append(et)
                        cand_rows = self.conn.execute(
                            f"""
                            SELECT m.*, s.chat_name
                            FROM messages m JOIN sessions s ON s.id = m.session_id
                            WHERE {' AND '.join(fw)}
                            ORDER BY m.observed_at DESC, m.id DESC
                            LIMIT 400
                            """,
                            fp,
                        ).fetchall()
                        fuzzy_hits = []
                        for r in cand_rows:
                            if q_py in to_pinyin_key(f"{r['chat_name']} {r['content']}"):
                                fuzzy_hits.append(dict(r))
                                if len(fuzzy_hits) >= limit:
                                    break
                        out["messages"] = fuzzy_hits

        if kind in ("all", "reading"):
            w = ["(title LIKE ? OR content_excerpt LIKE ? OR COALESCE(author_or_domain, '') LIKE ? OR COALESCE(url, '') LIKE ?)"]
            p = [like, like, like, like]
            if source:
                w.append("source LIKE ?")
                p.append(f"{source}%")
            if st:
                w.append("last_seen_at >= ?")
                p.append(st)
            if et:
                w.append("last_seen_at <= ?")
                p.append(et)
            rows = self.conn.execute(
                f"SELECT * FROM readings WHERE {' AND '.join(w)} ORDER BY last_seen_at DESC LIMIT ?",
                [*p, limit],
            ).fetchall()
            out["readings"] = [dict(r) for r in rows]

        if kind in ("all", "artifact"):
            out["artifacts"] = self.find_files(
                query=query,
                source=source,
                person=person,
                start_time=start_time,
                end_time=end_time,
                include_unlinked=True,
                limit=limit,
            )

        if kind in ("all", "memory"):
            out["memories"] = self.list_memories(query=query, limit=limit)

        return out

    def find_files(
        self,
        *,
        query: str | None = None,
        source: str | None = None,
        person: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        ext: str | None = None,
        include_unlinked: bool = True,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        st = resolve_time_bound(start_time, is_end=False)
        et = resolve_time_bound(end_time, is_end=True)

        results: list[dict[str, Any]] = []
        seen_paths: set[str] = set()

        # 1. Linked chat artifacts
        w = ["1=1"]
        p: list[Any] = []
        if source:
            w.append("a.source = ?")
            p.append(source)
        if person:
            matched_sids = [int(r["id"]) for r in self._find_matching_session_rows(person=person, source=source, limit=10)]
            if not matched_sids:
                return []
            ph = ",".join("?" for _ in matched_sids)
            w.append(f"a.session_id IN ({ph})")
            p.extend(matched_sids)
        if query:
            w.append("(a.display_name LIKE ? OR COALESCE(a.local_path, '') LIKE ? OR COALESCE(m.content, '') LIKE ?)")
            like = f"%{query}%"
            p.extend([like, like, like])
        if ext:
            clean_ext = ext.lower().lstrip(".")
            w.append("a.ext = ?")
            p.append(clean_ext)
        if st:
            w.append("COALESCE(a.file_mtime, a.observed_at) >= ?")
            p.append(st)
        if et:
            w.append("COALESCE(a.file_mtime, a.observed_at) <= ?")
            p.append(et)

        rows = self.conn.execute(
            f"""
            SELECT a.*, s.chat_name, m.sender_role, m.sender_name, m.content AS message_content
            FROM artifacts a
            LEFT JOIN sessions s ON s.id = a.session_id
            LEFT JOIN messages m ON m.id = a.message_id
            WHERE {' AND '.join(w)}
            ORDER BY COALESCE(a.file_mtime, a.observed_at) DESC
            LIMIT ?
            """,
            [*p, limit],
        ).fetchall()
        for r in rows:
            d = dict(r)
            d["origin"] = "chat_linked"
            if d.get("local_path"):
                seen_paths.add(d["local_path"])
            results.append(d)

        # 2. Unlinked plaintext local files (e.g. WeChat msg/file/ files not yet seen on screen)
        if include_unlinked and not person and len(results) < limit:
            lw = ["1=1"]
            lp: list[Any] = []
            if source == "wechat":
                lw.append("source = 'wechat_file'")
            elif source == "chrome":
                lw.append("source = 'chrome_download'")
            if query:
                lw.append("(filename LIKE ? OR normalized_name LIKE ?)")
                lp.extend([f"%{query}%", f"%{normalize_text(query)}%"])
            if ext:
                lw.append("ext = ?")
                lp.append(ext.lower().lstrip("."))
            if st:
                lw.append("mtime >= ?")
                lp.append(st)
            if et:
                lw.append("mtime <= ?")
                lp.append(et)

            lrows = self.conn.execute(
                f"SELECT * FROM local_files WHERE {' AND '.join(lw)} ORDER BY mtime DESC LIMIT ?",
                [*lp, limit],
            ).fetchall()
            for r in lrows:
                if r["abs_path"] in seen_paths:
                    continue
                results.append(
                    {
                        "origin": "local_index",
                        "source": "wechat" if r["source"] == "wechat_file" else r["source"],
                        "display_name": r["filename"],
                        "local_path": r["abs_path"],
                        "ext": r["ext"],
                        "size_bytes": r["size_bytes"],
                        "file_mtime": r["mtime"],
                        "source_url": r["source_url"],
                        "status": "indexed_on_disk",
                        "chat_name": None,
                    }
                )
                if len(results) >= limit:
                    break

        return results[:limit]

    def get_period_bundle(
        self,
        *,
        start_time: str | None = None,
        end_time: str | None = None,
        sources: list[str] | None = None,
        since_message_id: int | None = None,
        include_unopened_alerts: bool = True,
    ) -> dict[str, Any]:
        st = resolve_time_bound(start_time, is_end=False)
        et = resolve_time_bound(end_time, is_end=True)

        w = ["1=1"]
        p: list[Any] = []
        if sources:
            ph = ",".join("?" for _ in sources)
            w.append(f"m.source IN ({ph})")
            p.extend(sources)
        if st:
            w.append("m.observed_at >= ?")
            p.append(st)
        if et:
            w.append("m.observed_at <= ?")
            p.append(et)
        if since_message_id is not None:
            w.append("m.id > ?")
            p.append(since_message_id)

        rows = self.conn.execute(
            f"""
            SELECT m.*, s.chat_name, s.chat_type, s.last_sender_role
            FROM messages m
            JOIN sessions s ON s.id = m.session_id
            WHERE {' AND '.join(w)}
            ORDER BY m.observed_at ASC, m.id ASC
            """,
            p,
        ).fetchall()

        msg_ids = [int(r["id"]) for r in rows]
        attachments_by_msg: dict[int, list[dict[str, Any]]] = {}
        if msg_ids:
            ph = ",".join("?" for _ in msg_ids)
            for a in self.conn.execute(f"SELECT * FROM artifacts WHERE message_id IN ({ph})", msg_ids).fetchall():
                attachments_by_msg.setdefault(int(a["message_id"]), []).append(dict(a))

        grouped: dict[int, dict[str, Any]] = {}
        max_msg_id = since_message_id or 0
        for r in rows:
            mid = int(r["id"])
            if mid > max_msg_id:
                max_msg_id = mid
            sid = int(r["session_id"])
            bucket = grouped.setdefault(
                sid,
                {
                    "session_id": sid,
                    "source": r["source"],
                    "chat_name": r["chat_name"],
                    "chat_type": r["chat_type"],
                    "last_sender_role": r["last_sender_role"],
                    "messages": [],
                },
            )
            bucket["messages"].append(
                {
                    "id": mid,
                    "sender_role": r["sender_role"],
                    "sender_name": r["sender_name"],
                    "content": r["content"],
                    "msg_type": r["msg_type"],
                    "observed_at": r["observed_at"],
                    "chat_time_hint": r["chat_time_hint"],
                    "attachments": attachments_by_msg.get(mid, []),
                }
            )

        unreplied = self.list_chats(
            start_time=start_time,
            end_time=end_time,
            only_unreplied=True,
            limit=50,
        )
        if sources:
            unreplied = [c for c in unreplied if c["source"] in sources]

        unopened: list[dict[str, Any]] = []
        if include_unopened_alerts:
            unopened = self.list_chats(
                start_time=start_time,
                end_time=end_time,
                only_unopened=True,
                limit=50,
            )
            if sources:
                unopened = [c for c in unopened if c["source"] in sources]

        files = self.find_files(start_time=start_time, end_time=end_time, include_unlinked=True, limit=50)
        if sources:
            files = [f for f in files if f["source"] in sources]

        readings = self.list_readings(start_time=start_time, end_time=end_time, limit=30)

        return {
            "window": {"start_time": st, "end_time": et, "since_message_id": since_message_id},
            "next_message_id": max_msg_id,
            "total_messages": len(rows),
            "conversations": list(grouped.values()),
            "unreplied_chats": [
                {
                    "source": c["source"],
                    "chat_name": c["chat_name"],
                    "last_message_at": c["last_message_at"],
                    "last_sender_role": c["last_sender_role"],
                }
                for c in unreplied
            ],
            "unopened_alerts": [
                {
                    "source": c["source"],
                    "chat_name": c["chat_name"],
                    "last_sidebar_time": c["last_sidebar_time"],
                    "last_sidebar_preview": c["last_sidebar_preview"],
                    "last_sidebar_seen_at": c["last_sidebar_seen_at"],
                }
                for c in unopened
            ],
            "files": files,
            "readings": readings,
        }

    def list_readings(
        self,
        *,
        source: str | None = None,
        start_time: str | None = None,
        end_time: str | None = None,
        query: str | None = None,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        st = resolve_time_bound(start_time, is_end=False)
        et = resolve_time_bound(end_time, is_end=True)
        w = ["1=1"]
        p: list[Any] = []
        if source:
            w.append("source LIKE ?")
            p.append(f"{source}%")
        if query:
            w.append("(title LIKE ? OR content_excerpt LIKE ?)")
            p.extend([f"%{query}%", f"%{query}%"])
        if st:
            w.append("last_seen_at >= ?")
            p.append(st)
        if et:
            w.append("last_seen_at <= ?")
            p.append(et)
        rows = self.conn.execute(
            f"SELECT * FROM readings WHERE {' AND '.join(w)} ORDER BY last_seen_at DESC LIMIT ?",
            [*p, limit],
        ).fetchall()
        return [dict(r) for r in rows]

    def get_time_stats(
        self,
        *,
        start_time: str | None = None,
        end_time: str | None = None,
        source: str | None = None,
        group_by: str = "subject",
    ) -> dict[str, Any]:
        st = resolve_time_bound(start_time, is_end=False)
        et = resolve_time_bound(end_time, is_end=True)
        w = ["1=1"]
        p: list[Any] = []
        if source:
            w.append("source = ?")
            p.append(source)
        if st:
            w.append("end_at >= ?")
            p.append(st)
        if et:
            w.append("start_at <= ?")
            p.append(et)

        col_map = {
            "app": "app_name",
            "source": "source",
            "subject": "subject",
            "category": "category",
            "hour": "substr(start_at, 1, 13)",
        }
        col = col_map.get(group_by, "subject")

        rows = self.conn.execute(
            f"""
            SELECT {col} AS key, source, SUM(duration_seconds) AS total_seconds, COUNT(*) AS intervals
            FROM activities
            WHERE {' AND '.join(w)}
            GROUP BY {col}, source
            ORDER BY total_seconds DESC
            LIMIT 50
            """,
            p,
        ).fetchall()
        grand_total = sum(int(r["total_seconds"] or 0) for r in rows)
        items = []
        for r in rows:
            secs = int(r["total_seconds"] or 0)
            pct = round((secs / grand_total) * 100.0, 2) if grand_total > 0 else 0.0
            items.append(
                {
                    "key": r["key"],
                    "source": r["source"],
                    "duration_seconds": secs,
                    "share_percent": pct,
                    "intervals": int(r["intervals"]),
                }
            )
        return {
            "window": {"start_time": st, "end_time": et},
            "group_by": group_by,
            "total_seconds": grand_total,
            "items": items,
        }

    def get_browser_stats(
        self,
        *,
        start_time: str | None = "today",
        end_time: str | None = None,
        group_by: str = "domain",
        limit: int = 30,
    ) -> dict[str, Any]:
        """Detailed browser dwell time & share breakdown by domain, category, page, or hour."""
        st = resolve_time_bound(start_time, is_end=False)
        et = resolve_time_bound(end_time, is_end=True)

        if group_by == "page":
            w = ["source = 'chrome'"]
            p: list[Any] = []
            if st:
                w.append("last_seen_at >= ?")
                p.append(st)
            if et:
                w.append("first_seen_at <= ?")
                p.append(et)
            rows = self.conn.execute(
                f"""
                SELECT title, author_or_domain AS domain, url, dwell_seconds, first_seen_at, last_seen_at
                FROM readings
                WHERE {' AND '.join(w)}
                ORDER BY dwell_seconds DESC, last_seen_at DESC
                LIMIT ?
                """,
                [*p, limit],
            ).fetchall()
            total = sum(int(r["dwell_seconds"] or 0) for r in rows)
            items = []
            for r in rows:
                secs = int(r["dwell_seconds"] or 0)
                items.append(
                    {
                        "title": r["title"],
                        "domain": r["domain"],
                        "url": r["url"],
                        "duration_seconds": secs,
                        "share_percent": round((secs / total) * 100.0, 2) if total > 0 else 0.0,
                        "first_seen_at": r["first_seen_at"],
                        "last_seen_at": r["last_seen_at"],
                    }
                )
            return {
                "window": {"start_time": st, "end_time": et},
                "group_by": "page",
                "total_seconds": total,
                "items": items,
            }

        mapped_group = "subject" if group_by == "domain" else group_by
        base = self.get_time_stats(start_time=start_time, end_time=end_time, source="chrome", group_by=mapped_group)
        base["group_by"] = group_by
        base["items"] = base["items"][:limit]

        # Also include top pages summary when grouping by domain or category
        if group_by in ("domain", "category"):
            pages = self.get_browser_stats(start_time=start_time, end_time=end_time, group_by="page", limit=10)
            base["top_pages"] = pages["items"]
        return base

    def overview(
        self,
        *,
        start_time: str | None = None,
        end_time: str | None = None,
        sources: list[str] | None = None,
    ) -> dict[str, Any]:
        st = resolve_time_bound(start_time, is_end=False)
        et = resolve_time_bound(end_time, is_end=True)

        w_msg = ["1=1"]
        p_msg: list[Any] = []
        if sources:
            ph = ",".join("?" for _ in sources)
            w_msg.append(f"source IN ({ph})")
            p_msg.extend(sources)
        if st:
            w_msg.append("observed_at >= ?")
            p_msg.append(st)
        if et:
            w_msg.append("observed_at <= ?")
            p_msg.append(et)

        by_source = self.conn.execute(
            f"""
            SELECT source, COUNT(*) AS messages, COUNT(DISTINCT session_id) AS active_sessions
            FROM messages
            WHERE {' AND '.join(w_msg)}
            GROUP BY source
            """,
            p_msg,
        ).fetchall()

        unreplied_count = len(self.list_chats(start_time=start_time, end_time=end_time, only_unreplied=True, limit=100))
        unopened_count = len(self.list_chats(start_time=start_time, end_time=end_time, only_unopened=True, limit=100))
        local_files_count = self.conn.execute("SELECT COUNT(*) AS c FROM local_files").fetchone()["c"]
        linked_artifacts_count = self.conn.execute("SELECT COUNT(*) AS c FROM artifacts").fetchone()["c"]
        readings_count = len(self.list_readings(start_time=start_time, end_time=end_time, limit=100))
        memories_count = self.conn.execute("SELECT COUNT(*) AS c FROM memories").fetchone()["c"]
        time_stats = self.get_time_stats(start_time=start_time, end_time=end_time, group_by="source")

        return {
            "window": {"start_time": st, "end_time": et},
            "by_source": [dict(r) for r in by_source],
            "unreplied_chats_count": unreplied_count,
            "unopened_alerts_count": unopened_count,
            "readings_count": readings_count,
            "memories_count": int(memories_count),
            "linked_artifacts_count": linked_artifacts_count,
            "indexed_local_files_count": int(local_files_count),
            "time_by_source": time_stats["items"],
            "last_synced_frame_id": int(self.get_sync_state("screenpipe_last_frame_id", "0") or "0"),
        }
