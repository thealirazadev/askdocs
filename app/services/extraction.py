"""Extract plain text from uploaded file bytes, by content type.

Raises app.errors.ExtractionFailedError for unreadable/corrupt files, and
app.errors.FileTooLargeError for a PDF that expands past the limits below. Callers are
responsible for rejecting empty extracted text (app.errors.EmptyDocumentError) since that check
is shared across file types.
"""

from app.errors import ExtractionFailedError, FileTooLargeError

TEXT_CONTENT_TYPES = {"text/plain", "text/markdown"}
PDF_CONTENT_TYPE = "application/pdf"
SUPPORTED_CONTENT_TYPES = TEXT_CONTENT_TYPES | {PDF_CONTENT_TYPE}

EXTENSION_TO_CONTENT_TYPE = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".pdf": "application/pdf",
}

# The upload size limit bounds plain text, but not a PDF: compressed content streams, and pages
# that all point at the same stream, let a file of a few kilobytes expand into hundreds of
# megabytes of text, all of which would then be held in memory, chunked, and embedded. These caps
# stop extraction early instead. 10 million characters is the most text a plain-text upload can
# carry at the default 10 MB limit, and far more than a long book.
MAX_PDF_PAGES = 2000
MAX_EXTRACTED_CHARS = 10_000_000

# A malformed PDF can surface as any of these from deep inside the parser. All of them mean the
# upload is unreadable, not that the server failed, so none should become a 500.
_MALFORMED_PDF_ERRORS = (
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    IndexError,
    RecursionError,
)


def extract_text(data: bytes, content_type: str) -> str:
    if content_type in TEXT_CONTENT_TYPES:
        return _extract_plain_text(data)
    if content_type == PDF_CONTENT_TYPE:
        return _extract_pdf_text(data)
    raise ExtractionFailedError(f"Cannot extract text from content type {content_type!r}.")


def _extract_plain_text(data: bytes) -> str:
    try:
        # utf-8-sig drops the byte order mark some editors write, which would otherwise end up
        # at the start of the first chunk.
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ExtractionFailedError("The file is not valid UTF-8 text.") from exc


def _extract_pdf_text(data: bytes) -> str:
    import io

    from pypdf import PdfReader
    from pypdf.errors import DependencyError, FileNotDecryptedError, LimitReachedError, PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        page_count = len(reader.pages)
        if page_count > MAX_PDF_PAGES:
            raise FileTooLargeError(
                f"The PDF has {page_count} pages; at most {MAX_PDF_PAGES} are supported."
            )
        pages: list[str] = []
        total = 0
        for page in reader.pages:
            text = page.extract_text() or ""
            total += len(text) + 1  # + 1 for the newline that joins pages
            if total > MAX_EXTRACTED_CHARS:
                raise FileTooLargeError(
                    f"The PDF expands to more than {MAX_EXTRACTED_CHARS:,} characters of text."
                )
            pages.append(text)
    except FileTooLargeError:
        raise
    except LimitReachedError as exc:
        # pypdf's own per-stream decompression and parsing limits tripped: a decompression bomb,
        # or a document far larger than its file size suggests.
        raise FileTooLargeError("The PDF expands beyond the supported processing limits.") from exc
    except FileNotDecryptedError as exc:
        raise ExtractionFailedError("The PDF is password protected.") from exc
    except DependencyError as exc:
        # AES-encrypted PDFs need the optional cryptography package, even with an empty password.
        raise ExtractionFailedError(
            "The PDF uses an encryption scheme this server cannot read."
        ) from exc
    except (PyPdfError, *_MALFORMED_PDF_ERRORS) as exc:
        raise ExtractionFailedError("The PDF could not be parsed.") from exc
    return "\n".join(pages)
