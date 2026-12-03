"""运行时健壮性回归：日志特殊字符、临时清理容错、残留锁自愈。

现场背景（2026-12-03 一次真实双语任务）：
1. instruct 含 ``<|endofprompt|>``，被 loguru 当成颜色标签抛 ValueError，
   整条「音色生效配置」从控制台与文件日志里一起丢失，并刷出 4 段 Traceback。
2. 英文配音完成后清理 ``.voice_en_parts`` 时，第 5 个 raw 分片被环境的
   批量删除保护拦下；``finally`` 无异常兜底，已成功的配音结果被清理异常
   覆盖，任务静默挂起，英文成片缺失、锁文件与临时目录残留。

这两类问题 mock 全链路（不产生真实 instruct / 不触发删除保护）覆盖不到，
因此在这里用最小复现固化防线。
"""
from __future__ import annotations

import inspect
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from loguru import logger

from offline_client import tts
from offline_client.config import Config
from offline_client.utils import JobLock, _log_format, job_log

ROOT = Path(__file__).resolve().parent.parent


def _client(cfg: Config) -> tts.CosyVoiceClient:
    """绕过 __init__（避免探测 CosyVoice 服务），synthesize 只需 cfg/mock。"""
    client = object.__new__(tts.CosyVoiceClient)
    client.cfg = cfg
    client.mock = True
    return client


class LogFormatTests(unittest.TestCase):
    """callable format 的返回值仍会被 loguru 做颜色标记解析。"""

    def test_special_tokens_survive_console_sink(self):
        captured: list[str] = []
        hid = logger.add(captured.append, level="INFO", format=_log_format)
        try:
            msg = (
                "instruct=You are a helpful assistant. 请用自然女声朗读。<|endofprompt|> "
                "另有 <div> / a < b / {not_a_field}"
            )
            logger.info(msg)
        finally:
            logger.remove(hid)
        self.assertEqual(len(captured), 1, "日志被 loguru 颜色解析异常吞掉了")
        for token in ("<|endofprompt|>", "<div>", "a < b", "{not_a_field}"):
            self.assertIn(token, captured[0], f"日志内容被截断：{token}")
        self.assertTrue(captured[0].endswith("\n"), "callable format 必须自带换行")

    def test_special_tokens_survive_file_sink(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "app.log"
            hid = logger.add(str(path), level="INFO", format=_log_format, delay=False)
            try:
                logger.info("配置：<|endofprompt|> 与 <red> 都不该被颜色解析器吃掉")
            finally:
                logger.remove(hid)
            text = path.read_text(encoding="utf-8")
            self.assertIn("<|endofprompt|>", text)
            self.assertIn("<red>", text)
            self.assertNotIn("ValueError", text)
            self.assertNotIn("Logging error", text)

    def test_format_uses_message_placeholder(self):
        """防回归：消息绝不能被 f-string 预插值进返回值。"""
        src = inspect.getsource(_log_format)
        self.assertIn('"{message}\\n"', src)
        self.assertNotIn("record['message']", src)
        self.assertNotIn('record["message"]', src)

    def test_job_log_fields_present(self):
        captured: list[str] = []
        hid = logger.add(captured.append, level="INFO", format=_log_format)
        try:
            with job_log("任务A", "pipeline"):
                logger.info("普通消息")
        finally:
            logger.remove(hid)
        self.assertEqual(len(captured), 1)
        for field in ("任务A", "pipeline", "普通消息"):
            self.assertIn(field, captured[0])


class CleanupResilienceTests(unittest.TestCase):
    """清理是尽力而为，不能反过来毁掉已经成功的产物。"""

    def test_blocked_unlink_does_not_break_tts(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cfg = Config(ROOT / "config.toml")
            client = _client(cfg)
            original_unlink = Path.unlink

            def blocked_unlink(self: Path, *args, **kwargs):
                # 只拦临时分片目录，模拟环境的批量删除保护
                if "_parts" in self.parent.name:
                    raise OSError("模拟批量删除保护拦截")
                return original_unlink(self, *args, **kwargs)

            warnings: list[str] = []
            hid = logger.add(
                lambda m: warnings.append(str(m)), level="WARNING", format="{message}"
            )
            try:
                with patch.object(Path, "unlink", blocked_unlink):
                    result = client.synthesize(
                        "第一句。第二句。", root / "voice.wav",
                        mock=True, sentences=["第一句。", "第二句。"],
                    )
            finally:
                logger.remove(hid)

            # 主流程必须正常返回，不能因清理失败而抛异常/挂起
            self.assertGreater(result.duration, 0.0)
            self.assertEqual(len(result.segments), 2)
            self.assertTrue((root / "voice.wav").exists())
            self.assertGreater((root / "voice.wav").stat().st_size, 1000)
            self.assertTrue(
                any("清理" in w for w in warnings),
                f"清理失败应留下可排障的 warning，实际：{warnings}",
            )

    def test_stale_lock_file_does_not_block_new_task(self):
        """上次进程被强杀留下锁文件时，新任务仍能加锁（OS 锁随进程释放）。"""
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / ".pipeline.lock"
            path.write_bytes(b"\0")
            lock = JobLock(path, timeout=2.0)
            lock.acquire()
            try:
                self.assertTrue(path.exists())
            finally:
                lock.release()


if __name__ == "__main__":
    unittest.main()
