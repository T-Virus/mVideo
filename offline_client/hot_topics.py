"""热门选题发现：让豆包联网检索近期趋势，取回后落到本地缓存。

边界说明：
- 豆包桌面版没有平台榜单接口，这里让它「联网检索 + 归纳趋势」，结果只作为
  选题参考，data_source 明确标注来源，不宣称真实播放量，也不伪造数据。
- 取回失败会明确报错，不会改用付费服务，也不会用内置假选题冒充结果。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from loguru import logger

from .config import Config
from .doubao import DoubaoDesktop, has_template_markers
from .utils import read_json, stable_id, write_json_atomic

TOPICS_CACHE = "hot_topics.json"


# 选题 prompt 独有的片段：出现在字段值里说明复制到了 prompt 或历史对话
_HOT_PROMPT_MARKERS = (
    "只输出严格 JSON", "不要 markdown", "data_source", "topics:[",
    "why_hot", "hook", "keywords", "请联网检索", "每个方向只输出",
)


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def looks_like_topics(data: dict[str, Any]) -> bool:
    """严格校验：必须是中文真实选题，不能是 prompt 回显、半截或污染结果。"""
    if not isinstance(data, dict):
        return False
    items = data.get("topics") or data.get("plans") or []
    if not isinstance(items, list) or not items:
        return False
    text_parts = [str(data.get("data_source") or "")]
    for item in items:
        if not isinstance(item, dict):
            return False
        title = str(item.get("title") or "").strip()
        if not title or not _has_cjk(title) or has_template_markers(title):
            return False
        for key in ("title", "why_hot", "hook"):
            value = str(item.get(key) or "").strip()
            text_parts.append(value)
            if has_template_markers(value) or any(
                marker in value for marker in _HOT_PROMPT_MARKERS
            ):
                return False
        keywords = item.get("keywords")
        if keywords is not None and not isinstance(keywords, list):
            return False
    text = " ".join(text_parts)
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    latin = sum(1 for c in text if c.isalpha() and ord(c) < 128)
    return cjk / (cjk + latin) >= 0.3 if cjk + latin else False


class HotTopicService:
    def __init__(self, config: Config, *, mock: bool = False) -> None:
        self.cfg = config
        self.mock = mock
        self.doubao = DoubaoDesktop(config, mock=mock)
        self.cache_path = config.path_for("cache", TOPICS_CACHE)

    def _cache_path(self, label: str = "") -> Path:
        """按内容方向隔离缓存：换方向不会看到上一个方向的旧选题。"""
        label = str(label or "").strip()
        if not label:
            return self.cache_path
        return self.cfg.path_for("cache", f"hot_topics_{stable_id(label)}.json")

    def discover(
        self,
        category: str,
        *,
        count: int | None = None,
        lookback_days: int | None = None,
        wait_seconds: float | None = None,
        controller: Any | None = None,
    ) -> dict[str, Any]:
        """按内容方向检索近期热门选题，缓存到 storage/cache 并返回。"""
        label = str(category or "").strip() or str(
            self.cfg.get("hot", "category", "宠物") or "宠物"
        )
        days = max(1, int(lookback_days or self.cfg.get("hot", "lookback_days", 7) or 7))
        limit = max(1, int(count or self.cfg.get("hot", "plan_count", 3) or 3))
        wait = float(wait_seconds or self.cfg.get("hot", "wait_seconds", 90) or 90)
        end = date.today()
        start = end - timedelta(days=days)

        prompt = (
            f"你是短视频选题分析师。请联网检索 {start} 至 {end} 期间，"
            f"抖音/小红书/视频号上与「{label}」相关的高热度短视频内容，"
            f"归纳 {limit} 个可复制的选题方向。\n"
            "如果拿不到实时榜单数据，data_source 写「模型趋势判断，非平台实时榜单」，"
            "并基于已知的近期内容趋势给出方向；不要留空，不要编造具体播放量或点赞数。\n"
            "每个方向只输出 4 个字段：title(口语化中文标题，带好奇心钩子)、"
            "why_hot(一句话说明最近为什么火)、hook(前 3 秒钩子)、"
            "keywords(3 个英文素材关键词数组)。\n"
            "只输出严格 JSON：{\"data_source\":\"...\",\"topics\":["
            "{\"title\":\"\",\"why_hot\":\"\",\"hook\":\"\",\"keywords\":[]}]}，"
            "不要其他文字，不要 markdown 代码块。"
        )
        if not hasattr(self.doubao, "ask_json"):
            raise RuntimeError(
                "当前界面仍在运行旧版代码（DoubaoDesktop 没有 ask_json）。"
                "请关闭黑色的客户端控制台窗口，再双击「启动客户端.bat」重启，"
                "然后在浏览器按 Ctrl+F5 强制刷新后重试。"
            )
        if controller:
            controller.checkpoint(1, 2, "豆包正在联网检索热门方向")
        data = self.doubao.ask_json(
            prompt,
            validator=looks_like_topics,
            wait_seconds=wait,
            label="热门选题",
            controller=controller,
        )
        if controller:
            controller.checkpoint(2, 2, "整理热门选题")
        raw_items = data.get("topics") or data.get("plans") or []
        topics: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            keywords = item.get("keywords") or []
            if isinstance(keywords, str):
                keywords = [keywords]
            keywords = [str(k).strip() for k in keywords if str(k).strip()][:3]
            why_hot = str(item.get("why_hot") or "").strip()
            hook = str(item.get("hook") or "").strip()
            topics.append({
                "title": title,
                "why_hot": why_hot,
                "hook": hook,
                "keywords": keywords,
                "description": "｜".join(
                    part for part in (
                        why_hot,
                        f"前3秒钩子：{hook}" if hook else "",
                        f"素材关键词：{', '.join(keywords)}" if keywords else "",
                    ) if part
                ),
            })
            if len(topics) >= limit:
                break
        if not topics:
            raise RuntimeError(
                "豆包没有返回可用的热门选题（可能生成未完成或被折叠遮挡）。"
                f"请重试，或调大 [hot].wait_seconds（当前 {wait:.0f}s）。系统不会伪造热门数据。"
            )

        result = {
            "data_source": str(data.get("data_source") or "模型趋势判断，非平台实时榜单"),
            "category": label,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "topics": topics,
        }
        cache_path = self._cache_path(label)
        write_json_atomic(cache_path, result)
        logger.info(
            f"热门选题已缓存：{cache_path}（{len(topics)} 条，来源：{result['data_source']}）"
        )
        return result

    def cached(self, category: str = "", *, max_age_hours: float | None = None) -> dict[str, Any] | None:
        """读取指定方向的近期缓存；方向不符、过期或损坏一律视为无缓存。"""
        label = str(category or "").strip()
        paths = [self._cache_path(label)]
        if label:
            paths.append(self.cache_path)  # 兼容旧版单文件缓存
        for path in paths:
            data = read_json(path, label="热门选题缓存")
            if not isinstance(data, dict) or not looks_like_topics(data):
                continue
            cached_label = str(data.get("category") or "").strip()
            if label and cached_label and cached_label != label:
                continue
            ttl = float(
                max_age_hours
                if max_age_hours is not None
                else self.cfg.get("hot", "cache_max_age_hours", 24) or 24
            )
            if ttl > 0:
                try:
                    generated = datetime.fromisoformat(str(data.get("generated_at") or ""))
                except ValueError:
                    continue
                age_hours = (datetime.now() - generated).total_seconds() / 3600
                if age_hours > ttl:
                    logger.info(f"热门选题缓存已过期（{age_hours:.1f}h > {ttl:.0f}h）")
                    continue
            return data
        return None
