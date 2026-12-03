"""配置加载：全部集中在 config.toml，代码里不写死路径与坐标。"""
from __future__ import annotations

import os
import sys
import toml
from pathlib import Path
from typing import Any

# 打包版把可写配置与产物放在 exe 同级的 client_data；源码运行仍使用项目根目录。
_OVERRIDE_ROOT = os.environ.get("MVIDEO_DATA_DIR", "").strip()
ROOT = Path(_OVERRIDE_ROOT).expanduser().resolve() if _OVERRIDE_ROOT else Path(__file__).resolve().parent.parent
STORAGE = ROOT / "storage"
CONFIG_PATH = ROOT / "config.toml"


class Config:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else CONFIG_PATH
        if not self.path.is_file():
            raise FileNotFoundError(f"配置文件不存在：{self.path}")
        self.data: dict[str, Any] = toml.loads(self.path.read_text(encoding="utf-8"))

    def get(self, section: str, key: str, default: Any = None) -> Any:
        return self.data.get(section, {}).get(key, default)

    @property
    def doubao_coords(self) -> dict[str, list[int]]:
        return dict(self.data.get("doubao", {}).get("coords", {}))

    @property
    def download_root(self) -> Path:
        raw = str(self.get("doubao", "download_dir", "") or "").strip()
        return Path(raw).expanduser() if raw else (Path.home() / "Downloads")

    def path_for(self, *parts: str) -> Path:
        return STORAGE.joinpath(*parts)

    def ensure_dirs(self) -> None:
        for d in ("assets", "audio", "scripts", "subtitles", "output", "jobs", "cache"):
            (STORAGE / d).mkdir(parents=True, exist_ok=True)


def ffmpeg_exe() -> str:
    """优先用项目 .venv 里的 imageio-ffmpeg 静态二进制，其次系统 PATH。"""
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def ffprobe_exe() -> str:
    from shutil import which

    found = which("ffprobe")
    return found or ""
