"""兼容层：旧代码从 doubao 导入的纯函数，现已统一放在 assistant.py。

豆包 GUI 自动化（窗口激活、坐标点击、复制/下载按钮、DPI 缩放、校准）
已于手动桥接改造中整体移除。提示词由界面给出，用户复制到任意 AI 客户端，
再把回复粘贴回来；图片/视频由用户自行下载上传。

保留本模块只为不破坏既有脚本的 import 路径，新代码请直接从 .assistant 导入。
"""
from __future__ import annotations

from .assistant import (  # noqa: F401
    BUSINESS_KEYS,
    TEMPLATE_MARKERS,
    extract_json,
    has_template_markers,
    looks_like_en_script,
    looks_like_result,
    looks_like_topics,
    looks_like_zh_script,
    script_lang_ratio,
)
