"""作品库布局回归：按实际版本数并排显示视频、仅话题行折叠、信息条在视频下方。

对应需求：展开话题后直接看视频；视频不再二次展开/收起；
缺的语言不占位、不挤压；语言/音色/容量与删除按钮放在视频下方。
"""
from __future__ import annotations

import inspect
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from offline_client.config import ffmpeg_exe
from offline_client.utils import stable_id

import webui

# from_function 会把源码复制到临时模块执行，丢掉模块级依赖；用包装脚本保留真实模块上下文。
LIB_SCRIPT = (
    "import sys\n"
    f"sys.path.insert(0, {str(ROOT)!r})\n"
    "import webui\n"
    "webui.page_library()\n"
)

FILES = (
    "作品甲.mp4", "作品甲_en.mp4", "作品甲_ja.mp4",
    "作品乙.mp4", "作品乙_en.mp4", "作品乙_en_female.mp4", "作品乙_yue.mp4",
)


def _tiny_mp4(path: Path) -> None:
    subprocess.run(
        [ffmpeg_exe(), "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=25:d=1",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        capture_output=True, timeout=90, check=True,
    )
    if path.stat().st_size <= 10_000:
        path.write_bytes(path.read_bytes() + b"\0" * 20_000)


class LibraryCardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="mvideo_lib_")
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "output"
        self.out.mkdir(parents=True)
        for name in FILES:
            _tiny_mp4(self.out / name)
        path_patch = patch.object(webui.cfg, "path_for", return_value=self.out)
        path_patch.start()
        self.addCleanup(path_patch.stop)

        from streamlit.testing.v1 import AppTest
        # 其他测试可能用 MagicMock 替换过 streamlit 后重载 webui，这里强制指回真实模块
        sys.modules["webui"] = webui
        self.at = AppTest.from_string(LIB_SCRIPT, default_timeout=30)
        self.at.run()

    def _labels(self):
        return [b.label for b in self.at.button]

    def _html(self):
        """只看页面渲染出的 HTML，排除注入的 CSS 文本，避免锚点计数被样式干扰。"""
        return " ".join(
            getattr(m, "value", "") for m in self.at.markdown
            if "<style" not in getattr(m, "value", "")
        )

    def _no_error(self):
        self.assertEqual([e.message for e in self.at.exception], [], "作品库渲染报错")

    def test_only_real_versions_render_directly(self):
        self._no_error()
        labels = self._labels()
        self.assertEqual(sum(1 for x in labels if x.startswith("▾")), 2, "两部作品默认展开")
        self.assertEqual(labels.count("🗑 删除"), 7, "甲 3 个 + 乙 4 个版本，各有删除按钮")
        self.assertEqual(labels.count("🗑"), 2, "每部作品一个删除整部按钮")
        self.assertNotIn("▶ 展开", labels, "视频不应再二次展开")
        self.assertNotIn("▴ 收起", labels, "视频不应再二次收起")
        self.assertNotIn("暂不可用", labels, "缺的语言不应显示占位卡")

        html = self._html()
        self.assertEqual(html.count("lib-player-mark"), 7, "7 个版本应直接渲染 7 个视频")
        self.assertEqual(html.count('class="lib-meta"'), 7)
        self.assertNotIn("lib-thumb", html, "不再渲染缩略占位卡")

    def test_columns_follow_real_version_count(self):
        src = inspect.getsource(webui.page_library)
        self.assertIn("row = st.columns(len(row_items))", src, "列数由实际版本数决定")
        self.assertIn("range(0, len(items), LIB_COLUMNS)", src, "超出一行才换行")
        self.assertEqual(webui.LIB_COLUMNS, 5, "一行最多 5 个视频")
        self.assertEqual(
            [code for code, _ in webui.LIB_LANGS],
            ["zh", "en", "ja", "ko", "yue"],
            "语言规划保持不变，只是缺的不再占位",
        )

        css = webui.APP_CSS
        self.assertNotIn("height: 152px", css, "不再有固定高度的缩略卡")
        self.assertNotIn("max-width: 288px", css, "视频不再限宽成缩略尺寸")
        self.assertIn("width: 100% !important", css, "视频应撑满所在列")
        self.assertIn(".lib-meta", css, "视频下方信息条样式")
        self.assertIn(
            ":has(.lib-head-mark):not(:has(.lib-player-mark))", css,
            "折叠行应单独收紧边距，不影响展开状态",
        )
        self.assertIn("padding: 6px 0 !important", css)
        self.assertIn(
            '> [data-testid="stColumn"]\n  > [data-testid="stVerticalBlock"]', css,
            "必须精确压掉标题两列自身的留白，否则两列高度不一致",
        )
        self.assertIn(":has(.lib-head-mark)", css)
        self.assertIn(":has(.lib-player-mark)", css)
        self.assertIn("flex-direction: row !important", css, "手机端仍保持一行")
        self.assertIn("overflow-x: auto !important", css, "手机上多张卡片可横向滑动")

    def test_meta_and_delete_share_one_row_below_video(self):
        src = inspect.getsource(webui._lib_card)
        self.assertLess(src.index("st.video"), src.index("lib-meta"), "信息条应在视频之后渲染")
        self.assertIn("st.columns([3, 1])", src, "文字与删除按钮应分列同一行")
        self.assertLess(src.index("lib-meta"), src.index("with del_col"))
        self.assertLess(src.index("with del_col"), src.index("st.button"))
        self.assertNotIn("lib_play", src, "视频卡片不应保留二次展开状态")
        css = webui.APP_CSS
        self.assertIn(":has(.lib-meta) > div:first-child { flex: 3 1 0", css, "手机端也应保持同行")
        html = self._html()
        self.assertIn("中文版", html)
        self.assertIn("英文版", html)
        self.assertIn("female", html, "音色名应显示在视频下方")

    def test_css_scope_anchors_present_in_dom(self):
        """样式用 :has() 精确定位，锚点 class 必须真的渲染出来。"""
        html = self._html()
        for anchor in ("lib-head-mark", "lib-player-mark", "lib-meta"):
            self.assertIn(anchor, html, f"缺少 CSS 作用域锚点 {anchor}")

    def test_row_toggle_collapse_and_expand(self):
        sid = stable_id("作品甲")
        self.at.button(key=f"lib_toggle_{sid}").click()
        self.at.run()
        self._no_error()
        labels = self._labels()
        self.assertFalse(self.at.session_state["lib_open"]["作品甲"])
        self.assertEqual(labels.count("🗑 删除"), 4, "收起甲后只剩乙的版本")
        self.assertTrue(any(x.startswith("▸") for x in labels), "标题应切换成收起态")

        self.at.button(key=f"lib_toggle_{sid}").click()
        self.at.run()
        self._no_error()
        self.assertTrue(self.at.session_state["lib_open"]["作品甲"])
        self.assertEqual(self._labels().count("🗑 删除"), 7)

    def test_multiple_voices_render_as_separate_cards(self):
        """同一语言的不同音色必须并列成独立卡片，且总数可超过一行。"""
        sid = stable_id("作品乙")
        for voice in ("", "female"):
            slot = webui._slot_key("en", voice)
            try:
                self.at.button(key=f"del_{slot}_{sid}")
            except KeyError:
                self.fail(f"缺少音色卡片：{slot}")
        self.assertIn("female", self._html(), "卡片上应显示音色名")
        self.assertEqual(self._html().count("lib-player-mark"), 7)

    def test_language_and_voice_parsing(self):
        self.assertEqual(webui._split_lang("主题"), ("主题", "zh", ""))
        self.assertEqual(webui._split_lang("主题_en"), ("主题", "en", ""))
        self.assertEqual(webui._split_lang("主题_ja"), ("主题", "ja", ""))
        self.assertEqual(webui._split_lang("主题_ko"), ("主题", "ko", ""))
        self.assertEqual(webui._split_lang("主题_yue"), ("主题", "yue", ""))
        self.assertEqual(webui._split_lang("主题_fr"), ("主题", "fr", ""), "预留新语言")
        self.assertEqual(webui._split_lang("主题_en_female"), ("主题", "en", "female"))
        self.assertEqual(webui._split_lang("主题_zh_中文男"), ("主题", "zh", "中文男"))
        self.assertEqual(webui._split_lang("中文标题_测试"), ("中文标题_测试", "zh", ""))
        # 现场已有产物必须继续正确配对
        self.assertEqual(
            webui._split_lang("原来AI小猫也会过日子-看完直接治愈了_en"),
            ("原来AI小猫也会过日子-看完直接治愈了", "en", ""),
        )

    def test_empty_state(self):
        empty = self.out.parent / "empty"
        empty.mkdir()
        from streamlit.testing.v1 import AppTest
        with patch.object(webui.cfg, "path_for", return_value=empty):
            sys.modules["webui"] = webui
            at = AppTest.from_string(LIB_SCRIPT, default_timeout=30)
            at.run()
        self.assertEqual([e.message for e in at.exception], [])
        self.assertIn("✨ 去创作第一条", [b.label for b in at.button])


if __name__ == "__main__":
    unittest.main()
