# 离线视频客户端（Windows）

一句话主题 → 竖屏短视频。脚本与画面素材由**本机豆包桌面版** GUI 自动化生成（零 API 费用），
配音由**本地 CosyVoice3** 合成，字幕与合成全部本地 FFmpeg 完成。

独立目录：`D:\Code\MoneyPrinterTurbo-main\OfflineClient`，不改动原项目任何代码。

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

### 2. 先跑通链路（可选）

在「一键生成」页勾选 **离线占位模式**，输入任意主题 → 开始生成。
约 40 秒出一条 720×1280 → 1080×1920 的测试片（占位画面 + 静音 + 烧录字幕），
用来确认本机合成链路没问题，不依赖豆包和 CosyVoice。

### 3. 正式生成

三项准备：

| 项 | 检查 | 处理 |
|---|---|---|
| 豆包桌面版 | 环境状态页显示运行窗口 > 0 | 启动并登录豆包客户端，保持窗口打开 |
| CosyVoice3 | 环境状态页显示 OK | 双击 `D:\lm\CosyVoice\start_webui.bat`，等 WebUI 打开 |
| 素材来源 | 默认 `auto` | 豆包失败自动回退 `storage/assets` 里的图片 |

然后输入主题，点「开始生成」。豆包生成图片较慢（每张约 40 秒），6 张约 4-5 分钟，
期间**不要动鼠标**（pyautogui 在操控界面）。结束后会自动把焦点还给原来的窗口并响提示音。

### 命令行

```bat
cd /d D:\Code\MoneyPrinterTurbo-main\OfflineClient
..\ .venv\Scripts\python.exe main.py doctor
..\ .venv\Scripts\python.exe main.py --mock generate "猫咪为什么喜欢钻纸箱"
..\ .venv\Scripts\python.exe main.py generate "猫咪为什么喜欢钻纸箱" --force --json
..\ .venv\Scripts\python.exe main.py --mock script "测试主题"
..\ .venv\Scripts\python.exe main.py --mock tts-test "你好，这是测试配音"
```

## 配置

全部在 `config.toml`，改完重启界面生效：

- `[doubao.coords]` — 界面坐标，基于 1920×1080，其他分辨率自动缩放。
  **豆包改版后只改这里，不改代码。**
- `[cosyvoice]` — 服务地址、推理模式（预训练音色 / 3s 复刻 / 自然语言控制）、音色、语速。
- `[script]` — 口播时长、分镜数、风格。
- `[video]` — 分辨率、字号、字幕开关。
- `[pipeline] asset_source` — `doubao` / `local` / `auto`。

## CosyVoice 接口自适应

客户端不写死端点，按优先级探测：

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

## 已知限制

- 豆包 GUI 自动化依赖界面布局，改版后需更新坐标（这是所有 GUI 方案的共同限制）。
- 8G 显存下 CosyVoice3 与 Qwen3-VL 不能同时满负荷推理，串行使用。
- 当前 ffmpeg 静态包有 libass，字幕烧录可用；若换用无 libass 的构建，会自动降级为无字幕输出。
