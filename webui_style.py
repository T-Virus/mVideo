"""小视频工厂 · 全站样式（从 webui.py 抽出，纯静态 CSS，无逻辑）。"""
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
