"""逐句配音连贯化的回归：静音裁剪、可控停顿、淡化、响度对齐、精确时间轴。

背景：旧实现用 ffmpeg concat 把 CosyVoice 逐句结果硬拼在一起。模型每句自带
不等长的首尾静音，叠加后变成忽长忽短的空白（听感像「大喘气」）；样本级硬切
还有咔哒声；逐句推理响度不一致。这里用伪语音 wav 固化整条后处理链路。
"""
from __future__ import annotations

import array
import math
import tempfile
import unittest
from pathlib import Path

from offline_client import tts
from offline_client.config import Config
from offline_client.pipeline import Pipeline

ROOT = Path(__file__).resolve().parent.parent
RATE = tts.AUDIO_RATE


def _make_utterance(
    path: Path, *, head: float = 0.30, voice: float = 1.0,
    tail: float = 0.40, amp: int = 8000, freq: float = 220.0,
) -> None:
    """模拟一句 TTS 输出：不等长的前后静音 + 一段正弦「语音」。"""
    n = int(RATE * voice)
    tone = array.array(
        "h",
        (int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n)),
    )
    zero = array.array("h", [0])
    tts._write_wav_mono(
        path, zero * int(RATE * head) + tone + zero * int(RATE * tail)
    )


def _client(cfg: Config) -> tts.CosyVoiceClient:
    """绕过 __init__（避免探测 CosyVoice 服务），_assemble 只需要 cfg。"""
    client = object.__new__(tts.CosyVoiceClient)
    client.cfg = cfg
    return client


def _rms(samples: array.array) -> float:
    return math.sqrt(sum(x * x for x in samples) / len(samples)) if samples else 0.0


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = Config(ROOT / "config.toml")

    def tearDown(self):
        self.tmp.cleanup()

    def _assemble(self, specs, sentences, *, smooth=True, cfg=None):
        wavs = []
        for i, spec in enumerate(specs, 1):
            p = self.root / f"seg_{i:03d}.wav"
            _make_utterance(p, **spec)
            wavs.append(p)
        out = self.root / "voice.wav"
        return _client(cfg or self.cfg)._assemble(
            wavs, sentences, out, "unit-test", smooth=smooth,
        ), out

    def test_model_padding_is_trimmed_and_pauses_are_deterministic(self):
        """首尾 padding 被裁掉，句间停顿按标点确定，不再忽长忽短。"""
        specs = [
            {"head": 0.30, "tail": 0.40},
            {"head": 0.35, "tail": 0.45},
            {"head": 0.25, "tail": 0.50},
        ]
        result, _ = self._assemble(
            specs, ["第一句是完整句。", "第二句还没说完，", "第三句收尾。"],
        )
        original = sum(0.30 + 1.0 + 0.40 for _ in specs)
        # 原始 5.1s；裁剪后每句约 1.09s，加标点停顿 0.30/0.16/0.12
        self.assertLess(result.duration, original - 1.0, "首尾静音没有被裁掉")
        self.assertGreater(result.duration, 3.0, "语音内容被误裁")
        seg = result.segments
        self.assertEqual(len(seg), 3)
        # 停顿归入前一句：句号 > 逗号 > 收尾
        lens = [s.end - s.start for s in seg]
        self.assertGreater(lens[0], lens[1], "句号停顿应长于逗号停顿")
        self.assertGreater(lens[1], lens[2], "逗号停顿应长于收尾留白")
        self.assertAlmostEqual(lens[0] - lens[1], 0.30 - 0.16, delta=0.02)
        self.assertAlmostEqual(lens[1] - lens[2], 0.16 - 0.12, delta=0.02)

    def test_timeline_exactly_matches_final_wav(self):
        """字幕时间轴由累计样本数生成，与最终 wav 严格对齐、无缝隙。"""
        result, out = self._assemble(
            [{"amp": 5000}, {"amp": 12000}],
            ["第一句。", "第二句。"],
        )
        samples = tts._read_wav_mono(out)
        self.assertAlmostEqual(len(samples) / RATE, result.duration, places=6)
        seg = result.segments
        for i in range(1, len(seg)):
            self.assertAlmostEqual(seg[i - 1].end, seg[i].start, places=6)
        self.assertAlmostEqual(seg[0].start, 0.0, places=6)
        self.assertAlmostEqual(seg[-1].end, result.duration, places=6)
        self.assertAlmostEqual(
            sum(s.end - s.start for s in seg), result.duration, places=6
        )
        self.assertAlmostEqual(
            tts.probe_duration(out), result.duration, delta=0.02
        )

    def test_fade_removes_clicks_and_loudness_is_even(self):
        """拼接点归零，且不同音量的两句被归一化到同一响度。"""
        result, out = self._assemble(
            [{"amp": 3000}, {"amp": 12000}],
            ["小声的一句。", "大声的一句。"],
        )
        samples = tts._read_wav_mono(out)
        seen: list[float] = []
        for seg in result.segments:
            start = int(seg.start * RATE)
            # 每段首个/末个样本都必须接近 0（淡化），拼接无波形突变
            self.assertLess(abs(samples[start]), 200, f"{seg.text} 段首未淡化")
            end = min(len(samples) - 1, int(seg.end * RATE) - 1)
            self.assertLess(abs(samples[end]), 200, f"{seg.text} 段尾未淡化")
            # 取中段算 RMS，避开淡化区
            seen.append(_rms(samples[start + RATE // 2: start + RATE]))
        self.assertGreater(seen[0], 1500)
        self.assertAlmostEqual(seen[0], seen[1], delta=500)

    def test_all_silent_segments_are_kept(self):
        """mock 全静音段不能因裁剪被丢掉，段数与时间轴必须保留。"""
        silent = self.root / "silent.wav"
        tts._write_wav_mono(silent, array.array("h", [0]) * int(RATE * 2.0))
        out = self.root / "v.wav"
        result = _client(self.cfg)._assemble(
            [silent, silent], ["静音一句。", "静音二句。"],
            out, "mock", smooth=True,
        )
        self.assertEqual(len(result.segments), 2)
        self.assertGreater(result.duration, 4.0)
        self.assertGreater(len(tts._read_wav_mono(out)), 0)

    def test_smooth_off_preserves_legacy_length(self):
        """关闭连贯化时回到旧硬拼接语义：不裁剪、不插停顿。"""
        result, _ = self._assemble(
            [{"head": 0.30, "tail": 0.40}, {"head": 0.10, "tail": 0.20}],
            ["第一句。", "第二句。"], smooth=False,
        )
        self.assertAlmostEqual(result.duration, 1.70 + 1.30, places=3)
        self.assertEqual(len(result.segments), 2)

    def test_pause_config_allows_zero_and_is_in_signature(self):
        """配置允许显式写 0（关闭停顿），且任何改动都让配音缓存失效。"""
        cfg = Config(ROOT / "config.toml")
        cfg.data["audio"]["pause_sentence"] = 0.0
        self.assertEqual(tts.pause_seconds("句子。", cfg), 0.0)
        cfg.data["audio"]["pause_sentence"] = 0.5
        self.assertEqual(tts.pause_seconds("句子。", cfg), 0.5)

        base = tts.CosyVoiceClient(Config(ROOT / "config.toml"), mock=True)
        other = tts.CosyVoiceClient(cfg, mock=True)
        self.assertNotEqual(base.voice_signature("中文女"), other.voice_signature("中文女"))
        cfg.data["audio"]["continuity"] = False
        self.assertNotEqual(other.voice_signature("中文女"), base.voice_signature("中文女"))
        self.assertTrue(base.voice_signature("中文女").startswith("v3:"))

    def test_no_double_sentence_ending(self):
        """以逗号/引号等结尾的配音稿不能再补句号（「，。」会造成二次收尾）。"""
        p = Pipeline(self.cfg, mock=True)
        script = {"storyboard": [
            {"caption": "第一句以逗号结尾，"},
            {"caption": "第二句本来就有句号。"},
            {"caption": "Third line ends with comma,"},
            {"caption": "第四句带引号「」"},
            {"caption": "第五句没标点"},
        ]}
        lines = p._voice_lines(script)
        self.assertEqual(len(lines), 5)
        for line in lines[:4]:
            self.assertNotIn("，。", line)
            self.assertNotIn(",.", line)
        self.assertTrue(lines[0].endswith("，"))
        self.assertTrue(lines[1].endswith("。"))
        self.assertTrue(lines[2].endswith(","))
        self.assertTrue(lines[4].endswith("。"), "无标点的句子仍应补句号")


if __name__ == "__main__":
    unittest.main()
