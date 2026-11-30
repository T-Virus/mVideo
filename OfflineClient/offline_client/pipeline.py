"""编排器：主题 → 脚本 → 素材 → 配音 → 字幕 → 成片。

每个阶段的产物落在 storage/jobs/<job_id>/，重复调用同一主题会命中缓存（断点续跑）。
mock 模式用占位素材和静音配音跑通全链路，不依赖豆包/CosyVoice。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from . import compose, subtitle
from .config import Config
from .cosyvoice_service import CosyVoiceService
from .doubao import DoubaoDesktop, extract_json, looks_like_result
from .tts import CosyVoiceClient
from .utils import probe_duration, slug, stable_id

Progress = Callable[[int, int, str], None]

SCRIPT_PROMPT = """你是短视频脚本编剧。基于给定主题创作一条口播脚本。
主题：{topic}
风格：{style}
目标口播时长：约 {duration} 秒

严格输出 JSON，不要输出任何其他文字、不要 markdown 代码块：
{{
  "script": "完整口播文案（约 {chars} 字，口语化、有节奏感）",
  "storyboard": [
    {{
      "scene": 1,
      "shot": "特写/中景/全景/俯拍/推近/拉远",
      "description": "具体画面内容，视觉化、可拍摄",
      "asset_keyword": "2-4 个英文检索词，空格分隔",
      "caption": "该镜头对应的口播短句"
    }}
  ],
  "title": "视频标题",
  "hashtags": ["#标签1", "#标签2"]
}}

storyboard 必须包含 {shots} 个镜头，按口播顺序推进、覆盖整条内容。
只输出 JSON。"""


@dataclass
class Result:
    job_id: str
    topic: str
    title: str
    video: str
    srt: str
    script: str
    duration: float
    shots: int
    elapsed: float
    engine: dict = field(default_factory=dict)


class Pipeline:
    def __init__(self, config: Config, *, mock: bool = False) -> None:
        self.cfg = config
        self.mock = mock
        self.cfg.ensure_dirs()
        self.doubao = DoubaoDesktop(config, mock=mock)
        self.tts = CosyVoiceClient(config, mock=mock)
        self.tts_service = CosyVoiceService(config)

    @staticmethod
    def _slug(text: str, limit: int = 24) -> str:
        return slug(text, limit)

    def job_dir(self, topic: str) -> Path:
        jid = f"{stable_id(topic)}_{self._slug(topic)}"
        return self.cfg.path_for("jobs", jid)

    # ------------------------------------------------ 步骤
    def step_script(self, topic: str, job: Path, progress: Progress | None = None) -> dict[str, Any]:
        cache = job / "script.json"
        if cache.is_file():
            logger.info("[1/5] 复用已有脚本")
            return json.loads(cache.read_text(encoding="utf-8"))
        logger.info("[1/5] 脚本层：生成分镜脚本")
        progress and progress(1, 5, "生成脚本")
        duration = int(self.cfg.get("script", "duration_seconds", 45))
        shots_n = int(self.cfg.get("script", "shot_count", 6))
        style = str(self.cfg.get("script", "style", "科普短视频"))
        if self.mock:
            data = self._mock_script(topic, shots_n)
        else:
            prompt = SCRIPT_PROMPT.format(
                topic=topic, style=style, duration=duration,
                chars=duration * 4, shots=shots_n,
            )
            data = self.doubao.generate_script(prompt)
        data = self._normalize_script(data, topic, duration, shots_n)
        cache.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data

    @staticmethod
    def _mock_script(topic: str, shots: int) -> dict[str, Any]:
        sentences = [
            f"你有没有想过，{topic}这件事，其实背后藏着不少有意思的细节。",
            "很多人第一反应是凭经验判断，但真正的原因往往没那么直观。",
            "我们先从最常见的场景说起，你会发现它每天都在影响我们的选择。",
            "第二个关键点更反直觉，大多数人的理解和事实正好相反。",
            "理解这两点之后，很多原来的困惑就都有了答案。",
            "下次再遇到类似情况，不妨换个角度看看，也许会有新的发现。",
        ]
        content = "".join(sentences)
        return {
            "script": content,
            "storyboard": [
                {
                    "scene": i + 1,
                    "shot": ["特写", "中景", "全景", "俯拍", "推近", "拉远"][i % 6],
                    "description": s,
                    "asset_keyword": "cat box" if i % 2 else "nature light",
                    "caption": s,
                }
                for i, s in enumerate(sentences[:shots])
            ],
            "title": f"{topic}｜60秒看懂",
            "hashtags": ["#" + topic[:8], "#科普"],
        }

    @staticmethod
    def _normalize_script(data: dict, topic: str, duration: int, shots_n: int) -> dict[str, Any]:
        """兼容豆包常见的字段别名，并补足/裁剪分镜。"""
        content = str(
            data.get("script") or data.get("content")
            or data.get("voiceover") or data.get("text") or ""
        ).strip()
        if not content:
            raise RuntimeError("脚本正文为空")
        raw = data.get("storyboard")
        if not isinstance(raw, list):
            raw = []
        items: list[dict[str, Any]] = []
        for i, r in enumerate(raw, 1):
            if not isinstance(r, dict):
                continue
            desc = str(r.get("description") or r.get("visual") or r.get("shot_desc") or "").strip()
            if not desc:
                continue
            items.append({
                "scene": str(r.get("scene") or i),
                "shot": str(r.get("shot") or r.get("camera") or "中景"),
                "description": desc,
                "asset_keyword": str(r.get("asset_keyword") or r.get("keyword") or ""),
                "caption": str(r.get("caption") or r.get("voiceover") or desc),
            })
        if len(items) < 3:
            parts = re.split(r"[。！？；\n]", content)
            for i, p in enumerate(parts):
                p = p.strip()
                if p and len(items) < shots_n:
                    items.append({
                        "scene": str(len(items) + 1), "shot": "中景",
                        "description": p, "asset_keyword": "", "caption": p,
                    })
        return {
            "title": str(data.get("title") or topic).strip(),
            "script": content,
            "storyboard": items[:max(shots_n, 3)],
            "hashtags": data.get("hashtags") if isinstance(data.get("hashtags"), list) else [],
        }

    def step_assets(
        self, script: dict, job: Path, progress: Progress | None = None
    ) -> list[dict[str, Any]]:
        cache = job / "assets.json"
        if cache.is_file():
            assets = json.loads(cache.read_text(encoding="utf-8"))
            if assets and all(Path(a["path"]).is_file() for a in assets):
                logger.info(f"[2/5] 复用已有素材（{len(assets)} 个）")
                return assets
        logger.info("[2/5] 视觉层：准备素材")
        progress and progress(2, 5, "准备素材")
        source = str(self.cfg.get("pipeline", "asset_source", "auto") or "auto")
        assets: list[dict[str, Any]] = []

        if source in ("doubao", "auto") and not self.mock:
            try:
                assets = self.doubao.generate_for_shots(
                    script["storyboard"],
                    progress=lambda i, n, msg: progress and progress(2, 5, msg),
                )
            except Exception as exc:
                if source == "doubao":
                    raise
                logger.warning(f"豆包素材失败，回退本地素材库：{exc}")
        if not assets:
            assets = self._local_assets(script["storyboard"])
        if not assets:
            raise RuntimeError(
                "没有可用素材。请先让豆包生成图片，或往 storage/assets 放几张图片，"
                "也可用 --mock 跑通链路。"
            )
        cache.write_text(json.dumps(assets, ensure_ascii=False, indent=2), encoding="utf-8")
        return assets

    def _local_assets(self, storyboard: list[dict]) -> list[dict[str, Any]]:
        custom = str(self.cfg.get("pipeline", "local_asset_dir", "") or "").strip()
        root = Path(custom).expanduser() if custom else self.cfg.path_for("assets")
        if not root.is_dir():
            return []
        exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".mp4"}
        files = sorted(p for p in root.rglob("*") if p.suffix.lower() in exts)
        if self.mock:
            # mock：生成占位渐变图，保证合成链路可验证（不依赖真实素材）
            from PIL import Image, ImageDraw

            out_dir = self.cfg.path_for("assets", "mock")
            out_dir.mkdir(parents=True, exist_ok=True)
            files = []
            colors = [(36, 52, 92), (52, 36, 92), (36, 92, 71), (92, 63, 36)]
            for i in range(max(3, len(storyboard))):
                img = Image.new("RGB", (720, 1280), colors[i % len(colors)])
                d = ImageDraw.Draw(img)
                d.ellipse((120, 300, 600, 780), fill=colors[(i + 1) % len(colors)])
                p = out_dir / f"placeholder_{i:02d}.png"
                img.save(p)
                files.append(p)
        if not files:
            return []
        assets = []
        for i, shot in enumerate(storyboard):
            p = files[i % len(files)]
            assets.append({
                "path": str(p),
                "category": p.parent.name,
                "description": shot.get("description", ""),
                "source": "mock" if self.mock else "local",
            })
        return assets

    def step_voice(self, script: dict, job: Path, progress: Progress | None = None):
        cache = job / "voice.wav"
        meta = job / "voice.json"
        if cache.is_file() and meta.is_file():
            logger.info("[3/5] 复用已有配音")
            from .tts import Segment, TTSResult

            d = json.loads(meta.read_text(encoding="utf-8"))
            return TTSResult(
                audio_path=cache, duration=float(d["duration"]),
                segments=[Segment(**s) for s in d["segments"]], engine=d.get("engine", ""),
            )
        logger.info("[3/5] 听觉层：生成配音")
        progress and progress(3, 5, "生成配音")
        if not self.mock:
            def tts_progress(msg: str) -> None:
                if progress:
                    progress(3, 5, msg)

            ok, msg = self.tts_service.ensure_started(progress=tts_progress)
            if not ok:
                raise RuntimeError(msg)
        voice = self.tts.synthesize(script["script"], cache, mock=self.mock)
        meta.write_text(
            json.dumps({
                "duration": voice.duration,
                "segments": [asdict(s) for s in voice.segments],
                "engine": voice.engine,
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return voice

    def step_subtitle(self, voice, job: Path, progress: Progress | None = None) -> Path:
        out = job / "subtitle.srt"
        logger.info("[4/5] 字幕层：生成 SRT")
        progress and progress(4, 5, "生成字幕")
        return subtitle.build_srt(voice.segments, out)

    def step_compose(
        self, assets: list[dict], script: dict, voice, srt: Path, topic: str,
        progress: Progress | None = None,
    ) -> Path:
        out = self.cfg.path_for("output", f"{self._slug(topic)}.mp4")
        if out.is_file() and out.stat().st_size > 10_000:
            logger.info(f"[5/5] 复用已有成片 {out.name}")
            return out
        logger.info("[5/5] 合成层：FFmpeg 拼装")
        progress and progress(5, 5, "合成视频")
        # 镜头权重：按分镜描述的关键词，给每个素材匹配对应分镜的顺序权重
        weights: list[float] = []
        shots = script.get("storyboard", [])
        for i in range(len(assets)):
            if i < len(shots):
                d = str(shots[i].get("description") or "")
                weights.append(max(1.0, len(d) / 12.0))
            else:
                weights.append(1.0)
        return compose.compose(assets, weights, voice.audio_path, voice.duration, srt, out, self.cfg)

    # ------------------------------------------------ 主入口
    def run(self, topic: str, progress: Progress | None = None, *, force: bool = False) -> Result:
        started = time.time()
        job = self.job_dir(topic)
        job.mkdir(parents=True, exist_ok=True)
        if force:
            for f in ("script.json", "assets.json", "voice.wav", "voice.json", "subtitle.srt"):
                (job / f).unlink(missing_ok=True)
            out = self.cfg.path_for("output", f"{self._slug(topic)}.mp4")
            out.unlink(missing_ok=True)
        script = self.step_script(topic, job, progress)
        assets = self.step_assets(script, job, progress)
        voice = self.step_voice(script, job, progress)
        srt = self.step_subtitle(voice, job, progress)
        video = self.step_compose(assets, script, voice, srt, topic, progress)
        return Result(
            job_id=job.name,
            topic=topic,
            title=script.get("title", topic),
            video=str(video),
            srt=str(srt),
            script=str(job / "script.json"),
            duration=round(probe_duration(video), 2),
            shots=len(assets),
            elapsed=round(time.time() - started, 1),
            engine={
                "script": "mock" if self.mock else "doubao-desktop",
                "assets": "mock" if self.mock else str(self.cfg.get("pipeline", "asset_source", "auto")),
                "tts": voice.engine,
            },
        )
