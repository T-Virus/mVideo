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

/* 作品库：产品展示风格 —— 每部作品是一张大卡（分组头 + 封面宫格）；
   封面统一比例裁切成海报，hover 浮现播放提示，信息以 chips 呈现在海报下方。 */
.lib-head-mark, .lib-player-mark, .lib-actions-mark { display: none; }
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
/* 作品分组容器：奶白大卡 + 柔和投影，替代默认生硬边框 */
[data-testid="stVerticalBlockBorderWrapper"]:has(.lib-head-mark) {
  border-radius: 16px !important; border-color: var(--line) !important;
  background: var(--card) !important; padding: 8px 16px 16px !important;
  box-shadow: 0 6px 18px rgba(80,105,50,.06) !important;
}
/* 分组头 = 扁平化小节标题：透明按钮即标题，底部一条发丝分隔线 */
[data-testid="stHorizontalBlock"]:has(.lib-head-mark) {
  padding-bottom: 6px !important; margin-bottom: 12px !important;
  border-bottom: 1px solid var(--line) !important;
}
[data-testid="stHorizontalBlock"]:has(.lib-head-mark) [data-testid="stButton"] button,
[data-testid="stHorizontalBlock"]:has(.lib-head-mark) [data-testid="stButton"] button p {
  text-align: left !important; justify-content: flex-start !important;
  white-space: nowrap !important; overflow: hidden !important; text-overflow: ellipsis !important;
}
[data-testid="stHorizontalBlock"]:has(.lib-head-mark) [data-testid="stButton"] button {
  background: transparent !important; border: none !important; box-shadow: none !important;
  min-height: 42px !important; font-size: .98rem !important; font-weight: 700 !important;
}
[data-testid="stHorizontalBlock"]:has(.lib-head-mark) [data-testid="stButton"] button:hover {
  transform: none !important; box-shadow: none !important;
  background: rgba(111,148,64,.08) !important;
}
/* 整部删除：退成小幽灵图标按钮 */
[data-testid="stHorizontalBlock"]:has(.lib-head-mark) [data-testid="stColumn"]:last-child [data-testid="stButton"] button {
  min-height: 32px !important; min-width: 42px !important; max-width: 46px !important;
  font-size: .88rem !important; padding: 2px 0 !important;
  border: 1px solid var(--line) !important; background: var(--card) !important;
}
/* 封面海报：统一比例裁切撑满卡片列，hover 轻微放大 */
[data-testid="stColumn"] > [data-testid="stVerticalBlock"]:has(.lib-mark) [data-testid="stImage"] {
  position: relative;
}
[data-testid="stColumn"] > [data-testid="stVerticalBlock"]:has(.lib-mark) [data-testid="stImage"] img {
  width: 100% !important; aspect-ratio: 9 / 16 !important; object-fit: cover !important;
  border-radius: 14px !important; display: block;
  box-shadow: 0 4px 14px rgba(80,105,50,.12);
  transition: transform .18s ease, box-shadow .18s ease;
}
[data-testid="stColumn"] > [data-testid="stVerticalBlock"]:has(.lib-mark.landscape) [data-testid="stImage"] img {
  aspect-ratio: 16 / 9 !important;
}
[data-testid="stColumn"] > [data-testid="stVerticalBlock"]:has(.lib-mark):hover [data-testid="stImage"] img {
  transform: scale(1.015); box-shadow: 0 10px 26px rgba(80,105,50,.2);
}
/* hover 浮现的播放提示（纯装饰，点击仍走下方按钮） */
[data-testid="stColumn"] > [data-testid="stVerticalBlock"]:has(.lib-mark) [data-testid="stImage"]::after {
  content: "▶"; position: absolute; inset: 0; border-radius: 14px;
  display: flex; align-items: center; justify-content: center;
  font-size: 28px; color: #FFFBEA; background: rgba(53,68,39,.30);
  opacity: 0; transition: opacity .18s ease; pointer-events: none;
}
[data-testid="stColumn"] > [data-testid="stVerticalBlock"]:has(.lib-mark):hover [data-testid="stImage"]::after { opacity: 1; }
.lib-no-poster {
  aspect-ratio: 9 / 16; display: flex; align-items: center; justify-content: center;
  font-size: 34px; color: var(--muted); background: #EFF3E2;
  border: 1px solid var(--line); border-radius: 14px;
}
/* 海报下方信息 chips：语言 / 比例 / 时长 / 音色 / 容量 */
.lib-meta {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px;
  margin: 10px 2px 0; min-height: 22px;
}
.lib-meta .lib-lang { font-size: .82rem; font-weight: 700; color: var(--brand-deep); }
.lib-meta .lib-chip {
  font-size: .72rem; color: var(--muted); padding: 2px 8px;
  border-radius: 999px; background: #F0EFDF; white-space: nowrap;
}
.lib-meta .lib-chip.dim { background: transparent; padding: 2px 0; }
/* 播放 / 删除：紧凑小按钮行 */
[data-testid="stHorizontalBlock"]:has(.lib-actions-mark) {
  margin-top: 8px !important; gap: 8px !important;
}
[data-testid="stHorizontalBlock"]:has(.lib-actions-mark) [data-testid="stButton"] button {
  min-height: 34px !important; font-size: .78rem !important; padding: 2px 8px !important;
  border-radius: 10px !important;
}
[data-testid="stHorizontalBlock"]:has(.lib-actions-mark) [data-testid="stButton"] button:hover {
  transform: none !important; box-shadow: 0 3px 10px rgba(80,105,50,.12) !important;
}
/* 视频自适应所在列宽；播放中的卡片高度封顶，避免占满整屏 */
div[data-testid="stVerticalBlock"]:has(.lib-player-mark) video {
  display: block; width: 100% !important; max-width: 100% !important;
  max-height: 58vh !important;
  margin: 0 auto !important; border-radius: 12px;
  box-shadow: 0 6px 18px rgba(80,105,50,.14);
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
  /* 作品库例外：分组头保持一行；封面卡片横向排开，超出可左右滑；按钮行同行 */
  [data-testid="stHorizontalBlock"]:has(.lib-head-mark),
  [data-testid="stHorizontalBlock"]:has(.lib-mark),
  [data-testid="stHorizontalBlock"]:has(.lib-actions-mark) {
    flex-direction: row !important; flex-wrap: nowrap !important; gap: 10px !important;
  }
  [data-testid="stHorizontalBlock"]:has(.lib-head-mark) > div {
    width: auto !important; min-width: 0 !important; flex: 1 1 0 !important;
  }
  [data-testid="stHorizontalBlock"]:has(.lib-head-mark) > div:first-child { flex: 9 1 0 !important; }
  [data-testid="stHorizontalBlock"]:has(.lib-mark) {
    overflow-x: auto !important; padding-bottom: 4px;
  }
  [data-testid="stHorizontalBlock"]:has(.lib-mark) > div {
    width: 170px !important; min-width: 170px !important; flex: 0 0 170px !important;
  }
  [data-testid="stHorizontalBlock"]:has(.lib-actions-mark) { gap: 6px !important; }
}
</style>
"""
