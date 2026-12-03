"""热门选题取回复与焦点恢复的回归测试。

运行：.venv-cosy/Scripts/python.exe -m unittest discover -s tests -p "test_*.py" -v
"""
from __future__ import annotations

import ctypes
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from offline_client import config as config_mod, doubao as doubao_mod
from offline_client.config import Config
from offline_client.doubao import DoubaoDesktop
from offline_client.hot_topics import looks_like_topics

PROMPT = "请联网检索短视频热门选题，只输出严格 JSON"
TOPICS = {
    "data_source": "模型趋势判断，非平台实时榜单",
    "topics": [{
        "title": "猫咪为什么总爱钻纸箱",
        "why_hot": "最近大家都在拍猫咪钻纸箱的趣味反应",
        "hook": "一只猫把纸箱挤成了正方形",
        "keywords": ["cat", "box", "funny"],
    }],
}
# 整页复制时，clipboard 里会同时带着输入框 prompt 和真正的回复
FULL_PAGE = PROMPT + "\n" + json.dumps(TOPICS, ensure_ascii=False)


class FakeClipboard:
    def __init__(self, *paste_results: str) -> None:
        self._results = list(paste_results)
        self.writes: list[str] = []

    def copy(self, text: str) -> None:
        self.writes.append(text)

    def paste(self) -> str:
        if self._results:
            return self._results.pop(0)
        return self.writes[-1] if self.writes else ""


class FakePg:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def moveTo(self, x: int, y: int, duration: float = 0) -> None:
        self.calls.append(("moveTo", x, y, duration))

    def click(self, x: int | None = None, y: int | None = None) -> None:
        self.calls.append(("click", x, y))

    def hotkey(self, *keys: str) -> None:
        self.calls.append(("hotkey", keys))

    def size(self) -> tuple[int, int]:
        return 1920, 1080


class DoubaoReplyFocusTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        source = Path(__file__).resolve().parent.parent / "config.toml"
        cfg_path = Path(self.tmp.name) / "config.toml"
        cfg_path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        self.storage_patch = patch.object(config_mod, "STORAGE", Path(self.tmp.name) / "storage")
        self.storage_patch.start()
        self.cfg = Config(cfg_path)
        self.doubao = DoubaoDesktop(self.cfg)
        self.sleep_patch = patch.object(doubao_mod.time, "sleep", lambda *_: None)
        self.sleep_patch.start()

    def tearDown(self) -> None:
        self.sleep_patch.stop()
        self.storage_patch.stop()
        self.tmp.cleanup()

    def test_copy_button_is_hovered_before_click(self) -> None:
        """复制按钮 hover 才浮现：必须先移过去停留，再原地点击。"""
        pg, pc = FakePg(), FakeClipboard(json.dumps(TOPICS, ensure_ascii=False))
        with patch.object(self.doubao, "_deps", return_value=(pg, pc)):
            data = self.doubao._grab_reply(
                "__sentinel__", validator=looks_like_topics, prompt_hint=PROMPT,
            )
        self.assertTrue(data and data["topics"])
        self.assertEqual(pg.calls[0][0], "moveTo")
        self.assertEqual(pg.calls[-1], ("click", None, None))
        self.assertEqual(pc.writes[0], "__sentinel__")

    def test_full_page_with_prompt_still_yields_reply(self) -> None:
        """整页 Ctrl+A/Ctrl+C 会带上 prompt，不能再整段丢弃真回复。"""
        pg, pc = FakePg(), FakeClipboard(FULL_PAGE)
        with patch.object(self.doubao, "_deps", return_value=(pg, pc)):
            data = self.doubao._grab_reply(
                "__sentinel__", validator=looks_like_topics, prompt_hint=PROMPT,
            )
        self.assertTrue(data and data["topics"])
        self.assertEqual(data["topics"][0]["title"], TOPICS["topics"][0]["title"])

    def test_falls_back_to_selection_when_clipboard_unchanged(self) -> None:
        """复制按钮没点中（剪贴板保持 sentinel）时回退 Ctrl+A/Ctrl+C。"""
        pg = FakePg()
        pc = FakeClipboard("__sentinel__", json.dumps(TOPICS, ensure_ascii=False))
        with patch.object(self.doubao, "_deps", return_value=(pg, pc)):
            data = self.doubao._grab_reply("__sentinel__", validator=looks_like_topics)
        self.assertTrue(data and data["topics"])
        self.assertIn(("hotkey", ("ctrl", "a")), pg.calls)
        self.assertIn(("hotkey", ("ctrl", "c")), pg.calls)

    def test_session_restores_browser_focus(self) -> None:
        """操作结束后必须切回浏览器，且走 AttachThreadInput 回退链。"""
        browser, doubao_hwnd = 1001, 2002
        state = {"fg": browser}
        u, k = MagicMock(), MagicMock()
        u.IsWindow.return_value = True
        u.GetForegroundWindow.side_effect = lambda: state["fg"]
        u.SetForegroundWindow.side_effect = lambda hwnd: state.__setitem__("fg", hwnd)
        u.GetWindowThreadProcessId.side_effect = (
            lambda hwnd, _: 22 if hwnd == browser else 11
        )
        k.GetCurrentThreadId.return_value = 33
        with (
            patch.object(ctypes.windll, "user32", u),
            patch.object(ctypes.windll, "kernel32", k),
            patch.dict(sys.modules, {"winsound": MagicMock()}),
        ):
            with self.doubao.session("热门选题处理结束"):
                state["fg"] = doubao_hwnd
        self.assertEqual(state["fg"], browser)
        u.SetForegroundWindow.assert_called_with(browser)
        u.AttachThreadInput.assert_any_call(33, 11, True)
        u.AttachThreadInput.assert_any_call(33, 22, True)

    def test_session_falls_back_to_switch_to_this_window(self) -> None:
        """前台锁定拒绝 SetForegroundWindow 时，用 SwitchToThisWindow 兜底。"""
        browser, doubao_hwnd = 1001, 2002
        state = {"fg": browser}
        u, k = MagicMock(), MagicMock()
        u.IsWindow.return_value = True
        u.GetForegroundWindow.side_effect = lambda: state["fg"]
        u.SwitchToThisWindow.side_effect = lambda hwnd, _: state.__setitem__("fg", hwnd)
        u.GetWindowThreadProcessId.return_value = 22
        k.GetCurrentThreadId.return_value = 33
        with (
            patch.object(ctypes.windll, "user32", u),
            patch.object(ctypes.windll, "kernel32", k),
            patch.dict(sys.modules, {"winsound": MagicMock()}),
        ):
            with self.doubao.session("热门选题处理结束"):
                state["fg"] = doubao_hwnd
        self.assertEqual(state["fg"], browser)
        u.SwitchToThisWindow.assert_called_once_with(browser, True)

    def test_failed_session_is_not_logged_as_success(self) -> None:
        """取回复失败时不能再记录成「已取回」，且要提示手动切回浏览器。"""
        u, k = MagicMock(), MagicMock()
        fg_values = iter([1001, 2002, 2002, 2002, 2002, 2002])
        u.IsWindow.return_value = True
        u.GetForegroundWindow.side_effect = lambda: next(fg_values, 2002)
        u.GetWindowThreadProcessId.return_value = 22
        k.GetCurrentThreadId.return_value = 33
        with (
            patch.object(ctypes.windll, "user32", u),
            patch.object(ctypes.windll, "kernel32", k),
            patch.dict(sys.modules, {"winsound": MagicMock()}),
            patch.object(doubao_mod.logger, "info") as info,
            patch.object(doubao_mod.logger, "warning") as warning,
            self.assertRaises(RuntimeError),
        ):
            with self.doubao.session("热门选题处理结束"):
                raise RuntimeError("boom")
        info.assert_any_call("豆包操作结束（失败）：热门选题处理结束")
        self.assertTrue(any("未能自动切回" in str(c) for c in warning.call_args_list))

    def test_activate_uses_shared_foreground_helper(self) -> None:
        """激活豆包与切回浏览器共用同一套前台锁定绕过逻辑。"""
        u = MagicMock()
        u.GetForegroundWindow.return_value = 123
        self.doubao._pg = MagicMock()
        with (
            patch.object(self.doubao, "find_windows", return_value=[123]),
            patch.object(self.doubao, "_center_of", return_value=None),
            patch.object(self.doubao, "_set_foreground", return_value=True) as setter,
            patch.object(ctypes.windll, "user32", u),
        ):
            self.doubao.activate()
        setter.assert_called_with(123)


if __name__ == "__main__":
    unittest.main()
