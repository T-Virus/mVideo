"""P2 工程化加固的回归测试。

覆盖：任务 ID 日志上下文、rubberband 降调、素材溯源与合规闸门、文档一致性。
运行：.venv-cosy/Scripts/python.exe -m unittest discover -s tests -p "test_*.py" -v
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from loguru import logger
from PIL import Image

from offline_client import config as config_mod, tts
from offline_client.config import Config
from offline_client.pipeline import (
    Pipeline, script_content_signature, trace_assets, validate_assets,
)
from offline_client.tts import CosyVoiceClient, pitch_filter
from offline_client.utils import job_log, write_json_atomic


class P2ProfessionalTests(unittest.TestCase):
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

    def tearDown(self) -> None:
        self.storage_patch.stop()
        self.tmp.cleanup()

    def _image(self, name: str, size: tuple[int, int] = (128, 128)) -> Path:
        path = self.root / name
        Image.effect_noise(size, 40).convert("RGB").save(path, format="PNG")
        return path

    # ------------------------------------------------ P2-1 日志
    def test_job_log_binds_task_id_and_component(self) -> None:
        records: list[dict] = []
        sink = logger.add(lambda m: records.append(dict(m.record["extra"])), level="INFO")
        try:
            with job_log("abc123_测试主题", "testcomp"):
                logger.info("任务日志标记")
        finally:
            logger.remove(sink)
        hit = [r for r in records if r.get("job_id") == "abc123_测试主题"]
        self.assertTrue(hit, "任务 ID 未写入日志上下文")
        self.assertEqual(hit[-1].get("component"), "testcomp")
        self.assertEqual(logger._core.extra.get("job_id", "-"), "-", "上下文泄漏到任务外")

    def test_log_file_sink_configured(self) -> None:
        import offline_client.utils as utils

        sinks = list(logger._core.handlers.values())
        self.assertGreaterEqual(len(sinks), 2, "至少应有 stderr 与文件两个 sink")
        self.assertTrue(utils._LOG_DIR.name == "logs")

    # ------------------------------------------------ P2-4 降调
    def test_pitch_filter_prefers_rubberband(self) -> None:
        with patch.object(tts, "ffmpeg_supports_rubberband", return_value=True):
            af, used = pitch_filter(0.72, 1.0, "auto")
        self.assertEqual(used, "rubberband")
        self.assertIn("rubberband=pitch=0.720:tempo=1.0", af)
        self.assertNotIn("asetrate", af)

    def test_pitch_filter_falls_back_with_warning(self) -> None:
        with patch.object(tts, "ffmpeg_supports_rubberband", return_value=False):
            af, used = pitch_filter(0.75, 1.0, "auto")
        self.assertEqual(used, "asetrate")
        self.assertIn("asetrate=44100*0.75", af)
        self.assertIn("atempo=1.333", af)
        af2, used2 = pitch_filter(0.75, 1.0, "off")
        self.assertEqual((af2, used2), ("volume=1.0", "none"))

    def test_voice_signature_tracks_pitch_method(self) -> None:
        client = CosyVoiceClient(self.cfg)
        base = client.voice_signature("中文男")
        self.cfg.data["cosyvoice"]["pitch_method"] = "off"
        self.assertNotEqual(client.voice_signature("中文男"), base, "换降调算法必须重合成")

    # ------------------------------------------------ P2-3 素材
    def test_validate_assets_accepts_good_rejects_bad(self) -> None:
        good = self._image("good.png")
        tiny = self.root / "tiny.png"
        tiny.write_bytes(b"\x89PNG\r\n\x1a\n")
        wrong_type = self.root / "bad.exe"
        wrong_type.write_bytes(b"MZ" + b"x" * 4096)
        small = self._image("small.png", (32, 32))
        accepted, report = validate_assets(
            [{"path": str(good)}, {"path": str(tiny)},
             {"path": str(wrong_type)}, {"path": str(small)}],
            self.cfg,
        )
        self.assertEqual([a["path"] for a in accepted], [str(good)])
        self.assertEqual(len(report["rejected"]), 3)
        reasons = " ".join(r["reasons"][0] for r in report["rejected"])
        self.assertIn("文件过小", reasons)
        self.assertIn("格式不支持", reasons)
        self.assertIn("尺寸过小", reasons)

    def test_trace_assets_records_prompt_source_and_hash(self) -> None:
        good = self._image("trace.png")
        script = {"storyboard": [{
            "scene": 7, "description": "小猫钻进纸箱", "asset_keyword": "cat box",
        }]}
        traced = trace_assets([{"path": str(good)}], script, "doubao")
        a = traced[0]
        self.assertEqual(a["prompt"], "小猫钻进纸箱")
        self.assertEqual(a["asset_keyword"], "cat box")
        self.assertEqual(a["scene"], 7)
        self.assertEqual(a["source"], "doubao")
        self.assertEqual(a["trace_version"], 1)
        self.assertEqual(len(a["content_sha256"]), 16)

    def test_bad_cached_asset_forces_regeneration(self) -> None:
        p = Pipeline(self.cfg, mock=True)
        job = self.cfg.path_for("jobs", "素材合规缓存验证")
        job.mkdir(parents=True, exist_ok=True)
        script = p.step_script("素材合规缓存验证", job)
        bad = [{"path": str(self.root / "missing.png"), "source": "mock"}]
        write_json_atomic(job / "assets.json", bad)
        write_json_atomic(job / "assets.meta.json", {
            "script_signature": script_content_signature(script),
            "signature": "", "source": "mock", "count": 1,
        })
        assets = p.step_assets(script, job)
        self.assertEqual(len(assets), len(script["storyboard"]))
        self.assertTrue(all(Path(a["path"]).is_file() for a in assets))
        self.assertTrue(all(a.get("content_sha256") for a in assets))

    # ------------------------------------------------ 文档一致性
    def test_readme_matches_current_logic(self) -> None:
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("N 段字幕时间轴", readme)
        self.assertIn("参考时长只是提示", readme)
        self.assertIn("rubberband", readme)
        self.assertIn("storage/logs", readme)
        self.assertIn("content_sha256", readme)


if __name__ == "__main__":
    unittest.main()
