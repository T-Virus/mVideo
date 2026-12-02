"""热门选题发现：让豆包联网检索近期趋势，取回后落到本地缓存。

边界说明：
- 豆包桌面版没有平台榜单接口，这里让它「联网检索 + 归纳趋势」，结果只作为
  选题参考，data_source 明确标注来源，不宣称真实播放量，也不伪造数据。
- 取回失败会明确报错，不会改用付费服务，也不会用内置假选题冒充结果。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Any

from loguru import logger

from .config import Config
from .doubao import DoubaoDesktop, has_template_markers

TOPICS_CACHE = "hot_topics.json"


def looks_like_topics(data: dict[str, Any]) -> bool:
    """判断 JSON 是否为带有效标题的选题列表（也会识别 plans 别名）。"""
    items = data.get("topics") or data.get("plans") or []
    if not isinstance(items, list):
        return False
    return any(
        isinstance(item, dict)
        and str(item.get("title") or "").strip()
        and not any(
            has_template_markers(str(item.get(k) or ""))
            for k in ("title", "why_hot", "hook")
        )
        for item in items
    )


class HotTopicService:
    def __init__(self, config: Config, *, mock: bool = False) -> None:
        self.cfg = config
        self.mock = mock
        self.doubao = DoubaoDesktop(config, mock=mock)
        self.cache_path = config.path_for("cache", TOPICS_CACHE)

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
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        logger.info(
            f"热门选题已缓存：{self.cache_path}（{len(topics)} 条，来源：{result['data_source']}）"
        )
        return result

    def cached(self) -> dict[str, Any] | None:
        """读取上次发现结果；缓存损坏时视为无缓存。"""
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not looks_like_topics(data):
            return None
        return data
