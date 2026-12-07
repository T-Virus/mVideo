"""BGM 背景音乐回归测试。

覆盖：
- prepare_bgm：比目标短循环补齐、比目标长自动剪裁（真实 ffmpeg）。
- mux_audio：带 BGM 时输出含音轨且时长受控；不带时命令不变。
- render_signature：bgm_sig 变化必须让成片缓存失效。
- step_compose：开/关 BGM、换 BGM 文件、改音量的缓存行为。
"""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from offline_client import compose, config as config_mod
from offline_client.config import Config, ffmpeg_exe
from offline_client.pipeline import Pipeline
from offline_client.utils import probe_duration

ROOT = Path(__file__).resolve().parent.parent
TOPIC = "BGM缓存回归"


def _make_tone(path: Path, seconds: float, freq: int = 440) -> None:
    subprocess.run(
        [ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
         f"sine=frequency={freq}:duration={seconds}",
         "-ar", "44100", "-ac", "2", str(path)],
        capture_output=True, timeout=60, check=True,
    )


def _make_silent_video(path: Path, seconds: float) -> None:
    subprocess.run(
        [ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
         f"color=c=black:s=64x64:r=10:d={seconds}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        capture_output=True, timeout=60, check=True,
    )


class _TmpCfg(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.storage_patch = patch.object(config_mod, "STORAGE", self.root / "storage")
        self.storage_patch.start()
        cfg_path = self.root / "config.toml"
        cfg_path.write_text((ROOT / "config.toml").read_text(encoding="utf-8"), encoding="utf-8")
        self.cfg = Config(cfg_path)
        self.cfg.ensure_dirs()
        self.p = Pipeline(self.cfg, mock=True)

    def tearDown(self) -> None:
        self.storage_patch.stop()
        self.tmp.cleanup()


class PrepareBgmTests(_TmpCfg):
    def test_loops_when_shorter_than_target(self) -> None:
        src = self.root / "bgm.mp3"
        _make_tone(src, 1.0)
        out = self.root / "bgm_5s.wav"
        compose.prepare_bgm(src, 5.0, out)
        self.assertTrue(out.is_file())
        self.assertAlmostEqual(probe_duration(out), 5.0, delta=0.3, msg="BGM 比目标短应循环补齐")

    def test_trims_when_longer_than_target(self) -> None:
        src = self.root / "bgm_long.mp3"
        _make_tone(src, 3.0)
        out = self.root / "bgm_1s.wav"
        compose.prepare_bgm(src, 1.0, out)
        self.assertAlmostEqual(probe_duration(out), 1.0, delta=0.2, msg="BGM 比目标长应自动剪裁")


class MuxAudioTests(_TmpCfg):
    def test_with_bgm_produces_mixed_audio_track(self) -> None:
        video = self.root / "v.mp4"
        _make_silent_video(video, 2.0)
        voice = self.root / "voice.wav"
        _make_tone(voice, 2.0, freq=300)
        bgm = self.root / "bgm.wav"
        _make_tone(bgm, 2.0, freq=600)
        out = self.root / "voiced.mp4"
        compose.mux_audio(video, voice, out, 2.0, bgm=bgm, bgm_volume=0.25)
        self.assertTrue(out.is_file())
        self.assertAlmostEqual(probe_duration(out), 2.0, delta=0.3)
        probe = subprocess.run(
            [ffmpeg_exe(), "-hide_banner", "-i", str(out)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        self.assertIn("Audio:", probe.stderr, "混音后必须带音轨")

    def test_without_bgm_keeps_single_input_filter(self) -> None:
        captured: list[list[str]] = []

        def fake_run_cmd(args, **kw):
            captured.append([str(a) for a in args])
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(compose, "run_cmd", side_effect=fake_run_cmd):
            compose.mux_audio(Path("v.mp4"), Path("voice.wav"), Path("o.mp4"), 3.0)
        joined = " ".join(captured[0])
        self.assertNotIn("-i bgm", joined.replace("\\", "/"))
        self.assertIn("[1:a]aformat", joined)
        self.assertNotIn("[2:a]", joined, "没传 BGM 不应出现第三输入")

    def test_with_bgm_filter_mixes_two_inputs(self) -> None:
        captured: list[list[str]] = []

        def fake_run_cmd(args, **kw):
            captured.append([str(a) for a in args])
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with patch.object(compose, "run_cmd", side_effect=fake_run_cmd):
            compose.mux_audio(
                Path("v.mp4"), Path("voice.wav"), Path("o.mp4"), 3.0,
                bgm=Path("bgm.wav"), bgm_volume=0.3,
            )
        joined = " ".join(captured[0])
        self.assertIn("[2:a]aformat", joined)
        self.assertIn("volume=0.300", joined)
        self.assertIn("amix=inputs=2", joined)


class RenderSignatureBgmTests(_TmpCfg):
    def test_bgm_sig_invalidates_cache(self) -> None:
        base = compose.render_signature(self.cfg, order_sig="o1", align_mode="freeze:text")
        self.assertEqual(
            compose.render_signature(self.cfg, "o1", "freeze:text", bgm_sig=""), base,
            "bgm_sig 为空不应改变既有签名",
        )
        self.assertNotEqual(
            compose.render_signature(self.cfg, "o1", "freeze:text", bgm_sig="b1"), base,
        )
        self.assertNotEqual(
            compose.render_signature(self.cfg, "o1", "freeze:text", bgm_sig="b2"),
            compose.render_signature(self.cfg, "o1", "freeze:text", bgm_sig="b1"),
        )


class StepComposeBgmCacheTests(_TmpCfg):
    def _prep(self) -> tuple[Path, Path, Path, SimpleNamespace]:
        job = self.p.job_dir(TOPIC)
        job.mkdir(parents=True, exist_ok=True)
        wav = job / "voice.wav"
        wav.write_bytes(b"fake audio")
        srt = job / "subtitle.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:03,000\n测试字幕\n", encoding="utf-8")
        (job / "assets.json").write_text("[]", encoding="utf-8")
        out = self.cfg.path_for("output", self.p._slug(TOPIC) + ".mp4")
        out.parent.mkdir(parents=True, exist_ok=True)
        voice = SimpleNamespace(audio_path=wav, duration=3.0, segments=[])
        return job, wav, srt, voice

    def test_bgm_toggle_and_file_change_invalidate_render(self) -> None:
        job, wav, srt, voice = self._prep()
        assets = [{"path": str(wav)}]
        script = {"storyboard": []}
        calls: list[tuple[Path | None, float | None]] = []

        def fake_compose(a, w, vp, dur, s, o, cfg, bgm=None, bgm_volume=None):
            calls.append((bgm, bgm_volume))
            o.write_bytes(b"x" * 20_000)
            import os
            import time
            stamp = time.time() + 30
            os.utime(o, (stamp, stamp))
            return o

        bgm1 = job / "bgm1.mp3"
        bgm1.write_bytes(b"song one")
        bgm2 = job / "bgm2.mp3"
        bgm2.write_bytes(b"song two")

        with patch.object(compose, "compose", side_effect=fake_compose):
            self.p.step_compose(assets, script, voice, srt, TOPIC)          # 无 BGM
            self.assertEqual(len(calls), 1)
            self.assertIsNone(calls[-1][0])
            self.p.step_compose(assets, script, voice, srt, TOPIC, bgm="")  # 开关关了
            self.assertEqual(len(calls), 1, "关 BGM 应复用无 BGM 成片")
            self.p.step_compose(assets, script, voice, srt, TOPIC, bgm=str(bgm1))
            self.assertEqual(len(calls), 2, "开 BGM 必须重新合成")
            self.assertEqual(calls[-1][0], bgm1)
            self.p.step_compose(assets, script, voice, srt, TOPIC, bgm=str(bgm1))
            self.assertEqual(len(calls), 2, "同一 BGM 应命中缓存")
            self.p.step_compose(assets, script, voice, srt, TOPIC, bgm=str(bgm2))
            self.assertEqual(len(calls), 3, "换 BGM 文件必须重新合成")
            out = self.cfg.path_for("output", self.p._slug(TOPIC) + ".mp4")
            from offline_client.utils import read_json
            meta = read_json(out.parent / f".{out.stem}.render.json")
            self.assertEqual(meta["bgm"], str(bgm2))
            self.assertTrue(meta["bgm_signature"])
            self.p.step_compose(assets, script, voice, srt, TOPIC)          # 再关掉
            self.assertEqual(len(calls), 4, "关 BGM 后不能复用带 BGM 的成片")

    def test_bgm_volume_change_invalidates_render(self) -> None:
        """调音量滑块：签名变化必须重新混音，且音量透传到 compose。"""
        job, wav, srt, voice = self._prep()
        assets = [{"path": str(wav)}]
        script = {"storyboard": []}
        calls: list[tuple[Path | None, float | None]] = []

        def fake_compose(a, w, vp, dur, s, o, cfg, bgm=None, bgm_volume=None):
            calls.append((bgm, bgm_volume))
            o.write_bytes(b"x" * 20_000)
            import os
            import time
            stamp = time.time() + 30
            os.utime(o, (stamp, stamp))
            return o

        bgm1 = job / "bgm1.mp3"
        bgm1.write_bytes(b"song one")
        with patch.object(compose, "compose", side_effect=fake_compose):
            self.p.step_compose(assets, script, voice, srt, TOPIC, bgm=str(bgm1), bgm_volume=0.2)
            self.assertEqual(len(calls), 1)
            self.assertAlmostEqual(calls[-1][1], 0.2)
            self.p.step_compose(assets, script, voice, srt, TOPIC, bgm=str(bgm1), bgm_volume=0.2)
            self.assertEqual(len(calls), 1, "同音量应命中缓存")
            self.p.step_compose(assets, script, voice, srt, TOPIC, bgm=str(bgm1), bgm_volume=0.6)
            self.assertEqual(len(calls), 2, "改音量必须重新合成")
            self.assertAlmostEqual(calls[-1][1], 0.6)
            # 超范围值被夹到 [0,1]
            self.p.step_compose(assets, script, voice, srt, TOPIC, bgm=str(bgm1), bgm_volume=1.5)
            self.assertAlmostEqual(calls[-1][1], 1.0)


class BgmUiWiringTests(unittest.TestCase):
    """界面接线：上传文件+音量滑块 → 后台任务参数（AppTest 官方驱动，JS 注入不算）。"""

    def setUp(self) -> None:
        from streamlit.testing.v1 import AppTest

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.storage_patch = patch.object(config_mod, "STORAGE", self.root / "storage")
        self.storage_patch.start()
        (self.root / "config.toml").write_text(
            (ROOT / "config.toml").read_text(encoding="utf-8"), encoding="utf-8"
        )
        self.bgm_file = self.root / "song.mp3"
        _make_tone(self.bgm_file, 1.0)
        self.at = AppTest.from_file(str(ROOT / "webui.py"), default_timeout=60)
        self.at.run()

    def tearDown(self) -> None:
        self.storage_patch.stop()
        self.tmp.cleanup()

    def _start_with(self, *, volume: int | None, bgm_on: bool):
        """驱动界面：传主题、上传 BGM、设滑块/开关，捕获 ctrl.start 的任务参数。"""
        at = self.at
        at.text_input[0].input("BGM界面接线主题")
        ups = [u for u in at.file_uploader if "背景音乐" in (u.label or "")]
        self.assertTrue(ups, "找不到 BGM 上传控件")
        ups[0].upload(self.bgm_file.name, self.bgm_file.read_bytes())
        toggles = [t for t in at.toggle if "烧录背景音乐" in (t.label or "")]
        self.assertTrue(toggles, "找不到烧录开关")
        toggles[0].set_value(bgm_on)
        sliders = [s for s in at.slider if "背景音乐音量" in (s.label or "")]
        self.assertTrue(sliders, "找不到音量滑块")
        if volume is not None:
            sliders[0].set_value(volume)
        checks = [c for c in at.checkbox if "先看看效果" in (c.label or "")]
        self.assertTrue(checks, "找不到 mock 勾选框")
        checks[0].check()

        captured: dict = {}

        def fake_start(self_ctrl, fn, *args, **kwargs):
            captured.update(kwargs)
            captured["topic"] = args[0] if args else ""
            return False  # 不真的起任务

        at.run()
        with patch(
            "offline_client.task.TaskController.start", autospec=True,
            side_effect=fake_start,
        ):
            btns = [b for b in at.button if "一键生成" in (b.label or "")]
            self.assertTrue(btns)
            btns[0].click().run()
        self.assertFalse([e.value for e in at.exception])
        return captured

    def test_slider_volume_reaches_pipeline_kwargs(self) -> None:
        cap = self._start_with(volume=80, bgm_on=True)
        self.assertIn("bgm", cap, "任务参数必须带 bgm")
        self.assertTrue(cap["bgm"] and Path(cap["bgm"]).is_file(), "BGM 应落盘并透传路径")
        self.assertAlmostEqual(float(cap["bgm_volume"]), 0.8, places=3)

    def test_toggle_off_sends_empty_bgm(self) -> None:
        cap = self._start_with(volume=80, bgm_on=False)
        self.assertEqual(cap.get("bgm", ""), "", "关开关后不应烧录 BGM")


if __name__ == "__main__":
    unittest.main(verbosity=2)