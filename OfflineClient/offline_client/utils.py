"""通用工具：日志、子进程、时长探测、稳定 ID。"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

from loguru import logger

from .config import ffmpeg_exe, ffprobe_exe

logger.remove()
logger.add(
    sys.stderr,
    level=os.environ.get("OFFLINE_CLIENT_LOG", "INFO"),
    format="<green>{time:HH:mm:ss}</green> | <level>{level:<7}</level> | {message}",
)


def stable_id(text: str, length: int = 8) -> str:
    """基于内容生成稳定短 ID，用于断点续跑缓存。"""
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:length]


def slug(text: str, limit: int = 24) -> str:
    ascii_part = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text).strip("-")[:limit]
    return ascii_part or "video"


def run_cmd(
    args: list[str], *, timeout: int = 1800, capture: bool = True,
    check: bool = True, cwd: str | Path | None = None,
) -> subprocess.CompletedProcess:
    logger.debug("执行: " + " ".join(str(a) for a in args[:10]))
    try:
        proc = subprocess.run(
            args,
            capture_output=capture,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=str(cwd) if cwd else None,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"命令超时（{timeout}s）: {Path(args[0]).name}") from exc
    if check and proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-6:]
        raise RuntimeError(
            f"命令失败（exit {proc.returncode}）: {Path(args[0]).name}\n" + "\n".join(tail)
        )
    return proc


def probe_duration(path: str | Path) -> float:
    """探测音频/视频时长，优先 ffprobe，回退解析 ffmpeg -i 的 stderr。"""
    path = str(path)
    probe = ffprobe_exe()
    if probe:
        proc = run_cmd(
            [probe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
            check=False,
        )
        if proc.returncode == 0:
            try:
                return float(proc.stdout.strip())
            except ValueError:
                pass
    proc = run_cmd([ffmpeg_exe(), "-hide_banner", "-i", path], capture=True, timeout=60, check=False)
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", proc.stderr or "")
    if match:
        h, m, s = match.groups()
        return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0
