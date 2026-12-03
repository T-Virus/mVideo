"""按钮视觉定位的回归测试。

运行：.venv-cosy/Scripts/python.exe -m unittest discover -s tests -p "test_*.py" -v
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from offline_client.button_finder import (
    ButtonFinder,
    normalized_cross_correlation,
)


def make_scene() -> Image.Image:
    rng = np.random.default_rng(11)
    arr = rng.integers(0, 255, (140, 200), dtype=np.uint8)
    # 带纹理的亮块（纯色方差为 0 会让 NCC 拒绝匹配），中心 (100, 80)
    arr[70:90, 90:110] = rng.integers(235, 255, (20, 20), dtype=np.uint8)
    return Image.fromarray(arr)


class ButtonFinderTests(unittest.TestCase):
    def test_ncc_finds_exact_template(self) -> None:
        gray = np.asarray(make_scene(), dtype=np.float64)
        template = gray[70:90, 90:110].copy()
        got = normalized_cross_correlation(gray, template)
        self.assertIsNotNone(got)
        self.assertEqual((got[0], got[1]), (90, 70))
        self.assertGreater(got[2], 0.99)

    def test_ncc_survives_small_noise(self) -> None:
        gray = np.asarray(make_scene(), dtype=np.float64)
        template = gray[70:90, 90:110].copy()
        noisy = gray.copy()
        noisy[70:90, 90:110] += np.random.default_rng(3).normal(0, 4, (20, 20))
        got = normalized_cross_correlation(noisy, template)
        self.assertIsNotNone(got)
        self.assertEqual((got[0], got[1]), (90, 70))

    def test_locate_without_template_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            finder = ButtonFinder(Path(td))
            self.assertIsNone(finder.locate("copy", (100, 80), screenshot=make_scene()))

    def test_save_then_locate_returns_button_center(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            finder = ButtonFinder(Path(td), radius=30, threshold=0.9)
            scene = make_scene()
            path = finder.save_template("download", (100, 80), screenshot=scene)
            self.assertTrue(path.is_file())
            match = finder.locate("download", (100, 80), screenshot=scene)
            self.assertIsNotNone(match)
            self.assertEqual((match.x, match.y), (100, 80))
            self.assertGreater(match.score, 0.9)

    def test_locate_falls_back_to_full_screen(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            finder = ButtonFinder(Path(td), radius=15, threshold=0.9)
            scene = make_scene()
            finder.save_template("copy", (100, 80), screenshot=scene)
            # 提示点在左上角，局部搜索必然落空，应能整屏兜底找到
            match = finder.locate("copy", (5, 5), screenshot=scene)
            self.assertIsNotNone(match)
            self.assertEqual((match.x, match.y), (100, 80))


if __name__ == "__main__":
    unittest.main()
