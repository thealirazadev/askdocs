import random

import pytest

from app.services.chunking import chunk_text


def test_short_input_single_chunk():
    chunks = chunk_text("hello world", chunk_size=1000, overlap=150)
    assert len(chunks) == 1
    assert chunks[0].text == "hello world"
    assert chunks[0].char_start == 0
    assert chunks[0].char_end == 11


def test_blank_input_yields_no_chunks():
    assert chunk_text("   \n  ") == []
    assert chunk_text("") == []


def test_overlap_boundaries_are_contiguous():
    text = "a" * 2500
    chunks = chunk_text(text, chunk_size=1000, overlap=150)
    assert len(chunks) == 3
    for i in range(len(chunks) - 1):
        assert chunks[i].char_end - chunks[i + 1].char_start == 150
        assert chunks[i + 1].char_start == chunks[i].char_start + (1000 - 150)
    assert chunks[-1].char_end == len(text)


def test_chunk_indices_are_sequential():
    text = "word " * 1000
    chunks = chunk_text(text)
    assert [c.index for c in chunks] == list(range(len(chunks)))


def test_whitespace_only_windows_are_skipped_without_gaps_in_indices():
    text = "a" * 10 + " " * 30 + "b" * 10
    chunks = chunk_text(text, chunk_size=10, overlap=0)
    assert [c.text for c in chunks] == ["a" * 10, "b" * 10]
    assert [c.index for c in chunks] == [0, 1]
    assert (chunks[1].char_start, chunks[1].char_end) == (40, 50)
    assert all(text[c.char_start : c.char_end] == c.text for c in chunks)


def _words(n: int) -> str:
    return " ".join(f"word{i}" for i in range(n))


def _assert_invariants(text: str, chunks, chunk_size: int) -> None:
    for c in chunks:
        assert text[c.char_start : c.char_end] == c.text
        assert 0 < len(c.text) <= chunk_size
        assert c.text == c.text.strip()
    starts = [c.char_start for c in chunks]
    assert starts == sorted(set(starts))


def test_chunks_never_cut_a_word():
    text = _words(600)
    chunks = chunk_text(text, chunk_size=1000, overlap=150)
    assert len(chunks) > 1
    _assert_invariants(text, chunks, 1000)
    vocabulary = set(text.split())
    for c in chunks:
        assert set(c.text.split()) <= vocabulary, "a chunk starts or ends inside a word"
    assert chunks[-1].char_end == len(text)


def test_overlap_lands_on_word_boundaries_and_stays_close_to_target():
    text = _words(600)
    chunks = chunk_text(text, chunk_size=1000, overlap=150)
    for prev, nxt in zip(chunks, chunks[1:], strict=False):
        assert nxt.char_start == 0 or text[nxt.char_start - 1].isspace()
        shared = prev.char_end - nxt.char_start
        assert 0 < shared <= 150


def test_prefers_sentence_end_over_word_end():
    sentence = "The quick brown fox jumps over the lazy dog. "
    text = sentence * 40
    chunks = chunk_text(text, chunk_size=200, overlap=30)
    _assert_invariants(text, chunks, 200)
    for c in chunks[:-1]:
        assert c.text.endswith("."), c.text


def test_prefers_paragraph_break_over_sentence_end():
    first = "Alpha beta gamma. " * 8  # 144 chars
    second = "Delta epsilon zeta. " * 8
    text = first.strip() + "\n\n" + second.strip()
    chunks = chunk_text(text, chunk_size=200, overlap=20)
    assert chunks[0].text == first.strip()
    _assert_invariants(text, chunks, 200)


def test_paragraph_break_in_first_half_of_window_is_ignored():
    text = "Short intro.\n\n" + "Long sentence with many words in it. " * 20
    chunks = chunk_text(text, chunk_size=200, overlap=20)
    assert len(chunks[0].text) >= 100
    _assert_invariants(text, chunks, 200)


def test_token_longer_than_window_is_hard_cut():
    text = "start " + "x" * 450 + " end"
    chunks = chunk_text(text, chunk_size=200, overlap=20)
    _assert_invariants(text, chunks, 200)
    assert "".join(c.text for c in chunks).count("end") == 1
    assert chunks[-1].text.endswith("end")


def test_long_token_inside_overlap_is_kept_whole():
    text = "aaaa " * 30 + "https://example.com/" + "p" * 40 + " " + "bbbb " * 30
    chunks = chunk_text(text, chunk_size=200, overlap=30)
    _assert_invariants(text, chunks, 200)
    url = "https://example.com/" + "p" * 40
    assert any(url in c.text for c in chunks)


def test_leading_and_trailing_whitespace_is_not_part_of_any_chunk():
    text = "\n\n   " + _words(300) + "   \n"
    chunks = chunk_text(text, chunk_size=500, overlap=50)
    assert chunks[0].char_start == 5
    assert chunks[-1].char_end == len(text) - 4
    _assert_invariants(text, chunks, 500)


def test_no_trailing_chunk_made_only_of_overlap():
    text = _words(100) + " " * 500
    chunks = chunk_text(text, chunk_size=300, overlap=50)
    tail = text.rstrip()
    assert chunks[-1].char_end == len(tail)
    # The last chunk adds text the one before it did not have.
    assert chunks[-1].char_end > chunks[-2].char_end


def test_unicode_text_keeps_offsets_exact():
    text = ("Grüße aus Köln. Ça va très bien. 日本語の文章です。 " * 40).strip()
    chunks = chunk_text(text, chunk_size=150, overlap=20)
    _assert_invariants(text, chunks, 150)


@pytest.mark.parametrize(("size", "overlap"), [(0, 0), (100, 100), (100, -1), (100, 150)])
def test_rejects_invalid_parameters(size, overlap):
    with pytest.raises(ValueError):
        chunk_text("hello", chunk_size=size, overlap=overlap)


@pytest.mark.parametrize("seed", range(25))
def test_randomized_text_holds_invariants(seed):
    rng = random.Random(seed)
    pieces = []
    for _ in range(rng.randint(1, 400)):
        word = "".join(rng.choice("abcdefgh") for _ in range(rng.choice([1, 3, 8, 30, 120])))
        pieces.append(word + rng.choice([" ", " ", ". ", "\n", "\n\n", "\t", "  "]))
    text = "".join(pieces)
    size = rng.choice([40, 100, 1000])
    overlap = rng.choice([0, 5, size // 4])
    chunks = chunk_text(text, chunk_size=size, overlap=overlap)
    _assert_invariants(text, chunks, size)
    assert chunks[0].char_start == len(text) - len(text.lstrip())
    assert chunks[-1].char_end == len(text.rstrip())
    # Every non-space character of the input is covered by some chunk.
    covered = 0
    for c in chunks:
        assert c.char_start <= covered or text[covered : c.char_start].strip() == ""
        covered = max(covered, c.char_end)
