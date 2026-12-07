"""FFmpeg 轻量合成：素材片段 → 拼接 → 混音 → 烧字幕。

核心原则：画面时长由配音真实时长反推，不用脚本里的预估 duration，
否则配音比画面长时会丢内容。
"""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from .config import Config, ffmpeg_exe
from .utils import probe_duration, run_cmd, stable_id


def short_video_mode(cfg: Config) -> str:
    """短视频比配音短时的画面适配策略（配音永不变速，画面来适配）。

    freeze（默认）：定格末帧补齐，不循环重播；loop：循环播放（高级选项）。
    """
    mode = str(cfg.get("video_tempo", "short_video", "freeze") or "freeze").strip().lower()
    return mode if mode in {"freeze", "loop"} else "freeze"


def render_signature(
    cfg: Config, order_sig: str = "", align_mode: str = "", bgm_sig: str = "",
) -> str:
    """渲染配置指纹：任何影响成片的配置变化都必须让成片缓存失效。

    order_sig 是素材顺序哈希、align_mode 是画面适配模式、bgm_sig 是 BGM
    文件指纹——换 BGM 音乐（哪怕内容没变时长/音量变了）也必须重新混音。
    """
    keys = {
        "width": int(cfg.get("video", "width", 1080) or 1080),
        "height": int(cfg.get("video", "height", 1920) or 1920),
        "fps": int(cfg.get("video", "fps", 25) or 25),
        "max_clip_seconds": float(cfg.get("video", "max_clip_seconds", 6) or 6),
        "subtitle_font": str(cfg.get("video", "subtitle_font", "Microsoft YaHei") or ""),
        "subtitle_font_en": str(cfg.get("video", "subtitle_font_en", "") or ""),
        "subtitle_font_size": int(cfg.get("video", "subtitle_font_size", 48) or 48),
        "burn_subtitle": bool(cfg.get("video", "burn_subtitle", True)),
        "asset_order": str(order_sig or ""),
        "align_mode": str(align_mode or short_video_mode(cfg)),
        "bgm": str(bgm_sig or ""),
    }
    return stable_id(json.dumps(keys, ensure_ascii=False, sort_keys=True))


@dataclass
class Shot:
    path: Path
    duration: float
    keyword: str = ""


VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}


def rescale_shots(assets: list[dict], weights: list[float], total: float, max_clip: float = 6.0) -> list[Shot]:
    """把 N 个素材按时长权重分配到总音频时长上。

    视频素材永远只出一个片段：比配音短就定格末帧、比配音长就裁剪，
    绝不拆成多段重播（「画面不出现循环重播」是硬性验收标准）。
    图片素材没有运动，重复拼接观感等同定格，仍按 max_clip 拆分。
    """
    if not assets:
        return []
    w = [max(0.1, x) for x in weights]
    ratio = [x / sum(w) for x in w]
    shots: list[Shot] = []
    for asset, r in zip(assets, ratio):
        dur = max(0.8, total * r)
        is_video = Path(str(asset.get("path") or "")).suffix.lower() in VIDEO_SUFFIXES
        if is_video:
            count = 1
        else:
            # 单个静态画面过长时拆成多个片段，避免一个画面停太久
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


_SIZE_CACHE: dict[str, tuple[int, int, int, int, float]] = {}


def _probe_size(path: Path) -> tuple[int, int, float]:
    """用 ffmpeg -i 解析宽高和时长（不依赖 ffprobe），按文件指纹缓存。"""
    key = str(path)
    try:
        st_ = path.stat()
        sig = (st_.st_mtime_ns, st_.st_size)
    except OSError:
        sig = None
    if sig:
        hit = _SIZE_CACHE.get(key)
        if hit and hit[:2] == sig:
            return hit[2], hit[3], hit[4]
    p = run_cmd([ffmpeg_exe(), "-hide_banner", "-i", key], timeout=30, check=False)
    import re

    text = p.stderr or ""
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", text)
    w, h = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    dur = probe_duration(path)
    if sig:
        if len(_SIZE_CACHE) >= 512:
            _SIZE_CACHE.clear()
        _SIZE_CACHE[key] = (sig[0], sig[1], w, h, dur)
    return w, h, dur


def _clip_cache_file(shot_path: Path, dur: float, cfg: Config) -> Path | None:
    """clip 缓存文件路径：源文件指纹 + 输出参数决定，参数或素材一变即失效。"""
    try:
        st_ = shot_path.stat()
    except OSError:
        return None
    payload = {
        "src": f"{shot_path}|{st_.st_mtime_ns}|{st_.st_size}",
        "dur": round(float(dur), 3),
        "w": int(cfg.get("video", "width", 1080) or 1080),
        "h": int(cfg.get("video", "height", 1920) or 1080),
        "fps": int(cfg.get("video", "fps", 25) or 25),
        "tempo": short_video_mode(cfg),
    }
    return cfg.path_for(
        "cache", "clips", stable_id(json.dumps(payload, ensure_ascii=False, sort_keys=True)) + ".mp4",
    )


def build_clip(shot: Shot, index: int, workdir: Path, cfg: Config) -> Path:
    width = int(cfg.get("video", "width", 1080))
    height = int(cfg.get("video", "height", 1920))
    fps = int(cfg.get("video", "fps", 25))
    out = workdir / f"clip_{index:03d}.mp4"
    sw, sh, sdur = _probe_size(shot.path)
    dur = shot.duration

    is_image = shot.path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
    # 片段级缓存：只改字幕样式/烧录开关等不影响画面的参数时，clip 直接复用，
    # 不再整条重编码（合成大头是逐 clip 的 libx264）。
    cache_file = _clip_cache_file(shot.path, dur, cfg)
    if cache_file is not None and cache_file.is_file() and probe_duration(cache_file) >= 0.3:
        return cache_file
    # 画面适配配音（配音永不变速）：短视频定格末帧，长视频裁剪。
    # 循环重播只在 [video_tempo].short_video = "loop" 的高级选项下启用。
    too_short = bool(not is_image and sdur and sdur < dur - 0.05)
    freeze = too_short and short_video_mode(cfg) == "freeze"
    args: list[str] = [ffmpeg_exe(), "-y"]
    if is_image:
        # 静态图必须 loop，否则只生成 1 帧，输出是空容器
        args += ["-loop", "1"]
    elif too_short and not freeze:
        args += ["-stream_loop", "-1"]
    args += ["-i", str(shot.path)]

    # 横屏素材塞进竖屏画面：用高斯模糊背景 + 完整前景，避免大面积黑边
    target_ratio, src_ratio = width / height, (sw / sh if sh else target_ratio)
    tpad = f",tpad=stop_mode=clone:stop_duration={dur - sdur:.3f}" if freeze else ""
    trim = f",trim=duration={dur:.3f},setpts=PTS-STARTPTS" if not is_image else ""
    if src_ratio and abs(src_ratio - target_ratio) < 0.18:
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps={fps}{tpad}{trim}"
        )
        args += ["-vf", vf]
    else:
        fc = (
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},gblur=sigma=26,eq=brightness=-0.1[bg];"
            f"[0:v]scale={width}:{height}:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,fps={fps}{tpad}{trim}[vout]"
        )
        args += ["-filter_complex", fc, "-map", "[vout]"]

    args += [
        "-an", "-t", f"{dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-r", str(fps), "-g", str(fps * 2),
        "-movflags", "+faststart", str(out),
    ]
    run_cmd(args)
    if cache_file is not None:
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(out, cache_file)
        except OSError as exc:
            logger.warning(f"clip 缓存写入失败（不影响本次结果）：{exc}")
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


def prepare_bgm(src: Path, duration: float, out: Path) -> Path:
    """BGM 时长适配：比成片短就循环补齐，比成片长就剪裁——一条命令同时做到。

    -stream_loop -1 无限循环源音频，-t 在目标时长处截断：不足靠循环补满，
    超长在目标点收尾。统一转成 44100Hz 双声道 wav，供混音直接叠加。
    """
    run_cmd([
        ffmpeg_exe(), "-y", "-stream_loop", "-1", "-i", str(src),
        "-t", f"{duration:.3f}", "-vn", "-ac", "2", "-ar", "44100",
        "-c:a", "pcm_s16le", str(out),
    ])
    return out


def mux_audio(
    video: Path, voice: Path, out: Path, duration: float,
    bgm: Path | None = None, bgm_volume: float = 0.25,
) -> Path:
    """混入配音；给了 bgm 就把背景音乐以低音量叠在配音上（配音为主，不抢人声）。"""
    args = [ffmpeg_exe(), "-y", "-i", str(video), "-i", str(voice)]
    if bgm is not None:
        args += ["-i", str(bgm)]
        fc = (
            "[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[vc];"
            "[2:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
            f"volume={bgm_volume:.3f}[bg];"
            "[vc][bg]amix=inputs=2:duration=first:normalize=0[aout]"
        )
    else:
        fc = "[1:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,volume=1.0[aout]"
    args += [
        "-filter_complex", fc,
        "-map", "0:v:0", "-map", "[aout]", "-c:v", "copy",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
        "-t", f"{duration:.3f}", "-movflags", "+faststart", str(out),
    ]
    run_cmd(args)
    return out


def _ass_time(sec: float) -> str:
    ms = max(0, int(round(sec * 1000)))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h}:{m:02d}:{s:02d}.{ms // 10:02d}"


def _ass_escape(text: str) -> str:
    """ASS 事件文本转义：先转义反斜杠，再中和 override 花括号。

    顺序不能反：先花括号再反斜杠会把新插入的 \\N 二次转义。
    """
    return (
        text.replace("\\", "\\\\")
        .replace("{", "(")
        .replace("}", ")")
    )


def _caption_is_english(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(ord(c) < 128 for c in letters) / len(letters) > 0.7


def _srt_to_ass(srt: Path, ass: Path, cfg: Config, width: int, height: int) -> Path:
    """把 SRT 转成 ASS，显式声明 PlayRes；英文字幕按配置切换字体。"""
    import re

    font = str(cfg.get("video", "subtitle_font", "Microsoft YaHei"))
    font_en = str(cfg.get("video", "subtitle_font_en", "") or "").strip()
    size = int(cfg.get("video", "subtitle_font_size", 13) or 13)
    margin_v = int(height * 0.08)
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 2\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,"
        f"&H64000000,0,0,0,0,100,100,0,0,1,2,0,2,40,40,{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    text = srt.read_text(encoding="utf-8").strip()
    events: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if len(lines) < 3:
            continue
        m = re.search(r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)", lines[1])
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
        end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
        captions = [ln.strip() for ln in lines[2:]]
        caption = "\\N".join(_ass_escape(ln) for ln in captions)
        # libass/fontconfig 在字体缺失时自动回退；英文条目显式指定西文字体，
        # 避免用中文字体渲染英文时的字距/字形异常。
        if font_en and font_en != font and _caption_is_english(" ".join(captions)):
            caption = "{\\fn" + font_en + "}" + caption
        events.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Default,,0,0,0,,{caption}"
        )
    ass.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return ass


def burn_subtitles(video: Path, srt: Path, out: Path, cfg: Config) -> Path:
    """ASS 显式 PlayRes 烧字幕，字号按画面像素生效；无 libass 则跳过。"""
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
        width = int(cfg.get("video", "width", 1080) or 1080)
        height = int(cfg.get("video", "height", 1920) or 1920)
        ass = srt.with_suffix(".ass")
        _srt_to_ass(srt, ass, cfg, width, height)
        # 切到字幕目录，滤镜里只写文件名，绕开 Windows 盘符冒号转义
        run_cmd([
            ffmpeg_exe(), "-y", "-i", str(video),
            "-vf", f"ass={ass.name}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-c:a", "copy",
            "-movflags", "+faststart", str(out.resolve()),
        ], cwd=srt.parent)
        logger.info(f"字幕已烧录（ASS PlayRes {width}x{height}）")
        return out

    logger.warning("当前 ffmpeg 无 libass，输出无字幕版本（可用 drawtext 方案扩展）")
    shutil.copy2(video, out)
    return out


def validate_av_drift(silent_duration: float, voice_duration: float, cfg: Config) -> float:
    """画面与配音时长偏差超过阈值时直接失败，不输出音画错位的成片。"""
    drift = abs(float(silent_duration) - float(voice_duration))
    limit = float(cfg.get("video", "max_av_drift_seconds", 0.5) or 0.5)
    if drift > limit:
        raise RuntimeError(
            f"画面 {silent_duration:.2f}s 与配音 {voice_duration:.2f}s 偏差 "
            f"{drift:.2f}s，超过允许上限 {limit:.2f}s；已中止合成，避免输出音画错位的成片。"
            f"可在 [video].max_av_drift_seconds 调整阈值。"
        )
    if drift > limit * 0.5:
        logger.warning(
            f"画面 {silent_duration:.2f}s 与配音 {voice_duration:.2f}s 偏差 "
            f"{drift:.2f}s，仍在允许范围内"
        )
    return drift


def compose(
    assets: list[dict],
    weights: list[float],
    voice_path: Path,
    voice_duration: float,
    srt: Path | None,
    output: Path,
    cfg: Config,
    bgm: Path | None = None,
    bgm_volume: float | None = None,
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
    silent_duration = probe_duration(silent)
    try:
        validate_av_drift(silent_duration, voice_duration, cfg)
    except RuntimeError:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    bgm_file: Path | None = None
    if bgm is not None and Path(bgm).is_file():
        # 先按成片时长把 BGM 循环补齐/剪裁好，再和人声一起混
        bgm_file = prepare_bgm(Path(bgm), voice_duration, workdir / "bgm.wav")
    # 界面滑块优先，未传时回退 [bgm].volume 配置
    volume = (
        float(bgm_volume) if bgm_volume is not None
        else float(cfg.get("bgm", "volume", 0.25) or 0.25)
    )
    voiced = mux_audio(
        silent, voice_path, workdir / "voiced.mp4", voice_duration,
        bgm=bgm_file, bgm_volume=max(0.0, min(1.0, volume)),
    )

    burn = bool(cfg.get("video", "burn_subtitle", True))
    if srt and burn:
        final = burn_subtitles(voiced, srt, output, cfg)
    else:
        shutil.copy2(voiced, output)
        final = output

    shutil.rmtree(workdir, ignore_errors=True)
    logger.info(f"合成完成：{final.name}（{probe_duration(final):.1f}s）")
    return final
