"""Turning the agent's text into something that sounds right when read aloud, and cutting a
streaming answer into sentences so speech can start before the answer is finished."""

from __future__ import annotations

import re

from sahayak.core.language import detect_language

CITATION = re.compile(r"\s*\[\d{1,2}\]")
URL = re.compile(r"https?://\S+")
MARKDOWN = re.compile(r"[*_`#>~]+")
BULLET = re.compile(r"^\s*(?:[-•]|\d+[.)])\s+", re.MULTILINE)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
ORDER = re.compile(r"\bSN-(\d{3,6})\b", re.IGNORECASE)
AMOUNT = re.compile(r"(?:₹|\bRs\.?)\s?(\d[\d,]*)(?:\.(\d{2}))?", re.IGNORECASE)

RUPEES = {"en": "rupees", "hinglish": "rupaye", "hi": "रुपये"}


def _say_email(match: re.Match[str]) -> str:
    return match.group(0).replace("@", " at ").replace(".", " dot ")


def speakable(text: str) -> str:
    """The text as it should be spoken. The caption shown on screen stays as written.

    Order numbers are read digit by digit, amounts get their unit, and the parts that only make
    sense on a screen (citation numbers, links, markdown) are dropped.
    """
    language = detect_language(text)
    unit = RUPEES[language]

    def amount(match: re.Match[str]) -> str:
        whole, paise = match.group(1), match.group(2)
        spoken = f"{whole} {unit}"
        return f"{spoken} {paise} paise" if paise and paise != "00" else spoken

    text = CITATION.sub("", text)
    text = URL.sub("", text)
    text = EMAIL.sub(_say_email, text)
    text = ORDER.sub(lambda m: "S N " + " ".join(m.group(1)), text)
    text = AMOUNT.sub(amount, text)
    text = BULLET.sub("", text)
    text = MARKDOWN.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


SENTENCE_END = re.compile(r"(?<=[.!?।])\s+|\n+")


class SentenceSplitter:
    """Feed it the answer as it streams in; it hands back whole sentences.

    A piece shorter than ``MIN`` is joined to the next one, so "Rs. 999" or "Hi!" are not spoken
    alone. A sentence that runs past ``MAX`` is cut at its last comma or space.
    """

    MIN = 12
    MAX = 240

    def __init__(self) -> None:
        self._buffer = ""

    def reset(self) -> None:
        """The model changed mid-answer and started over. What was not yet spoken is dropped."""
        self._buffer = ""

    def feed(self, text: str) -> list[str]:
        self._buffer += text
        return self._drain()

    def flush(self) -> list[str]:
        out = self._drain()
        rest = self._buffer.strip()
        self._buffer = ""
        return [*out, rest] if rest else out

    def _drain(self) -> list[str]:
        *complete, tail = SENTENCE_END.split(self._buffer)
        out: list[str] = []
        carry = ""
        for piece in complete:
            candidate = f"{carry} {piece}".strip()
            if len(candidate) < self.MIN:
                carry = candidate
            else:
                out.append(candidate)
                carry = ""
        tail = f"{carry} {tail}".strip() if carry else tail
        while len(tail) > self.MAX:
            cut = max(tail.rfind(", ", 0, self.MAX), tail.rfind(" ", 0, self.MAX))
            cut = cut if cut > self.MIN else self.MAX
            out.append(tail[:cut].strip())
            tail = tail[cut:].lstrip(", ")
        self._buffer = tail
        return out
