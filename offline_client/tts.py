"""CosyVoice 本地配音客户端（HTTP，无需 gradio_client）。

CosyVoice 生态接口形态不统一，本模块按优先级探测：
  1) FastAPI /openapi.json  -> 官方 api.py（/inference_sft 等）
  2) /tts 简单 REST        -> 部分整合包
  3) Gradio WebUI          -> 官方 webui.py，走 /gradio_api/call 或 /run/predict

逐句合成：每句真实时长直接作为字幕时间轴，不需要 ASR。
"""
from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests
from loguru import logger

from .config import Config, ffmpeg_exe
from .utils import probe_duration, run_cmd

_SENT_END = "。！？!?；;…\n"
_SENT_SOFT = "，,、"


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

    # ------------------------------------------------ 合成
    def synthesize_raw(self, text: str) -> bytes:
        if self.mock:
            raise TTSError("mock 模式不调用真实 TTS")
        proto = self._detect()
        if proto == "openapi":
            return self._synthesize_openapi(text)
        if proto == "tts":
            return self._synthesize_tts(text)
        if proto == "gradio":
            return self._synthesize_gradio(text)
        raise TTSError(
            f"在 {self.base} 上未找到推理接口。请确认已启动 CosyVoice WebUI（端口 7860）"
        )

    def _synthesize_openapi(self, text: str) -> bytes:
        pm = self._param_map
        if "text" not in pm:
            raise TTSError("服务端点找不到文本参数，可能不是 CosyVoice 推理接口")
        data: dict[str, Any] = {pm["text"]: text}
        files: dict[str, Any] = {}
        if "speaker" in pm:
            data[pm["speaker"]] = self.cfg.get("cosyvoice", "speaker", "中文女")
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

    def _synthesize_tts(self, text: str) -> bytes:
        payload = {
            "text": text,
            "speaker": self.cfg.get("cosyvoice", "speaker", "中文女"),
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

    def _synthesize_gradio(self, text: str) -> bytes:
        """纯 HTTP 调 Gradio（兼容 4.x / 5.x），不依赖 gradio_client。"""
        payload = self._gradio_args(text)
        # Gradio 5.x
        try:
            r = self.session.post(
                f"{self.base}/gradio_api/call/generate_audio",
                json={"data": payload},
                timeout=self.timeout,
            )
            if r.status_code == 200 and "event_id" in r.text:
                event_id = r.json()["event_id"]
                return self._gradio_fetch(event_id)
        except Exception as exc:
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
                return self._gradio_parse(r.json())
        except Exception as exc:
            logger.debug(f"Gradio 4 调用失败：{exc}")
        raise TTSError("Gradio 接口调用失败，请确认 CosyVoice WebUI 正常显示并能手动生成音频")

    def _gradio_args(self, text: str) -> list[Any]:
        """按 webui.py 的 generate_audio 参数顺序构造 10 个入参。"""
        mode = self.cfg.get("cosyvoice", "mode", "预训练音色")
        return [
            text,
            mode,
            self.cfg.get("cosyvoice", "speaker", "中文女"),
            self.cfg.get("cosyvoice", "prompt_text", "") or "",
            None,  # prompt_wav_upload（用本地路径时整合包可扩）
            None,  # prompt_wav_record
            self.cfg.get("cosyvoice", "instruct_text", "") or "",
            int(self.cfg.get("cosyvoice", "seed", 0) or 0),
            False,  # stream=False，拿完整文件
            float(self.cfg.get("cosyvoice", "speed", 1.0)),
        ]

    def _gradio_fetch(self, event_id: str) -> bytes:
        """读 Gradio 5 的 SSE 流，取最终 data 里的音频。"""
        url = f"{self.base}/gradio_api/call/generate_audio/{event_id}"
        with self.session.get(url, stream=True, timeout=self.timeout) as r:
            for line in r.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                try:
                    payload = json.loads(raw)
                except ValueError:
                    continue
                audio = self._gradio_parse(payload)
                if audio:
                    return audio
        raise TTSError("Gradio 流结束但未拿到音频")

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
                        return requests.get(str(url), timeout=60).content
                    except Exception:
                        pass
            elif isinstance(value, str) and Path(value).is_file():
                return Path(value).read_bytes()
        return None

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
                        return requests.get(v, timeout=60).content
                    if Path(v).is_file():
                        return Path(v).read_bytes()
            for v in data.values():
                if isinstance(v, list) and v:
                    item = v[0]
                    if isinstance(item, dict) and str(item.get("data", "")).startswith("data:"):
                        return base64.b64decode(str(item["data"]).split(",", 1)[1])
        raise TTSError(f"响应里没有音频数据：{str(data)[:200]}")

    # ------------------------------------------------ 对外主接口
    def synthesize(self, text: str, output: Path, *, mock: bool | None = None) -> TTSResult:
        """逐句合成并拼接，返回真实时长与每句时间轴。"""
        use_mock = self.mock if mock is None else mock
        output.parent.mkdir(parents=True, exist_ok=True)
        sentences = split_sentences(text)
        if not sentences:
            raise TTSError("配音文本为空")

        tmpdir = output.parent / f".{output.stem}_parts"
        tmpdir.mkdir(exist_ok=True)
        wavs: list[Path] = []
        try:
            if use_mock:
                # mock：每句按字数估算时长，生成静音 wav，用于验证全链路
                for i, s in enumerate(sentences):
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
                for i, s in enumerate(sentences):
                    raw = self.synthesize_raw(s)
                    src = tmpdir / f"raw_{i:03d}.bin"
                    src.write_bytes(raw)
                    wav = tmpdir / f"seg_{i:03d}.wav"
                    run_cmd([
                        ffmpeg_exe(), "-y", "-i", str(src),
                        "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le", str(wav),
                    ])
                    wavs.append(wav)
                engine = self._protocol or "cosyvoice"
            return self._assemble(wavs, sentences, output, engine)
        finally:
            for p in tmpdir.glob("*"):
                p.unlink(missing_ok=True)
            try:
                tmpdir.rmdir()
            except OSError:
                pass

    def _assemble(self, wavs: list[Path], sentences: list[str], output: Path, engine: str) -> TTSResult:
        list_file = output.parent / f".{output.stem}_concat.txt"
        list_file.write_text(
            "\n".join(f"file '{str(p.resolve()).replace(chr(92), '/')}'" for p in wavs),
            encoding="utf-8",
        )
        try:
            run_cmd([
                ffmpeg_exe(), "-y", "-f", "concat", "-safe", "0",
                "-i", str(list_file), "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "1", str(output),
            ])
        finally:
            list_file.unlink(missing_ok=True)
        cursor = 0.0
        segments: list[Segment] = []
        for text, wav in zip(sentences, wavs):
            dur = probe_duration(wav)
            segments.append(Segment(text=text, start=cursor, end=cursor + dur))
            cursor += dur
        logger.info(f"配音完成：{output.name}，{cursor:.1f}s，{len(segments)} 句，引擎 {engine}")
        return TTSResult(audio_path=output, duration=cursor, segments=segments, engine=engine)
