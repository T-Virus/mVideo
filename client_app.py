"""Windows 免安装客户端启动器：内置 Streamlit 服务，自动打开默认浏览器。"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path


def _paths() -> tuple[Path, Path]:
    frozen = bool(getattr(sys, "frozen", False))
    if frozen:
        base = Path(sys.executable).resolve().parent
        data = base / "client_data"
        bundle = Path(getattr(sys, "_MEIPASS", base))
    else:
        base = Path(__file__).resolve().parent
        data = base
        bundle = base
    data.mkdir(parents=True, exist_ok=True)
    os.environ["MVIDEO_DATA_DIR"] = str(data)
    # PyInstaller 环境会被 Streamlit 判定为“非正常安装”，从而开启 developmentMode；
    # 开发模式不允许指定 server.port，显式关闭才能使用固定端口 8650。
    os.environ["STREAMLIT_GLOBAL_DEVELOPMENTMODE"] = "false"
    os.environ["STREAMLIT_SERVER_FILE_WATCHER_TYPE"] = "none"
    return data, bundle


def _serve(bundle: Path) -> int:
    from streamlit.web import cli

    app = bundle / "webui.py"
    sys.argv = [
        "streamlit", "run", str(app),
        "--server.port=8650", "--server.address=127.0.0.1",
        "--server.headless=true", "--browser.gatherUsageStats=false",
        "--client.toolbarMode=minimal", "--logger.hideWelcomeMessage=true",
        "--server.showEmailPrompt=false", "--global.developmentMode=false",
    ]
    cli.main()
    return 0


def _show_error(message: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, message, "离线视频客户端", 0x10)
    except Exception:
        pass


def main() -> int:
    data, bundle = _paths()
    log_path = data / "client_start.log"
    if "--streamlit-child" in sys.argv:
        return _serve(bundle)

    import requests

    try:
        response = requests.get("http://127.0.0.1:8650/_stcore/health", timeout=1)
        if response.status_code == 200:
            import webbrowser
            webbrowser.open("http://127.0.0.1:8650")
            return 0
    except Exception:
        pass

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with log_path.open("w", encoding="utf-8") as log:
        log.write(f"Starting client at {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        log.flush()
        proc = subprocess.Popen(
            [sys.executable, "--streamlit-child"],
            cwd=str(data), stdout=log, stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
        try:
            import webbrowser
            deadline = time.time() + 45
            while time.time() < deadline:
                if proc.poll() is not None:
                    _show_error(f"界面服务启动失败，请查看：\n{log_path}")
                    return 1
                try:
                    if requests.get("http://127.0.0.1:8650/_stcore/health", timeout=1).status_code == 200:
                        webbrowser.open("http://127.0.0.1:8650")
                        # 启动器随子进程退出而退出；关闭浏览器不会停止服务。
                        return proc.wait()
                except Exception:
                    time.sleep(0.4)
            _show_error(f"界面服务启动超时，请查看：\n{log_path}")
            return 1
        except KeyboardInterrupt:
            return 0
        finally:
            if proc.poll() is None:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)


if __name__ == "__main__":
    raise SystemExit(main())
