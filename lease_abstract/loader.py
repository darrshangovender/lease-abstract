"""Read a lease from disk: plain text always, PDF when ``pdfplumber`` is installed."""

from __future__ import annotations

import io
from pathlib import Path
from typing import BinaryIO


class PDFSupportMissing(RuntimeError):
    pass


def load_text(path: str | Path) -> str:
    p = Path(path)
    if p.suffix.lower() == ".pdf":
        return load_pdf(p)
    return p.read_text(encoding="utf-8", errors="replace")


def load_pdf(path: Path) -> str:
    with open(path, "rb") as fh:
        return _pdf_text(fh)


def load_pdf_bytes(data: bytes) -> str:
    """Extract text from a PDF held in memory (an upload), without touching disk."""
    return _pdf_text(io.BytesIO(data))


def _pdf_text(stream: BinaryIO) -> str:
    try:
        import pdfplumber  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise PDFSupportMissing(
            "PDF input needs the optional extra: pip install 'lease-abstract[pdf]'"
        ) from exc
    pages: list[str] = []
    with pdfplumber.open(stream) as pdf:
        for page in pdf.pages:
            pages.append(page.extract_text() or "")
    return "\n\f\n".join(pages)


__all__ = ["PDFSupportMissing", "load_pdf", "load_pdf_bytes", "load_text"]
