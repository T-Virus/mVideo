# PyInstaller spec: build with .venv-cosy/Scripts/python.exe -m PyInstaller client_app.spec
from pathlib import Path
from PyInstaller.utils.hooks import copy_metadata, collect_data_files, collect_submodules

root = Path(SPECPATH)
datas = [
    (str(root / "webui.py"), "."),
    # webui.py 以「同目录数据文件」方式导入样式模块，冻结版必须一并带上，
    # 否则启动后页面报 ModuleNotFoundError: No module named 'webui_style'。
    (str(root / "webui_style.py"), "."),
    (str(root / "config.toml"), "."),
    (str(root / ".streamlit" / "config.toml"), ".streamlit"),
]
for p in (root / "offline_client").glob("*.py"):
    datas.append((str(p), "offline_client"))
# 作品库虚拟列表是自定义组件：运行时按 webui.py 同级的 components/ 目录找 HTML，
# 冻结版必须整目录带进 _MEIPASS，否则界面导入组件时直接报错。
datas.append((str(root / "components"), "components"))
# Streamlit 通过 importlib.metadata 读取自身版本，冻结版必须保留 dist-info。
for package in ("streamlit", "imageio-ffmpeg", "Pillow"):
    datas.extend(copy_metadata(package))
datas.extend(collect_data_files("streamlit"))

a = Analysis(
    [str(root / "client_app.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    # Streamlit 1.67 会通过 importlib 动态加载 magic_funcs 等运行期模块；
    # 仅靠静态分析会漏收，导致冻结版页面执行时 ModuleNotFoundError。
    hiddenimports=[
        "offline_client.pipeline", "offline_client.compose", "offline_client.assistant",
        "offline_client.doubao", "offline_client.tts",
        *collect_submodules("streamlit"),
    ],
    hookspath=[],
    runtime_hooks=[],
    excludes=["torch", "torchaudio", "transformers", "CosyVoice"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True,
    name="OfflineVideoClient", debug=False, bootloader_ignore_signals=False,
    strip=False, upx=False, console=False, disable_windowed_traceback=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="OfflineVideoClient")
