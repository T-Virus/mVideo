"""通用工具：日志、子进程、时长探测、稳定 ID、原子落盘、文件指纹。"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

if os.name == "nt":
    import msvcrt
else:
    import fcntl

from loguru import logger

from .config import ffmpeg_exe, ffprobe_exe

# 日志统一格式：时间 | 级别 | 任务 ID | 组件 | 消息。
# 用 callable format 兼容旧版 loguru（0.8 无 patcher），同时补默认值避免缺失键报错。
_LOG_LEVEL = os.environ.get("OFFLINE_CLIENT_LOG", "INFO")
_LOG_DIR = Path(__file__).resolve().parent.parent / "storage" / "logs"


def _log_format(record: dict) -> str:
    extra = record["extra"]
    extra.setdefault("job_id", "-")
    extra.setdefault("component", "app")
    ts = record["time"].strftime("%H:%M:%S")
    level = record["level"].name
    # loguru 不会自动补换行（默认格式串自带末尾 \n），callable 必须自己带上。
    # 关键：callable format 的返回值仍会被 loguru 当作「格式串」做颜色标记解析，
    # 所以消息必须用 {message} 占位符交给 loguru 插值，绝不能用 f-string 拼进来。
    # 否则 instruct 里的 <|endofprompt|>、第三方库回显的 <div>、甚至 "a < b"
    # 都会被当成非法颜色标签抛 ValueError，整条日志从控制台与文件里一起丢失。
    # 时间/级别/任务 ID/组件由可控值构成（job_id 已清洗），预插值安全。
    return (
        f"<green>{ts}</green> | <level>{level:<7}</level> | "
        f"<cyan>{extra['job_id']}</cyan> | <dim>{extra['component']}</dim> | "
        "{message}\n"
    )


def configure_logging() -> None:
    """幂等初始化：stderr + 按天轮转文件，两者格式一致。"""
    logger.remove()
    logger.add(sys.stderr, level=_LOG_LEVEL, format=_log_format)
    try:
        _LOG_DIR.mkdir(parents=True, exist_ok=True)
        logger.add(
            _LOG_DIR / "mvideo_{time:YYYY-MM-DD}.log",
            level=_LOG_LEVEL,
            format=_log_format,
            rotation="10 MB",
            retention="7 days",
            encoding="utf-8",
            delay=True,
        )
    except OSError:
        # 磁盘只读等极端情况下仍保证 stderr 可用
        logger.warning("日志文件无法创建，仅输出到控制台")


@contextmanager
def job_log(job_id: str, component: str = "pipeline"):
    """在一段流水线日志上绑定任务 ID，排障时可按 job 目录过滤。"""
    safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]", "-", str(job_id or "-"))[:40] or "-"
    with logger.contextualize(job_id=safe, component=component):
        yield


class _StdLoggingBridge(logging.Handler):
    """把第三方库（requests / urllib3 等）的标准 logging 转发到 loguru。"""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            logger.log(record.levelno, msg)
        except Exception:
            pass


def bridge_std_logging() -> None:
    """只接管 WARNING 及以上，避免第三方 DEBUG 噪声淹没任务日志。"""
    root = logging.getLogger()
    if any(isinstance(h, _StdLoggingBridge) for h in root.handlers):
        return
    bridge = _StdLoggingBridge(level=logging.WARNING)
    bridge.setFormatter(logging.Formatter("%(name)s: %(message)s"))
    root.addHandler(bridge)


configure_logging()
bridge_std_logging()


def file_fingerprint(path: str | Path, limit: int = 64 * 1024 * 1024) -> str:
    """素材内容指纹：小文件全量哈希，大文件取头尾各 1MB + 文件大小。"""
    path = Path(path)
    h = hashlib.sha256()
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size <= limit:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        else:
            h.update(fh.read(1024 * 1024))
            fh.seek(-1024 * 1024, os.SEEK_END)
            h.update(fh.read(1024 * 1024))
    h.update(str(size).encode("ascii"))
    return h.hexdigest()[:16]


def stable_id(text: str, length: int = 8) -> str:
    """基于内容生成稳定短 ID，用于断点续跑缓存。"""
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:length]


def slug(text: str, limit: int = 24) -> str:
    ascii_part = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text).strip("-")[:limit]
    return ascii_part or "video"


def atomic_write_text(path: str | Path, text: str) -> Path:
    """原子写文本：临时文件 + fsync + replace，进程中断不会留下半截产物。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


def write_json_atomic(path: str | Path, data: Any, *, indent: int = 2) -> Path:
    """所有 JSON 产物的唯一落盘入口。"""
    return atomic_write_text(
        path, json.dumps(data, ensure_ascii=False, indent=indent)
    )


def read_json(path: str | Path, default: Any = None, *, label: str = "") -> Any:
    """安全读 JSON：缺失/空/损坏一律返回 default，按缓存未命中处理。"""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return default
    if not text.strip():
        logger.warning(f"{label or path.name} 内容为空，按缓存未命中处理")
        return default
    try:
        return json.loads(text)
    except (ValueError, TypeError) as exc:
        logger.warning(f"{label or path.name} JSON 损坏（{exc}），按缓存未命中处理")
        return default


def suggest_clip_seconds(zh_caption: str, en_caption: str = "") -> float:
    """按字幕长度估算该段视频的推荐时长（秒），供上传画面时参考。

    基准与脚本提示词同源：中文约 4 字/秒，英文约 2.5 词/秒。
    做双语时取中英两者较大值——同一画面要配两种语言的配音，
    画面按配音适配（短视频定格末帧、长视频裁剪），配音永不变速。
    结果向上取整到 0.5 秒，避免刚好卡在边界；无字幕返回 0。
    """
    import math

    zh = str(zh_caption or "")
    en = str(en_caption or "")
    zh_chars = sum(1 for c in zh if "\u4e00" <= c <= "\u9fff")
    en_words = len(re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?|\d+(?:\.\d+)?", en))
    secs: list[float] = []
    if zh_chars:
        secs.append(zh_chars / 4.0)
    if en_words:
        secs.append(en_words / 2.5)
    if not secs:
        return 0.0
    return max(0.5, math.ceil(max(secs) * 2) / 2)


def video_job_dir(video: str | Path, cfg: Any) -> Path | None:
    """由成片定位任务目录：优先读渲染元信息里的 job_id，旧产物按主题 slug 回退。

    删除成片时必须连同任务目录一起清掉，否则重新生成会复用旧脚本/旧素材，
    表现为「删掉的成片又复活」。返回 None 表示找不到可靠的对应关系。
    """
    path = Path(video)
    meta = read_json(path.parent / f".{path.stem}.render.json", default={}, label="成片渲染元信息")
    jid = str(meta.get("job_id") or "") if isinstance(meta, dict) else ""
    if jid:
        candidate = cfg.path_for("jobs", jid)
        if candidate.is_dir():
            return candidate
    stem = path.stem[:-3] if path.stem.endswith("_en") else path.stem
    matches = [d for d in cfg.path_for("jobs").glob(f"*_{stem}") if d.is_dir()]
    return matches[0] if len(matches) == 1 else None


class JobLock:
    """按任务目录加文件锁：同一主题只允许一个实例写入，避免产物互相覆盖。"""

    def __init__(self, path: str | Path, timeout: float = 10.0) -> None:
        self.path = Path(path)
        self.timeout = float(timeout)
        self._fh = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+b")
        if os.name == "nt" and self._fh.read(1) == b"":
            self._fh.write(b"\0")
            self._fh.flush()
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self._lock()
                return
            except OSError:
                if time.monotonic() >= deadline:
                    self._fh.close()
                    self._fh = None
                    raise RuntimeError(
                        f"另一个实例正在处理同一任务（锁文件 {self.path.name}）。"
                        "请等待其完成，或关闭重复客户端后重试。"
                    ) from None
                time.sleep(0.2)

    def _lock(self) -> None:
        self._fh.seek(0)
        if os.name == "nt":
            msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(self) -> None:
        self._fh.seek(0)
        if os.name == "nt":
            msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            self._unlock()
        finally:
            self._fh.close()
            self._fh = None

    def __enter__(self) -> "JobLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.release()
        return False


def run_cmd(
    args: list[str], *, timeout: int = 1800, capture: bool = True,
    check: bool = True, cwd: str | Path | None = None,
) -> subprocess.CompletedProcess:
    logger.debug("执行: " + " ".join(str(a) for a in args[:10]))
    try:
        proc = subprocess.run(
            args,
            capture_output=capture,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=str(cwd) if cwd else None,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"命令超时（{timeout}s）: {Path(args[0]).name}") from exc
    if check and proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()[-6:]
        raise RuntimeError(
            f"命令失败（exit {proc.returncode}）: {Path(args[0]).name}\n" + "\n".join(tail)
        )
    return proc


_PROBE_CACHE: dict[str, tuple[int, int, float]] = {}


def probe_duration(path: str | Path) -> float:
    """探测音频/视频时长，按（路径、mtime、大小）缓存，同一文件只探一次。

    界面 rerun、合成循环里对同一素材会反复探测；不缓存的话每次都起一个
    ffprobe 子进程，纯浪费。文件被改写后 mtime/大小变化，自动重新探测。
    """
    p = Path(path)
    key = str(p)
    try:
        st_ = p.stat()
        sig = (st_.st_mtime_ns, st_.st_size)
    except OSError:
        sig = None
    if sig:
        hit = _PROBE_CACHE.get(key)
        if hit and hit[:2] == sig:
            return hit[2]
    duration = _probe_duration_raw(p)
    if sig:
        if len(_PROBE_CACHE) >= 512:
            _PROBE_CACHE.clear()
        _PROBE_CACHE[key] = (sig[0], sig[1], duration)
    return duration


def _probe_duration_raw(p: Path) -> float:
    path = str(p)
    probe = ffprobe_exe()
    if probe:
        proc = run_cmd(
            [probe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
            check=False,
        )
        if proc.returncode == 0:
            try:
                return float(proc.stdout.strip())
            except ValueError:
                pass
    proc = run_cmd([ffmpeg_exe(), "-hide_banner", "-i", path], capture=True, timeout=60, check=False)
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", proc.stderr or "")
    if match:
        h, m, s = match.groups()
        return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0


def dir_size(path: str | Path) -> int:
    """目录总字节数（目录不存在返回 0）。"""
    root = Path(path)
    if not root.is_dir():
        return 0
    return sum(f.stat().st_size for f in root.rglob("*") if f.is_file())


def cleanup_storage(cfg, *, now: float | None = None) -> dict[str, Any]:
    """清理可再生成的缓存，返回释放量报告。规则保守，正在用的都不碰：

    - cache/（切片段、clip 缓存）：只删 2 小时前的文件，最坏是下次合成重切/重编码；
    - jobs/：没有任何对应成片、且 24 小时内没动过的目录视为孤儿（失败/半途任务），删除；
    - assets/：没有被任何存活任务引用、且超过 7 天的素材文件，删除。
    """
    import shutil

    now = time.time() if now is None else now
    report: dict[str, Any] = {
        "cache_files": 0, "freed_cache": 0,
        "jobs_removed": 0, "freed_jobs": 0,
        "assets_removed": 0, "freed_assets": 0,
    }
    cache_root = cfg.path_for("cache")
    if cache_root.is_dir():
        for f in cache_root.rglob("*"):
            if not f.is_file() or now - f.stat().st_mtime <= 2 * 3600:
                continue
            size = f.stat().st_size
            try:
                f.unlink()
            except OSError:
                continue
            report["cache_files"] += 1
            report["freed_cache"] += size

    jobs_root = cfg.path_for("jobs")
    out_dir = cfg.path_for("output")
    out_stems = [p.stem for p in out_dir.glob("*.mp4")] if out_dir.is_dir() else []
    if jobs_root.is_dir():
        for jd in jobs_root.iterdir():
            if not jd.is_dir():
                continue
            mtimes = [f.stat().st_mtime for f in jd.rglob("*") if f.is_file()]
            if now - max(mtimes, default=0.0) < 24 * 3600:
                continue  # 近期还在用（可能正在跑），不动
            slug_part = jd.name.split("_", 1)[1] if "_" in jd.name else jd.name
            if any(s == slug_part or s.startswith(slug_part + "_") for s in out_stems):
                continue
            freed = dir_size(jd)
            shutil.rmtree(jd, ignore_errors=True)
            if not jd.exists():
                report["jobs_removed"] += 1
                report["freed_jobs"] += freed

    referenced: set[str] = set()
    if jobs_root.is_dir():
        for aj in jobs_root.glob("*/assets.json"):
            data = read_json(aj, default=[])
            for asset in data if isinstance(data, list) else []:
                if isinstance(asset, dict) and asset.get("path"):
                    try:
                        referenced.add(str(Path(str(asset["path"])).resolve()))
                    except OSError:
                        pass
    assets_root = cfg.path_for("assets")
    if assets_root.is_dir():
        for f in assets_root.rglob("*"):
            if not f.is_file() or now - f.stat().st_mtime <= 7 * 86400:
                continue
            try:
                resolved = str(f.resolve())
            except OSError:
                continue
            if resolved in referenced:
                continue
            size = f.stat().st_size
            try:
                f.unlink()
            except OSError:
                continue
            report["assets_removed"] += 1
            report["freed_assets"] += size
    return report
