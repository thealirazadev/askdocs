import io
import zlib
from pathlib import Path

import pypdf
import pytest
from pypdf import PageObject, PdfWriter
from pypdf.errors import DependencyError, LimitReachedError
from pypdf.generic import DictionaryObject, NameObject, StreamObject

from app.errors import ExtractionFailedError, FileTooLargeError
from app.services import extraction
from app.services.extraction import extract_text

FIXTURES = Path(__file__).parent / "fixtures"


def test_extract_plain_text():
    assert extract_text(b"hello world", "text/plain") == "hello world"


def test_extract_markdown_text():
    assert extract_text(b"# Title\n\nBody", "text/markdown") == "# Title\n\nBody"


def test_extract_invalid_utf8_raises_extraction_failed():
    with pytest.raises(ExtractionFailedError):
        extract_text(b"\xff\xfe\x00\x01", "text/plain")


def test_extract_unsupported_content_type_raises():
    with pytest.raises(ExtractionFailedError):
        extract_text(b"data", "application/zip")


def test_extract_pdf_text():
    data = (FIXTURES / "sample.pdf").read_bytes()
    text = extract_text(data, "application/pdf")
    assert "Hello PDF world" in text


def test_extract_pdf_with_no_text_yields_blank():
    data = (FIXTURES / "empty.pdf").read_bytes()
    text = extract_text(data, "application/pdf")
    assert text.strip() == ""


def test_extract_corrupt_pdf_raises_extraction_failed():
    data = (FIXTURES / "corrupt.pdf").read_bytes()
    with pytest.raises(ExtractionFailedError):
        extract_text(data, "application/pdf")


def test_extract_plain_text_drops_byte_order_mark():
    assert extract_text(b"\xef\xbb\xbfhello", "text/plain") == "hello"


def _pdf(pages: int, chars_per_page: int, password: str | None = None) -> bytes:
    """Build a PDF whose pages all share one compressed content stream.

    Sharing the stream is what makes a small file expand into a lot of text, so this doubles as
    a miniature of the decompression-bomb shape the extraction limits guard against.
    """
    writer = PdfWriter()
    font = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    lines = max(1, chars_per_page // 100)
    body = b"BT /F1 12 Tf 14 TL 10 10 Td " + (b"(" + b"a" * 99 + b") Tj T* ") * lines + b"ET"
    stream = StreamObject()
    stream._data = zlib.compress(body, 9)
    stream[NameObject("/Filter")] = NameObject("/FlateDecode")
    contents = writer._add_object(stream)
    for _ in range(pages):
        page = writer.add_blank_page(200, 200)
        page[NameObject("/Contents")] = contents
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
    if password is not None:
        writer.encrypt(user_password=password, owner_password="owner", algorithm="RC4-128")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_extract_pdf_within_limits_returns_all_pages():
    text = extract_text(_pdf(pages=3, chars_per_page=500), "application/pdf")
    assert text.count("a" * 99) == 15


def test_extract_pdf_over_page_limit_raises_file_too_large(monkeypatch):
    monkeypatch.setattr(extraction, "MAX_PDF_PAGES", 2)
    with pytest.raises(FileTooLargeError, match="3 pages"):
        extract_text(_pdf(pages=3, chars_per_page=100), "application/pdf")


def test_extract_pdf_stops_once_text_exceeds_limit(monkeypatch):
    monkeypatch.setattr(extraction, "MAX_EXTRACTED_CHARS", 5_000)
    data = _pdf(pages=50, chars_per_page=2_000)
    assert len(data) < 10_000  # under 10 KB on disk, about 100,000 characters of text

    calls = 0
    original = PageObject.extract_text

    def counting_extract_text(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(PageObject, "extract_text", counting_extract_text)
    with pytest.raises(FileTooLargeError, match="characters of text"):
        extract_text(data, "application/pdf")
    assert calls == 3  # stops at the page that crosses the limit, not after all 50


def test_extract_password_protected_pdf_raises_extraction_failed():
    with pytest.raises(ExtractionFailedError, match="password protected"):
        extract_text(_pdf(pages=1, chars_per_page=100, password="secret"), "application/pdf")


def test_extract_pdf_with_empty_user_password_is_read():
    text = extract_text(_pdf(pages=1, chars_per_page=100, password=""), "application/pdf")
    assert "a" * 99 in text


@pytest.mark.parametrize(
    ("raised", "expected", "message"),
    [
        (LimitReachedError("too big"), FileTooLargeError, "processing limits"),
        (DependencyError("cryptography>=3.1 is required"), ExtractionFailedError, "encryption"),
        (TypeError("NoneType is not subscriptable"), ExtractionFailedError, "could not be parsed"),
        (RecursionError(), ExtractionFailedError, "could not be parsed"),
    ],
)
def test_extract_pdf_maps_parser_failures_to_client_errors(monkeypatch, raised, expected, message):
    def failing_reader(*args, **kwargs):
        raise raised

    monkeypatch.setattr(pypdf, "PdfReader", failing_reader)
    with pytest.raises(expected, match=message):
        extract_text(b"%PDF-1.7", "application/pdf")


def test_upload_of_expanding_pdf_is_rejected_with_413(client, monkeypatch):
    monkeypatch.setattr(extraction, "MAX_EXTRACTED_CHARS", 5_000)
    response = client.post(
        "/documents",
        files={"file": ("bomb.pdf", _pdf(pages=50, chars_per_page=2_000), "application/pdf")},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "file_too_large"
    assert client.get("/documents").json()["documents"] == []
