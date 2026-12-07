"""两种创作模式的回归测试。

覆盖：
- 模式 B 硬性约束「配音永不变速、画面不循环重播」：短视频定格末帧（tpad），
  循环降级为 [video_tempo].short_video="loop" 高级选项；视频素材不拆段重播。
- 缓存按节点失效：render_signature 纳入素材顺序与对齐模式；
  script_signature 纳入 mode/video_targets；调素材顺序只重合成成片。
- 提示词：模式 B 按每段视频真实秒数给字数约束（中文 script_prompt、
  英文 localize_prompt 都带）。
"""
from __future__ import annotations

import tempfile
import time
import unittest
import os
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from offline_client import compose, config as config_mod
from offline_client.assistant import localize_prompt, script_prompt
from offline_client.config import Config
from offline_client.content_types import resolve as resolve_content_type
from offline_client.pipeline import Pipeline, script_signature
from offline_client.utils import read_json

TOPIC = "猫咪为什么喜欢纸箱"


class _TmpCfg(unittest.TestCase):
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


class BuildClipTests(_TmpCfg):
    """画面适配配音：短视频定格末帧，循环只是高级选项。"""

    def _capture_args(self, sdur: float, dur: float) -> list[str]:
        shot = compose.Shot(path=Path(self.root / "clip.mp4"), duration=dur)
        captured: list[list[str]] = []

        def fake_run_cmd(args, **kw):
            captured.append([str(a) for a in args])
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(compose, "_probe_size", return_value=(1080, 1920, sdur)), \
             patch.object(compose, "run_cmd", side_effect=fake_run_cmd):
            compose.build_clip(shot, 1, self.root, self.cfg)
        self.assertEqual(len(captured), 1)
        return captured[0]

    def test_short_video_freezes_last_frame(self) -> None:
        args = self._capture_args(sdur=2.0, dur=4.0)
        joined = " ".join(args)
        self.assertIn("tpad=stop_mode=clone", joined, "短视频必须定格末帧补齐")
        self.assertNotIn("-stream_loop", args, "默认不允许循环重播")

    def test_loop_is_advanced_option(self) -> None:
        self.cfg.data.setdefault("video_tempo", {})["short_video"] = "loop"
        args = self._capture_args(sdur=2.0, dur=4.0)
        self.assertIn("-stream_loop", args, "loop 高级选项才允许循环")
        self.assertNotIn("tpad=stop_mode=clone", " ".join(args))

    def test_long_video_trimmed_not_looped(self) -> None:
        args = self._capture_args(sdur=8.0, dur=3.0)
        joined = " ".join(args)
        self.assertIn("trim=duration=3.000", joined, "长视频按配音时长裁剪")
        self.assertNotIn("-stream_loop", args)
        self.assertNotIn("tpad", joined)

    def test_video_never_split_into_repeats(self) -> None:
        """视频素材一个镜头只出一个片段，杜绝拆段重播。"""
        assets = [{"path": "a.mp4"}, {"path": "b.jpg"}]
        shots = compose.rescale_shots(assets, [1.0, 1.0], total=20.0, max_clip=6.0)
        video_shots = [s for s in shots if s.path.name == "a.mp4"]
        self.assertEqual(len(video_shots), 1, "视频不允许拆成多段重播")


class RenderSignatureTests(_TmpCfg):
    def test_covers_asset_order_and_align_mode(self) -> None:
        base = compose.render_signature(self.cfg, order_sig="o1", align_mode="freeze:text")
        self.assertEqual(compose.render_signature(self.cfg, "o1", "freeze:text"), base)
        self.assertNotEqual(compose.render_signature(self.cfg, "o2", "freeze:text"), base)
        self.assertNotEqual(compose.render_signature(self.cfg, "o1", "loop:text"), base)

    def test_step_compose_renders_on_asset_reorder(self) -> None:
        """调素材顺序：只重新合成成片（签名变化触发），配音不在此链路。"""
        job = self.p.job_dir(TOPIC)
        job.mkdir(parents=True, exist_ok=True)
        wav = job / "voice.wav"
        wav.write_bytes(b"fake audio")
        srt = job / "subtitle.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:03,000\n测试字幕\n", encoding="utf-8")
        out = self.cfg.path_for("output", self.p._slug(TOPIC) + ".mp4")
        out.parent.mkdir(parents=True, exist_ok=True)

        calls: list[int] = []

        def fake_compose(assets, weights, voice_path, duration, srt_path, o, cfg, bgm=None, bgm_volume=None):
            calls.append(1)
            o.write_bytes(b"x" * 20_000)
            stamp = time.time() + 30
            os.utime(o, (stamp, stamp))
            return o

        a1 = [{"path": str(wav)}, {"path": str(srt)}]
        a2 = list(reversed(deepcopy(a1)))
        script = {"storyboard": []}
        voice = SimpleNamespace(audio_path=wav, duration=3.0, segments=[])
        with patch.object(compose, "compose", side_effect=fake_compose):
            self.p.step_compose(a1, script, voice, srt, TOPIC)
            self.assertEqual(len(calls), 1)
            self.p.step_compose(a1, script, voice, srt, TOPIC)
            self.assertEqual(len(calls), 1, "顺序不变应复用成片")
            self.p.step_compose(a2, script, voice, srt, TOPIC)
            self.assertEqual(len(calls), 2, "素材顺序变化必须重新合成")
        meta = read_json(out.parent / f".{out.stem}.render.json")
        self.assertIn("order_signature", meta)
        self.assertTrue(str(meta.get("align_mode", "")).startswith("freeze:"))


class ScriptSignatureTests(_TmpCfg):
    def test_signature_covers_mode_and_video_targets(self) -> None:
        plan = resolve_content_type(self.cfg)
        base = script_signature(TOPIC, "", plan, "", "s")
        self.assertEqual(script_signature(TOPIC, "", plan, "", "s", mode="text"), base)
        self.assertNotEqual(
            script_signature(TOPIC, "", plan, "", "s", mode="video", video_targets=[3.0, 4.0]),
            base,
        )
        self.assertNotEqual(
            script_signature(TOPIC, "", plan, "", "s", mode="video", video_targets=[3.0, 5.0]),
            script_signature(TOPIC, "", plan, "", "s", mode="video", video_targets=[3.0, 4.0]),
        )

    def test_step_script_invalidates_on_mode_switch(self) -> None:
        """换模式（提示词字数约束不同）不能复用旧脚本缓存。"""
        job = self.p.job_dir(TOPIC)
        job.mkdir(parents=True, exist_ok=True)
        plan = resolve_content_type(self.cfg)
        original = self.p._mock_script
        calls: list[int] = []

        def fake(topic: str, shots: int) -> dict:
            calls.append(1)
            data = deepcopy(original(topic, shots))
            data["script"] += f"（第{len(calls)}版）"
            return data

        with patch.object(self.p, "_mock_script", side_effect=fake):
            self.p.step_script(TOPIC, job, plan=plan, mode="text")
            self.p.step_script(TOPIC, job, plan=plan, mode="text")
            self.assertEqual(len(calls), 1, "同模式应命中脚本缓存")
            self.p.step_script(TOPIC, job, plan=plan, mode="video", video_targets=[3.0, 4.0])
            self.assertEqual(len(calls), 2, "切换模式必须重新生成")


class PromptConstraintTests(unittest.TestCase):
    def test_script_prompt_uses_per_shot_seconds(self) -> None:
        prompt = script_prompt(TOPIC, per_shot_seconds=[3.0, 5.0], shots=2)
        self.assertIn("第 1 段 3.0 秒", prompt)
        self.assertIn("第 2 段 5.0 秒", prompt)
        self.assertIn("4 字/秒", prompt)

    def test_localize_prompt_uses_per_shot_seconds(self) -> None:
        script = {"title": "t", "script": "中文稿", "storyboard": [], "hashtags": []}
        prompt = localize_prompt(script, per_shot_seconds=[4.0])
        self.assertIn("Shot 1: 4.0s", prompt)
        self.assertNotIn("Reference duration", prompt)
        plain = localize_prompt(script, seconds=50)
        self.assertIn("Reference duration is about 50", plain)


class PipelineModeRunTests(_TmpCfg):
    def test_mock_run_records_mode_in_alignment_and_render_meta(self) -> None:
        result = self.p.run(
            TOPIC, progress=lambda *a: None, force=True, bilingual=False,
            mode="video", video_targets=[2.5, 3.5],
        )
        self.assertTrue(Path(result.video).is_file())
        self.assertEqual(result.engine["alignment"]["mode"], "video")
        self.assertEqual(result.engine["alignment"]["video_targets"], [2.5, 3.5])
        out = Path(result.video)
        meta = read_json(out.parent / f".{out.stem}.render.json")
        self.assertEqual(meta["align_mode"], "freeze:video")

    def test_voice_not_rebuilt_on_asset_reorder(self) -> None:
        """调素材顺序只重合成成片：配音缓存（text_hash）不动。"""
        job = self.p.job_dir(TOPIC)
        job.mkdir(parents=True, exist_ok=True)
        plan = resolve_content_type(self.cfg)
        script = self.p.step_script(TOPIC, job, plan=plan)
        voice = self.p.step_voice(script, job)
        meta_before = read_json(job / "voice.json")
        mtime_before = (job / "voice.wav").stat().st_mtime_ns

        paths = []
        for i in range(len(script["storyboard"])):
            f = job / f"asset_{i}.txt"
            f.write_text("x")
            paths.append(str(f))
        assets = [{"path": p, "scene": str(i + 1)} for i, p in enumerate(paths)]
        reordered = list(reversed(deepcopy(assets)))
        # 素材顺序变化只影响合成签名，不影响配音 text_hash
        from offline_client.utils import stable_id
        order_a = stable_id("|".join(a["path"] for a in assets))
        order_b = stable_id("|".join(a["path"] for a in reordered))
        self.assertNotEqual(order_a, order_b, "顺序哈希必须区分素材排列")
        self.p.step_voice(script, job)
        self.assertEqual(read_json(job / "voice.json")["text_hash"], meta_before["text_hash"])
        self.assertEqual((job / "voice.wav").stat().st_mtime_ns, mtime_before, "配音不应重做")


class VideoSourceSliceTests(_TmpCfg):
    """视频配旁白：全视频（单段/多段）按每句真实时长自动切分源视频。"""

    def _voice(self, durations: list[float]):
        cursor = 0.0
        segs = []
        for d in durations:
            segs.append(SimpleNamespace(text="句", start=cursor, end=cursor + d))
            cursor += d
        return SimpleNamespace(segments=segs, duration=cursor, audio_path=Path("voice.wav"))

    def test_single_video_source_slices_by_real_voice_durations(self) -> None:
        job = self.p.job_dir(TOPIC)
        job.mkdir(parents=True, exist_ok=True)
        src = job.parent / "源视频.mp4"
        src.write_bytes(b"fake")
        voice = self._voice([2.0, 3.0, 5.0])
        assets = [{"path": str(src), "scene": i + 1} for i in range(3)]

        def fake_split(source, ranges, cfg, dest_dir=None):
            self.assertEqual(len(ranges), 3)
            # 切点来自真实配音时长累计，均分是 10/3≈3.33，这里应是 2/5/10
            self.assertAlmostEqual(ranges[0][1], 2.0, places=2)
            self.assertAlmostEqual(ranges[1][1], 5.0, places=2)
            self.assertAlmostEqual(ranges[2][1], 10.0, places=2)
            dest_dir.mkdir(parents=True, exist_ok=True)
            out = []
            for i in range(3):
                p = dest_dir / f"clip_{i}.mp4"
                p.write_bytes(b"x" * 2000)
                out.append(p)
            return out

        with patch("offline_client.pipeline.probe_duration", return_value=12.0), \
             patch("offline_client.pipeline.split_video", side_effect=fake_split) as sp:
            sliced = self.p.step_slice(
                assets, voice, job, mode="video", local_files=[str(src)],
            )
        self.assertEqual(len(sliced), 3)
        self.assertTrue(all(a.get("sliced") for a in sliced))
        self.assertEqual(sp.call_count, 1)
        cut = read_json(job / "slice.json")
        self.assertEqual(cut["segments"], [2.0, 3.0, 5.0])
        self.assertEqual(cut["video_seconds"], 12.0)

        # 同参数再跑一次：命中缓存，不重切
        with patch("offline_client.pipeline.probe_duration", return_value=12.0), \
             patch("offline_client.pipeline.split_video", side_effect=fake_split) as sp2:
            again = self.p.step_slice(
                assets, voice, job, mode="video", local_files=[str(src)],
            )
        self.assertEqual(sp2.call_count, 0)
        self.assertEqual([a["path"] for a in again], [a["path"] for a in sliced])

    def test_multi_videos_joined_then_sliced(self) -> None:
        """多段视频先按上传顺序拼成一个长视频源，再按每句真实时长切分。"""
        job = self.p.job_dir(TOPIC)
        job.mkdir(parents=True, exist_ok=True)
        a, b = job.parent / "a.mp4", job.parent / "b.mp4"
        a.write_bytes(b"a"); b.write_bytes(b"b")
        voice = self._voice([2.0, 3.0, 5.0])
        assets = [{"path": str(a), "scene": i + 1} for i in range(3)]
        joined = job.parent / "joined.mp4"
        joined.write_bytes(b"j" * 2000)

        def fake_join(files, cfg, dest_dir=None):
            self.assertEqual([Path(f).name for f in files], ["a.mp4", "b.mp4"])
            return joined

        def fake_split(source, ranges, cfg, dest_dir=None):
            self.assertEqual(Path(source), joined, "必须从拼接后的源视频切")
            self.assertAlmostEqual(ranges[0][1], 2.0, places=2)
            self.assertAlmostEqual(ranges[1][1], 5.0, places=2)
            self.assertAlmostEqual(ranges[2][1], 10.0, places=2)
            dest_dir.mkdir(parents=True, exist_ok=True)
            out = []
            for i in range(3):
                p = dest_dir / f"clip_{i}.mp4"
                p.write_bytes(b"x" * 2000)
                out.append(p)
            return out

        with patch("offline_client.pipeline.probe_duration", return_value=20.0), \
             patch("offline_client.pipeline.join_videos", side_effect=fake_join) as jn, \
             patch("offline_client.pipeline.split_video", side_effect=fake_split) as sp:
            sliced = self.p.step_slice(
                assets, voice, job, mode="video", local_files=[str(a), str(b)],
            )
        self.assertEqual(len(sliced), 3)
        self.assertTrue(all(a.get("sliced") for a in sliced))
        jn.assert_called_once()
        sp.assert_called_once()
        cut = read_json(job / "slice.json")
        self.assertEqual(cut["segments"], [2.0, 3.0, 5.0])
        self.assertEqual(cut["video_seconds"], 20.0)

        # 同参数再跑：命中缓存，不重拼也不重切
        with patch("offline_client.pipeline.probe_duration", return_value=20.0), \
             patch("offline_client.pipeline.join_videos", side_effect=fake_join) as jn2, \
             patch("offline_client.pipeline.split_video", side_effect=fake_split) as sp2:
            again = self.p.step_slice(
                assets, voice, job, mode="video", local_files=[str(a), str(b)],
            )
        self.assertEqual(jn2.call_count, 0)
        self.assertEqual(sp2.call_count, 0)
        self.assertEqual([a["path"] for a in again], [a["path"] for a in sliced])

    def test_mixed_image_video_is_not_sliced(self) -> None:
        """混有图片时保持「一素材一句」，不拼接也不切。"""
        job = self.p.job_dir(TOPIC)
        job.mkdir(parents=True, exist_ok=True)
        a, img = job.parent / "a.mp4", job.parent / "b.png"
        a.write_bytes(b"a"); img.write_bytes(b"b")
        voice = self._voice([2.0, 2.0])
        assets = [{"path": str(a)}, {"path": str(img)}]
        with patch("offline_client.pipeline.join_videos") as jn, \
             patch("offline_client.pipeline.split_video") as sp:
            out = self.p.step_slice(
                assets, voice, job, mode="video", local_files=[str(a), str(img)],
            )
        self.assertEqual(out, assets)
        jn.assert_not_called()
        sp.assert_not_called()

    def test_non_video_mode_is_not_sliced(self) -> None:
        job = self.p.job_dir(TOPIC)
        job.mkdir(parents=True, exist_ok=True)
        src = job.parent / "v.mp4"
        src.write_bytes(b"v")
        assets = [{"path": str(src)}]
        with patch("offline_client.pipeline.split_video") as sp:
            out = self.p.step_slice(
                assets, self._voice([2.0, 2.0]), job,
                mode="text", local_files=[str(src)],
            )
        self.assertEqual(out, assets)
        sp.assert_not_called()

    def test_voice_longer_than_video_clamps_to_end(self) -> None:
        job = self.p.job_dir(TOPIC)
        job.mkdir(parents=True, exist_ok=True)
        src = job.parent / "v.mp4"
        src.write_bytes(b"v")
        voice = self._voice([4.0, 4.0, 4.0])  # 共 12s，视频只有 8s
        assets = [{"path": str(src)} for _ in range(3)]
        captured = {}

        def fake_split(source, ranges, cfg, dest_dir=None):
            captured["ranges"] = ranges
            dest_dir.mkdir(parents=True, exist_ok=True)
            out = []
            for i in range(len(ranges)):
                p = dest_dir / f"clip_{i}.mp4"
                p.write_bytes(b"x" * 2000)
                out.append(p)
            return out

        with patch("offline_client.pipeline.probe_duration", return_value=8.0), \
             patch("offline_client.pipeline.split_video", side_effect=fake_split):
            sliced = self.p.step_slice(
                assets, voice, job, mode="video", local_files=[str(src)],
            )
        self.assertEqual(len(sliced), 3)
        ranges = captured["ranges"]
        self.assertAlmostEqual(ranges[0][1], 4.0, places=2)
        self.assertAlmostEqual(ranges[1][1], 8.0, places=2)
        self.assertLessEqual(ranges[-1][1], 8.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
