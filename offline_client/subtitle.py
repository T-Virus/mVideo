"""字幕生成：配音逐句时间轴 → SRT。

折行算法经过实机验证（720×1280 / FontSize=12）：
- jieba 词边界 + 重叠词保护，避免切断"为什么""它们"
- 虚词不入行首，两行长度均衡
- 每行严格不超宽，否则 libass 会二次折行挤成 3 行
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Callable

from loguru import logger

from .utils import atomic_write_text

try:
    import jieba

    for _w in ("为什么", "因为", "所以", "但是", "其实", "就是", "时候", "一个"):
        jieba.add_word(_w)
    _HAS_JIEBA = True
except Exception:
    _HAS_JIEBA = False

MAX_LINES = 2
MAX_CJK_PER_LINE = 17  # 1080 宽 / FontSize=13 时约 17 字，留两侧余量

_HARD_PUNCT = "，。！？；、,.!?;:"
_AFTER_CHARS = "的了是在和与就也都而但着过地得么"
_SOFT_BREAKS = (
    "为什么", "因为", "所以", "但是", "而且", "然后", "如果", "虽然", "不过",
    "其实", "就是", "还有", "以及", "或者", "可以", "不是", "没有", "什么",
    "怎么", "时候", "自己", "一个", "我们", "你们", "他们", "这个", "那个",
    "已经", "正在", "一直", "总是", "而是", "并且", "于是", "因此", "其中",
    "第一", "第二", "第三", "最后", "首先", "接着", "同时", "当然", "真正",
)


def _fmt_time(sec: float) -> str:
    sec = max(0.0, sec)
    h, m = int(sec // 3600), int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms == 1000:
        ms, s = 0, s + 1
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _display_len(text: str) -> float:
    return sum(0.55 if ord(ch) < 128 else 1.0 for ch in text)


@lru_cache(maxsize=16)
def _load_font(path: str, size: int):
    from PIL import ImageFont

    return ImageFont.truetype(path, size)


def default_font_path(name: str = "") -> str:
    """按字体名或路径找到可用字体文件；找不到返回空串，回退字符估算。"""
    candidates = [str(name or "").strip()]
    fonts_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    candidates += [
        str(fonts_dir / "msyh.ttc"),
        str(fonts_dir / "simhei.ttf"),
        str(fonts_dir / "arial.ttf"),
        str(fonts_dir / "Arial.ttf"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return ""


def pixel_measure(font_path: str, size: int) -> Callable[[str], float] | None:
    """按真实字形测量文本宽度，返回值以字号为单位（中文约 1.0）。

    字体不可用时返回 None，调用方回退到 _display_len 估算。
    """
    if not font_path or not Path(font_path).is_file():
        return None
    try:
        font = _load_font(str(Path(font_path).resolve()), int(size))
    except Exception:
        return None
    cache: dict[str, float] = {}

    def measure(text: str) -> float:
        if text not in cache:
            cache[text] = float(font.getlength(text)) / float(size)
        return cache[text]

    return measure


def _limit_index(text: str, max_width: float) -> int:
    acc, limit = 0.0, 0
    for i, ch in enumerate(text):
        acc += 0.55 if ord(ch) < 128 else 1.0
        if acc > max_width + 1e-6:
            break
        limit = i + 1
    return max(1, limit)


def _soft_starts(text: str) -> set[int]:
    """词首断点；剔除被更长词包住的位置（如"什么"落在"为什么"内部）。"""
    spans: list[tuple[int, int]] = []
    for w in _SOFT_BREAKS:
        start = 0
        while True:
            i = text.find(w, start)
            if i < 0:
                break
            spans.append((i, i + len(w)))
            start = i + 1
    if not spans:
        return set()
    protected: set[int] = set()
    for s, e in spans:
        protected.update(range(s + 1, e))
    return {s for s, _ in spans} - protected


@lru_cache(maxsize=1024)
def _jieba_starts(text: str) -> frozenset[int]:
    if not _HAS_JIEBA:
        return frozenset()
    starts: set[int] = set()
    pos = 0
    for w in jieba.cut(text):
        if w:
            starts.add(pos)
            pos += len(w)
    return frozenset(starts)


def _candidate_cuts(text: str) -> set[int]:
    cands = set(_jieba_starts(text)) | set(_soft_starts(text))
    for i, ch in enumerate(text):
        if ch in _HARD_PUNCT or ch == " ":
            cands.add(i + 1)
        elif ch in _AFTER_CHARS:
            cands.add(i + 1)
    return {c for c in cands if 2 <= c <= len(text) - 2}


def _avoid_leading_particle(text: str, cut: int) -> int:
    for _ in range(2):
        if 0 < cut < len(text) - 1 and text[cut] in _AFTER_CHARS:
            cut += 1
        else:
            break
    return cut


def _find_cut(text: str, max_width: float) -> int:
    limit = _limit_index(text, max_width)
    if limit >= len(text):
        return len(text)
    for i in range(limit, 2, -1):
        if text[i - 1] in _HARD_PUNCT or text[i - 1] == " ":
            return i
    valid = [c for c in _candidate_cuts(text) if 3 <= c <= limit]
    if valid:
        return _avoid_leading_particle(text, max(valid))
    return limit


def _balanced_cut(text: str, target: float) -> int:
    cands = _candidate_cuts(text)
    if not cands:
        return _avoid_leading_particle(
            text, max(1, min(len(text) - 1, _limit_index(text, target)))
        )
    cut = min(cands, key=lambda c: abs(_display_len(text[:c]) - target))
    return _avoid_leading_particle(text, cut)


def _wrap_strict(text: str, max_width: int = MAX_CJK_PER_LINE) -> list[str]:
    text = text.strip()
    if not text:
        return []
    total = _display_len(text)
    if total <= max_width:
        return [text]
    if total <= max_width * MAX_LINES:
        # 先按"两行尽量等长"找切点；若切点让某一行超宽，
        # 再遍历所有合法断点，找出能让两行都放得下的那一个。
        candidates = [_balanced_cut(text, total / 2)]
        candidates += sorted(
            _candidate_cuts(text), key=lambda c: abs(_display_len(text[:c]) - total / 2)
        )
        for cut in candidates:
            a, b = text[:cut].strip(" ，,、"), text[cut:].strip(" ，,、")
            if a and b and _display_len(a) <= max_width and _display_len(b) <= max_width:
                return [a, b]
    lines: list[str] = []
    rest = text
    while rest and len(lines) < MAX_LINES:
        if _display_len(rest) <= max_width:
            lines.append(rest)
            rest = ""
            break
        cut = _find_cut(rest, max_width)
        seg = rest[:cut].strip(" ，,、")
        if seg:
            lines.append(seg)
        rest = rest[cut:].strip(" ，,、")
    if rest:
        lines.append(rest)
    merged: list[str] = []
    for ln in lines:
        if merged and _display_len(ln) <= 2 and not re.search(r"[\w\u4e00-\u9fff]", ln):
            merged[-1] += ln
        else:
            merged.append(ln)
    return merged


def text_to_caption_lines(text: str, max_width: int = MAX_CJK_PER_LINE) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    queue, result, guard = [text], [], 0
    while queue and guard < 24:
        guard += 1
        block = queue.pop(0).strip()
        if not block:
            continue
        lines = _wrap_strict(block, max_width)
        if len(lines) <= MAX_LINES and all(_display_len(ln) <= max_width for ln in lines):
            result.append("\n".join(lines))
            continue
        if len(block) <= 2:
            result.append(block)
            continue
        mid = _find_cut(block, _display_len(block) / 2)
        if mid <= 0 or mid >= len(block):
            mid = max(1, len(block) // 2)
        left, right = block[:mid].strip(" ，,、"), block[mid:].strip(" ，,、")
        if not left or not right:
            result.append("\n".join(lines[:MAX_LINES]))
            continue
        queue.insert(0, right)
        queue.insert(0, left)
    return result


_BREAK_CHARS = "，,、。！？；：.!?;: "


def _split_single_line(
    text: str, max_width: float, measure: Callable[[str], float] | None = None,
) -> list[str]:
    """把长句切成多条单行字幕：只决定在哪里换行，不增删任何一个字符（含标点）。

    旧实现用正则抽词块，把「，」「、」等标点直接丢掉，字幕文字因此被删减；
    这里改成逐字符扫描，标点跟随前一句，行首不会出现孤立标点。
    measure 可选：按真实字体字形测量宽度（默认按中英文字符数估算）。
    """
    measure = measure or _display_len
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    if measure(text) <= max_width:
        return [text]

    soft_breaks = set(_jieba_starts(text)) | set(_soft_starts(text))
    lines: list[str] = []
    buf: list[str] = []
    width = 0.0
    last_break = 0
    for i, ch in enumerate(text):
        # 词首要切在它之前；标点要留在上一行，切在它之后
        if i in soft_breaks:
            last_break = len(buf)
        buf.append(ch)
        width += measure(ch)
        if ch in _BREAK_CHARS:
            last_break = len(buf)
        if width <= max_width or len(buf) <= 1:
            continue
        if last_break == len(buf):
            # 标点恰好落在行尾，允许一行略微超宽，也不把标点甩到下一行行首
            continue
        cut = last_break if last_break > 0 else len(buf) - 1
        seg = "".join(buf[:cut]).strip(" ")
        if seg:
            lines.append(seg)
        rest = "".join(buf[cut:]).lstrip(" ")
        buf = list(rest)
        width = measure(rest)
        last_break = 0
    tail = "".join(buf).strip(" ")
    if tail:
        lines.append(tail)
    return lines


def build_srt(
    segments, output: Path, max_width: float = MAX_CJK_PER_LINE,
    total_duration: float = 0.0, single_line: bool = True,
    measure: Callable[[str], float] | None = None,
) -> Path:
    """生成字幕：单行模式把长句拆成多条，时间轴按配音真实时长分配。

    只改变切分位置与显示时刻，不改写字幕文字；配音更长时字幕/画面相应变长，
    不为了凑目标时长加速音频或删减文本。
    """
    limit = float(total_duration or 0.0)
    entries: list[tuple[float, float, str]] = []
    for seg in segments:
        text = str(seg.text or "").strip()
        if not text:
            continue
        start = max(0.0, float(seg.start))
        end = max(start + 0.001, float(seg.end))
        if limit > 0:
            end = min(end, limit)
        if end <= start:
            # 段的时间戳完全落在音频总长之外（异常缓存/外部 SRT）：钳到音频末尾的
            # 极短窗口，交给 fixed 阶段并入上一条，文字绝不丢弃。
            start = max(0.0, min(start, limit))
            end = start + 0.001
        if single_line:
            pieces = _split_single_line(text, max_width, measure)
            width_of = measure or _display_len
            weights = [max(0.5, width_of(p)) for p in pieces]
            total_w = sum(weights)
            cursor = start
            for i, (piece, weight) in enumerate(zip(pieces, weights)):
                nxt = end if i == len(pieces) - 1 else cursor + (end - start) * weight / total_w
                if nxt > cursor:
                    entries.append((cursor, nxt, piece))
                elif entries:
                    # 窗口极短时并入上一条，文字绝不丢弃
                    ps, pe, pt = entries[-1]
                    joiner = " " if pt and piece and ord(pt[-1]) < 128 and ord(piece[0]) < 128 else ""
                    entries[-1] = (ps, max(pe, cursor + 0.02), pt + joiner + piece)
                cursor = nxt
        else:
            caps = text_to_caption_lines(text, max_width)
            entries.append((start, end, "\n".join(caps) if caps else text))

    fixed: list[tuple[float, float, str]] = []
    prev_end = 0.0
    for s, e, t in entries:
        s = max(s, prev_end)
        if limit > 0:
            e = min(e, limit)
        if e <= s + 0.001:
            # 时间不够也不能丢文字：优先并入上一条；若这是第一条（没有可并入的
            # 条目，例如整段音频短于 1ms 或 limit 把窗口全部截断），给一个最小
            # 可见窗口保留该条，而不是 continue 丢字。
            if fixed:
                ps, pe, pt = fixed[-1]
                joiner = " " if pt and t and ord(pt[-1]) < 128 and ord(t[0]) < 128 else ""
                tail_end = min(limit, pe + 0.02) if limit > 0 else pe + 0.02
                fixed[-1] = (ps, max(pe, tail_end), pt + joiner + t)
                continue
            e = s + 0.02
        fixed.append((s, e, t))
        prev_end = e

    lines: list[str] = []
    for i, (s, e, t) in enumerate(fixed, 1):
        lines += [str(i), f"{_fmt_time(s)} --> {_fmt_time(e)}", t, ""]
    text = "\n".join(lines)
    # 内容未变则不改 mtime，避免成片缓存因"依赖更新"被误判失效
    if output.is_file():
        try:
            if output.read_text(encoding="utf-8") == text:
                logger.info(f"字幕未变化，复用：{output.name}（{len(fixed)} 条）")
                return output
        except (OSError, UnicodeDecodeError):
            pass
    atomic_write_text(output, text)
    logger.info(f"字幕已生成：{output.name}（{len(fixed)} 条）")
    return output
