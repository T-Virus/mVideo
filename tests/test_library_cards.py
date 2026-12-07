"""作品库布局回归：封面缩略图紧凑宫格、点播放才出播放器、仅话题行折叠。

对应需求：不同输出尺寸（竖/方/横）都要适配展示；排版紧凑不占屏；
缺的语言不占位、不挤压；语言/尺寸/音色/容量与播放、删除按钮在封面下方。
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

        def fake_path_for(*parts):
            # 只重定向 storage 根：output 仍返回成片目录，cache 等子路径正常拼接，
            # 否则 make_poster 的封面路径会被打成一个目录
            if parts and parts[0] == "output":
                return self.out
            return Path(tmp.name) / Path(*parts)

        path_patch = patch.object(webui.cfg, "path_for", side_effect=fake_path_for)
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
        self.assertEqual(labels.count("▶ 播放"), 7, "每个版本一张封面卡，默认不自动放视频")
        self.assertEqual(labels.count("🗑"), 2, "每部作品一个删除整部按钮")
        self.assertNotIn("暂不可用", labels, "缺的语言不应显示占位卡")

        html = self._html()
        self.assertEqual(html.count("lib-mark"), 7, "7 个版本应渲染 7 张封面卡")
        self.assertEqual(html.count("lib-player-mark"), 0, "未点播放不应有播放器")
        self.assertEqual(html.count('class="lib-meta"'), 7)

    def test_columns_follow_real_version_count(self):
        src = inspect.getsource(webui.page_library)
        self.assertIn("row = st.columns(len(row_items))", src, "列数由实际版本数决定")
        self.assertIn("range(0, len(items), n_cols)", src, "按方向定列数后换行")
        self.assertIn('"landscape"', src, "横屏版本单独用更少的列")
        self.assertEqual(
            [code for code, _ in webui.LIB_LANGS],
            ["zh", "en", "ja", "ko", "yue"],
            "语言规划保持不变，只是缺的不再占位",
        )

        css = webui.APP_CSS
        self.assertIn("width: 100% !important", css, "封面应撑满所在列")
        self.assertIn(".lib-meta", css, "封面下方信息条样式")
        self.assertIn("max-height: 58vh", css, "播放器高度封顶，不占满整屏")
        self.assertIn(
            ":not(:has(.lib-player-mark))", css,
            "折叠行应单独收紧边距，不影响展开状态",
        )
        self.assertIn("padding: 6px 0 !important", css)
        self.assertIn(
            '> [data-testid="stColumn"]\n  > [data-testid="stVerticalBlock"]', css,
            "必须精确压掉标题两列自身的留白，否则两列高度不一致",
        )
        self.assertIn(":has(.lib-head-mark)", css)
        self.assertIn(":has(.lib-mark)", css, "手机端封面行横向滑动")
        self.assertIn("flex-direction: row !important", css, "手机端仍保持一行")
        self.assertIn("overflow-x: auto !important", css, "手机上多张卡片可横向滑动")

    def test_play_toggle_shows_single_player(self):
        """点某张卡的播放才出播放器；同时只播一个。"""
        sid = stable_id("作品甲")
        slot_zh = webui._slot_key("zh", "")
        self.at.button(key=f"play_{sid}_{slot_zh}").click()
        self.at.run()
        self._no_error()
        self.assertEqual(self.at.session_state["lib_play"], f"{sid}_{slot_zh}")
        self.assertEqual(self._html().count("lib-player-mark"), 1, "只渲染一个播放器")
        self.assertIn("⏸ 收起", self._labels())

        slot_en = webui._slot_key("en", "")
        self.at.button(key=f"play_{sid}_{slot_en}").click()
        self.at.run()
        self._no_error()
        self.assertEqual(self.at.session_state["lib_play"], f"{sid}_{slot_en}")
        self.assertEqual(self._html().count("lib-player-mark"), 1, "切换后仍只播一个")

    def test_meta_and_actions_below_poster(self):
        src = inspect.getsource(webui._lib_card)
        self.assertLess(src.index("lib-mark"), src.index("lib-meta"), "信息 chips 应在封面之后渲染")
        self.assertIn("st.columns([1, 1])", src, "播放、删除是同一行的两个紧凑小按钮")
        self.assertIn("make_poster", src, "未播放时应渲染封面缩略图而非播放器")
        css = webui.APP_CSS
        self.assertIn(":has(.lib-actions-mark)", css, "手机端播放/删除也应保持同行")
        self.assertIn("object-fit: cover", css, "封面统一比例裁切，宫格整齐")
        html = self._html()
        self.assertIn("中文版", html)
        self.assertIn("英文版", html)
        self.assertIn("female", html, "音色名应显示在封面下方")
        self.assertIn("16:9", html, "尺寸徽标应显示成片方向")

    def test_css_scope_anchors_present_in_dom(self):
        """样式用 :has() 精确定位，锚点 class 必须真的渲染出来。"""
        html = self._html()
        for anchor in ("lib-head-mark", "lib-mark", "lib-meta"):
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
        self.assertEqual(self._html().count("lib-mark"), 7)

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
        with patch.object(webui.cfg, "path_for", side_effect=lambda *parts: empty):
            sys.modules["webui"] = webui
            at = AppTest.from_string(LIB_SCRIPT, default_timeout=30)
            at.run()
        self.assertEqual([e.message for e in at.exception], [])
        self.assertIn("✨ 去创作第一条", [b.label for b in at.button])


if __name__ == "__main__":
    unittest.main()
