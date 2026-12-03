"""离线视频客户端 CLI 入口。

用法：
  python main.py doctor                 # 环境体检
  python main.py setup-cosy             # 首次初始化 CosyVoice 运行环境（仅一次）
  python main.py generate "主题"        # 一键出片
  python main.py --mock generate "主题" # 离线占位模式（不依赖豆包/CosyVoice）
  python main.py script "主题"          # 只生成脚本
  python main.py hot-topics             # 豆包联网发现热门选题
  python main.py normalize a.jpg b.mp4  # 本地素材统一裁剪、视频去音轨
  python main.py generate "主题" --assets a.jpg b.mp4  # 用本地素材出片
  python main.py tts-test "你好"        # 测试配音
  python main.py calibrate-image-download  # 校准豆包图片下载按钮坐标
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from loguru import logger

from offline_client.config import Config
from offline_client.pipeline import Pipeline
from offline_client.utils import atomic_write_text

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
    wins = DoubaoDesktop.find_windows(cfg)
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
    from offline_client.task import TaskCancelled, TaskController, TaskStopped

    pipeline = Pipeline(Config(), mock=args.mock)
    ctrl = TaskController()
    ctrl.begin(topic=args.topic)

    import signal

    def _on_interrupt(_signum, _frame) -> None:
        ctrl.cancel()

    previous = signal.signal(signal.SIGINT, _on_interrupt)
    try:
        result = pipeline.run(
            args.topic, force=args.force, local_files=args.assets or None,
            content_type=args.content_type,
            asset_keywords=args.keywords,
            speaker=args.speaker,
            bilingual=args.bilingual,
            speaker_en=args.speaker_en,
            controller=ctrl,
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


def cmd_calibrate_download(args: argparse.Namespace) -> int:
    """分别记录『图片中心』和『浮现后的下载按钮』两个坐标。"""
    import re
    import time

    from offline_client.doubao import BASE_H, BASE_W

    try:
        import pyautogui
    except ImportError:
        logger.error("缺少 pyautogui，请在 .venv-cosy 执行：python -m pip install pyautogui")
        return 1

    screen_w, screen_h = pyautogui.size()
    print("请先在豆包里生成一张图，让图片下方出现圆形下载按钮。")
    print("注意：只在对话里的小图上悬停，不要点开预览大图，也不要点击鼠标。")

    def countdown(label: str, seconds: int = 6) -> tuple[int, int]:
        print(f"\n{label}")
        for i in range(seconds, 0, -1):
            print(f"  {i} 秒后记录……", end="\r", flush=True)
            time.sleep(1)
        pos = pyautogui.position()
        print(f"\n  实际屏幕坐标：{pos}")
        return int(pos.x), int(pos.y)

    ax, ay = countdown("第一步：把鼠标移到【图片正中间】，停留到下载按钮浮现")
    bx, by = countdown("第二步：保持按钮可见，把鼠标移到【圆形下载按钮】正中间")

    # 配置存的是 1920x1080 基准坐标，校准记录的是实际屏幕坐标，需要反算回基准
    pairs = (
        ("image_hover", (ax, ay)),
        ("image_download", (bx, by)),
    )
    base_pairs = [
        (key, int(round(x * BASE_W / screen_w)), int(round(y * BASE_H / screen_h)))
        for key, (x, y) in pairs
    ]

    cfg_path = Path(__file__).resolve().parent / "config.toml"
    text = cfg_path.read_text(encoding="utf-8")
    found = False
    for key, x, y in base_pairs:
        pattern = re.compile(rf"^{key}\s*=\s*\[[^\]]*\]", re.M)
        if pattern.search(text):
            text = pattern.sub(f"{key} = [{x}, {y}]", text, count=1)
            found = True
        else:
            logger.warning(f"config.toml 缺少 {key}，请手动添加")
    if not found:
        return 1
    atomic_write_text(cfg_path, text)
    print(f"\n屏幕实际分辨率：{screen_w}x{screen_h}")
    for key, x, y in base_pairs:
        print(f"  {key} = [{x}, {y}]")

    # 回到图片中心让按钮浮现，截图并标出两个记录点，方便用户核对
    try:
        from PIL import ImageDraw, ImageGrab

        pyautogui.moveTo(ax, ay, duration=0.4)
        time.sleep(2.0)
        shot = ImageGrab.grab()
        draw = ImageDraw.Draw(shot)
        draw.ellipse((ax - 14, ay - 14, ax + 14, ay + 14), outline="green", width=3)
        draw.ellipse((bx - 14, by - 14, bx + 14, by + 14), outline="red", width=3)
        check_path = Config().path_for("cache", "calibration_check.png")
        shot.save(check_path)
        print(f"核对截图（绿圈=图片中心，红圈=下载按钮）：{check_path}")
    except Exception as exc:
        logger.debug(f"校准截图生成失败（不影响配置）：{exc}")

    logger.success(
        f"已写入 {cfg_path}（已换算为 1920x1080 基准坐标），重启界面后生效。"
    )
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


def cmd_hot_topics(args: argparse.Namespace) -> int:
    from offline_client.hot_topics import HotTopicService
    from offline_client.task import TaskCancelled, TaskController, TaskStopped

    cfg = Config()
    ctrl = TaskController()
    ctrl.begin(topic=args.category or "热门选题")

    import signal

    def _on_interrupt(_signum, _frame) -> None:
        ctrl.cancel()

    previous = signal.signal(signal.SIGINT, _on_interrupt)
    try:
        result = HotTopicService(cfg, mock=args.mock).discover(
            args.category, count=args.count,
            lookback_days=args.days, wait_seconds=args.wait,
            controller=ctrl,
        )
    except (TaskCancelled, TaskStopped) as exc:
        logger.warning(f"热门选题发现已中断：{exc}")
        return 130
    except Exception as e:
        logger.error(f"热门选题发现失败：{e}")
        return 1
    finally:
        signal.signal(signal.SIGINT, previous)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"\n来源：{result['data_source']} · 方向：{result['category']}")
        for i, item in enumerate(result["topics"], 1):
            print(f"{i}. {item['title']}")
            if item.get("description"):
                print(f"   {item['description']}")
        print(f"缓存：{cfg.path_for('cache', 'hot_topics.json')}")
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
    sub.add_parser(
        "calibrate-image-download", help="校准豆包图片下载按钮坐标（鼠标悬停 8 秒）"
    ).set_defaults(func=cmd_calibrate_download)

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
    g.add_argument("--json", action="store_true")
    g.set_defaults(func=cmd_generate)

    n = sub.add_parser("normalize", help="把本地图片/视频统一裁剪并去除视频原音轨")
    n.add_argument("files", nargs="+", help="本地素材文件，可多个")
    n.add_argument("--out", default="", help="输出目录，默认 storage/assets/normalized")
    n.set_defaults(func=cmd_normalize)

    s = sub.add_parser("script", help="只生成脚本")
    s.add_argument("topic")
    s.set_defaults(func=cmd_script)

    h = sub.add_parser("hot-topics", help="让豆包联网发现热门选题")
    h.add_argument("--category", default="", help="内容方向，默认读 [hot].category")
    h.add_argument("--count", type=int, default=0, help="选题条数，默认读 [hot].plan_count")
    h.add_argument("--days", type=int, default=0, help="近 N 天，默认读 [hot].lookback_days")
    h.add_argument("--wait", type=float, default=0, help="等待豆包回复秒数，默认读 [hot].wait_seconds")
    h.add_argument("--json", action="store_true")
    h.set_defaults(func=cmd_hot_topics)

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
