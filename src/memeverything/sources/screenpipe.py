from __future__ import annotations

import io
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class FrameElement:
    id: int
    frame_id: int
    source: str
    role: str
    text: str
    left: float | None
    top: float | None
    width: float | None
    height: float | None
    confidence: float | None
    sort_order: int

    @property
    def right(self) -> float | None:
        if self.left is None or self.width is None:
            return None
        return self.left + self.width

    @property
    def bottom(self) -> float | None:
        if self.top is None or self.height is None:
            return None
        return self.top + self.height


@dataclass
class FrameRecord:
    id: int
    timestamp: str
    app_name: str
    window_name: str
    browser_url: str | None
    focused: bool
    elements: list[FrameElement]


def resolve_screenpipe_token(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit.strip()
    cli = shutil.which("screenpipe")
    if not cli:
        return None
    try:
        out = subprocess.check_output([cli, "auth", "token"], stderr=subprocess.DEVNULL, text=True, timeout=5)
        tok = out.strip()
        return tok or None
    except Exception:
        return None


class ScreenpipeClient:
    def __init__(self, base_url: str = "http://127.0.0.1:3030", api_key: str | None = None, timeout: float = 15.0):
        self.base_url = base_url.rstrip("/")
        self.api_key = resolve_screenpipe_token(api_key)
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        self._client = httpx.Client(base_url=self.base_url, headers=headers, timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ScreenpipeClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def raw_sql(self, query: str) -> list[dict[str, Any]]:
        resp = self._client.post("/raw_sql", json={"query": query})
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and "error" in data:
            raise RuntimeError(f"Screenpipe SQL error: {data['error']}")
        return data if isinstance(data, list) else []

    def fetch_frames_since(
        self,
        *,
        after_frame_id: int,
        app_names: tuple[str, ...],
        limit: int = 200,
    ) -> list[FrameRecord]:
        quoted = ", ".join(f"'{a.replace(chr(39), chr(39)*2)}'" for a in app_names)
        frame_rows = self.raw_sql(
            f"""
            SELECT id, timestamp, app_name, window_name, browser_url, focused
            FROM frames
            WHERE id > {int(after_frame_id)} AND app_name IN ({quoted})
            ORDER BY id ASC
            LIMIT {int(limit)}
            """
        )
        if not frame_rows:
            return []

        frame_ids = [int(r["id"]) for r in frame_rows]
        id_csv = ",".join(str(fid) for fid in frame_ids)
        elem_rows = self.raw_sql(
            f"""
            SELECT id, frame_id, source, role, text, left_bound, top_bound,
                   width_bound, height_bound, confidence, sort_order
            FROM elements
            WHERE frame_id IN ({id_csv}) AND text IS NOT NULL AND length(trim(text)) > 0
            ORDER BY frame_id ASC, top_bound ASC, left_bound ASC, sort_order ASC
            LIMIT 10000
            """
        )
        by_frame: dict[int, list[FrameElement]] = {}
        for er in elem_rows:
            fid = int(er["frame_id"])
            by_frame.setdefault(fid, []).append(
                FrameElement(
                    id=int(er["id"]),
                    frame_id=fid,
                    source=str(er.get("source") or ""),
                    role=str(er.get("role") or ""),
                    text=str(er.get("text") or ""),
                    left=float(er["left_bound"]) if er.get("left_bound") is not None else None,
                    top=float(er["top_bound"]) if er.get("top_bound") is not None else None,
                    width=float(er["width_bound"]) if er.get("width_bound") is not None else None,
                    height=float(er["height_bound"]) if er.get("height_bound") is not None else None,
                    confidence=float(er["confidence"]) if er.get("confidence") is not None else None,
                    sort_order=int(er.get("sort_order") or 0),
                )
            )

        records: list[FrameRecord] = []
        for fr in frame_rows:
            fid = int(fr["id"])
            records.append(
                FrameRecord(
                    id=fid,
                    timestamp=str(fr["timestamp"]),
                    app_name=str(fr.get("app_name") or ""),
                    window_name=str(fr.get("window_name") or ""),
                    browser_url=fr.get("browser_url"),
                    focused=bool(fr.get("focused", 1)),
                    elements=by_frame.get(fid, []),
                )
            )
        return records

    def fetch_frame_image(self, frame_id: int):
        """Fetch decoded PIL Image for optional 1px bubble-color disambiguation (fast timeout)."""
        from PIL import Image

        resp = self._client.get(f"/frames/{int(frame_id)}", timeout=1.5)
        if resp.status_code != 200 or not resp.content:
            return None
        content_type = resp.headers.get("content-type", "")
        if "image" not in content_type and not resp.content.startswith((b"\xff\xd8", b"\x89PNG")):
            return None
        return Image.open(io.BytesIO(resp.content)).convert("RGB")
