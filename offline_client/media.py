"""本地素材统一化：图片/视频按成片尺寸居中裁剪，视频去除原音轨。

统一后的素材共用同一份 asset 记录结构，可直接进流水线合成。
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from .config import Config, ffmpeg_exe
from .utils import probe_duration, run_cmd, slug, stable_id

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}
SUPPORTED_EXTS = IMAGE_EXTS | VIDEO_EXTS


def probe_video_seconds(files: list[str | Path]) -> list[float | None]:
    """逐个探测素材时长：视频返回真实秒数，图片返回 None。

    模式 B 用它把视频时长写进提示词的字数约束；只接受视频文件，
    图片没有时长概念，交给画面适配逻辑按配音时长显示。
    """
    result: list[float | None] = []
    for raw in files:
        p = Path(raw).expanduser()
        if p.suffix.lower() in VIDEO_EXTS:
            seconds = probe_duration(p)
            result.append(round(seconds, 2) if seconds > 0 else None)
        else:
            result.append(None)
    return result


def even_segments(total_seconds: float, count: int) -> list[tuple[float, float]]:
    """把一段视频按时长均分成 count 个 (起, 止) 区间。

    边界用累计比例算，避免逐段相加带来的浮点误差；末段到 total 为止。
    """
    if count <= 0 or total_seconds <= 0:
        return []
    step = total_seconds / count
    return [
        (round(i * step, 3), round(total_seconds if i == count - 1 else (i + 1) * step, 3))
        for i in range(count)
    ]


def split_video(
    src: str | Path, segments: list[tuple[float, float]], cfg: Config,
    *, dest_dir: Path | None = None,
) -> list[Path]:
    """把一个视频按 (起, 止) 区间切成多段，每段去掉原声。

    - 落在 cache/splits/<源指纹+区间>/ 下，区间或源文件变化才重切，其余复用；
    - 用 -ss 放在 -i 前做快速定位，再用 -t 取时长，重新编码保证切点精确；
    - 每段按成片尺寸裁剪、统一 25fps，可直接作为独立素材走后续流程。
    """
    source = Path(src).expanduser()
    if source.suffix.lower() not in VIDEO_EXTS or not source.is_file():
        raise ValueError(f"不是可用视频：{source}")
    if not segments:
        return []
    ranges_sig = ";".join(f"{a:.3f}-{b:.3f}" for a, b in segments)
    # 文件名带切点签名：即便调用方指定了同一个目录，改切点也不会复用旧片段
    clip_tag = hashlib.md5(ranges_sig.encode("utf-8")).hexdigest()[:8]
    if dest_dir is None:
        sig_input = (
            f"{source.resolve()}|{source.stat().st_size}|{int(source.stat().st_mtime)}|{ranges_sig}"
        )
        digest = hashlib.md5(sig_input.encode("utf-8")).hexdigest()[:16]
        dest_dir = cfg.path_for("cache", "splits", digest)
    dest_dir.mkdir(parents=True, exist_ok=True)

    width, height = target_size(cfg)
    fps = int(cfg.get("video", "fps", 25))
    crf = int(cfg.get("asset", "video_crf", 23) or 23)
    preset = str(cfg.get("asset", "video_preset", "veryfast") or "veryfast")
    scale = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1,fps={fps}"
    )
    out: list[Path] = []
    for i, (start, end) in enumerate(segments, 1):
        length = round(float(end) - float(start), 3)
        if length <= 0:
            raise ValueError(f"第 {i} 段时长必须大于 0：{start}~{end}")
        path = dest_dir / f"clip_{i:03d}_{clip_tag}.mp4"
        if not path.is_file() or path.stat().st_size < 1000:
            args = [
                ffmpeg_exe(), "-y", "-ss", f"{start:.3f}", "-i", str(source),
                "-t", f"{length:.3f}", "-vf", scale, "-an",
                "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
                "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path),
            ]
            run_cmd(args, timeout=3600)
        out.append(path)
    return out


def join_videos(
    files: list[str | Path], cfg: Config, *, dest_dir: Path | None = None,
) -> Path:
    """把多段视频按顺序首尾相接拼成一个视频，去掉原声。

    每段先裁剪/缩放成成片尺寸、统一帧率再拼接，因此输入视频参数可以不同。
    落在 cache/joins/<签名>/ 下；顺序或文件变化才重拼，其余复用。
    """
    videos = [Path(str(p)).expanduser() for p in files]
    for p in videos:
        if p.suffix.lower() not in VIDEO_EXTS or not p.is_file():
            raise ValueError(f"不是可用视频：{p}")
    if len(videos) < 2:
        raise ValueError("至少需要 2 段视频才能拼接")
    digest = files_signature(videos)
    if dest_dir is None:
        dest_dir = cfg.path_for("cache", "joins", digest)
    dest_dir.mkdir(parents=True, exist_ok=True)
    # 文件名带签名：即便调用方指定同一个目录，源文件变化也不会复用旧拼接
    out = dest_dir / f"joined_{digest[:8]}.mp4"
    if out.is_file() and out.stat().st_size > 1000:
        return out

    width, height = target_size(cfg)
    fps = int(cfg.get("video", "fps", 25))
    crf = int(cfg.get("asset", "video_crf", 23) or 23)
    preset = str(cfg.get("asset", "video_preset", "veryfast") or "veryfast")
    scale = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1,fps={fps},format=yuv420p"
    )
    args = [ffmpeg_exe(), "-y"]
    for v in videos:
        args += ["-i", str(v)]
    filters = [f"[{i}:v]{scale}[v{i}]" for i in range(len(videos))]
    filters.append(
        "".join(f"[v{i}]" for i in range(len(videos)))
        + f"concat=n={len(videos)}:v=1:a=0[outv]"
    )
    args += [
        "-filter_complex", ";".join(filters),
        "-map", "[outv]", "-an",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out),
    ]
    run_cmd(args, timeout=3600)
    return out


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


def make_poster(path: Path, cfg: Config, height: int = 420) -> Path | None:
    """抽一帧成片封面图（按文件指纹缓存），作品库紧凑宫格用。

    取开头 15% 处（上限 1 秒）——避开黑场淡入，又通常是正片第一个画面。
    失败返回 None，界面降级为占位块，不影响播放/删除。
    """
    src = Path(path)
    try:
        st_ = src.stat()
    except OSError:
        return None
    out = cfg.path_for("cache", "posters", stable_id(f"{src}|{st_.st_mtime_ns}|{st_.st_size}") + ".jpg")
    if out.is_file() and out.stat().st_size > 500:
        return out
    dur = probe_duration(src)
    ss = max(0.0, min(1.0, dur * 0.15)) if dur > 0 else 0.0
    out.parent.mkdir(parents=True, exist_ok=True)
    run_cmd([
        ffmpeg_exe(), "-y", "-ss", f"{ss:.2f}", "-i", str(src),
        "-frames:v", "1", "-vf", f"scale=-2:{height}", "-q:v", "4", str(out),
    ], timeout=60, check=False)
    if out.is_file() and out.stat().st_size > 500:
        return out
    try:
        out.unlink(missing_ok=True)
    except OSError:
        pass  # 目标可能是目录等异常路径：留着不动，只报告抽帧失败
    logger.warning(f"封面抽帧失败：{src.name}")
    return None
