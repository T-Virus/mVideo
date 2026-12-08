"""作品库回归：虚拟列表、按真实尺寸回显尺寸按钮、弹窗按尺寸适配、版本切换。

对应需求：
1. 作品库是「一行一部作品」的紧凑列表（名称/时长/大小/日期 + 尺寸按钮 + 删除）；
2. 列表走虚拟滚动，数据分批下发，作品再多也不把 DOM 撑爆；
3. 每行只回显该作品真实存在的尺寸按钮（9:16 / 16:9 / 3:4 / 4:3 / 1:1）；
4. 点尺寸按钮弹窗预览，播放器按尺寸适配，上方可切换版本（中文版/英文版/…）。
"""
from __future__ import annotations

import json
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

COMPONENT = ROOT / "components" / "library_list" / "index.html"

LIB_SCRIPT = (
    "import sys\n"
    f"sys.path.insert(0, {str(ROOT)!r})\n"
    "import webui\n"
    "webui.page_library()\n"
)

# 文件名 -> 真实分辨率（尺寸由画面真实宽高决定，不看文件名）
FILES = {
    "作品甲.mp4": "180x320",          # 9:16
    "作品甲_16x9.mp4": "320x180",     # 16:9（同一作品的另一份尺寸）
    "作品甲_en.mp4": "320x180",       # 英文版 16:9
    "作品乙.mp4": "320x320",          # 1:1
    "作品乙_3x4.mp4": "240x320",      # 3:4
}


def _tiny_mp4(path: Path, size: str = "320x240", seconds: int = 1) -> None:
    subprocess.run(
        [ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
         f"testsrc2=s={size}:r=25:d={seconds}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        capture_output=True, timeout=90, check=True,
    )
    if path.stat().st_size <= 10_000:
        path.write_bytes(path.read_bytes() + b"\0" * 20_000)


class LibraryListTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="mvideo_lib_")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "output"
        self.out.mkdir(parents=True)
        for name, size in FILES.items():
            _tiny_mp4(self.out / name, size)

        def fake_path_for(*parts):
            # 只重定向 output：cache 等子路径仍按真实根拼接
            if parts and parts[0] == "output":
                return self.out
            return self.tmp / Path(*parts)

        path_patch = patch.object(webui.cfg, "path_for", side_effect=fake_path_for)
        path_patch.start()
        self.addCleanup(path_patch.stop)

        from streamlit.testing.v1 import AppTest
        sys.modules["webui"] = webui
        self.at = AppTest.from_string(LIB_SCRIPT, default_timeout=60)
        self.at.run()

    # ---------------------------------------------------------------- 基础
    def _no_error(self):
        self.assertEqual([e.message for e in self.at.exception], [], "作品库渲染报错")

    def _index(self) -> dict[str, dict]:
        return self.at.session_state["lib_index"] or {}

    def _row(self, title: str) -> dict:
        return self._index()[stable_id(title)]

    # ---------------------------------------------------------------- 尺寸解析
    def test_fast_meta_reads_all_sizes_without_ffmpeg(self):
        """MP4 头解析必须准确：作品库一次要判几十个文件，不能每个都调 ffmpeg。"""
        cases = {"1080x1920": "9:16", "1920x1080": "16:9", "1080x1440": "3:4",
                 "1440x1080": "4:3", "1080x1080": "1:1"}
        for size, expect in cases.items():
            p = self.tmp / f"meta_{size}.mp4"
            _tiny_mp4(p, size, seconds=2)
            w, h, dur = webui._fast_video_meta(p)
            self.assertEqual((w, h), tuple(int(x) for x in size.split("x")), size)
            self.assertAlmostEqual(dur, 2.0, places=2, msg="时长应读自 mvhd")
            self.assertEqual(webui._video_ratio(p)[0], expect, size)

    def test_real_size_wins_over_file_name(self):
        """文件名带 _16x9 也只按画面真实宽高归类。"""
        p = self.tmp / "名字写错_9x16.mp4"
        _tiny_mp4(p, "320x180")
        self.assertEqual(webui._video_ratio(p)[0], "16:9")

    # ---------------------------------------------------------------- 行数据
    def test_rows_group_versions_and_real_ratios(self):
        self._no_error()
        rows = self._index()
        self.assertEqual(len(rows), 2, "两部作品各一行，尺寸后缀不能拆成多行")

        jia = self._row("作品甲")
        self.assertEqual(jia["ratios"], ["9:16", "16:9"], "只回显真实存在的尺寸，按固定顺序")
        self.assertEqual([v["label"] for v in jia["versions"]], ["中文版", "英文版"])
        self.assertEqual(set(jia["versions"][0]["files"]), {"9:16", "16:9"})
        self.assertEqual(set(jia["versions"][1]["files"]), {"16:9"})
        self.assertRegex(jia["duration"], r"^\d+:\d{2}$")
        self.assertTrue(jia["size"].endswith("MB"))
        self.assertRegex(jia["date"], r"^\d{2}-\d{2} \d{2}:\d{2}$")

        yi = self._row("作品乙")
        self.assertEqual(yi["ratios"], ["3:4", "1:1"], "竖屏尺寸排在方屏前面")

    def test_public_rows_are_lightweight(self):
        """发给组件的只有列表要显示的字段，播放路径/文件明细留在 Python 侧。"""
        rows = list(self._index().values())
        public = webui._public_rows(rows)
        self.assertEqual(set(public[0]), {"id", "title", "duration", "size", "date", "ratios"})
        self.assertNotIn("versions", public[0])
        self.assertNotIn("paths", public[0])
        self.assertLess(len(json.dumps(public, ensure_ascii=False)), 600, "单行数据必须足够轻")

    def test_pick_file_falls_back_to_same_direction(self):
        jia = self._row("作品甲")
        en = jia["versions"][1]
        info, exact = webui._pick_version_file(en, "16:9")
        self.assertTrue(exact)
        self.assertEqual(info["w"], 320)
        # 英文版没有 9:16：优先退到同方向的横屏，而不是随便挑
        info, exact = webui._pick_version_file(en, "9:16")
        self.assertFalse(exact)
        self.assertEqual(info["ratio"], "16:9")

    def test_language_and_size_suffix_parsing(self):
        self.assertEqual(webui._split_lang("主题"), ("主题", "zh", ""))
        self.assertEqual(webui._split_lang("主题_en"), ("主题", "en", ""))
        self.assertEqual(webui._split_lang("主题_en_female"), ("主题", "en", "female"))
        self.assertEqual(webui._split_lang("主题_9x16"), ("主题", "zh", ""), "尺寸后缀不算标题")
        self.assertEqual(webui._split_lang("主题_16x9_en"), ("主题", "en", ""), "语言码在最后")
        self.assertEqual(webui._split_lang("主题_3x4_en_female"), ("主题", "en", "female"))
        self.assertEqual(webui._split_lang("中文标题_测试"), ("中文标题_测试", "zh", ""))
        self.assertEqual(
            webui._split_lang("原来AI小猫也会过日子-看完直接治愈了_en"),
            ("原来AI小猫也会过日子-看完直接治愈了", "en", ""),
        )

    # ---------------------------------------------------------------- 虚拟列表
    def test_component_is_virtualized_and_offline(self):
        self.assertTrue(COMPONENT.is_file(), "缺少虚拟列表组件")
        html = COMPONENT.read_text(encoding="utf-8")
        # 组件协议（streamlit 1.x 自定义组件）
        self.assertIn("streamlit:componentReady", html)
        self.assertIn("streamlit:setComponentValue", html)
        self.assertIn("streamlit:setFrameHeight", html)
        self.assertIn("streamlit:render", html)
        # 窗口化渲染：只挂可视区 + 缓冲，靠 translateY 定位
        self.assertIn("BUFFER", html)
        self.assertIn("translateY", html)
        self.assertIn("requestAnimationFrame", html)
        # 分批加载：滚到底部回传 more
        self.assertIn("moreSent", html)
        self.assertIn('kind: "more"', html)
        # 离线运行，不能依赖 CDN
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)
        self.assertNotIn("<script src", html)

    def test_component_row_matches_style_contract(self):
        html = COMPONENT.read_text(encoding="utf-8")
        for text in ("作品名称", "视频时长", "视频大小", "日期", "删除"):
            self.assertIn(text, html, f"列表行缺少「{text}」")
        self.assertIn("lib-ratio", html)
        self.assertEqual(webui.LIB_ROW_H, 52, "行高与组件默认 ROW_H 保持一致")
        self.assertEqual(webui.LIB_RATIOS, ("9:16", "16:9", "3:4", "4:3", "1:1"))

    def test_paging_limit_only_builds_first_batch(self):
        """作品数超过一批时，只构建这一批的明细（每个文件都要读尺寸，不能一次全扫）。"""
        self.assertGreaterEqual(webui.LIB_PAGE, 20)
        src = inspect.getsource(webui.page_library)
        self.assertIn('st.session_state.get("lib_limit")', src)
        self.assertIn("ordered[:limit]", src, "只构建当前批次的行")
        self.assertIn("min(limit, len(ordered))", src, "批次上限不超过实际作品数")
        self.assertLessEqual(len(self._index()), webui.LIB_PAGE)

    def test_more_event_loads_next_batch(self):
        script = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "import webui\n"
            "webui._handle_library_event("
            "{'kind': 'more', 'nonce': 'm1', 'epoch': 'e1'}, 60, 500)\n"
            "webui._handle_library_event("
            "{'kind': 'more', 'nonce': 'm1', 'epoch': 'e1'}, 60, 500)\n"
            "webui.page_library()\n"
        )
        from streamlit.testing.v1 import AppTest
        sys.modules["webui"] = webui
        at = AppTest.from_string(script, default_timeout=60)
        at.run()
        self.assertEqual([e.message for e in at.exception], [])
        self.assertEqual(at.session_state["lib_limit"], 120, "同一事件不能重复加批次")

    def test_open_event_sets_dialog_state(self):
        jia = self._row("作品甲")
        script = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "import webui\n"
            "webui.st.session_state['lib_index'] = {'%s': {'id': '%s', 'ratios': ['9:16']}}\n"
            "webui._handle_library_event("
            "{'kind': 'open', 'id': '%s', 'ratio': '9:16', 'nonce': 'o1'}, 60, 1)\n"
        ) % (jia["id"], jia["id"], jia["id"])
        from streamlit.testing.v1 import AppTest
        sys.modules["webui"] = webui
        at = AppTest.from_string(script, default_timeout=60)
        at.run()
        self.assertEqual([e.message for e in at.exception], [])
        self.assertEqual(at.session_state["lib_dialog"], {"id": jia["id"], "ratio": "9:16"})

    def _open_dialog(self, row: dict, ratio: str):
        from streamlit.testing.v1 import AppTest
        sys.modules["webui"] = webui
        at = AppTest.from_string(LIB_SCRIPT, default_timeout=60)
        at.session_state["lib_dialog"] = {"id": row["id"], "ratio": ratio}
        at.run()
        self.assertEqual([e.message for e in at.exception], [], "弹窗渲染报错")
        return at

    def test_dialog_adapts_to_ratio(self):
        """弹窗按尺寸适配：播放器比例、最大宽度、弹窗宽度都随尺寸变。"""
        src = inspect.getsource(webui._preview_dialog)
        self.assertIn("_RATIO_VALUE", src)
        # 播放器按固有比例等比缩放（auto + max 约束），弹窗宽度跟着占位走
        self.assertIn("width:auto", src, "播放器要等比缩放而非定宽拉伸")
        self.assertIn("max-height", src, "播放器要受视口高度封顶")
        self.assertIn("panel_w", src, "弹窗宽度要按播放器实际占位反推")
        self.assertIn("lib-preview-shell", src, "尺寸标记用于定位弹窗")
        self.assertIn("st.video", src, "弹窗里直接出播放器")
        # 竖屏的面板宽度系数明显小于横屏：弹窗跟着尺寸走
        self.assertLess(webui._RATIO_VALUE["9:16"], webui._RATIO_VALUE["16:9"], "竖屏弹窗应收窄")

    def test_versions_switch_in_dialog(self):
        src = inspect.getsource(webui._preview_dialog)
        self.assertIn("st.pills", src, "弹窗顶部用标签切换版本")
        self.assertIn('"版本"', src)
        self.assertIn("label_visibility", src)
        jia = self._row("作品甲")
        self.assertEqual([v["label"] for v in jia["versions"]], ["中文版", "英文版"])

    def test_empty_state(self):
        empty = self.tmp / "empty"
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
