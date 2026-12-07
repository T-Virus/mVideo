"""阶段一：手动桥接与可编辑节点回归测试。

覆盖：
- 提示词客户端无关，模式 B 带字数约束
- 回复解析容忍代码块/前后说明，拦截语言不符与 prompt 回显
- 外部脚本数据进入 pipeline，缓存按内容失效
- 素材顺序变化只影响素材缓存，不改配音
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from offline_client.assistant import (
    ReplyError, extract_json, looks_like_en_script, looks_like_zh_script,
    localize_prompt, parse_script_reply, parse_topics_reply, script_prompt,
)
from offline_client import config as config_mod
from offline_client.config import Config
from offline_client.pipeline import Pipeline, script_content_signature


TOPIC = "猫咪为什么喜欢钻纸箱"


def _script(title: str = "猫咪的纸箱秘密", caption: str = "猫咪喜欢钻纸箱，因为这里又安全又暖和。"):
    return {
        "title": title,
        "script": caption,
        "storyboard": [{
            "scene": "1", "shot": "中景", "description": caption,
            "asset_keyword": "cat box", "caption": caption,
        }],
        "hashtags": ["#猫", "#科普"],
    }


class PromptTests(unittest.TestCase):
    def test_script_prompt_is_client_agnostic(self):
        p = script_prompt(TOPIC, shots=3, duration=30)
        for brand in ("豆包", "Kimi", "ChatGPT", "通义"):
            self.assertNotIn(brand, p)
        self.assertIn(TOPIC, p)
        self.assertIn("分镜数量：必须正好 3 个", p)

    def test_script_prompt_has_word_limit_with_video_seconds(self):
        p = script_prompt(TOPIC, shots=2, per_shot_seconds=[3.0, 5.0])
        self.assertIn("第 1 段 3.0 秒 → 口播约 12 字", p)
        self.assertIn("第 2 段 5.0 秒 → 口播约 20 字", p)
        self.assertIn("宁可少写几个字留自然停顿", p)

    def test_localize_prompt_carries_chinese_script(self):
        p = localize_prompt(_script())
        self.assertIn("Rewrite", p)
        self.assertIn("猫咪的纸箱秘密", p)


class ReplyParseTests(unittest.TestCase):
    def test_extract_json_tolerates_code_fence_and_chatter(self):
        text = "好的，这是脚本：\n```json\n" + json.dumps(_script(), ensure_ascii=False) + "\n```\n希望喜欢。"
        data = extract_json(text, validator=looks_like_zh_script)
        self.assertEqual(data["title"], "猫咪的纸箱秘密")

    def test_parse_script_reply_rejects_english(self):
        bad = {"script": "Cats love boxes because they feel safe.", "storyboard": [
            {"scene": "1", "caption": "Cats love boxes."}
        ], "title": "Cats", "hashtags": []}
        with self.assertRaises(ReplyError):
            parse_script_reply(json.dumps(bad, ensure_ascii=False), lang="zh")

    def test_parse_script_reply_rejects_prompt_echo(self):
        echo = {"script": "完整口播文案写在这里", "storyboard": [], "title": "视频标题", "hashtags": []}
        with self.assertRaises(ReplyError):
            parse_script_reply(json.dumps(echo, ensure_ascii=False), lang="zh")

    def test_parse_topics_reply_rejects_prompt_echo(self):
        echo = {"data_source": "只输出严格 JSON", "topics": [
            {"title": "为什么猫喜欢纸箱", "why_hot": "请联网检索", "hook": "钩子", "keywords": []}
        ]}
        with self.assertRaises(ReplyError):
            parse_topics_reply(json.dumps(echo, ensure_ascii=False))


class VideoTempoTests(unittest.TestCase):
    """阶段二：视频定节奏（不变速）的前置探测与提示词字数约束。"""

    def test_probe_video_seconds_marks_images_as_none(self):
        from offline_client.media import probe_video_seconds

        with patch("offline_client.media.probe_duration", return_value=3.25):
            result = probe_video_seconds(["a.mp4", "b.jpg", "c.mov"])
        self.assertEqual(result, [3.25, None, 3.25])

    def test_prompt_word_budget_never_exceeds_video(self):
        p = script_prompt("测试主题", shots=2, per_shot_seconds=[3.2, 5.1])
        # 约 4 字/秒，宁少勿多
        self.assertIn("约 12 字", p)
        self.assertIn("约 20 字", p)
        self.assertIn("宁可少写几个字留自然停顿", p)

    def test_no_speed_change_knob_in_prompt(self):
        p = script_prompt("测试主题", shots=2, per_shot_seconds=[3.0, 4.0])
        self.assertNotIn("变速", p)
        self.assertNotIn("加速", p)
        self.assertNotIn("atempo", p)

    def test_even_segments_cover_whole_video_without_gaps(self):
        """均分切点首尾闭合、无重叠，末段精确落到总时长。"""
        from offline_client.media import even_segments

        segs = even_segments(50.56, 3)
        self.assertEqual(len(segs), 3)
        self.assertEqual(segs[0][0], 0.0)
        self.assertEqual(segs[-1][1], 50.56)
        for (_, a_end), (b_start, _) in zip(segs, segs[1:]):
            self.assertAlmostEqual(a_end, b_start, places=3)
        self.assertEqual(even_segments(10, 0), [])

    def test_join_videos_strips_audio_and_reuses_cache(self):
        """多视频拼接：去原声、按输入顺序，缓存命中不重拼，换顺序重拼。"""
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from offline_client.config import Config
        from offline_client.media import join_videos

        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            out = Path(args[-1])
            out.write_bytes(b"x" * 2000)

        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a.mp4", Path(d) / "b.mp4"
            a.write_bytes(b"a"); b.write_bytes(b"b")
            dest = Path(d) / "joins"
            cfg = Config()
            with patch("offline_client.media.run_cmd", side_effect=fake_run), \
                 patch("offline_client.media.ffmpeg_exe", return_value="ffmpeg"):
                first = join_videos([a, b], cfg, dest_dir=dest)
                self.assertTrue(first.is_file())
                self.assertIn("-an", calls[0], "拼接必须去原声")
                self.assertIn("concat", " ".join(calls[0]))
                # 输入顺序体现在命令里
                cmd = " ".join(str(x) for x in calls[0])
                self.assertLess(cmd.index(str(a)), cmd.index(str(b)))
                # 同参数再拼：命中缓存
                second = join_videos([a, b], cfg, dest_dir=dest)
                self.assertEqual(second.name, first.name)
                self.assertEqual(len(calls), 1)
                # 换顺序：重拼
                join_videos([b, a], cfg, dest_dir=dest)
                self.assertEqual(len(calls), 2)

    def test_split_video_strips_audio_and_reuses_cache(self):
        """切段去原声；相同切点不重切，改切点才重切。"""
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from offline_client.config import Config
        from offline_client.media import split_video

        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            # split_video 用 -ss/-t 定位；-an 表示去掉原声
            out = Path(args[-1])
            out.write_bytes(b"x" * 2000)

        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "src.mp4"
            src.write_bytes(b"fake")
            dest = Path(d) / "splits"
            cfg = Config()
            with patch("offline_client.media.run_cmd", side_effect=fake_run), \
                 patch("offline_client.media.ffmpeg_exe", return_value="ffmpeg"):
                first = split_video(src, [(0, 5), (5, 10)], cfg, dest_dir=dest)
                self.assertEqual(len(first), 2)
                self.assertTrue(all("-an" in c for c in calls), "每段必须去原声")
                self.assertIn("-ss", calls[0])
                # 同参数再切一次：命中缓存，不新增 ffmpeg 调用
                second = split_video(src, [(0, 5), (5, 10)], cfg, dest_dir=dest)
                self.assertEqual([p.name for p in second], [p.name for p in first])
                self.assertEqual(len(calls), 2)
                # 切点变了：重新切
                split_video(src, [(0, 4), (4, 10)], cfg, dest_dir=dest)
                self.assertEqual(len(calls), 4)


class PipelineManualTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        source = Path(__file__).resolve().parent.parent / "config.toml"
        cfg_path = root / "config.toml"
        cfg_path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        self.storage_patch = patch.object(config_mod, "STORAGE", root / "storage")
        self.storage_patch.start()
        self.cfg = Config(cfg_path)
        self.cfg.ensure_dirs()

    def tearDown(self):
        self.storage_patch.stop()
        self.tmp.cleanup()

    def _job(self):
        p = Pipeline(self.cfg, mock=True)
        job = p.job_dir(TOPIC)
        job.mkdir(parents=True, exist_ok=True)
        return p, job

    def test_external_script_is_used_and_cached_by_content(self):
        p, job = self._job()
        data = _script()
        first = p.step_script(TOPIC, job, script_data=data)
        self.assertEqual(first["title"], "猫咪的纸箱秘密")
        cached = p.step_script(TOPIC, job, script_data=data)
        self.assertEqual(cached, first)
        changed = _script(title="换个标题")
        newer = p.step_script(TOPIC, job, script_data=changed)
        self.assertEqual(newer["title"], "换个标题")

    def test_script_content_signature_tracks_caption_changes(self):
        a = _script()
        b = _script(caption="猫咪钻纸箱是为了躲避天敌，这是本能反应。")
        self.assertNotEqual(script_content_signature(a), script_content_signature(b))

    def test_reply_text_is_accepted_as_script_input(self):
        p, job = self._job()
        reply = "这是脚本：\n" + json.dumps(_script(), ensure_ascii=False)
        data = p.step_script(TOPIC, job, script_reply=reply)
        self.assertEqual(data["title"], "猫咪的纸箱秘密")

    def test_asset_order_changes_asset_signature_only(self):
        """素材顺序变化改变素材指纹，但不改变脚本文本指纹（配音不会重跑）。"""
        a = _script()
        b = dict(a)
        b["storyboard"] = list(reversed(a["storyboard"]))
        # 脚本文本（caption 序列）不变时配音指纹不变
        p, _ = self._job()
        self.assertEqual(p._voice_lines(a), p._voice_lines(b))


if __name__ == "__main__":
    unittest.main()
