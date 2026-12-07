"""交付加固回归：部署脚本、删除语义、选题缓存、失败日志、配置与音频校验。"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import toml

from offline_client.compose import validate_av_drift
from offline_client.config import Config
from offline_client.hot_topics import HotTopicService
from offline_client.pipeline import Pipeline
from offline_client.task import TaskController, TaskState
from offline_client.tts import CosyVoiceClient, TTSError
from offline_client.utils import video_job_dir, write_json_atomic


class _FakeCfg:
    def __init__(self, root: Path) -> None:
        self.root = root

    def path_for(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)

    def get(self, section: str, key: str, default=None):
        return default


def _valid_topic_payload() -> dict:
    from datetime import datetime, timedelta

    return {
        "data_source": "模型趋势判断，非平台实时榜单",
        "category": "宠物",
        "generated_at": (datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds"),
        "topics": [{
            "title": "猫咪为什么喜欢钻纸箱",
            "why_hot": "冬天流浪动物救助话题升温",
            "hook": "纸箱里藏着猫咪的秘密",
            "keywords": ["cat", "box", "winter"],
        }],
    }


class TestDeploymentScripts(unittest.TestCase):
    def test_launcher_has_no_absolute_path(self):
        text = (ROOT / "启动客户端.bat").read_text(encoding="utf-8")
        self.assertNotIn(r"D:\Code\mVideo", text)
        self.assertIn(r"%~dp0.venv-cosy", text)
        self.assertIn("import streamlit", text)

    def test_setup_installs_client_dependencies(self):
        text = (ROOT / "setup_cosy_env.bat").read_text(encoding="utf-8")
        self.assertIn("-r CosyVoice\\requirements.txt", text)
        self.assertIn("-r requirements.txt", text)
        self.assertIn("Client dependencies verified", text)


class TestDeleteSemantics(unittest.TestCase):
    def test_video_job_dir_prefers_render_meta(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg, job = _FakeCfg(root), root / "jobs" / "abc12345_主题"
            job.mkdir(parents=True)
            out = root / "output" / "主题.mp4"
            write_json_atomic(root / "output" / ".主题.render.json", {"job_id": job.name})
            self.assertEqual(video_job_dir(out, cfg), job)

    def test_video_job_dir_falls_back_to_slug(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg, job = _FakeCfg(root), root / "jobs" / "abc12345_主题"
            job.mkdir(parents=True)
            self.assertEqual(
                video_job_dir(root / "output" / "主题_en.mp4", cfg), job
            )

    def test_webui_delete_removes_video_meta_and_job(self):
        st = MagicMock()
        st.session_state = {}
        with patch.dict(sys.modules, {"streamlit": st}):
            sys.modules.pop("webui", None)
            import webui
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg, job = _FakeCfg(root), root / "jobs" / "abc12345_主题"
            job.mkdir(parents=True)
            (job / "script.json").write_text("{}", encoding="utf-8")
            out_dir = root / "output"
            out_dir.mkdir()
            video = out_dir / "主题.mp4"
            video.write_bytes(b"x" * 2048)
            meta = out_dir / ".主题.render.json"
            write_json_atomic(meta, {"job_id": job.name})
            webui.cfg = cfg
            webui._delete_video(video)
            self.assertFalse(video.exists())
            self.assertFalse(meta.exists())
            self.assertFalse(job.exists())


class TestTopicCacheIsolation(unittest.TestCase):
    def test_cache_is_per_category_and_expires(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch("offline_client.config.STORAGE", root):
                cfg = Config()
                service = HotTopicService(cfg, mock=True)
                pet = _valid_topic_payload()
                write_json_atomic(service._cache_path("宠物"), pet)
                self.assertIsNotNone(service.cached("宠物"))
                self.assertIsNone(service.cached("科技"), "换方向不能沿用旧选题")

                pet["generated_at"] = "2020-01-01T00:00:00"
                write_json_atomic(service._cache_path("宠物"), pet)
                self.assertIsNone(service.cached("宠物"), "过期缓存必须失效")
                self.assertIsNotNone(service.cached("宠物", max_age_hours=0), "TTL=0 表示永不过期")


class TestFailureLogging(unittest.TestCase):
    def test_failed_task_logs_traceback(self):
        controller = TaskController()

        def broken(**kwargs):
            raise ValueError("模拟失败")

        with patch("offline_client.task.logger") as log:
            controller.start(broken, topic="失败日志测试")
            for _ in range(100):
                if controller.status.state != TaskState.RUNNING:
                    break
                time.sleep(0.02)
            log.opt.assert_called_once()
            _, kwargs = log.opt.call_args
            self.assertIn("exception", kwargs)
            self.assertIs(kwargs["exception"][0], ValueError)
        self.assertEqual(controller.status.state, TaskState.FAILED)


class TestPipelineStateReset(unittest.TestCase):
    def test_state_does_not_leak_between_runs(self):
        with tempfile.TemporaryDirectory() as td:
            with patch("offline_client.config.STORAGE", Path(td)):
                pipeline = Pipeline(Config(), mock=True)
                pipeline.asset_warning = "上一条的降级告警"
                pipeline.run("状态重置测试", progress=lambda *a: None, force=True, bilingual=False)
                self.assertEqual(pipeline.asset_warning, "")


class TestConfigAndMetadata(unittest.TestCase):
    def test_config_has_no_dead_app_keys_and_has_volume(self):
        cfg = Config()
        for key in ("name", "language", "log_level"):
            self.assertNotIn(key, cfg.data.get("app", {}), f"[app].{key} 无人读取，应移除")
        self.assertIn("volume", cfg.data.get("cosyvoice", {}))
        self.assertIn("max_av_drift_seconds", cfg.data.get("video", {}))

    def test_pyproject_dependencies_match_requirements(self):
        project = toml.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        deps = {d.lower() for d in project["project"]["dependencies"]}
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name = line.split(">=")[0].split("==")[0].strip().lower()
            self.assertTrue(any(name in d for d in deps), f"{name} 缺少打包依赖声明")

    def test_main_exposes_manual_bridge_commands(self):
        """CLI 提供手动桥接的提示词/回复入口，且不再有豆包 GUI 校准命令。"""
        text = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("def cmd_script", text)
        self.assertIn("def cmd_ingest", text)
        self.assertIn("def cmd_topics", text)
        self.assertNotIn("calibrate-buttons", text)
        self.assertNotIn("DoubaoDesktop", text)


class TestAudioUrlValidation(unittest.TestCase):
    def test_rejects_http_error_and_html(self):
        with patch("offline_client.tts.requests.get") as get:
            err = MagicMock()
            err.raise_for_status.side_effect = RuntimeError("404 Not Found")
            get.return_value = err
            with self.assertRaises(Exception):
                CosyVoiceClient._fetch_audio_url("http://localhost/bad.wav")

            html = MagicMock()
            html.raise_for_status.return_value = None
            html.headers = {"Content-Type": "text/html"}
            html.content = b"<html>not audio</html>" * 40
            get.return_value = html
            with self.assertRaises(TTSError):
                CosyVoiceClient._fetch_audio_url("http://localhost/page")

    def test_accepts_real_audio_bytes(self):
        with patch("offline_client.tts.requests.get") as get:
            resp = MagicMock()
            resp.raise_for_status.return_value = None
            resp.headers = {"Content-Type": "audio/wav"}
            resp.content = b"RIFF" + b"\0" * 512
            get.return_value = resp
            self.assertEqual(
                CosyVoiceClient._fetch_audio_url("http://localhost/a.wav"), resp.content
            )


class TestAvDriftGate(unittest.TestCase):
    def test_large_drift_aborts(self):
        cfg = _FakeCfg(Path(tempfile.gettempdir()))
        with self.assertRaises(RuntimeError):
            validate_av_drift(60.0, 10.0, cfg)

    def test_small_drift_passes(self):
        cfg = _FakeCfg(Path(tempfile.gettempdir()))
        self.assertLessEqual(validate_av_drift(10.2, 10.0, cfg), 0.5)


if __name__ == "__main__":
    unittest.main()
