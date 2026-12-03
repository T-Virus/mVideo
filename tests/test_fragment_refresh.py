"""任务进度区片段刷新的回归防线。

背景：曾因在 @st.fragment 内调用 st.rerun(scope="fragment") 触发
StreamlitInvalidLayoutContextError；又误以为不带 scope 的 st.rerun()
是片段刷新（实际默认 scope="app"，会整页刷新导致闪烁）。
正确方案是 @st.fragment(run_every=...) 交给 Streamlit 定时重跑片段。
"""
from __future__ import annotations

import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
WEBUI = ROOT / "webui.py"


def _fragment_function() -> ast.FunctionDef:
    tree = ast.parse(WEBUI.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "_render_active_task":
            return node
    raise AssertionError("找不到 _render_active_task")


def _is_call(node: ast.AST, attr: str) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == attr
    )


class FragmentDecoratorTests(unittest.TestCase):
    def test_uses_run_every(self):
        """片段必须由 run_every 驱动定时刷新，而不是内部轮询。"""
        fn = _fragment_function()
        decs = [
            d for d in fn.decorator_list
            if _is_call(d, "fragment")
        ]
        self.assertEqual(len(decs), 1, "应该有且只有一个 @st.fragment")
        kws = {k.arg: k.value for k in decs[0].keywords}
        self.assertIn("run_every", kws, "缺少 run_every，进度不会自动更新")
        self.assertIsInstance(kws["run_every"], ast.Constant)
        self.assertGreater(float(kws["run_every"].value), 0)

    def test_no_fragment_scoped_rerun(self):
        """片段内禁止 st.rerun(scope="fragment")：整页运行期间会抛异常。"""
        fn = _fragment_function()
        for node in ast.walk(fn):
            if not _is_call(node, "rerun"):
                continue
            for kw in node.keywords:
                if kw.arg == "scope":
                    self.fail(
                        "片段内不得显式指定 scope；"
                        'scope="fragment" 会抛 StreamlitInvalidLayoutContextError，'
                        'scope="app" / 默认值会整页刷新导致闪烁'
                    )

    def test_no_sleep_polling(self):
        """片段内不应 sleep 阻塞脚本线程，定时交给 run_every。"""
        fn = _fragment_function()
        sleeps = [
            n for n in ast.walk(fn)
            if _is_call(n, "sleep")
        ]
        self.assertEqual(sleeps, [], "片段内不应有 time.sleep")

    def test_status_transition_rerun_exists(self):
        """状态流转时必须有一次整页 rerun，用于切到结果/暂停/失败面板。"""
        fn = _fragment_function()
        reruns = [n for n in ast.walk(fn) if _is_call(n, "rerun")]
        self.assertEqual(len(reruns), 1, "应恰好保留一次 st.rerun()")


class FragmentRenderTests(unittest.TestCase):
    def test_running_state_renders_without_exception(self):
        """活动态只显示进度与状态按钮，且不触发异常。"""
        from streamlit.testing.v1 import AppTest
        from offline_client.task import TaskState, TaskStatus
        import time

        at = AppTest.from_file(str(WEBUI), default_timeout=30)
        at.run()

        status = TaskStatus(
            state=TaskState.RUNNING, topic="片段刷新回归", step=2, total_steps=5,
            message="正在准备本地语音引擎", progress=0.4, started_at=time.time(),
        )

        class Stub:
            def __init__(self, s):
                self.status = s

            def is_active(self):
                return True

        at.session_state["task_ctrl"] = Stub(status)
        at.run()
        self.assertEqual([e.message for e in at.exception], [])
        self.assertTrue(at.progress, "应显示进度条")
        labels = [b.label for b in at.button]
        self.assertIn("⏸ 先停一停", labels)
        self.assertIn("⏹ 取消任务", labels)


if __name__ == "__main__":
    unittest.main()
