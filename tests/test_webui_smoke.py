"""界面冒烟测试：页面能加载；无稿点生成给就地提示，不拉起后台任务。

运行：.venv-cosy/Scripts/python.exe -m pytest tests/test_webui_smoke.py
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from offline_client import config as config_mod
from offline_client.task import ACTIVE_STATES

ROOT = Path(__file__).resolve().parent.parent


class WebuiSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.storage_patch = patch.object(config_mod, "STORAGE", self.root / "storage")
        self.storage_patch.start()
        source = ROOT / "config.toml"
        (self.root / "config.toml").write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        self.at = AppTest.from_file(str(ROOT / "webui.py"), default_timeout=60)
        self.at.run()

    def tearDown(self) -> None:
        self.storage_patch.stop()
        self.tmp.cleanup()

    def test_page_loads_without_exception(self) -> None:
        self.assertFalse([e.value for e in self.at.exception])

    def test_generate_without_script_hints_in_place(self) -> None:
        """新主题没写稿：点生成应就地提示，不启动任务（不白等语音引擎）。"""
        at = self.at
        at.text_input[0].input("完全没写过稿的新主题").run()
        btns = [b for b in at.button if "一键生成" in (b.label or "")]
        self.assertTrue(btns, "找不到生成按钮")
        btns[0].click().run()
        self.assertTrue(
            any("还没有稿子" in str(w.value) for w in at.warning),
            "应显示无稿前置提示",
        )
        ctrl = at.session_state.get("task_ctrl")
        self.assertTrue(
            ctrl is None or ctrl.status.state not in ACTIVE_STATES,
            "不应启动后台任务",
        )
        self.assertFalse([e.value for e in at.exception])


if __name__ == "__main__":
    unittest.main()
