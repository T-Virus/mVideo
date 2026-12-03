"""豆包客户端按钮的视觉定位。

校准时保存按钮图标的小模板；运行时先悬停锚点让 hover 按钮浮现，
再用归一化互相关（numpy FFT 加速）从截图里找到按钮的精确中心。

不依赖 OpenCV / 深度学习模型，也不下载任何权重文件。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from numpy.fft import irfft2, rfft2
from PIL import Image, ImageGrab

TEMPLATE_SIZE = 40


@dataclass
class ButtonMatch:
    x: int
    y: int
    score: float


def _integral(a: np.ndarray) -> np.ndarray:
    out = np.zeros((a.shape[0] + 1, a.shape[1] + 1), dtype=np.float64)
    out[1:, 1:] = a.cumsum(0).cumsum(1)
    return out


def normalized_cross_correlation(
    image: np.ndarray, template: np.ndarray
) -> tuple[int, int, float] | None:
    """返回模板左上角在 image 中的最佳位置 (x, y, score)。

    使用 FFT 计算互相关、积分图计算局部方差，整屏 1920x1080 约零点几秒。
    """
    h_img, w_img = image.shape
    h_tpl, w_tpl = template.shape
    if h_tpl > h_img or w_tpl > w_img or h_tpl == 0 or w_tpl == 0:
        return None

    shape = (h_img + h_tpl - 1, w_img + w_tpl - 1)
    cross = irfft2(
        rfft2(image, s=shape) * rfft2(template[::-1, ::-1], s=shape),
        s=shape,
    )[h_tpl - 1:h_img, w_tpl - 1:w_img]

    integ = _integral(image)
    sq_integ = _integral(image * image)
    win_sum = (
        integ[h_tpl:, w_tpl:]
        - integ[:-h_tpl, w_tpl:]
        - integ[h_tpl:, :-w_tpl]
        + integ[:-h_tpl, :-w_tpl]
    )
    win_sq = (
        sq_integ[h_tpl:, w_tpl:]
        - sq_integ[:-h_tpl, w_tpl:]
        - sq_integ[h_tpl:, :-w_tpl]
        + sq_integ[:-h_tpl, :-w_tpl]
    )

    n = h_tpl * w_tpl
    tpl_sum = float(template.sum())
    tpl_var = float(np.square(template).sum()) - tpl_sum * tpl_sum / n
    if tpl_var <= 1e-6:
        return None

    numerator = cross - win_sum * (tpl_sum / n)
    denominator = np.sqrt(
        np.maximum(win_sq - win_sum * win_sum / n, 0.0) * tpl_var
    )
    with np.errstate(divide="ignore", invalid="ignore"):
        scores = np.where(denominator > 1e-6, numerator / denominator, -2.0)
    y, x = divmod(int(np.argmax(scores)), scores.shape[1])
    return x, y, float(scores[y, x])


class ButtonFinder:
    """在屏幕截图里定位已校准的按钮模板。"""

    def __init__(
        self,
        template_dir: Path,
        *,
        radius: int = 220,
        threshold: float = 0.86,
    ) -> None:
        self.template_dir = Path(template_dir)
        self.radius = max(40, int(radius))
        self.threshold = float(threshold)

    def template_path(self, name: str) -> Path:
        return self.template_dir / f"{name}.png"

    def has_template(self, name: str) -> bool:
        return self.template_path(name).is_file()

    def save_template(
        self,
        name: str,
        center: tuple[int, int],
        *,
        screenshot: Image.Image | None = None,
        size: int = TEMPLATE_SIZE,
    ) -> Path:
        """以鼠标位置为中心裁一小块屏幕，作为该按钮的模板。"""
        self.template_dir.mkdir(parents=True, exist_ok=True)
        shot = screenshot if screenshot is not None else ImageGrab.grab()
        x, y = center
        half = size // 2
        crop = shot.crop((x - half, y - half, x + half, y + half)).convert("L")
        path = self.template_path(name)
        crop.save(path)
        return path

    def locate(
        self,
        name: str,
        hint: tuple[int, int],
        *,
        screenshot: Image.Image | None = None,
        radius: int | None = None,
        threshold: float | None = None,
        log: Any = None,
    ) -> ButtonMatch | None:
        """先搜 hint 附近，失败再搜整屏；返回按钮中心的屏幕坐标。"""
        path = self.template_path(name)
        if not path.is_file():
            return None
        try:
            template = np.asarray(Image.open(path).convert("L"), dtype=np.float64)
            shot = screenshot if screenshot is not None else ImageGrab.grab()
            gray = np.asarray(shot.convert("L"), dtype=np.float64)
        except Exception as exc:
            if log:
                log(f"读取模板或截图失败（{name}）：{exc}")
            return None

        tpl_h, tpl_w = template.shape
        radius = self.radius if radius is None else int(radius)
        threshold = self.threshold if threshold is None else float(threshold)
        hint_x, hint_y = hint
        x0, y0 = max(0, hint_x - radius), max(0, hint_y - radius)
        x1 = min(gray.shape[1], hint_x + radius)
        y1 = min(gray.shape[0], hint_y + radius)

        candidates: list[tuple[int, int, float, int, int]] = []
        if x1 - x0 >= tpl_w and y1 - y0 >= tpl_h:
            local = normalized_cross_correlation(gray[y0:y1, x0:x1], template)
            if local:
                candidates.append((*local, x0, y0))
        # 局部命中足够好就不必再做整屏 FFT，省下约半秒；否则整屏兜底应对大幅漂移
        if not candidates or candidates[0][2] < threshold:
            full = normalized_cross_correlation(gray, template)
            if full:
                candidates.append((*full, 0, 0))
        if not candidates:
            return None

        best = max(candidates, key=lambda item: item[2])
        if best[2] < threshold:
            if log:
                log(
                    f"未找到 {name} 按钮：最佳匹配度 {best[2]:.3f} < {threshold:.3f}"
                )
            return None
        found_x = best[0] + best[3] + tpl_w // 2
        found_y = best[1] + best[4] + tpl_h // 2
        if log:
            log(f"视觉定位 {name} 按钮：({found_x}, {found_y}) score={best[2]:.3f}")
        return ButtonMatch(found_x, found_y, best[2])
