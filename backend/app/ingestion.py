
import re
import os
import shutil
from pathlib import Path
import fitz
import pytesseract
from PIL import Image
from pytesseract import TesseractNotFoundError


configured_tesseract = os.getenv("TESSERACT_CMD")
if configured_tesseract:
    pytesseract.pytesseract.tesseract_cmd = configured_tesseract
elif shutil.which("tesseract"):
    pytesseract.pytesseract.tesseract_cmd = shutil.which("tesseract")
elif os.name == "nt" and Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe").is_file():
    pytesseract.pytesseract.tesseract_cmd = r"C:\Program Files\Tesseract-OCR\tesseract.exe"


def _ocr_image(image):
    try:
        return pytesseract.image_to_string(image.convert("RGB"), lang="eng")
    except TesseractNotFoundError as exc:
        raise RuntimeError(
            "Tesseract OCR is not installed or is not on PATH. Install Tesseract or set TESSERACT_CMD."
        ) from exc
    except pytesseract.TesseractError as exc:
        raise ValueError("The image could not be processed by Tesseract OCR.") from exc


def extract_pages(path: str):
    suffix = Path(path).suffix.lower()

    # PDF extraction
    if suffix == ".pdf":
        try:
            with fitz.open(path) as doc:
                pages = []
                for index, page in enumerate(doc):
                    text = page.get_text("text").strip()
                    if len(text) < 30 and page.get_images():
                        pixmap = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                        image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
                        ocr_text = _ocr_image(image).strip()
                        if ocr_text:
                            text = ocr_text
                    pages.append((index + 1, text))
                return pages
        except (fitz.FileDataError, RuntimeError) as exc:
            if isinstance(exc, RuntimeError) and "Tesseract OCR" in str(exc):
                raise
            raise ValueError("The PDF is invalid or could not be read.") from exc

    # TXT extraction
    if suffix == ".txt":
        text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
        return [(1, text)]

    # Image extraction using OCR
    if suffix in [".jpg", ".jpeg", ".png"]:
        try:
            with Image.open(path) as image:
                text = _ocr_image(image)
        except Exception as exc:
            if isinstance(exc, (OSError, ValueError)):
                raise ValueError("The image is invalid or could not be read.") from exc
            raise
        return [(1, text)]

    raise ValueError("Unsupported file type.")


def make_chunks(pages, filename, doc_type, document_id=None, chunk_size=700, overlap=120):
    chunks = []

    for page_no, text in pages:
        clean = re.sub(r"[ \t]+", " ", text).strip()

        if not clean:
            continue

        start = 0
        chunk_index = 0

        while start < len(clean):
            part = clean[start:start + chunk_size]

            if len(part.strip()) > 30:
                chunks.append({
                    "text": part,
                    "metadata": {
                        "filename": filename,
                        "doc_type": doc_type,
                        "page": int(page_no),
                        "chunk_index": chunk_index,
                        **({"document_id": document_id} if document_id is not None else {})
                    }
                })

            start += max(1, chunk_size - overlap)
            chunk_index += 1

    return chunks
