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
import uuid
from contextlib import contextmanager
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from loguru import logger

from .button_finder import ButtonFinder
from .config import Config
from .task import TaskCancelled, TaskStopped
from .utils import slug


def _enable_dpi_awareness() -> None:
    """统一 ctypes / pyautogui / PIL 的坐标系，避免高 DPI 下按钮整体偏移。"""
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


_enable_dpi_awareness()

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


def extract_json(
    text: str, validator: Callable[[dict[str, Any]], bool] | None = None
) -> dict[str, Any]:
    """从整页剪贴板文本中挑最像业务结果的 JSON 对象。

    validator 用于优先选出符合当前任务结构的对象（脚本 / 选题等），
    避免把 prompt 里的 JSON 模板误当成回复。
    """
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

    def score(obj: dict[str, Any]) -> tuple[int, int, int, int]:
        return (
            int(bool(validator and validator(obj))),
            len(set(obj) & BUSINESS_KEYS),
            len(obj),
            len(json.dumps(obj, ensure_ascii=False)),
        )

    if validator:
        valid = [obj for obj in candidates if validator(obj)]
        if valid:
            # 整页剪贴板里最靠后的合规对象才是本次回复。
            # 按"最大"挑会误选 prompt 里的 JSON 模板或历史对话内容。
            return valid[-1]
    return max(candidates, key=score)


TEMPLATE_MARKERS = (
    "完整口播文案", "具体画面内容", "视频标题", "标签1", "标签2",
    "特写/中景/全景", "2-4 个英文检索词", "该镜头对应的口播短句",
    "视觉化、可拍摄", "口语化、有节奏感", "严格输出 JSON",
    "storyboard 必须包含", "只输出 JSON", "不要 markdown",
    "约 {chars} 字", "约 180 字", "请生成一张图片",
)


def has_template_markers(text: str) -> bool:
    """判断文本是否只是提示词里的占位说明，而非真实创作内容。"""
    return any(marker in str(text) for marker in TEMPLATE_MARKERS)


def looks_like_result(data: dict[str, Any]) -> bool:
    """必须是针对主题的真实脚本，不能是 prompt 里的 JSON 模板。"""
    content = str(
        data.get("script") or data.get("content")
        or data.get("voiceover") or data.get("text") or ""
    ).strip()
    if not content or has_template_markers(content):
        return False
    storyboard = data.get("storyboard")
    if isinstance(storyboard, list) and storyboard:
        for item in storyboard:
            if not isinstance(item, dict):
                continue
            if any(
                has_template_markers(str(item.get(k) or ""))
                for k in ("shot", "description", "asset_keyword", "caption")
            ):
                return False
    return True


def script_lang_ratio(data: dict[str, Any], lang: str) -> float:
    """口播正文+分镜字幕里目标语言占比，用来拦截豆包把英文结果当中文脚本返回。"""
    parts = [str(data.get("script") or "")]
    parts += [str(s.get("caption") or "") for s in data.get("storyboard", []) if isinstance(s, dict)]
    text = " ".join(parts)
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    latin = sum(1 for c in text if c.isalpha() and ord(c) < 128)
    total = cjk + latin
    if not total:
        return 0.0
    return cjk / total if lang == "zh" else latin / total


def looks_like_zh_script(data: dict[str, Any]) -> bool:
    return looks_like_result(data) and script_lang_ratio(data, "zh") >= 0.7


def looks_like_en_script(data: dict[str, Any]) -> bool:
    return looks_like_result(data) and script_lang_ratio(data, "en") >= 0.7


class DoubaoDesktop:
    def __init__(self, config: Config, *, mock: bool = False) -> None:
        self.cfg = config
        self.mock = mock
        self.coords = config.doubao_coords
        self.download_root = config.download_root
        template_dir = str(config.get("doubao", "template_dir", "") or "").strip()
        self.finder = ButtonFinder(
            Path(template_dir).expanduser() if template_dir else config.path_for("cache", "templates"),
            radius=int(config.get("doubao", "vision_search_radius", 220) or 220),
            threshold=float(config.get("doubao", "vision_threshold", 0.86) or 0.86),
        )
        self.vision_enabled = bool(config.get("doubao", "vision_enabled", True))
        self.image_wait = float(config.get("doubao", "image_wait_seconds", 45) or 45)
        self.script_wait = float(config.get("doubao", "script_wait_seconds", 30) or 30)
        self.poll = float(config.get("doubao", "poll_seconds", 5) or 5)
        self.click_download = bool(config.get("doubao", "click_download", True))
        self.download_wait = float(config.get("doubao", "download_wait_seconds", 20) or 20)
        self._window_center: tuple[int, int] | None = None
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
    def process_path(hwnd: int) -> str:
        """取窗口所属进程的可执行文件路径，用于区分客户端和同名网页窗口。"""
        u, k = ctypes.windll.user32, ctypes.windll.kernel32
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        if not pid.value:
            return ""
        handle = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(4096)
            buf = ctypes.create_unicode_buffer(size.value)
            if k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
        except Exception:
            pass
        finally:
            k.CloseHandle(handle)
        return ""

    @classmethod
    def find_windows(cls, config: Config | None = None) -> list[int]:
        """找豆包客户端主窗口。

        只认标题里含豆包/Doubao 且进程确实是 Doubao.exe 的窗口；
        浏览器里开着豆包网页、标题带“豆包”的情况不会再被误选。
        """
        user32 = ctypes.windll.user32
        cb_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        handles: list[int] = []
        exe = cls.find_executable(config) if config is not None else None
        expected = Path(exe).resolve().as_posix().lower() if exe else ""

        def collect(hwnd: int, _: Any) -> bool:
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.lower()
                if "豆包" in title or "doubao" in title:
                    path = cls.process_path(hwnd)
                    low = Path(path).as_posix().lower() if path else ""
                    if expected:
                        # 安装路径可能和探测路径不同，按进程名匹配即可
                        if Path(low).name != Path(expected).name:
                            return True
                    elif low and Path(low).name in {
                        "chrome.exe", "msedge.exe", "firefox.exe",
                        "iexplore.exe", "brave.exe", "opera.exe",
                    }:
                        # 没配 exe 时至少排除浏览器里开着豆包网页的情况
                        return True
                    if not user32.IsWindowVisible(hwnd):
                        return True
                    rect = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(rect))
                    # 最小化时 GetWindowRect 返回的是图标化矩形（约 160x28），不能按宽度过滤
                    if user32.IsIconic(hwnd) or rect.right - rect.left > 300:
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

    @staticmethod
    def _set_foreground(hwnd: int) -> bool:
        """把窗口切到前台；后台线程调用也要绕过 Windows 前台锁定。

        单纯 SetForegroundWindow 在任务线程里基本会被系统拒绝，必须配合
        AttachThreadInput + Alt 轻击，并用 SwitchToThisWindow 兜底。
        """
        if not hwnd:
            return False
        u, k = ctypes.windll.user32, ctypes.windll.kernel32
        try:
            if not u.IsWindow(hwnd):
                return False
            if u.GetForegroundWindow() == hwnd:
                return True
            fg = u.GetForegroundWindow()
            fg_thread = u.GetWindowThreadProcessId(fg, None)
            target = u.GetWindowThreadProcessId(hwnd, None)
            current = k.GetCurrentThreadId()
            hooked: list[int] = []
            try:
                for tid in (fg_thread, target):
                    if tid and tid != current:
                        u.AttachThreadInput(current, tid, True)
                        hooked.append(tid)
                u.ShowWindow(hwnd, 5)  # SW_SHOW，窗口最小化时先恢复
                u.BringWindowToTop(hwnd)
                u.keybd_event(0x12, 0, 0, 0)  # Alt down
                u.keybd_event(0x12, 0, 2, 0)  # Alt up
                u.SetForegroundWindow(hwnd)
                time.sleep(0.2)
            finally:
                for tid in hooked:
                    try:
                        u.AttachThreadInput(current, tid, False)
                    except Exception:
                        pass
            if u.GetForegroundWindow() == hwnd:
                return True
            u.SwitchToThisWindow(hwnd, True)
            time.sleep(0.2)
            return u.GetForegroundWindow() == hwnd
        except Exception:
            return False

    def require_ready(self) -> None:
        self._deps()
        if not self.find_windows(self.cfg):
            raise DoubaoUnavailable(
                "未检测到豆包窗口。请先启动并登录豆包桌面版，再重试。"
            )

    def activate(self) -> None:
        """激活豆包窗口（多重回退，绕过 Windows 前台锁定）。"""
        handles = self.find_windows(self.cfg)
        if not handles:
            raise DoubaoUnavailable("豆包窗口不存在，请先启动客户端。")
        hwnd = handles[0]
        logger.info(
            f"豆包窗口：{self.window_title(hwnd) or '(无标题)'} "
            f"[{Path(self.process_path(hwnd)).name or '进程未知'}]"
        )
        u = ctypes.windll.user32
        self._window_center = self._center_of(hwnd)
        try:
            u.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
            flags = 0x0001 | 0x0002 | 0x0040
            u.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-1), 0, 0, 0, 0, flags)
            u.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-2), 0, 0, 0, 0, flags)
        except Exception:
            pass
        for _ in range(3):
            if self._set_foreground(hwnd):
                break
            time.sleep(0.3)
        # 前台句柄为 0 时是非交互会话，后续真实鼠标点击仍会激活，不误报。
        # 多窗口时只选中了另一个豆包窗口也算成功，避免误报错。
        if u.GetForegroundWindow() not in (0, *handles):
            raise DoubaoUnavailable("豆包窗口无法获得焦点，请手动点开后重试。")
        self._pg.press("esc")
        time.sleep(0.3)

    @contextmanager
    def session(self, message: str = "已完成"):
        """一次 GUI 操作：结束后响提示音，并把焦点还给原来的窗口（浏览器）。"""
        previous = self._foreground()
        finished = False
        restored = True
        try:
            yield
            finished = True
        finally:
            if previous and previous != self._foreground():
                restored = self._set_foreground(previous)
                if not restored:
                    logger.warning(
                        "未能自动切回原来的窗口（浏览器）。请手动点一下浏览器页面；"
                        "若豆包仍抢焦点，检查是否有置顶窗口。"
                    )
            try:
                import winsound

                winsound.MessageBeep(winsound.MB_ICONASTERISK)
            except Exception:
                pass
            logger.info(
                f"豆包操作结束（{'成功' if finished else '失败'}）：{message}"
                + ("；已切回原窗口" if previous and restored else "")
            )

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

    @staticmethod
    def _center_of(hwnd: int) -> tuple[int, int] | None:
        """按窗口真实位置算中心，不依赖用户校准。"""
        try:
            rect = wintypes.RECT()
            if ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
                return (int((rect.left + rect.right) / 2), int((rect.top + rect.bottom) / 2))
        except Exception:
            pass
        return None

    def _move(self, name: str) -> None:
        self._pg.moveTo(*self._point(name), duration=0.3)

    def _move_window_center(self) -> None:
        """先把鼠标移到窗口中心，让豆包真正接管鼠标，再处理图片。"""
        point = self._window_center
        if point:
            self._pg.moveTo(*point, duration=0.3)
            time.sleep(0.3)

    def _click(self, name: str) -> None:
        self._pg.click(*self._point(name))
        time.sleep(0.35)

    def _new_chat(self) -> None:
        self._click("new_chat")
        time.sleep(1.5)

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

    def _submit(self) -> None:
        """默认回车发送；某些输入法/豆包版本回车不发送时改配置点发送按钮。"""
        if bool(self.cfg.get("doubao", "use_send_button", False)):
            self._click("send")
        else:
            self._pg.press("enter")
            time.sleep(0.35)

    def _find_button(self, name: str, hint: tuple[int, int]) -> tuple[int, int] | None:
        """从当前屏幕截图里找按钮中心；没模板或未启用时返回 None。"""
        if not self.vision_enabled or not self.finder.has_template(name):
            return None
        try:
            from PIL import ImageGrab

            match = self.finder.locate(
                name, hint, screenshot=ImageGrab.grab(),
                log=lambda msg: logger.debug(msg),
            )
            if match:
                logger.info(
                    f"视觉定位 {name} 按钮：({match.x},{match.y}) score={match.score:.3f}"
                )
                return match.x, match.y
        except Exception as exc:
            logger.debug(f"视觉定位 {name} 按钮失败：{exc}")
        return None

    def _click_copy_button(self, pg: Any) -> None:
        """悬停回复让复制按钮浮现，视觉定位后原地点击。

        先悬停在稳定的回复正文锚点，再平移到按钮提示点以保留 hover 链；
        按钮浮现后再用模板校准精确中心，避免气泡换行导致坐标漂移。
        """
        anchor = self.coords.get("copy_hover") or self.coords.get("script_reply", [980, 500])
        ax, ay = self._point_from_base(*anchor)
        pg.moveTo(ax, ay, duration=0.25)
        time.sleep(0.4)

        hx, hy = self._point_from_base(*self.coords.get("script_copy", [631, 848]))
        pg.moveTo(hx, hy, duration=0.25)
        time.sleep(0.5)

        point = self._find_button("copy", (hx, hy)) or (hx, hy)
        if point != (hx, hy):
            pg.moveTo(*point, duration=0.25)
            time.sleep(0.35)
        pg.click()
        time.sleep(0.8)

    def _grab_reply(
        self, sentinel: str, validator: Callable[[dict[str, Any]], bool] | None = None,
        prompt_hint: str = "",
    ) -> dict[str, Any] | None:
        """取回豆包回复：先 hover 让复制按钮浮现再点，失败则点正文 Ctrl+A/Ctrl+C。

        豆包的复制按钮是 hover 才出现的；直接 click(x, y) 跳过去时按钮还没浮现，
        点击落在正文上，剪贴板会一直保持 sentinel——表现为「没有完成复制」。
        """
        pg, pc = self._deps()
        for mode in ("copy", "select"):
            try:
                pc.copy(sentinel)
                time.sleep(0.15)  # 等剪贴板写入生效，避免读到上一次的内容
                if mode == "copy":
                    self._click_copy_button(pg)
                else:
                    x, y = self._point_from_base(
                        *self.coords.get("script_reply", [980, 500])
                    )
                    pg.moveTo(x, y, duration=0.2)
                    pg.click()
                    time.sleep(0.3)
                    pg.hotkey("ctrl", "a")
                    time.sleep(0.2)
                    pg.hotkey("ctrl", "c")
                    time.sleep(0.5)
                raw = pc.paste()
                if not raw.strip() or raw.strip() == sentinel:
                    logger.debug(
                        f"复制模式 {mode}：剪贴板未变化"
                        "（复制按钮没点中，或回复还没生成完）"
                    )
                    continue
                if validator is None and prompt_hint and prompt_hint in raw:
                    # 无校验器时只能靠 prompt 片段排除整页回显；有校验器时交给
                    # extract_json 挑合规对象，避免整页里带着 prompt 就把真回复丢了。
                    logger.debug(f"复制模式 {mode}：复制到输入框 prompt，跳过")
                    continue
                data = extract_json(raw, validator=validator)
                if validator is None or validator(data):
                    return data
                logger.debug(
                    f"复制模式 {mode}：内容不合规"
                    + ("（复制到 prompt 或历史对话）" if prompt_hint and prompt_hint in raw else "")
                )
            except Exception as exc:
                logger.debug(f"复制模式 {mode} 失败：{exc}")
        return None

    # ---------- 主接口：脚本 / 任意结构化回复 ----------
    def ask_json(
        self,
        prompt: str,
        *,
        validator: Callable[[dict[str, Any]], bool] | None = None,
        wait_seconds: float | None = None,
        label: str = "回复",
        attempts: int = 2,
        controller: Any | None = None,
    ) -> dict[str, Any]:
        """向豆包发送 prompt，轮询取回符合 validator 的 JSON。失败抛错，不回退在线 API。"""
        if self.mock:
            raise DoubaoUnavailable("mock 模式下不调用豆包 GUI")
        self.require_ready()
        wait = float(wait_seconds or self.script_wait)
        check = validator or (lambda _data: True)
        with self.session(f"{label}处理结束"):
            self.activate()
            last_error: Exception | None = None
            for attempt in range(1, max(1, attempts) + 1):
                try:
                    if controller:
                        controller.probe()
                    self._new_chat()
                    self._input(prompt)
                    self._submit()
                    deadline = time.time() + wait
                    while time.time() < deadline:
                        time.sleep(max(0.5, min(self.poll, deadline - time.time())))
                        if controller:
                            controller.probe()
                        data = self._grab_reply(
                            f"__sentinel_{attempt}_{int(time.time())}__",
                            validator=check, prompt_hint=prompt[:80],
                        )
                        if data:
                            logger.info(f"{label}已取回")
                            return data
                    last_error = DoubaoError(f"第 {attempt} 次未在 {wait:.0f}s 内取到{label}")
                except (TaskCancelled, TaskStopped):
                    raise
                except Exception as exc:
                    last_error = exc
                    logger.warning(f"豆包获取{label}失败（第 {attempt} 次）：{exc}")
            self._save_diagnostic_screenshot(1, 1, prefix="copy_fail")
            raise DoubaoError(
                f"获取{label}失败：{last_error}。请核对 config.toml 里 "
                "[doubao.coords].script_copy / script_reply 坐标，"
                "并查看 storage/cache/copy_fail_*.png 诊断截图后重试。"
            )

    def generate_script(
        self, prompt: str, wait_seconds: float | None = None, language: str = "zh"
    ) -> dict[str, Any]:
        """向豆包发送 prompt 并取回脚本 JSON；按目标语言校验，防止取回上一次的结果。"""
        validator = looks_like_en_script if language == "en" else looks_like_zh_script
        return self.ask_json(
            prompt, validator=validator,
            wait_seconds=wait_seconds or self.script_wait, label="脚本",
        )

    # ---------- 主接口：素材 ----------
    def generate_image(self, prompt: str, category: str = "general") -> dict[str, Any]:
        """生成一张图片并复制到 storage/assets，返回素材记录。"""
        if self.mock:
            raise DoubaoUnavailable("mock 模式下不调用豆包 GUI")
        self.require_ready()
        with self.session("图片素材处理结束"):
            self.activate()
            self._new_chat()
            self._input(f"请生成一张图片：{prompt}")
            before = self._image_baseline(IMAGE_EXTS)
            self._submit()
            downloaded = self._fetch_generated_image(before)
            return self._import(downloaded, category)

    def _download_files(self, exts: set[str]) -> list[Path]:
        """递归扫描下载目录，豆包可能建子目录。"""
        found: list[Path] = []
        if not self.download_root.is_dir():
            return found
        for p in self.download_root.rglob("*"):
            try:
                if p.is_file() and p.suffix.lower() in exts:
                    found.append(p)
            except OSError:
                continue
        return found

    def _wait_download(
        self, before: dict[str, float], exts: set[str], timeout: float,
        progress: Callable[[str], None] | None = None,
    ) -> Path | None:
        """等新增或内容被覆盖的图片；等一半时间后提示手动点下载。"""
        deadline = time.time() + timeout
        prompt_at = time.time() + max(2.0, timeout / 2)
        prompted = False
        while time.time() < deadline:
            found = [
                p for p in self._download_files(exts)
                if p.stat().st_mtime > before.get(str(p), 0) + 0.5
            ]
            if found:
                return max(found, key=lambda p: p.stat().st_mtime)
            if not prompted and progress and time.time() >= prompt_at:
                progress(
                    "未在下载目录发现新图片。请点一下豆包里图片下方的圆形下载按钮；"
                    "若一直点不中，运行 main.py calibrate-image-download 校准坐标。"
                )
                prompted = True
            time.sleep(1)
        return None

    def _image_baseline(self, exts: set[str]) -> dict[str, float]:
        return {str(p): p.stat().st_mtime for p in self._download_files(exts)}

    def _save_diagnostic_screenshot(
        self, index: int, attempt: int, prefix: str = "download_fail"
    ) -> None:
        """操作失败时留一张现场截图，方便核对悬浮按钮/复制按钮位置。"""
        try:
            from PIL import ImageGrab

            shot = ImageGrab.grab()
            path = self.cfg.path_for("cache", f"{prefix}_{index}_{attempt}.png")
            shot.save(path)
            logger.warning(f"失败现场截图已保存：{path}")
        except Exception as exc:
            logger.debug(f"诊断截图保存失败（不影响主流程）：{exc}")

    def _click_download_button(self) -> None:
        """悬停图片让下载按钮浮现，再平滑移到按钮并原地点击。

        豆包的下载按钮是 hover 浮现的，瞬间跳转会让按钮在点击前就消失
        （表现为“一闪而过”）。所以必须平滑移动、保留 hover 链，且最后原地点击。
        """
        pg, _pc = self._deps()
        hx, hy = self._point("image_hover")
        dx, dy = self._point("image_download")

        self._move_window_center()
        time.sleep(0.2)
        pg.moveTo(hx, hy, duration=0.4)
        time.sleep(1.0)  # 足够按钮浮现

        point = self._find_button("download", (dx, dy)) or (dx, dy)
        pg.moveTo(*point, duration=0.6)  # 平滑过渡，保持 hover 链
        time.sleep(0.5)  # 等按钮高亮稳定
        pg.click()  # 原地点击，不再带坐标二次跳转
        time.sleep(0.6)

    def _fetch_generated_image(
        self, before: dict[str, float],
        progress: Callable[[int, int, str], None] | None = None,
        index: int = 1, total: int = 1,
    ) -> Path:
        """等图片生成 → 悬停浮现下载按钮并点击 → 等新文件落盘。"""
        caveat = "（请核对 [doubao.coords].image_hover / image_download 坐标）"

        def hint(msg: str) -> None:
            if progress:
                progress(index, total, msg)
            logger.warning(msg)

        deadline = time.time() + self.image_wait
        while time.time() < deadline:
            early = self._wait_download(before, IMAGE_EXTS, 1.5)
            if early:
                return early

        downloaded = None
        if self.click_download:
            for attempt in range(1, 4):
                self._click_download_button()
                downloaded = self._wait_download(
                    before, IMAGE_EXTS, max(4.0, self.download_wait / 3),
                    hint if attempt == 1 else None,
                )
                if downloaded:
                    break
                self._save_diagnostic_screenshot(index, attempt)
                logger.warning(
                    f"下载按钮第 {attempt} 次未生效，重试（重新悬停图片让按钮浮现）..."
                )

        if not downloaded:
            hint(
                "自动下载未成功。请在豆包里把鼠标悬停到图片上，点浮现的圆形下载按钮"
                "（或右键另存为到本地下载目录），程序会继续检测……"
            )
            downloaded = self._wait_download(
                before, IMAGE_EXTS, max(15.0, self.download_wait),
            )
        if not downloaded:
            raise DoubaoError(
                f"第 {index} 个分镜未检测到下载图片{caveat}。"
                "请运行 `python main.py calibrate-image-download` 重新校准"
                "『图片中心』和『圆形下载按钮』两个位置（注意只悬停、不要点开预览大图），"
                "并查看 storage/cache/download_fail_*.png 诊断截图，重启界面后重试。"
            )
        return downloaded

    def _import(self, src: Path, category: str) -> dict[str, Any]:
        """复制到素材库，同名不覆盖。"""
        dest_dir = self.cfg.path_for("assets", category)
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        name = f"{slug(src.stem, 16)}-{stamp}{src.suffix.lower()}"
        dest = dest_dir / name
        n = 1
        while dest.exists() and n < 100:
            dest = dest_dir / f"{slug(src.stem, 16)}-{stamp}-{n}{src.suffix.lower()}"
            n += 1
        if dest.exists():
            # 同一秒内撞名超过 99 次说明有异常重试，直接用随机后缀收尾而不是死循环
            dest = dest_dir / f"{slug(src.stem, 16)}-{stamp}-{uuid.uuid4().hex[:8]}{src.suffix.lower()}"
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
        with self.session(f"{len(shots)} 张素材处理结束"):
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
                    self._new_chat()
                    self._input(f"请生成一张图片：{prompt}")
                    before = self._image_baseline(IMAGE_EXTS)
                    self._submit()
                    downloaded = self._fetch_generated_image(
                        before, progress, i, len(shots)
                    )
                    asset = self._import(downloaded, "storyboard")
                    asset["scene"] = shot.get("scene", i)
                    # 溯源：把真正发给豆包的出图提示词随素材一起落盘
                    asset["prompt"] = prompt
                    results.append(asset)
                except Exception as exc:
                    logger.warning(f"第 {i} 个分镜素材生成失败：{exc}")
                    progress and progress(i, len(shots), f"第 {i} 张失败：{exc}")
        return results
