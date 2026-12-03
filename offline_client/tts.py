"""CosyVoice 本地配音客户端（HTTP，无需 gradio_client）。

CosyVoice 生态接口形态不统一，本模块按优先级探测：
  1) FastAPI /openapi.json  -> 官方 api.py（/inference_sft 等）
  2) /tts 简单 REST        -> 部分整合包
  3) Gradio WebUI          -> 官方 webui.py，走 /gradio_api/call 或 /run/predict

逐句合成：每句真实时长直接作为字幕时间轴，不需要 ASR。
"""
from __future__ import annotations

import array
import base64
import json
import math
import re
import sys
import time
import wave
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import requests
from loguru import logger

from .config import Config, ffmpeg_exe
from .utils import probe_duration, run_cmd, stable_id

_SENT_END = "。！？!?；;…\n"
_SENT_SOFT = "，,、"

# CosyVoice3（v2_plus）没有 SFT 预训练音色，3s 复刻模式只认参考音频，
# 音色名（sft_dropdown）会被完全忽略。要让界面选的音色真正生效，需改用
# 自然语言控制（inference_instruct2），用 instruct 文本描述目标音色。
VOICE_INSTRUCTS: dict[str, str] = {
    "中文女": "You are a helpful assistant. 请用自然、清晰、温柔的女声朗读。<|endofprompt|>",
    "中文男": "You are a helpful assistant. 请用自然、沉稳的成年男声朗读。<|endofprompt|>",
    "英文女": "You are a helpful assistant. Please speak in a natural, clear female English voice.<|endofprompt|>",
    "英文男": "You are a helpful assistant. Please speak in a natural, deep male English voice.<|endofprompt|>",
    "English Female": "You are a helpful assistant. Please speak in a natural, clear female English voice.<|endofprompt|>",
    "English Male": "You are a helpful assistant. Please speak in a natural, deep male English voice.<|endofprompt|>",
    "日语男": "You are a helpful assistant. 请用自然的日语男声朗读。<|endofprompt|>",
    "日语女": "You are a helpful assistant. 请用自然的日语女声朗读。<|endofprompt|>",
    "韩语女": "You are a helpful assistant. 请用自然的韩语女声朗读。<|endofprompt|>",
    "粤语女": "You are a helpful assistant. 请用自然的粤语女声朗读。<|endofprompt|>",
}
# 这两个模式下 CosyVoice3 会忽略音色名，需要自动切到自然语言控制
VOICE_IGNORED_MODES = ("3s极速复刻", "预训练音色")

# CosyVoice3 的 instruct2 对音色（男/女）控制很弱，实测中文男声基频仍在女声区。
# 对标记为男声的音色做轻度降调后处理，让"选男声"稳定听得出差异；女声保持原样。
VOICE_PITCH_SHIFT: dict[str, float] = {
    "中文男": 0.72, "英文男": 0.72, "English Male": 0.72,
    "日语男": 0.75,
}


@lru_cache(maxsize=1)
def ffmpeg_supports_rubberband() -> bool:
    """探测 FFmpeg 是否编译了 librubberband（phase vocoder 变调不变速）。"""
    try:
        proc = run_cmd([ffmpeg_exe(), "-hide_banner", "-filters"], check=False, timeout=60)
    except Exception as exc:
        logger.warning(f"探测 rubberband 滤镜失败，按不可用处理：{exc}")
        return False
    text = f" {proc.stderr or ''} {proc.stdout or ''} "
    return " rubberband " in text.lower().replace("\n", " ")


def pitch_filter(shift: float, volume: float = 1.0, method: str = "auto") -> tuple[str, str]:
    """构造音量/降调音频滤镜，返回 (afilter, 实际算法)。

    rubberband 用 phase vocoder 改变基频而保持时长与共振峰，音质明显优于
    asetrate+atempo（后者会同时拉伸频谱，产生芯片音）。未编译时明确告警再回退。
    """
    af = f"volume={volume}"
    if shift >= 1.0 or method == "off":
        return af, "none"
    if method == "rubberband" or (method == "auto" and ffmpeg_supports_rubberband()):
        return f"{af},rubberband=pitch={shift:.3f}:tempo=1.0", "rubberband"
    if method == "asetrate":
        return (
            f"{af},asetrate=44100*{shift},aresample=44100,atempo={1 / shift:.3f}",
            "asetrate",
        )
    logger.warning(
        "当前 FFmpeg 未编译 librubberband，男声降调回退 asetrate+atempo（可能出现芯片音）。"
        "如需高质量变调，请换用带 librubberband 的 FFmpeg 构建。"
    )
    return (
        f"{af},asetrate=44100*{shift},aresample=44100,atempo={1 / shift:.3f}",
        "asetrate",
    )


# ---------------------------------------------------------------- 音频连贯化
# 逐句 TTS 的硬拼接会产生「大喘气」割裂感，原因有四：模型每句自带不等长的
# 首尾静音（叠加成忽长忽短的空白）、每句重新起气、concat 是样本级硬切产生
# 波形突变、逐句推理响度不一致。按有声书/播客的行业标准处理：
#   1) 裁掉每句首尾静音，只留少量保护边距（避免吃掉辅音）
#   2) 按句尾标点插入确定时长的停顿，不再依赖模型随机 padding
#   3) 每句首尾淡入淡出，消除咔哒声
#   4) 逐句 RMS 归一化到统一响度，避免句间音量跳变
#   5) 用累计样本数重建字幕时间轴，与最终 wav 严格对齐
AUDIO_RATE = 44100


def _opt(cfg: Config, section: str, key: str, default: Any, cast: Any = float) -> Any:
    """读取配置：允许显式写 0 / False，不会被 `or default` 吞掉。"""
    value = cfg.get(section, key, None)
    return default if value is None else cast(value)


def continuity_settings(cfg: Config) -> dict[str, Any]:
    """连贯化参数集中读取，便于签名与拼接共用同一份语义。"""
    return {
        "enabled": _opt(cfg, "audio", "continuity", True, bool),
        "pause_sentence": _opt(cfg, "audio", "pause_sentence", 0.30),
        "pause_clause": _opt(cfg, "audio", "pause_clause", 0.16),
        "pause_default": _opt(cfg, "audio", "pause_default", 0.24),
        "tail_pause": _opt(cfg, "audio", "tail_pause", 0.12),
        "keep_head_ms": _opt(cfg, "audio", "keep_head_ms", 30, int),
        "keep_tail_ms": _opt(cfg, "audio", "keep_tail_ms", 60, int),
        "silence_threshold_db": _opt(cfg, "audio", "silence_threshold_db", -45.0),
        "fade_ms": _opt(cfg, "audio", "fade_ms", 20, int),
        "rms_target": _opt(cfg, "audio", "rms_target", 3200.0),
    }


def _read_wav_mono(path: Path) -> array.array:
    """读取统一后的 PCM 分段；格式不符直接报错，避免静默降质。"""
    with wave.open(str(path), "rb") as w:
        rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if (rate, channels, width) != (AUDIO_RATE, 1, 2):
        raise TTSError(f"配音分段格式异常（{rate}Hz/{channels}ch/{width * 8}bit）：{path}")
    buf = array.array("h")
    buf.frombytes(raw)
    if sys.byteorder != "little":
        buf.byteswap()
    return buf


def _write_wav_mono(path: Path, samples: array.array) -> None:
    buf = array.array("h", samples)
    if sys.byteorder != "little":
        buf.byteswap()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(AUDIO_RATE)
        w.writeframes(buf.tobytes())


def _rms(samples: array.array) -> float:
    if not samples:
        return 0.0
    return math.sqrt(sum(x * x for x in samples) / len(samples))


def _active_range(
    samples: array.array, *, threshold_db: float,
    keep_head_ms: int, keep_tail_ms: int, win_ms: int = 10,
) -> tuple[int, int]:
    """按窗口 RMS 找真实语音区间；全静音（mock 段）原样返回，不丢段。"""
    n = len(samples)
    win = max(1, int(AUDIO_RATE * win_ms / 1000))
    limit = 32768.0 * (10 ** (threshold_db / 20.0))
    first = last = None
    for i in range(0, n, win):
        if _rms(samples[i:i + win]) >= limit:
            if first is None:
                first = i
            last = min(n, i + win)
    if first is None:
        return 0, n
    head = int(AUDIO_RATE * keep_head_ms / 1000)
    tail = int(AUDIO_RATE * keep_tail_ms / 1000)
    return max(0, first - head), min(n, last + tail)


def _normalize_rms(
    samples: array.array, *, target: float = 3200.0,
    min_gain: float = 0.25, max_gain: float = 2.0,
) -> array.array:
    """逐句响度对齐：最多提升 6dB、最多衰减 12dB，避免放大底噪。

    衰减侧要比提升侧宽松：模型偶尔会吐出明显偏响的句子，若把增益下限
    卡在 -6dB，这类句子仍然盖过其他句子，响度对齐就失效了。
    """
    cur = _rms(samples)
    if cur <= 0 or target <= 0:
        return samples
    gain = min(max_gain, max(min_gain, target / cur))
    if abs(gain - 1.0) < 1e-3:
        return samples
    return array.array("h", (max(-32768, min(32767, int(x * gain))) for x in samples))


def _fade_edges(samples: array.array, *, fade_ms: int) -> array.array:
    """首尾线性淡入淡出，拼接点归零，消除波形突变/咔哒声。"""
    n = len(samples)
    f = min(int(AUDIO_RATE * fade_ms / 1000), n // 2)
    if f <= 0:
        return samples
    out = array.array("h", samples)
    for i in range(f):
        k = i / f
        out[i] = int(out[i] * k)
        out[n - 1 - i] = int(out[n - 1 - i] * k)
    return out


def pause_seconds(text: str, cfg: Config) -> float:
    """按句尾标点给确定时长的自然停顿，取代模型随机 padding。"""
    opt = continuity_settings(cfg)
    tail = str(text or "").rstrip()
    if not tail:
        return opt["pause_default"]
    ch = tail[-1]
    if ch in "。！？!?…":
        return opt["pause_sentence"]
    if ch in "，、；：,;:":
        return opt["pause_clause"]
    return opt["pause_default"]


# Streamlit 任务面板每轮刷新都会重建客户端，音色探测在模块级缓存，
# 避免高频重跑时持续打 CosyVoice 的 /openapi.json、/config 等接口。
_VOICE_CACHE_TTL = 300.0
_voice_cache: dict[tuple[str, str], tuple[float, list[str]]] = {}


def _voice_cache_get(key: tuple[str, str]) -> list[str] | None:
    hit = _voice_cache.get(key)
    if not hit:
        return None
    if time.time() - hit[0] > _VOICE_CACHE_TTL:
        _voice_cache.pop(key, None)
        return None
    return list(hit[1])


def _voice_cache_put(key: tuple[str, str], voices: list[str]) -> None:
    _voice_cache[key] = (time.time(), list(voices))


@dataclass
class Segment:
    text: str
    start: float
    end: float


@dataclass
class TTSResult:
    audio_path: Path
    duration: float
    segments: list[Segment] = field(default_factory=list)
    engine: str = ""
    speaker: str = ""


class TTSError(RuntimeError):
    pass


def split_sentences(text: str, max_len: int = 40) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return []
    parts: list[str] = []
    buf = ""
    for ch in text:
        buf += ch
        if ch in _SENT_END:
            parts.append(buf)
            buf = ""
        elif ch in _SENT_SOFT and len(buf) >= 12:
            parts.append(buf)
            buf = ""
    if buf.strip():
        parts.append(buf)
    merged: list[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if merged and len(merged[-1]) < 8:
            merged[-1] += p
        else:
            merged.append(p)
    out: list[str] = []
    for p in merged:
        while len(p) > max_len:
            cut = max(p.rfind("，", 0, max_len), p.rfind("、", 0, max_len), p.rfind(",", 0, max_len))
            if cut <= 6:
                cut = max_len
            out.append(p[:cut].strip())
            p = p[cut:].lstrip("，,、 ")
        if p:
            out.append(p)
    return out


class CosyVoiceClient:
    def __init__(self, cfg: Config, *, mock: bool = False) -> None:
        self.cfg = cfg
        self.mock = mock
        self.base = str(cfg.get("cosyvoice", "base_url", "http://127.0.0.1:7860")).rstrip("/")
        self.timeout = int(cfg.get("cosyvoice", "timeout", 180) or 180)
        self.session = requests.Session()
        self._protocol: str | None = None
        self._endpoint = ""
        self._param_map: dict[str, str] = {}

    # ------------------------------------------------ 探测
    def health(self) -> tuple[bool, str]:
        if self.mock:
            return True, "mock 模式（不连接真实服务）"
        try:
            r = self.session.get(self.base, timeout=5, allow_redirects=True)
        except requests.ConnectionError:
            return False, f"连不上 {self.base}，请先启动 CosyVoice WebUI"
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"
        proto = self._detect()
        if proto == "openapi":
            return True, f"FastAPI 服务，端点 {self._endpoint}"
        if proto == "gradio":
            return True, f"Gradio WebUI（{self._endpoint}）"
        if proto == "tts":
            return True, f"自定义 TTS 接口 {self._endpoint}"
        return True, f"HTTP {r.status_code} 可访问，但未识别推理接口"

    def _detect(self) -> str | None:
        if self._protocol:
            return self._protocol
        try:
            r = self.session.get(f"{self.base}/openapi.json", timeout=5)
            if r.status_code == 200 and self._pick_openapi(r.json()):
                self._protocol = "openapi"
                return "openapi"
        except Exception:
            pass
        for path in ("/tts", "/api/tts", "/generate"):
            try:
                r = self.session.get(f"{self.base}{path}", timeout=3)
                if r.status_code in (405, 422):
                    self._protocol, self._endpoint = "tts", path
                    return "tts"
            except Exception:
                continue
        # Gradio：/config 存在且含 gradio 字样
        try:
            r = self.session.get(f"{self.base}/config", timeout=5)
            if r.status_code == 200:
                data = r.json()
                # dependencies 是 Gradio /config 的特征字段
                if isinstance(data, dict) and "dependencies" in data:
                    self._protocol = "gradio"
                    self._endpoint = "/gradio_api/call/generate_audio"
                    return "gradio"
                if "gradio" in r.text.lower():
                    self._protocol = "gradio"
                    self._endpoint = "/gradio_api/call/generate_audio"
                    return "gradio"
        except Exception:
            pass
        return None

    def _pick_openapi(self, spec: dict[str, Any]) -> bool:
        paths = spec.get("paths") or {}
        cands: list[tuple[int, str]] = []
        for p, ops in paths.items():
            if "post" not in ops:
                continue
            low = p.lower()
            if "inference" in low or "tts" in low or "synthes" in low:
                pri = 3 if "zero_shot" in low else 2 if "sft" in low else 1
                cands.append((-pri, p))
        if not cands:
            return False
        cands.sort()
        self._endpoint = cands[0][1]
        op = paths[self._endpoint]["post"]
        body = (op.get("requestBody") or {}).get("content") or {}
        names: list[str] = []
        for desc in body.values():
            schema = desc.get("schema") or {}
            ref = schema.get("$ref")
            if ref:
                key = ref.split("/")[-1]
                schema = (spec.get("components", {}).get("schemas", {}) or {}).get(key, {})
            names.extend((schema.get("properties") or {}).keys())
        self._param_map = self._build_param_map(names)
        logger.debug(f"CosyVoice 端点 {self._endpoint}，参数 {names}")
        return True

    @staticmethod
    def _build_param_map(names: list[str]) -> dict[str, str]:
        m: dict[str, str] = {}
        for n in names:
            low = n.lower()
            if low in ("tts_text", "text", "prompt", "content", "input"):
                m["text"] = n
            elif low in ("spk_id", "speaker", "spk", "voice", "speaker_id"):
                m["speaker"] = n
            elif "prompt_wav" in low or low in ("prompt_audio", "ref_audio", "reference_audio"):
                m["prompt_audio"] = n
            elif low in ("prompt_text", "ref_text", "reference_text"):
                m["prompt_text"] = n
            elif low in ("speed", "rate"):
                m["speed"] = n
            elif low in ("stream", "streaming"):
                m["stream"] = n
        if "text" not in m:
            for n in names:
                if "text" in n.lower():
                    m["text"] = n
                    break
        return m

    # ------------------------------------------------ 音色
    def list_voices(self) -> list[str]:
        """音色列表带 5 分钟 TTL；面板高频重跑不会反复探测服务。"""
        key = (self.base, str(self.cfg.get("cosyvoice", "speaker", "") or ""))
        cached = _voice_cache_get(key)
        if cached is not None:
            return cached
        voices = self._probe_voices()
        _voice_cache_put(key, voices)
        return voices

    def _probe_voices(self) -> list[str]:
        """从 CosyVoice 服务读可用音色；失败时用配置/内置列表兜底。"""
        static = [
            "中文女", "中文男", "英文女", "英文男",
            "日语男", "日语女", "韩语女", "粤语女",
        ]
        configured = str(self.cfg.get("cosyvoice", "speaker", "") or "").strip()
        if self.mock:
            return ([configured] if configured else static[:2]) + [
                v for v in static if v != configured
            ]
        try:
            proto = self._detect()
            if proto == "gradio":
                r = self.session.get(f"{self.base}/gradio_api/info", timeout=5)
                if r.status_code == 200:
                    info = r.json()
                    names = self._extract_choices(info, "speaker")
                    if names:
                        return names
            elif proto == "openapi":
                r = self.session.get(f"{self.base}/openapi.json", timeout=5)
                if r.status_code == 200:
                    names = self._extract_choices(r.json(), "speaker")
                    if names:
                        return names
        except Exception:
            pass
        return ([configured] if configured else [static[0]]) + [
            v for v in static if v != configured
        ]

    @staticmethod
    def _extract_choices(schema: Any, key: str) -> list[str]:
        found: list[str] = []

        def walk(node: Any) -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    if str(k).lower() == key.lower() and isinstance(v, dict):
                        for option in (v.get("enum") or v.get("choices") or []):
                            if isinstance(option, (str, int, float)):
                                found.append(str(option))
                    walk(v)
            elif isinstance(node, list):
                for item in node:
                    walk(item)

        walk(schema)
        seen: set[str] = set()
        return [v for v in found if not (v in seen or seen.add(v))]

    # ------------------------------------------------ 合成
    def synthesize_raw(self, text: str, speaker: str = "") -> bytes:
        if self.mock:
            raise TTSError("mock 模式不调用真实 TTS")
        proto = self._detect()
        if proto == "openapi":
            return self._synthesize_openapi(text, speaker)
        if proto == "tts":
            return self._synthesize_tts(text, speaker)
        if proto == "gradio":
            return self._synthesize_gradio(text, speaker)
        raise TTSError(
            f"在 {self.base} 上未找到推理接口。请确认已启动 CosyVoice WebUI（端口 7860）"
        )

    def _speaker(self, speaker: str) -> str:
        return str(speaker or self.cfg.get("cosyvoice", "speaker", "中文女") or "中文女")

    def _synthesize_openapi(self, text: str, speaker: str = "") -> bytes:
        pm = self._param_map
        if "text" not in pm:
            raise TTSError("服务端点找不到文本参数，可能不是 CosyVoice 推理接口")
        data: dict[str, Any] = {pm["text"]: text}
        files: dict[str, Any] = {}
        if "speaker" in pm:
            data[pm["speaker"]] = self._speaker(speaker)
        if "speed" in pm:
            data[pm["speed"]] = str(self.cfg.get("cosyvoice", "speed", 1.0))
        if "stream" in pm:
            data[pm["stream"]] = "false"
        prompt_audio = str(self.cfg.get("cosyvoice", "prompt_wav", "") or "").strip()
        if "prompt_audio" in pm:
            if not prompt_audio or not Path(prompt_audio).is_file():
                raise TTSError(f"该接口需要参考音频，请配置 [cosyvoice].prompt_wav：{pm['prompt_audio']}")
            pa = Path(prompt_audio)
            files[pm["prompt_audio"]] = (pa.name, pa.read_bytes(), "audio/wav")
            if "prompt_text" in pm:
                data[pm["prompt_text"]] = self.cfg.get("cosyvoice", "prompt_text", "") or ""
        r = self.session.post(
            f"{self.base}{self._endpoint}", data=data, files=files or None, timeout=self.timeout
        )
        if r.status_code != 200:
            raise TTSError(f"CosyVoice HTTP {r.status_code}: {r.text[:200]}")
        return self._audio_bytes(r)

    def _synthesize_tts(self, text: str, speaker: str = "") -> bytes:
        payload = {
            "text": text,
            "speaker": self._speaker(speaker),
            "speed": float(self.cfg.get("cosyvoice", "speed", 1.0)),
            "format": "wav",
        }
        if self.cfg.get("cosyvoice", "prompt_wav"):
            payload["prompt_audio"] = self.cfg.get("cosyvoice", "prompt_wav")
            payload["prompt_text"] = self.cfg.get("cosyvoice", "prompt_text", "")
        r = self.session.post(f"{self.base}{self._endpoint}", json=payload, timeout=self.timeout)
        if r.status_code != 200:
            raise TTSError(f"CosyVoice HTTP {r.status_code}: {r.text[:200]}")
        return self._audio_bytes(r)

    def _synthesize_gradio(self, text: str, speaker: str = "") -> bytes:
        """纯 HTTP 调 Gradio（兼容 4.x / 5.x），不依赖 gradio_client。"""
        payload = self._gradio_args(text, speaker)
        last_error = "无响应"
        # Gradio 5.x
        try:
            r = self.session.post(
                f"{self.base}/gradio_api/call/generate_audio",
                json={"data": payload},
                timeout=self.timeout,
            )
            if r.status_code == 200 and "event_id" in r.text:
                event_id = r.json()["event_id"]
                try:
                    return self._gradio_fetch(event_id)
                except TTSError:
                    raise
            last_error = f"HTTP {r.status_code}：{r.text[:200]}"
        except TTSError:
            raise
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            logger.debug(f"Gradio 5 调用失败：{exc}")
        # Gradio 4.x：/run/predict，需要 fn_index
        try:
            cfg = self.session.get(f"{self.base}/config", timeout=5).json()
            fn_index = None
            for i, dep in enumerate(cfg.get("dependencies", [])):
                api_name = dep.get("api_name") or ""
                if "generate_audio" in str(api_name) or i == 0 and len(dep.get("inputs", [])) >= 8:
                    fn_index = i
                    break
            if fn_index is None:
                fn_index = 0
            r = self.session.post(
                f"{self.base}/run/predict",
                json={"fn_index": fn_index, "data": payload},
                timeout=self.timeout,
            )
            if r.status_code == 200:
                audio = self._gradio_parse(r.json())
                if audio:
                    return audio
                last_error = "Gradio 4 响应里没有音频数据"
            else:
                last_error = f"HTTP {r.status_code}：{r.text[:200]}"
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            logger.debug(f"Gradio 4 调用失败：{exc}")
        raise TTSError(
            f"Gradio 接口调用失败（{last_error}）。"
            f"请确认 {self.base} 的 CosyVoice WebUI 已启动且模型加载完成；"
            "详细日志见 storage/cache/cosyvoice.log"
        )

    def _effective_voice(self, speaker: str = "") -> tuple[str, str]:
        """返回该音色实际生效的 (模式, 指令)。

        CosyVoice3 的 3s 复刻/预训练音色模式都会忽略音色名、固定用同一个参考音频，
        因此选中具体音色时自动切到自然语言控制，用 instruct 指定男/女声与语言。
        用户显式配置了 instruct_text 时优先尊重用户设置。
        """
        raw_mode = str(self.cfg.get("cosyvoice", "mode", "预训练音色") or "预训练音色")
        instruct = str(self.cfg.get("cosyvoice", "instruct_text", "") or "").strip()
        wanted = self._speaker(speaker)
        if not instruct and raw_mode in VOICE_IGNORED_MODES and wanted in VOICE_INSTRUCTS:
            return "自然语言控制", VOICE_INSTRUCTS[wanted]
        return raw_mode, instruct

    def _prompt_ref(self) -> str:
        """参考音频指纹：路径+大小+mtime，内容变化必然改变指纹。"""
        raw = str(self.cfg.get("cosyvoice", "prompt_wav", "") or "").strip()
        if not raw:
            return ""
        path = Path(raw).expanduser()
        if not path.is_file():
            return f"{raw}|missing"
        st = path.stat()
        return f"{raw}|{st.st_size}|{int(st.st_mtime)}"

    def voice_signature(self, speaker: str = "") -> str:
        """实际合成配置指纹：任一影响音频的参数变化都必须重合成。

        覆盖推理参数（speed/seed/参考音频）、后处理（volume/pitch）、
        音频连贯化参数和音色指令。v3 起加入 [audio]，旧配音缓存会自动失效一次，
        因为拼接方式变化后音频内容不再相同。
        """
        mode, instruct = self._effective_voice(speaker)
        wanted = self._speaker(speaker)
        payload = {
            "mock": bool(self.mock),
            "speaker": wanted,
            "mode": mode,
            "instruct": instruct,
            "pitch": float(VOICE_PITCH_SHIFT.get(wanted, 1.0)),
            "pitch_method": str(self.cfg.get("cosyvoice", "pitch_method", "auto") or "auto"),
            "speed": float(self.cfg.get("cosyvoice", "speed", 1.0) or 1.0),
            "volume": float(self.cfg.get("cosyvoice", "volume", 1.0) or 1.0),
            "prompt_text": str(self.cfg.get("cosyvoice", "prompt_text", "") or ""),
            "prompt_wav": self._prompt_ref(),
            "seed": int(self.cfg.get("cosyvoice", "seed", 0) or 0),
            "base_url": self.base,
            "audio": continuity_settings(self.cfg),
        }
        return "v3:" + stable_id(json.dumps(payload, ensure_ascii=False, sort_keys=True))

    def _gradio_args(self, text: str, speaker: str = "") -> list[Any]:
        """按 webui.py 的 generate_audio 参数顺序构造 10 个入参。"""
        mode, instruct = self._effective_voice(speaker)
        return [
            text,
            mode,
            self._speaker(speaker),
            self.cfg.get("cosyvoice", "prompt_text", "") or "",
            None,  # prompt_wav_upload（用本地路径时整合包可扩）
            None,  # prompt_wav_record
            instruct,
            int(self.cfg.get("cosyvoice", "seed", 0) or 0),
            False,  # stream=False，拿完整文件
            float(self.cfg.get("cosyvoice", "speed", 1.0)),
        ]

    def _gradio_fetch(self, event_id: str) -> bytes:
        """读 Gradio 5 的 SSE 流，取最终 data 里的音频；error 事件直接暴露服务端错误。"""
        url = f"{self.base}/gradio_api/call/generate_audio/{event_id}"
        current_event = ""
        error_detail = ""
        with self.session.get(url, stream=True, timeout=self.timeout) as r:
            for line in r.iter_lines(decode_unicode=True):
                if not line:
                    continue
                if line.startswith("event:"):
                    current_event = line[6:].strip()
                    continue
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                try:
                    payload = json.loads(raw)
                except ValueError:
                    continue
                if current_event == "error":
                    if payload:
                        error_detail = str(payload)[:500]
                    continue
                audio = self._gradio_parse(payload)
                if audio:
                    return audio
        if current_event == "error":
            tail = f"：{error_detail}" if error_detail and error_detail != "null" else ""
            raise TTSError(
                "CosyVoice 服务端推理失败（Gradio event: error）" + tail
                + "。请查看日志 storage/cache/cosyvoice.log 获取真实错误；"
                + "若使用 CosyVoice3，建议把 [cosyvoice].mode 设为 3s极速复刻。"
            )
        raise TTSError("Gradio 流结束但未拿到音频（未收到 error 事件，请查看 CosyVoice 日志）")

    @staticmethod
    def _gradio_parse(data: Any) -> bytes | None:
        """从 Gradio 返回值里找音频文件/URL/base64。"""
        if isinstance(data, list):
            values = data
        elif isinstance(data, dict):
            raw = data.get("data")
            values = raw if isinstance(raw, list) else [data]
        else:
            return None
        for value in values:
            if isinstance(value, dict):
                path = value.get("path") or value.get("name")
                if path:
                    p = Path(str(path))
                    if p.is_file():
                        return p.read_bytes()
                b64 = str(value.get("data") or "")
                if b64.startswith("data:"):
                    return base64.b64decode(b64.split(",", 1)[1])
                url = value.get("url")
                if url and str(url).startswith("http"):
                    try:
                        return self._fetch_audio_url(str(url))
                    except Exception as exc:
                        logger.warning(f"音频地址不可用，尝试下一个候选：{exc}")
            elif isinstance(value, str) and Path(value).is_file():
                return Path(value).read_bytes()
        return None

    @staticmethod
    def _fetch_audio_url(url: str) -> bytes:
        """下载音频并校验状态码/内容类型，避免把 404 页面当成音频写入。"""
        resp = requests.get(url, timeout=60)
        resp.raise_for_status()
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "html" in ctype or "json" in ctype:
            raise TTSError(f"音频地址返回非音频内容（Content-Type={ctype or '未声明'}）")
        if len(resp.content) < 256:
            raise TTSError(f"音频内容异常短（{len(resp.content)} bytes），拒绝写入")
        return resp.content

    @staticmethod
    def _audio_bytes(r: requests.Response) -> bytes:
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "json" not in ctype and len(r.content) > 1024:
            return r.content
        try:
            data = r.json()
        except Exception as exc:
            raise TTSError(f"无法解析响应（Content-Type={ctype}）") from exc
        if isinstance(data, dict):
            for k in ("audio", "url", "audio_url", "path", "file"):
                v = data.get(k)
                if isinstance(v, str) and v:
                    if v.startswith("http"):
                        return CosyVoiceClient._fetch_audio_url(v)
                    if Path(v).is_file():
                        return Path(v).read_bytes()
            for v in data.values():
                if isinstance(v, list) and v:
                    item = v[0]
                    if isinstance(item, dict) and str(item.get("data", "")).startswith("data:"):
                        return base64.b64decode(str(item["data"]).split(",", 1)[1])
        raise TTSError(f"响应里没有音频数据：{str(data)[:200]}")

    # ------------------------------------------------ 对外主接口
    def synthesize(
        self, text: str, output: Path, *, mock: bool | None = None,
        sentences: list[str] | None = None, speaker: str = "",
        progress: Any | None = None,
    ) -> TTSResult:
        """逐句合成并拼接，返回真实时长与每句时间轴。

        sentences 由分镜 caption 直接传入时，不再二次切分，保证一句对应一个画面。
        progress(i, n, msg) 在每句开始前调用，供上层检查停止/取消信号。
        """
        use_mock = self.mock if mock is None else mock
        output.parent.mkdir(parents=True, exist_ok=True)
        lines = list(sentences or []) if sentences else split_sentences(text)
        if not lines:
            raise TTSError("配音文本为空")

        def report(i: int, n: int, msg: str) -> None:
            if progress:
                progress(i, n, msg)

        tmpdir = output.parent / f".{output.stem}_parts"
        tmpdir.mkdir(exist_ok=True)
        wavs: list[Path] = []
        try:
            if use_mock:
                # mock：每句按字数估算时长，生成静音 wav，用于验证全链路
                for i, s in enumerate(lines, 1):
                    report(i, len(lines), f"合成第 {i}/{len(lines)} 句")
                    dur = max(1.5, len(s) * 0.22)
                    p = tmpdir / f"seg_{i:03d}.wav"
                    run_cmd([
                        ffmpeg_exe(), "-y", "-f", "lavfi", "-i",
                        f"anullsrc=r=44100:cl=mono", "-t", f"{dur:.3f}",
                        "-c:a", "pcm_s16le", str(p),
                    ])
                    wavs.append(p)
                engine = "mock"
            else:
                for i, s in enumerate(lines, 1):
                    report(i, len(lines), f"合成第 {i}/{len(lines)} 句")
                    raw = self.synthesize_raw(s, speaker=speaker)
                    src = tmpdir / f"raw_{i:03d}.bin"
                    src.write_bytes(raw)
                    wav = tmpdir / f"seg_{i:03d}.wav"
                    wanted = self._speaker(speaker)
                    shift = float(VOICE_PITCH_SHIFT.get(wanted, 1.0))
                    method = str(self.cfg.get("cosyvoice", "pitch_method", "auto") or "auto")
                    # 音量改为拼接后整段统一施加，避免逐句处理造成句间响度跳变
                    afilter, used = pitch_filter(shift, 1.0, method)
                    if used == "rubberband" and i == 1:
                        logger.info(f"男声降调：rubberband phase vocoder（pitch={shift}）")
                    run_cmd([
                        ffmpeg_exe(), "-y", "-i", str(src),
                        "-af", afilter,
                        "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le", str(wav),
                    ])
                    wavs.append(wav)
                engine = self._protocol or "cosyvoice"
            return self._assemble(
                wavs, lines, output, engine,
                speaker=self._speaker(speaker) if not use_mock else "mock",
            )
        finally:
            # 清理是「尽力而为」：临时分片删不掉（被占用 / 权限 / 安全策略拦截）
            # 绝不能反过来把 try 里已经成功的配音结果变成异常，更不能让任务静默挂起。
            # 现场曾因批量删除保护拦下 raw_005.bin，导致英文链路中断且锁文件残留。
            leftover = 0
            for p in tmpdir.glob("*"):
                try:
                    p.unlink(missing_ok=True)
                except OSError as exc:
                    leftover += 1
                    logger.warning(f"临时分片清理跳过 {p.name}：{exc}")
            try:
                tmpdir.rmdir()
            except OSError:
                leftover += 1
            if leftover:
                logger.warning(
                    f"配音临时目录仍有 {leftover} 项未清理：{tmpdir.name}（不影响本次结果，下次会自动重试）"
                )

    def _assemble(
        self, wavs: list[Path], sentences: list[str], output: Path,
        engine: str, speaker: str = "", *, smooth: bool | None = None,
    ) -> TTSResult:
        """拼接逐句音频：裁剪首尾静音 → 响度对齐 → 淡化 → 按标点插入停顿。

        旧实现用 ffmpeg concat 硬拼，模型自带的不等长首尾静音叠加成「大喘气」，
        且样本级硬切会产生咔哒声。这里用 PCM 级拼接，并用累计样本数重建时间轴，
        保证字幕/画面与最终 wav 严格对齐（不再依赖逐段 probe_duration 累加误差）。
        """
        opt = continuity_settings(self.cfg)
        do_smooth = opt["enabled"] if smooth is None else bool(smooth)
        parts: list[array.array] = []
        trimmed = 0
        for wav in wavs:
            samples = _read_wav_mono(wav)
            if do_smooth:
                before = len(samples)
                start, end = _active_range(
                    samples,
                    threshold_db=opt["silence_threshold_db"],
                    keep_head_ms=opt["keep_head_ms"],
                    keep_tail_ms=opt["keep_tail_ms"],
                )
                samples = samples[start:end]
                trimmed += before - len(samples)
                samples = _normalize_rms(samples, target=opt["rms_target"])
                samples = _fade_edges(samples, fade_ms=opt["fade_ms"])
            if not samples:
                # 极端情况下也不丢句：保留一个极短静音段维持时间轴
                samples = array.array("h", [0]) * int(AUDIO_RATE * 0.02)
            parts.append(samples)

        out = array.array("h")
        segments: list[Segment] = []
        cursor = 0  # 累计样本数
        zero = array.array("h", [0])
        for i, (text, part) in enumerate(zip(sentences, parts)):
            seg_start = cursor / AUDIO_RATE
            out.extend(part)
            cursor += len(part)
            if do_smooth:
                pause = (
                    opt["tail_pause"] if i == len(parts) - 1
                    else pause_seconds(text, self.cfg)
                )
                n_silence = max(0, int(AUDIO_RATE * pause))
                out.extend(zero * n_silence)
                cursor += n_silence
            # 停顿归入前一句，让画面切换发生在下一句起音处，而不是语音中间
            segments.append(Segment(text=text, start=seg_start, end=cursor / AUDIO_RATE))

        vol = _opt(self.cfg, "cosyvoice", "volume", 1.0)
        if do_smooth and abs(vol - 1.0) > 1e-6:
            out = array.array(
                "h", (max(-32768, min(32767, int(x * vol))) for x in out)
            )
        _write_wav_mono(output, out)
        duration = cursor / AUDIO_RATE
        if do_smooth:
            logger.info(
                f"配音连贯化：裁剪首尾静音 {trimmed / AUDIO_RATE:.2f}s，"
                f"句间停顿按标点分配，逐句响度对齐，首尾淡化 {opt['fade_ms']}ms"
            )
        logger.info(f"配音完成：{output.name}，{duration:.2f}s，{len(segments)} 句，引擎 {engine}")
        return TTSResult(
            audio_path=output, duration=duration, segments=segments,
            engine=engine, speaker=speaker,
        )
