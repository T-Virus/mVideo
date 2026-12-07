"""手动桥接：提示词生成 + 回复解析 + 校验。AI 客户端无关。

界面给用户「复制给 AI → 把回复粘回来」两个动作，本模块负责：
- 生成客户端无关的自然语言提示词（豆包 / Kimi / ChatGPT / 本地模型都能用）
- 从粘贴文本里稳健地抽出结构化结果，容忍前后说明文字和 markdown 代码块
- 用语言闸门、主题契合度、prompt 回显检测守住结果质量

错误一律是给人看的短句，不把 JSON 解析堆栈丢给普通用户。
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Callable

from loguru import logger


# ---------------------------------------------------------------- 纯函数（自 doubao.py 迁入）
BUSINESS_KEYS = frozenset({
    "script", "storyboard", "title", "hashtags", "topics", "data_source",
    "content", "voiceover", "text", "plans",
})


def extract_json(
    text: str, validator: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """从粘贴文本里挑最像业务结果的 JSON 对象。

    容忍 ```json 代码块、前后说明文字、历史对话；有 validator 时优先取最后一个
    合规对象，避免误选 prompt 里的 JSON 模板。
    """
    if not text or not text.strip():
        raise ValueError("回复是空的")
    decoder = json.JSONDecoder()
    candidates: list[dict[str, Any]] = []
    idx = 0
    while True:
        start = text.find("{", idx)
        if start < 0:
            break
        try:
            obj, end = decoder.raw_decode(text[start:])
            if isinstance(obj, dict):
                candidates.append(obj)
                idx = start + end
                continue
        except ValueError:
            pass
        idx = start + 1

    def score(obj: dict[str, Any]) -> tuple[int, int, int, int]:
        return (
            int(bool(validator and validator(obj))),
            len(set(obj) & BUSINESS_KEYS),
            len(obj),
            len(json.dumps(obj, ensure_ascii=False)),
        )

    if validator:
        valid = [obj for obj in candidates if validator(obj)]
        if valid:
            return valid[-1]
    if not candidates:
        raise ValueError("没在回复里找到可用的内容块")
    return max(candidates, key=score)


TEMPLATE_MARKERS = (
    "完整口播文案", "具体画面内容", "视频标题", "标签1", "标签2",
    "特写/中景/全景", "2-4 个英文检索词", "该镜头对应的口播短句",
    "视觉化、可拍摄", "口语化、有节奏感", "严格输出 JSON",
    "storyboard 必须包含", "只输出 JSON", "不要 markdown",
    "约 {chars} 字", "约 180 字", "请生成一张图片",
)


def has_template_markers(text: str) -> bool:
    """判断文本是否只是提示词里的占位说明，而非真实创作内容。"""
    return any(marker in str(text) for marker in TEMPLATE_MARKERS)


def looks_like_result(data: dict[str, Any]) -> bool:
    """必须是真实脚本，不能是 prompt 里的 JSON 模板。"""
    content = str(
        data.get("script") or data.get("content")
        or data.get("voiceover") or data.get("text") or ""
    ).strip()
    if not content or has_template_markers(content):
        return False
    storyboard = data.get("storyboard")
    if isinstance(storyboard, list) and storyboard:
        for item in storyboard:
            if not isinstance(item, dict):
                continue
            if any(
                has_template_markers(str(item.get(k) or ""))
                for k in ("shot", "description", "asset_keyword", "caption")
            ):
                return False
    return True


def script_lang_ratio(data: dict[str, Any], lang: str) -> float:
    parts = [str(data.get("script") or "")]
    parts += [
        str(s.get("caption") or "")
        for s in data.get("storyboard", []) if isinstance(s, dict)
    ]
    text = " ".join(parts)
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    latin = sum(1 for c in text if c.isalpha() and ord(c) < 128)
    total = cjk + latin
    if not total:
        return 0.0
    return cjk / total if lang == "zh" else latin / total


def looks_like_zh_script(data: dict[str, Any]) -> bool:
    return looks_like_result(data) and script_lang_ratio(data, "zh") >= 0.7


def looks_like_en_script(data: dict[str, Any]) -> bool:
    return looks_like_result(data) and script_lang_ratio(data, "en") >= 0.7


_HOT_PROMPT_MARKERS = (
    "只输出严格 JSON", "不要 markdown", "data_source", "topics:[",
    "why_hot", "hook", "keywords", "请联网检索", "每个方向只输出",
)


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
        if not title or not any("\u4e00" <= ch <= "\u9fff" for ch in title):
            return False
        if has_template_markers(title):
            return False
        for key in ("title", "why_hot", "hook"):
            value = str(item.get(key) or "").strip()
            text_parts.append(value)
            if has_template_markers(value) or any(
                marker in value for marker in _HOT_PROMPT_MARKERS
            ):
                return False
        if item.get("keywords") is not None and not isinstance(item.get("keywords"), list):
            return False
    text = " ".join(text_parts)
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    latin = sum(1 for c in text if c.isalpha() and ord(c) < 128)
    return cjk / (cjk + latin) >= 0.3 if cjk + latin else False


# ---------------------------------------------------------------- 提示词
SCRIPT_TAIL = """只输出一个 JSON 对象，键名固定，值为你创作的真实内容。
不要复述上面的要求，不要 markdown 代码块，不要留空值：
{"script":"","storyboard":[{"scene":1,"shot":"","description":"","asset_keyword":"","caption":""}],"title":"","hashtags":[]}"""


def script_prompt(
    topic: str, *, content_type: str = "口播讲解", logic: str = "",
    style: str = "像跟朋友聊天一样讲清楚，口语化、自然、有画面感",
    duration: int = 50, shots: int = 6, context: str = "",
    asset_keywords: str = "", per_shot_seconds: list[float] | None = None,
) -> str:
    """生成中文脚本提示词（用户复制给任意 AI 客户端的话）。

    用大白话写，不暴露内部字段概念；logic 仅为兼容保留，不再注入提示词。
    per_shot_seconds 传入时（模式 B）按每段视频真实时长给出字数约束，
    让 AI 从源头就写对长度，不靠后期变速硬凑。
    """
    lines = [
        "帮我写一条竖屏短视频的口播稿，主题是「" + topic + "」。",
        "怎么写：用" + (content_type or "口播讲解") + "的方式。",
    ]
    if style:
        lines.append("想要的感觉：" + style + "。")
    if asset_keywords:
        lines.append("找画面素材时可以参考这些词：" + asset_keywords + "。")
    if context:
        lines.append("补充情况：" + context + "。")
    lines += [
        f"分镜数量：必须正好 {shots} 个，scene 从 1 连续编号",
        "每个分镜口播：按内容自然写完整，不要写任何说明文字",
    ]
    if per_shot_seconds and len(per_shot_seconds) >= shots:
        lines.append("每段画面的真实时长如下，按中文约 4 字/秒给出口播字数（可略短，不要超出）：")
        for i, sec in enumerate(per_shot_seconds[:shots], 1):
            lines.append(f"  第 {i} 段 {sec:.1f} 秒 → 口播约 {max(4, int(sec * 4))} 字")
        lines.append("宁可少写几个字留自然停顿，也不要写满到念不完。")
    else:
        lines.append(f"参考时长：约 {duration} 秒（仅供参考，不要为凑时长压缩或堆砌文字）")
    lines += [
        "写作要求（违反即任务失败）：",
        "- 必须围绕「主题」本身展开，不得改写成别的选题；上面的主题就是唯一标题来源",
        "- script 是完整口播正文，必须紧扣主题，写出真实、具体的信息和例子",
        "- storyboard 每个镜头都要有具体画面描述和该镜头的口播短句，短句按顺序连起来就是 script",
        "- asset_keyword 共 2-4 个英文词空格分隔，优先使用上面给的素材参考词",
        "- 每个镜头的主体、场景必须与主题一致，不要出现主题里没有的主体",
        "- shot 只能填写：特写、中景、全景、俯拍、推近、拉远 之一",
        "- title 必须体现主题中的核心对象和问题；hashtags 是 2-3 个相关话题标签",
        SCRIPT_TAIL,
    ]
    return "\n".join(lines)


LOCALIZE_TAIL = """Output ONLY one JSON object with the same keys:
{{"script":"","storyboard":[{{"scene":1,"shot":"","description":"","asset_keyword":"","caption":""}}],"title":"","hashtags":[]}}

Chinese script JSON:
{script_json}"""


def localize_prompt(
    script: dict[str, Any], seconds: int = 50,
    per_shot_seconds: list[float] | None = None,
) -> str:
    payload = {k: script.get(k) for k in ("title", "script", "storyboard", "hashtags")}
    lines = [
        "Rewrite the following Chinese short-video script into natural, idiomatic English",
        "for an English-speaking audience. Do NOT translate word by word; localize the expression",
        "while keeping exactly the same facts, structure and number of shots.",
    ]
    if per_shot_seconds and any(v for v in per_shot_seconds):
        lines.append(
            "Each shot has a real on-screen duration below. Aim for roughly 2.5 English words"
            " per second per shot (a little shorter is fine, longer is not) so the English"
            " voiceover still fits the same visuals at a natural pace."
        )
        for i, sec in enumerate(per_shot_seconds, 1):
            if sec:
                lines.append(f"  Shot {i}: {sec:.1f}s -> about {max(3, int(sec * 2.5))} words")
    else:
        lines.append(
            f"Reference duration is about {seconds} seconds only; never cut, pad or speed up"
            " wording to hit it."
        )
    lines += [
        "Keep the same visual descriptions and asset_keyword for each shot; rewrite only the",
        "voiceover text (script, caption) and the title/hashtags in English.",
        "Do not invent new facts.",
        LOCALIZE_TAIL.format(script_json=json.dumps(payload, ensure_ascii=False)),
    ]
    return "\n".join(lines)


def topics_prompt(category: str, count: int = 3, days: int = 7) -> str:
    end = date.today()
    start = date.fromordinal(end.toordinal() - days)
    return (
        f"你是短视频选题分析师。请联网检索 {start} 至 {end} 期间，"
        f"抖音/小红书/视频号上与「{category}」相关的高热度短视频内容，"
        f"归纳 {count} 个可复制的选题方向。\n"
        "如果拿不到实时榜单数据，data_source 写「模型趋势判断，非平台实时榜单」，"
        "并基于已知的近期内容趋势给出方向；不要留空，不要编造具体播放量或点赞数。\n"
        "每个方向只输出 4 个字段：title(口语化中文标题，带好奇心钩子)、"
        "why_hot(一句话说明最近为什么火)、hook(前 3 秒钩子)、"
        "keywords(3 个英文素材关键词数组)。\n"
        "只输出严格 JSON：{\"data_source\":\"...\",\"topics\":["
        "{\"title\":\"\",\"why_hot\":\"\",\"hook\":\"\",\"keywords\":[]}]}，"
        "不要其他文字，不要 markdown 代码块。"
    )


def visual_prompt(description: str, shot: str = "中景", keyword: str = "") -> str:
    """单个镜头的画面提示词，给用户复制到任意出图工具。"""
    return (
        f"竖屏 9:16 短视频画面，{shot}，{description}。"
        + (f"画面主体参考：{keyword}。" if keyword else "")
        + "真实照片质感，光线自然，主体清晰，不要文字、不要水印、不要边框。"
    )


# ---------------------------------------------------------------- 回复解析
class ReplyError(ValueError):
    """给用户看的人话错误，message 不含 JSON / 堆栈 / 术语。"""


def parse_script_reply(
    text: str, *, lang: str = "zh", validator: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any]:
    """解析脚本回复。lang=zh 时拒绝英文稿，lang=en 时拒绝中文稿。"""
    try:
        data = extract_json(text, validator=validator or looks_like_result)
    except ValueError as exc:
        raise ReplyError("没认出来这段回复，请把 AI 的原回复完整复制一次再试。") from exc
    if not isinstance(data, dict):
        raise ReplyError("没认出来这段回复，请把 AI 的原回复完整复制一次再试。")
    ratio = script_lang_ratio(data, lang)
    if ratio < 0.7:
        want = "中文" if lang == "zh" else "英文"
        raise ReplyError(
            f"这次回复看起来不是{want}稿（{want}内容太少）。"
            f"请让 AI 重新写一遍，再把回复完整粘回来。"
        )
    if has_template_markers(str(data.get("script") or "")):
        raise ReplyError(
            "粘回来的像是给 AI 的要求，不是它写好的稿子。"
            "请复制 AI 回复的正文，不要连输入框里的内容一起复制。"
        )
    return data


def parse_topics_reply(text: str) -> dict[str, Any]:
    try:
        data = extract_json(text, validator=looks_like_topics)
    except ValueError as exc:
        raise ReplyError("没认出来这段回复，请把 AI 的原回复完整复制一次再试。") from exc
    if not looks_like_topics(data):
        raise ReplyError(
            "这次回复里没有可用的选题。请让 AI 按原来的要求重新列几个，再粘回来。"
        )
    return data


def read_reply_file(path: str | Path) -> str:
    """支持从 .txt / .json 文件读入回复，避免长文本粘贴不便。"""
    p = Path(path).expanduser()
    if not p.is_file():
        raise ReplyError(f"找不到文件：{p.name}")
    if p.suffix.lower() not in (".txt", ".json", ".md"):
        raise ReplyError("只支持 txt、json、md 文件。")
    try:
        return p.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return p.read_text(encoding="gbk", errors="replace")


def friendly_error(exc: Exception) -> str:
    """把任何解析异常收敛成一句人话。"""
    if isinstance(exc, ReplyError):
        return str(exc)
    logger.opt(exception=exc).warning("回复解析异常")
    return "这次没能认出来，请把 AI 的原回复完整复制一次再试。"
