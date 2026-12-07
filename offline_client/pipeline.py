"""编排器：主题 → 脚本 → 素材 → 配音 → 字幕 → 成片。

每个阶段的产物落在 storage/jobs/<job_id>/，重复调用同一主题会命中缓存（断点续跑）。
脚本与英文稿由用户在界面手动桥接（复制提示词给任意 AI 客户端 → 粘贴回复），
不依赖任何 GUI 自动化；mock 模式用占位素材和静音配音跑通全链路。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from . import compose, subtitle
from .assistant import (
    ReplyError, extract_json, has_template_markers, looks_like_en_script,
    looks_like_result, looks_like_zh_script,
)
from .config import Config
from .content_types import resolve as resolve_content_type
from .cosyvoice_service import CosyVoiceService
from .media import (
    VIDEO_EXTS, cleanup_normalized, files_signature, join_videos, normalize_files,
    split_video,
)
from .task import TaskCancelled, TaskController, TaskStopped
from .tts import CosyVoiceClient
from .utils import (
    JobLock, atomic_write_text, file_fingerprint, job_log, probe_duration,
    read_json, slug, stable_id, write_json_atomic,
)

Progress = Callable[[int, int, str], None]

# 输出尺寸预设：创作页选择后任务级覆盖 [video].width/height，不动全局配置。
# 尺寸进 render_signature（width/height 本就在签名里）→ 换尺寸自动重新合成。
VIDEO_SIZES = {"9:16": (1080, 1920), "1:1": (1080, 1080), "16:9": (1920, 1080)}


def apply_video_size(cfg: Config, video_size: str) -> Config:
    """返回按预设覆盖宽高后的新 Config；未知/空值原样返回，绝不改全局配置。"""
    key = str(video_size or "").strip()
    if key not in VIDEO_SIZES:
        return cfg
    import copy

    run_cfg = copy.deepcopy(cfg)
    w, h = VIDEO_SIZES[key]
    run_cfg.data.setdefault("video", {})
    run_cfg.data["video"]["width"] = w
    run_cfg.data["video"]["height"] = h
    return run_cfg

# 任意句末标点：配音稿已有语气边界时不再补句号，避免「，。」式的二次收尾
_TRAILING_PUNCT = frozenset(
    "。！？；…，、：,.!?;:…～~）)】」』》〉>\"'“”‘’·—-"
)


def script_signature(
    topic: str, context: str, plan: dict[str, Any],
    asset_keywords: str, style: str,
    mode: str = "text", video_targets: list[float] | None = None,
) -> str:
    """脚本生成参数指纹：任何一个影响内容的输入变化都必须让缓存失效。

    mode/video_targets 对应两种模式的提示词差异：模式 B 按每段视频真实
    秒数给字数约束，换模式或换视频都必须让旧脚本缓存失效。
    """
    payload = {
        "topic": str(topic or "").strip(),
        "context": re.sub(r"\s+", " ", str(context or "")).strip(),
        "asset_keywords": re.sub(r"\s+", " ", str(asset_keywords or "")).strip(),
        "content_type": str(plan.get("label") or ""),
        "logic": str(plan.get("logic") or ""),
        "duration": int(plan.get("duration") or 0),
        "shots": int(plan.get("shots") or 0),
        "style": str(style or ""),
        "mode": str(mode or "text"),
        "video_targets": [round(float(v), 2) for v in (video_targets or []) if v],
    }
    return stable_id(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def script_content_signature(script: dict[str, Any]) -> str:
    """脚本内容指纹：素材按分镜生成，脚本一变素材就不能复用。"""
    payload = {
        "title": str(script.get("title") or ""),
        "script": str(script.get("script") or ""),
        "storyboard": [
            {
                "shot": str(s.get("shot") or ""),
                "description": str(s.get("description") or ""),
                "asset_keyword": str(s.get("asset_keyword") or ""),
                "caption": str(s.get("caption") or ""),
            }
            for s in script.get("storyboard", []) if isinstance(s, dict)
        ],
    }
    return stable_id(json.dumps(payload, ensure_ascii=False, sort_keys=True))


# 素材合规：只接受可解码的图片/视频，避免损坏文件或伪装文件进入合成链路
ASSET_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".mp4", ".mov", ".m4v"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v"}


def _asset_media_checks(path: Path, ext: str, min_px: int) -> list[str]:
    """实际打开一次文件：图片验尺寸/可解码，视频验时长。"""
    reasons: list[str] = []
    try:
        if ext in VIDEO_EXTS:
            if probe_duration(path) <= 0.1:
                reasons.append("视频时长无效或无法解码")
        else:
            from PIL import Image

            with Image.open(path) as im:
                im.verify()
            with Image.open(path) as im:
                if min(im.size) < min_px:
                    reasons.append(f"图片尺寸过小（{im.size[0]}x{im.size[1]}）")
    except Exception as exc:
        reasons.append(f"无法解码（{type(exc).__name__}）")
    return reasons


def validate_assets(
    assets: list[dict[str, Any]], cfg: Config | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """素材合规闸门：格式白名单、大小、可读性。返回 (合格列表, 报告)。"""
    min_kb = float(cfg.get("asset", "min_kb", 1) or 1) if cfg else 1.0
    max_mb = float(cfg.get("asset", "max_mb", 500) or 500) if cfg else 500.0
    min_px = int(cfg.get("asset", "min_pixels", 64) or 64) if cfg else 64
    good: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for asset in assets:
        if not isinstance(asset, dict):
            rejected.append({"asset": str(asset), "reasons": ["素材记录不是对象"]})
            continue
        raw = str(asset.get("path") or "")
        path = Path(raw)
        reasons: list[str] = []
        if not raw or not path.is_file():
            reasons.append("文件不存在")
        else:
            ext = path.suffix.lower()
            if ext not in ASSET_EXTS:
                reasons.append(f"格式不支持（{ext or '无后缀'}）")
            size = path.stat().st_size
            if size < min_kb * 1024:
                reasons.append(f"文件过小（{size}B）")
            if size > max_mb * 1024 * 1024:
                reasons.append(f"文件过大（{size // 1048576}MB）")
            if not reasons:
                reasons.extend(_asset_media_checks(path, ext, min_px))
        if reasons:
            rejected.append({"path": raw, "reasons": reasons})
            logger.warning(f"素材未通过合规检查：{path.name or raw}（{'；'.join(reasons)}）")
        else:
            good.append(asset)
    return good, {
        "total": len(assets),
        "accepted": len(good),
        "rejected": rejected,
        "rules": {"min_kb": min_kb, "max_mb": max_mb, "min_pixels": min_px},
    }


def trace_assets(
    assets: list[dict[str, Any]], script: dict[str, Any], source: str,
) -> list[dict[str, Any]]:
    """补齐素材溯源字段，写入 assets.json：每个素材可追到分镜、提示词、来源与内容哈希。"""
    shots = script.get("storyboard", [])
    for i, asset in enumerate(assets):
        shot = shots[i] if i < len(shots) and isinstance(shots[i], dict) else {}
        asset["prompt"] = str(
            asset.get("prompt") or shot.get("description") or shot.get("caption") or ""
        )
        asset["asset_keyword"] = str(asset.get("asset_keyword") or shot.get("asset_keyword") or "")
        asset["scene"] = shot.get("scene", asset.get("scene", i + 1))
        asset["source"] = str(asset.get("source") or source)
        asset.setdefault("created_at", datetime.now().isoformat(timespec="seconds"))
        try:
            asset["content_sha256"] = file_fingerprint(asset["path"])
        except (OSError, ValueError):
            asset["content_sha256"] = ""
        asset["trace_version"] = 1
    return assets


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
        self.cfg.ensure_dirs()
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
        asset_keywords: str = "", script_data: dict[str, Any] | None = None,
        script_reply: str = "", mode: str = "text",
        video_targets: list[float] | None = None,
    ) -> dict[str, Any]:
        """脚本节点：外部数据（用户粘贴/手工编辑）优先，否则 mock，其余要求用户提供。

        script_data / script_reply 二选一：reply 是用户从 AI 客户端粘回来的原文，
        在这里走解析与校验；data 是界面上逐句编辑后直接给的结构化结果。
        """
        cache = job / "script.json"
        meta = job / "script.meta.json"
        plan = plan or resolve_content_type(self.cfg)
        duration, shots_n = int(plan["duration"]), int(plan["shots"])
        style = str(self.cfg.get("script", "style", "科普短视频"))
        external = script_data is not None or bool(str(script_reply or "").strip())
        if script_data is not None:
            wanted_sig = "manual:" + script_content_signature(script_data)
        elif external:
            wanted_sig = "manual:" + stable_id(str(script_reply or "").strip())
        else:
            wanted_sig = script_signature(
                topic, context, plan, asset_keywords, style,
                mode=mode, video_targets=video_targets,
            )
        if cache.is_file():
            cached = read_json(cache, label="脚本缓存")
            cached_meta = read_json(meta, default={}, label="脚本缓存元信息")
            cached_sig = (
                str(cached_meta.get("signature") or "")
                if isinstance(cached_meta, dict) else ""
            )
            relevance = (
                self._topic_relevance(topic, cached) if isinstance(cached, dict) else 0.0
            )
            lang_ok = isinstance(cached, dict) and self._chinese_ratio(cached) >= 0.7
            usable = (
                isinstance(cached, dict) and self._valid_script(cached)
                and relevance >= 0.34 and lang_ok
            )
            if usable and cached_sig == wanted_sig:
                logger.info(f"[1/5] 复用已有脚本（主题契合度 {relevance:.0%}）")
                return cached
            if usable and not external and not self.mock:
                # 会话重启后界面里的稿子丢了：缓存就是用户之前粘好的稿。
                # 非 mock 下系统不会凭空生成脚本，复用旧稿远好于
                # 删掉缓存再报「还没有稿子」（关英文开关等操作不该触发丢稿）。
                logger.info(
                    f"[1/5] 复用已有脚本（本次没有新稿，参数变化不影响旧稿可用，"
                    f"主题契合度 {relevance:.0%}）"
                )
                return cached
            reason = (
                "生成参数已变化" if cached_sig != wanted_sig else
                "主题不符" if relevance < 0.34 else
                "语言不符（中文脚本被英文结果污染）" if not lang_ok else "无效"
            )
            logger.warning(f"[1/5] 缓存脚本{reason}（{cached_sig or '无指纹'}→{wanted_sig}），重新生成")
            cache.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
        logger.info("[1/5] 脚本层：准备分镜脚本")
        progress and progress(1, 5, "准备脚本")
        if not self.mock and not external:
            raise ReplyError(
                "还没有稿子。点上面「✏️ 写稿（稿子）」，去任意 AI 客户端写一段，"
                "再把回复粘回来并保存；不想用 AI 也可以自己直接写。"
            )
        data: dict[str, Any] = {}
        if script_data is not None:
            raw = script_data
        elif script_reply or "":
            raw = extract_json(
                script_reply,
                validator=lambda obj: looks_like_result(obj) and self._chinese_ratio(obj) >= 0.7,
            )
        else:
            raw = self._mock_script(topic, shots_n)
        # 外部稿子按用户实际写了几段来，不强行补到内容类型的推荐镜数
        effective_shots = shots_n
        if external and isinstance(raw, dict):
            actual = len(raw.get("storyboard") or [])
            if actual > 0:
                effective_shots = actual
        data = self._normalize_script(raw, topic, duration, effective_shots)
        score = self._topic_relevance(topic, data)
        lang_ok = self._chinese_ratio(data) >= 0.7
        if not lang_ok:
            raise ReplyError(
                "粘回来的稿子不是中文。请让 AI 用中文重写一遍，再完整粘回来。"
            )
        if score < 0.34 and not self.mock:
            raise ReplyError(
                f"稿子跟主题「{topic}」对不上。请让 AI 围绕这个主题重写，再完整粘回来。"
            )
        data["topic"] = topic
        data["asset_keywords"] = str(asset_keywords or "").strip()
        data["target_seconds"] = duration  # 仅作展示/参考，不倒推字数、不改写文案
        write_json_atomic(cache, data)
        write_json_atomic(meta, {
            "signature": wanted_sig,
            "topic": topic,
            "style": style,
            "content_type": str(plan.get("label") or ""),
            "duration": duration,
            "shots": shots_n,
            "context": str(context or "").strip(),
            "asset_keywords": str(asset_keywords or "").strip(),
            "mode": str(mode or "text"),
        })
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
        """兼容 AI 回复常见的字段别名，并补足/裁剪分镜。"""
        content = str(
            data.get("script") or data.get("content")
            or data.get("voiceover") or data.get("text") or ""
        ).strip()
        if not content:
            raise RuntimeError("脚本正文为空")
        if has_template_markers(content):
            raise ReplyError(
                "粘回来的像是给 AI 的要求，不是它写好的稿子。"
                "请只复制 AI 回复的正文，不要连输入框里的内容一起复制。"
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
        while len(items) < shots_n:
            text = parts[len(items) % len(parts)] if parts else content
            items.append({
                "scene": str(len(items) + 1), "shot": "中景",
                "description": text, "asset_keyword": "", "caption": text,
            })
        items = items[:shots_n]
        for i, item in enumerate(items, 1):
            item["scene"] = str(i)
            item["seconds"] = round(duration / shots_n, 2)  # 仅参考，不据此增删文字
            # 字幕文字保持原文：不再按推荐时长替换、补长或截断 caption
        return {
            "title": str(data.get("title") or topic).strip(),
            "script": content,
            "storyboard": items,
            "hashtags": data.get("hashtags") if isinstance(data.get("hashtags"), list) else [],
        }

    def step_localize(
        self, script: dict, job: Path, progress: Progress | None = None,
        en_data: dict[str, Any] | None = None, en_reply: str = "",
    ) -> dict[str, Any]:
        """把中文脚本本地化为英文脚本（不是逐字翻译），复用同一批分镜和素材。

        en_data / en_reply 来自手动桥接：用户复制本地化提示词到任意 AI 客户端，
        再把英文回复粘回来；或直接编辑英文稿。
        """
        shots_n = len(script.get("storyboard", []))
        cache = job / "script_en.json"
        meta = job / "script_en.meta.json"
        external = en_data is not None or bool(str(en_reply or "").strip())
        wanted_sig = (
            "manual:" + script_content_signature(en_data) if en_data is not None
            else "manual:" + stable_id(str(en_reply or "").strip()) if external
            else "zh:" + script_content_signature(script)
        )
        if cache.is_file():
            cached = read_json(cache, label="英文脚本缓存")
            cached_meta = read_json(meta, default={}, label="英文脚本缓存元信息")
            cached_sig = (
                str(cached_meta.get("signature") or "")
                if isinstance(cached_meta, dict) else ""
            )
            if cached_sig != wanted_sig:
                logger.warning("[1/5] 英文脚本对应的中文稿已变化，重新生成")
            elif (
                isinstance(cached, dict) and self._valid_script(cached)
                and len(cached.get("storyboard", [])) == shots_n
                and self._english_ratio(cached) >= 0.7
            ):
                logger.info("[1/5] 复用已有英文脚本")
                return cached
            else:
                logger.warning("[1/5] 英文脚本缓存不合格，重新生成")
            cache.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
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
        elif en_data is not None:
            en = self._normalize_script(
                en_data, "English version of " + str(script.get("title") or "video"),
                0, shots_n,
            )
        elif en_reply or "":
            raw = extract_json(
                en_reply,
                validator=lambda obj: looks_like_result(obj) and self._english_ratio(obj) >= 0.7,
            )
            en = self._normalize_script(
                raw, "English version of " + str(script.get("title") or "video"),
                0, shots_n,
            )
        else:
            raise ReplyError(
                "还没有英文稿。展开「写英文稿」，把英文回复粘进来并保存；"
                "不想做英文版，把开关关掉就行。"
            )
        if self._english_ratio(en) < 0.7:
            raise ReplyError(
                "粘回来的英文稿里中文太多。请让 AI 用英文重写一遍，再完整粘回来。"
            )
        for i, shot in enumerate(script.get("storyboard", []), 1):
            if i <= len(en.get("storyboard", [])):
                en["storyboard"][i - 1]["description"] = shot.get("description", "")
                en["storyboard"][i - 1]["asset_keyword"] = shot.get("asset_keyword", "")
                en["storyboard"][i - 1]["shot"] = shot.get("shot", "")
        en["topic"] = "en:" + str(script.get("topic") or "")
        write_json_atomic(cache, en)
        write_json_atomic(meta, {"signature": wanted_sig, "source_script": wanted_sig[3:]})
        return en

    def step_assets(
        self, script: dict, job: Path, progress: Progress | None = None,
        local_files: list[str] | None = None,
        controller: TaskController | None = None,
    ) -> list[dict[str, Any]]:
        cache = job / "assets.json"
        meta = job / "assets.meta.json"
        signature = files_signature(local_files) if local_files else ""
        wanted_script_sig = script_content_signature(script)
        shots_count = len(script.get("storyboard", []))
        source_label = (
            "local-normalized" if local_files else
            "mock" if self.mock else
            str(self.cfg.get("pipeline", "asset_source", "auto") or "auto")
        )
        if cache.is_file():
            cached_meta = read_json(meta, default={}, label="素材缓存元信息")
            cached_meta = cached_meta if isinstance(cached_meta, dict) else {}
            cached_script_sig = str(cached_meta.get("script_signature") or "")
            cached_files_sig = str(cached_meta.get("signature") or "")
            files_ok = (not local_files) or cached_files_sig == signature
            assets = read_json(cache, label="素材缓存")
            checked, compliance = (
                validate_assets(assets, self.cfg) if isinstance(assets, list)
                else ([], {"total": 0, "accepted": 0, "rejected": [], "rules": {}})
            )
            clean = self.mock or (
                checked and all(isinstance(a, dict) and a.get("source") != "mock" for a in checked)
            )
            if (
                cached_script_sig == wanted_script_sig and files_ok
                and clean and checked and len(checked) == shots_count
            ):
                # 老缓存缺溯源字段时只补齐记录，不重新生成素材
                traced = trace_assets(checked, script, source_label)
                if traced != assets:
                    write_json_atomic(cache, traced)
                write_json_atomic(meta, {
                    "signature": signature,
                    "script_signature": wanted_script_sig,
                    "source": source_label,
                    "count": len(traced),
                    "trace_version": 1,
                    "compliance": compliance,
                })
                logger.info(f"[2/5] 复用已有素材（{len(traced)} 个）")
                return traced
            reasons: list[str] = []
            if cached_script_sig != wanted_script_sig:
                reasons.append("脚本已变化")
            if not files_ok:
                reasons.append("本地素材已变化")
            if compliance.get("rejected"):
                reasons.append(f"合规检查剔除 {len(compliance['rejected'])} 个")
            if not reasons:
                reasons.append("文件缺失或数量不符")
            logger.warning(f"[2/5] 素材缓存失效（{'/'.join(reasons)}），重新准备")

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
        else:
            assets = self._local_assets(script["storyboard"])
        if not assets:
            raise ReplyError(
                "还没有画面。请选择几张图片或几段视频上传；"
                "也可以往素材目录放几张图片。想先看看效果，可以勾「先看看效果」。"
            )
        assets = self._align_assets(assets, script["storyboard"])
        checked, compliance = validate_assets(assets, self.cfg)
        if compliance["rejected"]:
            detail = "；".join(
                f"{Path(r['path']).name or r['path']}: {'/'.join(r['reasons'])}"
                for r in compliance["rejected"][:3]
            )
            msg = f"素材合规检查剔除 {len(compliance['rejected'])} 个（{detail}）"
            self.asset_warning = (self.asset_warning + "；" + msg).strip("；")
            logger.warning(msg)
            assets = self._align_assets(checked, script["storyboard"]) if checked else checked
        else:
            assets = checked
        if not assets:
            raise RuntimeError(
                "没有通过合规检查的素材。请确认图片/视频可正常打开、"
                "大小在 [asset] 配置范围内（默认 1KB-500MB）。"
            )
        assets = trace_assets(assets, script, source_label)
        write_json_atomic(cache, assets)
        write_json_atomic(meta, {
            "signature": signature,
            "script_signature": wanted_script_sig,
            "source": source_label,
            "count": len(assets),
            "trace_version": 1,
            "compliance": compliance,
        })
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

    @staticmethod
    def _chinese_ratio(data: dict) -> float:
        """统计口播文字中文占比，拦截中文稿被英文结果覆盖。"""
        parts = [str(data.get("script") or "")]
        parts += [str(s.get("caption") or "") for s in data.get("storyboard", [])]
        text = " ".join(parts)
        cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
        latin = sum(1 for c in text if c.isalpha() and ord(c) < 128)
        total = cjk + latin
        return cjk / total if total else 0.0

    def _voice_lines(self, script: dict) -> list[str]:
        """按分镜 caption 逐句配音，一句对应一个画面，不二次切分。"""
        mode = str(self.cfg.get("script", "voice_from", "captions") or "captions")
        if mode == "captions":
            lines: list[str] = []
            for shot in script.get("storyboard", []):
                line = str(shot.get("caption") or "").strip()
                if line and not has_template_markers(line):
                    # 只有"完全没有句末标点"才补句号。逗号/顿号/引号/括号结尾都算
                    # 已有语气边界，再补一个句号会变成「，。」，TTS 会在停顿之后
                    # 又来一次句末降调，听感就是多余的喘气与割裂。
                    english = self._is_english(line)
                    if line[-1] not in _TRAILING_PUNCT:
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

            d = read_json(meta, label="配音缓存元信息")
            if not isinstance(d, dict):
                d = {}
            try:
                segments = [Segment(**s) for s in d.get("segments", [])] if d else []
            except (TypeError, ValueError, KeyError):
                segments = []
            shot_count = len(script.get("storyboard", []))
            mode = str(self.cfg.get("script", "voice_from", "captions") or "captions")
            cached_speaker = str(d.get("speaker") or "")
            cached_sig = str(d.get("voice_signature") or "")
            wanted_sig = self.tts.voice_signature(wanted)
            cached_text = str(d.get("text_hash") or "")
            wanted_text = stable_id("|".join(self._voice_lines(script)))
            if (
                not segments or (mode == "captions" and len(segments) != shot_count)
                or (cached_speaker and cached_speaker != wanted) or (cached_sig != wanted_sig)
                or (cached_text and cached_text != wanted_text)
            ):
                logger.warning(
                    f"[3/5] 配音缓存失效（段数 {len(segments)}/{shot_count}，"
                    f"音色 {cached_speaker or '?'} → {wanted}，"
                    f"合成配置 {cached_sig or '旧格式'} → {wanted_sig}，"
                    f"文本 {cached_text or '旧格式'} → {wanted_text}），重新生成"
                )
            else:
                logger.info(f"[3/5] 复用已有配音（{cached_speaker or wanted}）")
                return TTSResult(
                    audio_path=cache, duration=float(d.get("duration") or 0.0),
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
        write_json_atomic(meta, {
            "duration": voice.duration,
            "segments": [asdict(s) for s in voice.segments],
            "engine": voice.engine,
            "speaker": wanted,
            "voice_signature": self.tts.voice_signature(wanted),
            "text_hash": stable_id("|".join(lines)),
        })
        return voice

    def step_slice(
        self, assets: list[dict], voice, job: Path,
        progress: Progress | None = None, *, mode: str = "text",
        local_files: list[str] | None = None,
    ) -> list[dict]:
        """视频配旁白：按每句配音的真实时长把视频切成 N 段，每段配一句。

        只要上传的全是视频（1 段或多段）就走同一套流程：多段先按上传顺序
        拼成一个长视频源，再按每句真实时长切分——切点可能落在原段中间，
        与单视频处理完全一致。混有图片则保持原样（一素材一句）。
        切点来自 voice.segments 的累计时长，配音永不变速。
        """
        if mode != "video" or not local_files:
            return assets
        videos = [
            str(p) for p in local_files
            if Path(str(p)).suffix.lower() in VIDEO_EXTS and Path(str(p)).is_file()
        ]
        # 全是视频才切（1 段直接用，多段先拼）；混有图片保持「一素材一句」
        if not videos or len(videos) != len(local_files):
            return assets
        segments = list(getattr(voice, "segments", []) or [])
        if len(segments) < 2:
            return assets  # 只有一句就不用切

        # 每句真实时长：签名只依赖「原始视频（含顺序）+ 时长序列」，
        # 命中缓存时连拼接都不用做，直接复用已切片段。
        durations = [max(0.1, float(s.end) - float(s.start)) for s in segments]
        seg_sig = "|".join(f"{d:.3f}" for d in durations)
        wanted_sig = f"{files_signature(videos)}|{seg_sig}"
        cache = job / "slice.json"
        cached = read_json(cache, default={}, label="切分缓存")
        cached = cached if isinstance(cached, dict) else {}
        cached_paths = cached.get("paths")
        hit = (
            str(cached.get("signature") or "") == wanted_sig
            and isinstance(cached_paths, list)
            and len(cached_paths) == len(durations)
            and all(Path(p).is_file() for p in cached_paths)
        )
        if hit:
            parts = [Path(p) for p in cached_paths]
            source = Path(str(cached.get("source") or ""))
            logger.info(f"[3.5/5] 复用已切好的 {len(parts)} 段画面")
        else:
            if len(videos) == 1:
                source = Path(videos[0])
            else:
                progress and progress(3, 5, "拼接视频片段")
                try:
                    source = join_videos(videos, self.cfg)
                except Exception as exc:
                    logger.warning(f"拼接视频失败，跳过自动切分：{exc}")
                    return assets
            try:
                total = probe_duration(source)
            except Exception as exc:
                logger.warning(f"读源视频时长失败，跳过自动切分：{exc}")
                return assets
            if total <= 0:
                return assets

            # 每句真实时长 → 累计切点；末段严格收在视频总长处
            ranges: list[tuple[float, float]] = []
            cursor = 0.0
            for d in durations:
                end = cursor + d
                if end > total:
                    logger.warning(
                        f"配音累计 {end:.1f}s 超出视频 {total:.1f}s，末段画面会按配音定格末帧"
                    )
                    end = total
                if end <= cursor + 0.01:  # 超出后没有剩余画面，末段沿用最后一点
                    end = min(total, cursor + 0.1)
                ranges.append((round(cursor, 3), round(end, 3)))
                cursor = end
                if cursor >= total:
                    # 后面几句没有画面可切，复用末段区间，交由合成层定格适配
                    while len(ranges) < len(durations):
                        ranges.append((round(max(0.0, total - 0.1), 3), round(total, 3)))
                    break

            progress and progress(3, 5, "按旁白切分画面")
            slice_dir = job / "sliced"
            slice_dir.mkdir(parents=True, exist_ok=True)
            # 只保留本 job 的切分目录，旧签名文件清掉，避免堆积
            for old in slice_dir.glob("clip_*.mp4"):
                try:
                    old.unlink()
                except OSError:
                    pass
            parts = split_video(source, ranges, self.cfg, dest_dir=slice_dir)
            write_json_atomic(cache, {
                "signature": wanted_sig,
                "source": str(source),
                "video_seconds": round(total, 3),
                "segments": [round(d, 3) for d in durations],
                "paths": [str(p) for p in parts],
            })
            logger.info(f"[3.5/5] 按旁白切成 {len(parts)} 段画面")

        # 用切好的片段替换素材，保持与分镜一一对应
        sliced: list[dict] = []
        for i, part in enumerate(parts):
            base = dict(assets[i]) if i < len(assets) else {}
            base.update({
                "path": str(part),
                "source": str(source),
                "sliced": True,
                "scene": (assets[i].get("scene") if i < len(assets) else i + 1) or i + 1,
            })
            sliced.append(base)
        return sliced

    def step_subtitle(
        self, voice, job: Path, progress: Progress | None = None, suffix: str = "",
        lang: str = "zh",
    ) -> Path:
        out = job / f"subtitle{suffix}.srt"
        logger.info("[4/5] 字幕层：生成 SRT")
        progress and progress(4, 5, "生成字幕")
        width = int(self.cfg.get("video", "width", 1080) or 1080)
        size = int(self.cfg.get("video", "subtitle_font_size", 48) or 48)
        # 行宽按真实字体字形测量，单位换算为"字号倍数"（中文约 1.0）
        is_en = lang == "en"
        font_name = str(
            self.cfg.get(
                "video", "subtitle_font_en" if is_en else "subtitle_font",
                "Arial" if is_en else "Microsoft YaHei",
            ) or ""
        )
        font_file = str(
            self.cfg.get(
                "video", "subtitle_font_en_file" if is_en else "subtitle_font_file", "",
            ) or ""
        ).strip()
        if not font_file:
            font_file = subtitle.default_font_path(font_name)
        width_of = subtitle.pixel_measure(font_file, size)
        if width_of is None:
            logger.warning("未找到字幕字体文件，行宽回退为字符数估算")
        max_width = max(12.0, (width * 0.9) / max(10, size))
        return subtitle.build_srt(
            voice.segments, out, max_width=max_width,
            total_duration=voice.duration, single_line=True, measure=width_of,
        )

    def step_compose(
        self, assets: list[dict], script: dict, voice, srt: Path, topic: str,
        progress: Progress | None = None, suffix: str = "",
        mode: str = "text", bgm: str = "", bgm_volume: float | None = None,
    ) -> Path:
        out = self.cfg.path_for("output", f"{self._slug(topic)}{suffix}.mp4")
        meta = out.parent / f".{out.stem}.render.json"
        # 素材顺序与画面适配模式进签名：调顺序只重合成成片，配音不动
        order_sig = stable_id("|".join(str(a.get("path") or "") for a in assets))
        align_mode = f"{compose.short_video_mode(self.cfg)}:{mode}"
        # BGM 文件指纹进签名：换一首歌、调音量都必须重新混音，不能复用旧成片
        bgm_path = Path(bgm) if bgm and Path(bgm).is_file() else None
        bgm_sig = ""
        volume = None
        if bgm_path is not None:
            st_ = bgm_path.stat()
            volume = float(
                bgm_volume if bgm_volume is not None
                else self.cfg.get("bgm", "volume", 0.25) or 0.25
            )
            volume = max(0.0, min(1.0, volume))
            bgm_sig = stable_id(f"{bgm_path}|{st_.st_mtime_ns}|{st_.st_size}|{volume}")
        wanted_sig = compose.render_signature(
            self.cfg, order_sig=order_sig, align_mode=align_mode, bgm_sig=bgm_sig,
        )
        deps = [voice.audio_path, Path(srt), Path(srt).parent / "assets.json"]
        if bgm_path is not None:
            deps.append(bgm_path)
        if out.is_file() and out.stat().st_size > 10_000:
            newest = max((d.stat().st_mtime for d in deps if d.exists()), default=0.0)
            render_meta = read_json(meta, default={}, label="成片渲染元信息")
            cached_sig = (
                str(render_meta.get("signature") or "")
                if isinstance(render_meta, dict) else ""
            )
            if cached_sig == wanted_sig and out.stat().st_mtime >= newest:
                logger.info(f"[5/5] 复用已有成片 {out.name}")
                return out
            reason = "渲染配置已变化" if cached_sig != wanted_sig else "依赖已更新"
            logger.info(f"[5/5] {reason}，重新合成")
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
        final = compose.compose(
            assets, weights, voice.audio_path, voice.duration, srt, out, self.cfg,
            bgm=bgm_path, bgm_volume=volume,
        )
        write_json_atomic(meta, {
            "signature": wanted_sig,
            "video": final.name,
            "job_id": Path(srt).parent.name,
            "audio_seconds": round(float(voice.duration), 3),
            "order_signature": order_sig,
            "align_mode": align_mode,
            "bgm": str(bgm_path or ""),
            "bgm_signature": bgm_sig,
            "bgm_volume": volume,
            "deps": [str(d) for d in deps],
        })
        return final

    # ------------------------------------------------ 主入口
    def run(
        self, topic: str, progress: Progress | None = None, *, force: bool = False,
        local_files: list[str] | None = None, context: str = "",
        content_type: str = "", asset_keywords: str = "", speaker: str = "",
        bilingual: bool | None = None, speaker_en: str = "",
        controller: TaskController | None = None,
        script_data: dict[str, Any] | None = None, script_reply: str = "",
        en_data: dict[str, Any] | None = None, en_reply: str = "",
        mode: str = "text", video_targets: list[float] | None = None,
        bgm: str = "", bgm_volume: float | None = None, video_size: str = "",
    ) -> Result:
        """同一主题加文件锁，防止两个客户端实例并发覆盖产物。

        mode="text" 模式 A（一句话 → AI 写稿 → 画面适配配音）；
        mode="video" 模式 B（视频定节奏：video_targets 为每段视频真实秒数，
        提示词按秒数给字数约束，配音按自然语速，画面适配配音）。
        """
        # 状态属于单次任务，不能跨 run() 串味（否则上一条的降级告警会出现在下一条）
        self.asset_warning = ""
        job = self.job_dir(topic)
        job.mkdir(parents=True, exist_ok=True)
        timeout = float(self.cfg.get("pipeline", "lock_timeout_seconds", 10) or 10)
        with JobLock(job / ".pipeline.lock", timeout=timeout):
            with job_log(job.name):
                return self._run_unlocked(
                    topic, progress, force=force, local_files=local_files,
                    context=context, content_type=content_type,
                    asset_keywords=asset_keywords, speaker=speaker,
                    bilingual=bilingual, speaker_en=speaker_en,
                    controller=controller, script_data=script_data,
                    script_reply=script_reply, en_data=en_data, en_reply=en_reply,
                    mode=mode, video_targets=video_targets, bgm=bgm,
                    bgm_volume=bgm_volume, video_size=video_size,
                )

    def _run_unlocked(
        self, topic: str, progress: Progress | None = None, *, force: bool = False,
        local_files: list[str] | None = None, context: str = "",
        content_type: str = "", asset_keywords: str = "", speaker: str = "",
        bilingual: bool | None = None, speaker_en: str = "",
        controller: TaskController | None = None,
        script_data: dict[str, Any] | None = None, script_reply: str = "",
        en_data: dict[str, Any] | None = None, en_reply: str = "",
        mode: str = "text", video_targets: list[float] | None = None,
        bgm: str = "", bgm_volume: float | None = None, video_size: str = "",
    ) -> Result:
        plan = resolve_content_type(self.cfg, override=content_type)
        # 尺寸预设只作用于本次任务实例（Pipeline 每个后台任务单独 new，不污染全局 cfg）
        self.cfg = apply_video_size(self.cfg, video_size)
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
        logger.info(f"任务开始：{topic}（force={force}，双语={bilingual}）")
        if force:
            for f in (
                "script.json", "script.meta.json", "script_en.json", "script_en.meta.json",
                "assets.json", "assets.meta.json", "slice.json",
                "voice.wav", "voice.json", "subtitle.srt",
                "voice_en.wav", "voice_en.json", "subtitle_en.srt",
            ):
                try:
                    (job / f).unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning(f"强制重生成：跳过清理 {f}：{exc}")
            for suffix in ("", "_en"):
                out = self.cfg.path_for("output", f"{self._slug(topic)}{suffix}.mp4")
                for p in (out, out.parent / f".{out.stem}.render.json"):
                    try:
                        p.unlink(missing_ok=True)
                    except OSError as exc:
                        logger.warning(f"强制重生成：跳过清理 {p.name}：{exc}")
        ck(1, "准备脚本")
        script = self.step_script(
            topic, job, progress, context=context, plan=plan,
            asset_keywords=asset_keywords, script_data=script_data,
            script_reply=script_reply, mode=mode, video_targets=video_targets,
        )
        ck(2, "准备素材")
        assets = self.step_assets(script, job, progress, local_files=local_files, controller=controller)
        ck(3, "生成配音")
        voice = self.step_voice(script, job, progress, speaker=speaker, controller=controller)
        # 视频配旁白：拿到每句真实时长后，才按它把源视频切成对应段
        assets = self.step_slice(
            assets, voice, job, progress, mode=mode, local_files=local_files,
        )
        ck(4, "生成字幕")
        srt = self.step_subtitle(voice, job, progress)
        ck(5, "合成中文视频")
        video = self.step_compose(
            assets, script, voice, srt, topic, progress, mode=mode,
            bgm=bgm, bgm_volume=bgm_volume,
        )
        video_duration = round(probe_duration(video), 2)
        caption_chars = sum(len(str(s.text or "")) for s in voice.segments)
        alignment = {
            "content_type": plan["label"],
            "mode": str(mode or "text"),
            "video_targets": [round(float(v), 2) for v in (video_targets or []) if v],
            "speaker": str(speaker or self.cfg.get("cosyvoice", "speaker", "中文女") or "中文女"),
            "video_size": (
                f"{int(self.cfg.get('video', 'width', 1080) or 1080)}"
                f"x{int(self.cfg.get('video', 'height', 1920) or 1920)}"
            ),
            "topic_relevance": round(self._topic_relevance(topic, script), 2),
            "target_seconds": plan["duration"],
            "range": f"{plan['min']}-{plan['max']}s",
            # 是否落在建议区间仅作提示，不影响对齐判定：成片以配音真实时长为准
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
        )
        if not aligned:
            logger.warning(f"链路未完全对齐：{alignment}")

        video_en_path = ""
        srt_en_path = ""
        duration_en = 0.0
        en_warning = ""
        en_skipped = ""
        # 用户开了双语但没写英文稿：这是可预期的「这次不做英文版」，不是失败。
        # 若让它走 step_localize 抛 ReplyError，会被当成失败 → 界面提示补做 →
        # 补做复用同一份「无英文稿」参数 → 必然再次失败，形成死循环。
        if (
            bilingual and not self.mock and en_data is None
            and not str(en_reply or "").strip()
        ):
            en_skipped = "这次没有英文稿，只做了中文版；想要英文版请先写英文稿"
            bilingual = False
            logger.info(f"跳过英文版：{en_skipped}")
        if bilingual:
            try:
                ck(6, "准备英文脚本")
                en_script = self.step_localize(
                    script, job, progress, en_data=en_data, en_reply=en_reply,
                )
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
                srt_en = self.step_subtitle(voice_en, job, progress, suffix="_en", lang="en")
                ck(9, "合成英文视频")
                video_en = self.step_compose(
                    assets, en_script, voice_en, srt_en, topic, progress,
                    suffix="_en", mode=mode, bgm=bgm, bgm_volume=bgm_volume,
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
                # 留完整堆栈，避免「只看到中文、却查不到英文为什么没出」的静默降级
                logger.opt(exception=exc).warning(en_warning)
            if bilingual and not video_en_path and not en_warning:
                # 兜底：即使异常被吞或链路中途挂起后恢复，也必须给出明确提示
                en_warning = "英文版未产出成片（链路未完成）"
                logger.warning(en_warning)

        logger.info(
            f"任务完成：耗时 {round(time.time() - started, 1)}s，"
            f"对齐={aligned}，中文 {video_duration}s" +
            (f" / 英文 {duration_en}s" if bilingual else "")
        )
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
                "script": "mock" if self.mock else "manual-bridge",
                "assets": (
                    "local-normalized" if local_files else
                    ("mock" if self.mock else str(self.cfg.get("pipeline", "asset_source", "auto")))
                ),
                "tts": voice.engine,
                "asset_warning": self.asset_warning,
                "alignment": alignment,
                "aligned": aligned,
                "english_warning": en_warning,
                "english_skipped": en_skipped,
            },
            bilingual=bilingual,
            video_en=video_en_path,
            srt_en=srt_en_path,
            duration_en=duration_en,
        )
