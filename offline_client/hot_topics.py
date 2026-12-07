"""热门选题：生成提示词 → 用户复制到任意 AI 客户端 → 粘贴回复 → 校验并缓存。

边界说明：
- AI 回复只作为选题参考，data_source 明确标注来源，不宣称真实播放量，也不伪造数据。
- 解析失败会明确报错，不会用内置假选题冒充结果。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

from .assistant import (
    ReplyError, has_template_markers, looks_like_topics, parse_topics_reply,
    topics_prompt,
)
from .config import Config
from .utils import read_json, stable_id, write_json_atomic

TOPICS_CACHE = "hot_topics.json"

# 短视频常见内容方向：界面下拉直接选，不必手打；用户也可以选「自己填（自定义）」。
# 顺序按常见度排，第一项与 [hot].category 默认值一致。
VIDEO_CATEGORIES: tuple[str, ...] = (
    "宠物", "美食", "搞笑", "情感", "美妆护肤", "穿搭", "母婴育儿",
    "健身运动", "旅行", "数码科技", "汽车", "家居装修", "游戏",
    "知识科普", "职场", "教育", "读书", "音乐", "影视", "摄影",
    "手工DIY", "三农", "财经", "心理健康", "历史", "健康养生",
    "探店", "生活技巧", "创业", "二次元",
)
CUSTOM_CATEGORY = "自己填（自定义）"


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
        self.cache_path = config.path_for("cache", TOPICS_CACHE)

    def _cache_path(self, label: str = "") -> Path:
        """按内容方向隔离缓存：换方向不会看到上一个方向的旧选题。"""
        label = str(label or "").strip()
        if not label:
            return self.cache_path
        return self.cfg.path_for("cache", f"hot_topics_{stable_id(label)}.json")

    def params(
        self, category: str, *, count: int | None = None,
        lookback_days: int | None = None,
    ) -> tuple[str, int, int]:
        """统一解析选题参数，prompt() 与 ingest() 共用。"""
        label = str(category or "").strip() or str(
            self.cfg.get("hot", "category", "宠物") or "宠物"
        )
        days = max(1, int(lookback_days or self.cfg.get("hot", "lookback_days", 7) or 7))
        limit = max(1, int(count or self.cfg.get("hot", "plan_count", 3) or 3))
        return label, limit, days

    def prompt(
        self, category: str, *, count: int | None = None,
        lookback_days: int | None = None,
    ) -> str:
        """第一步：给用户复制到任意 AI 客户端的提示词。"""
        label, limit, days = self.params(category, count=count, lookback_days=lookback_days)
        return topics_prompt(label, limit, days)

    def ingest(
        self, category: str, reply: str, *, count: int | None = None,
        lookback_days: int | None = None,
    ) -> dict[str, Any]:
        """第二步：把用户粘回来的回复校验、整理、缓存。"""
        label, limit, _ = self.params(category, count=count, lookback_days=lookback_days)
        data = parse_topics_reply(reply)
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
            raise ReplyError(
                "这次回复里没有可用的选题。请让 AI 按原来的要求重新列几个，再粘回来。"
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
