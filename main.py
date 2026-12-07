"""离线视频客户端 CLI 入口。

用法：
  python main.py doctor                 # 环境体检
  python main.py setup-cosy             # 首次初始化 CosyVoice 运行环境（仅一次）
  python main.py generate "主题"        # 一键出片
  python main.py --mock generate "主题" # 离线占位模式（不依赖语音服务）
  python main.py script "主题"          # 打印给 AI 的提示词（复制到任意 AI 客户端）
  python main.py ingest "主题" --reply 回复.txt   # 把 AI 回复粘回来，存成脚本
  python main.py topics "宠物"          # 打印热门选题提示词
  python main.py normalize a.jpg b.mp4  # 本地素材统一裁剪、视频去音轨
  python main.py generate "主题" --assets a.jpg b.mp4 --script 脚本.json
  python main.py tts-test "你好"        # 测试配音
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from loguru import logger

from offline_client.config import Config
from offline_client.pipeline import Pipeline

ROOT = Path(__file__).resolve().parent


def _check(label: str, ok: bool | None, detail: str = "") -> tuple[bool | None, str]:
    mark = "OK  " if ok else ("WARN" if ok is None else "FAIL")
    return ok, f"[{mark}] {label:<20} {detail}"


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = Config()
    results: list[tuple[bool | None, str]] = []
    results.append(_check("配置文件", True, str(cfg.path)))

    # Python / FFmpeg
    try:
        from offline_client.config import ffmpeg_exe

        import subprocess

        exe = ffmpeg_exe()
        p = subprocess.run([exe, "-version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15)
        results.append(_check("FFmpeg", p.returncode == 0, exe))
    except Exception as e:
        results.append(_check("FFmpeg", False, str(e)))

    # 基础依赖
    deps = {}
    for mod in ("PIL", "streamlit"):
        try:
            __import__(mod)
            deps[mod] = True
        except ImportError:
            deps[mod] = False
    results.append(_check("基础依赖", all(deps.values()), ", ".join(f"{k}={'ok' if v else 'NO'}" for k, v in deps.items())))
    results.append(_check("AI 客户端", True, "任意 AI 客户端均可，手动复制提示词 / 粘贴回复"))

    # CosyVoice（只检查，不自动拉起，避免体检时加载 9GB 模型）
    from offline_client.cosyvoice_service import CosyVoiceService

    ok, msg = CosyVoiceService(cfg).status()
    results.append(_check("CosyVoice", ok if ok else None, msg))

    print("\n环境体检\n" + "-" * 72)
    for _, line in results:
        print(" " + line)
    print("-" * 72)
    if any(r[0] is False for r in results):
        logger.error("有 FAIL 项，请处理后重新体检")
        return 1
    logger.success("核心环境就绪，可以生成视频")
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    from offline_client.task import TaskCancelled, TaskController, TaskStopped

    pipeline = Pipeline(Config(), mock=args.mock)
    ctrl = TaskController()
    ctrl.begin(topic=args.topic)

    import signal

    def _on_interrupt(_signum, _frame) -> None:
        ctrl.cancel()

    previous = signal.signal(signal.SIGINT, _on_interrupt)
    script_data = None
    if args.script:
        import json as _json
        from pathlib import Path as _Path
        script_data = _json.loads(_Path(args.script).expanduser().read_text(encoding="utf-8"))
    video_targets = None
    if args.mode == "video" and args.assets:
        from offline_client.media import probe_video_seconds
        video_targets = [s for s in probe_video_seconds(args.assets) if s] or None
    try:
        result = pipeline.run(
            args.topic, force=args.force, local_files=args.assets or None,
            content_type=args.content_type,
            asset_keywords=args.keywords,
            speaker=args.speaker,
            bilingual=args.bilingual,
            speaker_en=args.speaker_en,
            controller=ctrl,
            script_data=script_data,
            mode=args.mode, video_targets=video_targets,
        )
    except (TaskCancelled, TaskStopped) as exc:
        logger.warning(f"生成已中断（步骤 {ctrl.status.step}/{ctrl.status.total_steps}）：{exc}")
        return 130
    except Exception as e:
        logger.error(f"生成失败：{e}")
        return 1
    finally:
        signal.signal(signal.SIGINT, previous)
    if args.json:
        import dataclasses

        print(json.dumps(dataclasses.asdict(result), ensure_ascii=False))
    else:
        print(f"\n标题：{result.title}")
        print(f"成片：{result.video}")
        if result.video_en:
            print(f"英文版：{result.video_en}（{result.duration_en}s）")
        if result.engine.get("english_warning"):
            print(f"英文版提示：{result.engine['english_warning']}")
        print(f"时长：{result.duration}s / {result.shots} 镜头 / 耗时 {result.elapsed}s")
    return 0


def cmd_script(args: argparse.Namespace) -> int:
    """打印给 AI 的提示词——复制到任意 AI 客户端，再把回复粘回来。"""
    from offline_client.assistant import script_prompt
    from offline_client.content_types import resolve as resolve_content_type
    from offline_client.media import probe_video_seconds

    cfg = Config()
    plan = resolve_content_type(cfg, override=args.content_type)
    per_shot = None
    if args.videos:
        per_shot = [s for s in probe_video_seconds(args.videos) if s] or None
        plan = dict(plan)
        plan["shots"] = len(per_shot)
    print(script_prompt(
        args.topic,
        content_type=str(plan.get("label") or ""),
        logic=str(plan.get("logic") or ""),
        style=str(cfg.get("script", "style", "") or ""),
        duration=int(plan.get("duration") or 50),
        shots=int(plan.get("shots") or 6),
        context=args.context,
        asset_keywords=args.keywords,
        per_shot_seconds=per_shot,
    ))
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    """把 AI 回复解析成脚本，写入对应任务的 script.json。"""
    from offline_client.assistant import (
        ReplyError, extract_json, friendly_error, looks_like_zh_script,
    )
    from offline_client.pipeline import Pipeline
    from offline_client.utils import write_json_atomic

    reply = Path(args.reply).read_text(encoding="utf-8") if args.reply else args.text
    if not reply:
        logger.error("请用 --reply 指定回复文件，或用 --text 直接给回复内容")
        return 1
    try:
        data = extract_json(reply, validator=looks_like_zh_script)
    except (ValueError, ReplyError) as exc:
        logger.error(friendly_error(exc))
        return 1
    cfg = Config()
    pipeline = Pipeline(cfg, mock=True)
    job = pipeline.job_dir(args.topic)
    job.mkdir(parents=True, exist_ok=True)
    script = pipeline.step_script(args.topic, job, script_data=data)
    write_json_atomic(job / "script.json", script)
    print(f"脚本已保存到：{job / 'script.json'}")
    return 0


def cmd_normalize(args: argparse.Namespace) -> int:
    from offline_client.media import normalize_files

    cfg = Config()
    out = Path(args.out).expanduser() if args.out else cfg.path_for("assets", "normalized")
    try:
        assets = normalize_files(args.files, cfg, out)
    except Exception as e:
        logger.error(f"素材统一化失败：{e}")
        return 1
    print(json.dumps(assets, ensure_ascii=False, indent=2))
    return 0


def cmd_topics(args: argparse.Namespace) -> int:
    """打印选题提示词——复制到任意 AI 客户端，回复用 ingest 存回来。"""
    from offline_client.hot_topics import HotTopicService

    cfg = Config()
    service = HotTopicService(cfg)
    print(service.prompt(
        args.category, count=args.count or None, lookback_days=args.days or None,
    ))
    return 0


def cmd_tts(args: argparse.Namespace) -> int:
    from offline_client.cosyvoice_service import CosyVoiceService
    from offline_client.tts import CosyVoiceClient

    cfg = Config()
    if not args.mock:
        ok, msg = CosyVoiceService(cfg).ensure_started()
        if not ok:
            logger.error(msg)
            return 1
    client = CosyVoiceClient(cfg, mock=args.mock)
    out = cfg.path_for("audio", "tts-test.wav")
    try:
        result = client.synthesize(args.text, out, mock=args.mock)
    except Exception as e:
        logger.error(f"配音失败：{e}")
        return 1
    print(json.dumps({
        "audio": str(result.audio_path),
        "duration": round(result.duration, 2),
        "sentences": len(result.segments),
        "engine": result.engine,
    }, ensure_ascii=False))
    return 0


def cmd_setup_cosy(args: argparse.Namespace) -> int:
    from offline_client.cosyvoice_service import CosyVoiceService

    ok, msg = CosyVoiceService(Config()).setup_environment()
    print(msg)
    if ok:
        logger.success("CosyVoice 运行环境就绪")
        return 0
    logger.error("CosyVoice 运行环境初始化失败")
    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="离线视频客户端（手动桥接 AI 文案 + CosyVoice + FFmpeg）")
    p.add_argument("--mock", action="store_true", help="离线占位模式，不调用语音服务")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="环境体检").set_defaults(func=cmd_doctor)
    sub.add_parser("setup-cosy", help="初始化 CosyVoice 运行环境（仅一次）").set_defaults(func=cmd_setup_cosy)

    g = sub.add_parser("generate", help="一键生成视频")
    g.add_argument("topic")
    g.add_argument("--force", action="store_true", help="忽略缓存重新生成")
    g.add_argument("--assets", nargs="+", default=[], help="手动选择本地图片/视频，统一化后使用")
    g.add_argument("--content-type", default="", help="内容类型：talk/tutorial/story/review/pet/knowledge/sales")
    g.add_argument("--keywords", default="", help="选题素材关键词（英文空格分隔），用于约束分镜素材")
    g.add_argument("--speaker", default="", help="配音音色，如 中文女/中文男；默认读 [cosyvoice].speaker")
    g.add_argument("--bilingual", dest="bilingual", action="store_true", default=None,
                   help="同时生成中英两份视频（覆盖 [pipeline].with_english）")
    g.add_argument("--no-bilingual", dest="bilingual", action="store_false",
                   help="只生成中文版视频")
    g.add_argument("--speaker-en", default="", help="英文版配音音色，默认读 [cosyvoice].speaker_en")
    g.add_argument("--script", default="", help="手动桥接的脚本 JSON 文件（由 ingest 命令产出）")
    g.add_argument("--mode", choices=["text", "video"], default="text",
                   help="text=模式 A 一句话出片；video=模式 B 视频定节奏（配音不变速）")
    g.add_argument("--json", action="store_true")
    g.set_defaults(func=cmd_generate)

    n = sub.add_parser("normalize", help="把本地图片/视频统一裁剪并去除视频原音轨")
    n.add_argument("files", nargs="+", help="本地素材文件，可多个")
    n.add_argument("--out", default="", help="输出目录，默认 storage/assets/normalized")
    n.set_defaults(func=cmd_normalize)

    s = sub.add_parser("script", help="打印给 AI 的脚本提示词")
    s.add_argument("topic")
    s.add_argument("--content-type", default="", help="内容类型：talk/tutorial/story/review/pet/knowledge/sales")
    s.add_argument("--context", default="", help="补充背景")
    s.add_argument("--keywords", default="", help="素材关键词（英文空格分隔）")
    s.add_argument("--videos", nargs="+", default=[],
                   help="模式 B：本地视频文件，按每段真实时长给字数约束")
    s.set_defaults(func=cmd_script)

    i = sub.add_parser("ingest", help="把 AI 回复存成脚本")
    i.add_argument("topic")
    i.add_argument("--reply", default="", help="AI 回复文本文件（.txt/.json/.md）")
    i.add_argument("--text", default="", help="直接给 AI 回复内容")
    i.set_defaults(func=cmd_ingest)

    h = sub.add_parser("topics", help="打印热门选题提示词")
    h.add_argument("category", nargs="?", default="", help="内容方向，默认读 [hot].category")
    h.add_argument("--count", type=int, default=0, help="选题条数，默认读 [hot].plan_count")
    h.add_argument("--days", type=int, default=0, help="近 N 天，默认读 [hot].lookback_days")
    h.set_defaults(func=cmd_topics)

    h2 = sub.add_parser("hot-topics", help="兼容旧命令，等同 topics")
    h2.add_argument("category", nargs="?", default="")
    h2.add_argument("--count", type=int, default=0)
    h2.add_argument("--days", type=int, default=0)
    h2.set_defaults(func=cmd_topics)

    t = sub.add_parser("tts-test", help="测试配音")
    t.add_argument("text")
    t.set_defaults(func=cmd_tts)
    return p


def main() -> int:
    sys.path.insert(0, str(ROOT))
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
