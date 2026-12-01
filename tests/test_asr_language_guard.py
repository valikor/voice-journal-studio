"""T-007: tests for the language guard in vjs/asr.py (FOREIGN_SCRIPT, _mean_lp, _recover_language, ALLOWED_LANGS).

Run:  python3 -m unittest tests.test_asr_language_guard -v     (plain unittest; pytest not needed)

vjs/asr.py imports numpy, requests and soundfile at module level, and reads the config (which creates data/)
on import. None of that is installed in a bare checkout, so this file stubs those three modules in sys.modules
before importing vjs.asr, and never calls anything that would use them. `_post` is replaced per test, so no
whisper server, no audio and no network are touched. Synthetic text only.
"""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _stub_import_deps():
    """Put minimal fake numpy / requests / soundfile modules in sys.modules (only if the real ones are absent)."""
    if "numpy" not in sys.modules:
        try:
            import numpy  # noqa: F401
        except ImportError:
            sys.modules["numpy"] = types.ModuleType("numpy")  # only referenced at call time in asr.py
    if "requests" not in sys.modules:
        try:
            import requests  # noqa: F401
        except ImportError:
            req = types.ModuleType("requests")
            req.post = None  # asr._post is always stubbed here; nothing may call the real one
            sys.modules["requests"] = req
    if "soundfile" not in sys.modules:
        try:
            import soundfile  # noqa: F401
        except ImportError:
            sys.modules["soundfile"] = types.ModuleType("soundfile")  # asr._post is stubbed before it writes


_stub_import_deps()
from vjs import asr  # noqa: E402

SAMPLES = "not audio: _post is stubbed in every test"


def res(language, *segments):
    """A whisper response: segments are (start, end, text, avg_logprob)."""
    return {"language": language,
            "segments": [{"start": s, "end": e, "text": t, "avg_logprob": lp} for s, e, t, lp in segments]}


def fake_post(mapping):
    """_post replacement: answers by the forced language (asr._post(a, language, prompt))."""
    def post(a, language="auto", prompt="", temperature=0.0, fmt="verbose_json"):
        return mapping[language]
    return post


class Constants(unittest.TestCase):
    def test_allowed_languages(self):
        self.assertEqual(asr.ALLOWED_LANGS, {"en", "zh", "yue", "es", "fr"})

    def test_foreign_script_detects_korean_japanese_cyrillic_but_not_en_or_zh(self):
        for text in ("안녕하세요", "こんにちは", "привет", "שלום", "สวัสดี"):
            self.assertTrue(asr.FOREIGN_SCRIPT.search(text), text)
        for text in ("hello there", "这是一个机器人", "mixed 中文 and English", "hablo español"):
            self.assertIsNone(asr.FOREIGN_SCRIPT.search(text), text)


class MeanLp(unittest.TestCase):
    def test_no_data_is_minus_nine(self):
        self.assertEqual(asr._mean_lp({}), -9.0)
        self.assertEqual(asr._mean_lp({"segments": []}), -9.0)
        self.assertEqual(asr._mean_lp({"segments": [{"text": "hi"}]}), -9.0)          # no avg_logprob at all
        self.assertEqual(asr._mean_lp({"segments": [{"text": "a", "avg_logprob": None}]}), -9.0)

    def test_average_skips_missing_values(self):
        self.assertAlmostEqual(asr._mean_lp({"segments": [{"avg_logprob": -0.1}, {"avg_logprob": -0.3}]}), -0.2)
        self.assertAlmostEqual(asr._mean_lp({"segments": [{"avg_logprob": -0.4}, {"avg_logprob": None}]}), -0.4)


class RecoverLanguage(unittest.TestCase):
    foreign = res("ko", (0.5, 2.0, "안녕하세요 여러분", -0.3))

    def test_confident_english_retry_is_kept(self):
        en = res("en", (0.0, 1.5, "hello", -0.2))
        zh = res("zh", (0.0, 1.5, "你好", -0.9))
        with mock.patch.object(asr, "_post", side_effect=fake_post({"en": en, "zh": zh})):
            out = asr._recover_language(SAMPLES, "prompt", self.foreign)
        self.assertIs(out, en)

    def test_best_confident_retry_wins(self):
        en = res("en", (0.0, 1.5, "hello", -0.5))
        zh = res("zh", (0.0, 1.5, "你好大家", -0.1))
        with mock.patch.object(asr, "_post", side_effect=fake_post({"en": en, "zh": zh})):
            out = asr._recover_language(SAMPLES, "", self.foreign)
        self.assertIs(out, zh)

    def test_foreign_script_retry_is_dropped(self):
        # neither retry is usable: en comes back as Korean too, zh as Japanese → one [inaudible] over the original span
        en = res("en", (0.0, 1.5, "안녕", -0.1))
        zh = res("zh", (0.0, 1.5, "こんにちは", -0.1))
        original = res("ko", (1.25, 3.75, "안녕하세요", -0.3))
        with mock.patch.object(asr, "_post", side_effect=fake_post({"en": en, "zh": zh})):
            out = asr._recover_language(SAMPLES, "", original)
        self.assertEqual(out["language"], "")
        self.assertEqual(len(out["segments"]), 1)
        seg = out["segments"][0]
        self.assertEqual(seg["text"], "[inaudible]")
        self.assertEqual((seg["start"], seg["end"]), (1.25, 3.75))

    def test_low_logprob_retry_is_not_kept(self):
        # the guard keeps a retry only when its mean logprob is above -0.8; -0.8 itself is not kept (asr.py: `> -0.8`)
        en = res("en", (0.0, 1.5, "mm hmm", -0.85))
        zh = res("zh", (0.0, 1.5, "嗯", -0.8))
        original = res("ru", (2.0, 4.5, "привет", -0.4))
        with mock.patch.object(asr, "_post", side_effect=fake_post({"en": en, "zh": zh})):
            out = asr._recover_language(SAMPLES, "", original)
        self.assertEqual(out["segments"], [{"start": 2.0, "end": 4.5, "text": "[inaudible]",
                                            "avg_logprob": -1.0, "no_speech_prob": 0.0}])

    def test_just_above_threshold_is_kept(self):
        en = res("en", (0.0, 1.5, "okay", -0.75))
        zh = res("zh", (0.0, 1.5, "嗯", -3.0))
        with mock.patch.object(asr, "_post", side_effect=fake_post({"en": en, "zh": zh})):
            out = asr._recover_language(SAMPLES, "", self.foreign)
        self.assertIs(out, en)

    def test_retry_that_raises_is_skipped(self):
        zh = res("zh", (0.0, 1.5, "你好", -0.2))

        def post(a, language="auto", prompt="", temperature=0.0, fmt="verbose_json"):
            if language == "en":
                raise ConnectionError("whisper-server went away")
            return zh

        with mock.patch.object(asr, "_post", side_effect=post):
            out = asr._recover_language(SAMPLES, "", self.foreign)
        self.assertIs(out, zh)

    def test_a_retry_with_no_logprob_counts_as_unconfident(self):
        # _mean_lp of a retry with no avg_logprob is -9.0 → dropped, even though a retry succeeded
        en = res("en", (0.0, 1.5, "hello", None))
        zh = res("zh", (0.0, 1.5, "你好", None))
        with mock.patch.object(asr, "_post", side_effect=fake_post({"en": en, "zh": zh})):
            out = asr._recover_language(SAMPLES, "", self.foreign)
        self.assertEqual([s["text"] for s in out["segments"]], ["[inaudible]"])

    def test_both_retries_fail_entirely(self):
        def post(a, language="auto", prompt="", temperature=0.0, fmt="verbose_json"):
            raise OSError("connection refused")

        original = res("ko", (0.0, 1.0, "안녕", -0.2), (1.0, 2.5, "또 안녕", -0.2))
        with mock.patch.object(asr, "_post", side_effect=post):
            out = asr._recover_language(SAMPLES, "", original)
        self.assertEqual(out["segments"][0]["text"], "[inaudible]")
        self.assertEqual((out["segments"][0]["start"], out["segments"][0]["end"]), (0.0, 2.5))  # first start → last end
        self.assertEqual(len(out["segments"]), 1)

    def test_empty_segment_list_is_returned_unchanged(self):
        empty = {"language": "ko", "segments": []}
        with mock.patch.object(asr, "_post", side_effect=AssertionError("no retry needed for nothing")):
            self.assertIs(asr._recover_language(SAMPLES, "", empty), empty)
        nothing = {"language": "ko"}
        with mock.patch.object(asr, "_post", side_effect=AssertionError("no retry needed for nothing")):
            self.assertIs(asr._recover_language(SAMPLES, "", nothing), nothing)

    def test_prompt_and_samples_are_passed_through(self):
        seen, en = [], res("en", (0.0, 1.0, "hello", -0.1))

        def post(a, language="auto", prompt="", temperature=0.0, fmt="verbose_json"):
            seen.append((a, language, prompt))
            return en

        with mock.patch.object(asr, "_post", side_effect=post):
            asr._recover_language(SAMPLES, "household words", self.foreign)
        self.assertEqual(seen, [(SAMPLES, "en", "household words"), (SAMPLES, "zh", "household words")])


if __name__ == "__main__":
    unittest.main()
