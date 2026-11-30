"""离线视频客户端 · Windows 桌面界面（Streamlit）。

启动：双击 启动客户端.bat，浏览器自动打开 http://127.0.0.1:8650
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from offline_client.config import Config, ffmpeg_exe  # noqa: E402
from offline_client.cosyvoice_service import CosyVoiceService  # noqa: E402
from offline_client.pipeline import Pipeline  # noqa: E402

st.set_page_config(page_title="离线视频客户端", page_icon="🎬", layout="wide")
cfg = Config()
cfg.ensure_dirs()

MENUS = ["一键生成", "分步操作", "成片库", "环境状态", "配置说明"]


# ---------------------------------------------------------------- 组件
def _progress_bar(placeholder, i: int, total: int, msg: str) -> None:
    placeholder.progress(i / total, text=f"步骤 {i}/{total}：{msg}")


def _doctor_rows() -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []
    import subprocess

    try:
        p = subprocess.run([ffmpeg_exe(), "-version"], capture_output=True, timeout=10)
        rows.append(("FFmpeg", "OK" if p.returncode == 0 else "FAIL", ffmpeg_exe()))
    except Exception as e:
        rows.append(("FFmpeg", "FAIL", str(e)))

    deps = []
    for mod in ("pyautogui", "pyperclip", "PIL", "streamlit"):
        try:
            __import__(mod)
            deps.append(f"{mod} ✓")
        except ImportError:
            deps.append(f"{mod} ✗")
    rows.append(("GUI 依赖", "OK" if all("✓" in x for x in deps) else "FAIL", " ".join(deps)))

    from offline_client.doubao import DoubaoDesktop

    exe = DoubaoDesktop.find_executable(cfg)
    wins = DoubaoDesktop.find_windows()
    rows.append((
        "豆包客户端",
        "OK" if wins else ("WARN" if exe else "FAIL"),
        f"已安装={bool(exe)}，运行窗口={len(wins)}" + ("" if exe else "（需安装豆包桌面版）"),
    ))

    ok, msg = CosyVoiceService(cfg).status()
    rows.append(("CosyVoice", "OK" if ok else "WARN", msg))

    source = str(cfg.get("pipeline", "asset_source", "auto"))
    rows.append(("素材来源", "OK", source + "（auto = 豆包优先，失败回退本地素材库）"))
    return rows


# ---------------------------------------------------------------- 页面
def page_generate() -> None:
    st.header("一键生成")
    st.caption("主题 → 豆包脚本 → 豆包素材 → CosyVoice 配音 → 字幕 → 成片，全程本地完成")
    col1, col2 = st.columns([3, 1])
    topic = col1.text_input("视频主题", placeholder="例如：猫咪为什么喜欢钻纸箱")
    mock = col2.checkbox("离线占位模式", value=False, help="不调用豆包/CosyVoice，用占位素材和静音配音跑通流程")
    force = col2.checkbox("忽略缓存", value=False)
    run = st.button("开始生成", type="primary", disabled=not topic.strip())

    if run and topic.strip():
        if not mock:
            with st.spinner("正在准备本地语音引擎（首次加载模型约需 1-3 分钟）..."):
                ok, msg = CosyVoiceService(cfg).ensure_started()
            if not ok:
                st.error(msg)
                return
        bar = st.empty()
        log = st.empty()
        pipeline = Pipeline(cfg, mock=mock)

        def progress(i: int, total: int, msg: str) -> None:
            _progress_bar(bar, i, total, msg)
            log.text(msg)

        with st.spinner("生成中，豆包 GUI 操作期间请勿移动鼠标……"):
            try:
                result = pipeline.run(topic.strip(), progress=progress, force=force)
            except Exception as exc:
                st.error(f"生成失败：{exc}")
                st.info("提示：先看「环境状态」页确认豆包窗口与 CosyVoice 是否就绪；"
                        "临时验证可勾选「离线占位模式」。")
                return
        _progress_bar(bar, 5, 5, "完成")
        st.success(f"完成：{result.title}（{result.duration}s / {result.shots} 镜头 / {result.elapsed}s）")
        st.video(result.video)
        c1, c2, c3 = st.columns(3)
        c1.metric("成片时长", f"{result.duration}s")
        c2.metric("镜头数", result.shots)
        c3.metric("耗时", f"{result.elapsed}s")
        with st.expander("产物路径"):
            st.code(f"视频：{result.video}\n字幕：{result.srt}\n脚本：{result.script}")


def page_steps() -> None:
    st.header("分步操作")
    st.caption("适合单独调试某一层，产物与一键生成共用同一份 job 缓存")
    topic = st.text_input("主题", key="step_topic", placeholder="输入主题后选择要执行的步骤")
    action = st.selectbox("步骤", ["1 · 只生成脚本", "2 · 只生成配音", "3 · 只生成字幕/成片"])
    mock = st.checkbox("离线占位模式", key="step_mock")

    if st.button("执行", disabled=not topic.strip()):
        if not mock and (action.startswith("2") or action.startswith("3")):
            with st.spinner("正在准备本地语音引擎（首次加载模型约需 1-3 分钟）..."):
                ok, msg = CosyVoiceService(cfg).ensure_started()
            if not ok:
                st.error(msg)
                return
        p = Pipeline(cfg, mock=mock)
        job = p.job_dir(topic.strip())
        job.mkdir(parents=True, exist_ok=True)
        try:
            if action.startswith("1"):
                data = p.step_script(topic.strip(), job)
                st.json(data)
                st.code(f"脚本已保存：{job / 'script.json'}")
            elif action.startswith("2"):
                script = p.step_script(topic.strip(), job)
                voice = p.step_voice(script, job)
                st.audio(str(voice.audio_path))
                st.code(f"配音 {voice.duration:.1f}s / {len(voice.segments)} 句 / 引擎 {voice.engine}")
            else:
                script = p.step_script(topic.strip(), job)
                assets = p.step_assets(script, job)
                voice = p.step_voice(script, job)
                srt = p.step_subtitle(voice, job)
                video = p.step_compose(assets, script, voice, srt, topic.strip())
                st.video(str(video))
        except Exception as exc:
            st.error(f"失败：{exc}")


def page_library() -> None:
    st.header("成片库")
    out_dir = cfg.path_for("output")
    files = sorted(
        (p for p in out_dir.glob("*.mp4") if p.stat().st_size > 10_000),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    if not files:
        st.info("还没有成片。去「一键生成」页做一条，或勾选离线占位模式先验证流程。")
        return
    for p in files:
        st.subheader(p.stem)
        stat = p.stat()
        st.caption(f"{stat.st_size / 1024 / 1024:.1f} MB · {datetime.fromtimestamp(stat.st_mtime):%Y-%m-%d %H:%M}")
        st.video(str(p))
        with st.expander("字幕 / 脚本"):
            job = cfg.path_for("jobs")
            for srt in job.glob(f"*/subtitle.srt"):
                if p.stem in str(srt.parent):
                    st.code(srt.read_text(encoding="utf-8")[:3000], language="text")


def page_status() -> None:
    st.header("环境状态")
    st.caption("OK = 可用，WARN = 不影响出片但会降级，FAIL = 需处理")
    rows = _doctor_rows()
    for name, state, detail in rows:
        icon = {"OK": "🟢", "WARN": "🟡", "FAIL": "🔴"}.get(state, "⚪")
        st.write(f"{icon} **{name}** — {detail}")

    svc = CosyVoiceService(cfg)
    ok, msg = svc.status()
    st.divider()
    st.subheader("CosyVoice 服务管理")
    st.caption("不用手动开其它窗口：生成视频时客户端会自动拉起并管理本地语音服务。")
    if ok:
        st.success(msg)
        if st.button("停止 CosyVoice 服务"):
            svc.stop()
            st.rerun()
    else:
        st.warning(msg)
        c1, c2 = st.columns(2)
        if c1.button("立即启动 CosyVoice", type="primary"):
            with st.spinner("正在启动本地语音引擎..."):
                ok2, msg2 = svc.ensure_started()
            if ok2:
                st.success(msg2)
            else:
                st.error(msg2)
            st.rerun()
        if not svc.runtime_ready and c2.button("初始化运行环境（仅一次）"):
            box = st.empty()
            text = ""
            for line in svc.setup_environment_stream():
                text = (text + line)[-6000:]
                box.code(text)
            st.rerun()

    st.divider()
    st.subheader("快速排查")
    st.markdown("""
**豆包没识别到窗口**：先启动并登录豆包桌面版，保持窗口打开；GUI 操作期间不要移动鼠标。

**CosyVoice 未初始化**：点上面的「初始化运行环境」，只需一次（首次安装 torch 约 2.5GB）。

**CosyVoice 未启动**：不用手动双击别的 bat，点「立即启动」或直接生成视频，客户端会自动拉起。

**豆包改版后取不到内容**：只改 `config.toml` 的 `[doubao.coords]`，不用改代码。

**只想先看效果**：勾选「离线占位模式」，不依赖任何外部服务。
""")


def page_config() -> None:
    st.header("配置说明")
    st.code(cfg.path.read_text(encoding="utf-8"), language="toml")
    st.caption(f"配置文件：{cfg.path}（可直接用记事本修改，保存后重启本界面生效）")


def main() -> None:
    st.sidebar.title("🎬 离线视频客户端")
    nav = st.sidebar.radio("功能菜单", MENUS)
    st.sidebar.caption("豆包 GUI · CosyVoice · FFmpeg")
    {
        "一键生成": page_generate,
        "分步操作": page_steps,
        "成片库": page_library,
        "环境状态": page_status,
        "配置说明": page_config,
    }[nav]()


if __name__ == "__main__":
    main()
