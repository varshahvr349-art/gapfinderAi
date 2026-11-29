
import re
import os
import shutil
from pathlib import Path
import fitz
import pytesseract
from PIL import Image
from pytesseract import TesseractNotFoundError
import io
from .ai import extract_document_json, GeminiExtractionError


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


def _validate_page_records(data):
    records = data if isinstance(data, list) else data.get("pages") if isinstance(data, dict) else None
    if not isinstance(records, list):
        return None
    pages = []
    for record in records:
        if not isinstance(record, dict):
            continue
        page_number = record.get("page")
        text = record.get("text")
        if isinstance(page_number, int) and page_number >= 1 and isinstance(text, str):
            pages.append((page_number, text.strip()))
    return pages if pages else None


def _gemini_image_pages(path, suffix):
    mime_type = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
    }[suffix]
    prompt = (
        "Read the original document image exactly and extract all visible text. "
        "Preserve reading order, question numbers, marks, unit labels and headings. "
        "Do not summarize, correct, translate, infer or invent missing text. "
        "If text is unreadable, leave that field as an empty string. "
        'Return JSON only: {"page":1,"text":"complete extracted text"}'
    )
    data = extract_document_json(prompt, path, mime_type)
    if not isinstance(data, dict) or not isinstance(data.get("text"), str):
        raise GeminiExtractionError("Gemini image extraction returned invalid JSON.")
    return [(1, data["text"].strip())]


def _gemini_pdf_pages(path):
    prompt = (
        "Read the original PDF directly. Extract the complete text from every page in reading order. "
        "Preserve exact page number, filename-independent page structure, headings, question numbers, "
        "marks and unit labels. Never invent, rewrite or normalize missing text. "
        'Return JSON only: {"pages":[{"page":1,"text":"..."},...]}'
    )
    try:
        data = extract_document_json(prompt, path, "application/pdf")
        pages = _validate_page_records(data)
        if pages:
            return pages
    except GeminiExtractionError:
        pass

    with fitz.open(path) as pdf:
        batch_size = 3
        all_pages = []
        for batch_start in range(0, len(pdf), batch_size):
            batch_images = []
            for page_index in range(batch_start, min(batch_start + batch_size, len(pdf))):
                pixmap = pdf.load_page(page_index).get_pixmap(matrix=fitz.Matrix(1.25, 1.25), alpha=False)
                buffer = io.BytesIO()
                Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples).save(buffer, format="PNG")
                batch_images.append(buffer.getvalue())
            first_page = batch_start + 1
            last_page = min(batch_start + batch_size, len(pdf))
            batch_prompt = (
                f"Read the supplied PDF page images for pages {first_page} through {last_page}. "
                "Extract each page separately in exact reading order. Preserve headings, question numbers, "
                "marks and unit labels. Never invent or rewrite text. "
                'Return JSON only: {"pages":[{"page":N,"text":"..."},...]}.'
            )
            data = extract_document_json(batch_prompt, path, "application/pdf", batch_images=batch_images)
            batch_pages = _validate_page_records(data)
            if not batch_pages:
                raise GeminiExtractionError(
                    f"Gemini PDF batch extraction for pages {first_page}-{last_page} returned invalid page records."
                )
            all_pages.extend(batch_pages)
    all_pages.sort(key=lambda item: item[0])
    return all_pages


def extract_pages_with_meta(path: str):
    suffix = Path(path).suffix.lower()
    if suffix == ".txt":
        text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
        return {"pages": [(1, text)], "source": "text", "fallback_error": None}

    gemini_error = None
    try:
        if suffix in {".jpg", ".jpeg", ".png"}:
            pages = _gemini_image_pages(path, suffix)
        elif suffix == ".pdf":
            pages = _gemini_pdf_pages(path)
        else:
            raise ValueError("Unsupported file type.")
        return {"pages": pages, "source": "gemini", "fallback_error": None}
    except GeminiExtractionError as exc:
        gemini_error = str(exc)
    except (ValueError, OSError) as exc:
        raise

    try:
        if suffix == ".pdf":
            with fitz.open(path) as doc:
                pages = []
                for index, page in enumerate(doc):
                    text = page.get_text("text").strip()
                    if len(text) < 30 and page.get_images():
                        pixmap = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                        image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
                        text = _ocr_image(image).strip()
                    pages.append((index + 1, text))
        elif suffix in {".jpg", ".jpeg", ".png"}:
            with Image.open(path) as image:
                pages = [(1, _ocr_image(image).strip())]
        else:
            raise ValueError("Unsupported file type.")
        return {
            "pages": pages,
            "source": "tesseract",
            "fallback_error": gemini_error or "Gemini extraction was unavailable.",
        }
    except Exception as exc:
        if isinstance(exc, RuntimeError) and "Tesseract OCR" in str(exc):
            raise RuntimeError(
                f"{gemini_error} Tesseract fallback also failed: {exc}"
            ) from exc
        raise


def extract_pages(path: str):
    try:
        return extract_pages_with_meta(path)["pages"]
    except fitz.FileDataError as exc:
        raise ValueError("The PDF is invalid or could not be read.") from exc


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
