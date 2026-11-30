"""离线视频客户端 CLI 入口。

用法：
  python main.py doctor                 # 环境体检
  python main.py setup-cosy             # 首次初始化 CosyVoice 运行环境（仅一次）
  python main.py generate "主题"        # 一键出片
  python main.py --mock generate "主题" # 离线占位模式（不依赖豆包/CosyVoice）
  python main.py script "主题"          # 只生成脚本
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

    # GUI 依赖
    deps = {}
    for mod in ("pyautogui", "pyperclip", "PIL", "streamlit"):
        try:
            __import__(mod)
            deps[mod] = True
        except ImportError:
            deps[mod] = False
    results.append(_check("GUI 依赖", all(deps.values()), ", ".join(f"{k}={'ok' if v else 'NO'}" for k, v in deps.items())))

    # 豆包
    from offline_client.doubao import DoubaoDesktop

    exe = DoubaoDesktop.find_executable(cfg)
    wins = DoubaoDesktop.find_windows()
    results.append(_check(
        "豆包客户端",
        True if exe and wins else (None if exe else False),
        f"安装={bool(exe)} 运行窗口={len(wins)}" + ("" if exe else "（D:\\Tools\\Doubao\\app\\Doubao.exe）"),
    ))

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
    pipeline = Pipeline(Config(), mock=args.mock)
    try:
        result = pipeline.run(args.topic, force=args.force)
    except Exception as e:
        logger.error(f"生成失败：{e}")
        return 1
    if args.json:
        import dataclasses

        print(json.dumps(dataclasses.asdict(result), ensure_ascii=False))
    else:
        print(f"\n标题：{result.title}")
        print(f"成片：{result.video}")
        print(f"时长：{result.duration}s / {result.shots} 镜头 / 耗时 {result.elapsed}s")
    return 0


def cmd_script(args: argparse.Namespace) -> int:
    pipeline = Pipeline(Config(), mock=args.mock)
    job = pipeline.job_dir(args.topic)
    job.mkdir(parents=True, exist_ok=True)
    try:
        script = pipeline.step_script(args.topic, job)
    except Exception as e:
        logger.error(f"脚本生成失败：{e}")
        return 1
    print(json.dumps(script, ensure_ascii=False, indent=2))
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
    p = argparse.ArgumentParser(description="离线视频客户端（豆包 GUI + CosyVoice + FFmpeg）")
    p.add_argument("--mock", action="store_true", help="离线占位模式，不调用豆包/CosyVoice")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="环境体检").set_defaults(func=cmd_doctor)
    sub.add_parser("setup-cosy", help="初始化 CosyVoice 运行环境（仅一次）").set_defaults(func=cmd_setup_cosy)

    g = sub.add_parser("generate", help="一键生成视频")
    g.add_argument("topic")
    g.add_argument("--force", action="store_true", help="忽略缓存重新生成")
    g.add_argument("--json", action="store_true")
    g.set_defaults(func=cmd_generate)

    s = sub.add_parser("script", help="只生成脚本")
    s.add_argument("topic")
    s.set_defaults(func=cmd_script)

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
