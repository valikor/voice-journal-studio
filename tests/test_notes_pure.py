"""T-001: fast tests for the pure helpers norm() and verify() in vjs/notes.py.

Run: python3 -m pytest tests -q   (or python3 -m unittest tests.test_notes_pure -v).
No DB: verify() takes the card lines explicitly and `generic` is passed as an explicit set, so there is no query
(F-3); tests that must prove no query happens patch vjs.db.rows to raise."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vjs import notes  # noqa: E402

NO_GENERIC = set()


def card(*rows):
    return [{"speaker": s, "text": t} for s, t in rows]


class Norm(unittest.TestCase):
    def test_lowercases_and_collapses_punctuation(self):
        self.assertEqual(notes.norm("Hello,  World!!"), "hello world")

    def test_keeps_chinese(self):
        self.assertEqual(notes.norm("你好。Hello!"), "你好 hello")

    def test_empty_and_none(self):
        self.assertEqual(notes.norm(""), "")
        self.assertEqual(notes.norm(None), "")

    def test_punctuation_only_is_empty(self):
        self.assertEqual(notes.norm("... ---"), "")


class Verify(unittest.TestCase):
    def test_empty_note_fails(self):
        self.assertEqual(notes.verify("", card(("kid", "hello"))), (False, ["empty"]))
        self.assertEqual(notes.verify(None, card(("kid", "hello"))), (False, ["empty"]))
        self.assertEqual(notes.verify("  ", card(("kid", "hello")), detail=True), (False, ["empty"], []))

    def test_quote_on_the_card_passes(self):
        lines = card(("kid", "hello there"))
        self.assertEqual(notes.verify("She says 'hello there'.", lines), (True, []))

    def test_quote_not_on_the_card_fails(self):
        ok, why = notes.verify("She says 'goodbye now'.", card(("kid", "hello there")))
        self.assertFalse(ok)
        self.assertTrue(why[0].startswith("quote not on the card"))

    def test_confidence_adverb_fails(self):
        ok, why = notes.verify("She says it boldly.", card(("kid", "hello there")))
        self.assertFalse(ok)
        self.assertTrue(why[0].startswith("unsupported confidence adverb"))

    def test_adult_line_attributed_to_her_fails(self):
        # the owner's 2026-10-25 example, reduced to synthetic lines
        lines = card(("kid", "red and brown coffee!"), ("dad", "don't touch that button."))
        ok, why = notes.verify("She says 'red and brown coffee!' then 'don't touch that button.'", lines)
        self.assertFalse(ok)
        self.assertTrue(any("attributed to her but spoken by dad" in w for w in why))

    def test_same_line_by_her_is_fine(self):
        lines = card(("kid", "red and brown coffee!"), ("dad", "don't touch that button."))
        self.assertTrue(notes.verify("She says 'red and brown coffee!'", lines)[0])

    def test_mandarin_claim_over_english_quote_fails(self):
        ok, why = notes.verify("She declares 'Now' in Mandarin.", card(("kid", "Now")))
        self.assertFalse(ok)
        self.assertTrue(any("says Mandarin/Chinese but the quoted words are English" in w for w in why))

    def test_english_claim_over_chinese_quote_fails(self):
        ok, why = notes.verify("She says '我吃饱了' in English.", card(("kid", "我吃饱了")))
        self.assertFalse(ok)
        self.assertTrue(any("says English but the quoted words are Chinese" in w for w in why))

    def test_mandarin_claim_on_english_card_fails(self):
        ok, why = notes.verify("She mentions Mandarin here.", card(("kid", "hello")))
        self.assertFalse(ok)
        self.assertTrue(any("card has no Chinese" in w for w in why))

    def test_chinese_claim_with_chinese_quote_passes(self):
        self.assertTrue(notes.verify("She says '我吃饱了' in Chinese.", card(("kid", "我吃饱了"), ("dad", "Good.")))[0])

    def test_generic_words_do_not_trigger_soft(self):
        lines = card(("kid", "hello there"))
        self.assertEqual(notes.verify("She says 'hello there'.", lines, NO_GENERIC, detail=True), (True, [], []))

    def test_rare_words_not_on_card_are_soft_not_hard(self):
        lines = card(("kid", "hello there"))
        ok, hard, soft = notes.verify("She says 'hello there' — a wonderland of foxes.", lines, NO_GENERIC, detail=True)
        self.assertTrue(ok)
        self.assertEqual(hard, [])
        self.assertTrue(soft and soft[0].startswith("content not on the card"))
        self.assertIn("foxes", soft[0])

    def test_english_quote_on_chinese_card_is_soft_translation(self):
        # an English rendering of her Chinese is a translation, not a quote to verify
        ok, hard, soft = notes.verify("She says 'I am full'.", card(("kid", "我吃饱了")), NO_GENERIC, detail=True)
        self.assertTrue(ok)
        self.assertTrue(soft and soft[0].startswith("translation not checkable"))

    def test_short_quote_is_ignored(self):
        # F-2 (left as is): quotes whose normalised form is under 3 chars are not checked
        self.assertTrue(notes.verify("She says 'ok'.", card(("kid", "hello")), NO_GENERIC)[0])


class GenericPassedIn(unittest.TestCase):
    """F-3: verify() touches the database only when `generic` is left as None, and an explicit empty set is respected."""

    def test_passed_set_never_reads_the_db(self):
        with mock.patch("vjs.db.rows", side_effect=AssertionError("read the database")):
            ok, hard, soft = notes.verify("She says 'hello there' — a wonderland of foxes.",
                                          card(("kid", "hello there")), set(), detail=True)
        self.assertTrue(ok)
        self.assertEqual(hard, [])
        self.assertTrue(soft and soft[0].startswith("content not on the card"))  # an empty set: every word counts

    def test_passing_generic_vocab_byte_for_byte_does_not_hit_the_db_again(self):
        with mock.patch.object(notes, "_GENERIC", set()):  # as if generic_vocab() had run
            with mock.patch("vjs.db.rows", side_effect=AssertionError("read the database")):
                self.assertTrue(notes.verify("She says 'hello there'.", card(("kid", "hello there")),
                                             notes.generic_vocab())[0])

    def test_empty_set_is_not_replaced_by_the_db_words(self):
        lines = card(("kid", "hello there"))
        note = "She says 'hello there' — a wonderland of foxes."
        with mock.patch.object(notes, "_GENERIC", {"wonderland", "foxes"}), \
                mock.patch("vjs.db.rows", side_effect=AssertionError("read the database")):
            self.assertEqual(notes.verify(note, lines, set(), detail=True), (True, [], ["content not on the card: foxes, wonderland"]))
            self.assertEqual(notes.verify(note, lines, detail=True), (True, [], []))  # None: the cached DB words apply

    def test_default_none_reads_the_db_once(self):
        # generic_vocab() reads the DB once per process: 25+ notes with the same word make it "generic"
        calls = []

        def rows(sql, *args):
            calls.append(sql)
            return [{"why": "wonderful"} for _ in range(25)] + [{"why": "foxes"}]

        with mock.patch.object(notes, "_GENERIC", None), mock.patch("vjs.db.rows", side_effect=rows):
            self.assertEqual(notes.generic_vocab(), {"wonderful"})
            self.assertEqual(notes.generic_vocab(), {"wonderful"})
            self.assertEqual(notes.verify("She says 'hello there' — wonderful.", card(("kid", "hello there")), detail=True),
                             (True, [], []))  # None → generic_vocab(), not a fresh query
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
