from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any


_PAYWALL_OR_ERROR_PATTERNS = [
    re.compile(r"\b(subscribe to continue|subscription required|sign in to (read|continue|view)|log in to (read|continue|view))\b", re.IGNORECASE),
    re.compile(r"\b(403 forbidden|404 not found|500 internal server error|503 service unavailable|access denied)\b", re.IGNORECASE),
    re.compile(r"\b(enable javascript and cookies to continue|verify you are human|please complete the captcha|you have reached your article limit)\b", re.IGNORECASE),
]


@dataclass
class LoadedSource:
    """Result of extracting text from a local file or fetched web page."""
    status: str  # "ok" or "unavailable"
    text: str = ""
    reason: str | None = None
    pages: list[dict[str, Any]] = field(default_factory=list)


def load_source_file(file_path: str | Path) -> LoadedSource:
    """Loads a local source file (PDF or text) and extracts text with page metadata.

    Returns status="unavailable" with a clear reason if the file is missing,
    0 bytes, corrupted/unparseable, or a scanned PDF with no extractable text layer.
    """
    path = Path(file_path)
    if not path.exists() or not path.is_file():
        return LoadedSource(status="unavailable", reason="file not found")

    if path.stat().st_size == 0:
        return LoadedSource(status="unavailable", reason="file is empty")

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return _extract_pdf(path)

    # Plain text / markdown / html fallback
    try:
        raw_bytes = path.read_bytes()
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return LoadedSource(status="unavailable", reason="corrupted or unparseable file")
    except Exception as exc:
        return LoadedSource(status="unavailable", reason=f"unreadable file: {exc}")

    if not text.strip():
        return LoadedSource(status="unavailable", reason="file is empty")

    return LoadedSource(status="ok", text=text, pages=[{"page": 1, "text": text}])


def _extract_pdf(path: Path) -> LoadedSource:
    """Extracts per-page text from a PDF using pdfplumber."""
    try:
        import pdfplumber
    except ImportError:
        return LoadedSource(status="unavailable", reason="PDF parser not available")

    try:
        pages: list[dict[str, Any]] = []
        all_text_parts: list[str] = []
        with pdfplumber.open(str(path)) as pdf:
            if not pdf.pages:
                return LoadedSource(status="unavailable", reason="PDF has no pages")
            for idx, page in enumerate(pdf.pages, start=1):
                page_text = (page.extract_text() or "").strip()
                if page_text:
                    pages.append({"page": idx, "text": page_text})
                    all_text_parts.append(page_text)

        if not all_text_parts:
            return LoadedSource(status="unavailable", reason="no text layer (scanned PDF)")

        return LoadedSource(
            status="ok",
            text="\n\n".join(all_text_parts),
            pages=pages,
        )
    except Exception:
        return LoadedSource(status="unavailable", reason="corrupted or unparseable PDF")


def check_web_content_availability(status_code: int, text: str) -> LoadedSource:
    """Checks whether a fetched web page is usable content or an error/paywall/login wall."""
    if status_code >= 400:
        return LoadedSource(status="unavailable", reason=f"HTTP {status_code} error")

    cleaned = (text or "").strip()
    if not cleaned:
        return LoadedSource(status="unavailable", reason="empty response body")

    for pattern in _PAYWALL_OR_ERROR_PATTERNS:
        if pattern.search(cleaned) and len(cleaned) < 2500:
            return LoadedSource(status="unavailable", reason="paywall, login wall, or error page")

    return LoadedSource(status="ok", text=cleaned)
