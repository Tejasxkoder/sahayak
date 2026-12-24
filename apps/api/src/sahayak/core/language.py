"""Which language a customer is writing in: English, Hindi (Devanagari) or Hinglish.

A small word-list guess, good enough to pick the language of a template. The real model does
its own understanding. This is for the few messages that are written by code, such as telling a
customer that their refund was decided.
"""

from __future__ import annotations

import re

DEVANAGARI_RE = re.compile(r"[ऀ-ॿ]")
HINGLISH_WORDS = {
    "mera", "meri", "mujhe", "karna", "karni", "kar", "chahiye", "hai", "hain", "kya", "kab",
    "nahi", "nhi", "wapas", "vapas", "paisa", "order", "bhai", "yaar", "aaya", "aaye", "kahan",
    "kaise", "ka", "ki", "ko", "se", "me", "mein", "abhi", "bata", "batao", "dena", "do",
}  # fmt: skip


def detect_language(text: str) -> str:
    """ "hi", "hinglish" or "en"."""
    if DEVANAGARI_RE.search(text):
        return "hi"
    words = set(re.findall(r"[a-z]+", text.lower()))
    return "hinglish" if len(words & HINGLISH_WORDS) >= 2 else "en"
