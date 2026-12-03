"""离线视频客户端 · Windows 桌面界面（Streamlit）。

启动：双击 启动客户端.bat，浏览器自动打开 http://127.0.0.1:8650
页面按用户动线组织：创作（一个表单）→ 成片库 → 环境检查 → 设置。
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
from offline_client.utils import video_job_dir  # noqa: E402

st.set_page_config(page_title="离线视频客户端", page_icon="🎬", layout="wide")
cfg = Config()
cfg.ensure_dirs()

MENUS = ["创作", "成片库", "环境检查", "设置"]


# ---------------------------------------------------------------- 通用组件
def _progress(placeholder, i: int, total: int, msg: str) -> None:
    placeholder.progress(i / total, text=f"步骤 {i}/{total}：{msg}")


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
    st.success(f"发现 {len(found.get('topics', []))} 条选题")


def _render_result(result) -> None:
    st.success(f"完成：{result.title}")
    st.video(result.video)
    if result.bilingual and result.video_en:
        st.caption("英文版")
        st.video(result.video_en)
    if result.engine.get("english_warning"):
        st.warning(result.engine["english_warning"])

    c1, c2, c3 = st.columns(3)
    c1.metric("中文版时长", f"{result.duration}s")
    c2.metric("分镜数", result.shots)
    c3.metric("总耗时", f"{result.elapsed}s")

    align = result.engine.get("alignment") or {}
    if align:
        with st.expander("生成质量报告"):
            report = (
                f"配音音色：{align.get('speaker', '')} · 主题契合度：{align.get('topic_relevance', 0):.0%}\n\n"
                + f"分镜 {align['shots']} / 素材 {align['assets']} / 配音 {align['voice_segments']} 段"
                + f" / 字幕 {align.get('subtitle_entries', 0)} 条 · 语速 {align.get('speech_rate', 0)} 字/秒\n\n"
                + f"音频 {align['audio_seconds']}s · 视频 {align['video_seconds']}s"
                + (f"\n英文版：{align['english']}" if align.get("english") else "")
            )
            st.caption(report)
            if not result.engine.get("aligned"):
                st.warning("本轮各阶段未完全对齐，建议勾「忽略缓存」重新生成。")
    if result.engine.get("asset_warning"):
        st.warning(result.engine["asset_warning"])
    with st.expander("产物文件"):
        st.code(
            f"中文视频：{result.video}\n中文字幕：{result.srt}\n脚本：{result.script}"
            + (f"\n英文视频：{result.video_en}\n英文字幕：{result.srt_en}" if result.video_en else ""),
            language="text",
        )


def _render_task_panel(
    ctrl: TaskController, result_renderer=None, *, key_prefix: str = "task",
) -> None:
    """展示当前任务状态与操作按钮；活动任务自动刷新。

    key_prefix 区分不同面板（热门选题 / 视频生成），避免 Streamlit 按钮 ID 冲突。
    """
    s = ctrl.status
    if s.state in ACTIVE_STATES:
        elapsed = max(0, int(time.time() - s.started_at)) if s.started_at else 0
        st.progress(s.progress, text=f"步骤 {s.step}/{s.total_steps}：{s.message}")
        st.caption(f"主题：{s.topic or '-'} · 已运行 {elapsed}s · 状态 {s.state.value}")
        c1, c2, c3 = st.columns([1, 1, 1])
        if c1.button("停止（当前步骤后）", key=f"{key_prefix}_stop", use_container_width=True):
            ctrl.stop()
            st.rerun()
        if c2.button("取消（立即）", key=f"{key_prefix}_cancel", use_container_width=True):
            ctrl.cancel()
            st.rerun()
        if c3.button("刷新状态", key=f"{key_prefix}_refresh", use_container_width=True):
            st.rerun()
        # 音色探测已有 TTL 缓存，这里只降轮询频率，不再每次整页重跑都打服务
        time.sleep(1.5)
        st.rerun()
    elif s.state == TaskState.COMPLETED:
        if result_renderer:
            result_renderer(s.result)
        else:
            _render_result(s.result)
        if st.button("开始新任务", key=f"{key_prefix}_new"):
            ctrl.reset()
            st.rerun()
    elif s.state in (TaskState.STOPPED, TaskState.CANCELLED):
        st.warning(f"任务已{'停止' if s.state == TaskState.STOPPED else '取消'}：{s.message}（完成步骤 {s.step}/{s.total_steps}）")
        c1, c2 = st.columns(2)
        if c1.button("继续生成（复用缓存）", key=f"{key_prefix}_resume", type="primary"):
            ctrl.resume()
            st.rerun()
        if c2.button("放弃并新建", key=f"{key_prefix}_discard"):
            ctrl.reset()
            st.rerun()
    elif s.state == TaskState.FAILED:
        st.error(f"任务失败（步骤 {s.failed_step}/{s.total_steps}）：{s.error}")
        c1, c2 = st.columns(2)
        if c1.button("重试（复用缓存）", key=f"{key_prefix}_retry", type="primary"):
            ctrl.retry()
            st.rerun()
        if c2.button("放弃并新建", key=f"{key_prefix}_discard_failed"):
            ctrl.reset()
            st.rerun()


# 按播报语言分组的音色推荐：中文视频只用中文音色，英文视频只用英文音色
ZH_VOICES = ["中文女", "中文男", "粤语女"]
EN_VOICES = ["English Female", "English Male", "英文女", "英文男"]


def _voice_options(mock: bool, lang: str = "zh") -> list[str]:
    """返回指定语言的音色候选；服务端探测到的额外音色按语言归类。"""
    base = ZH_VOICES if lang == "zh" else EN_VOICES
    configured = str(
        cfg.get("cosyvoice", "speaker_en" if lang == "en" else "speaker", "")
        or ""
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
        # 不再静默吞掉：用户需要知道当前用的是内置兜底列表
        st.session_state["_voice_probe_error"] = str(exc)
    return options


def _voice_lang(voice: str) -> str:
    """判断音色名属于中文还是英文语境。"""
    en_tokens = ("english", "英文")
    return "en" if any(t in voice.lower() for t in en_tokens) else "zh"


def _local_files_from_ui() -> list[str]:
    uploads = st.file_uploader(
        "上传素材文件（可多选，图片/视频）",
        type=["png", "jpg", "jpeg", "webp", "bmp", "mp4", "mov", "avi", "mkv", "webm"],
        accept_multiple_files=True,
        key="asset_uploads",
    )
    raw = st.text_input(
        "或填写本地文件路径（多个用分号分隔）",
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
        st.caption(f"已选 {len(files)} 个素材，生成时统一裁剪为 1080x1920，视频会去掉原音轨。")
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
    st.title("创作视频")
    st.caption("填好下面的信息，点「开始生成」即可。生成期间请不要操作鼠标和豆包窗口。")

    # 顶部：选题来源
    st.subheader("1 · 选个主题")
    source = st.radio(
        "主题来源", ["自己写一个", "从热门选题里挑"], horizontal=True, key="create_source"
    )
    context, keywords = "", ""
    topic = ""
    ctype = str(st.session_state.get("gen_content_type") or "talk")
    speaker = str(st.session_state.get("gen_speaker") or cfg.get("cosyvoice", "speaker", "中文女"))

    if source == "自己写一个":
        topic = st.text_input(
            "视频主题", key="gen_topic",
            placeholder="例如：猫咪为什么喜欢钻纸箱",
        )
    else:
        from offline_client.hot_topics import HotTopicService

        service = HotTopicService(cfg)
        cat = st.text_input(
            "内容方向", value=str(cfg.get("hot", "category", "宠物") or "宠物"), key="hot_category"
        )
        hot_ctrl = _controller("hot_task_ctrl")
        video_ctrl = _controller("task_ctrl")
        if st.button(
            "从豆包发现热门选题", key="hot_discover", type="primary",
            disabled=hot_ctrl.is_active(),
        ):
            if video_ctrl.is_active():
                st.error("视频生成任务正在进行，请等待完成或先停止。")
            else:
                ok = hot_ctrl.start(
                    _hot_job, cat or "宠物", topic=cat or "宠物",
                    count=int(cfg.get("hot", "plan_count", 3) or 3),
                    lookback=int(cfg.get("hot", "lookback_days", 7) or 7),
                )
                if ok:
                    st.rerun()
        _render_task_panel(hot_ctrl, result_renderer=_render_hot_result, key_prefix="hot")
        data = st.session_state.get("hot_result")
        if data and str(data.get("category") or "") not in ("", str(cat or "").strip()):
            data = None  # 换了内容方向，不能沿用上一个方向的结果
        data = data or service.cached(cat)
        if data:
            st.caption(f"来源：{data.get('data_source', '')} · 时间：{data.get('generated_at', '')}")
            options = [f"{i}. {t['title']}" for i, t in enumerate(data["topics"], 1)]
            choice = st.selectbox("选一个选题", options, key="hot_choice")
            item = data["topics"][options.index(choice)]
            topic = str(item.get("title") or "")
            context, keywords = _topic_fields(item)
            st.caption(item.get("description") or "")
        else:
            st.info("还没有选题记录。点上面的按钮让豆包发现一批。")

    st.divider()

    # 中部：视频参数
    st.subheader("2 · 设置视频")
    col1, col2 = st.columns([1, 1])
    ctype = col1.selectbox(
        "内容类型（参考时长与分镜数）",
        options=list(CONTENT_TYPES.keys()),
        format_func=lambda k: f"{CONTENT_TYPES[k]['label']}（{CONTENT_TYPES[k]['min']}-{CONTENT_TYPES[k]['max']}s）",
        key="gen_content_type",
    )
    plan = resolve_content_type(cfg, override=ctype)
    col1.caption(
        f"参考 {plan['recommended']}s（非硬性目标，实际时长以配音为准）· {plan['logic']} · 自动 {plan['shots']} 个分镜"
    )
    if st.session_state.pop("_voice_probe_error", None):
        st.caption(
            "音色探测失败，当前显示内置候选列表；"
            "可到「环境检查」确认 CosyVoice 服务状态后重试。"
        )
    voices = _voice_options(mock=False, lang="zh")
    speaker = col2.selectbox(
        "中文配音音色", voices, key="gen_speaker",
        help="中文视频用中文音色：中文女/中文男/粤语女。男声会做降调处理；"
             "换音色后配音缓存自动失效并重新合成",
    )
    bilingual = col2.checkbox(
        "同时生成英文版视频", value=bool(cfg.get("pipeline", "with_english", True)),
        help="共用素材，额外生成一份英文配音+英文字幕的独立视频",
    )
    speaker_en = str(cfg.get("cosyvoice", "speaker_en", "English Female") or "English Female")
    if bilingual:
        en_voices = _voice_options(mock=False, lang="en")
        if speaker_en not in en_voices:
            en_voices.insert(0, speaker_en)
        speaker_en = col2.selectbox(
            "英文配音音色", en_voices, key="gen_speaker_en",
            help="英文视频只推荐英文音色，会用英文女声/男声朗读英文脚本；"
                 "英文字幕与英文配音按同一时间轴同步",
        )
    st.divider()

    # 高级选项折叠
    mock, force, local_files = False, False, []
    with st.expander("高级选项（一般不用改）"):
        col1, col2 = st.columns([1, 1])
        mock = col1.checkbox(
            "离线占位模式", value=False,
            help="不调用豆包/CosyVoice，用占位素材和静音配音跑通流程",
        )
        force = col1.checkbox("忽略缓存重新生成", value=False)
        st.caption("如果不想让豆包出图，可以在下面选本地素材（会自动裁剪并去掉原音轨）。")
        local_files = _local_files_from_ui()

    st.divider()

    # 底部：任务控制
    st.subheader("3 · 生成任务")
    ctrl = _controller()
    _render_task_panel(ctrl, key_prefix="video")
    if ctrl.status.state != TaskState.IDLE:
        return

    if st.button(
        "开始生成", key="video_generate", type="primary",
        disabled=not topic.strip(), use_container_width=True,
    ):
        if not topic.strip():
            return
        if _controller("hot_task_ctrl").is_active():
            st.error("热门选题检索正在进行，请等待完成或先停止。")
            return
        started = ctrl.start(
            _pipeline_job, topic.strip(),
            mock=mock, force=force, local_files=local_files,
            context=context, ctype=ctype, keywords=keywords,
            speaker=speaker, bilingual=bilingual, speaker_en=speaker_en,
        )
        if not started:
            st.error("已有任务在运行，请先停止或等待完成。")
        else:
            st.rerun()


# ---------------------------------------------------------------- 成片库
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


def page_library() -> None:
    st.title("成片库")
    out_dir = cfg.path_for("output")
    videos = sorted(
        (p for p in out_dir.glob("*.mp4") if p.stat().st_size > 10_000),
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    if not videos:
        st.info("还没有成片。去「创作」页做一条，或勾选离线占位模式先验证流程。")
        return

    pairs: dict[str, dict[str, Path]] = {}
    for p in videos:
        name = p.stem[:-3] if p.stem.endswith("_en") else p.stem
        pairs.setdefault(name, {})["en" if p.stem.endswith("_en") else "zh"] = p
    ordered = sorted(pairs.items(), key=lambda kv: max(
        v.stat().st_mtime for v in kv[1].values()
    ), reverse=True)

    st.caption(f"共 {len(ordered)} 条记录，按最近生成时间倒序。中文位/英文位分别展示。")
    for title, slots in ordered:
        with st.container(border=True):
            title_col, del_col = st.columns([5, 1])
            title_col.subheader(title)
            newest = max(v.stat().st_mtime for v in slots.values())
            title_col.caption(f"更新于 {datetime.fromtimestamp(newest):%Y-%m-%d %H:%M}")

            if del_col.button("删除整条", key=f"del_all_{title}", use_container_width=True):
                for p in slots.values():
                    _delete_video(p)
                st.rerun()

            col_zh, col_en = st.columns(2)
            for lang, col, label in (("zh", col_zh, "中文版"), ("en", col_en, "英文版")):
                with col:
                    st.markdown(f"**{label}**")
                    p = slots.get(lang)
                    if not p:
                        st.info("未生成")
                        continue
                    st.video(str(p))
                    st.caption(f"{p.stat().st_size / 1024 / 1024:.1f} MB")
                    if st.button(f"删除{label}", key=f"del_{lang}_{title}"):
                        _delete_video(p)
                        st.rerun()



# ---------------------------------------------------------------- 环境检查
def page_status() -> None:
    st.title("环境检查")
    st.caption("绿灯表示可用，红灯表示需要处理。下面的检查是实时的。")

    import subprocess

    rows: list[tuple[str, bool, str]] = []
    try:
        p = subprocess.run([ffmpeg_exe(), "-version"], capture_output=True, timeout=10)
        rows.append(("FFmpeg", p.returncode == 0, ffmpeg_exe()))
    except Exception as e:
        rows.append(("FFmpeg", False, str(e)))
    deps = []
    for mod in ("pyautogui", "pyperclip", "PIL", "streamlit"):
        try:
            __import__(mod)
            deps.append(f"{mod} ✓")
        except ImportError:
            deps.append(f"{mod} ✗")
    rows.append(("GUI 依赖", all("✓" in x for x in deps), " ".join(deps)))
    from offline_client.doubao import DoubaoDesktop

    exe = DoubaoDesktop.find_executable(cfg)
    wins = DoubaoDesktop.find_windows(cfg)
    rows.append(("豆包客户端", bool(wins), f"已安装={bool(exe)}，运行窗口={len(wins)}"))
    svc = CosyVoiceService(cfg)
    ok, msg = svc.status()
    rows.append(("CosyVoice 服务", ok, msg))

    for name, healthy, detail in rows:
        icon = "🟢" if healthy else "🔴"
        st.write(f"{icon} **{name}** — {detail}")

    st.divider()
    st.subheader("CosyVoice 服务管理")
    st.caption("生成视频时客户端会自动拉起本地语音服务，不用手动开其它窗口。")
    if ok:
        st.success(msg)
        if st.button("停止服务", key="svc_stop"):
            svc.stop()
            st.rerun()
    else:
        c1, c2 = st.columns(2)
        if c1.button("立即启动服务", key="svc_start", type="primary"):
            with st.spinner("正在启动本地语音引擎..."):
                ok2, msg2 = svc.ensure_started()
            (st.success if ok2 else st.error)(msg2)
            st.rerun()
        if not svc.runtime_ready and c2.button("初始化运行环境（仅一次）", key="svc_setup"):
            box = st.empty()
            text = ""
            for line in svc.setup_environment_stream():
                text = (text + line)[-6000:]
                box.code(text)
            st.rerun()

    st.divider()
    with st.expander("常见问题"):
        st.markdown("""
- **豆包没识别到窗口**：先启动并登录豆包桌面版，保持窗口打开；GUI 操作期间不要移动鼠标。
- **CosyVoice 未初始化**：点上面的「初始化运行环境」，只需一次（首次安装 torch 约 2.5GB）。
- **图片下载按钮一闪而过 / 点不中**：按钮是悬停才浮现的，程序已改为平滑移动+原地点击。
  先让豆包生成一张图（只在对话小图上悬停，别点开预览大图），运行
  `.venv-cosy\\Scripts\\python.exe main.py calibrate-image-download`，
  按提示把鼠标放到图片中心停留到按钮浮现，再移到圆形下载按钮；校准后重启界面。
  核对 `storage/cache/calibration_check.png`（绿圈/红圈）；失败时看 `storage/cache/download_fail_*.png`。
- **只想先看效果**：在「创作」页的高级选项里勾选「离线占位模式」。
""")


# ---------------------------------------------------------------- 设置
def page_settings() -> None:
    st.title("设置")
    st.caption("配置文件可直接用记事本修改，保存后重启界面生效。")
    st.subheader("当前配置")
    st.code(cfg.path.read_text(encoding="utf-8"), language="toml")
    st.caption(f"配置文件位置：{cfg.path}")


# ---------------------------------------------------------------- 入口
def main() -> None:
    st.sidebar.title("🎬 离线视频客户端")
    st.session_state.pop("nav", None)
    pending = st.session_state.pop("pending_nav", "")
    default = pending if pending in MENUS else st.session_state.get("current_nav", MENUS[0])
    index = MENUS.index(default) if default in MENUS else 0
    nav = st.sidebar.radio("功能", MENUS, index=index)
    st.session_state["current_nav"] = nav
    st.sidebar.caption("本地豆包 + CosyVoice，零 API 费用")
    {"创作": page_create, "成片库": page_library, "环境检查": page_status, "设置": page_settings}[nav]()


if __name__ == "__main__":
    main()
