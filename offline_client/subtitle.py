"""字幕生成：配音逐句时间轴 → SRT。

折行算法经过实机验证（720×1280 / FontSize=12）：
- jieba 词边界 + 重叠词保护，避免切断"为什么""它们"
- 虚词不入行首，两行长度均衡
- 每行严格不超宽，否则 libass 会二次折行挤成 3 行
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from loguru import logger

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


def _split_single_line(text: str, max_width: float) -> list[str]:
    """把长句切成多条单行字幕，优先在标点/空格处断开。"""
    text = re.sub(r"\s+", " ", text).strip()
    # 英文句子里残留的中文句号（旧缓存）统一改成英文句号
    if text and sum(c.isalpha() and ord(c) < 128 for c in text) > 2:
        text = text.replace("。", ".")
    if not text:
        return []
    if _display_len(text) <= max_width:
        return [text]

    # 先按空格/标点切成词块，再顺序打包到单行容量内（不会丢字、不会重复）
    tokens = re.findall(r"[^\s，,、。！？；.!?;]+[。！？；.!?;]?|[。！？；.!?;]+", text)
    pieces: list[str] = []
    buf = ""
    for token in tokens:
        candidate = (buf + " " + token).strip()
        if buf and _display_len(candidate) > max_width:
            pieces.append(buf)
            buf = token
        else:
            buf = candidate
    if buf:
        pieces.append(buf)
    return [p for p in pieces if p]


def build_srt(
    segments, output: Path, max_width: int = MAX_CJK_PER_LINE,
    total_duration: float = 0.0, single_line: bool = True,
) -> Path:
    """生成字幕：单行模式下长句拆成多条并按字数均分音频段时间，避免一屏多行。"""
    limit = float(total_duration or 0.0)
    entries: list[tuple[float, float, str]] = []
    for seg in segments:
        text = str(seg.text or "").strip()
        if not text:
            continue
        start = max(0.0, float(seg.start))
        end = max(start + 0.2, float(seg.end))
        if limit > 0:
            end = min(end, limit)
        if end <= start:
            continue
        if single_line:
            pieces = _split_single_line(text, max_width)
            weights = [max(0.5, _display_len(p)) for p in pieces]
            total_w = sum(weights)
            cursor = start
            for i, (piece, weight) in enumerate(zip(pieces, weights)):
                nxt = end if i == len(pieces) - 1 else cursor + (end - start) * weight / total_w
                if nxt > cursor:
                    entries.append((cursor, nxt, piece))
                cursor = nxt
        else:
            caps = text_to_caption_lines(text, max_width)
            entries.append((start, end, "\n".join(caps) if caps else text))

    fixed: list[tuple[float, float, str]] = []
    prev_end = 0.0
    for s, e, t in entries:
        s = max(s, prev_end)
        e = max(e, s + 0.2)
        if limit > 0:
            e = min(e, limit)
        if e <= s:
            continue
        fixed.append((s, e, t))
        prev_end = e

    lines: list[str] = []
    for i, (s, e, t) in enumerate(fixed, 1):
        lines += [str(i), f"{_fmt_time(s)} --> {_fmt_time(e)}", t, ""]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines), encoding="utf-8")
    logger.info(f"字幕已生成：{output.name}（{len(fixed)} 条）")
    return output
