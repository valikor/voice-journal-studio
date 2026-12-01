"""T-001: fast tests for the pure helpers in vjs/textutil.py (lang_of, render_line).

Run: python3 -m pytest tests -q   (or python3 -m unittest tests.test_textutil -v).
Synthetic strings only. No network, no model, no config required: pinyin is stubbed where a gloss needs it."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vjs import textutil  # noqa: E402


class LangOf(unittest.TestCase):
    def test_empty_and_none_are_other(self):
        self.assertEqual(textutil.lang_of(""), "other")
        self.assertEqual(textutil.lang_of(None), "other")

    def test_pure_scripts(self):
        self.assertEqual(textutil.lang_of("hello there"), "en")
        self.assertEqual(textutil.lang_of("你好"), "zh")
        self.assertEqual(textutil.lang_of("hi 你好"), "mixed")

    def test_no_letters_is_other(self):
        self.assertEqual(textutil.lang_of("123 !"), "other")

    def test_count_is_max_one_not_per_word(self):
        # one Chinese char + one English word is still "mixed", never a third kind
        self.assertEqual(textutil.lang_of("好 ok"), "mixed")

    def test_apostrophe_inside_word_is_one_word(self):
        self.assertEqual(textutil.lang_of("don't"), "en")


class RenderLine(unittest.TestCase):
    def test_plain_english_line_is_quoted_with_emoji(self):
        self.assertEqual(textutil.render_line("👧", "hello"), '👧 "hello"')

    def test_sound_pulled_out_before_quote(self):
        self.assertEqual(textutil.render_line("👧", "[crying] Mommy!!"), '👧 *[crying]* "Mommy!!"')

    def test_trailing_sounds_after_quote(self):
        self.assertEqual(textutil.render_line("👧", "Mommy!! [laughs] [giggles]"), '👧 "Mommy!!" *[laughs]* *[giggles]*')

    def test_asterisk_action_is_an_annotation(self):
        self.assertEqual(textutil.render_line("*whispers*", "I see you"), '*whispers* "I see you"')

    def test_sound_text_is_normalised(self):
        # case folded, hyphenated run becomes spaced, so every card spells a sound one way
        self.assertEqual(textutil.render_line("", "[Ding-ding-ding]"), "*[ding ding ding]*")

    def test_sound_as_object_of_sentence_stays_in_quote(self):
        self.assertEqual(textutil.render_line("👧", "When I hear the [woo] that means recess is over"),
                         "👧 \"When I hear the 'woo' that means recess is over\"")

    def test_owner_bracket_mid_sentence_stays_in_quote(self):
        self.assertEqual(textutil.render_line("👧", "please, wear [put on] my pajamas"),
                         '👧 "please, wear [put on] my pajamas"')

    def test_quotes_inside_quote_become_single_quotes(self):
        self.assertEqual(textutil.render_line("👧", 'This one says "players roar"'),
                         "👧 \"This one says 'players roar'\"")

    def test_empty_text(self):
        self.assertEqual(textutil.render_line("", "  "), '""')
        self.assertEqual(textutil.render_line("", None), '""')

    def test_missing_emoji_does_not_print_none(self):
        # F-1: a speaker without an emoji must not leak "None" into the line
        self.assertEqual(textutil.render_line(None, "hello"), '"hello"')
        self.assertEqual(textutil.render_line(None, None), '""')
        self.assertEqual(textutil.render_line(None, "[crying] Mommy!!"), '*[crying]* "Mommy!!"')
        self.assertEqual(textutil.render_line(None, "这是一个机器人", "This is a robot"),
                         '"这是一个机器人" *(This is a robot)*')

    def test_english_line_keeps_ascii_punctuation(self):
        # the Chinese keyboard produces "letters。"; an English sentence keeps English punctuation
        self.assertEqual(textutil.render_line("👧", "letters。ok?"), '👧 "letters. ok?"')

    def test_traditional_is_converted_to_simplified(self):
        self.assertEqual(textutil.render_line("👧", "这是機器人。"), '👧 "这是机器人。"')

    def test_chinese_sentence_with_translation(self):
        self.assertEqual(textutil.render_line("👧", "这是一个机器人", "This is a robot"),
                         '👧 "这是一个机器人" *(This is a robot)*')

    def test_code_switched_line_with_gloss(self):
        # pinyin is stubbed: the dictionary is not installed in a bare checkout
        with mock.patch.object(textutil, "pinyin", lambda s: "FAKE"):
            line = textutil.render_line("", "pick了这个princess妈妈", glosses={"这个": "this"})
        self.assertEqual(line, '"pick 了这个 *(FAKE / this)* princess 妈妈"')

    def test_spaces_between_scripts(self):
        self.assertEqual(textutil.render_line("👧", "Goodbye 机器人"), '👧 "Goodbye 机器人"')

    def test_shorthand_and_sound_expansion_dont_crash_without_config(self):
        # _shorthand swallows a missing/broken config on purpose
        with mock.patch.dict(sys.modules, {"vjs.config": None}):
            self.assertEqual(textutil.render_line("👧", "hi [giggles]"), '👧 "hi" *[giggles]*')


if __name__ == "__main__":
    unittest.main()
