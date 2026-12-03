"""P1 质量与稳定性修复的回归测试。

运行：.venv-cosy/Scripts/python.exe -m unittest discover -s tests -p "test_*.py" -v
"""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from offline_client import compose, config as config_mod, tts
from offline_client.config import Config
from offline_client.hot_topics import looks_like_topics
from offline_client.pipeline import Pipeline
from offline_client.subtitle import build_srt, default_font_path, pixel_measure
from offline_client.tts import CosyVoiceClient, Segment
from offline_client.utils import JobLock


class P1HardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        source = Path(__file__).resolve().parent.parent / "config.toml"
        self.cfg_path = self.root / "config.toml"
        self.cfg_path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        self.storage_patch = patch.object(config_mod, "STORAGE", self.root / "storage")
        self.storage_patch.start()
        self.cfg = Config(self.cfg_path)
        self.cfg.ensure_dirs()
        tts._voice_cache.clear()

    def tearDown(self) -> None:
        self.storage_patch.stop()
        tts._voice_cache.clear()
        self.tmp.cleanup()

    # ------------------------------------------------ P1-5 配音签名
    def test_voice_signature_covers_all_audio_params(self) -> None:
        """改语速/音量/种子/参考文本都必须让配音缓存失效。"""
        client = CosyVoiceClient(self.cfg)
        base = client.voice_signature("中文男")
        for section, key, value in (
            ("cosyvoice", "speed", 1.5),
            ("cosyvoice", "volume", 0.8),
            ("cosyvoice", "seed", 42),
            ("cosyvoice", "prompt_text", "另一段参考文本"),
            ("cosyvoice", "instruct_text", "请用更慢的男声朗读。"),
        ):
            self.cfg.data[section][key] = value
            self.assertNotEqual(
                client.voice_signature("中文男"), base, f"改 {key} 后签名未变化"
            )
            self.cfg.data[section][key] = {
                "speed": 1.0, "volume": 1.0, "seed": 0,
                "prompt_text": "You are a helpful assistant.<|endofprompt|>希望你以后能够做的比我还好呦。",
                "instruct_text": "",
            }[key]
        self.assertEqual(client.voice_signature("中文男"), base)
        self.assertNotEqual(client.voice_signature("中文女"), base, "换音色必须改变签名")

    def test_voice_signature_tracks_prompt_wav_content(self) -> None:
        """参考音频内容变化（mtime 改变）也必须重合成。"""
        ref = self.root / "ref.wav"
        ref.write_bytes(b"old")
        self.cfg.data["cosyvoice"]["prompt_wav"] = str(ref)
        client = CosyVoiceClient(self.cfg)
        before = client.voice_signature("中文女")
        stamp = time.time() + 20
        ref.write_bytes(b"new content")
        import os
        os.utime(ref, (stamp, stamp))
        self.assertNotEqual(client.voice_signature("中文女"), before)

    def test_step_voice_rebuilds_when_speed_changes(self) -> None:
        """端到端：改 speed 后 step_voice 必须重新合成而不是读缓存。"""
        p = Pipeline(self.cfg, mock=True)
        job = self.cfg.path_for("jobs", "voice_sig")
        job.mkdir(parents=True, exist_ok=True)
        script = {
            "script": "测试字幕。",
            "storyboard": [{"caption": "测试字幕。", "description": "测试"}],
        }
        calls: list[int] = []

        def fake_synthesize(text, output, *, mock=None, sentences=None, speaker="", progress=None):
            calls.append(1)
            output.write_bytes(b"fake wav")
            return SimpleNamespace(
                audio_path=output, duration=1.0,
                segments=[Segment(text="测试字幕。", start=0.0, end=1.0)],
                engine="mock", speaker=speaker,
            )

        with patch.object(p.tts, "synthesize", side_effect=fake_synthesize):
            p.step_voice(script, job)
            p.step_voice(script, job)
            self.assertEqual(len(calls), 1, "参数未变应复用配音")
            self.cfg.data["cosyvoice"]["speed"] = 1.3
            p.step_voice(script, job)
            self.assertEqual(len(calls), 2, "改语速必须重新合成")

    # ------------------------------------------------ P1-6 ASS 与行宽
    def test_ass_escapes_backslash_and_braces(self) -> None:
        """反斜杠/花括号不能破坏 ASS 事件结构。"""
        srt = self.root / "odd.srt"
        srt.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\n路径 C:\\temp 与 {tag} 文本\n\n",
            encoding="utf-8",
        )
        ass = self.root / "odd.ass"
        compose._srt_to_ass(srt, ass, self.cfg, 1080, 1920)
        body = ass.read_text(encoding="utf-8")
        self.assertIn("C:\\\\temp", body, "反斜杠未转义")
        self.assertIn("(tag)", body, "花括号未中和")
        self.assertNotIn("{tag}", body)

    def test_ass_uses_english_font_for_english_caption(self) -> None:
        """英文字幕显式切换西文字体，中文保持默认字体。"""
        srt = self.root / "lang.srt"
        srt.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nCats love boxes because they feel safe.\n\n"
            "2\n00:00:01,000 --> 00:00:02,000\n猫咪喜欢纸箱。\n\n",
            encoding="utf-8",
        )
        ass = self.root / "lang.ass"
        compose._srt_to_ass(srt, ass, self.cfg, 1080, 1920)
        body = ass.read_text(encoding="utf-8")
        self.assertIn("{\\fnArial}", body)
        self.assertEqual(body.count("{\\fnArial}"), 1, "中文字幕不应切英文字体")

    def test_pixel_measure_and_font_detection(self) -> None:
        """真实字形测量可用，且中英文宽度不同。"""
        font = default_font_path("Arial")
        measure = pixel_measure(font, 48)
        if measure is None:
            self.skipTest("系统无可用 Arial 字体")
        self.assertGreater(measure("猫咪"), 0)
        self.assertNotEqual(measure("WWW"), measure("猫咪"))
        out = self.root / "measured.srt"
        segs = [Segment(text="Cats, boxes and warm homes matter.", start=0.0, end=3.0)]
        build_srt(segs, out, max_width=16.0, total_duration=3.0, measure=measure)
        body = "".join(
            line for line in out.read_text(encoding="utf-8").splitlines()
            if line.strip() and "-->" not in line and not line.isdigit()
        )
        self.assertEqual(body.replace(" ", ""), segs[0].text.replace(" ", ""))

    def test_render_signature_covers_font_config(self) -> None:
        self.cfg.data["video"]["subtitle_font_en"] = "Segoe UI"
        self.assertNotEqual(
            compose.render_signature(self.cfg),
            compose.render_signature(Config(self.cfg_path)),
        )

    # ------------------------------------------------ P1-7 音色探测
    def test_voice_probe_is_cached_with_ttl(self) -> None:
        """面板反复刷新时不应反复打 CosyVoice 探测接口。"""
        with patch.object(CosyVoiceClient, "_probe_voices", return_value=["中文女"]) as probe:
            client = CosyVoiceClient(self.cfg)
            for _ in range(8):
                self.assertEqual(client.list_voices(), ["中文女"])
            self.assertEqual(probe.call_count, 1, "8 次读取只应探测 1 次")
            tts._voice_cache.clear()
            client.list_voices()
            self.assertEqual(probe.call_count, 2, "缓存清除后允许重新探测")

    # ------------------------------------------------ P1-8 文件锁
    def test_job_lock_blocks_second_instance(self) -> None:
        """同一任务的锁被占用时，第二个实例快速失败并给出明确提示。"""
        lock_path = self.root / "job.lock"
        with JobLock(lock_path, timeout=0.4) as first:
            self.assertTrue(lock_path.is_file())
            with self.assertRaisesRegex(RuntimeError, "另一个实例"):
                with JobLock(lock_path, timeout=0.4):
                    pass
        # 释放后可以再次获取
        with JobLock(lock_path, timeout=0.4):
            pass

    def test_pipeline_run_holds_job_lock(self) -> None:
        """Pipeline.run 入口必须按任务加锁。"""
        p = Pipeline(self.cfg, mock=True)
        job = p.job_dir("锁验证")
        job.mkdir(parents=True, exist_ok=True)
        with JobLock(job / ".pipeline.lock", timeout=0.4):
            with self.assertRaisesRegex(RuntimeError, "另一个实例"):
                p.run("锁验证", progress=lambda *a: None, bilingual=False)

    # ------------------------------------------------ P1-9 选题校验
    def test_topic_validator_rejects_polluted_results(self) -> None:
        good = {
            "data_source": "模型趋势判断，非平台实时榜单",
            "topics": [{
                "title": "为什么猫咪总爱钻进纸箱里睡觉",
                "why_hot": "最近不少人晒出自制纸箱猫窝",
                "hook": "你家猫是不是也有个纸箱执念？",
                "keywords": ["cat", "box", "winter"],
            }],
        }
        self.assertTrue(looks_like_topics(good))
        cases = (
            {"topics": []},
            {"topics": ["不是对象"]},
            {"topics": [{**good["topics"][0], "title": ""}]},
            {"topics": [{**good["topics"][0], "title": "Cats love boxes"}]},
            {"topics": [{**good["topics"][0], "why_hot": "只输出严格 JSON，不要 markdown"}]},
            {"topics": [{**good["topics"][0], "keywords": "cat"}]},
            {"topics": [{"title": "完整口播文案", "why_hot": "视频标题"}]},
        )
        for bad in cases:
            self.assertFalse(looks_like_topics(bad), f"污染数据被放行：{bad}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
