"""豆包桌面端 GUI 自动化（零 API 费用）。

从 PetAI 的 doubao_desktop_service / doubao_script_service 移植，去掉数据库与成本闸门：
产物直接落到 storage/assets，坐标全部来自 config.toml。

依赖：pyautogui + pyperclip（可选，未装时只在真正调用 GUI 时报错）。
"""
from __future__ import annotations

import ctypes
import json
import shutil
import time
from contextlib import contextmanager
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from .config import Config
from .utils import slug

BASE_W, BASE_H = 1920, 1080
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


class DoubaoUnavailable(RuntimeError):
    """豆包客户端或 GUI 依赖不可用。"""


class DoubaoError(RuntimeError):
    """生成/下载流程失败。"""


BUSINESS_KEYS = {
    "script", "storyboard", "title", "content", "voiceover", "text",
    "topics", "plans", "data_source", "asset_keywords", "hashtags", "description",
}


def extract_json(text: str) -> dict[str, Any]:
    """从整页剪贴板文本中挑最像业务结果的 JSON 对象。"""
    if not text or not text.strip():
        raise ValueError("豆包回复为空")
    decoder = json.JSONDecoder()
    candidates: list[dict[str, Any]] = []
    idx = 0
    while True:
        start = text.find("{", idx)
        if start < 0:
            break
        try:
            obj, end = decoder.raw_decode(text[start:])
            if isinstance(obj, dict):
                candidates.append(obj)
                idx = start + end
                continue
        except ValueError:
            pass
        idx = start + 1
    if not candidates:
        raise ValueError("回复中未找到有效 JSON 对象")

    def score(obj: dict[str, Any]) -> tuple[int, int, int]:
        return (
            len(set(obj) & BUSINESS_KEYS),
            len(obj),
            len(json.dumps(obj, ensure_ascii=False)),
        )

    return max(candidates, key=score)


def looks_like_result(data: dict[str, Any]) -> bool:
    if str(data.get("script") or data.get("content") or data.get("voiceover") or "").strip():
        return True
    return isinstance(data.get("storyboard"), list) and bool(data["storyboard"])


class DoubaoDesktop:
    def __init__(self, config: Config, *, mock: bool = False) -> None:
        self.cfg = config
        self.mock = mock
        self.coords = config.doubao_coords
        self.download_root = config.download_root
        self.image_wait = float(config.get("doubao", "image_wait_seconds", 45) or 45)
        self.script_wait = float(config.get("doubao", "script_wait_seconds", 30) or 30)
        self.poll = float(config.get("doubao", "poll_seconds", 5) or 5)
        self._pg: Any = None
        self._pc: Any = None

    # ---------- 依赖与窗口 ----------
    def _deps(self) -> tuple[Any, Any]:
        if self._pg is None:
            try:
                import pyautogui
                import pyperclip
            except ImportError as exc:
                raise DoubaoUnavailable(
                    "缺少 GUI 依赖，请在项目 .venv 执行："
                    "python -m pip install pyautogui pyperclip"
                ) from exc
            pyautogui.FAILSAFE = True
            pyautogui.PAUSE = 0.08
            self._pg, self._pc = pyautogui, pyperclip
        return self._pg, self._pc

    @staticmethod
    def find_executable(config: Config) -> Path | None:
        custom = str(config.get("doubao", "executable", "") or "").strip()
        candidates = [Path(custom)] if custom else []
        candidates += [
            Path(r"D:\Tools\Doubao\app\Doubao.exe"),
            Path.home() / "AppData/Local/Doubao/Application/Doubao.exe",
        ]
        for p in candidates:
            if p.is_file():
                return p
        found = shutil.which("Doubao") or shutil.which("doubao")
        return Path(found) if found else None

    @staticmethod
    def find_windows() -> list[int]:
        user32 = ctypes.windll.user32
        cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        handles: list[int] = []

        def collect(hwnd: int, _: Any) -> bool:
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if "豆包" in buf.value or "Doubao" in buf.value:
                    rect = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(rect))
                    if rect.right - rect.left > 300:
                        handles.append(hwnd)
            return True

        user32.EnumWindows(cb_type(collect), 0)
        return handles

    @staticmethod
    def window_title(hwnd: int) -> str:
        try:
            u = ctypes.windll.user32
            buf = ctypes.create_unicode_buffer(u.GetWindowTextLengthW(hwnd) + 1)
            u.GetWindowTextW(hwnd, buf, len(buf))
            return buf.value
        except Exception:
            return ""

    @staticmethod
    def _foreground() -> int:
        try:
            return int(ctypes.windll.user32.GetForegroundWindow())
        except Exception:
            return 0

    def require_ready(self) -> None:
        self._deps()
        if not self.find_windows():
            raise DoubaoUnavailable(
                "未检测到豆包窗口。请先启动并登录豆包桌面版，再重试。"
            )

    def activate(self) -> None:
        """激活豆包窗口（多重回退，绕过 Windows 前台锁定）。"""
        handles = self.find_windows()
        if not handles:
            raise DoubaoUnavailable("豆包窗口不存在，请先启动客户端。")
        hwnd = handles[0]
        u = ctypes.windll.user32
        k = ctypes.windll.kernel32
        try:
            u.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
            flags = 0x0001 | 0x0002 | 0x0040
            u.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-1), 0, 0, 0, 0, flags)
            u.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-2), 0, 0, 0, 0, flags)
        except Exception:
            pass
        for _ in range(3):
            try:
                fg = u.GetForegroundWindow()
                if fg == hwnd:
                    break
                fg_thread = u.GetWindowThreadProcessId(fg, None)
                target = u.GetWindowThreadProcessId(hwnd, None)
                current = k.GetCurrentThreadId()
                u.AttachThreadInput(current, fg_thread, True)
                u.AttachThreadInput(current, target, True)
                try:
                    u.ShowWindow(hwnd, 3)
                    u.BringWindowToTop(hwnd)
                    u.keybd_event(0x12, 0, 0, 0)
                    u.keybd_event(0x12, 0, 2, 0)
                    u.SetForegroundWindow(hwnd)
                finally:
                    u.AttachThreadInput(current, fg_thread, False)
                    u.AttachThreadInput(current, target, False)
                time.sleep(0.4)
                if u.GetForegroundWindow() == hwnd:
                    break
                try:
                    u.SwitchToThisWindow(hwnd, True)
                    time.sleep(0.3)
                except Exception:
                    pass
            except Exception:
                time.sleep(0.3)
        # 前台句柄为 0 时是非交互会话，后续真实鼠标点击仍会激活，不误报。
        if u.GetForegroundWindow() not in (0, hwnd):
            raise DoubaoUnavailable("豆包窗口无法获得焦点，请手动点开后重试。")
        self._pg.press("esc")
        time.sleep(0.3)

    @contextmanager
    def session(self, message: str = "已完成"):
        """一次 GUI 操作：结束后响提示音，并把焦点还给原来的窗口。"""
        previous = self._foreground()
        try:
            yield
        finally:
            try:
                if previous and previous != self._foreground():
                    u = ctypes.windll.user32
                    u.ShowWindow(previous, 5)
                    u.BringWindowToTop(previous)
                    u.SetForegroundWindow(previous)
            except Exception:
                pass
            try:
                import winsound

                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except Exception:
                pass
            logger.info(f"豆包操作结束：{message}")

    # ---------- 坐标与输入 ----------
    def _point(self, name: str) -> tuple[int, int]:
        try:
            w, h = self._pg.size()
        except Exception:
            w, h = BASE_W, BASE_H
        x, y = self.coords.get(name, (0, 0))
        return int(round(x * w / BASE_W)), int(round(y * h / BASE_H))

    def _point_from_base(self, x: int, y: int) -> tuple[int, int]:
        try:
            w, h = self._pg.size()
        except Exception:
            w, h = BASE_W, BASE_H
        return int(round(x * w / BASE_W)), int(round(y * h / BASE_H))

    def _click(self, name: str) -> None:
        self._pg.click(*self._point(name))
        time.sleep(0.35)

    def _new_chat(self) -> None:
        self._pg.click(*self._point_from_base(272, 52))
        time.sleep(1.5)
        handles = self.find_windows()
        if handles:
            title = self.window_title(handles[0])
            if " - " in title:
                # 首击可能被加载状态吃掉，再点一次
                self._pg.click(*self._point_from_base(272, 52))
                time.sleep(1.5)
                if " - " in self.window_title(handles[0]):
                    raise DoubaoError(
                        "新建对话失败，旧内容会污染取回结果。请手动新建对话后重试，"
                        "或更新 config.toml 的 [doubao.coords].new_chat。"
                    )

    def _input(self, text: str) -> None:
        self._click("input")
        self._pg.hotkey("ctrl", "a")
        time.sleep(0.2)
        self._pg.press("backspace")
        time.sleep(0.2)
        self._pc.copy(text.strip())
        time.sleep(0.4)
        self._pg.hotkey("ctrl", "v")
        time.sleep(0.7)

    def _grab_reply(self, sentinel: str) -> dict[str, Any] | None:
        """先点复制图标，失败则点正文 Ctrl+A/Ctrl+C。"""
        for mode in ("copy", "select"):
            try:
                self._pc.copy(sentinel)
                if mode == "copy":
                    self._pg.click(*self._point_from_base(
                        *self.coords.get("script_copy", [631, 848])
                    ))
                    time.sleep(0.6)
                else:
                    self._pg.click(*self._point_from_base(
                        *self.coords.get("script_reply", [980, 500])
                    ))
                    time.sleep(0.3)
                    self._pg.hotkey("ctrl", "a")
                    time.sleep(0.2)
                    self._pg.hotkey("ctrl", "c")
                    time.sleep(0.4)
                raw = self._pc.paste()
                if raw.strip() and raw.strip() != sentinel:
                    data = extract_json(raw)
                    if looks_like_result(data):
                        return data
            except Exception:
                continue
        return None

    # ---------- 主接口：脚本 ----------
    def generate_script(self, prompt: str) -> dict[str, Any]:
        """向豆包发送 prompt 并取回脚本 JSON。失败抛错，不回退任何在线 API。"""
        if self.mock:
            raise DoubaoUnavailable("mock 模式下不调用豆包 GUI")
        self.require_ready()
        with self.session("脚本已取回"):
            self.activate()
            last_error: Exception | None = None
            for attempt in range(1, 3):
                try:
                    self._new_chat()
                    self._input(prompt)
                    self._pg.press("enter")
                    deadline = time.time() + self.script_wait
                    while time.time() < deadline:
                        time.sleep(self.poll)
                        data = self._grab_reply(f"__sentinel_{attempt}_{int(time.time())}__")
                        if data:
                            return data
                    last_error = DoubaoError(f"第 {attempt} 次未在 {self.script_wait:.0f}s 内取到脚本")
                except Exception as exc:
                    last_error = exc
                    logger.warning(f"豆包取脚本失败（第 {attempt} 次）：{exc}")
            raise DoubaoError(f"取脚本失败：{last_error}")

    # ---------- 主接口：素材 ----------
    def generate_image(self, prompt: str, category: str = "general") -> dict[str, Any]:
        """生成一张图片并复制到 storage/assets，返回素材记录。"""
        if self.mock:
            raise DoubaoUnavailable("mock 模式下不调用豆包 GUI")
        self.require_ready()
        with self.session("图片素材已生成"):
            self.activate()
            self._new_chat()
            self._input(f"请生成一张图片：{prompt}")
            before = {str(p) for p in self.download_root.iterdir() if p.is_file()}
            self._pg.press("enter")
            time.sleep(self.image_wait)
            downloaded = self._wait_download(before, IMAGE_EXTS, 40)
            if not downloaded:
                raise DoubaoError(
                    f"未在 {self.download_root} 检测到新图片。"
                    "请确认生成已完成、下载坐标正确（[doubao.coords].download）。"
                )
            return self._import(downloaded, category)

    def _wait_download(self, before: set[str], exts: set[str], timeout: int) -> Path | None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            found = [
                p for p in self.download_root.iterdir()
                if p.is_file() and p.suffix.lower() in exts and str(p) not in before
            ]
            if found:
                return max(found, key=lambda p: p.stat().st_mtime)
            time.sleep(1)
        return None

    def _import(self, src: Path, category: str) -> dict[str, Any]:
        """复制到素材库，同名不覆盖。"""
        dest_dir = self.cfg.path_for("assets", category)
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        name = f"{slug(src.stem, 16)}-{stamp}{src.suffix.lower()}"
        dest = dest_dir / name
        n = 1
        while dest.exists():
            dest = dest_dir / f"{slug(src.stem, 16)}-{stamp}-{n}{src.suffix.lower()}"
            n += 1
        shutil.copy2(src, dest)
        logger.info(f"素材入库：{dest.name}（{dest.stat().st_size // 1024} KB）")
        return {
            "path": str(dest),
            "filename": dest.name,
            "category": category,
            "source": "doubao-desktop-free",
            "original_path": str(src),
            "created_at": datetime.now().isoformat(timespec="seconds"),
        }

    def generate_for_shots(
        self, shots: list[dict[str, Any]], progress: Callable[[int, int, str], None] | None = None
    ) -> list[dict[str, Any]]:
        """按分镜批量生成图片。整批只激活一次豆包窗口。"""
        if self.mock:
            raise DoubaoUnavailable("mock 模式下不调用豆包 GUI")
        self.require_ready()
        results: list[dict[str, Any]] = []
        with self.session(f"{len(shots)} 张素材已生成"):
            self.activate()
            for i, shot in enumerate(shots, 1):
                desc = str(shot.get("description") or shot.get("caption") or "").strip()
                camera = str(shot.get("shot") or "中景").strip()
                keyword = str(shot.get("asset_keyword") or "").strip()
                prompt = (
                    f"竖屏 9:16 写实摄影，主题：{desc}，{camera}构图，"
                    f"画面关键词：{keyword}；自然光、高清细节、无文字、无水印logo"
                )
                if progress:
                    progress(i, len(shots), f"生成第 {i}/{len(shots)} 张：{desc[:20]}")
                try:
                    before = {str(p) for p in self.download_root.iterdir() if p.is_file()}
                    self._new_chat()
                    self._input(f"请生成一张图片：{prompt}")
                    self._pg.press("enter")
                    time.sleep(self.image_wait)
                    downloaded = self._wait_download(before, IMAGE_EXTS, 40)
                    if not downloaded:
                        raise DoubaoError(f"第 {i} 个分镜未检测到下载图片")
                    asset = self._import(downloaded, "storyboard")
                    asset["scene"] = shot.get("scene", i)
                    results.append(asset)
                except Exception as exc:
                    logger.warning(f"第 {i} 个分镜素材生成失败：{exc}")
                    progress and progress(i, len(shots), f"第 {i} 张失败：{exc}")
        return results
