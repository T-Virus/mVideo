"""本地素材统一化：图片/视频按成片尺寸居中裁剪，视频去除原音轨。

统一后的素材与豆包素材共用同一份 asset 记录结构，可直接进流水线合成。
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from .config import Config, ffmpeg_exe
from .utils import run_cmd, slug

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
SUPPORTED_EXTS = IMAGE_EXTS | VIDEO_EXTS


def files_signature(files: list[str | Path]) -> str:
    """本地素材指纹：路径 + 大小 + 修改时间，变化时强制重新统一化。"""
    parts: list[str] = []
    for raw in files:
        p = Path(raw).expanduser()
        try:
            st = p.stat()
            parts.append(f"{p.resolve()}|{st.st_size}|{int(st.st_mtime)}")
        except OSError:
            parts.append(f"{p}|missing")
    return hashlib.md5("\n".join(parts).encode("utf-8")).hexdigest()


def target_size(cfg: Config) -> tuple[int, int]:
    width = int(cfg.get("asset", "width", 0) or 0) or int(cfg.get("video", "width", 1080))
    height = int(cfg.get("asset", "height", 0) or 0) or int(cfg.get("video", "height", 1920))
    return max(64, width), max(64, height)


def _normalize_image(src: Path, dest: Path, width: int, height: int, quality: int) -> None:
    from PIL import Image, ImageOps

    with Image.open(src) as img:
        rgb = img.convert("RGB")
        resampling = getattr(Image, "Resampling", Image).LANCZOS
        fitted = ImageOps.fit(rgb, (width, height), method=resampling, centering=(0.5, 0.5))
        fitted.save(dest, "JPEG", quality=quality, optimize=True)


def _normalize_video(
    src: Path, dest: Path, cfg: Config, width: int, height: int
) -> None:
    fps = int(cfg.get("video", "fps", 25))
    crf = int(cfg.get("asset", "video_crf", 23) or 23)
    preset = str(cfg.get("asset", "video_preset", "veryfast") or "veryfast")
    scale = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1,fps={fps}"
    )
    args = [ffmpeg_exe(), "-y", "-i", str(src), "-vf", scale]
    if bool(cfg.get("asset", "strip_video_audio", True)):
        args += ["-an"]
    args += [
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dest),
    ]
    run_cmd(args, timeout=3600)


def normalize_files(
    files: list[str | Path],
    cfg: Config,
    dest_dir: Path,
    progress: Callable[[int, int, str], None] | None = None,
) -> list[dict[str, Any]]:
    """把手动选择的本地图片/视频统一化，返回可直接合成的 asset 列表。"""
    width, height = target_size(cfg)
    quality = int(cfg.get("asset", "image_quality", 90) or 90)
    dest_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    valid = [
        p for p in (Path(str(f)).expanduser() for f in files)
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS
    ]
    if not valid:
        raise ValueError(
            "没有可用的本地素材。支持格式：" + " ".join(sorted(SUPPORTED_EXTS))
        )

    for i, src in enumerate(valid, 1):
        is_video = src.suffix.lower() in VIDEO_EXTS
        dest = dest_dir / f"{i:02d}_{slug(src.stem, 20)}{'.mp4' if is_video else '.jpg'}"
        if progress:
            progress(i, len(valid), f"统一化第 {i}/{len(valid)} 个：{src.name}")
        logger.info(f"统一化素材：{src.name} → {dest.name}（{width}x{height}）")
        try:
            if is_video:
                if dest.resolve() == src.resolve():
                    dest = dest_dir / f"{i:02d}_normalized.mp4"
                _normalize_video(src, dest, cfg, width, height)
            else:
                _normalize_image(src, dest, width, height, quality)
        except Exception as exc:
            raise RuntimeError(f"素材统一化失败：{src.name}：{exc}") from exc
        results.append({
            "path": str(dest),
            "filename": dest.name,
            "category": "upload",
            "source": "local-normalized",
            "original_path": str(src),
            "created_at": datetime.now().isoformat(timespec="seconds"),
        })
    return results


def copy_uploads(uploads: list[Any], cfg: Config) -> list[str]:
    """把 Streamlit 上传的文件按内容哈希落到缓存目录，避免每次刷新重复保存。"""
    if not uploads:
        return []
    root = cfg.path_for("cache", "uploads")
    root.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    for item in uploads:
        name = str(getattr(item, "name", "upload") or "upload")
        suffix = Path(name).suffix.lower()
        if suffix not in SUPPORTED_EXTS:
            continue
        data = item.getvalue()
        digest = hashlib.md5(data).hexdigest()[:12]
        dest = root / f"{digest}{suffix}"
        if not dest.exists():
            dest.write_bytes(data)
        paths.append(str(dest))
    return paths


def cleanup_normalized(dest_dir: Path, keep: list[str]) -> None:
    """只清理本目录内上次统一化留下的文件，不碰用户原始素材。"""
    if not dest_dir.is_dir():
        return
    keep_names = {Path(p).name for p in keep}
    for p in dest_dir.iterdir():
        if p.is_file() and p.name not in keep_names:
            p.unlink(missing_ok=True)
