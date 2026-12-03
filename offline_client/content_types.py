"""短视频内容类型 → 建议时长与核心逻辑。

取值来自运营经验表，只作为生成目标；用户可以在 config.toml 覆盖时长和分镜数。
"""
from __future__ import annotations

from typing import Any

from .config import Config

CONTENT_TYPES: dict[str, dict[str, Any]] = {
    "talk": {
        "label": "纯口播干货", "min": 40, "max": 60, "recommended": 50,
        "logic": "讲透一个完整观点的最小容量",
    },
    "tutorial": {
        "label": "教程/步骤", "min": 60, "max": 90, "recommended": 75,
        "logic": "步骤演示需要完整，讲不完不如不讲",
    },
    "story": {
        "label": "剧情/反转", "min": 45, "max": 75, "recommended": 60,
        "logic": "需要足够的铺垫才能形成反转效果",
    },
    "review": {
        "label": "探店/测评", "min": 45, "max": 60, "recommended": 50,
        "logic": "刚好放下亮点展示与劝退提示",
    },
    "pet": {
        "label": "宠物/搞笑", "min": 10, "max": 25, "recommended": 18,
        "logic": "笑点靠瞬间爆发，拖长节奏就会流失观众",
    },
    "knowledge": {
        "label": "知识科普", "min": 60, "max": 120, "recommended": 90,
        "logic": "受众耐心相对较高，且容易获得高收藏率",
    },
    "sales": {
        "label": "带货/种草", "min": 30, "max": 60, "recommended": 45,
        "logic": "快速打中痛点和卖点，过长会降低转化率",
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
        "duration": duration,
        "shots": shots,
        "in_range": int(item["min"]) <= duration <= int(item["max"]),
    }
