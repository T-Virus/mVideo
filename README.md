# 离线视频客户端（Windows）

一句话主题 → 竖屏短视频。热门选题、脚本与画面素材由**本机豆包桌面版** GUI 自动化生成（零 API 费用），
配音由**本地 CosyVoice3** 合成，字幕与合成全部本地 FFmpeg 完成。

「热门选题」页会让豆包联网检索近期趋势并归纳选题，选中后自动填入「一键生成」的主题框，
再按脚本 → 素材 → 配音 → 字幕 → 成片全自动跑完。检索结果只作趋势参考，不伪造榜单数据。

独立目录：`D:\Code\mVideo`，不改动原项目任何代码。
CosyVoice 源码与模型已随本项目统一纳管，不再依赖 `D:\lm\CosyVoice`。

```
OfflineClient/
├─ 启动客户端.bat              # 唯一需要双击的入口
├─ setup_cosy_env.bat          # 首次初始化 CosyVoice 运行环境（仅一次）
├─ config.toml / webui.py / main.py
├─ offline_client/             # 客户端代码
├─ CosyVoice/                  # 随包源码（含 third_party/Matcha-TTS）
│  └─ pretrained_models/       # 随包模型（约 10GB）
├─ .venv-cosy/                 # 初始化后生成在项目内，不随包分发
└─ storage/                    # 中间产物与成片
```

## 架构

```
主题（可来自「热门选题」页）
  │
  ├─[0] 豆包 GUI ──── 联网检索热门方向 → 选题列表 ─────┤
  ├─[1] 豆包 GUI ──── 脚本 JSON（script / storyboard）──┤
  ├─[2] 豆包 GUI ──── 每个分镜一张 9:16 图片 ──────────┤
  │   或手动本地素材 → 统一裁剪 / 视频去音轨 ───────────┤
  ├─[3] CosyVoice ─── 逐句配音 → 真实时间轴 ───────────┤
  ├─[4] 本地 ──────── SRT（按真实音频时长对齐）────────┤
  └─[5] FFmpeg ────── 素材转片段 → 拼接 → 混音 → 字幕 ─┘ → output/*.mp4
```

所有中间产物在 `storage/jobs/<主题ID>/`，**断点续跑**：同一主题再生成直接复用缓存。
缓存带指纹：脚本按「主题 + 内容类型 + 风格 + 参考时长 + 补充背景 + 素材关键词」，
素材绑定脚本内容，成片绑定渲染配置；任一输入变化只重做受影响的环节，且不会串用英文稿。
JSON 产物全部采用临时文件 + fsync + 原子替换，进程中断不会留下半截缓存。
同一主题有文件锁，两个客户端实例同时运行不会互相覆盖。

**全链路对齐契约**：以分镜为唯一单位，N 个分镜 = N 个画面素材 + N 句配音；
字幕按**单行回显**拆条，一条配音可能拆成多条字幕，因此字幕条数 ≥ 分镜数，
但字幕文字一字不删（逗号、顿号等标点完整保留）。
每个画面的停留时长等于对应那句配音的真实时长，视频总时长以**音频真实时长**为准；
脚本不按推荐时长倒推字数，配音也**不会加速**去迁就时长。
热门选题的钩子、依据和素材关键词会注入脚本提示词，保证选题和分镜同源。
生成完成后界面会显示「分镜 / 素材 / 配音段数 + 音画时长」的对账结果。

### 内容类型与参考时长

界面里选内容类型后，参考时长和分镜数自动匹配；也可在 `[script]` 里手动覆盖。
**参考时长只是提示**：只决定分镜节奏，不倒推口播字数、不删改文字、不调整配音速率；
最终成片时长由配音实际播报长度决定，可能长于或短于参考值。

| 内容类型 | 建议时长 | 核心逻辑 |
|---|---|---|
| 纯口播干货 talk | 40-60s | 讲透一个完整观点的最小容量 |
| 教程/步骤 tutorial | 60-90s | 步骤演示需要完整，讲不完不如不讲 |
| 剧情/反转 story | 45-75s | 需要足够的铺垫才能形成反转效果 |
| 探店/测评 review | 45-60s | 刚好放下亮点展示与劝退提示 |
| 宠物/搞笑 pet | 10-25s | 笑点靠瞬间爆发，拖长节奏就会流失观众 |
| 知识科普 knowledge | 60-120s | 受众耐心相对较高，且容易获得高收藏率 |
| 带货/种草 sales | 30-60s | 快速打中痛点和卖点，过长会降低转化率 |

CLI 用 `python main.py generate "主题" --content-type pet` 指定类型。

### 中英双语双视频

默认同时生成**两份独立视频**：中文版 `主题.mp4` + 英文版 `主题_en.mp4`。
两者共用同一批素材和分镜；英文脚本由豆包基于中文脚本**本地化改写**（不是逐字翻译），
再用英文音色合成英文配音、英文字幕、独立成片。
脚本取回有语言闸门：中文稿必须为中文、英文稿必须为英文，豆包复制回错语言的内容会重试，
不会被当成缓存污染另一版本（历史上出现过中英脚本同时变英文的问题）。
配置 `[pipeline].with_english = false` 可关闭；界面上可取消「同时生成英文版视频」，
CLI 用 `--no-bilingual`。英文音色可在界面的「英文配音音色」直接选（勾选双语后出现），
或配在 `[cosyvoice].speaker_en`，CLI 用 `--speaker-en`。

### 配音音色

「一键生成」和「热门选题」页都有**配音音色**下拉框，程序会尝试从本地 CosyVoice 服务读取可用音色；
读不到时用内置列表（中文女 / 中文男 / 英文女 / 英文男 等）兜底。
切换音色后配音缓存会自动失效并重新合成，生成完成后的对账信息会显示实际使用的音色。
CLI 用 `python main.py generate "主题" --speaker 中文男` 指定。

男声音色在 CosyVoice 的 instruct 控制不稳定时，会做轻度降调后处理。
默认 `[cosyvoice].pitch_method = "auto"`：优先用 **rubberband**（phase vocoder，变调不变速），
避免旧方案 `asetrate+atempo` 的芯片音；若当前 FFmpeg 未编译 librubberband，会打印告警并回退旧算法。
可显式设为 `rubberband` / `asetrate` / `off`；改这个值会让配音缓存失效并重新合成。

### 豆包图片下载按钮校准（重要）

豆包的下载按钮是**悬停才浮现**的，瞬间把鼠标跳过去会让按钮在点击前消失（表现为“一闪而过”）。
程序已改为**平滑移动 + 原地点击**，并在失败时留诊断截图。首次使用或豆包改版后校准一次：

1. 在豆包里随便生成一张图，**只在对话里的小图上悬停**，不要点开预览大图；
2. 运行 `.venv-cosy\Scripts\python.exe main.py calibrate-image-download`；
3. 按提示**先把鼠标移到图片正中间**（停留到按钮浮现），6 秒后再移到**圆形下载按钮**正中间，全程不要点击；
4. 程序把两个坐标换算成 1920×1080 基准坐标写回 `config.toml` 的 `image_hover` / `image_download`，
   并生成 `storage/cache/calibration_check.png`（绿圈=图片中心，红圈=下载按钮）供核对；
5. 重启界面生效。

生成时按三步移动鼠标：**窗口中心**（程序自动算，让豆包接管鼠标）
→ **图片中心**（停留 1 秒让按钮浮现）→ **平滑移到下载按钮并原地点击**，最多重试 3 次。
若仍失败，会提示手动点击下载并等待；同时保存 `storage/cache/download_fail_*.png` 现场截图，
可据此重新校准。程序按实际屏幕分辨率自动缩放坐标（配置以 1920×1080 为基准）。

## 快速开始

### 1. 启动界面

双击 `启动客户端.bat`，浏览器打开 `http://127.0.0.1:8650`。

界面按用户使用动线分 4 块：
- **创作**：一个表单搞定选题（自己写/热门选题）、内容类型、音色、双语，点「开始生成」即可；
- **成片库**：所有生成过的视频，按时间倒序；
- **环境检查**：首次使用看这里，绿灯才能正常生成；
- **设置**：查看和修改配置。

先看「环境检查」页，确认 FFmpeg / GUI 依赖 / 豆包客户端都是绿灯。
如果 CosyVoice 显示「运行环境未初始化」，点一次页面上的「初始化运行环境」：
会在本项目目录创建 `.venv-cosy` 并安装 torch（首次约 2.5GB，仅需一次）。
之后不用再手动开任何其它窗口，生成视频时客户端会自动拉起项目内的 CosyVoice。

### 2. 先跑通链路（可选）

在「一键生成」页勾选 **离线占位模式**，输入任意主题 → 开始生成。
约 40 秒出一条 720×1280 → 1080×1920 的测试片（占位画面 + 静音 + 烧录字幕），
用来确认本机合成链路没问题，不依赖豆包和 CosyVoice。

### 3. 正式生成

三项准备：

| 项 | 检查 | 处理 |
|---|---|---|
| 豆包桌面版 | 环境状态页显示运行窗口 > 0 | 启动并登录豆包客户端，保持窗口打开 |
| CosyVoice3 | 环境状态页显示 OK 或「未启动」 | 源码与模型已随包；首次点「初始化运行环境」，之后客户端自动拉起 |
| 素材来源 | 默认 `auto` | 豆包失败自动回退 `storage/assets` 里的图片 |

然后输入主题，点「开始生成」。豆包生成图片较慢（每张约 40 秒），6 张约 4-5 分钟，
期间**不要动鼠标**（pyautogui 在操控界面）。结束后会自动把焦点还给原来的窗口并响提示音。

### 热门选题（可选）

在「热门选题」页填内容方向（默认宠物）、近 N 天和条数，点「从豆包发现热门选题」：
豆包联网检索后返回选题列表，结果缓存在 `storage/cache/hot_topics.json`。
每条选题可以：

- 点「用此选题生成视频」→ 自动填入「一键生成」的主题框并跳转，再点一次开始即可；
- 点「把全部选题依次送入生成」→ 依次自动跑完整条流水线。

选题只会标注「模型趋势判断，非平台实时榜单」这类来源说明，不提供虚假播放量。
联网检索较慢（默认等 90 秒），可在 `config.toml` 的 `[hot].wait_seconds` 调大。

### 手动选择本地素材（可选）

「一键生成」页展开 **手动选择本地素材**，可上传图片/视频，也可直接填本地路径（多个用分号分隔）。
选中后**跳过豆包出图**，并且：

- 图片统一居中裁剪为 1080×1920（尺寸可在 `[asset]` 改，默认沿用 `[video]`）；
- 视频同样裁剪到目标尺寸，并**去除原音轨**，画面和音轨都交给后面的配音/字幕链路；
- 统一化产物放在 `storage/jobs/<主题ID>/normalized/`，不会改动你的原始文件；
- 换了素材会按“路径 + 大小 + 修改时间”的指纹自动重做，不会误用旧缓存；
- 入池前做**合规检查**：只接受可解码的图片/视频，格式白名单、大小默认 1KB–500MB、
  图片最短边 ≥ 64px（可在 `[asset]` 调整），损坏文件会被剔除并在对账里给出提示；
- `assets.json` 里每个素材都记录 `prompt`（实际出图提示词）、`asset_keyword`、
  `source`、`created_at`、`content_sha256`，可逐镜追溯画面来源。

### 命令行

```bat
cd /d D:\Code\mVideo
python main.py doctor
python main.py setup-cosy
python main.py --mock generate "猫咪为什么喜欢钻纸箱"
python main.py generate "猫咪为什么喜欢钻纸箱" --force --json
python main.py --mock script "测试主题"
python main.py hot-topics --category 宠物 --count 3 --days 7 --json
python main.py normalize D:\素材\a.jpg D:\素材\b.mp4
python main.py generate "猫咪为什么钻纸箱" --assets D:\素材\a.jpg D:\素材\b.mp4
python main.py --mock tts-test "你好，这是测试配音"
```

## 配置

全部在 `config.toml`，改完重启界面生效：

- `[doubao.coords]` — 界面坐标，基于 1920×1080，其他分辨率自动缩放。
  **豆包改版后只改这里，不改代码。** 若回车不发送，把 `[doubao].use_send_button` 改为 true，改用 `send` 坐标点发送按钮；图片生成后默认点 `download` 坐标下载，自动下载可设 `click_download = false`。
- `[hot]` — 热门选题的默认方向、近 N 天、条数和检索等待秒数。
- `[asset]` — 手动素材统一化：宽高（0=沿用 `[video]`）、图片质量、视频编码参数、`strip_video_audio`（去原音轨）。
- `[cosyvoice]` — 服务地址、`root`（留空=项目自带 `CosyVoice/`）、`auto_start`（默认自动拉起）、启动超时、推理模式（预训练音色 / 3s 复刻 / 自然语言控制）、音色、语速、`pitch_method`（男声降调算法）。
- `[script]` — `content_type` 选内容类型；`duration_seconds` / `shot_count` 填 0 表示按类型自动匹配（只作参考，不倒推字数）；`voice_from` 默认 `captions`（按分镜逐句配音，每句对应一个画面；改 `script` 则整段口播）。
- 脚本会拒绝“提示词模板原样返回”的假结果，并按语言校验豆包取回内容（中文稿/英文稿不能混）；若豆包一直返回占位文字或英文，请核对 `[doubao.coords].script_copy` 是否点到了回复的复制按钮。
- `[asset]` — 素材统一化尺寸/质量/去音轨，以及合规闸门 `min_kb` / `max_mb` / `min_pixels`。
- `[video]` — 分辨率、帧率、字号、中英文字体与字体文件、字幕开关；这些渲染参数变化时只重合成成片，不重跑前面环节。
- `[pipeline] asset_source` — `doubao` / `local` / `auto`；`lock_timeout_seconds` 控制并发写入等待时间。

### 日志与排障

运行日志同时输出到控制台和 `storage/logs/mvideo_YYYY-MM-DD.log`（按 10MB 轮转、保留 7 天）。
每行格式为 `时间 | 级别 | 任务 ID | 组件 | 消息`，任务 ID 对应 `storage/jobs/<ID>/`，
CosyVoice 与第三方库的告警也走同一通道，可先按任务 ID 过滤再按组件筛选：

```bash
grep "0a9d35e4" storage/logs/mvideo_2026-12-03.log
```

调整控制台详细程度用环境变量 `OFFLINE_CLIENT_LOG`（如 `DEBUG`）。

## CosyVoice 接口自适应

客户端自己管理项目内 CosyVoice 的生命周期：检测未启动 → 自动拉起 → 等待就绪 → 关闭客户端时一并停止。
启动时会显式传入项目内的绝对模型目录，不依赖当前工作目录。
不再需要外部 `D:\lm\CosyVoice` 或手动双击 `start_webui.bat`。服务可用后，客户端不写死端点，按优先级探测：

1. `/openapi.json` → 官方 FastAPI（`/inference_sft` 等）
2. `/tts` → 部分整合包
3. `/config` 含 `dependencies` → Gradio WebUI，走 `/gradio_api/call/generate_audio`（Gradio 5）
   失败再退 `/run/predict`（Gradio 4）

**不需要安装 gradio_client**，纯 HTTP + SSE 实现。

配音逐句合成，每句真实时长直接作为字幕时间轴，不需要 ASR 对齐。

## 与 PetAI 的关系

参考了 `PetAI/services/doubao_desktop_service.py` 与 `doubao_script_service.py` 的
窗口激活、坐标缩放、JSON 取回逻辑，但做了以下裁剪：

- 去掉 SQLite、CostGuard、数据库落库 → 产物直接写文件
- 去掉 SAPI/Piper/DeepSeek 等分支 → TTS 只走 CosyVoice
- 去掉对 MPT 合成引擎的 import → 自研轻量 FFmpeg 合成，目录完全独立
- 新增 mock 模式与断点续跑

## 打包分发

把整个 `OfflineClient` 目录打包给用户即可，重点是带上：

- `启动客户端.bat`、`setup_cosy_env.bat`、`config.toml`
- `webui.py`、`main.py`、`offline_client/`
- `CosyVoice/`（含 `third_party/Matcha-TTS` 和 `pretrained_models/`，约 10GB）
- 不要带 `.venv-cosy/` 和 `storage/jobs/`（用户首次运行会自己生成）

目标机器只需要：

1. 安装 `uv`（初始化脚本会用它装 Python 3.11 和 torch；若想完全离线安装，可预先把 Python 3.11 与 torch 依赖随包带上）
2. 双击 `setup_cosy_env.bat`，等待一次性初始化完成
3. 双击 `启动客户端.bat`

之后整体只依赖 **一个客户端进程 + 豆包桌面版**，不再需要另外的 CosyVoice 项目或手动启动的 WebUI。

## 已知限制

- 豆包 GUI 自动化依赖界面布局，改版后需更新坐标（这是所有 GUI 方案的共同限制）。
- 随包 CosyVoice 模型约 10GB，首次初始化运行环境还需下载约 2.5GB 依赖。
- 8G 显存下 CosyVoice3 与 Qwen3-VL 不能同时满负荷推理，串行使用。
- 当前 ffmpeg 静态包有 libass，字幕烧录可用；若换用无 libass 的构建，会自动降级为无字幕输出。
- 当前 ffmpeg 已编译 librubberband，男声降调走高质量 phase vocoder；换成精简构建时会自动回退 `asetrate+atempo`，日志会给出告警。
- 素材合规检查只做格式/大小/可解码校验，不做内容语义审核；涉及版权与肖像的素材请自行确认。
