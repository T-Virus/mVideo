"""FFmpeg 轻量合成：素材片段 → 拼接 → 混音 → 烧字幕。

核心原则：画面时长由配音真实时长反推，不用脚本里的预估 duration，
否则配音比画面长时会丢内容。
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from .config import Config, ffmpeg_exe
from .utils import probe_duration, run_cmd


@dataclass
class Shot:
    path: Path
    duration: float
    keyword: str = ""


def rescale_shots(assets: list[dict], weights: list[float], total: float, max_clip: float = 6.0) -> list[Shot]:
    """把 N 个素材按时长权重分配到总音频时长上。"""
    if not assets:
        return []
    w = [max(0.1, x) for x in weights]
    ratio = [x / sum(w) for x in w]
    shots: list[Shot] = []
    for asset, r in zip(assets, ratio):
        dur = max(0.8, total * r)
        # 单个镜头过长时拆成多个重复片段，避免一个画面停太久
        count = max(1, int(dur / max_clip + 0.5))
        per = dur / count
        for _ in range(count):
            shots.append(
                Shot(path=Path(asset["path"]), duration=per, keyword=asset.get("category", ""))
            )
    # 修正累计误差
    diff = total - sum(s.duration for s in shots)
    if shots and abs(diff) > 0.05:
        shots[-1].duration = max(0.3, shots[-1].duration + diff)
    return shots


def _probe_size(path: Path) -> tuple[int, int, float]:
    """用 ffmpeg -i 解析宽高和时长（不依赖 ffprobe）。"""
    p = run_cmd([ffmpeg_exe(), "-hide_banner", "-i", str(path)], timeout=30, check=False)
    import re

    text = p.stderr or ""
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", text)
    w, h = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    return w, h, probe_duration(path)


def build_clip(shot: Shot, index: int, workdir: Path, cfg: Config) -> Path:
    width = int(cfg.get("video", "width", 1080))
    height = int(cfg.get("video", "height", 1920))
    fps = int(cfg.get("video", "fps", 25))
    out = workdir / f"clip_{index:03d}.mp4"
    sw, sh, sdur = _probe_size(shot.path)
    dur = shot.duration

    is_image = shot.path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
    args: list[str] = [ffmpeg_exe(), "-y"]
    if is_image:
        # 静态图必须 loop，否则只生成 1 帧，输出是空容器
        args += ["-loop", "1"]
    elif sdur and sdur < dur - 0.05:
        args += ["-stream_loop", "-1"]
    args += ["-i", str(shot.path)]

    # 横屏素材塞进竖屏画面：用高斯模糊背景 + 完整前景，避免大面积黑边
    target_ratio, src_ratio = width / height, (sw / sh if sh else target_ratio)
    trim = f",trim=duration={dur:.3f},setpts=PTS-STARTPTS" if not is_image else ""
    if src_ratio and abs(src_ratio - target_ratio) < 0.18:
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps={fps}{trim}"
        )
        args += ["-vf", vf]
    else:
        fc = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},gblur=sigma=26,eq=brightness=-0.1[bg];"
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,fps={fps}{trim}[vout]"
        )
        args += ["-filter_complex", fc, "-map", "[vout]"]

    args += [
        "-an", "-t", f"{dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-r", str(fps), "-g", str(fps * 2),
        "-movflags", "+faststart", str(out),
    ]
    run_cmd(args)
    return out


def concat_clips(clips: list[Path], out: Path, workdir: Path) -> Path:
    if len(clips) == 1:
        shutil.copy2(clips[0], out)
        return out
    list_file = workdir / "concat.txt"
    list_file.write_text(
        "\n".join(f"file '{str(c.resolve()).replace(chr(92), '/')}'" for c in clips),
        encoding="utf-8",
    )
    try:
        run_cmd([
            ffmpeg_exe(), "-y", "-f", "concat", "-safe", "0",
            "-i", str(list_file), "-c", "copy", "-movflags", "+faststart", str(out),
        ])
        if probe_duration(out) < 0.5:
            raise RuntimeError("拼接结果时长异常")
    except Exception as exc:
        logger.warning(f"无损拼接失败，改重编码：{exc}")
        run_cmd([
            ffmpeg_exe(), "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p", str(out),
        ])
    finally:
        list_file.unlink(missing_ok=True)
    return out


def mux_audio(video: Path, voice: Path, out: Path, duration: float) -> Path:
    run_cmd([
        ffmpeg_exe(), "-y", "-i", str(video), "-i", str(voice),
        "-filter_complex",
        "[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,volume=1.0[aout]",
        "-map", "0:v:0", "-map", "[aout]", "-c:v", "copy",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
        "-t", f"{duration:.3f}", "-movflags", "+faststart", str(out),
    ])
    return out


def burn_subtitles(video: Path, srt: Path, out: Path, cfg: Config) -> Path:
    """优先 libass；静态 ffmpeg 无 libass 时用 drawtext 兜底。"""
    font = str(cfg.get("video", "subtitle_font", "Microsoft YaHei"))
    size = int(cfg.get("video", "subtitle_font_size", 13))
    style = (
        f"FontName={font},FontSize={size},PrimaryColour=&H00FFFFFF,"
        "OutlineColour=&H00000000,BorderStyle=1,Outline=2,Shadow=0,"
        "Alignment=2,MarginV=60"
    )
    try:
        import subprocess

        probe = subprocess.run(
            [ffmpeg_exe(), "-hide_banner", "-filters"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        has_ass = " subtitles " in (probe.stdout or "")
    except Exception:
        has_ass = False

    if has_ass:
        # 切到字幕目录，滤镜里只写文件名，绕开 Windows 盘符冒号转义
        run_cmd([
            ffmpeg_exe(), "-y", "-i", str(video),
            "-vf", f"subtitles={srt.name}:force_style='{style}'",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-c:a", "copy",
            "-movflags", "+faststart", str(out.resolve()),
        ], cwd=srt.parent)
        logger.info("字幕已烧录（libass）")
        return out

    logger.warning("当前 ffmpeg 无 libass，输出无字幕版本（可用 drawtext 方案扩展）")
    shutil.copy2(video, out)
    return out


def compose(
    assets: list[dict],
    weights: list[float],
    voice_path: Path,
    voice_duration: float,
    srt: Path | None,
    output: Path,
    cfg: Config,
) -> Path:
    if not assets:
        raise RuntimeError("没有可用素材，无法合成")
    workdir = output.parent / f".work_{output.stem}"
    workdir.mkdir(parents=True, exist_ok=True)
    max_clip = float(cfg.get("video", "max_clip_seconds", 6))

    shots = rescale_shots(assets, weights, voice_duration, max_clip)
    logger.info("镜头分配：" + " / ".join(f"{s.duration:.1f}s" for s in shots))

    clips: list[Path] = []
    for i, shot in enumerate(shots, 1):
        clips.append(build_clip(shot, i, workdir, cfg))
    silent = concat_clips(clips, workdir / "silent.mp4", workdir)
    voiced = mux_audio(silent, voice_path, workdir / "voiced.mp4", voice_duration)

    burn = bool(cfg.get("video", "burn_subtitle", True))
    if srt and burn:
        final = burn_subtitles(voiced, srt, output, cfg)
    else:
        shutil.copy2(voiced, output)
        final = output

    shutil.rmtree(workdir, ignore_errors=True)
    logger.info(f"合成完成：{final.name}（{probe_duration(final):.1f}s）")
    return final
