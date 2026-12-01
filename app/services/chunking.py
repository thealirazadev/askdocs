"""Size-bounded text chunker that breaks on natural boundaries, with overlap."""

import re
from dataclasses import dataclass

CHUNK_SIZE = 1000
CHUNK_OVERLAP = 150

# Break candidates, best first. Each match ends exactly where a chunk may end, so a chunk never
# ends on whitespace and never splits a word unless a single token is longer than the window.
_PARAGRAPH_END = re.compile(r"\S(?=[ \t]*\r?\n[ \t]*\r?\n)")
_SENTENCE_END = re.compile(r"[.!?][\"'”’)\]]*(?=\s)")
_WORD_END = re.compile(r"\S(?=\s)")
_BREAK_PATTERNS = (_PARAGRAPH_END, _SENTENCE_END, _WORD_END)

# How far past the window the paragraph lookahead may read; it only needs a few characters.
_LOOKAHEAD = 64

_NON_SPACE = re.compile(r"\S")
_WORD_START = re.compile(r"(?<=\s)\S")


@dataclass
class Chunk:
    index: int
    text: str
    char_start: int
    char_end: int


def chunk_text(
    text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP
) -> list[Chunk]:
    """Split text into overlapping chunks of at most chunk_size characters.

    Each chunk ends at the last paragraph break, failing that the last sentence end, failing that
    the last word end, found in the second half of its window, so chunks do not cut words or
    sentences in half. Only a token too long to fit that half of the window is cut mid-token.

    The next chunk starts about `overlap` characters before the previous one ended, moved forward
    to the start of a word. Chunks never start or end with whitespace, and
    text[chunk.char_start:chunk.char_end] == chunk.text always holds. Blank or whitespace-only
    text yields no chunks; callers treat that as an empty document.
    """
    if chunk_size < 1:
        raise ValueError("chunk_size must be at least 1")
    if not 0 <= overlap < chunk_size:
        raise ValueError("overlap must be at least 0 and smaller than chunk_size")

    length = len(text)
    first = _NON_SPACE.search(text)
    if first is None:
        return []

    # A chunk is at least half the window long and longer than the overlap, so every step moves
    # forward and the chunk count stays within about twice the fixed-window count.
    min_length = max(chunk_size // 2, overlap + 1)

    chunks: list[Chunk] = []
    start = first.start()
    while True:
        if start + chunk_size >= length:
            end = _rstrip(text, start, length)
            chunks.append(_chunk(len(chunks), text, start, end))
            break

        end = _find_break(text, start + min_length, start + chunk_size)
        chunks.append(_chunk(len(chunks), text, start, end))

        if _NON_SPACE.search(text, end) is None:
            break
        start = _next_start(text, start, end, overlap)
    return chunks


def _chunk(index: int, text: str, start: int, end: int) -> Chunk:
    return Chunk(index=index, text=text[start:end], char_start=start, char_end=end)


def _rstrip(text: str, start: int, end: int) -> int:
    while end > start and text[end - 1].isspace():
        end -= 1
    return end


def _find_break(text: str, lo: int, hi: int) -> int:
    """Return the best chunk end in [lo, hi], or hi when the window holds no break at all."""
    endpos = min(len(text), hi + _LOOKAHEAD)
    for pattern in _BREAK_PATTERNS:
        best = None
        for match in pattern.finditer(text, lo - 1, endpos):
            if match.end() > hi:
                break
            if match.end() >= lo:
                best = match.end()
        if best is not None:
            return best
    return hi


def _next_start(text: str, start: int, end: int, overlap: int) -> int:
    """Start the next chunk near end - overlap, on the first character of a word."""
    if overlap == 0:
        following = _NON_SPACE.search(text, end)
        return following.start() if following is not None else end

    target = end - overlap
    word = _WORD_START.search(text, target, end)
    if word is not None:
        return word.start()

    # The whole overlap sits inside one token. Back up to that token's start when it begins
    # after this chunk's start, which keeps the token whole at the cost of a longer overlap;
    # otherwise the token is longer than the window and is cut where the overlap begins.
    token_start = target
    while token_start > start and not text[token_start - 1].isspace():
        token_start -= 1
    return token_start if token_start > start else target
