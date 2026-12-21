"""Read a lease from disk: plain text always, PDF when ``pdfplumber`` is installed."""

from __future__ import annotations

import io
from pathlib import Path


class PDFSupportMissing(RuntimeError):
    pass


def load_text(path: str | Path) -> str:
    p = Path(path)
    if p.suffix.lower() == ".pdf":
        return load_pdf(p)
    return p.read_text(encoding="utf-8", errors="replace")


def _pdfplumber():
    try:
        import pdfplumber  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise PDFSupportMissing(
            "PDF input needs the optional extra: pip install 'lease-abstract[pdf]'"
        ) from exc
    return pdfplumber


def load_pdf(path: Path) -> str:
    # Resolve the optional dependency before touching the file, so a missing extra is
    # reported as such rather than as whatever opening the path happens to raise.
    pdfplumber = _pdfplumber()
    with pdfplumber.open(str(path)) as pdf:  # pragma: no cover - optional path
        return _join_pages(pdf)


def load_pdf_bytes(data: bytes) -> str:
    """Extract text from a PDF held in memory (an upload), without touching disk."""
    pdfplumber = _pdfplumber()
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return _join_pages(pdf)


def _join_pages(pdf) -> str:
    return "\n\f\n".join(page.extract_text() or "" for page in pdf.pages)


__all__ = ["PDFSupportMissing", "load_pdf", "load_pdf_bytes", "load_text"]
