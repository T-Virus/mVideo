"""P0 缓存一致性与落盘安全的回归测试。

运行：.venv-cosy/Scripts/python.exe -m unittest discover -s tests -p "test_*.py" -v
"""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from offline_client import compose, config as config_mod, subtitle
from offline_client.config import Config
from offline_client.content_types import resolve as resolve_content_type
from offline_client.assistant import extract_json, looks_like_en_script, looks_like_zh_script
from offline_client.pipeline import (
    Pipeline, script_content_signature, script_signature,
)
from offline_client.tts import Segment
from offline_client.utils import (
    cleanup_storage, dir_size, read_json, write_json_atomic,
)

TOPIC = "猫咪为什么喜欢纸箱"


class PipelineCacheTests(unittest.TestCase):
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
        self.p = Pipeline(self.cfg, mock=True)

    def tearDown(self) -> None:
        self.storage_patch.stop()
        self.tmp.cleanup()

    def _job(self) -> Path:
        job = self.p.job_dir(TOPIC)
        job.mkdir(parents=True, exist_ok=True)
        return job

    def _counted_mock_script(self):
        """给 _mock_script 加版本号，命中缓存时版本号不会前进。"""
        original = self.p._mock_script
        calls: list[int] = []

        def fake(topic: str, shots: int) -> dict:
            calls.append(1)
            data = deepcopy(original(topic, shots))
            data["script"] += f"（第{len(calls)}版）"
            return data

        return fake, calls

    def test_script_cache_invalidates_on_context_change(self) -> None:
        """P0-1a：补充背景变了，不能继续复用旧脚本。"""
        job = self._job()
        plan = resolve_content_type(self.cfg)
        fake, calls = self._counted_mock_script()
        with patch.object(self.p, "_mock_script", side_effect=fake):
            first = self.p.step_script(TOPIC, job, context="", plan=plan)
            self.assertIn("第1版", first["script"])
            cached = self.p.step_script(TOPIC, job, context="", plan=plan)
            self.assertIn("第1版", cached["script"])
            self.assertEqual(len(calls), 1, "相同参数应命中脚本缓存")
            changed = self.p.step_script(TOPIC, job, context="补充：冬天流浪猫", plan=plan)
            self.assertIn("第2版", changed["script"])
            self.assertEqual(len(calls), 2, "补充背景变化必须重新生成")
        meta = read_json(job / "script.meta.json")
        self.assertEqual(
            meta["signature"],
            script_signature(
                TOPIC, "补充：冬天流浪猫", plan, "",
                str(self.cfg.get("script", "style", "科普短视频")),
            ),
        )

    def test_script_cache_invalidates_on_style_and_plan_change(self) -> None:
        """P0-1b：风格、内容类型变化也必须让脚本缓存失效。"""
        job = self._job()
        plan = resolve_content_type(self.cfg)
        fake, calls = self._counted_mock_script()
        with patch.object(self.p, "_mock_script", side_effect=fake):
            self.p.step_script(TOPIC, job, context="", plan=plan)
            self.cfg.data["script"]["style"] = "故事化科普"
            self.p.step_script(TOPIC, job, context="", plan=plan)
            self.assertEqual(len(calls), 2, "风格变化必须重新生成")
            other = resolve_content_type(self.cfg, override="story")
            self.p.step_script(TOPIC, job, context="", plan=other)
            self.assertEqual(len(calls), 3, "内容类型变化必须重新生成")

    def test_script_cache_corruption_recovers(self) -> None:
        """P0-3b：半截 JSON 不能让任务硬失败，按缓存未命中重新生成。"""
        job = self._job()
        (job / "script.json").write_text('{"script": "半截内容', encoding="utf-8")
        fake, calls = self._counted_mock_script()
        with patch.object(self.p, "_mock_script", side_effect=fake):
            data = self.p.step_script(TOPIC, job, plan=resolve_content_type(self.cfg))
        self.assertEqual(len(calls), 1)
        self.assertTrue(data["script"])
        self.assertEqual(read_json(job / "script.json")["script"], data["script"])

    def test_manual_cache_survives_lost_session_state(self) -> None:
        """回归：会话重启后界面稿子丢失，不能删旧稿缓存再报「还没有稿子」。

        关英文开关等操作会让提示词/参数指纹变化，但非 mock 下系统不会凭空
        生成脚本；缓存里就是用户之前粘好的稿，必须直接复用。
        """
        job = self._job()
        plan = resolve_content_type(self.cfg)
        real = Pipeline(self.cfg, mock=False)
        script = {
            "title": "猫咪为什么喜欢纸箱",
            "script": "猫咪为什么喜欢纸箱？因为纸箱保暖、安全，还能藏身。",
            "storyboard": [
                {"shot": "猫进箱", "description": "猫钻进纸箱", "asset_keyword": "cat",
                 "caption": "猫咪为什么喜欢纸箱？"},
                {"shot": "纸箱特写", "description": "纸箱特写", "asset_keyword": "box",
                 "caption": "因为纸箱保暖、安全，还能藏身。"},
            ],
        }
        real.step_script(TOPIC, job, plan=plan, script_data=script)
        # 模拟会话重启：不再传 script_data，且参数指纹与 manual 缓存不同
        got = real.step_script(TOPIC, job, plan=plan, script_data=None)
        self.assertEqual(got.get("title"), script["title"], "应复用旧稿而不是报错")
        self.assertTrue((job / "script.json").is_file(), "旧稿缓存不能被删掉")

    def test_assets_cache_invalidates_on_script_change(self) -> None:
        """P0-1c：脚本变化后，豆包素材不能继续沿用旧分镜的图。"""
        from PIL import Image

        job = self._job()
        plan = resolve_content_type(self.cfg)
        script = self.p._normalize_script(
            self.p._mock_script(TOPIC, int(plan["shots"])), TOPIC,
            int(plan["duration"]), int(plan["shots"]),
        )
        image = self.root / "still.png"
        # 用合规素材（128px + 有内容），本用例只验证脚本变化触发素材重做
        Image.effect_noise((128, 128), 40).convert("RGB").save(image)
        calls: list[int] = []

        def fake_assets(storyboard: list) -> list[dict]:
            calls.append(1)
            return [
                {
                    "path": str(image), "category": "still",
                    "description": str(s.get("description") or ""),
                    "source": "local",
                }
                for s in storyboard
            ]

        with patch.object(self.p, "_local_assets", side_effect=fake_assets):
            self.p.step_assets(script, job)
            self.p.step_assets(script, job)
            self.assertEqual(len(calls), 1, "相同脚本应命中素材缓存")
            changed = deepcopy(script)
            changed["storyboard"][0]["caption"] = "纸箱里狭窄的空间让小猫觉得更安全。"
            self.assertNotEqual(
                script_content_signature(script), script_content_signature(changed)
            )
            self.p.step_assets(changed, job)
            self.assertEqual(len(calls), 2, "脚本变化必须重新准备素材")

        meta = read_json(job / "assets.meta.json")
        self.assertEqual(meta["script_signature"], script_content_signature(changed))

    def test_compose_cache_invalidates_on_render_config_change(self) -> None:
        """P0-2：字号/烧字幕等渲染配置变了必须重新合成。"""
        job = self._job()
        wav = job / "voice.wav"
        wav.write_bytes(b"fake audio")
        srt = job / "subtitle.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:03,000\n测试字幕\n", encoding="utf-8")
        write_json_atomic(job / "assets.json", [{"path": str(wav)}])
        future = time.time() + 30
        os.utime(wav, (future, future))
        os.utime(srt, (future, future))
        os.utime(job / "assets.json", (future, future))

        voice = SimpleNamespace(audio_path=wav, duration=3.0, segments=[])
        script = {"storyboard": []}
        asset_list = [{"path": str(wav)}]
        output = self.cfg.path_for("output", self.p._slug(TOPIC) + ".mp4")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"x" * 20_000)

        calls: list[int] = []

        def fake_compose(assets, weights, voice_path, duration, srt_path, out, cfg, bgm=None, bgm_volume=None):
            calls.append(1)
            out.write_bytes(b"x" * 20_000)
            stamp = time.time() + 30
            os.utime(out, (stamp, stamp))
            return out

        args = (asset_list, script, voice, srt, TOPIC)
        with patch.object(compose, "compose", side_effect=fake_compose):
            self.p.step_compose(*args)
            self.assertEqual(len(calls), 1, "没有渲染元信息时应重新合成")
            self.p.step_compose(*args)
            self.assertEqual(len(calls), 1, "配置与依赖不变应复用成片")
            self.cfg.data["video"]["subtitle_font_size"] = 36
            self.assertNotEqual(
                read_json(output.parent / f".{output.stem}.render.json")["signature"],
                compose.render_signature(self.cfg),
            )
            self.p.step_compose(*args)
            self.assertEqual(len(calls), 2, "字号变化必须重新合成")
            self.cfg.data["video"]["burn_subtitle"] = False
            self.p.step_compose(*args)
            self.assertEqual(len(calls), 3, "烧字幕开关变化必须重新合成")

    def test_render_signature_covers_visual_keys(self) -> None:
        """成片签名必须覆盖所有影响画面的配置项。"""
        before = compose.render_signature(self.cfg)
        self.cfg.data["video"]["width"] = 720
        self.assertNotEqual(compose.render_signature(self.cfg), before)
        self.cfg.data["video"]["width"] = 1080
        self.assertEqual(compose.render_signature(self.cfg), before)

    def test_atomic_write_leaves_no_temp_file(self) -> None:
        """P0-3a：落盘要么完整成功，要么不留临时文件。"""
        target = self.root / "atomic.json"
        write_json_atomic(target, {"script": "完整内容"})
        self.assertEqual(read_json(target)["script"], "完整内容")
        self.assertFalse(list(self.root.glob(".*.tmp")))

    def test_subtitle_unchanged_keeps_mtime(self) -> None:
        """SRT 内容不变时不刷新 mtime，否则成片缓存永远失效。"""
        out = self._job() / "subtitle.srt"
        segments = [Segment(text="猫咪喜欢纸箱，因为狭小空间让它安心。", start=0.0, end=3.0)]
        subtitle.build_srt(segments, out, max_width=12, total_duration=3.0)
        first = out.stat().st_mtime_ns
        subtitle.build_srt(segments, out, max_width=12, total_duration=3.0)
        self.assertEqual(out.stat().st_mtime_ns, first)

    def test_subtitle_keeps_punctuation_and_audio_limit(self) -> None:
        """回归：单行回显不吞字、不超出音频时长。"""
        text = "When the weather turns cold, stray kittens struggle through frigid winters."
        out = self._job() / "subtitle_en.srt"
        segments = [Segment(text=text, start=0.0, end=4.0)]
        subtitle.build_srt(segments, out, max_width=30, total_duration=4.0)
        body = "".join(
            line for line in out.read_text(encoding="utf-8").splitlines()
            if line.strip() and "-->" not in line and not line.isdigit()
        )
        self.assertEqual(body.replace(" ", ""), text.replace(" ", ""))
        last = [
            line for line in out.read_text(encoding="utf-8").splitlines()
            if "-->" in line
        ][-1]
        self.assertLessEqual(last.split("-->")[1].strip(), "00:00:04,000")

    def test_language_validators_reject_polluted_reply(self) -> None:
        """回归：豆包英文回复不能冒充中文脚本缓存。"""
        zh = {"script": "猫为什么喜欢钻纸箱？因为它们觉得安全。", "storyboard": []}
        en = {"script": "Cats love boxes because they feel safe.", "storyboard": []}
        self.assertTrue(looks_like_zh_script(zh))
        self.assertFalse(looks_like_en_script(zh))
        self.assertTrue(looks_like_en_script(en))
        self.assertFalse(looks_like_zh_script(en))
        page = "prompt:" + __import__("json").dumps(zh, ensure_ascii=False) + "\nreply:" + __import__("json").dumps(en, ensure_ascii=False)
        self.assertEqual(extract_json(page, validator=looks_like_en_script), en)


class StorageCleanupTests(unittest.TestCase):
    """体检页「清理可再生成缓存」的规则：正在用/近期用/被引用的都不能动。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.storage = self.root / "storage"
        self.storage_patch = patch.object(config_mod, "STORAGE", self.storage)
        self.storage_patch.start()
        source = Path(__file__).resolve().parent.parent / "config.toml"
        self.cfg_path = self.root / "config.toml"
        self.cfg_path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        self.cfg = Config(self.cfg_path)
        self.cfg.ensure_dirs()
        self.now = time.time()

    def tearDown(self) -> None:
        self.storage_patch.stop()
        self.tmp.cleanup()

    def _aged(self, rel: str, age_sec: float, data: bytes = b"x" * 64) -> Path:
        p = self.storage / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.utime(p, (self.now - age_sec, self.now - age_sec))
        return p

    def test_cleanup_respects_age_reference_rules(self) -> None:
        old_clip = self._aged("cache/clips/a.mp4", 3 * 3600)
        new_clip = self._aged("cache/clips/b.mp4", 60)
        self._aged("output/live-topic.mp4", 10 * 86400)
        live_job = self._aged("jobs/11111111_live-topic/script.json", 10 * 86400)
        dead_job = self._aged("jobs/22222222_dead-topic/script.json", 30 * 86400)
        fresh_job = self._aged("jobs/33333333_fresh-topic/script.json", 60)
        referenced_asset = self._aged("assets/x.png", 10 * 86400)
        self._aged(
            "jobs/33333333_fresh-topic/assets.json", 60,
            __import__("json").dumps([{"path": str(referenced_asset)}]).encode("utf-8"),
        )
        orphan_asset = self._aged("assets/y.png", 10 * 86400)
        fresh_asset = self._aged("assets/z.png", 60)

        rep = cleanup_storage(self.cfg, now=self.now)

        self.assertFalse(old_clip.exists(), "2 小时前的渲染缓存应被清理")
        self.assertTrue(new_clip.exists(), "刚写入的缓存不能动（可能正在用）")
        self.assertFalse(dead_job.parent.exists(), "无成片且超 24 小时的孤儿任务应删除")
        self.assertTrue(live_job.exists(), "有对应成片的任务缓存必须保留")
        self.assertTrue(fresh_job.exists(), "近期任务（可能在跑）不能动")
        self.assertTrue(referenced_asset.exists(), "被存活任务引用的素材不能删")
        self.assertFalse(orphan_asset.exists(), "未引用且超 7 天的素材应删除")
        self.assertTrue(fresh_asset.exists(), "新上传素材（可能还没生成）不能删")
        self.assertEqual(rep["cache_files"], 1)
        self.assertEqual(rep["jobs_removed"], 1)
        self.assertEqual(rep["assets_removed"], 1)
        self.assertGreater(rep["freed_cache"] + rep["freed_jobs"] + rep["freed_assets"], 0)

    def test_dir_size_sums_files(self) -> None:
        self._aged("assets/big.png", 0, b"y" * 1000)
        self.assertEqual(dir_size(self.storage / "assets"), 1000)
        self.assertEqual(dir_size(self.storage / "missing"), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
