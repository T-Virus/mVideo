"""离线视频客户端 · 产品化界面（Streamlit）。

启动：双击 启动客户端.bat，浏览器自动打开 http://127.0.0.1:8650
设计原则：像手机 App 一样简单——顶部导航、一步一卡、大字大按钮、明亮配色。
"""
from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from offline_client.config import Config, ffmpeg_exe  # noqa: E402
from offline_client.content_types import CONTENT_TYPES, resolve as resolve_content_type  # noqa: E402
from offline_client.cosyvoice_service import CosyVoiceService  # noqa: E402
from offline_client.tts import CosyVoiceClient  # noqa: E402
from offline_client.media import copy_uploads  # noqa: E402
from offline_client.pipeline import Pipeline  # noqa: E402
from offline_client.task import ACTIVE_STATES, TaskController, TaskState  # noqa: E402
from offline_client.utils import stable_id, video_job_dir  # noqa: E402

st.set_page_config(
    page_title="小视频工厂", page_icon="🎬", layout="centered",
    initial_sidebar_state="collapsed",
)
cfg = Config()
cfg.ensure_dirs()

MENUS = ["✨ 创作", "🎞️ 作品库", "🩺 体检", "⚙️ 设置"]

# ---------------------------------------------------------------- 主题样式
APP_CSS = """
<style>
:root {
  /* 牛油果绿 + 奶白：全站不使用纯白/纯黑，警示色只在真实异常时出现 */
  --brand: #6F9440;
  --brand-deep: #4F752C;
  --brand2: #93B45C;
  --ink: #354427;
  --muted: #7E8B6C;
  --line: #DFE7CE;
  --card: #FFFDF5;
  --ok: #7B9E48;
  --warn: #C98A45;
  --danger: #C46752;
  --bg: #F7F4E8;
}
[data-testid="stAppViewContainer"] { background: var(--bg); }
[data-testid="stHeader"], header, #MainMenu, footer { visibility: hidden; height: 0; }
.block-container { padding: 1.4rem 1.2rem 3rem !important; max-width: 940px; }
h1, h2, h3, h4, h5, h6 { color: var(--ink) !important; letter-spacing: .2px; }
[data-testid="stMarkdownContainer"] p, [data-testid="stCaptionContainer"] { color: var(--ink); }

/* Streamlit 原生控件跟随主题，避免默认红色高亮与纯白输入框 */
[data-testid="stTextInput"] input,
[data-testid="stTextArea"] textarea,
[data-testid="stNumberInput"] input {
  background-color: var(--card) !important; color: var(--ink) !important;
  border-color: var(--line) !important; border-radius: 10px !important;
}
[data-testid="stSelectbox"] [data-baseweb="select"] > div,
[data-testid="stMultiSelect"] [data-baseweb="select"] > div {
  background-color: var(--card) !important; border-color: var(--line) !important;
  border-radius: 10px !important;
}
[data-testid="stSelectbox"] [data-baseweb="select"] span,
[data-testid="stMultiSelect"] [data-baseweb="select"] span { color: var(--ink) !important; }
[data-testid="stMetricValue"] { color: var(--brand-deep) !important; }
[data-testid="stExpander"] details { background: var(--card) !important; border-color: var(--line) !important; }
[data-testid="stProgress"] [data-baseweb="progress-bar"] > div > div,
[data-baseweb="progress-bar"] [role="progressbar"] { background-color: var(--brand) !important; }
.stTabs [data-baseweb="tab"] { color: var(--muted) !important; }
.stTabs [aria-selected="true"] { color: var(--brand-deep) !important; }

.app-hero {
  background: linear-gradient(135deg, #EAF0D8 0%, #F6F1DC 100%);
  border: 1px solid #D4E0B6; border-radius: 20px;
  padding: 22px 26px; margin-bottom: 18px;
  display: flex; align-items: center; gap: 18px;
}
.app-hero .logo {
  width: 58px; height: 58px; border-radius: 18px; flex: 0 0 auto;
  background: linear-gradient(135deg, var(--brand), var(--brand-deep));
  display: flex; align-items: center; justify-content: center;
  font-size: 30px; box-shadow: 0 8px 20px rgba(111,148,64,.28);
}
.app-hero h1 { margin: 0; font-size: 1.55rem; font-weight: 750; }
.app-hero p { margin: 5px 0 0; color: var(--muted); font-size: .92rem; }
.app-hero .badge {
  margin-left: auto; white-space: nowrap; font-size: .78rem; font-weight: 700;
  color: var(--brand-deep); background: var(--card); border: 1px solid #D4E0B6;
  padding: 7px 13px; border-radius: 999px;
}

.card {
  background: var(--card); border: 1px solid var(--line); border-radius: 18px;
  padding: 20px 22px; margin-bottom: 16px;
  box-shadow: 0 6px 18px rgba(80,105,50,.06);
}
.step-head { display: flex; align-items: center; gap: 12px; margin-bottom: 16px; }
.step-num {
  width: 30px; height: 30px; border-radius: 10px; flex: 0 0 auto;
  background: linear-gradient(135deg, #4F752C, #35531C);
  color: #FFFBEA; font-weight: 800; font-size: .92rem;
  display: flex; align-items: center; justify-content: center;
}
.step-head b { font-size: 1.02rem; color: var(--ink); }
.step-head small { display: block; color: var(--muted); font-size: .8rem; margin-top: 2px; }

[data-testid="stButton"] button {
  border-radius: 12px !important; min-height: 46px !important;
  font-weight: 650 !important; border: 1px solid var(--line) !important;
  color: var(--ink) !important; background: var(--card) !important;
  transition: all .15s ease;
}
[data-testid="stButton"] button:hover { transform: translateY(-1px); box-shadow: 0 5px 14px rgba(80,105,50,.12); }
/* 主按钮加深背景 + 高对比奶白文字；Streamlit 按钮内部 <p> 有独立颜色，需一并覆盖 */
button[kind="primary"] {
  background: linear-gradient(135deg, #4F752C, #35531C) !important;
  color: #FFFBEA !important; border: none !important;
  box-shadow: 0 6px 16px rgba(72,105,40,.30);
}
button[kind="primary"] *,
button[kind="primary"]:hover *,
button[kind="primary"]:active * { color: #FFFBEA !important; }
[data-testid="stPills"] { gap: 8px !important; }
[data-testid="stPills"] [role="radiogroup"] { flex-wrap: nowrap !important; overflow-x: auto !important; }
.stTabs [data-baseweb="tab-list"] { gap: 8px; }

.empty-state { text-align: center; padding: 46px 18px; color: var(--muted); }
.empty-state .ico { font-size: 54px; }
.empty-state h3 { margin: 12px 0 6px; font-size: 1.25rem; color: var(--ink); }

.status-row {
  display: flex; align-items: center; gap: 14px; padding: 14px 16px;
  border: 1px solid var(--line); border-radius: 14px; margin-bottom: 10px; background: var(--card);
}
.status-dot { width: 12px; height: 12px; border-radius: 50%; flex: 0 0 auto; }
.status-dot.ok { background: var(--ok); box-shadow: 0 0 0 4px #E3ECCD; }
.status-dot.bad { background: var(--danger); box-shadow: 0 0 0 4px #F5E0D9; }
.status-name { font-weight: 700; min-width: 110px; }
.status-detail { color: var(--muted); font-size: .84rem; word-break: break-all; }

.chip {
  display: inline-block; padding: 3px 10px; border-radius: 999px;
  font-size: .72rem; font-weight: 700; background: #E9F0D7; color: var(--brand-deep);
}
.chip.en { background: #F0ECD2; color: #8A7533; }
.chip.time { background: #F0EFDF; color: #6B7355; }
.caption-note { color: var(--muted); font-size: .84rem; }

/* 作品库：一部作品一行，展开后直接并排显示视频；只有话题行可折叠 */
.lib-head-mark, .lib-player-mark { display: none; }
/* 折叠的话题行只有标题栏，收紧容器上下留白，避免空荡。
   必须限定为「直接包含标题 horizontalBlock 的那一层」，否则标题列自身的
   verticalBlock 也会被 :has() 命中，两列内边距不同就会错位。 */
[data-testid="stVerticalBlock"]:has(
  > [data-testid="stLayoutWrapper"] > [data-testid="stHorizontalBlock"]:has(.lib-head-mark)
):not(:has(.lib-player-mark)) {
  padding: 6px 0 !important;
  gap: 0 !important;
}
/* 标题行两列的 stVerticalBlock 自带约 31px 底部留白，会把行撑高且两列错位。
   只压这两列的 verticalBlock，不动外层容器和其它区块。 */
[data-testid="stHorizontalBlock"]:has(.lib-head-mark)
  > [data-testid="stColumn"]
  > [data-testid="stVerticalBlock"] {
  padding: 0 !important;
  gap: 0 !important;
}
[data-testid="stHorizontalBlock"]:has(.lib-head-mark) [data-testid="stButton"] button,
[data-testid="stHorizontalBlock"]:has(.lib-head-mark) [data-testid="stButton"] button p {
  text-align: left !important; justify-content: flex-start !important;
  white-space: nowrap !important; overflow: hidden !important; text-overflow: ellipsis !important;
}
/* 视频下方的语言 / 音色 / 容量，与删除按钮同一行垂直居中 */
.lib-meta {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px;
  margin: 0; min-height: 36px;
}
.lib-meta .lib-lang { font-size: .8rem; font-weight: 700; color: var(--brand-deep); }
.lib-meta .lib-voice-inline {
  font-size: .72rem; color: var(--muted); padding: 1px 7px;
  border-radius: 999px; background: #F0EFDF;
}
.lib-meta .lib-size { font-size: .72rem; color: var(--muted); }
/* 视频自适应所在列宽；有几个版本就分几列，不再压缩成缩略图 */
div[data-testid="stVerticalBlock"]:has(.lib-player-mark) video {
  display: block; width: 100% !important; max-width: 100% !important;
  margin: 0 auto !important; border-radius: 12px;
  box-shadow: 0 6px 18px rgba(80,105,50,.14);
}
/* 视频下方删除按钮压缩尺寸，与文字同一行 */
[data-testid="stHorizontalBlock"]:has(.lib-meta) [data-testid="stButton"] button {
  min-height: 36px !important; font-size: .78rem !important; padding: 2px 4px !important;
}

/* 任务进度区：常驻区域，轮询只替换内容，不重建整页 */
.task-live { padding: 2px 0 6px; }
.task-live-head { display: flex; align-items: center; gap: 10px; }
.task-live-head b { font-size: 1.02rem; color: var(--ink); }
.task-live-stage {
  margin-top: 10px; padding: 12px 14px; border-radius: 12px;
  background: #EFF3E2; color: var(--brand-deep); font-size: .9rem; font-weight: 600;
  min-height: 42px;
}

@media (max-width: 768px) {
  .block-container { padding: .9rem .7rem 2.5rem !important; }
  .app-hero { padding: 16px; gap: 12px; border-radius: 16px; }
  .app-hero .logo { width: 46px; height: 46px; font-size: 24px; border-radius: 14px; }
  .app-hero h1 { font-size: 1.22rem; }
  .app-hero p { font-size: .8rem; }
  .app-hero .badge { display: none; }
  .card { padding: 16px; border-radius: 16px; }
  [data-testid="stHorizontalBlock"] { flex-direction: column !important; gap: 4px !important; }
  [data-testid="stHorizontalBlock"] > div { width: 100% !important; min-width: 0 !important; }
  [data-testid="stButton"] button { min-height: 50px !important; }
  /* 作品库例外：标题栏保持一行；视频卡片横向排开，超出可左右滑 */
  [data-testid="stHorizontalBlock"]:has(.lib-head-mark),
  [data-testid="stHorizontalBlock"]:has(.lib-player-mark) {
    flex-direction: row !important; flex-wrap: nowrap !important; gap: 10px !important;
  }
  [data-testid="stHorizontalBlock"]:has(.lib-head-mark) > div {
    width: auto !important; min-width: 0 !important; flex: 1 1 0 !important;
  }
  [data-testid="stHorizontalBlock"]:has(.lib-head-mark) > div:first-child { flex: 9 1 0 !important; }
  [data-testid="stHorizontalBlock"]:has(.lib-player-mark) {
    overflow-x: auto !important; padding-bottom: 4px;
  }
  [data-testid="stHorizontalBlock"]:has(.lib-player-mark) > div {
    width: 240px !important; min-width: 240px !important; flex: 0 0 240px !important;
  }
  /* 视频下方的文字与删除按钮在手机端也保持同一行 */
  [data-testid="stHorizontalBlock"]:has(.lib-meta) {
    flex-direction: row !important; flex-wrap: nowrap !important; gap: 6px !important;
  }
  [data-testid="stHorizontalBlock"]:has(.lib-meta) > div {
    width: auto !important; min-width: 0 !important;
  }
  [data-testid="stHorizontalBlock"]:has(.lib-meta) > div:first-child { flex: 3 1 0 !important; }
  [data-testid="stHorizontalBlock"]:has(.lib-meta) > div:last-child { flex: 1 1 0 !important; }
}
</style>
"""


def _inject_theme() -> None:
    st.markdown(APP_CSS, unsafe_allow_html=True)


def _hero(title: str, subtitle: str, badge: str = "本地运行 · 零费用") -> None:
    st.markdown(
        f"""<div class="app-hero">
          <div class="logo">🎬</div>
          <div><h1>{title}</h1><p>{subtitle}</p></div>
          <span class="badge">{badge}</span>
        </div>""",
        unsafe_allow_html=True,
    )


def _step(number: int, title: str, hint: str) -> None:
    st.markdown(
        f"""<div class="step-head">
          <span class="step-num">{number}</span>
          <div><b>{title}</b><small>{hint}</small></div>
        </div>""",
        unsafe_allow_html=True,
    )


def _goto(menu: str) -> None:
    st.session_state["pending_nav"] = menu
    st.rerun()


# ---------------------------------------------------------------- 后台任务
def _progress(placeholder, i: int, total: int, msg: str) -> None:
    placeholder.progress(i / total, text=f"{msg}（{i}/{total}）")


def _controller(key: str = "task_ctrl") -> TaskController:
    if key not in st.session_state:
        st.session_state[key] = TaskController()
    return st.session_state[key]


def _pipeline_job(
    topic: str, *, controller: TaskController, mock: bool, force: bool,
    local_files: list[str] | None, context: str, ctype: str, keywords: str,
    speaker: str, bilingual: bool, speaker_en: str,
):
    """后台任务体：准备语音引擎并跑完整流水线。"""
    if not mock:
        controller.note("正在准备本地语音引擎，首次加载模型约需 1-3 分钟……")
        ok, msg = CosyVoiceService(cfg).ensure_started()
        if not ok:
            raise RuntimeError(msg)
    pipeline = Pipeline(cfg, mock=mock)
    return pipeline.run(
        topic, force=force, local_files=local_files or None,
        context=context, content_type=ctype, asset_keywords=keywords,
        speaker=speaker, bilingual=bilingual, speaker_en=speaker_en,
        controller=controller,
    )


def _hot_job(category: str, *, controller: TaskController, count: int, lookback: int):
    """后台任务：豆包联网检索热门选题。"""
    from offline_client.hot_topics import HotTopicService

    controller.note("正在激活豆包窗口并联网检索……")
    return HotTopicService(cfg).discover(
        category, count=count, lookback_days=lookback, controller=controller,
    )


def _render_hot_result(found: dict) -> None:
    st.session_state["hot_result"] = found
    st.success(f"找到了 {len(found.get('topics', []))} 个好选题")


# ---------------------------------------------------------------- 结果展示
def _render_result(result) -> None:
    st.markdown(
        '<div class="card" style="border-color:#CFE0B0;background:#EDF3DC">'
        f'<b style="color:#4F752C">🎉 做好了：{result.title}</b></div>',
        unsafe_allow_html=True,
    )
    st.video(result.video)
    if result.bilingual and result.video_en:
        st.markdown('<span class="chip en">英文版</span>', unsafe_allow_html=True)
        st.video(result.video_en)
    en_warning = str(result.engine.get("english_warning") or "")
    if result.bilingual and not result.video_en:
        # 双语任务只出中文时，不能让界面看起来「一切正常」
        st.markdown(
            '<div class="card" style="border-color:#E4CBAE;background:#FBF4E6">'
            '<b style="color:#9A6338">⚠️ 英文版这次没生成</b><br>'
            '中文版已经做好了。点下面的按钮只补做英文版，'
            '中文脚本、素材和配音都会自动复用，不用重新等一遍。</div>',
            unsafe_allow_html=True,
        )
        if en_warning:
            st.caption(f"原因：{en_warning}")
        if st.button(
            "🔁 补做英文版", key="result_fix_en",
            type="primary", use_container_width=True,
        ):
            if _controller().rerun():
                st.rerun()
            else:
                st.error("现在没法重跑，请先等当前任务结束。")
    elif en_warning:
        st.warning(en_warning)

    c1, c2, c3 = st.columns(3)
    c1.metric("视频时长", f"{result.duration}s")
    c2.metric("画面数量", result.shots)
    c3.metric("总用时", f"{result.elapsed}s")

    align = result.engine.get("alignment") or {}
    if align:
        with st.expander("📋 看看这次的制作明细"):
            report = (
                f"配音音色：{align.get('speaker', '')} · 主题契合度：{align.get('topic_relevance', 0):.0%}\n\n"
                + f"分镜 {align['shots']} / 素材 {align['assets']} / 配音 {align['voice_segments']} 段"
                + f" / 字幕 {align.get('subtitle_entries', 0)} 条\n\n"
                + f"音频 {align['audio_seconds']}s · 视频 {align['video_seconds']}s"
                + (f"\n英文版：{align['english']}" if align.get("english") else "")
            )
            st.caption(report)
            if not result.engine.get("aligned"):
                st.warning("本轮各阶段没有完全对齐，建议打开「重新生成」再做一次。")
    if result.engine.get("asset_warning"):
        st.warning(result.engine["asset_warning"])

    a, b = st.columns(2)
    if a.button("⬇️ 打开成品文件夹", key="result_open_dir", use_container_width=True):
        import subprocess
        folder = str(Path(result.video).resolve().parent)
        if sys.platform == "win32":
            subprocess.Popen(["explorer", folder])
        else:
            subprocess.Popen(["open", folder])
    if b.button("➕ 再做一条", key="result_new", use_container_width=True):
        ctrl = _controller()
        ctrl.reset()
        st.rerun()


@st.fragment(run_every=1.0)
def _render_active_task(ctrl: TaskController, key_prefix: str) -> None:
    """任务进度区：由 Streamlit 定时重跑本片段，不重跑整页，界面不闪。

    注意：片段内不能用 st.rerun(scope="fragment")（整页运行期间会抛
    StreamlitInvalidLayoutContextError），也不能用不带 scope 的 st.rerun()
    （默认 scope="app"，会整页刷新）。定时刷新交给 run_every。
    """
    s = ctrl.status
    elapsed = max(0, int(time.time() - s.started_at)) if s.started_at else 0
    import html
    topic = html.escape(str(s.topic or "新视频"))
    stage = html.escape(str(s.message or "准备中……"))
    st.markdown(
        f'<div class="task-live"><div class="task-live-head">'
        f'<b>正在制作：{topic}</b>'
        f'<span class="chip time">已用 {elapsed} 秒</span></div>'
        f'<div class="task-live-stage">{stage}</div></div>',
        unsafe_allow_html=True,
    )
    st.progress(s.progress, text=f"完成 {int(s.progress * 100)}%")
    c1, c2 = st.columns(2)
    if c1.button("⏸ 先停一停", key=f"{key_prefix}_stop", use_container_width=True):
        ctrl.stop()
    if c2.button("⏹ 取消任务", key=f"{key_prefix}_cancel", use_container_width=True):
        ctrl.cancel()
    # 状态真正流转时，整页重跑一次以切换到结果 / 暂停 / 取消 / 失败面板。
    # st.rerun() 默认 scope="app"，在片段内调用是合法且必要的。
    if ctrl.status.state not in ACTIVE_STATES:
        st.rerun()


def _render_task_panel(
    ctrl: TaskController, result_renderer=None, *, key_prefix: str = "task",
) -> None:
    """展示任务状态；活动任务用片段刷新，只有状态流转时才整页切换。"""
    s = ctrl.status
    if s.state in ACTIVE_STATES:
        _render_active_task(ctrl, key_prefix)
        return
    if s.state == TaskState.COMPLETED:
        result_renderer(s.result) if result_renderer else _render_result(s.result)
    elif s.state in (TaskState.STOPPED, TaskState.CANCELLED):
        st.warning(
            f"任务已{'暂停' if s.state == TaskState.STOPPED else '取消'}：{s.message}"
            f"（完成 {s.step}/{s.total_steps} 步）"
        )
        c1, c2 = st.columns(2)
        if c1.button("▶️ 继续做完", key=f"{key_prefix}_resume", type="primary", use_container_width=True):
            ctrl.resume()
            st.rerun()
        if c2.button("🗑 放弃", key=f"{key_prefix}_discard", use_container_width=True):
            ctrl.reset()
            st.rerun()
    elif s.state == TaskState.FAILED:
        st.error(f"这一步出了点问题（第 {s.failed_step}/{s.total_steps} 步）：{s.error}")
        c1, c2 = st.columns(2)
        if c1.button("🔄 再试一次", key=f"{key_prefix}_retry", type="primary", use_container_width=True):
            ctrl.retry()
            st.rerun()
        if c2.button("🗑 放弃", key=f"{key_prefix}_discard_failed", use_container_width=True):
            ctrl.reset()
            st.rerun()


# ---------------------------------------------------------------- 公共控件
ZH_VOICES = ["中文女", "中文男", "粤语女"]
EN_VOICES = ["English Female", "English Male", "英文女", "英文男"]


def _voice_options(mock: bool, lang: str = "zh") -> list[str]:
    """返回指定语言的音色候选；服务端探测到的额外音色按语言归类。"""
    base = ZH_VOICES if lang == "zh" else EN_VOICES
    configured = str(
        cfg.get("cosyvoice", "speaker_en" if lang == "en" else "speaker", "") or ""
    ).strip()
    options = list(base)
    if configured and configured not in options:
        options.insert(0, configured)
    if mock:
        return options
    try:
        detected = CosyVoiceClient(cfg, mock=False).list_voices()
        for v in detected:
            if v and v not in options and _voice_lang(v) == lang:
                options.append(v)
    except Exception as exc:
        st.session_state["_voice_probe_error"] = str(exc)
    return options


def _voice_lang(voice: str) -> str:
    en_tokens = ("english", "英文")
    return "en" if any(t in voice.lower() for t in en_tokens) else "zh"


def _local_files_from_ui() -> list[str]:
    uploads = st.file_uploader(
        "上传图片或视频（可多选）",
        type=["png", "jpg", "jpeg", "webp", "bmp", "mp4", "mov", "avi", "mkv", "webm"],
        accept_multiple_files=True,
        key="asset_uploads",
    )
    raw = st.text_input(
        "或者填电脑里的文件路径（多个用分号隔开）",
        key="asset_paths",
        placeholder=r"D:\素材\cat.jpg;D:\素材\dog.mp4",
    )
    files = copy_uploads(uploads, cfg)
    for part in str(raw).split(";"):
        item = part.strip().strip('"')
        if not item:
            continue
        path = Path(item).expanduser()
        if path.is_file():
            files.append(str(path))
        else:
            st.warning(f"找不到文件：{item}")
    if files:
        st.caption(f"已选 {len(files)} 个素材，会自动裁剪成手机竖屏比例。")
    return files


def _topic_fields(item: dict[str, object]) -> tuple[str, str]:
    """从热门选题里提取注入脚本的上下文和素材关键词。"""
    parts: list[str] = []
    for key, label in (("why_hot", "选题依据"), ("hook", "开头钩子")):
        value = str(item.get(key) or "").strip()
        if value:
            parts.append(f"{label}：{value}")
    raw_keywords = item.get("keywords")
    keywords = [
        str(k).strip() for k in (raw_keywords if isinstance(raw_keywords, (list, tuple)) else [])
        if str(k).strip()
    ]
    if keywords:
        parts.append("素材关键词：" + ", ".join(keywords))
    return "；".join(parts), " ".join(keywords)


# ---------------------------------------------------------------- 创作页
def page_create() -> None:
    _hero("今天想做什么视频？", "写一个主题，点一下生成，剩下的交给我们。")

    ctrl = _controller()
    if ctrl.status.state != TaskState.IDLE:
        with st.container(border=True):
            _render_task_panel(ctrl, key_prefix="video")
        return

    context, keywords = "", ""
    topic = ""
    ctype = str(st.session_state.get("gen_content_type") or "talk")
    speaker = str(st.session_state.get("gen_speaker") or cfg.get("cosyvoice", "speaker", "中文女"))

    # ---- 1 主题
    with st.container(border=True):
        _step(1, "先定个主题", "自己想一个，或者让我们帮你找灵感")
        source = st.segmented_control(
            "主题来源", ["✍️ 我自己写", "🔥 推荐选题"],
            default="✍️ 我自己写", key="create_source", label_visibility="collapsed",
        )
        source = source or "✍️ 我自己写"
        if source == "✍️ 我自己写":
            topic = st.text_input(
                "视频主题", key="gen_topic",
                placeholder="比如：猫咪为什么喜欢钻纸箱", label_visibility="collapsed",
            )
        else:
            from offline_client.hot_topics import HotTopicService

            service = HotTopicService(cfg)
            cat = st.text_input(
                "想看哪个方向", value=str(cfg.get("hot", "category", "宠物") or "宠物"),
                key="hot_category", label_visibility="collapsed",
            )
            hot_ctrl = _controller("hot_task_ctrl")
            if st.button(
                "🔍 帮我找热门选题", key="hot_discover", type="primary",
                disabled=hot_ctrl.is_active(), use_container_width=True,
            ):
                if _controller("task_ctrl").is_active():
                    st.error("视频正在生成，请先等它完成。")
                else:
                    ok = hot_ctrl.start(
                        _hot_job, cat or "宠物", topic=cat or "宠物",
                        count=int(cfg.get("hot", "plan_count", 3) or 3),
                        lookback=int(cfg.get("hot", "lookback_days", 7) or 7),
                    )
                    if ok:
                        st.rerun()
            if hot_ctrl.status.state != TaskState.IDLE:
                _render_task_panel(hot_ctrl, result_renderer=_render_hot_result, key_prefix="hot")
            data = st.session_state.get("hot_result")
            if data and str(data.get("category") or "") not in ("", str(cat or "").strip()):
                data = None
            data = data or service.cached(cat)
            if data:
                st.caption(f"{data.get('data_source', '')} · {data.get('generated_at', '')}")
                options = [f"{i}. {t['title']}" for i, t in enumerate(data["topics"], 1)]
                choice = st.selectbox("挑一个", options, key="hot_choice", label_visibility="collapsed")
                item = data["topics"][options.index(choice)]
                topic = str(item.get("title") or "")
                context, keywords = _topic_fields(item)
                st.caption(item.get("description") or "")

    # ---- 2 个性化
    with st.container(border=True):
        _step(2, "简单设置一下", "不懂就保持默认，效果已经很好")
        ctype = st.pills(
            "视频风格", options=list(CONTENT_TYPES.keys()),
            format_func=lambda k: CONTENT_TYPES[k]["label"],
            default=ctype, key="gen_content_type", label_visibility="collapsed",
        ) or "talk"
        plan = resolve_content_type(cfg, override=ctype)
        st.caption(
            f"大约 {plan['recommended']} 秒 · {plan['shots']} 个画面（实际时长以配音为准，不会删改文案）"
        )
        if st.session_state.pop("_voice_probe_error", None):
            st.caption("没连上配音服务，当前显示内置声音；可以到「体检」看看原因。")
        voices = _voice_options(mock=False, lang="zh")
        speaker = st.selectbox(
            "配音声音", voices, key="gen_speaker", label_visibility="collapsed",
        )
        bilingual = st.toggle(
            "顺便做一版英文视频", value=bool(cfg.get("pipeline", "with_english", True)),
            key="gen_bilingual",
        )
        speaker_en = str(cfg.get("cosyvoice", "speaker_en", "English Female") or "English Female")
        if bilingual:
            en_voices = _voice_options(mock=False, lang="en")
            if speaker_en not in en_voices:
                en_voices.insert(0, speaker_en)
            speaker_en = st.selectbox(
                "英文版配音声音", en_voices, key="gen_speaker_en", label_visibility="collapsed",
            )

        mock, force, local_files = False, False, []
        with st.popover("⚙️ 更多设置（一般不用动）"):
            mock = st.checkbox("先看看效果（不调用服务）", value=False)
            force = st.checkbox("重新生成（不使用旧结果）", value=False)
            st.caption("也可以自己提供画面素材：")
            local_files = _local_files_from_ui()

    # ---- 3 生成
    with st.container(border=True):
        _step(3, "开始生成", "生成时请不要动鼠标和豆包窗口")
        ready = bool(topic.strip())
        if st.button(
            "✨ 一键生成视频" if ready else "请先填写主题", key="video_generate",
            type="primary", disabled=not ready, use_container_width=True,
        ):
            if _controller("hot_task_ctrl").is_active():
                st.error("正在找选题，请稍等一下。")
            else:
                started = ctrl.start(
                    _pipeline_job, topic.strip(), mock=mock, force=force,
                    local_files=local_files, context=context, ctype=ctype,
                    keywords=keywords, speaker=speaker, bilingual=bilingual,
                    speaker_en=speaker_en,
                )
                if started:
                    st.rerun()
                else:
                    st.error("已有任务在跑，请先等它完成。")


# ---------------------------------------------------------------- 作品库
def _delete_video(path: Path, cache_dir: Path | None = None) -> None:
    """删除成片、渲染元信息及对应任务目录，避免重新生成时旧缓存让成片复活。"""
    import shutil

    job = cache_dir or video_job_dir(path, cfg)
    meta = path.parent / f".{path.stem}.render.json"
    try:
        path.unlink(missing_ok=True)
        meta.unlink(missing_ok=True)
        if job and Path(job).is_dir():
            shutil.rmtree(job, ignore_errors=True)
    except OSError as exc:
        st.error(f"删除失败：{exc}")


# 作品库「一行多张」：语言槽位按产品规划固定 5 种；同一语言的不同音色、以及未来新增语言，
# 都会自动追加成更多卡片并按 LIB_COLUMNS 换行，界面不用再改。
# 成片命名约定：{标题}[_{语言码}][_{音色}].mp4
#   主题.mp4 / 主题_en.mp4 / 主题_ja.mp4 / 主题_ko.mp4 / 主题_yue.mp4
#   主题_en_female.mp4 / 主题_zh_中文男.mp4（同一语言多个音色并列展示）
LIB_COLUMNS = 5
LIB_LANGS: tuple[tuple[str, str], ...] = (
    ("zh", "中文版"),
    ("en", "英文版"),
    ("ja", "日语版"),
    ("ko", "韩语版"),
    ("yue", "粤语版"),
)
LIB_CODES = {code for code, _ in LIB_LANGS}
LIB_LABELS: dict[str, str] = dict(LIB_LANGS)


def _is_lang_code(text: str) -> bool:
    """已知语言码，或 2~3 位小写 ASCII（给未来新语言留的扩展位）。"""
    return bool(text) and (
        text in LIB_CODES
        or (text.isascii() and text.isalpha() and text.islower() and 2 <= len(text) <= 3)
    )


def _split_lang(stem: str) -> tuple[str, str, str]:
    """把成片名拆成 (作品标题, 语言码, 音色名)。

    从右往左识别：最后一段是语言码 → 无音色；倒数第二段是语言码 → 最后一段是音色。
    中文标题自带下划线、后缀又不是语言码时，整串都算标题，兼容旧产物。
    """
    parts = stem.split("_")
    if len(parts) >= 2 and _is_lang_code(parts[-1]):
        return "_".join(parts[:-1]), parts[-1], ""
    if len(parts) >= 3 and _is_lang_code(parts[-2]):
        return "_".join(parts[:-2]), parts[-2], parts[-1]
    return stem, "zh", ""


def _slot_key(code: str, voice: str) -> str:
    """同一语言多个音色时，给每张卡片一个稳定且唯一的标识。"""
    return f"{code}_{stable_id(voice)[:6]}" if voice else f"{code}_default"


def _lib_card(sid: str, slot: str, label: str, item: tuple[Path, str]) -> None:
    """直接展示视频；语言 / 音色 / 容量与删除按钮在视频下方同一行。"""
    path, voice = item
    size = path.stat().st_size / 1024 / 1024
    st.markdown('<div class="lib-player-mark"></div>', unsafe_allow_html=True)
    st.video(str(path))
    meta = f'<span class="lib-lang">{label}</span>'
    if voice:
        meta += f'<span class="lib-voice-inline">{voice}</span>'
    meta += f'<span class="lib-size">{size:.1f} MB</span>'
    meta_col, del_col = st.columns([3, 1])
    with meta_col:
        st.markdown(f'<div class="lib-meta">{meta}</div>', unsafe_allow_html=True)
    with del_col:
        if st.button("🗑 删除", key=f"del_{slot}_{sid}", use_container_width=True):
            _delete_video(path)
            st.rerun()


def page_library() -> None:
    _hero("我的作品", "所有做好的视频都在这里，点开就能看。")
    out_dir = cfg.path_for("output")
    videos = sorted(
        (p for p in out_dir.glob("*.mp4") if p.stat().st_size > 10_000),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    if not videos:
        st.markdown(
            """<div class="empty-state"><div class="ico">🎬</div>
            <h3>还没有作品</h3><p>去创作页写一个主题，几十秒就能出片。</p></div>""",
            unsafe_allow_html=True,
        )
        if st.button("✨ 去创作第一条", key="empty_to_create", type="primary", use_container_width=True):
            _goto("✨ 创作")
        return

    # title -> 语言码 -> [(成片, 音色)]；同一语言可挂多个音色版本
    pairs: dict[str, dict[str, list[tuple[Path, str]]]] = {}
    for p in videos:
        title, code, voice = _split_lang(p.stem)
        pairs.setdefault(title, {}).setdefault(code, []).append((p, voice))
    ordered = sorted(pairs.items(), key=lambda kv: max(
        p.stat().st_mtime for versions in kv[1].values() for p, _ in versions
    ), reverse=True)

    st.caption(f"共 {len(ordered)} 部作品 · 点标题展开/收起")
    if "lib_open" not in st.session_state:
        st.session_state["lib_open"] = {}
    open_map: dict[str, bool] = st.session_state["lib_open"]

    for title, slots in ordered:
        sid = stable_id(title)
        newest = max(p.stat().st_mtime for versions in slots.values() for p, _ in versions)
        time_text = datetime.fromtimestamp(newest).strftime("%m-%d %H:%M")
        count = sum(len(v) for v in slots.values())
        with st.container(border=True):
            head_l, head_r = st.columns([9, 1])
            is_open = bool(open_map.get(title, True))
            with head_l:
                if st.button(
                    f"{'▾' if is_open else '▸'}   {title}   ·   {time_text}   ·   {count} 个版本",
                    key=f"lib_toggle_{sid}", use_container_width=True,
                ):
                    open_map[title] = not is_open
                    st.rerun()
                st.markdown('<div class="lib-head-mark"></div>', unsafe_allow_html=True)
            with head_r:
                if st.button("🗑", key=f"del_all_{sid}", help="删除整部作品",
                             use_container_width=True):
                    for versions in slots.values():
                        for p, _ in versions:
                            _delete_video(p)
                    st.rerun()

            if not is_open:
                continue

            # 只展示实际存在的版本：有几个显示几个，缺的既不占位也不挤压
            items: list[tuple[str, str, tuple[Path, str]]] = []
            for code, label in LIB_LANGS:
                for p, voice in sorted(slots.get(code, []), key=lambda x: x[0].stat().st_mtime):
                    items.append((_slot_key(code, voice), label, (p, voice)))
            for code, versions in slots.items():
                if code in LIB_CODES:
                    continue
                label = LIB_LABELS.get(code, f"{code.upper()} 版")
                for p, voice in sorted(versions, key=lambda x: x[0].stat().st_mtime):
                    items.append((_slot_key(code, voice), label, (p, voice)))

            # 这一行有几个版本就分几列；超过 LIB_COLUMNS 才换行，末尾不留空列
            for start in range(0, len(items), LIB_COLUMNS):
                row_items = items[start:start + LIB_COLUMNS]
                row = st.columns(len(row_items))
                for i, (slot, label, item) in enumerate(row_items):
                    with row[i]:
                        with st.container(border=True):
                            _lib_card(sid, slot, label, item)


# ---------------------------------------------------------------- 体检页
def page_status() -> None:
    _hero("给电脑做个体检", "绿灯全亮就可以放心生成视频了。")

    import subprocess

    rows: list[tuple[str, bool, str]] = []
    try:
        p = subprocess.run([ffmpeg_exe(), "-version"], capture_output=True, timeout=10)
        rows.append(("画面合成", p.returncode == 0, ffmpeg_exe()))
    except Exception as e:
        rows.append(("画面合成", False, str(e)))
    deps = []
    for mod in ("pyautogui", "pyperclip", "PIL", "streamlit"):
        try:
            __import__(mod)
            deps.append(f"{mod} ✓")
        except ImportError:
            deps.append(f"{mod} ✗")
    rows.append(("操作依赖", all("✓" in x for x in deps), " ".join(deps)))
    from offline_client.doubao import DoubaoDesktop

    exe = DoubaoDesktop.find_executable(cfg)
    wins = DoubaoDesktop.find_windows(cfg)
    rows.append(("豆包客户端", bool(wins), f"已安装={'是' if exe else '否'} · 运行中窗口 {len(wins)} 个"))
    svc = CosyVoiceService(cfg)
    ok, msg = svc.status()
    rows.append(("配音引擎", ok, msg))

    with st.container(border=True):
        for name, healthy, detail in rows:
            st.markdown(
                f"""<div class="status-row">
                  <span class="status-dot {'ok' if healthy else 'bad'}"></span>
                  <span class="status-name">{name}</span>
                  <span class="status-detail">{detail}</span>
                </div>""",
                unsafe_allow_html=True,
            )
        st.caption("绿灯全亮就说明可以正常出片了。")

    with st.container(border=True):
        st.markdown(
            "**配音引擎管理**  \n<span class='caption-note'>生成视频时会自动启动，不用手动开。</span>",
            unsafe_allow_html=True,
        )
        if ok:
            st.success(msg)
            if st.button("⏹ 停止配音引擎", key="svc_stop", use_container_width=True):
                svc.stop()
                st.rerun()
        else:
            c1, c2 = st.columns(2)
            if c1.button("▶️ 立即启动", key="svc_start", type="primary", use_container_width=True):
                with st.spinner("正在启动……"):
                    ok2, msg2 = svc.ensure_started()
                (st.success if ok2 else st.error)(msg2)
                st.rerun()
            if not svc.runtime_ready and c2.button("🧰 初始化环境（仅一次）", key="svc_setup", use_container_width=True):
                box = st.empty()
                text = ""
                for line in svc.setup_environment_stream():
                    text = (text + line)[-6000:]
                    box.code(text)
                st.rerun()

    with st.expander("❓ 遇到问题？常见解决办法"):
        st.markdown("""
- **找不到豆包窗口**：先打开并登录豆包桌面版，生成期间不要动鼠标。
- **配音引擎没准备好**：点上面的「初始化环境」，只需要一次（首次约 2.5GB）。
- **复制 / 下载按钮点不中**：先让豆包生成一条回复和一张图，运行
  `.venv-cosy\\Scripts\\python.exe main.py calibrate-buttons`，按提示把鼠标依次停在
  回复正文、复制按钮、图片中心、下载按钮上；模板会自动保存，之后由视觉定位精确点击。
  校准后仍点不中时，查看 `storage/cache/copy_fail_*.png` 现场截图。
- **只想先看效果**：创作页「更多设置」里勾选「先看看效果」。
""")


# ---------------------------------------------------------------- 设置页
def page_settings() -> None:
    _hero("设置", "一般不用改；改完重启一下软件就生效。")
    with st.container(border=True):
        st.markdown("**当前配置**", unsafe_allow_html=True)
        with st.expander("查看 config.toml", expanded=False):
            st.code(cfg.path.read_text(encoding="utf-8"), language="toml")
        st.caption(f"配置文件：{cfg.path}")
    if st.button("🩺 去体检", key="settings_to_status", use_container_width=True):
        _goto("🩺 体检")


# ---------------------------------------------------------------- 入口
PAGES = {
    "✨ 创作": page_create,
    "🎞️ 作品库": page_library,
    "🩺 体检": page_status,
    "⚙️ 设置": page_settings,
}


def main() -> None:
    _inject_theme()
    pending = st.session_state.pop("pending_nav", "")
    default = pending if pending in MENUS else st.session_state.get("current_nav", MENUS[0])
    nav = st.pills(
        "功能导航", MENUS, default=default, key="main_nav",
        label_visibility="collapsed",
    ) or MENUS[0]
    st.session_state["current_nav"] = nav
    PAGES[nav]()


if __name__ == "__main__":
    main()
