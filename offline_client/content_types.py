"""短视频内容类型 → 建议时长与核心逻辑。

取值来自运营经验表，只作为生成目标；用户可以在 config.toml 覆盖时长和分镜数。
"""
from __future__ import annotations

from typing import Any

from .config import Config

# 统一为「拍法」维度：怎么讲这个故事，而不是讲什么题材。
# 题材由第一步的「找点子」决定，这里不再放「宠物/搞笑」这类方向词。
CONTENT_TYPES: dict[str, dict[str, Any]] = {
    "talk": {
        "label": "口播讲解", "min": 40, "max": 60, "recommended": 50,
        "logic": "讲透一个完整观点的最小容量",
        "style": "像跟朋友聊天一样讲清楚，口语化、自然、有画面感",
    },
    "tutorial": {
        "label": "步骤教程", "min": 60, "max": 90, "recommended": 75,
        "logic": "步骤演示需要完整，讲不完不如不讲",
        "style": "一步一步讲明白，节奏清楚、好懂、能跟着做",
    },
    "story": {
        "label": "剧情演绎", "min": 45, "max": 75, "recommended": 60,
        "logic": "需要足够的铺垫才能形成反转效果",
        "style": "像讲故事一样有起伏，有铺垫和一个小反转",
    },
    "review": {
        "label": "测评对比", "min": 45, "max": 60, "recommended": 50,
        "logic": "刚好放下亮点展示与劝退提示",
        "style": "真实体验式，亮点和缺点都说，口语化、不夸张",
    },
    "knowledge": {
        "label": "知识科普", "min": 60, "max": 120, "recommended": 90,
        "logic": "受众耐心相对较高，且容易获得高收藏率",
        "style": "把知识讲得有趣又好懂，多用具体例子和画面",
    },
    "sales": {
        "label": "种草推荐", "min": 30, "max": 60, "recommended": 45,
        "logic": "快速打中痛点和卖点，过长会降低转化率",
        "style": "先说痛点再说好在哪，真诚分享、节奏快",
    },
}


# 注意：推荐时长只是运营建议，不是必须达成的硬指标。
# 脚本按主题自然写完整，成片时长 = 配音真实时长（正常语速，不加速）；
# 有偏差时调整的是画面分段长度，绝不倒推字数删改文案、删字幕或提高播报速率。


def get(key: str) -> dict[str, Any]:
    return CONTENT_TYPES.get(str(key).strip().lower()) or CONTENT_TYPES["talk"]


def resolve(cfg: Config, override: str = "") -> dict[str, Any]:
    """按配置/覆盖值解析目标时长与分镜数，0 表示自动。"""
    key = str(override or cfg.get("script", "content_type", "talk") or "talk").strip().lower()
    item = dict(get(key))
    raw_duration = int(cfg.get("script", "duration_seconds", 0) or 0)
    raw_shots = int(cfg.get("script", "shot_count", 0) or 0)
    duration = raw_duration if raw_duration > 0 else int(item["recommended"])
    shots = raw_shots if raw_shots > 0 else max(3, min(15, round(duration / 7)))
    return {
        "key": key if key in CONTENT_TYPES else "talk",
        "label": item["label"],
        "min": int(item["min"]),
        "max": int(item["max"]),
        "recommended": int(item["recommended"]),
        "logic": str(item["logic"]),
        "style": str(item["style"]),
        "duration": duration,
        "shots": shots,
        "in_range": int(item["min"]) <= duration <= int(item["max"]),
    }
