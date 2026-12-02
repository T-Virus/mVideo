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
from .content_types import resolve as resolve_content_type, script_chars
from .cosyvoice_service import CosyVoiceService
from .doubao import DoubaoDesktop, extract_json, has_template_markers, looks_like_result
from .media import cleanup_normalized, files_signature, normalize_files
from .task import TaskCancelled, TaskController, TaskStopped
from .tts import CosyVoiceClient
from .utils import probe_duration, slug, stable_id

Progress = Callable[[int, int, str], None]

SCRIPT_PROMPT = """你是短视频编剧。针对下面主题写一条能直接口播的中文竖屏短视频脚本。
主题：{topic}
内容类型：{content_type}（{logic}）
风格：{style}
全片口播字数：约 {chars} 字
分镜数量：必须正好 {shots} 个，scene 从 1 连续编号
每个分镜口播：约 {per_shot} 字，对应约 {seconds} 秒画面
选题素材关键词：{asset_keywords}
补充背景：{context}

写作要求（违反即任务失败）：
- 必须围绕「主题」本身展开，不得改写成别的选题；上面的主题就是唯一标题来源；
- script 是完整口播正文，内容必须紧扣主题，写出真实、具体的信息和例子，不要写任何说明文字；
- storyboard 每个镜头都要有具体画面描述和该镜头的口播短句，短句按顺序连起来就是 script；
- asset_keyword 必须优先使用「选题素材关键词」里的词，再根据镜头微调，共 2-4 个英文词空格分隔；
- 每个镜头的主体、场景必须与主题一致，不要出现主题里没有的主体（例如主题是猫就不要变成狗）；
- shot 只能填写：特写、中景、全景、俯拍、推近、拉远 之一；
- title 必须体现主题中的核心对象和问题，不要写「视频标题」这类占位文字；hashtags 是 2-3 个与内容相关的话题标签。

只输出一个 JSON 对象，键名固定，值为你创作的真实内容。
不要复述上面的要求，不要 markdown 代码块，不要留空值：
{{"script":"","storyboard":[{{"scene":1,"shot":"","description":"","asset_keyword":"","caption":""}}],"title":"","hashtags":[]}}"""

LOCALIZE_PROMPT = """Rewrite the following Chinese short-video script into natural, idiomatic English
for an English-speaking audience. Do NOT translate word by word; localize the expression
while keeping exactly the same facts, structure and number of shots.
The English voiceover should be about {chars} characters total (roughly {seconds} seconds when
spoken), so the video duration matches the target; keep each shot's caption proportionate.
Keep the same visual descriptions and asset_keyword for each shot; rewrite only the
voiceover text (script, caption) and the title/hashtags in English.
Do not invent new facts. Output ONLY one JSON object with the same keys:
{{"script":"","storyboard":[{{"scene":1,"shot":"","description":"","asset_keyword":"","caption":""}}],"title":"","hashtags":[]}}

Chinese script JSON:
{script_json}"""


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
    bilingual: bool = False
    video_en: str = ""
    srt_en: str = ""
    duration_en: float = 0.0


class Pipeline:
    def __init__(self, config: Config, *, mock: bool = False) -> None:
        self.cfg = config
        self.mock = mock
        self.asset_warning = ""
        self.english_fallback = False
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
    def step_script(
        self, topic: str, job: Path, progress: Progress | None = None,
        context: str = "", plan: dict[str, Any] | None = None,
        asset_keywords: str = "",
    ) -> dict[str, Any]:
        cache = job / "script.json"
        if cache.is_file():
            cached = json.loads(cache.read_text(encoding="utf-8"))
            relevance = self._topic_relevance(topic, cached)
            cached_chars = int(cached.get("target_chars") or 0)
            want_chars = script_chars(int(plan["duration"]) if plan else int(self.cfg.get("script", "duration_seconds", 0) or 0) or 50, "zh")
            length_ok = not cached_chars or abs(cached_chars - want_chars) <= max(20, want_chars * 0.15)
            if self._valid_script(cached) and relevance >= 0.34 and length_ok:
                logger.info(f"[1/5] 复用已有脚本（主题契合度 {relevance:.0%}）")
                return cached
            reason = "主题不符" if relevance < 0.34 else ("字数与目标时长不符" if not length_ok else "无效")
            logger.warning(f"[1/5] 缓存脚本{reason}（{cached_chars}→{want_chars}字），重新生成")
            cache.unlink(missing_ok=True)
        logger.info("[1/5] 脚本层：生成分镜脚本")
        progress and progress(1, 5, "生成脚本")
        plan = plan or resolve_content_type(self.cfg)
        duration, shots_n = int(plan["duration"]), int(plan["shots"])
        chars = script_chars(duration, "zh")
        style = str(self.cfg.get("script", "style", "科普短视频"))
        data: dict[str, Any] = {}
        for attempt in range(1, 3 if not self.mock else 2):
            if self.mock:
                data = self._mock_script(topic, shots_n)
            else:
                prompt = SCRIPT_PROMPT.format(
                    topic=topic, style=style, duration=duration,
                    content_type=plan["label"], logic=plan["logic"],
                    chars=chars, shots=shots_n,
                    per_shot=max(8, int(chars / shots_n)),
                    seconds=round(duration / shots_n, 1),
                    context=str(context or "").strip() or "（无，按主题自由创作）",
                    asset_keywords=str(asset_keywords or "").strip() or "（未指定，按主题选择）",
                )
                if attempt > 1:
                    prompt += (
                        "\n\n重要：上一次输出偏离了给定主题。请严格围绕上面「主题」和"
                        "「选题素材关键词」重新创作，标题必须体现主题核心对象。"
                    )
                data = self.doubao.generate_script(prompt)
            data = self._normalize_script(data, topic, duration, shots_n)
            score = self._topic_relevance(topic, data)
            if score >= 0.34 or self.mock:
                break
            logger.warning(
                f"[1/5] 脚本与主题不符（覆盖率 {score:.0%}），第 {attempt} 次重新生成"
            )
        else:
            raise RuntimeError(
                f"豆包生成的脚本与主题「{topic}」不一致（连续 2 次）。"
                "请重试，或检查豆包是否把上一次对话内容复制了回来。"
            )
        data["topic"] = topic
        data["asset_keywords"] = str(asset_keywords or "").strip()
        data["target_chars"] = chars
        data["target_seconds"] = duration
        cache.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data

    @staticmethod
    def _valid_script(data: dict[str, Any]) -> bool:
        """缓存的脚本必须是真实内容，不能是 prompt 模板被原样返回。"""
        if not isinstance(data, dict) or not looks_like_result(data):
            return False
        return True

    @staticmethod
    def _count_srt_entries(srt: Path) -> int:
        try:
            lines = srt.read_text(encoding="utf-8").splitlines()
        except OSError:
            return 0
        return sum(1 for line in lines if "-->" in line)

    @staticmethod
    def _topic_relevance(topic: str, script: dict[str, Any]) -> float:
        """主题的字符 bigram 在正文/分镜/标题中的覆盖率，拦截跑偏。"""
        def bigrams(text: str) -> set[str]:
            chars = [c for c in str(text) if "\u4e00" <= c <= "\u9fff"]
            return {"".join(pair) for pair in zip(chars, chars[1:])}

        keys = bigrams(topic)
        if not keys:
            return 1.0
        text = " ".join([
            str(script.get("title") or ""),
            str(script.get("script") or ""),
            " ".join(str(s.get("description") or "") for s in script.get("storyboard", [])),
        ])
        return len(keys & bigrams(text)) / len(keys)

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
        if has_template_markers(content):
            raise RuntimeError(
                "豆包返回的是提示词模板占位文字，不是真实脚本。"
                "请重试；若持续出现，说明取回复时复制到了输入框内容，"
                "需核对 config.toml 的 [doubao.coords] 复制按钮坐标。"
            )
        raw = data.get("storyboard")
        if not isinstance(raw, list):
            raw = []
        items: list[dict[str, Any]] = []
        for i, r in enumerate(raw, 1):
            if not isinstance(r, dict):
                continue
            desc = str(r.get("description") or r.get("visual") or r.get("shot_desc") or "").strip()
            caption = str(r.get("caption") or r.get("voiceover") or desc).strip()
            if not desc or has_template_markers(desc) or has_template_markers(caption):
                continue
            items.append({
                "scene": str(r.get("scene") or i),
                "shot": str(r.get("shot") or r.get("camera") or "中景"),
                "description": desc,
                "asset_keyword": str(r.get("asset_keyword") or r.get("keyword") or ""),
                "caption": caption,
            })
        parts = [p.strip() for p in re.split(r"[。！？；\n]", content) if p.strip()]
        target_chars = max(8, int(duration * 4 / shots_n))
        while len(items) < shots_n:
            text = parts[len(items) % len(parts)] if parts else content
            items.append({
                "scene": str(len(items) + 1), "shot": "中景",
                "description": text, "asset_keyword": "", "caption": text,
            })
        items = items[:shots_n]
        seconds = round(duration / shots_n, 2)
        for i, item in enumerate(items, 1):
            item["scene"] = str(i)
            item["seconds"] = seconds
            caption = str(item.get("caption") or "").strip()
            if caption and len(caption) < target_chars * 0.6 and parts:
                better = max(parts, key=lambda p: abs(len(p) - target_chars))
                if len(better) > len(caption) and not has_template_markers(better):
                    item["caption"] = better
                    if item["description"] == caption:
                        item["description"] = better
        return {
            "title": str(data.get("title") or topic).strip(),
            "script": content,
            "storyboard": items,
            "hashtags": data.get("hashtags") if isinstance(data.get("hashtags"), list) else [],
        }

    @staticmethod
    def _fallback_localize(script: dict[str, Any]) -> dict[str, Any]:
        """豆包不可用时，用分镜关键词拼出可朗读的英文字幕，保证双语链路不中断。"""
        templates = (
            "Take a closer look at {kw}.",
            "Here is {kw} in action.",
            "Notice the details of {kw}.",
            "This is what {kw} looks like up close.",
            "Now let's focus on {kw}.",
            "See how {kw} changes the scene.",
        )
        storyboard: list[dict[str, Any]] = []
        lines: list[str] = []
        for i, shot in enumerate(script.get("storyboard", []), 1):
            keyword = str(shot.get("asset_keyword") or "").strip() or "the scene"
            caption = templates[(i - 1) % len(templates)].format(kw=keyword)
            lines.append(caption)
            storyboard.append({
                "scene": str(i), "shot": str(shot.get("shot") or "中景"),
                "description": str(shot.get("description") or ""),
                "asset_keyword": keyword, "caption": caption,
            })
        return {
            "title": "English Version - " + str(script.get("title") or "Video"),
            "script": " ".join(lines),
            "storyboard": storyboard,
            "hashtags": ["#shortvideo", "#english"],
        }

    def step_localize(self, script: dict, job: Path, progress: Progress | None = None) -> dict[str, Any]:
        """把中文脚本本地化为英文脚本（不是逐字翻译），复用同一批分镜和素材。"""
        shots_n = len(script.get("storyboard", []))
        cache = job / "script_en.json"
        if cache.is_file():
            try:
                cached = json.loads(cache.read_text(encoding="utf-8"))
                if (
                    self._valid_script(cached)
                    and len(cached.get("storyboard", [])) == shots_n
                    and self._english_ratio(cached) >= 0.7
                ):
                    logger.info("[1/5] 复用已有英文脚本")
                    return cached
                logger.warning("[1/5] 英文脚本缓存不是英文，重新生成")
            except (OSError, ValueError):
                pass
        logger.info("[1/5] 生成英文脚本（本地化改写）")
        if progress:
            progress(1, 5, "生成英文脚本")
        if self.mock:
            en = {
                "title": str(script.get("title") or "Why Cats Stare at Empty Corners"),
                "script": "Cats often stare at empty corners because they notice tiny movements and light changes that we miss.",
                "storyboard": [],
            }
            for i, shot in enumerate(script.get("storyboard", []), 1):
                en["storyboard"].append({
                    "scene": str(i), "shot": shot.get("shot", "中景"),
                    "description": shot.get("description", ""),
                    "asset_keyword": shot.get("asset_keyword", ""),
                    "caption": f"English voiceover for scene {i}.",
                })
        else:
            payload = {k: script.get(k) for k in ("title", "script", "storyboard", "hashtags")}
            target_seconds = int(script.get("target_seconds") or self.cfg.get("script", "duration_seconds", 0) or 50)
            prompt = LOCALIZE_PROMPT.format(
                script_json=json.dumps(payload, ensure_ascii=False),
                chars=script_chars(target_seconds, "en"),
                seconds=target_seconds,
            )
            base_wait = float(self.cfg.get("doubao", "script_wait_seconds", 30) or 30)
            en = None
            last_error = ""
            for attempt in range(1, 3):
                try:
                    # 英文回复通常比中文长，给豆包更充足的生成/取回时间
                    data = self.doubao.generate_script(prompt, wait_seconds=max(60.0, base_wait * 2))
                    candidate = self._normalize_script(
                        data, "English version of " + str(script.get("title") or "video"),
                        0, shots_n,
                    )
                    ratio = self._english_ratio(candidate)
                    if ratio >= 0.7:
                        en = candidate
                        break
                    last_error = f"豆包返回的是中文（英文占比 {ratio:.0%}）"
                    logger.warning(f"[1/5] 第 {attempt} 次本地化返回中文，重试")
                except Exception as exc:
                    last_error = str(exc)
                    logger.warning(f"[1/5] 第 {attempt} 次本地化失败：{exc}")
            if en is None:
                logger.warning(f"[1/5] 豆包英文脚本本地化失败（{last_error}），改用本地回退")
                self.english_fallback = True
                en = self._fallback_localize(script)
        for i, shot in enumerate(script.get("storyboard", []), 1):
            if i <= len(en.get("storyboard", [])):
                en["storyboard"][i - 1]["description"] = shot.get("description", "")
                en["storyboard"][i - 1]["asset_keyword"] = shot.get("asset_keyword", "")
                en["storyboard"][i - 1]["shot"] = shot.get("shot", "")
        en["topic"] = "en:" + str(script.get("topic") or "")
        cache.write_text(json.dumps(en, ensure_ascii=False, indent=2), encoding="utf-8")
        return en

    def step_assets(
        self, script: dict, job: Path, progress: Progress | None = None,
        local_files: list[str] | None = None,
        controller: TaskController | None = None,
    ) -> list[dict[str, Any]]:
        cache = job / "assets.json"
        meta = job / "assets.meta.json"
        signature = files_signature(local_files) if local_files else ""
        if cache.is_file():
            try:
                cached_sig = str(json.loads(meta.read_text(encoding="utf-8")).get("signature", "")) \
                    if meta.is_file() else ""
            except (OSError, ValueError):
                cached_sig = ""
            if (not local_files and not cached_sig) or (local_files and cached_sig == signature):
                assets = json.loads(cache.read_text(encoding="utf-8"))
                clean = self.mock or all(a.get("source") != "mock" for a in assets)
                if (clean and assets and all(Path(a["path"]).is_file() for a in assets)
                        and len(assets) == len(script.get("storyboard", []))):
                    logger.info(f"[2/5] 复用已有素材（{len(assets)} 个）")
                    return assets

        logger.info("[2/5] 视觉层：准备素材")
        progress and progress(2, 5, "准备素材")
        assets: list[dict[str, Any]] = []

        def asset_progress(i: int, n: int, msg: str) -> None:
            if controller:
                controller.note(f"准备素材 {i}/{n}：{msg}")
            if progress:
                progress(2, 5, msg)

        if local_files:
            norm_dir = job / "normalized"
            norm_dir.mkdir(parents=True, exist_ok=True)
            assets = normalize_files(
                local_files, self.cfg, norm_dir, progress=asset_progress,
            )
            cleanup_normalized(norm_dir, [a["path"] for a in assets])
            meta.write_text(
                json.dumps({"signature": signature, "source": "local-normalized"},
                           ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        else:
            source = str(self.cfg.get("pipeline", "asset_source", "auto") or "auto")
            if source in ("doubao", "auto") and not self.mock:
                try:
                    assets = self.doubao.generate_for_shots(
                        script["storyboard"], progress=asset_progress,
                    )
                except (TaskCancelled, TaskStopped):
                    raise
                except Exception as exc:
                    if source == "doubao":
                        raise
                    self.asset_warning = f"豆包素材失败，已回退本地素材：{exc}"
                    logger.warning(self.asset_warning)
            if not assets:
                assets = self._local_assets(script["storyboard"])
                if assets and self.asset_warning:
                    self.asset_warning += f"（本地素材 {len(assets)} 个，并非豆包生成）"
            meta.unlink(missing_ok=True)
        if not assets:
            raise RuntimeError(
                "没有可用素材。请选择本地图片/视频，或让豆包生成图片，或往 storage/assets 放几张图片，"
                "也可用 --mock 跑通链路。"
            )
        assets = self._align_assets(assets, script["storyboard"])
        cache.write_text(json.dumps(assets, ensure_ascii=False, indent=2), encoding="utf-8")
        return assets

    def _align_assets(
        self, assets: list[dict[str, Any]], storyboard: list[dict]
    ) -> list[dict[str, Any]]:
        """素材与分镜严格一一对应；不足时复用并明确提示，不静默错位。"""
        shots = len(storyboard)
        if not assets:
            return assets
        if len(assets) > shots:
            assets = assets[:shots]
        if len(assets) < shots:
            base = list(assets)
            while len(assets) < shots:
                src = base[len(assets) % len(base)]
                assets.append({**src, "reused": True})
            msg = f"素材数量少于分镜（{len(base)}/{shots}），已按分镜顺序复用补齐"
            self.asset_warning = self.asset_warning or msg
            logger.warning(msg)
        for i, asset in enumerate(assets, 1):
            asset["scene"] = storyboard[i - 1].get("scene", str(i))
        return assets

    def _local_assets(self, storyboard: list[dict]) -> list[dict[str, Any]]:
        custom = str(self.cfg.get("pipeline", "local_asset_dir", "") or "").strip()
        root = Path(custom).expanduser() if custom else self.cfg.path_for("assets")
        if not root.is_dir():
            return []
        exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".mp4"}
        files = sorted(
            p for p in root.rglob("*")
            if p.suffix.lower() in exts
            and (self.mock or "mock" not in {x.lower() for x in p.relative_to(root).parts})
        )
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

    @staticmethod
    def _is_english(text: str) -> bool:
        letters = [c for c in text if c.isalpha()]
        return bool(letters) and sum(ord(c) < 128 for c in letters) / len(letters) > 0.7

    @staticmethod
    def _english_ratio(data: dict) -> float:
        """统计脚本+分镜口播里英文字母占比，用于判断本地化是否真的产出了英文。"""
        parts = [str(data.get("script") or "")]
        parts += [str(s.get("caption") or "") for s in data.get("storyboard", [])]
        text = " ".join(parts)
        letters = [c for c in text if c.isalpha()]
        if not letters:
            return 0.0
        return sum(ord(c) < 128 for c in letters) / len(letters)

    def _voice_lines(self, script: dict) -> list[str]:
        """按分镜 caption 逐句配音，一句对应一个画面，不二次切分。"""
        mode = str(self.cfg.get("script", "voice_from", "captions") or "captions")
        if mode == "captions":
            lines: list[str] = []
            for shot in script.get("storyboard", []):
                line = str(shot.get("caption") or "").strip()
                if line and not has_template_markers(line):
                    # 英文标点用英文句号，中文才补中文句号；避免字幕出现 "ours.。"
                    english = self._is_english(line)
                    ends = ".!?;…" if english else "。！？；…"
                    if line[-1] not in ends:
                        line = line + ("." if english else "。")
                    lines.append(line)
            if lines:
                return lines
        return [str(script.get("script") or "")]

    def step_voice(
        self, script: dict, job: Path, progress: Progress | None = None,
        speaker: str = "", suffix: str = "",
        controller: TaskController | None = None,
    ):
        cache = job / f"voice{suffix}.wav"
        meta = job / f"voice{suffix}.json"
        wanted = str(speaker or self.cfg.get("cosyvoice", "speaker", "中文女") or "中文女")
        if cache.is_file() and meta.is_file():
            from .tts import Segment, TTSResult

            d = json.loads(meta.read_text(encoding="utf-8"))
            segments = [Segment(**s) for s in d["segments"]]
            shot_count = len(script.get("storyboard", []))
            mode = str(self.cfg.get("script", "voice_from", "captions") or "captions")
            cached_speaker = str(d.get("speaker") or "")
            cached_sig = str(d.get("voice_signature") or "")
            wanted_sig = self.tts.voice_signature(wanted)
            cached_text = str(d.get("text_hash") or "")
            wanted_text = stable_id("|".join(self._voice_lines(script)))
            if (
                mode == "captions" and len(segments) != shot_count
            ) or (cached_speaker and cached_speaker != wanted) or (cached_sig != wanted_sig) or (
                cached_text and cached_text != wanted_text
            ):
                logger.warning(
                    f"[3/5] 配音缓存失效（音色 {cached_speaker or '?'} → {wanted}，"
                    f"合成配置 {cached_sig or '旧格式'} → {wanted_sig}，"
                    f"文本 {cached_text or '旧格式'} → {wanted_text}），重新生成"
                )
            else:
                logger.info(f"[3/5] 复用已有配音（{cached_speaker or wanted}）")
                return TTSResult(
                    audio_path=cache, duration=float(d["duration"]),
                    segments=segments, engine=d.get("engine", ""),
                    speaker=cached_speaker or wanted,
                )
        logger.info("[3/5] 听觉层：生成配音")
        if not self.mock:
            mode, instruct = self.tts._effective_voice(wanted)
            logger.info(
                f"[3/5] 音色生效配置：{wanted} → 模式={mode}，"
                f"instruct={instruct or '(未设置)'}"
            )
        progress and progress(3, 5, "生成配音")
        if not self.mock:
            def tts_progress(msg: str) -> None:
                if progress:
                    progress(3, 5, msg)

            ok, msg = self.tts_service.ensure_started(progress=tts_progress)
            if not ok:
                raise RuntimeError(msg)
        lines = self._voice_lines(script)

        def sentence_progress(i: int, n: int, msg: str) -> None:
            if controller:
                controller.note(f"配音 {i}/{n}：{msg}")
            if progress:
                progress(3, 5, msg)

        voice = self.tts.synthesize(
            "", cache, mock=self.mock, sentences=lines,
            speaker=wanted, progress=sentence_progress,
        )
        meta.write_text(
            json.dumps({
                "duration": voice.duration,
                "segments": [asdict(s) for s in voice.segments],
                "engine": voice.engine,
                "speaker": wanted,
                "voice_signature": self.tts.voice_signature(wanted),
                "text_hash": stable_id("|".join(lines)),
            }, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return voice

    def step_subtitle(
        self, voice, job: Path, progress: Progress | None = None, suffix: str = ""
    ) -> Path:
        out = job / f"subtitle{suffix}.srt"
        logger.info("[4/5] 字幕层：生成 SRT")
        progress and progress(4, 5, "生成字幕")
        width = int(self.cfg.get("video", "width", 1080) or 1080)
        size = int(self.cfg.get("video", "subtitle_font_size", 13) or 13)
        # 画面宽度减去两侧留白后，按字号估算一行可容纳的字符数（中文=1字宽，英文约0.55）
        max_width = max(12, int((width * 0.9) / max(10, size)))
        return subtitle.build_srt(
            voice.segments, out, max_width=max_width,
            total_duration=voice.duration, single_line=True,
        )

    def step_compose(
        self, assets: list[dict], script: dict, voice, srt: Path, topic: str,
        progress: Progress | None = None, suffix: str = "",
    ) -> Path:
        out = self.cfg.path_for("output", f"{self._slug(topic)}{suffix}.mp4")
        if out.is_file() and out.stat().st_size > 10_000:
            deps = [voice.audio_path, Path(srt), Path(srt).parent / "assets.json"]
            newest = max((d.stat().st_mtime for d in deps if d.exists()), default=0.0)
            if out.stat().st_mtime >= newest:
                logger.info(f"[5/5] 复用已有成片 {out.name}")
                return out
            logger.info("[5/5] 依赖已更新，重新合成")
        logger.info("[5/5] 合成层：FFmpeg 拼装")
        progress and progress(5, 5, "合成视频")
        # 每个画面的停留时长 = 对应那句配音的真实时长，保证音画字幕对齐
        segments = list(getattr(voice, "segments", []) or [])
        if len(segments) == len(assets):
            weights = [max(0.5, s.end - s.start) for s in segments]
        else:
            logger.warning("配音段数与素材数不一致，按分镜描述长度估算画面时长")
            weights = []
            shots = script.get("storyboard", [])
            for i in range(len(assets)):
                d = str(shots[i].get("description") or "") if i < len(shots) else ""
                weights.append(max(1.0, len(d) / 12.0))
        return compose.compose(assets, weights, voice.audio_path, voice.duration, srt, out, self.cfg)

    # ------------------------------------------------ 主入口
    def run(
        self, topic: str, progress: Progress | None = None, *, force: bool = False,
        local_files: list[str] | None = None, context: str = "",
        content_type: str = "", asset_keywords: str = "", speaker: str = "",
        bilingual: bool | None = None, speaker_en: str = "",
        controller: TaskController | None = None,
    ) -> Result:
        plan = resolve_content_type(self.cfg, override=content_type)
        if bilingual is None:
            bilingual = bool(self.cfg.get("pipeline", "with_english", True))
        total = 9 if bilingual else 5
        def ck(step: int, message: str) -> None:
            if controller:
                controller.checkpoint(step, total, message)
        ck(0, "初始化")
        started = time.time()
        job = self.job_dir(topic)
        job.mkdir(parents=True, exist_ok=True)
        if force:
            for f in (
                "script.json", "script_en.json", "assets.json", "assets.meta.json",
                "voice.wav", "voice.json", "subtitle.srt",
                "voice_en.wav", "voice_en.json", "subtitle_en.srt",
            ):
                (job / f).unlink(missing_ok=True)
            for suffix in ("", "_en"):
                out = self.cfg.path_for("output", f"{self._slug(topic)}{suffix}.mp4")
                out.unlink(missing_ok=True)
        ck(1, "生成脚本")
        script = self.step_script(
            topic, job, progress, context=context, plan=plan,
            asset_keywords=asset_keywords,
        )
        ck(2, "准备素材")
        assets = self.step_assets(script, job, progress, local_files=local_files, controller=controller)
        ck(3, "生成配音")
        voice = self.step_voice(script, job, progress, speaker=speaker, controller=controller)
        ck(4, "生成字幕")
        srt = self.step_subtitle(voice, job, progress)
        ck(5, "合成中文视频")
        video = self.step_compose(assets, script, voice, srt, topic, progress)
        video_duration = round(probe_duration(video), 2)
        caption_chars = sum(len(str(s.text or "")) for s in voice.segments)
        alignment = {
            "content_type": plan["label"],
            "speaker": str(speaker or self.cfg.get("cosyvoice", "speaker", "中文女") or "中文女"),
            "topic_relevance": round(self._topic_relevance(topic, script), 2),
            "target_seconds": plan["duration"],
            "range": f"{plan['min']}-{plan['max']}s",
            "in_range": plan["min"] <= video_duration <= plan["max"],
            "shots": len(script.get("storyboard", [])),
            "assets": len(assets),
            "voice_segments": len(voice.segments),
            "subtitle_entries": self._count_srt_entries(srt),
            "caption_chars": caption_chars,
            "speech_rate": round(caption_chars / max(0.1, voice.duration), 1),
            "audio_seconds": round(voice.duration, 1),
            "video_seconds": video_duration,
        }
        aligned = (
            alignment["shots"] == alignment["assets"] == alignment["voice_segments"]
            # 单行字幕会把一句拆成多条，因此字幕条数 >= 配音段数即可，不要求相等
            and alignment["subtitle_entries"] >= alignment["voice_segments"]
            and abs(alignment["audio_seconds"] - alignment["video_seconds"]) <= 1.5
            and alignment["in_range"]
        )
        if not aligned:
            logger.warning(f"链路未完全对齐：{alignment}")

        video_en_path = ""
        srt_en_path = ""
        duration_en = 0.0
        en_warning = ""
        if bilingual:
            try:
                ck(6, "生成英文脚本")
                en_script = self.step_localize(script, job, progress)
                en_speaker = str(
                    speaker_en or self.cfg.get("cosyvoice", "speaker_en", "English Female")
                    or "English Female"
                )
                ck(7, "生成英文配音")
                voice_en = self.step_voice(
                    en_script, job, progress, speaker=en_speaker, suffix="_en",
                    controller=controller,
                )
                ck(8, "生成英文字幕")
                srt_en = self.step_subtitle(voice_en, job, progress, suffix="_en")
                ck(9, "合成英文视频")
                video_en = self.step_compose(
                    assets, en_script, voice_en, srt_en, topic, progress, suffix="_en"
                )
                video_en_path, srt_en_path = str(video_en), str(srt_en)
                duration_en = round(probe_duration(video_en), 2)
                alignment["english"] = {
                    "speaker": en_speaker,
                    "voice_segments": len(voice_en.segments),
                    "subtitle_entries": self._count_srt_entries(srt_en),
                    "audio_seconds": round(voice_en.duration, 1),
                    "video_seconds": duration_en,
                }
            except (TaskCancelled, TaskStopped):
                raise
            except Exception as exc:
                en_warning = f"英文版生成失败：{exc}"
                logger.warning(en_warning)
            if self.english_fallback and video_en_path:
                fallback_tip = (
                    "英文脚本未取回豆包本地化结果，已用分镜关键词生成通用英文字幕；"
                    "如需逐句地道英文，请检查豆包窗口/脚本复制坐标后勾「忽略缓存」重试。"
                )
                en_warning = (en_warning + " " + fallback_tip).strip()
                logger.warning(fallback_tip)

        return Result(
            job_id=job.name,
            topic=topic,
            title=script.get("title", topic),
            video=str(video),
            srt=str(srt),
            script=str(job / "script.json"),
            duration=video_duration,
            shots=len(assets),
            elapsed=round(time.time() - started, 1),
            engine={
                "script": "mock" if self.mock else "doubao-desktop",
                "assets": (
                    "local-normalized" if local_files else
                    ("mock" if self.mock else str(self.cfg.get("pipeline", "asset_source", "auto")))
                ),
                "tts": voice.engine,
                "asset_warning": self.asset_warning,
                "alignment": alignment,
                "aligned": aligned,
                "english_warning": en_warning,
            },
            bilingual=bilingual,
            video_en=video_en_path,
            srt_en=srt_en_path,
            duration_en=duration_en,
        )
