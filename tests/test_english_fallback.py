"""双语任务「只出中文」不得静默降级。

现场：一次真实双语任务的英文链路中途挂起，任务仍标记完成、界面只显示中文版，
用户完全不知道英文没出。修复后要求：
1. Pipeline 英文异常留堆栈，且英文缺失时 engine["english_warning"] 必有值；
2. WebUI 完成态显式提示「英文版没生成」并给「补做英文版」按钮；
3. TaskController.rerun() 允许非活动态用上次参数重跑（缓存复用）。
"""
from __future__ import annotations

import inspect
import subprocess
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path

from offline_client.config import ffmpeg_exe
from offline_client.pipeline import Pipeline, Result
from offline_client.task import (
    ACTIVE_STATES, TaskController, TaskState, TaskStatus,
)

ROOT = Path(__file__).resolve().parent.parent
WEBUI = ROOT / "webui.py"


def _wait(ctrl: TaskController, timeout: float = 3.0):
    thread = ctrl._thread
    if thread is not None:
        thread.join(timeout=timeout)
    return ctrl.status


class _StubController:
    """把 WebUI 结果面板钉在 COMPLETED，并记录按钮是否真的调用了控制器。"""

    def __init__(self, result=None):
        self._status = TaskStatus(
            state=TaskState.COMPLETED, topic="英文缺失回归", job_id="fake_job",
            step=9, total_steps=9, message="已完成", progress=1.0,
            started_at=time.time(), result=result,
        )
        self.calls: list[str] = []

    @property
    def status(self):
        return replace(self._status)

    def is_active(self):
        return self._status.state in ACTIVE_STATES

    def rerun(self):
        self.calls.append("rerun")
        return True


def _make_tiny_mp4(path: Path) -> None:
    subprocess.run(
        [ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
         "color=c=black:s=64x64:r=10:d=0.3",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        capture_output=True, timeout=60, check=True,
    )


def _fake_result(video: Path) -> Result:
    return Result(
        job_id="fake_job", topic="英文缺失回归", title="英文缺失回归",
        video=str(video), srt=str(video.with_suffix(".srt")),
        script=str(video.with_suffix(".json")), duration=0.3, shots=1,
        elapsed=0.4, engine={}, bilingual=False,
    )


class LocalizeNoEnglishScriptTests(unittest.TestCase):
    """回归：mock+双语且没英文稿时，step_localize 曾因
    `bool(en_reply or "").strip()` 优先级 bug 直接崩（英文版生成失败）。"""

    def setUp(self) -> None:
        from unittest.mock import patch

        from offline_client import config as config_mod
        from offline_client.config import Config

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patcher = patch.object(config_mod, "STORAGE", self.root / "storage")
        self.patcher.start()
        cfg_path = self.root / "config.toml"
        cfg_path.write_text((ROOT / "config.toml").read_text(encoding="utf-8"), encoding="utf-8")
        self.cfg = Config(cfg_path)
        self.cfg.ensure_dirs()

    def tearDown(self) -> None:
        self.patcher.stop()
        self.tmp.cleanup()

    def test_step_localize_mock_without_en_data(self) -> None:
        from offline_client.content_types import resolve

        p = Pipeline(self.cfg, mock=True)
        topic = "双语mock回归"
        job = p.job_dir(topic)
        job.mkdir(parents=True, exist_ok=True)
        script = p.step_script(topic, job, plan=resolve(self.cfg))
        en = p.step_localize(script, job, en_data=None, en_reply="")
        self.assertTrue(en.get("storyboard"), "mock 应产出占位英文稿而不是抛异常")
        self.assertEqual(len(en["storyboard"]), len(script["storyboard"]))


class RerunControllerTests(unittest.TestCase):
    def test_rerun_from_completed_reuses_saved_job(self):
        ctrl = TaskController()
        runs: list[int] = []

        def job(*, controller, **_kwargs):
            runs.append(1)
            controller.checkpoint(1, 1, "步骤")
            return "ok"

        self.assertTrue(ctrl.start(job, topic="补做英文", force=False, bilingual=True))
        self.assertEqual(_wait(ctrl).state, TaskState.COMPLETED)
        self.assertNotIn(ctrl.status.state, ACTIVE_STATES)
        self.assertTrue(ctrl.rerun(), "COMPLETED 态应允许用原参数补跑")
        self.assertEqual(_wait(ctrl).state, TaskState.COMPLETED)
        self.assertEqual(len(runs), 2)

    def test_rerun_rejected_while_active(self):
        ctrl = TaskController()
        gate = threading.Event()

        def job(*, controller, **_kwargs):
            controller.checkpoint(1, 1, "步骤")
            gate.wait(2)
            return "ok"

        ctrl.start(job, topic="活动任务")
        try:
            self.assertFalse(ctrl.rerun(), "活动态不允许 rerun")
        finally:
            gate.set()
            _wait(ctrl)


class PipelineWarningTests(unittest.TestCase):
    def test_english_failure_is_not_swallowed(self):
        src = inspect.getsource(Pipeline._run_unlocked)
        self.assertIn("logger.opt(exception=exc).warning(en_warning)", src)
        self.assertIn("if bilingual and not video_en_path and not en_warning", src)
        self.assertIn('"english_warning": en_warning', src)

    def test_no_english_script_skips_instead_of_failing(self):
        """开了双语但没写英文稿：跳过（可预期），不当成失败，避免补做死循环。"""
        src = inspect.getsource(Pipeline._run_unlocked)
        self.assertIn('en_data is None', src)
        self.assertIn('en_skipped = "这次没有英文稿', src)
        self.assertIn("bilingual = False", src)
        self.assertIn('"english_skipped": en_skipped', src)


class ResultPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from streamlit.testing.v1 import AppTest

        cls.tmp = tempfile.TemporaryDirectory()
        cls.video = Path(cls.tmp.name) / "tiny.mp4"
        _make_tiny_mp4(cls.video)
        cls.at = AppTest.from_file(str(WEBUI), default_timeout=30)
        cls.at.run()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _run_with(self, result):
        stub = _StubController(result)
        self.at.session_state["task_ctrl"] = stub
        # 上个用例完成后会跳到作品库；每次都先回到创作页再测完成态
        self.at.session_state["pending_nav"] = "✨ 创作"
        if "lib_jumped_job" in self.at.session_state:
            del self.at.session_state["lib_jumped_job"]
        self.at.run()
        self.assertEqual(
            self.at.session_state["current_nav"], "🎞️ 作品库",
            "创作完成后应直接跳到作品库",
        )
        self.assertEqual(
            [e.message for e in self.at.exception], [], "结果面板渲染报错"
        )
        return stub

    def test_partial_result_shows_fix_button_and_calls_rerun(self):
        result = replace(
            _fake_result(self.video), bilingual=True, video_en="",
            engine={"english_warning": "英文版生成失败：模拟异常"},
        )
        stub = self._run_with(result)
        self.assertIn("🔁 补做英文版", [b.label for b in self.at.button])
        self.at.button(key="result_fix_en").click()
        self.at.run()
        self.assertIn("rerun", stub.calls, "补做按钮必须真的触发重跑")

    def test_complete_result_has_no_fix_button(self):
        result = replace(
            _fake_result(self.video), bilingual=True,
            video_en=str(self.video), engine={},
        )
        self._run_with(result)
        self.assertNotIn("🔁 补做英文版", [b.label for b in self.at.button])


if __name__ == "__main__":
    unittest.main()
