from __future__ import annotations

import glob
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class MemConfig:
    home_dir: Path
    db_path: Path
    screenpipe_url: str
    screenpipe_api_key: str | None
    wechat_file_roots: tuple[Path, ...]
    enable_pixel_color_fallback: bool = True


def _discover_wechat_file_roots() -> tuple[Path, ...]:
    base = Path.home() / "Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files"
    if not base.is_dir():
        return ()
    roots: list[Path] = []
    for match in sorted(glob.glob(str(base / "*" / "msg" / "file"))):
        p = Path(match)
        if p.is_dir():
            roots.append(p)
    return tuple(roots)


def load_config() -> MemConfig:
    home_override = os.environ.get("MEMEVERYTHING_HOME")
    home_dir = Path(home_override).expanduser().resolve() if home_override else (Path.home() / ".memeverything")
    home_dir.mkdir(parents=True, exist_ok=True)

    db_path = home_dir / "memeverything.sqlite"
    sp_url = os.environ.get("SCREENPIPE_LOCAL_API_URL", "http://127.0.0.1:3030").rstrip("/")
    sp_key = os.environ.get("SCREENPIPE_LOCAL_API_KEY") or os.environ.get("SCREENPIPE_API_KEY")

    custom_wx = os.environ.get("MEMEVERYTHING_WECHAT_FILE_DIR")
    if custom_wx:
        wx_roots = tuple(Path(p).expanduser().resolve() for p in custom_wx.split(":") if p)
    else:
        wx_roots = _discover_wechat_file_roots()

    pixel_flag = os.environ.get("MEMEVERYTHING_PIXEL_FALLBACK", "1").lower() not in ("0", "false", "no")

    return MemConfig(
        home_dir=home_dir,
        db_path=db_path,
        screenpipe_url=sp_url,
        screenpipe_api_key=sp_key,
        wechat_file_roots=wx_roots,
        enable_pixel_color_fallback=pixel_flag,
    )
