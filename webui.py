"""离线视频客户端 · 产品化界面（Streamlit）。

启动：双击 启动客户端.bat，浏览器自动打开 http://127.0.0.1:8650
设计原则：像手机 App 一样简单——顶部导航、一步一卡、大字大按钮、明亮配色。
"""
from __future__ import annotations

import re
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
from offline_client.assistant import (  # noqa: E402
    friendly_error, localize_prompt, looks_like_en_script,
    looks_like_zh_script, script_prompt,
)
from offline_client.media import copy_uploads, probe_video_seconds  # noqa: E402
from offline_client.pipeline import Pipeline  # noqa: E402
from offline_client.task import ACTIVE_STATES, TaskController, TaskState  # noqa: E402
from offline_client.utils import (  # noqa: E402
    slug, stable_id, suggest_clip_seconds, video_job_dir,
)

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
def _controller(key: str = "task_ctrl") -> TaskController:
    if key not in st.session_state:
        st.session_state[key] = TaskController()
    return st.session_state[key]


def _pipeline_job(
    topic: str, *, controller: TaskController, mock: bool, force: bool,
    local_files: list[str] | None, context: str, ctype: str, keywords: str,
    speaker: str, bilingual: bool, speaker_en: str,
    script_data: dict | None = None, en_data: dict | None = None,
    mode: str = "text", video_targets: list[float] | None = None,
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
        controller=controller, script_data=script_data, en_data=en_data,
        mode=mode, video_targets=video_targets,
    )


# ---------------------------------------------------------------- 结果展示
def _render_result(result) -> None:
    """创作完成后直接跳到作品库，不在创作页停留展示视频。"""
    st.session_state["lib_jumped_job"] = result.job_id
    en_warning = str(result.engine.get("english_warning") or "")
    # 没写英文稿是「这次不做英文版」，不是失败：给一句提示即可，不给补做按钮
    # （补做会复用同一份无英文稿的参数，必然再次失败）。
    en_skipped = str(result.engine.get("english_skipped") or "")
    if en_skipped:
        st.session_state["lib_en_notice"] = en_skipped
    else:
        st.session_state.pop("lib_en_notice", None)
    if result.bilingual and not result.video_en:
        st.session_state["lib_fix_en"] = en_warning or "英文版这次没生成"
    else:
        st.session_state.pop("lib_fix_en", None)
    _goto("🎞️ 作品库")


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


# ---------------------------------------------------------------- 手动桥接节点
def _storyboard_to_data(title: str, lines: list[str], hashtags: str) -> dict:
    """把界面上逐句编辑的文字打包成脚本数据，交给 pipeline 校验并落盘。"""
    shots = [
        {
            "scene": str(i),
            "shot": "中景",
            "description": line,
            "asset_keyword": "",
            "caption": line,
        }
        for i, line in enumerate(lines, 1) if str(line or "").strip()
    ]
    tags = [t.strip() for t in re.split(r"[,\s，]+", hashtags or "") if t.strip()]
    return {
        "title": str(title or "").strip(),
        "script": "".join(lines),
        "storyboard": shots,
        "hashtags": tags,
    }


def _script_node(
    *, topic: str, plan: dict, keywords: str, context: str,
    ctype: str, per_shot_seconds: list[float] | None = None, lang: str = "zh",
):
    """可展开的稿子节点：默认收起显示预览，展开可逐句编辑 / 复制给 AI / 粘回复。"""
    key = "script_data" if lang == "zh" else "en_data"
    state = st.session_state.setdefault(key, {})
    shots_n = int(plan.get("shots") or 6)
    preview = str(state.get("script") or "").strip()
    label = "稿子" if lang == "zh" else "英文稿"
    if st.button(
        ("✏️ " + ("修改" if preview else "写稿")) + f"（{label}）",
        key=f"node_toggle_{lang}", use_container_width=True,
    ):
        st.session_state[f"node_open_{lang}"] = not bool(st.session_state.get(f"node_open_{lang}"))
        st.rerun()
    if preview and not st.session_state.get(f"node_open_{lang}"):
        st.caption(preview[:80] + ("……" if len(preview) > 80 else ""))
    if not st.session_state.get(f"node_open_{lang}"):
        return state or None

    prompt_fn = script_prompt if lang == "zh" else localize_prompt
    if lang == "zh":
        prompt = prompt_fn(
            topic, content_type=str(plan.get("label") or ""), logic=str(plan.get("logic") or ""),
            style=str(plan.get("style") or cfg.get("script", "style", "") or ""),
            duration=int(plan.get("duration") or 50), shots=shots_n,
            context=context, asset_keywords=keywords,
            per_shot_seconds=per_shot_seconds,
        )
    else:
        prompt = prompt_fn(
            state or {}, seconds=int(plan.get("duration") or 50),
            per_shot_seconds=per_shot_seconds,
        )

    with st.expander(
        "给 AI 的话（复制走，用任意 AI 客户端）",
        expanded=bool(cfg.get("manual", "prompt_expanded", False)),
    ):
        # 绑定 key 后 value 只在首次创建生效：主题/时长变了或框被清空时要主动同步，
        # 否则展开后看到的还是旧提示词或空白，没内容可复制
        cur_prompt = str(st.session_state.get(f"prompt_box_{lang}") or "")
        if st.session_state.get(f"_prompt_sig_{lang}") != prompt or not cur_prompt.strip():
            st.session_state[f"prompt_box_{lang}"] = prompt
            st.session_state[f"_prompt_sig_{lang}"] = prompt
        st.text_area("提示词", height=170, key=f"prompt_box_{lang}", label_visibility="collapsed")

    reply = st.text_area(
        "把 AI 的回复粘到这里", height=120, key=f"reply_box_{lang}",
        placeholder="把 AI 回复的全文粘进来，不用删改格式。",
    )
    parse_col, clear_col = st.columns([1, 1])
    if parse_col.button("✅ 用这段回复", key=f"reply_apply_{lang}", type="primary", use_container_width=True):
        if not str(reply or "").strip():
            st.warning("先把回复粘进来再点。")
        else:
            try:
                from offline_client.assistant import extract_json
                validator = (
                    (lambda o: looks_like_zh_script(o)) if lang == "zh"
                    else (lambda o: looks_like_en_script(o))
                )
                data = extract_json(reply, validator=validator)
                st.session_state[key] = data
                # 编辑控件带 key，value 不会覆盖已有状态；这里主动同步，
                # 否则标题和逐句框仍显示旧值（看起来像没拆解）。
                st.session_state[f"edit_title_{lang}"] = str(data.get("title") or topic)
                st.session_state[f"edit_tags_{lang}"] = ", ".join(
                    str(t) for t in (data.get("hashtags") or []) if t
                )
                storyboard = [
                    s for s in (data.get("storyboard") or []) if isinstance(s, dict)
                ]
                for i, shot in enumerate(storyboard[:shots_n]):
                    st.session_state[f"edit_line_{lang}_{i}"] = str(shot.get("caption") or "")
                st.session_state.pop(f"reply_box_{lang}", None)
                st.success("稿子已经收好，可以在下面逐句改。")
                st.rerun()
            except Exception as exc:
                st.warning(friendly_error(exc))
    if clear_col.button("🗑 清掉重写", key=f"reply_clear_{lang}", use_container_width=True):
        st.session_state.pop(key, None)
        st.session_state.pop(f"reply_box_{lang}", None)
        st.session_state.pop(f"edit_title_{lang}", None)
        st.session_state.pop(f"edit_tags_{lang}", None)
        for i in range(shots_n):
            st.session_state.pop(f"edit_line_{lang}_{i}", None)
        st.rerun()

    state = st.session_state.get(key, {}) or {}
    title = st.text_input(
        "标题", value=str(state.get("title") or topic),
        key=f"edit_title_{lang}", label_visibility="visible",
    )
    existing = [
        str(s.get("caption") or "")
        for s in state.get("storyboard", []) if isinstance(s, dict)
    ]
    while len(existing) < shots_n:
        existing.append("")
    # 拍法切换会改变分镜数；清掉超出范围的旧句子，避免切回来时串内容
    for i in range(shots_n, 20):
        st.session_state.pop(f"edit_line_{lang}_{i}", None)
    # 镜头/画面要求从当前稿的分镜取；英文字幕没写时退回中文稿的同一段
    own_shots = [s for s in (state.get("storyboard") or []) if isinstance(s, dict)]
    zh_data = st.session_state.get("script_data") or {}
    zh_shots = [s for s in (zh_data.get("storyboard") or []) if isinstance(s, dict)]
    # 另一语种的稿子（已保存的）用于估算「中英较长者」的画面时长
    other_key = "en_data" if lang == "zh" else "script_data"
    other_data = st.session_state.get(other_key) or {}
    other_shots = [s for s in (other_data.get("storyboard") or []) if isinstance(s, dict)]

    lines: list[str] = []
    for i in range(shots_n):
        line = st.text_area(
            f"第 {i + 1} 句", value=existing[i] if i < len(existing) else "",
            key=f"edit_line_{lang}_{i}", height=68,
        )
        lines.append(line)
        meta = own_shots[i] if i < len(own_shots) else {}
        if not meta and i < len(zh_shots):
            meta = zh_shots[i]
        shot = str(meta.get("shot") or "").strip()
        desc = str(meta.get("description") or "").strip()
        if shot or desc:
            st.caption(" · ".join(x for x in (
                f"镜头：{shot}" if shot else "",
                f"画面：{desc}" if desc else "",
            ) if x))
        other_cap = str(other_shots[i].get("caption") or "") if i < len(other_shots) else ""
        zh_cap, en_cap = (line, other_cap) if lang == "zh" else (other_cap, line)
        hint = suggest_clip_seconds(zh_cap, en_cap)
        if hint:
            st.caption(f"这段画面建议约 {hint:.1f} 秒")
    hashtags = st.text_input(
        "话题标签（逗号隔开）",
        value=", ".join(str(t) for t in state.get("hashtags", []) if t),
        key=f"edit_tags_{lang}",
    )
    if st.button("💾 保存这句稿", key=f"edit_save_{lang}", use_container_width=True):
        st.session_state[key] = _storyboard_to_data(title, lines, hashtags)
        st.session_state[f"node_open_{lang}"] = False
        st.rerun()
    return st.session_state.get(key) or None


def _clip_hints(shots_n: int = 0) -> list[float]:
    """逐句推荐画面时长：按中英字幕较长者估算，没有字幕则为 0。"""
    def _captions(key: str) -> list[str]:
        data = st.session_state.get(key) or {}
        shots = [s for s in (data.get("storyboard") or []) if isinstance(s, dict)]
        return [str(s.get("caption") or "") for s in shots]

    zh = _captions("script_data")
    en = _captions("en_data")
    hints = [
        suggest_clip_seconds(
            zh[i] if i < len(zh) else "",
            en[i] if i < len(en) else "",
        )
        for i in range(max(len(zh), len(en)))
    ]
    while len(hints) < shots_n:
        hints.append(0.0)
    return hints[:shots_n] if shots_n else hints


def _asset_sorter(
    files: list[str], seconds: list[float | None] | None = None,
    recommend: list[float] | None = None,
) -> list[str]:
    """上传后显示缩略图顺序，标注配第 N 句，支持上移/下移。

    seconds 传入时（模式 B）每行还显示该段视频的真实时长；
    recommend 传入时（模式 A）显示该句字幕推荐的画面时长，便于对照。
    """
    if not files:
        return []
    if "asset_order" not in st.session_state:
        st.session_state["asset_order"] = list(files)
    order = [f for f in st.session_state["asset_order"] if f in files]
    for f in files:
        if f not in order:
            order.append(f)
    st.session_state["asset_order"] = order
    sec_map = dict(zip(files, seconds or []))
    recs = recommend or []
    for i, path in enumerate(order):
        c1, c2, c3, c4 = st.columns([2, 5, 1, 1])
        with c1:
            ext = Path(path).suffix.lower()
            if ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
                st.image(path, width=72)
            else:
                st.caption("🎬 视频")
        with c2:
            sec = sec_map.get(path)
            dur = f" · 实际 {sec:.1f} 秒" if sec else ""
            rec = recs[i] if i < len(recs) else 0
            rec_txt = f" · 建议 {rec:.1f} 秒" if rec else ""
            st.markdown(f"**配第 {i + 1} 句**{dur}{rec_txt}")
            st.caption(Path(path).name)
        with c3:
            if i > 0 and st.button("↑", key=f"asset_up_{i}", help="上移"):
                order[i - 1], order[i] = order[i], order[i - 1]
                st.rerun()
        with c4:
            if i < len(order) - 1 and st.button("↓", key=f"asset_down_{i}", help="下移"):
                order[i + 1], order[i] = order[i], order[i + 1]
                st.rerun()
    return order


# ---------------------------------------------------------------- 创作页
def _card_topic(no: int) -> tuple[str, str, str]:
    """节点 1：主题 + 输入框旁的「找点子」辅助按钮。返回 (topic, context, keywords)。"""
    # 选中点子后回填：在 text_input 创建前把标题写进 session_state。
    # 只在「选中的点子变了」时回填，用户随后手改主题不会被覆盖。
    pending = st.session_state.pop("_pending_pick", None)
    data = st.session_state.get("hot_result") or {}
    if pending and st.session_state.get("_last_picked") != pending:
        topics = data.get("topics") or []
        options = [f"{i}. {t['title']}" for i, t in enumerate(topics, 1)]
        if pending in options:
            item = topics[options.index(pending)]
            st.session_state["gen_topic"] = str(item.get("title") or "")
            st.session_state["_last_picked"] = pending
            ctx, kw = _topic_fields(item)
            st.session_state["_picked_context"] = ctx
            st.session_state["_picked_keywords"] = kw
    # 上下文与关键词从选中的点子恢复，rerun 不丢
    context = str(st.session_state.get("_picked_context") or "")
    keywords = str(st.session_state.get("_picked_keywords") or "")
    topic = ""
    with st.container(border=True):
        _step(no, "想做什么视频？", "写一句话就行，不知道写什么就点右边的「找点子」")
        c_topic, c_idea = st.columns([5, 1], vertical_alignment="bottom")
        with c_topic:
            topic = st.text_input(
                "视频主题", key="gen_topic",
                placeholder="比如：猫咪为什么喜欢钻纸箱", label_visibility="collapsed",
            )
        with c_idea:
            with st.popover("💡 找点子", use_container_width=True):
                from offline_client.hot_topics import (
                    CUSTOM_CATEGORY, VIDEO_CATEGORIES, HotTopicService,
                )

                saved_cat = str(cfg.get("hot", "category", "宠物") or "宠物").strip()
                # 配置里的方向在清单内就直接选中，否则落到「自己填」并带出原值
                if "hot_category_select" not in st.session_state:
                    st.session_state["hot_category_select"] = (
                        saved_cat if saved_cat in VIDEO_CATEGORIES else CUSTOM_CATEGORY
                    )
                if "hot_category_custom" not in st.session_state:
                    st.session_state["hot_category_custom"] = (
                        "" if saved_cat in VIDEO_CATEGORIES else saved_cat
                    )
                cat_choice = st.selectbox(
                    "想看哪个方向", list(VIDEO_CATEGORIES) + [CUSTOM_CATEGORY],
                    key="hot_category_select", label_visibility="collapsed",
                )
                if cat_choice == CUSTOM_CATEGORY:
                    cat = st.text_input(
                        "填写想看的方向", key="hot_category_custom",
                        placeholder="比如：露营", label_visibility="collapsed",
                    ).strip()
                    if not cat:
                        st.caption("写下想看的方向，下面的提示词会自动更新。")
                else:
                    cat = str(cat_choice).strip()
                svc = HotTopicService(cfg)
                # 绑定 key 的控件 value 不会自动刷新：方向变了、或框被清空
                # （复制时全选误删）都要主动重新生成，避免展开时无内容可复制
                cur_prompt = str(st.session_state.get("hot_prompt_box") or "")
                if (st.session_state.get("_hot_prompt_cat") != cat
                        or (cat and not cur_prompt.strip())):
                    st.session_state["hot_prompt_box"] = svc.prompt(cat) if cat else ""
                    st.session_state["_hot_prompt_cat"] = cat
                st.text_area(
                    "复制这段给 AI", height=140,
                    key="hot_prompt_box", label_visibility="collapsed",
                )
                st.caption("把上面这段复制到任意 AI 客户端，回复粘到下面。")
                hot_reply = st.text_area(
                    "把 AI 的回复粘到这里", height=100, key="hot_reply_box",
                )
                if st.button(
                    "✅ 用这些点子", key="hot_ingest", use_container_width=True,
                    disabled=not cat,
                ):
                    try:
                        found = svc.ingest(cat, hot_reply)
                        st.session_state["hot_result"] = found
                        st.success(f"收到 {len(found['topics'])} 个点子，在下面挑一个。")
                    except Exception as exc:
                        st.warning(friendly_error(exc))
                data = st.session_state.get("hot_result")
                if data and str(data.get("category") or "") == str(cat or "").strip():
                    options = [f"{i}. {t['title']}" for i, t in enumerate(data["topics"], 1)]
                    choice = st.selectbox(
                        "挑一个", options, key="hot_choice", label_visibility="collapsed",
                    )
                    item = data["topics"][options.index(choice)]
                    st.caption(item.get("description") or "")
                    # 首次出现 / 切换选项都标记回填，下一步渲染时在任何控件创建前应用
                    if st.session_state.get("_last_picked") != choice:
                        st.session_state["_pending_pick"] = choice
                        st.rerun()
    return topic, context, keywords


def _card_media(no: int, *, video_first: bool) -> tuple[list[str], list[float | None] | None]:
    """画面节点：上传 + 缩略图排序。模式 B 额外量出每段视频的真实时长。"""
    with st.container(border=True):
        if video_first:
            _step(no, "上传你的视频", "一段或多段都行；配好音后自动按每句时长切画面")
        else:
            _step(no, "加上画面", "选几张图片或视频，顺序可以调")
        clip_recommend: list[float] = []
        if not video_first:
            # 模式 A：字幕已定，按中英字幕较长者给出每段画面推荐时长
            clip_recommend = _clip_hints()
            hints = [h for h in clip_recommend if h]
            if hints:
                total = sum(hints)
                st.caption(
                    f"按现在的字幕，建议上传 {len(hints)} 段画面："
                    + " / ".join(f"第{i + 1}段约 {h:.1f} 秒" for i, h in enumerate(hints))
                    + f"。合计约 {total:.0f} 秒。时长照每句下方的提示拍就行。"
                )
        files = _local_files_from_ui()
        seconds = probe_video_seconds(files) if video_first else None
        ordered = _asset_sorter(files, seconds, recommend=clip_recommend)
        if ordered and video_first:
            video_seconds = [s for s in (seconds or []) if s]
            if video_seconds:
                total = sum(video_seconds)
                src_txt = (
                    f"共 {len(video_seconds)} 段视频、约 {total:.1f} 秒，会按顺序拼起来。"
                    if len(video_seconds) > 1
                    else f"视频约 {video_seconds[0]:.1f} 秒。"
                )
                st.caption(src_txt + "配好音后按每句时长自动切画面，不用你手动切。")
        elif ordered:
            st.caption(f"已确认 {len(ordered)} 个画面，按这个顺序配到每句话。")
    return ordered, seconds


def _card_script(
    no: int, *, topic: str, context: str, keywords: str,
    video_first: bool, ordered: list[str],
    per_shot: list[float | None] | None,
) -> dict:
    """稿子节点：风格、逐句可编辑脚本、音色、英文开关、更多设置。"""
    out: dict = {}
    with st.container(border=True):
        _step(no, "让 AI 帮你写稿", "不写也行——勾「先看看效果」就能直接出片")
        ctype = str(st.session_state.get("gen_content_type") or "talk")
        ctype = st.pills(
            "视频风格", options=list(CONTENT_TYPES.keys()),
            format_func=lambda k: CONTENT_TYPES[k]["label"],
            default=ctype, key="gen_content_type", label_visibility="collapsed",
        ) or "talk"
        plan = resolve_content_type(cfg, override=ctype)
        if video_first:
            plan = dict(plan)
            # 全是视频（单段或多段）：按拍法分句，把视频总时长均分给每句作字数约束。
            # 多段会先拼成一个长视频源，再按每句旁白真实时长切分，与单段处理一致。
            all_video = (
                bool(ordered) and len(per_shot or []) == len(ordered)
                and all(s and s > 0 for s in (per_shot or []))
            )
            if all_video:
                shots_n = int(plan.get("shots") or 6)
                total_sec = float(sum(per_shot or []))
                per_shot_eff = [round(total_sec / shots_n, 2)] * shots_n
                src_txt = "一段视频" if len(ordered) == 1 else f"{len(ordered)} 段视频拼起来"
                st.caption(
                    f"{src_txt}约 {total_sec:.0f} 秒，按「{plan['label']}」分成 {shots_n} 句，"
                    f"每句约 {total_sec / shots_n:.1f} 秒。照这个长度写旁白就行。"
                )
            else:
                plan["shots"] = len(ordered) if ordered else int(plan.get("shots") or 6)
                per_shot_eff = per_shot
                st.caption(f"{len(ordered)} 个画面配 {plan['shots']} 句话，稿子按画面长短写。")
        else:
            per_shot_eff = per_shot
            st.caption(f"大约 {plan['recommended']} 秒 · {plan['shots']} 个画面")
        script_data = _script_node(
            topic=topic, plan=plan, keywords=keywords, context=context, ctype=ctype,
            per_shot_seconds=per_shot_eff,
        )
        if st.session_state.pop("_voice_probe_error", None):
            st.caption("没连上配音服务，当前显示内置声音；可以到「体检」看看原因。")
        c1, c2 = st.columns(2)
        with c1:
            voices = _voice_options(mock=False, lang="zh")
            speaker = st.selectbox("配音声音", voices, key="gen_speaker", label_visibility="collapsed")
        with c2:
            bilingual = st.toggle(
                "顺便做一版英文视频", value=bool(cfg.get("pipeline", "with_english", True)),
                key="gen_bilingual",
            )
        speaker_en = str(cfg.get("cosyvoice", "speaker_en", "English Female") or "English Female")
        en_data = None
        if bilingual:
            with st.expander("写英文稿（不写就只出中文版）", expanded=False):
                en_data = _script_node(
                    topic=topic, plan=plan, keywords=keywords, context=context,
                    ctype=ctype, lang="en", per_shot_seconds=per_shot_eff,
                )
            if en_data:
                en_voices = _voice_options(mock=False, lang="en")
                if speaker_en not in en_voices:
                    en_voices.insert(0, speaker_en)
                speaker_en = st.selectbox(
                    "英文版配音声音", en_voices, key="gen_speaker_en", label_visibility="collapsed",
                )
        mock, force = False, False
        with st.popover("⚙️ 更多设置（一般不用动）"):
            mock = st.checkbox("先看看效果（不调用服务）", value=False)
            force = st.checkbox("重新生成（不使用旧结果）", value=False)
        out = {
            "ctype": ctype, "script_data": script_data, "speaker": speaker,
            "bilingual": bilingual, "speaker_en": speaker_en, "en_data": en_data,
            "mock": mock, "force": force, "video_targets": per_shot_eff,
        }
    return out


def _card_generate(no: int, *, topic: str, context: str, keywords: str,
                   video_first: bool, ordered: list[str],
                   per_shot: list[float | None] | None, script: dict) -> None:
    with st.container(border=True):
        _step(no, "开始做视频", "字幕自动加好，配音按正常语速")
        ready = bool(topic.strip())
        if st.button(
            "✨ 一键生成视频" if ready else "请先填写主题", key="video_generate",
            type="primary", disabled=not ready, use_container_width=True,
        ):
            # 前置检查：非 mock、界面没稿、任务目录也没有可复用的旧稿时，
            # 直接给提示，不要先拉起语音引擎（1-3 分钟）再在第 1 步失败。
            if not script.get("mock") and not script.get("script_data"):
                jid = f"{stable_id(topic.strip())}_{slug(topic.strip())}"
                if not cfg.path_for("jobs", jid, "script.json").is_file():
                    st.warning(
                        "还没有稿子：点上面「✏️ 写稿（稿子）」，"
                        "把 AI 的回复粘进来并保存后，再生成。"
                    )
                    return
            ctrl = _controller()
            started = ctrl.start(
                _pipeline_job, topic.strip(), mock=bool(script.get("mock")),
                force=bool(script.get("force")),
                local_files=ordered or None, context=context,
                ctype=str(script.get("ctype") or "talk"), keywords=keywords,
                speaker=str(script.get("speaker") or ""),
                bilingual=bool(script.get("bilingual")),
                speaker_en=str(script.get("speaker_en") or ""),
                script_data=script.get("script_data"), en_data=script.get("en_data"),
                mode="video" if video_first else "text",
                video_targets=[s for s in (script.get("video_targets") or []) if s] or None,
            )
            if started:
                st.rerun()
            else:
                st.error("已有任务在跑，请先等它完成。")


def page_create() -> None:
    _hero("今天想做什么视频？", "写一个主题，点一下生成，剩下的交给我们。")

    ctrl = _controller()
    # 已完成的作品已经跳到作品库展示；用户切回创作页时直接给表单，
    # 不能再走完成态，否则会被 _render_result 反复弹回作品库。
    # 控制器状态保留，作品库里的「补做英文版」仍可 rerun 复用上次参数。
    completed_result = ctrl.status.result
    # 控制器 status.job_id 是调用方可选传入的字段，正常 WebUI 任务并未传它；
    # 必须以实际结果 Result.job_id 判断是否已展示，否则用户切回创作页会被
    # 完成态再次触发 _render_result，瞬间弹回作品库，表现为“界面不响应”。
    redirected = (
        ctrl.status.state == TaskState.COMPLETED
        and completed_result is not None
        and st.session_state.get("lib_jumped_job") == completed_result.job_id
    )
    if ctrl.status.state != TaskState.IDLE and not redirected:
        with st.container(border=True):
            _render_task_panel(ctrl, key_prefix="video")
        return

    # ---- 模式切换：A 我有一句话（配音定节奏）/ B 我有视频配旁白（视频定节奏）
    mode = st.segmented_control(
        "做法", ["我有一句话", "我有视频配旁白"],
        default="我有一句话", key="create_mode",
    ) or "我有一句话"
    video_first = mode == "我有视频配旁白"

    # 四步流程按模式排序：A 主题→稿子→画面；B 视频→主题→稿子
    if video_first:
        ordered, per_shot = _card_media(1, video_first=True)
        topic, context, keywords = _card_topic(2)
        script = _card_script(
            3, topic=topic, context=context, keywords=keywords,
            video_first=True, ordered=ordered, per_shot=per_shot,
        )
        _card_generate(4, topic=topic, context=context, keywords=keywords,
                       video_first=True, ordered=ordered, per_shot=per_shot,
                       script=script)
    else:
        topic, context, keywords = _card_topic(1)
        script = _card_script(
            2, topic=topic, context=context, keywords=keywords,
            video_first=False, ordered=[], per_shot=None,
        )
        ordered, _ = _card_media(3, video_first=False)
        _card_generate(4, topic=topic, context=context, keywords=keywords,
                       video_first=False, ordered=ordered, per_shot=None,
                       script=script)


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
    # 没写英文稿导致的「只做中文版」：一句轻提示，不给补做按钮（补做无用）
    en_notice = st.session_state.pop("lib_en_notice", "")
    if en_notice:
        st.caption(en_notice)
    # 创作完成后直接跳到这里；英文版真失败时，补做入口保留在本页顶部
    fix_warning = st.session_state.get("lib_fix_en", "")
    if fix_warning:
        st.markdown(
            '<div class="card" style="border-color:#E4CBAE;background:#FBF4E6">'
            '<b style="color:#9A6338">⚠️ 英文版这次没生成</b><br>'
            '中文版已经做好了。点下面的按钮只补做英文版，'
            '中文脚本、素材和配音都会自动复用，不用重新等一遍。</div>',
            unsafe_allow_html=True,
        )
        st.caption(f"原因：{fix_warning}")
        if st.button(
            "🔁 补做英文版", key="result_fix_en",
            type="primary", use_container_width=True,
        ):
            st.session_state.pop("lib_fix_en", None)
            if _controller().rerun():
                _goto("✨ 创作")
            else:
                st.error("现在没法重跑，请先等当前任务结束。")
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
    for mod in ("PIL", "streamlit"):
        try:
            __import__(mod)
            deps.append(f"{mod} ✓")
        except ImportError:
            deps.append(f"{mod} ✗")
    rows.append(("基础依赖", all("✓" in x for x in deps), " ".join(deps)))
    rows.append(("AI 客户端", True, "任意 AI 客户端都可以；在创作页复制提示词、粘贴回复"))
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
            if not (svc.runtime_ready and svc.models_ready) and c2.button("🧰 初始化环境（仅一次）", key="svc_setup", use_container_width=True):
                box = st.empty()
                text = ""
                for line in svc.setup_environment_stream():
                    text = (text + line)[-6000:]
                    box.code(text)
                st.rerun()

    with st.expander("❓ 遇到问题？常见解决办法"):
        st.markdown("""
- **AI 回复没认出来**：把 AI 回复的正文完整复制（从第一个字到最后），不要连输入框里的内容一起复制；
  多段对话时只粘最后那次回复。
- **稿子和主题对不上**：让 AI 严格按「给 AI 的话」重写一次，再整段粘回来。
- **配音引擎没准备好**：点上面的「初始化环境」，只需要一次：自动安装推理环境（约 2.5GB）
  并从 ModelScope 下载语音模型（约 10GB），全程无需手动操作，中断后可重复点击续传。
- **画面顺序不对**：创作页「画面 / 上传视频」一步的缩略图下面有上移 / 下移按钮，调好再点生成。
- **只想先看效果**：创作页「更多设置」里勾选「先看看效果」，不调用语音服务也能跑通。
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
    if pending in MENUS:
        # st.pills 绑了 key="main_nav"，必须在创建 widget 前清掉旧值，default 才生效；
        # 运行时直接赋值该 key 会被 Streamlit 拒绝。
        st.session_state.pop("main_nav", None)
    default = pending if pending in MENUS else st.session_state.get("current_nav", MENUS[0])
    nav = st.pills(
        "功能导航", MENUS, default=default, key="main_nav",
        label_visibility="collapsed",
    ) or MENUS[0]
    st.session_state["current_nav"] = nav
    PAGES[nav]()


if __name__ == "__main__":
    main()
