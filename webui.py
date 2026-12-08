"""离线视频客户端 · 产品化界面（Streamlit）。

启动：双击 启动客户端.bat，浏览器自动打开 http://127.0.0.1:8650
设计原则：像手机 App 一样简单——顶部导航、一步一卡、大字大按钮、明亮配色。
"""
from __future__ import annotations

import json
import math
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import streamlit as st
from streamlit.components.v1 import declare_component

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
    cleanup_storage, dir_size, slug, stable_id, suggest_clip_seconds, video_job_dir,
)

st.set_page_config(
    page_title="小视频工厂", page_icon="🎬", layout="centered",
    initial_sidebar_state="collapsed",
)
cfg = Config()
cfg.ensure_dirs()

MENUS = ["✨ 创作", "🎞️ 作品库", "🩺 体检", "⚙️ 设置"]

# 作品库虚拟列表：组件内只挂可视区的行，数据按批下发，作品再多也不卡
_LIBRARY_LIST = declare_component(
    "library_list", path=str(ROOT / "components" / "library_list")
)

# ---------------------------------------------------------------- 主题样式
from webui_style import APP_CSS  # noqa: E402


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
    bgm: str = "", bgm_volume: float | None = None, video_size: str = "",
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
        mode=mode, video_targets=video_targets, bgm=bgm, bgm_volume=bgm_volume,
        video_size=video_size,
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
    if c1.button("⏸ 先停一停", key=f"{key_prefix}_stop", width="stretch"):
        ctrl.stop()
    if c2.button("⏹ 取消任务", key=f"{key_prefix}_cancel", width="stretch"):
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
        if c1.button("▶️ 继续做完", key=f"{key_prefix}_resume", type="primary", width="stretch"):
            ctrl.resume()
            st.rerun()
        if c2.button("🗑 放弃", key=f"{key_prefix}_discard", width="stretch"):
            ctrl.reset()
            st.rerun()
    elif s.state == TaskState.FAILED:
        st.error(f"这一步出了点问题（第 {s.failed_step}/{s.total_steps} 步）：{s.error}")
        c1, c2 = st.columns(2)
        if c1.button("🔄 再试一次", key=f"{key_prefix}_retry", type="primary", width="stretch"):
            ctrl.retry()
            st.rerun()
        if c2.button("🗑 放弃", key=f"{key_prefix}_discard_failed", width="stretch"):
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
        key=f"node_toggle_{lang}", width="stretch",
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
    if parse_col.button("✅ 用这段回复", key=f"reply_apply_{lang}", type="primary", width="stretch"):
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
    if clear_col.button("🗑 清掉重写", key=f"reply_clear_{lang}", width="stretch"):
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
    if st.button("💾 保存这句稿", key=f"edit_save_{lang}", width="stretch"):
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
            with st.popover("💡 找点子", width="stretch"):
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
                    "✅ 用这些点子", key="hot_ingest", width="stretch",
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
        # 输出尺寸：任务级覆盖 [video].width/height，换尺寸自动重新合成
        size_opts = {"竖屏 9:16": "9:16", "方屏 1:1": "1:1", "横屏 16:9": "16:9"}
        cur_w = int(cfg.get("video", "width", 1080) or 1080)
        cur_h = int(cfg.get("video", "height", 1920) or 1920)
        ratio = cur_w / max(1, cur_h)
        default_size = (
            "方屏 1:1" if 0.9 < ratio < 1.1
            else "竖屏 9:16" if ratio < 1 else "横屏 16:9"
        )
        size_label = st.pills(
            "输出尺寸", options=list(size_opts), default=default_size,
            key="gen_video_size",
            help="竖屏适合抖音/视频号，横屏适合 B 站，方屏适合公众号",
        ) or default_size
        # BGM：上传入口 + 烧录开关 + 音量滑块；比成片短自动循环补齐、长自动剪裁
        st.file_uploader(
            "背景音乐（可选）", type=["mp3", "wav", "m4a", "aac", "flac", "ogg"],
            key="gen_bgm_file",
            help="比成片短会自动循环补齐，比成片长会自动剪裁",
        )
        c3, c4 = st.columns([1, 2])
        with c3:
            bgm_on = st.toggle("烧录背景音乐", value=True, key="gen_bgm_on")
        with c4:
            bgm_pct = st.slider(
                "背景音乐音量", min_value=0, max_value=100, step=5,
                value=int(round(float(cfg.get("bgm", "volume", 0.25) or 0.25) * 100)),
                key="gen_bgm_volume", disabled=not bgm_on,
                help="人声为主、音乐为辅：0=没有音乐，100=和人声一样响（一般 10-40）",
            )
        mock, force = False, False
        with st.popover("⚙️ 更多设置（一般不用动）"):
            mock = st.checkbox("先看看效果（不调用服务）", value=False)
            force = st.checkbox("重新生成（不使用旧结果）", value=False)
        out = {
            "ctype": ctype, "script_data": script_data, "speaker": speaker,
            "bilingual": bilingual, "speaker_en": speaker_en, "en_data": en_data,
            "mock": mock, "force": force, "video_targets": per_shot_eff,
            "bgm_on": bgm_on, "bgm_volume": bgm_pct / 100.0,
            "video_size": size_opts.get(str(size_label), ""),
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
            type="primary", disabled=not ready, width="stretch",
        ):
            # 前置检查：非 mock、界面没稿、任务目录也没有可复用的旧稿时，
            # 直接给提示，不要先拉起语音引擎（1-3 分钟）再在第 1 步失败。
            jid = f"{stable_id(topic.strip())}_{slug(topic.strip())}"
            if not script.get("mock") and not script.get("script_data"):
                if not cfg.path_for("jobs", jid, "script.json").is_file():
                    st.warning(
                        "还没有稿子：点上面「✏️ 写稿（稿子）」，"
                        "把 AI 的回复粘进来并保存后，再生成。"
                    )
                    return
            # BGM 落盘到任务目录：开关关了或没上传就不烧录
            bgm = ""
            if script.get("bgm_on"):
                up = st.session_state.get("gen_bgm_file")
                if up is not None:
                    ext = Path(str(getattr(up, "name", "") or "")).suffix.lower() or ".mp3"
                    dest = cfg.path_for("jobs", jid, f"bgm{ext}")
                    try:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(up.getbuffer())
                        bgm = str(dest)
                    except Exception as exc:
                        st.warning(f"BGM 保存失败，这次不配乐：{exc}")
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
                bgm=bgm, bgm_volume=float(script.get("bgm_volume", 0.25)),
                video_size=str(script.get("video_size") or ""),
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
# 都会自动追加成更多卡片并按方向换行（竖/方 4 列、横 3 列），界面不用再改。
# 成片命名约定：{标题}[_{语言码}][_{音色}].mp4
#   主题.mp4 / 主题_en.mp4 / 主题_ja.mp4 / 主题_ko.mp4 / 主题_yue.mp4
#   主题_en_female.mp4 / 主题_zh_中文男.mp4（同一语言多个音色并列展示）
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


# 同一作品导出多种尺寸时，文件名常带 _9x16 / _16x9 这样的尺寸后缀；
# 它只是同一作品的另一份成片，算进标题会把一部作品拆成好几行。
_SIZE_SUFFIX = re.compile(r"^\d{1,2}x\d{1,2}$", re.I)


def _split_lang(stem: str) -> tuple[str, str, str]:
    """把成片名拆成 (作品标题, 语言码, 音色名)。

    从右往左识别：最后一段是语言码 → 无音色；倒数第二段是语言码 → 最后一段是音色。
    标题里的尺寸后缀会被剥掉；中文标题自带下划线、后缀又不是语言码时，整串都算标题。
    """
    parts = stem.split("_")
    if len(parts) >= 2 and _is_lang_code(parts[-1]):
        title, code, voice = "_".join(parts[:-1]), parts[-1], ""
    elif len(parts) >= 3 and _is_lang_code(parts[-2]):
        title, code, voice = "_".join(parts[:-2]), parts[-2], parts[-1]
    else:
        title, code, voice = "_".join(parts), "zh", ""
    bits = title.split("_")
    while len(bits) > 1 and _SIZE_SUFFIX.match(bits[-1]):
        bits.pop()
    return "_".join(bits), code, voice


# 成片尺寸档：列表按真实宽高回显对应的尺寸按钮，弹窗再按同一比例调整播放器。
LIB_RATIOS: tuple[str, ...] = ("9:16", "16:9", "3:4", "4:3", "1:1")
_RATIO_VALUE = {"9:16": 9 / 16, "16:9": 16 / 9, "3:4": 3 / 4, "4:3": 4 / 3, "1:1": 1.0}
LIB_PAGE = 60        # 虚拟列表每批下发的作品数：滚到底部自动加载下一批
LIB_ROW_H = 52       # 行高必须与组件里的 ROW_H 一致，虚拟滚动靠它算窗口


def _mp4_boxes(f, start: int, end: int):
    """遍历 MP4 box（只读 box 头，不读 mdat 内容），用于毫秒级拿宽高。"""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        head = f.read(8)
        if len(head) < 8:
            return
        size = int.from_bytes(head[:4], "big")
        kind = head[4:8]
        header = 8
        if size == 1:                      # 64 位扩展长度
            ext = f.read(8)
            if len(ext) < 8:
                return
            size = int.from_bytes(ext, "big")
            header = 16
        elif size == 0:                    # 一直延伸到最后
            size = end - pos
        if size < header:
            return
        yield kind, pos + header, min(pos + size, end)
        pos += size


def _fast_video_meta(path: Path) -> tuple[int, int, float]:
    """直接读 moov/tkhd/mvhd 拿宽高与时长；读不到交给 ffmpeg 兜底。

    作品库一次要判断几十上百个成片的尺寸，逐个调 ffmpeg -i 会让列表首屏变慢，
    这里只读文件头几 KB，通常 1ms 以内。
    """
    try:
        total = path.stat().st_size
        with open(path, "rb") as f:
            for kind, body, end in _mp4_boxes(f, 0, total):
                if kind != b"moov":
                    continue
                w = h = 0
                dur = 0.0
                for sub, sbody, send in _mp4_boxes(f, body, end):
                    if sub == b"mvhd":
                        f.seek(sbody)
                        buf = f.read(min(32, send - sbody))
                        if not buf:
                            continue
                        if buf[0] == 1 and len(buf) >= 32:
                            scale = int.from_bytes(buf[20:24], "big")
                            ticks = int.from_bytes(buf[24:32], "big")
                        elif len(buf) >= 20:
                            scale = int.from_bytes(buf[12:16], "big")
                            ticks = int.from_bytes(buf[16:20], "big")
                        else:
                            scale = ticks = 0
                        dur = ticks / scale if scale else 0.0
                    elif sub == b"trak":
                        for leaf, lbody, lend in _mp4_boxes(f, sbody, send):
                            if leaf != b"tkhd":
                                continue
                            f.seek(lbody)
                            buf = f.read(min(120, lend - lbody))
                            if not buf:
                                continue
                            # width/height 在 box 内偏移 84/88（v0）、96/100（v1），
                            # 这里读的是 body（去掉 8 字节头），所以各减 8
                            off = 88 if buf[0] == 1 else 76
                            if len(buf) >= off + 8:
                                w = int.from_bytes(buf[off:off + 4], "big") >> 16
                                h = int.from_bytes(buf[off + 4:off + 8], "big") >> 16
                            if w and h:
                                break
                if w and h:
                    return w, h, dur
    except (OSError, ValueError):
        pass
    return 0, 0, 0.0


def _video_ratio(path: Path) -> tuple[str, float, int, int]:
    """(尺寸档, 时长秒, 宽, 高)：按成片真实宽高归到最近的尺寸档。"""
    w, h, dur = _fast_video_meta(path)
    if not (w and h):
        try:
            from offline_client import compose as _compose

            w, h, dur = _compose._probe_size(path)
        except Exception:
            w = h = 0
            dur = 0.0
    if not w or not h:
        return "16:9", dur, 0, 0
    r = w / h
    label = min(LIB_RATIOS, key=lambda k: abs(math.log(r / _RATIO_VALUE[k])))
    return label, dur, w, h


def _fmt_duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds or 0)))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _ratio_direction(value: float) -> int:
    """-1 竖 / 0 方 / 1 横，用于「没有该尺寸时挑最接近的一份」。"""
    if abs(value - 1) < 0.05:
        return 0
    return -1 if value < 1 else 1


def _build_library_row(title: str, slots: dict[str, list[tuple[Path, str]]]) -> dict:
    """一部作品一行：按成片真实尺寸归类；同语言同音色同尺寸只留最新一份。"""
    versions: dict[tuple[str, str], dict] = {}
    paths: list[Path] = []
    newest = 0.0
    total = 0
    longest = 0.0
    for code, items in slots.items():
        for path, voice in items:
            try:
                stat = path.stat()
            except OSError:
                continue
            ratio, dur, w, h = _video_ratio(path)
            paths.append(path)
            newest = max(newest, stat.st_mtime)
            total += stat.st_size
            longest = max(longest, dur)
            bucket = versions.setdefault(
                (code, voice), {"code": code, "voice": voice, "files": {}}
            )
            old = bucket["files"].get(ratio)
            if old is None or old["mtime"] <= stat.st_mtime:
                bucket["files"][ratio] = {
                    "path": path, "ratio": ratio, "w": w, "h": h,
                    "seconds": dur, "mb": stat.st_size / 1048576,
                    "mtime": stat.st_mtime,
                }

    order = {code: i for i, (code, _) in enumerate(LIB_LANGS)}
    ordered_versions = sorted(
        versions.values(),
        key=lambda v: (order.get(v["code"], len(order)), v["code"], v["voice"]),
    )
    for v in ordered_versions:
        base = LIB_LABELS.get(v["code"], f"{v['code'].upper()} 版")
        v["label"] = f"{base} · {v['voice']}" if v["voice"] else base
        v["key"] = f"{v['code']}|{v['voice']}"
    ratios = [r for r in LIB_RATIOS if any(r in v["files"] for v in ordered_versions)]
    return {
        "id": stable_id(title),
        "title": title,
        "duration": _fmt_duration(longest),
        "size": f"{total / 1048576:.1f} MB",
        "date": datetime.fromtimestamp(newest).strftime("%m-%d %H:%M"),
        "ratios": ratios,
        "versions": ordered_versions,
        "paths": paths,
        "mtime": newest,
    }


def _public_rows(rows: list[dict]) -> list[dict]:
    """只把列表要显示的轻量字段发给前端组件，播放路径和版本明细留在 Python 侧。"""
    fields = ("id", "title", "duration", "size", "date", "ratios")
    return [{k: r[k] for k in fields} for r in rows]


def _group_videos(videos: list[Path]) -> list[tuple[str, dict]]:
    """按作品标题聚合成片，最新的作品排前面。"""
    pairs: dict[str, dict[str, list[tuple[Path, str]]]] = {}
    for p in videos:
        title, code, voice = _split_lang(p.stem)
        pairs.setdefault(title, {}).setdefault(code, []).append((p, voice))
    return sorted(
        pairs.items(),
        key=lambda kv: max(p.stat().st_mtime for vs in kv[1].values() for p, _ in vs),
        reverse=True,
    )


def _pick_version_file(version: dict, ratio: str) -> tuple[dict, bool]:
    """该版本下找对应尺寸的成片；没有就挑同方向、比例最接近的一份。"""
    files = version.get("files") or {}
    if ratio in files:
        return files[ratio], True
    if not files:
        return {}, False
    target = _RATIO_VALUE.get(ratio, 16 / 9)

    def closeness(key: str) -> tuple[int, float]:
        value = _RATIO_VALUE.get(key, 1.0)
        return (
            0 if _ratio_direction(value) == _ratio_direction(target) else 1,
            abs(math.log(value / target)),
        )

    best = min(files, key=closeness)
    return files[best], False


@st.dialog(
    "作品预览", width="large",
    on_dismiss=lambda: st.session_state.pop("lib_dialog", None),
)
def _preview_dialog() -> None:
    """按列表点进来的尺寸回显播放器；上方可切换版本（中文版 / 英文版 / …）。"""
    ctx = st.session_state.get("lib_dialog") or {}
    row = (st.session_state.get("lib_index") or {}).get(str(ctx.get("id") or ""))
    if not row:
        st.write("这个作品已经不在了。")
        return
    versions = row.get("versions") or []
    if not versions:
        st.write("这个作品没有可播放的成片。")
        return
    labels = [v["label"] for v in versions]
    pick_key = f"lib_dlg_ver_{row['id']}"
    remembered = st.session_state.get(pick_key)
    default = remembered if remembered in labels else labels[0]
    choice = st.pills(
        "版本", labels, default=default, key=pick_key,
        label_visibility="collapsed",
    ) or labels[0]
    version = next((v for v in versions if v["label"] == choice), versions[0])

    ratio = str(ctx.get("ratio") or "")
    if ratio not in (row.get("ratios") or []):
        ratio = (row.get("ratios") or ["16:9"])[0]
    info, exact = _pick_version_file(version, ratio)
    # 弹窗按「实际要播的这份成片」的尺寸适配：切到没有该尺寸的版本时，
    # 回退到最接近的一份，弹窗和播放器也跟着变成那份的真实比例。
    view = str((info or {}).get("ratio") or ratio)
    # 预览要大：播放器按「视口高度 − 弹窗头部/切换行/说明等固定占位」等比放大，
    # 面板宽度再按播放器实际占位反推并压掉内边距——播放器基本贴满弹窗，
    # 既没有小窗配小播放器的大片留白，也不会超出视口被裁切。
    rv = _RATIO_VALUE.get(view, 16 / 9)
    # 标题已隐藏，顶部只剩「版本行 + 说明」，播放器可基本吃满视口
    video_h = "calc(94vh - 90px)"
    # 余量只留内容区左右 padding（12×2），面板与播放器基本无缝
    panel_w = f"min(96vw,calc((94vh - 90px) * {rv:.4f} + 24px))"
    # 播放器跟着视频尺寸走：竖屏收窄居中、横屏铺满，弹窗宽度也按比例调。
    # 整段 HTML 必须顶格写，markdown 会把缩进 4 空格的行当代码块原样吐出来。
    st.markdown(
        "<style>"
        # 注意：stDialog 本身就是全屏 fixed 定位容器（flex 居中靠它撑满视口），
        # 宽度只能压给它的直接子层（面板），绝不能连 stDialog 一起限宽——
        # 否则整个容器缩到弹窗宽并贴住屏幕左上，居中失效、播放器被视口裁切。
        # Streamlit 面板自带 min-width:320 和外挂 margin:16，不解除的话竖屏
        # 面板顶不回公式宽度，播放器两侧各留 ~60px 死白。
        '[data-testid="stDialog"]:has(.lib-preview-shell) > div{'
        f"max-width:{panel_w} !important;"
        "min-width:0 !important;margin:0 auto !important;"
        "}"
        # 严格参考示意图：不要「作品预览」标题。标题是 section 直接子元素 h2
        # （关闭钮是兄弟 button，不受影响），整块隐藏。
        '[data-testid="stDialog"]:has(.lib-preview-shell) > div > section > h2{'
        "display:none !important;"
        "}"
        # 隐藏标题后，关闭钮仍沿用「有标题」时的定位，会与版本行错位、
        # 压到面板圆角上。这里统一钉到面板右上角，并使其垂直中心
        # 与版本行（内容区上内边距 10 + 标签高 30 → 中心 25）对齐。
        '[data-testid="stDialog"]:has(.lib-preview-shell) > div > section > button{'
        "position:absolute !important;top:26px !important;right:10px !important;"
        "z-index:3 !important;margin:0 !important;"
        "}"
        '[data-testid="stDialog"]:has(.lib-preview-shell) > div > section > div{'
        "padding:10px 10px 8px !important;"
        "}"
        # 版本行与播放器紧凑：去掉标签行默认上下边距
        '[data-testid="stDialog"]:has(.lib-preview-shell) [data-testid="stButtonGroup"]{'
        "margin:0 !important;"
        "}"
        # 内容块之间不再留默认大间距，版本行紧贴播放器
        '[data-testid="stDialog"]:has(.lib-preview-shell) [data-testid="stVerticalBlock"]{'
        "gap:.35rem !important; margin-top: 5px;"
        "}"
        '[data-testid="stDialog"]:has(.lib-preview-shell) video{'
        "display:block;margin:0 auto !important;"
        f"max-width:100% !important;max-height:{video_h} !important;"
        "width:auto !important;height:auto !important;"
        "object-fit:contain !important;border-radius:14px;"
        "background:#EFF3E2;box-shadow:0 6px 18px rgba(80,105,50,.14);"
        "}"
        ".lib-preview-shell{display:none;}"
        "</style>"
        f'<div class="lib-preview-shell" data-ratio="{view}"></div>',
        unsafe_allow_html=True,
    )
    if not info:
        st.warning("这个版本还没有成片。")
        return
    st.video(str(info["path"]))
    detail = (
        f'{view} · {info["w"]}×{info["h"]} · '
        f'{_fmt_duration(info["seconds"])} · {info["mb"]:.1f} MB'
    )
    if exact:
        st.caption(detail)
    else:
        st.caption(f"这个版本没有 {ratio} 的成片，先按实际尺寸显示：{detail}")


@st.dialog(
    "删除作品",
    on_dismiss=lambda: st.session_state.pop("lib_delete", None),
)
def _delete_dialog() -> None:
    import html as _html

    ctx = st.session_state.get("lib_delete") or {}
    row = (st.session_state.get("lib_index") or {}).get(str(ctx.get("id") or ""))
    if not row:
        st.write("这部作品已经不在了。")
        return
    count = len(row.get("paths") or [])
    st.markdown(
        f"确定删除 <b>{_html.escape(str(row['title']))}</b> 吗？"
        f"连同它的 {count} 个版本一起删掉，无法恢复。",
        unsafe_allow_html=True,
    )
    c1, c2 = st.columns(2)
    if c1.button("再想想", key="lib_del_cancel", width="stretch"):
        st.session_state.pop("lib_delete", None)
        st.rerun()
    if c2.button("确认删除", key="lib_del_ok", type="primary", width="stretch"):
        for path in row.get("paths") or []:
            _delete_video(path)
        st.session_state.pop("lib_delete", None)
        st.session_state["lib_notice"] = f"已删除《{row['title']}》"
        st.rerun()


def _handle_library_event(evt, limit: int, total: int) -> None:
    """处理虚拟列表回传的事件：滚动加载下一批 / 打开预览 / 删除。

    组件每次点击都带新的 nonce，同一次点击在后续 rerun 里不会重复执行。
    """
    if not isinstance(evt, dict):
        return
    kind = str(evt.get("kind") or "")
    nonce = str(evt.get("nonce") or "")
    if kind not in {"open", "delete", "more"} or not nonce:
        return
    if nonce == st.session_state.get("lib_last_evt"):
        return
    st.session_state["lib_last_evt"] = nonce
    if kind == "more":
        if limit < total:
            st.session_state["lib_limit"] = min(total, limit + LIB_PAGE)
            st.rerun()
        return
    row = (st.session_state.get("lib_index") or {}).get(str(evt.get("id") or ""))
    if not row:
        return
    if kind == "delete":
        st.session_state.pop("lib_dialog", None)
        st.session_state["lib_delete"] = {"id": row["id"]}
        return
    ratio = str(evt.get("ratio") or "")
    if ratio not in (row.get("ratios") or []):
        ratio = (row.get("ratios") or ["16:9"])[0]
    st.session_state.pop("lib_delete", None)
    st.session_state["lib_dialog"] = {"id": row["id"], "ratio": ratio}


def page_library() -> None:
    _hero("我的作品", "所有做好的视频都在这里，点尺寸就能看。")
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
            type="primary", width="stretch",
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
        if st.button("✨ 去创作第一条", key="empty_to_create", type="primary", width="stretch"):
            _goto("✨ 创作")
        return

    ordered = _group_videos(videos)
    limit = int(st.session_state.get("lib_limit") or LIB_PAGE)
    limit = max(LIB_PAGE, min(limit, len(ordered)))
    # 只构建已加载批次的明细：每个文件都要读尺寸，分批才能保证数据量大时首屏不卡
    rows = [_build_library_row(title, slots) for title, slots in ordered[:limit]]
    st.session_state["lib_index"] = {r["id"]: r for r in rows}

    notice = st.session_state.pop("lib_notice", "")
    if notice:
        st.toast(notice)

    hint = f"共 {len(ordered)} 部作品 · 点尺寸按钮预览，弹窗里可切换版本"
    if len(rows) < len(ordered):
        hint += f" · 已加载 {len(rows)} 部，继续下滑自动加载"
    st.caption(hint)

    # 虚拟列表：组件内部只挂可视区的行，滚到接近底部再回传 more 取下一批
    evt = _LIBRARY_LIST(
        rows_json=json.dumps(_public_rows(rows), ensure_ascii=False),
        total=len(ordered),
        row_height=LIB_ROW_H,
        height=min(560, 40 + LIB_ROW_H * max(1, min(len(rows), 8))),
        epoch=str(time.time_ns()),
        key="lib_virtual_list",
        default=None,
    )
    _handle_library_event(evt, limit, len(ordered))

    # 弹窗只在事件触发的这次运行里打开；弹窗内切版本走 fragment，不会重跑整页
    if st.session_state.get("lib_dialog"):
        _preview_dialog()
    elif st.session_state.get("lib_delete"):
        _delete_dialog()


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
            if st.button("⏹ 停止配音引擎", key="svc_stop", width="stretch"):
                svc.stop()
                st.rerun()
        else:
            c1, c2 = st.columns(2)
            if c1.button("▶️ 立即启动", key="svc_start", type="primary", width="stretch"):
                with st.spinner("正在启动……"):
                    ok2, msg2 = svc.ensure_started()
                (st.success if ok2 else st.error)(msg2)
                st.rerun()
            if not (svc.runtime_ready and svc.models_ready) and c2.button("🧰 初始化环境（仅一次）", key="svc_setup", width="stretch"):
                box = st.empty()
                text = ""
                for line in svc.setup_environment_stream():
                    text = (text + line)[-6000:]
                    box.code(text)
                st.rerun()

    with st.container(border=True):
        st.markdown(
            "**存储空间**  \n<span class='caption-note'>只清理可再生成的东西：切片段、clip 缓存、"
            "失败任务目录、没被引用的素材；成片和你写好的稿子不会被删。</span>",
            unsafe_allow_html=True,
        )
        parts = {name: dir_size(cfg.path_for(name)) for name in ("output", "jobs", "assets", "cache")}
        st.caption(" · ".join(
            f"{label} {parts[name] / 1048576:.1f} MB"
            for name, label in (
                ("output", "成片"), ("jobs", "任务缓存"),
                ("assets", "素材"), ("cache", "渲染缓存"),
            )
        ))
        if st.button("🧹 清理可再生成的缓存", key="storage_clean", width="stretch"):
            st.session_state["_storage_cleaned"] = cleanup_storage(cfg)
            st.rerun()
        rep = st.session_state.pop("_storage_cleaned", None)
        if rep:
            freed = (rep["freed_cache"] + rep["freed_jobs"] + rep["freed_assets"]) / 1048576
            st.success(
                f"已释放约 {freed:.1f} MB：缓存文件 {rep['cache_files']} 个 · "
                f"失败任务 {rep['jobs_removed']} 个 · 未引用素材 {rep['assets_removed']} 个"
            )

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
    if st.button("🩺 去体检", key="settings_to_status", width="stretch"):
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
