"""任务状态控制：开始 / 停止 / 取消 / 重试 / 继续。

设计要点：
- 生成任务在后台线程运行，界面只轮询状态，不再阻塞。
- stop() 为优雅停止：当前步骤结束后停；cancel() 为尽快中止：下一个检查点立即停。
- 检查点由流水线主动调用，GUI 自动化无法被强制打断，但步骤/分镜边界一定可响应。
- 缓存复用已有产物，因此「继续」和「重试」都是重新入队，已完成的步骤会秒过。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any, Callable

from loguru import logger


class TaskState(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    STOPPING = "stopping"
    CANCELLING = "cancelling"
    STOPPED = "stopped"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    FAILED = "failed"


ACTIVE_STATES = (TaskState.RUNNING, TaskState.STOPPING, TaskState.CANCELLING)


class TaskStopped(Exception):
    """用户请求优雅停止，当前步骤完成后抛出。"""


class TaskCancelled(Exception):
    """用户请求取消，在下一个检查点立即抛出。"""


@dataclass
class TaskStatus:
    state: TaskState = TaskState.IDLE
    topic: str = ""
    job_id: str = ""
    step: int = 0
    total_steps: int = 0
    message: str = ""
    progress: float = 0.0
    started_at: float = 0.0
    updated_at: float = 0.0
    finished_at: float = 0.0
    error: str = ""
    failed_step: int = 0
    result: Any = None


class TaskController:
    """可观测、可中断的任务控制器。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cancel_evt = threading.Event()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._status = TaskStatus()
        self._job: Callable[..., Any] | None = None
        self._args: tuple = ()
        self._kwargs: dict[str, Any] = {}
        self._fn_counter = 0

    # ------------------------------------------------ 只读状态
    @property
    def status(self) -> TaskStatus:
        with self._lock:
            return replace(self._status)

    def is_active(self) -> bool:
        with self._lock:
            return self._status.state in ACTIVE_STATES

    def snapshot(self) -> dict[str, Any]:
        s = self.status
        return {
            "state": s.state.value,
            "topic": s.topic,
            "job_id": s.job_id,
            "step": s.step,
            "total_steps": s.total_steps,
            "message": s.message,
            "progress": s.progress,
            "started_at": s.started_at,
            "updated_at": s.updated_at,
            "finished_at": s.finished_at,
            "error": s.error,
            "failed_step": s.failed_step,
        }

    # ------------------------------------------------ 控制动作
    def start(
        self, job: Callable[..., Any], *args: Any,
        topic: str = "", job_id: str = "", **kwargs: Any,
    ) -> bool:
        """启动后台任务；已有活动任务时拒绝。"""
        with self._lock:
            if self._status.state in ACTIVE_STATES:
                return False
            self._cancel_evt.clear()
            self._stop_evt.clear()
            now = time.time()
            self._status = TaskStatus(
                state=TaskState.RUNNING, topic=topic, job_id=job_id,
                started_at=now, updated_at=now,
            )
            self._job, self._args, self._kwargs = job, args, kwargs
            self._fn_counter += 1
            token = self._fn_counter
            self._thread = threading.Thread(
                target=self._run, args=(token,), daemon=True,
                name=f"mvideo-task-{token}",
            )
            self._thread.start()
            return True

    def begin(self, topic: str = "", job_id: str = "") -> None:
        """前台模式：标记任务已开始（不创建线程），供 Ctrl+C 等外部信号使用。"""
        with self._lock:
            if self._status.state in ACTIVE_STATES:
                return
            self._cancel_evt.clear()
            self._stop_evt.clear()
            now = time.time()
            self._status = TaskStatus(
                state=TaskState.RUNNING, topic=topic, job_id=job_id,
                started_at=now, updated_at=now,
            )

    def stop(self) -> bool:
        """优雅停止：等当前步骤结束。"""
        with self._lock:
            if self._status.state != TaskState.RUNNING:
                return False
            self._status.state = TaskState.STOPPING
            self._stop_evt.set()
            return True

    def cancel(self) -> bool:
        """尽快取消：下一个检查点立即中断。"""
        with self._lock:
            if self._status.state not in (TaskState.RUNNING, TaskState.STOPPING):
                return False
            self._status.state = TaskState.CANCELLING
            self._cancel_evt.set()
            return True

    def retry(self) -> bool:
        """失败后重试：从失败步骤重跑（已缓存步骤自动复用）。"""
        with self._lock:
            if self._status.state != TaskState.FAILED or not self._job:
                return False
            job, args, kwargs = self._job, self._args, self._kwargs
            topic, jid = self._status.topic, self._status.job_id
        return self.start(job, *args, topic=topic, job_id=jid, **kwargs)

    def rerun(self) -> bool:
        """非活动态用上一次的 job 与参数重跑（已缓存步骤自动复用）。

        用于「任务已完成但英文版没产出」这类部分成功场景：不需要回创作页
        重新填参数，也不清空缓存，只把没跑完的链路补上。
        """
        with self._lock:
            if self._status.state in ACTIVE_STATES or not self._job:
                return False
            job, args, kwargs = self._job, self._args, self._kwargs
            topic, jid = self._status.topic, self._status.job_id
        return self.start(job, *args, topic=topic, job_id=jid, **kwargs)

    def resume(self) -> bool:
        """停止/暂停后继续：复用缓存从断点继续。"""
        with self._lock:
            if self._status.state not in (TaskState.STOPPED, TaskState.CANCELLED) or not self._job:
                return False
            job, args, kwargs = self._job, self._args, self._kwargs
            topic, jid = self._status.topic, self._status.job_id
        return self.start(job, *args, topic=topic, job_id=jid, **kwargs)

    def reset(self) -> None:
        """清理到空闲状态（仅无活动任务时）。"""
        with self._lock:
            if self._status.state in ACTIVE_STATES:
                return
            self._status = TaskStatus()
            self._job = None
            self._args = ()
            self._kwargs = {}

    # ------------------------------------------------ 检查点
    def checkpoint(
        self, step: int, total: int, message: str, *, detail: bool = False,
    ) -> None:
        """流水线在步骤边界调用；命中停止/取消信号时抛异常。"""
        if self._cancel_evt.is_set():
            raise TaskCancelled("任务已取消")
        if self._stop_evt.is_set():
            raise TaskStopped("任务已停止")
        with self._lock:
            self._status.step = step
            self._status.total_steps = total
            self._status.message = message
            self._status.progress = min(1.0, max(0.0, step / max(total, 1)))
            self._status.updated_at = time.time()

    def note(self, message: str) -> None:
        """只更新描述、不推进步骤；用于分镜/句子级进度。

        优雅停止时当前步骤仍会跑完，因此这里只响应取消信号。
        """
        if self._cancel_evt.is_set():
            raise TaskCancelled("任务已取消")
        with self._lock:
            self._status.message = message
            self._status.updated_at = time.time()

    def probe(self) -> None:
        """只检查停止/取消信号，不改变步骤进度。"""
        if self._cancel_evt.is_set():
            raise TaskCancelled("任务已取消")
        if self._stop_evt.is_set():
            raise TaskStopped("任务已停止")

    # ------------------------------------------------ 内部执行
    def _run(self, token: int) -> None:
        try:
            result = self._job(*self._args, controller=self, **self._kwargs)
        except TaskCancelled as exc:
            with self._lock:
                if token == self._fn_counter:
                    self._status.state = TaskState.CANCELLED
                    self._status.error = str(exc)
                    self._status.finished_at = time.time()
            return
        except TaskStopped as exc:
            with self._lock:
                if token == self._fn_counter:
                    self._status.state = TaskState.STOPPED
                    self._status.error = str(exc)
                    self._status.finished_at = time.time()
            return
        except Exception as exc:
            # 失败必须留下堆栈，否则 P2 的日志文件只有一行错误、无法定位根因
            logger.opt(exception=(type(exc), exc, exc.__traceback__)).error(
                f"任务失败：topic={self._status.topic!r} job_id={self._status.job_id} "
                f"step={self._status.step}/{self._status.total_steps} -> {exc}"
            )
            with self._lock:
                if token == self._fn_counter:
                    self._status.state = TaskState.FAILED
                    self._status.error = f"{type(exc).__name__}: {exc}"
                    self._status.failed_step = self._status.step
                    self._status.finished_at = time.time()
            return
        with self._lock:
            if token == self._fn_counter:
                self._status.state = TaskState.COMPLETED
                self._status.result = result
                self._status.progress = 1.0
                self._status.message = "已完成"
                self._status.finished_at = time.time()
