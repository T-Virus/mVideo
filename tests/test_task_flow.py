"""任务状态机的端到端回归：开始 / 优雅停止 / 取消 / 继续 / 失败 / 重试。

覆盖两层：
1. TaskController 在真实后台线程里跑 job，状态与进度按 checkpoint 流转；
2. WebUI 的各状态面板与操作按钮在 AppTest 中可用（点击后确实调用控制器）。
"""
from __future__ import annotations

import subprocess
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from offline_client.config import ffmpeg_exe
from offline_client.pipeline import Result
from offline_client.task import (
    ACTIVE_STATES,
    TaskCancelled,
    TaskController,
    TaskState,
    TaskStatus,
    TaskStopped,
)

ROOT = Path(__file__).resolve().parent.parent
WEBUI = ROOT / "webui.py"


def _wait(ctrl: TaskController, timeout: float = 3.0) -> TaskStatus:
    thread = ctrl._thread
    if thread is not None:
        thread.join(timeout=timeout)
    return ctrl.status


class TaskStateMachineTests(unittest.TestCase):
    def test_full_cycle_idle_running_completed_reset(self):
        """正常链路：IDLE → RUNNING → COMPLETED，进度到 1.0，可重置回 IDLE。"""
        ctrl = TaskController()
        self.assertEqual(ctrl.status.state, TaskState.IDLE)

        def job(*, controller):
            for i in range(1, 6):
                controller.checkpoint(i, 5, f"步骤{i}")
                time.sleep(0.005)
            return "done"

        self.assertTrue(ctrl.start(job, topic="正常任务"))
        self.assertFalse(ctrl.start(job), "活动任务期间不允许重复启动")
        s = _wait(ctrl)
        self.assertEqual(s.state, TaskState.COMPLETED)
        self.assertEqual(s.progress, 1.0)
        self.assertEqual(s.result, "done")
        self.assertEqual(s.step, 5)
        self.assertGreater(s.finished_at, s.started_at)
        self.assertNotIn(s.state, ACTIVE_STATES)
        ctrl.reset()
        self.assertEqual(ctrl.status.state, TaskState.IDLE)

    def test_graceful_stop_then_resume(self):
        """优雅停止：当前步骤跑完、下个 checkpoint 才停；继续后从头重跑并复用缓存语义。"""
        ctrl = TaskController()
        gate = threading.Event()
        entered = threading.Event()
        runs = []

        def job(*, controller):
            runs.append(1)
            controller.checkpoint(1, 3, "步骤1")
            entered.set()
            gate.wait(2)
            controller.checkpoint(2, 3, "步骤2")  # stop 信号在这里生效
            controller.checkpoint(3, 3, "步骤3")
            return "done"

        ctrl.start(job, topic="停止任务")
        self.assertTrue(entered.wait(2), "任务应进入可暂停步骤")
        self.assertTrue(ctrl.stop())
        self.assertEqual(ctrl.status.state, TaskState.STOPPING)
        self.assertFalse(ctrl.stop(), "STOPPING 期间重复 stop 应无效")
        gate.set()
        s = _wait(ctrl)
        self.assertEqual(s.state, TaskState.STOPPED)
        self.assertEqual(s.step, 1, "优雅停止不应推进到下一步")
        self.assertTrue(ctrl.resume())
        self.assertEqual(ctrl.status.state, TaskState.RUNNING)
        s = _wait(ctrl)
        self.assertEqual(s.state, TaskState.COMPLETED)
        self.assertEqual(len(runs), 2, "继续 = 重新入队，已完成步骤由缓存秒过")
        self.assertEqual(s.progress, 1.0)

    def test_cancel_then_resume(self):
        """取消在下一个检查点立即中断；继续后同样可完成。"""
        ctrl = TaskController()
        gate = threading.Event()

        def job(*, controller):
            controller.checkpoint(1, 3, "步骤1")
            gate.wait(2)
            controller.note("分句级备注")  # note 也响应取消
            controller.checkpoint(2, 3, "步骤2")
            return "done"

        ctrl.start(job, topic="取消任务")
        self.assertTrue(ctrl.cancel())
        self.assertEqual(ctrl.status.state, TaskState.CANCELLING)
        gate.set()
        s = _wait(ctrl)
        self.assertEqual(s.state, TaskState.CANCELLED)
        self.assertTrue(ctrl.resume())
        s = _wait(ctrl)
        self.assertEqual(s.state, TaskState.COMPLETED)

    def test_failure_records_step_and_retry_recovers(self):
        """失败必须记录失败步骤与异常类型；重试可恢复成功。"""
        ctrl = TaskController()
        calls = []

        def job(*, controller):
            calls.append(1)
            controller.checkpoint(1, 3, "步骤1")
            if len(calls) == 1:
                controller.checkpoint(2, 3, "步骤2")
                raise ValueError("模拟合成失败")
            controller.checkpoint(2, 3, "步骤2")
            controller.checkpoint(3, 3, "步骤3")
            return "recovered"

        # 故障注入会写 ERROR 堆栈（P2 要求保留），这里屏蔽 sink 避免污染运行日志
        with patch("offline_client.task.logger"):
            ctrl.start(job, topic="失败任务")
            s = _wait(ctrl)
        self.assertEqual(s.state, TaskState.FAILED)
        self.assertEqual(s.failed_step, 2)
        self.assertIn("ValueError", s.error)
        self.assertIsNone(s.result)
        with patch("offline_client.task.logger"):
            self.assertTrue(ctrl.retry())
            s = _wait(ctrl)
        self.assertEqual(s.state, TaskState.COMPLETED)
        self.assertEqual(s.result, "recovered")
        self.assertEqual(len(calls), 2)
        self.assertEqual(s.progress, 1.0)

    def test_note_ignores_stop_but_probe_honours_it(self):
        """note 只响应取消，probe 响应停止与取消——语义不能混淆。"""
        ctrl = TaskController()
        ctrl.begin(topic="语义检查")
        ctrl.checkpoint(1, 2, "步骤1")
        ctrl.stop()
        ctrl.note("备注不应被 stop 打断")  # 不抛异常
        with self.assertRaises(TaskStopped):
            ctrl.probe()

        ctrl2 = TaskController()
        ctrl2.begin(topic="语义检查2")
        ctrl2.checkpoint(1, 2, "步骤1")
        ctrl2.cancel()
        with self.assertRaises(TaskCancelled):
            ctrl2.note("备注应被取消打断")
        with self.assertRaises(TaskCancelled):
            ctrl2.probe()

    def test_snapshot_is_copy_and_active_reset_blocked(self):
        """快照不能改内部状态；活动期间 reset / retry / resume 必须被拒绝。"""
        ctrl = TaskController()
        gate = threading.Event()

        def job(*, controller):
            controller.checkpoint(1, 2, "步骤1")
            gate.wait(2)
            controller.checkpoint(2, 2, "步骤2")
            return "ok"

        ctrl.start(job, topic="快照任务")
        snap = ctrl.snapshot()
        snap["state"] = "completed"
        self.assertEqual(ctrl.status.state, TaskState.RUNNING)
        self.assertEqual(snap["state"], "completed")
        self.assertFalse(ctrl.retry())
        self.assertFalse(ctrl.resume())
        ctrl.reset()
        self.assertEqual(ctrl.status.state, TaskState.RUNNING)
        gate.set()
        self.assertEqual(_wait(ctrl).state, TaskState.COMPLETED)


class StubController:
    """把 WebUI 面板钉在某个状态，并记录按钮是否真的调用了控制器。"""

    def __init__(self, state: TaskState, result=None):
        self._status = TaskStatus(
            state=state, topic="状态流转回归", job_id="fake_job",
            step=2, total_steps=5, message="正在合成", progress=0.4,
            started_at=time.time(), error="ValueError: 模拟失败",
            failed_step=2, result=result,
        )
        self.calls: list[str] = []

    @property
    def status(self):
        return replace(self._status)

    def is_active(self):
        return self._status.state in ACTIVE_STATES

    def stop(self):
        self.calls.append("stop")

    def cancel(self):
        self.calls.append("cancel")

    def resume(self):
        self.calls.append("resume")

    def retry(self):
        self.calls.append("retry")

    def reset(self):
        self.calls.append("reset")


def _make_tiny_mp4(path: Path) -> None:
    subprocess.run(
        [ffmpeg_exe(), "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:r=10:d=0.3",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        capture_output=True, timeout=60, check=True,
    )


def _fake_result(video: Path) -> Result:
    return Result(
        job_id="fake_job", topic="状态流转回归", title="状态流转回归",
        video=str(video), srt=str(video.with_suffix(".srt")),
        script=str(video.with_suffix(".json")), duration=0.3, shots=1,
        elapsed=0.4, engine={}, bilingual=False,
    )


class TaskPanelRenderTests(unittest.TestCase):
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

    def _run_with(self, state: TaskState, result=None):
        stub = StubController(state, result)
        self.at.session_state["task_ctrl"] = stub
        # 上个用例完成后会跳到作品库；每次都先回到创作页再测面板状态
        self.at.session_state["pending_nav"] = "✨ 创作"
        if "lib_jumped_job" in self.at.session_state:
            del self.at.session_state["lib_jumped_job"]
        self.at.run()
        self.assertEqual([e.message for e in self.at.exception], [], f"{state} 面板渲染报错")
        return stub

    def test_running_panel_has_progress_and_controls(self):
        stub = self._run_with(TaskState.RUNNING)
        self.assertTrue(self.at.progress)
        labels = [b.label for b in self.at.button]
        self.assertIn("⏸ 先停一停", labels)
        self.assertIn("⏹ 取消任务", labels)
        stop = self.at.button(key="video_stop")
        stop.click()
        self.at.run()
        self.assertIn("stop", stub.calls)

    def test_stopped_panel_resume_button_works(self):
        stub = self._run_with(TaskState.STOPPED)
        self.assertTrue(any("任务已暂停" in w.value for w in self.at.warning))
        self.at.button(key="video_resume").click()
        self.at.run()
        self.assertIn("resume", stub.calls)

    def test_cancelled_panel_resume_button_works(self):
        stub = self._run_with(TaskState.CANCELLED)
        self.assertTrue(any("任务已取消" in w.value for w in self.at.warning))
        self.at.button(key="video_resume").click()
        self.at.run()
        self.assertIn("resume", stub.calls)

    def test_failed_panel_retry_and_discard_work(self):
        stub = self._run_with(TaskState.FAILED)
        self.assertTrue(any("这一步出了点问题" in e.value for e in self.at.error))
        self.at.button(key="video_retry").click()
        self.at.run()
        self.assertIn("retry", stub.calls)

    def test_completed_redirects_to_library_without_video(self):
        self._run_with(TaskState.COMPLETED, _fake_result(self.video))
        self.assertEqual(self.at.session_state["current_nav"], "🎞️ 作品库")
        labels = [b.label for b in self.at.button]
        self.assertNotIn("⬇️ 打开成品文件夹", labels)
        self.assertNotIn("➕ 再做一条", labels)
        self.assertFalse(any("视频时长" in m.label for m in self.at.metric))

    def test_can_switch_back_to_create_after_redirect(self):
        """完成后跳到作品库，用户切回创作页不能被完成态再次弹走。"""
        self._run_with(TaskState.COMPLETED, _fake_result(self.video))
        self.at.session_state["pending_nav"] = "✨ 创作"
        self.at.run()
        self.assertEqual(self.at.session_state["current_nav"], "✨ 创作")
        self.assertEqual([e.message for e in self.at.exception], [])
        self.assertTrue(self.at.text_input, "创作表单应可继续使用")

    def test_create_navigation_stays_after_real_empty_controller_job_id(self):
        """真实任务的控制器 job_id 为空，切回创作页后不能被完成态再次弹走。"""
        result = _fake_result(self.video)
        self._run_with(TaskState.COMPLETED, result)
        # 模拟真实 TaskController：WebUI start() 未传 job_id，因此完成快照中为空。
        self.at.session_state["task_ctrl"]._status.job_id = ""
        self.at.session_state["pending_nav"] = "✨ 创作"
        self.at.run()
        self.assertEqual(self.at.session_state["current_nav"], "✨ 创作")
        self.assertTrue(self.at.text_input, "切回创作页后表单应可编辑")
        # 即使用户在导航栏再次点击创作，也必须停留在创作页。
        self.at.pills(key="main_nav").set_value("✨ 创作").run()
        self.assertEqual(self.at.session_state["current_nav"], "✨ 创作")
        self.assertEqual([e.message for e in self.at.exception], [])
        self.assertTrue(self.at.button(key="video_generate").disabled)

    def test_idle_after_discard_returns_to_wizard(self):
        stub = self._run_with(TaskState.FAILED)
        self.at.button(key="video_discard_failed").click()
        self.at.run()
        self.assertIn("reset", stub.calls)
        self.assertEqual([e.message for e in self.at.exception], [])


if __name__ == "__main__":
    unittest.main()
