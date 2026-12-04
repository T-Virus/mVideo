"""本地 CosyVoice 服务生命周期管理。

目标：用户只启动本客户端。需要配音时由客户端自动检查/拉起本地 CosyVoice，
首次使用前在「环境状态」页一键初始化运行环境（只做一次）。
"""
from __future__ import annotations

import atexit
import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import requests
from loguru import logger

from .config import Config

# 统一走 loguru：与流水线共享格式、任务 ID 上下文和轮转文件。
logger = logger.bind(component="cosyvoice")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_PROJECT_ROOT = Path(os.environ.get("MVIDEO_DATA_DIR", "")).expanduser().resolve() if os.environ.get("MVIDEO_DATA_DIR", "").strip() else Path(__file__).resolve().parent.parent
_child_proc: subprocess.Popen[bytes] | None = None
Progress = Callable[[str], None]


def _stop_child() -> None:
    """客户端退出时一并停掉自动拉起的 CosyVoice，避免残留后台进程。"""
    global _child_proc
    proc = _child_proc
    if proc is None:
        return
    try:
        if proc.poll() is None:
            _ = subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=10,
                encoding="utf-8", errors="replace",
            )
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass
    _child_proc = None


_ = atexit.register(_stop_child)


class CosyVoiceService:
    """检查、初始化、自动启动、停止本机 CosyVoice WebUI。"""

    def __init__(self, cfg: Config) -> None:
        self.cfg: Config = cfg
        self.base: str = str(cfg.get("cosyvoice", "base_url", "http://127.0.0.1:7860")).rstrip("/")
        parsed = urlparse(self.base)
        self.host: str = parsed.hostname or "127.0.0.1"
        self.port: int = parsed.port or 7860
        raw_root = str(cfg.get("cosyvoice", "root", "") or "").strip()
        self.root: Path = Path(raw_root).expanduser() if raw_root else _PROJECT_ROOT
        self.auto_start: bool = bool(cfg.get("cosyvoice", "auto_start", True))
        self.timeout: int = int(cfg.get("cosyvoice", "startup_timeout", 300) or 300)
        self.log_path: Path = cfg.path_for("cache", "cosyvoice.log")

    # ---------------------------------------------------------------- 路径
    @property
    def app_dir(self) -> Path:
        return self.root / "CosyVoice"

    @property
    def webui_py(self) -> Path:
        return self.app_dir / "webui.py"

    @property
    def model_dir(self) -> Path:
        return self.app_dir / "pretrained_models" / "Fun-CosyVoice3-0.5B"

    @property
    def venv_python(self) -> Path:
        return self.root / ".venv-cosy" / "Scripts" / "python.exe"

    @property
    def runtime_ready(self) -> bool:
        """venv 建好还不够，必须确认 torch 等核心依赖已装完。"""
        if not self.venv_python.is_file():
            return False
        return (self.root / ".venv-cosy" / "Lib" / "site-packages" / "torch").is_dir()

    @property
    def models_ready(self) -> bool:
        """模型权重是否已就位（初始化脚本会跳过已存在的下载）。"""
        return (self.model_dir / "llm.pt").is_file()

    @property
    def setup_bat(self) -> Path:
        local_bat = self.root / "setup_cosy_env.bat"
        return local_bat if local_bat.is_file() else self.root / "setup_env.bat"

    @property
    def local(self) -> bool:
        return self.host in ("127.0.0.1", "localhost", "::1")

    # ---------------------------------------------------------------- 状态
    def _healthy(self) -> bool:
        try:
            r = requests.get(self.base, timeout=3, allow_redirects=True)
            return r.status_code < 500
        except Exception:
            return False

    def status(self) -> tuple[bool, str]:
        """只检查，不启动。用于环境状态页。"""
        if self._healthy():
            return True, f"本地服务已就绪：{self.base}（由客户端自动管理）"
        if not self.webui_py.is_file():
            return False, f"未找到 CosyVoice 源码：{self.webui_py}"
        if not self.models_ready:
            return False, (
                f"未找到 CosyVoice 模型：{self.model_dir}（约 10GB）"
                " → 点击「初始化环境（仅一次）」自动从 ModelScope 下载，需联网并预留磁盘空间"
            )
        if not self.runtime_ready:
            return False, (
                f"运行环境未初始化或不完整：{self.venv_python} "
                "→ 在「环境状态」页点击「初始化运行环境」（仅一次）"
            )
        return False, f"服务未启动：{self.base}（生成视频时客户端会自动拉起）"

    def is_ready(self) -> bool:
        return self._healthy()

    # ---------------------------------------------------------------- 初始化
    def setup_environment_stream(self) -> Iterator[str]:
        """逐行输出初始化日志，供 Streamlit 实时展示（装环境 + 下载模型）。"""
        if self.runtime_ready and self.models_ready:
            yield "CosyVoice 运行环境与模型均已就绪，无需重复初始化。\n"
            return
        if not self.setup_bat.is_file():
            yield f"找不到初始化脚本：{self.setup_bat}\n"
            return

        yield "开始初始化 CosyVoice 运行环境（首次需安装 torch，约 2.5GB，请耐心等待）...\n"
        proc = subprocess.Popen(
            ["cmd", "/c", str(self.setup_bat)],
            cwd=str(self.root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.stdout:
            for line in proc.stdout:
                yield line
        code = proc.wait()
        yield f"初始化脚本退出码：{code}\n"
        if code == 0 and self.runtime_ready and self.models_ready:
            yield "运行环境就绪，之后生成视频会自动启动 CosyVoice。\n"
        else:
            yield "初始化未完成，请根据上方日志处理后重试。\n"

    def setup_environment(self) -> tuple[bool, str]:
        text = "".join(self.setup_environment_stream())
        ok = self.runtime_ready and self.models_ready and "运行环境就绪" in text
        return ok, text[-3000:]

    # ---------------------------------------------------------------- 启动
    def _log_tail(self, limit: int = 2000) -> str:
        if not self.log_path.is_file():
            return "（无日志文件）"
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")[-limit:]
        except Exception as e:
            return f"（读取日志失败：{e}）"

    def _wait_ready(self, progress: Progress | None = None) -> tuple[bool, str]:
        if progress:
            progress("正在加载本地语音模型，首次约需 1-3 分钟...")
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            if self._healthy():
                return True, f"CosyVoice 已就绪：{self.base}"
            if _child_proc is not None and _child_proc.poll() is not None:
                return False, (
                    f"CosyVoice 启动失败（退出码 {_child_proc.returncode}）。\n"
                    f"日志：{self._log_tail()}"
                )
            time.sleep(2)
        return False, f"等待 CosyVoice 就绪超时（{self.timeout}s）。日志：{self._log_tail()}"

    def ensure_started(self, progress: Progress | None = None) -> tuple[bool, str]:
        """确保服务可用；不可用时由客户端自动拉起。"""
        if self._healthy():
            return True, f"CosyVoice 已就绪：{self.base}"
        if not self.auto_start:
            return False, f"自动启动已在配置中关闭，且服务不可用：{self.base}"
        if not self.local:
            return False, f"配置的 CosyVoice 地址不是本机地址，无法自动拉起：{self.base}"
        if not self.webui_py.is_file():
            return False, f"未找到 CosyVoice 源码：{self.webui_py}"
        if not self.models_ready:
            return False, (
                "CosyVoice 模型未下载（约 10GB）。请在「环境状态」页点击"
                "「初始化环境（仅一次）」，程序会自动从 ModelScope 下载模型。"
            )
        if not self.runtime_ready:
            return False, (
                "CosyVoice 运行环境未初始化或不完整。请在「环境状态」页点击"
                "「初始化运行环境」（仅一次，约 2.5GB），完成后即可自动语音合成。"
            )

        global _child_proc
        if _child_proc is not None and _child_proc.poll() is None:
            return self._wait_ready(progress)

        env = os.environ.copy()
        py_path = os.pathsep.join([
            str(self.app_dir),
            str(self.app_dir / "third_party" / "Matcha-TTS"),
        ])
        env["PYTHONPATH"] = py_path + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        logger.info(f"自动启动 CosyVoice：{self.venv_python} --port {self.port} --model_dir {self.model_dir}")
        with self.log_path.open("ab") as logf:
            _child_proc = subprocess.Popen(
                [
                    str(self.venv_python),
                    str(self.webui_py),
                    "--port", str(self.port),
                    "--model_dir", str(self.model_dir),
                ],
                cwd=str(self.app_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=logf,
                stderr=subprocess.STDOUT,
                creationflags=_CREATE_NO_WINDOW,
            )
        return self._wait_ready(progress)

    def stop(self) -> None:
        _stop_child()
