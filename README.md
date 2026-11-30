# 离线视频客户端（Windows）

一句话主题 → 竖屏短视频。脚本与画面素材由**本机豆包桌面版** GUI 自动化生成（零 API 费用），
配音由**本地 CosyVoice3** 合成，字幕与合成全部本地 FFmpeg 完成。

独立目录：`D:\Code\MoneyPrinterTurbo-main\OfflineClient`，不改动原项目任何代码。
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
主题
  │
  ├─[1] 豆包 GUI ──── 脚本 JSON（script / storyboard）──┐
  ├─[2] 豆包 GUI ──── 每个分镜一张 9:16 图片 ──────────┤
  ├─[3] CosyVoice ─── 逐句配音 → 真实时间轴 ───────────┤
  ├─[4] 本地 ──────── SRT（按真实音频时长对齐）────────┤
  └─[5] FFmpeg ────── 素材转片段 → 拼接 → 混音 → 字幕 ─┘ → output/*.mp4
```

所有中间产物在 `storage/jobs/<主题ID>/`，**断点续跑**：同一主题再生成直接复用缓存。

## 快速开始

### 1. 启动界面

双击 `启动客户端.bat`，浏览器打开 `http://127.0.0.1:8650`。

先看「环境状态」页，确认 FFmpeg / GUI 依赖 / 豆包客户端都是绿灯。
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

### 命令行

```bat
cd /d D:\Code\MoneyPrinterTurbo-main\OfflineClient
..\.venv\Scripts\python.exe main.py doctor
..\.venv\Scripts\python.exe main.py setup-cosy
..\.venv\Scripts\python.exe main.py --mock generate "猫咪为什么喜欢钻纸箱"
..\.venv\Scripts\python.exe main.py generate "猫咪为什么喜欢钻纸箱" --force --json
..\.venv\Scripts\python.exe main.py --mock script "测试主题"
..\.venv\Scripts\python.exe main.py --mock tts-test "你好，这是测试配音"
```

## 配置

全部在 `config.toml`，改完重启界面生效：

- `[doubao.coords]` — 界面坐标，基于 1920×1080，其他分辨率自动缩放。
  **豆包改版后只改这里，不改代码。**
- `[cosyvoice]` — 服务地址、`root`（留空=项目自带 `CosyVoice/`）、`auto_start`（默认自动拉起）、启动超时、推理模式（预训练音色 / 3s 复刻 / 自然语言控制）、音色、语速。
- `[script]` — 口播时长、分镜数、风格。
- `[video]` — 分辨率、字号、字幕开关。
- `[pipeline] asset_source` — `doubao` / `local` / `auto`。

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
