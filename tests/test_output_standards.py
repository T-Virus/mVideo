"""产出结果的行业标准回归：字幕完整性、时间轴、语言隔离、音画漂移、缓存签名。

这些防线此前只在人工全链路里验证过，这里固化成轻量自动化测试，防止回归：
- 单行字幕只断行、不删字（含标点），时间轴严格不超音频真实时长；
- 中英文字幕/脚本互不污染；
- 音画偏差超阈值必须中止合成，不输出错位成片；
- 推荐时长只是参考，不得倒推字数或改播报速率。
"""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from offline_client import compose, subtitle
from offline_client.config import Config
from offline_client.assistant import looks_like_en_script, looks_like_zh_script
from offline_client.hot_topics import looks_like_topics
from offline_client.tts import Segment

ROOT = Path(__file__).resolve().parent.parent


def _entries(path: Path) -> list[tuple[float, float, str]]:
    out: list[tuple[float, float, str]] = []
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8").strip()):
        lines = [x for x in block.splitlines() if x.strip()]
        idx = next((i for i, x in enumerate(lines) if "-->" in x), -1)
        if idx < 0 or idx + 1 >= len(lines):
            continue
        times = re.findall(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})", lines[idx])
        if len(times) != 2:
            continue

        def to_sec(t):
            h, m, s, ms = map(int, t)
            return h * 3600 + m * 60 + s + ms / 1000

        out.append((to_sec(times[0]), to_sec(times[1]), "\n".join(lines[idx + 1:])))
    return out


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


class SubtitleStandardsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_single_line_keeps_every_character_including_punctuation(self):
        """中文长句：逗号/顿号/引号/括号/破折号一个都不能被吞。"""
        texts = [
            "夜跑时，别只盯着手机、耳机音量；最好穿反光背心（尤其是雨天），并告诉家人路线——这样才安全。",
            "第二句也有标点：温度、湿度、风向，都要看；数据来自「城市气象站」的公开记录。",
            "最后一句短一点，但也要完整。",
        ]
        segments = [
            Segment(texts[0], 0.0, 5.0),
            Segment(texts[1], 5.0, 9.5),
            Segment(texts[2], 9.5, 12.0),
        ]
        out = self.root / "zh.srt"
        subtitle.build_srt(segments, out, max_width=17, total_duration=12.0, single_line=True)
        entries = _entries(out)
        self.assertGreater(len(entries), len(segments), "长句应被拆成多条单行字幕")
        self.assertEqual(_compact("".join(t for _, _, t in entries)), _compact("".join(texts)))
        self.assertTrue(all(e <= 12.0 + 1e-6 for _, e, _ in entries), "字幕不得超出音频时长")
        self.assertTrue(all(e > s for s, e, _ in entries))
        self.assertTrue(
            all(entries[i][0] >= entries[i - 1][1] - 1e-3 for i in range(1, len(entries))),
            "时间轴不得重叠或倒序",
        )

    def test_english_single_line_keeps_punctuation(self):
        """英文字幕同样只断行不删字，标点与空格都保留。"""
        texts = [
            "Night running? Keep your phone down, lower the volume, and wear a reflective vest (especially in rain).",
            "Tell someone your route - it is the simplest safety habit, and it works.",
        ]
        segments = [Segment(texts[0], 0.0, 6.0), Segment(texts[1], 6.0, 10.0)]
        out = self.root / "en.srt"
        subtitle.build_srt(segments, out, max_width=17, total_duration=10.0, single_line=True)
        entries = _entries(out)
        self.assertEqual(_compact("".join(t for _, _, t in entries)), _compact("".join(texts)))
        self.assertTrue(all(e <= 10.0 + 0.02 for _, e, _ in entries))

    def test_sub_millisecond_window_never_drops_first_caption(self):
        """整段窗口短于 1ms 时，首条字幕也不能被跳过（曾直接 continue 丢字）。"""
        text = "极短窗口也不能丢字，标点、照样保留。"
        out = self.root / "tiny.srt"
        subtitle.build_srt(
            [Segment(text, 0.0, 0.0005)], out,
            max_width=17, total_duration=0.0005, single_line=True,
        )
        entries = _entries(out)
        self.assertTrue(entries, "窗口再短也必须输出字幕")
        self.assertEqual(_compact("".join(t for _, _, t in entries)), _compact(text))

    def test_timestamp_beyond_audio_is_merged_not_dropped(self):
        """异常时间戳落在音频总长之外时，文字并入末尾而不是整段丢弃。"""
        out = self.root / "outside.srt"
        subtitle.build_srt(
            [Segment("正常第一句。", 0.0, 1.0), Segment("越界第二句，也不能丢。", 20.0, 21.0)],
            out, max_width=17, total_duration=2.0, single_line=True,
        )
        entries = _entries(out)
        self.assertIn("越界第二句", "".join(t for _, _, t in entries))
        self.assertTrue(all(e <= 2.0 + 0.02 for _, e, _ in entries))

    def test_srt_is_atomically_written(self):
        """SRT 必须是完整 UTF-8 文本，不能出现半截文件。"""
        out = self.root / "atomic.srt"
        subtitle.build_srt([Segment("原子写入验证，逗号保留。", 0.0, 2.0)], out, total_duration=2.0)
        raw = out.read_text(encoding="utf-8")
        self.assertIn("原子写入验证，逗号保留。", raw)
        self.assertRegex(raw, r"00:00:00,\d{3} --> 00:00:02,\d{3}")
        leftovers = list(self.root.glob("*.*.tmp")) + list(self.root.glob(".tmp-*"))
        self.assertEqual(leftovers, [], "原子写后不能残留临时文件")


class LanguageIsolationTests(unittest.TestCase):
    def test_zh_script_rejects_english_pollution(self):
        zh = {"title": "城市夜跑安全", "script": "夜跑要注意反光与路线规划。",
              "storyboard": [{"caption": "穿反光背心，告诉家人路线。"}]}
        en = {"title": "Night Running Safety", "script": "Wear a reflective vest.",
              "storyboard": [{"caption": "Wear a reflective vest and tell someone."}]}
        self.assertTrue(looks_like_zh_script(zh))
        self.assertFalse(looks_like_zh_script(en))
        self.assertTrue(looks_like_en_script(en))
        self.assertFalse(looks_like_en_script(zh))

    def test_topics_reject_prompt_echo(self):
        good = {"topics": [{"title": "猫咪为什么爱纸箱", "keywords": ["猫", "纸箱"],
                            "description": "从安全感角度讲讲猫的习性"}]}
        self.assertTrue(looks_like_topics(good))
        self.assertFalse(looks_like_topics(
            {"topics": [{"title": "Please output JSON", "keywords": "x"}]}))
        self.assertFalse(looks_like_topics({"topics": ["plain string"]}))
        self.assertFalse(looks_like_topics([]))


class VideoStandardsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = Config(ROOT / "config.toml")

    def tearDown(self):
        self.tmp.cleanup()

    def test_av_drift_over_limit_aborts(self):
        """画面与配音偏差超阈值必须抛错，绝不输出错位成片。"""
        self.assertAlmostEqual(compose.validate_av_drift(10.0, 10.2, self.cfg), 0.2)
        with self.assertRaisesRegex(RuntimeError, "超过允许上限"):
            compose.validate_av_drift(10.0, 11.2, self.cfg)

    def test_render_signature_covers_every_video_param(self):
        """任何影响画面的配置变化都必须让成片缓存失效。"""
        base = compose.render_signature(self.cfg)
        for key, value in (
            ("width", 720), ("height", 1280), ("fps", 30),
            ("max_clip_seconds", 4), ("subtitle_font_size", 60),
            ("subtitle_font", "SimHei"), ("subtitle_font_en", "Times New Roman"),
            ("burn_subtitle", False),
        ):
            cfg = Config(ROOT / "config.toml")
            cfg.data["video"][key] = value
            self.assertNotEqual(compose.render_signature(cfg), base, f"{key} 未纳入渲染签名")

    def test_ass_event_escapes_override_tags(self):
        """ASS override 花括号与反斜杠必须按正确顺序转义。"""
        self.assertEqual(compose._ass_escape(r"a\b{c}"), r"a\\b(c)")

    def test_recommended_duration_is_reference_only(self):
        """推荐时长只是参考：不得存在按字数倒推/加速的实现。"""
        content_src = (ROOT / "offline_client" / "content_types.py").read_text(encoding="utf-8")
        self.assertNotIn("SPEECH_RATE", content_src)
        self.assertNotIn("script_chars", content_src)
        self.assertIn("不加速", content_src)
        self.assertIn("倒推字数", content_src)
        pipeline_src = (ROOT / "offline_client" / "pipeline.py").read_text(encoding="utf-8")
        self.assertNotIn("script_chars(", pipeline_src)
        self.assertEqual(float(self.cfg.get("cosyvoice", "speed", 1.0)), 1.0)


if __name__ == "__main__":
    unittest.main()
