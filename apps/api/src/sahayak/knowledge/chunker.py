"""Cut an article into passages small enough to quote and big enough to make sense alone."""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_CHARS = 700  # one passage is at most about this long
MIN_CHARS = 120  # a shorter tail is joined to the passage before it

_HEADING = re.compile(r"^#{1,6}\s+(\S.*)$")
_SENTENCE_END = re.compile(r"(?<=[.!?।])\s+")


@dataclass(frozen=True, slots=True)
class Piece:
    heading: str | None  # the section it sits in, shown next to a citation
    text: str


def _units(paragraph: str) -> list[str]:
    """The paragraph itself, or smaller parts of it when it is too long to be one passage."""
    if len(paragraph) <= MAX_CHARS:
        return [paragraph]
    lines = [line for line in paragraph.split("\n") if line.strip()]
    if len(lines) > 1:
        return [part for line in lines for part in _units(line)]
    sentences = [s for s in _SENTENCE_END.split(paragraph) if s.strip()]
    if len(sentences) > 1:
        return [part for sentence in sentences for part in _units(sentence)]
    return [paragraph[i : i + MAX_CHARS] for i in range(0, len(paragraph), MAX_CHARS)]


def _pack(heading: str | None, paragraphs: list[str]) -> list[Piece]:
    pieces: list[str] = []
    current = ""
    for unit in (u for p in paragraphs for u in _units(p)):
        if current and len(current) + 1 + len(unit) > MAX_CHARS:
            pieces.append(current)
            current = unit
        else:
            current = f"{current}\n{unit}" if current else unit
    if current:
        if (
            pieces
            and len(current) < MIN_CHARS
            and len(pieces[-1]) + len(current) <= MAX_CHARS * 1.3
        ):
            pieces[-1] = f"{pieces[-1]}\n{current}"
        else:
            pieces.append(current)
    return [Piece(heading, p) for p in pieces]


def chunk_markdown(content: str) -> list[Piece]:
    """Split on headings first, then pack the paragraphs of each section into passages."""
    pieces: list[Piece] = []
    heading: str | None = None
    paragraphs: list[str] = []
    for block in re.split(r"\n\s*\n", content.strip()):
        lines = block.strip().split("\n")
        while lines and (match := _HEADING.match(lines[0].strip())):
            pieces += _pack(heading, paragraphs)
            heading, paragraphs = match.group(1).strip()[:160], []
            lines = lines[1:]
        rest = "\n".join(lines).strip()
        if rest:
            paragraphs.append(rest)
    return pieces + _pack(heading, paragraphs)
