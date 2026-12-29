"""The key of a provider is found and taken out in whatever way the provider wrote it."""

from __future__ import annotations

import base64
import json
import random
import string
import time
import unittest

from plotarmor.models.keys import REDACTED, contains_key_in_answer, without_key
from tests.key_forms import forms

KEYS = ("sk-secret", "sk-or-v1-0123456789abcdef", "k+/=._~k+/=._~", "a.b*c(d)e[f]g")


class KeysTest(unittest.TestCase):
    def test_each_way_of_writing_it_is_taken_out(self) -> None:
        for key in KEYS:
            for name, form in forms(key).items():
                with self.subTest(key=key, form=name):
                    for given in (f"It is {form}, he said.", json.loads(f'"It is {form}, he said."')):
                        text, found = without_key(key, given)
                        self.assertTrue(found)
                        self.assertIn(REDACTED, text)
                        self.assertTrue(text.startswith("It is ") and text.endswith(", he said."), text)
                        self.assertNotIn(form, text)
                        self.assertNotIn(key, text)

    def test_base64_leaves_no_part_of_the_key(self) -> None:
        """Wherever the key stands in the text that was encoded, and also if that is cut into lines."""
        for before in range(7):
            whole = base64.b64encode(b"x" * before + b"sk-or-v1-0123456789abcdef" + b"y" * 5).decode()
            for form in (whole, "\n".join(whole[i : i + 10] for i in range(0, len(whole), 10))):
                with self.subTest(before=before):
                    text, found = without_key("sk-or-v1-0123456789abcdef", f"<{form}>")
                    self.assertTrue(found)
                    self.assertNotIn("v1-0", str(base64.b64decode(text.replace(REDACTED, "") + "==", validate=False)))
                    self.assertLess(len(text), len(REDACTED) + 14)

    def test_everywhere_in_an_answer_and_nothing_else_changes(self) -> None:
        key = KEYS[1]
        given = {"a": [1, None, True, {key: f"x {key}"}], "b": "nothing", "c": 1.5, "d": key.encode()}
        clean = {"a": [1, None, True, {REDACTED: f"x {REDACTED}"}], "b": "nothing", "c": 1.5, "d": REDACTED}
        self.assertEqual(without_key(key, given), (clean, True))
        for harmless in ({"text": "sk-or-v1- is how such keys begin", "n": 3}, "", None, "0123456789", [KEYS[0]]):
            self.assertEqual(without_key(key, harmless), (harmless, False))
        self.assertEqual(without_key("", {"a": "b"}), ({"a": "b"}, False))
        self.assertEqual(without_key(f"{key}\n", f"x {key}."), (f"x {REDACTED}.", True))

    def test_answer_parts_are_joined_for_key_detection(self) -> None:
        key = KEYS[1]
        answer = {
            "choices": [
                {
                    "message": {
                        "content": [{"type": "text", "text": key[:9]}, {"type": "text", "text": key[9:]}],
                        "tool_calls": [{"function": {"arguments": [key[:9], key[9:]]}}],
                    }
                }
            ]
        }
        self.assertTrue(contains_key_in_answer(key, answer))

    def test_a_shortened_key_is_taken_out_but_is_not_the_key(self) -> None:
        self.assertEqual(without_key(KEYS[1], "bad key sk-or***cdef."), (f"bad key {REDACTED}.", False))

    def test_a_short_key_is_not_seen_in_the_letters_of_others(self) -> None:
        letters = random.Random(1).choices(string.ascii_letters + string.digits + "+/", k=200_000)
        self.assertEqual(without_key("k-1/2", "".join(letters))[1], False)

    def test_a_long_answer_is_read_once_and_not_again_for_each_letter(self) -> None:
        began = time.process_time()
        for text in ("A" * 1_000_000, "\\" * 20_000, "%25" * 20_000):
            self.assertFalse(without_key(KEYS[1], text)[1])
        self.assertLess(time.process_time() - began, 60)  # seconds, where each letter again would take hours


if __name__ == "__main__":
    unittest.main()
