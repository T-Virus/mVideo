"""多尺寸输出回归：尺寸预设、任务级隔离、封面缩略图、界面接线。"""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from offline_client import config as config_mod
from offline_client.compose import render_signature
from offline_client.config import Config, ffmpeg_exe
from offline_client.media import make_poster
from offline_client.pipeline import Pipeline, VIDEO_SIZES, apply_video_size

ROOT = Path(__file__).resolve().parent.parent
TOPIC = "尺寸输出回归"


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

    def tearDown(self) -> None:
        self.storage_patch.stop()
        self.tmp.cleanup()


class ApplySizeTests(_TmpCfg):
    def test_presets_and_isolation(self) -> None:
        for key, (w, h) in VIDEO_SIZES.items():
            rc = apply_video_size(self.cfg, key)
            self.assertIsNot(rc, self.cfg, "覆盖尺寸必须返回新 Config，不改全局")
            self.assertEqual((rc.get("video", "width"), rc.get("video", "height")), (w, h))
            self.assertEqual(
                (self.cfg.get("video", "width"), self.cfg.get("video", "height")),
                (1080, 1920), "全局配置不能被污染",
            )
        self.assertIs(apply_video_size(self.cfg, ""), self.cfg, "空值原样返回")
        self.assertIs(apply_video_size(self.cfg, "4:3"), self.cfg, "未知预设原样返回")

    def test_signature_differs_per_size(self) -> None:
        sigs = set()
        for key in VIDEO_SIZES:
            sigs.add(render_signature(apply_video_size(self.cfg, key)))
        self.assertEqual(len(sigs), len(VIDEO_SIZES), "三种尺寸必须产生三个不同的渲染签名")


class MockRunSizeTests(_TmpCfg):
    def test_mock_run_outputs_selected_square(self) -> None:
        """端到端：选 1:1 后成片真实分辨率是 1080x1080（走真实 ffmpeg 合成）。"""
        from offline_client.compose import _probe_size

        p = Pipeline(self.cfg, mock=True)
        result = p.run(
            TOPIC, progress=lambda *a: None, force=True, bilingual=False,
            video_size="1:1",
        )
        w, h, _ = _probe_size(Path(result.video))
        self.assertEqual((w, h), (1080, 1080), "成片必须是所选方屏尺寸")
        self.assertEqual(result.engine["alignment"]["video_size"], "1080x1080")
        # 全局配置未被任务改写
        self.assertEqual((self.cfg.get("video", "width"), self.cfg.get("video", "height")), (1080, 1920))


class MakePosterTests(_TmpCfg):
    def test_poster_generated_and_cached(self) -> None:
        src = self.root / "tiny.mp4"
        subprocess.run(
            [str(ffmpeg_exe()), "-y", "-f", "lavfi", "-i",
             "color=c=green:s=1080x1920:r=10:d=1",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)],
            capture_output=True, timeout=90, check=True,
        )
        poster = make_poster(src, self.cfg)
        self.assertIsNotNone(poster)
        poster = Path(poster)
        self.assertTrue(poster.is_file() and poster.stat().st_size > 500)
        from PIL import Image

        with Image.open(poster) as im:
            self.assertGreater(im.height, 0)
            self.assertAlmostEqual(im.width / im.height, 1080 / 1920, delta=0.02)
        # 同文件再取一次直接命中缓存（路径按指纹）
        self.assertEqual(make_poster(src, self.cfg), poster)

    def test_missing_file_returns_none(self) -> None:
        self.assertIsNone(make_poster(self.root / "不存在.mp4", self.cfg))


class SizeUiWiringTests(unittest.TestCase):
    def test_pills_selection_reaches_pipeline_kwargs(self) -> None:
        from streamlit.testing.v1 import AppTest

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        storage_patch = patch.object(config_mod, "STORAGE", root / "storage")
        storage_patch.start()
        self.addCleanup(storage_patch.stop)
        (root / "config.toml").write_text(
            (ROOT / "config.toml").read_text(encoding="utf-8"), encoding="utf-8"
        )
        at = AppTest.from_file(str(ROOT / "webui.py"), default_timeout=60)
        at.run()
        at.text_input[0].input("尺寸界面接线主题")
        pills = [x for x in at.pills if "输出尺寸" in (x.label or "")]
        self.assertTrue(pills, "找不到输出尺寸选择器")
        pills[0].set_value("横屏 16:9")
        checks = [c for c in at.checkbox if "先看看效果" in (c.label or "")]
        self.assertTrue(checks, "找不到 mock 勾选框")
        checks[0].check()
        at.run()

        captured: dict = {}

        def fake_start(self_ctrl, fn, *args, **kwargs):
            captured.update(kwargs)
            return False

        with patch(
            "offline_client.task.TaskController.start", autospec=True,
            side_effect=fake_start,
        ):
            btns = [b for b in at.button if "一键生成" in (b.label or "")]
            self.assertTrue(btns)
            btns[0].click().run()
        self.assertFalse([e.value for e in at.exception])
        self.assertEqual(captured.get("video_size"), "16:9", "尺寸选择必须透传到任务参数")


if __name__ == "__main__":
    unittest.main(verbosity=2)
