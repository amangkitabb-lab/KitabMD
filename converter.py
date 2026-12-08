"""Layout-aware, Arabic-focused PDF to Markdown conversion.

This module never invents or translates content. Any Markdown hierarchy and
reading order are heuristics; scanned Arabic especially needs human review.
"""
from __future__ import annotations

import base64
import io
import os
import re
import statistics
import unicodedata
from dataclasses import asdict, dataclass
from typing import Callable, Literal

import fitz
import requests

ARABIC_RE = re.compile(r"[\u0621-\u064a\u066e-\u06d3\u06fa-\u06ff]")
ARABIC_SCRIPT_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufeff]")
HEADING = re.compile(r"^(?:[\(\[]?\d+[\)\].-]?\s*)?(كتاب|باب|فصل|المبحث|المطلب|المسألة|مسألة|المقدمة|التمهيد|الخاتمة|تنبيه|فائدة)(?=\s|\:|$)")
PAGE_NUM = re.compile(r"^[\s\[\(\-ـ]*[0-9\u0660-\u0669\u06f0-\u06f9]{1,4}[\]\)\s\-ـ]*$")
SPACES_RE = re.compile(r"[ \t\u00a0]+")
MISTRAL_URL = "https://api.mistral.ai/v1/ocr"
MAX_PAGES_LOCAL = int(os.getenv("MAX_PAGES_LOCAL", "120"))
MAX_PAGES_NATIVE = int(os.getenv("MAX_PAGES_NATIVE", "120"))
MAX_PAGES_AI = int(os.getenv("MAX_PAGES_AI", "40"))


@dataclass
class PageResult:
    number: int
    markdown: str
    engine: str
    arabic_ratio: float
    warnings: list[str]

    def to_dict(self) -> dict:
        result = asdict(self)
        result["arabic_ratio"] = round(self.arabic_ratio, 3)
        return result


@dataclass
class TextBlock:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    font_size: float

    @property
    def mid_x(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def width(self) -> float:
        return self.x1 - self.x0


def norm_text(text: str, *, remove_tatweel: bool = False) -> str:
    # Presentation-form ligatures become standard, searchable Unicode letters.
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\u200e", "").replace("\u200f", "").replace("\ufeff", "")
    text = text.replace("\u00ad", "")
    if remove_tatweel:
        text = text.replace("ـ", "")
    return SPACES_RE.sub(" ", text).strip()


def arabic_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    return sum(1 for c in letters if ARABIC_SCRIPT_RE.match(c)) / max(1, len(letters))


def heading_depth(text: str, length_cap: int = 115) -> int | None:
    t = text.strip("#*-: ")
    if len(t) > length_cap or any(mark in t for mark in (".", "؟", "؛", "!")):
        return None
    match = HEADING.match(t)
    if not match:
        return None
    kind = match.group(1)
    return 1 if kind == "كتاب" else 2 if kind in ("باب", "المقدمة", "الخاتمة") else 3


def line_text(line: dict) -> tuple[str, float]:
    chunks = []
    last_bbox = None
    weighted_size = []
    for span in line.get("spans", []):
        s = span.get("text", "")
        if not s:
            continue
        bbox = span.get("bbox", (0, 0, 0, 0))
        if chunks and not chunks[-1].endswith((" ", "\n")) and not s.startswith((" ", "\n")):
            # Do not over-separate Arabic formatting spans, unless their boxes
            # actually show a gap. For RTL the gap may have either sign.
            gap = min(abs(bbox[0] - last_bbox[2]), abs(last_bbox[0] - bbox[2])) if last_bbox else 0
            if gap > 3.5:
                chunks.append(" ")
        chunks.append(s)
        last_bbox = bbox
        weighted_size.extend([float(span.get("size", 12))] * max(1, min(len(s), 80)))
    text = norm_text("".join(chunks))
    return text, statistics.median(weighted_size) if weighted_size else 12.0


def extract_blocks(page: fitz.Page) -> list[TextBlock]:
    raw = page.get_text("dict", sort=False)
    blocks = []
    for b in raw.get("blocks", []):
        if b.get("type") != 0:
            continue
        lines = []
        font_sizes = []
        for line in b.get("lines", []):
            s, size = line_text(line)
            if s:
                lines.append(s)
                font_sizes.append(size)
        if not lines:
            continue
        text = " ".join(lines)
        x0, y0, x1, y1 = b.get("bbox", (0, 0, 0, 0))
        blocks.append(TextBlock(text, x0, y0, x1, y1, statistics.median(font_sizes)))
    return blocks


def _has_two_columns(blocks: list[TextBlock], width: float) -> bool:
    # Require substantial independent content on each side, with overlapping
    # vertical extents. Full-width headings are intentionally ignored.
    left = [b for b in blocks if b.x1 < width * .53 and len(b.text) > 16]
    right = [b for b in blocks if b.x0 > width * .47 and len(b.text) > 16]
    if len(left) < 2 or len(right) < 2:
        return False
    left_chars = sum(len(b.text) for b in left)
    right_chars = sum(len(b.text) for b in right)
    if min(left_chars, right_chars) < 150:
        return False
    top = max(min(b.y0 for b in left), min(b.y0 for b in right))
    bottom = min(max(b.y1 for b in left), max(b.y1 for b in right))
    return bottom > top + 70


def _order_blocks(blocks: list[TextBlock], width: float, *, genre: str) -> list[TextBlock]:
    if len(blocks) < 2:
        return blocks
    # Arabic reads right column, then left. Detect only strongly split pages.
    if not _has_two_columns(blocks, width):
        return sorted(blocks, key=lambda b: (round(b.y0 / 8), -b.x0))
    header_cutoff = min(b.y0 for b in blocks) + 48
    headers = [b for b in blocks if b.width > width * .66 and b.y0 <= header_cutoff]
    other = [b for b in blocks if b not in headers]
    right = sorted([b for b in other if b.mid_x >= width / 2], key=lambda b: (b.y0, -b.x0))
    left = sorted([b for b in other if b.mid_x < width / 2], key=lambda b: (b.y0, -b.x0))
    return sorted(headers, key=lambda b: b.y0) + right + left


def native_to_markdown(page: fitz.Page, *, genre: str = "auto", keep_notes: bool = True, remove_tatweel: bool = False) -> str:
    blocks = extract_blocks(page)
    if not blocks:
        return ""
    # A short-line PDF may store every *line* as a separate block. Do not
    # estimate body size only from blocks with >=45 chars: that can leave only
    # a small-font footnote in the sample, promoting all body lines to headings.
    content_sizes = [b.font_size for b in blocks if page.rect.height * .12 <= b.y0 < page.rect.height * .75]
    body_size = statistics.median(content_sizes) if content_sizes else statistics.median(b.font_size for b in blocks)
    main, notes = [], []
    for b in blocks:
        text = norm_text(b.text, remove_tatweel=remove_tatweel)
        if not text:
            continue
        # Standalone page folios should not be mistaken for source paragraphs.
        if PAGE_NUM.fullmatch(text) and (b.y0 > page.rect.height * .88 or b.y1 < page.rect.height * .12):
            continue
        is_note = (
            keep_notes
            and b.font_size < body_size * .83
            and b.y0 >= page.rect.height * .43
            and len(text) <= 950
        )
        if is_note:
            notes.append(TextBlock(text, b.x0, b.y0, b.x1, b.y1, b.font_size))
        else:
            main.append(TextBlock(text, b.x0, b.y0, b.x1, b.y1, b.font_size))
    ordered = _order_blocks(main, page.rect.width, genre=genre)
    paragraphs = []
    previous: TextBlock | None = None
    previous_is_heading = False
    for b in ordered:
        level = heading_depth(b.text)
        is_centered = abs(b.mid_x - page.rect.width/2) < page.rect.width * .14
        if not level and len(b.text) < 75 and is_centered and b.font_size > body_size * 1.30:
            level = 3
        # Join neighbouring line-level PDF blocks into prose paragraphs,
        # preserving all text instead of declaring each visual line a paragraph.
        gap = b.y0 - previous.y1 if previous else 10000
        similar = previous is not None and abs(previous.font_size-b.font_size) < 1.2
        same_column = previous is not None and abs(previous.x1-b.x1) < page.rect.width*.05
        continues = (previous is not None and not level and not previous_is_heading
                     and similar and same_column and -3 <= gap < max(9, b.font_size*.68))
        if continues and paragraphs:
            paragraphs[-1] += " " + b.text
        elif level:
            paragraphs.append(f'{"#" * level} {b.text}')
        else:
            paragraphs.append(b.text)
        previous = b
        previous_is_heading = level is not None
    if notes:
        paragraphs.append("### الحواشي والتعليقات")
        for b in _order_blocks(notes, page.rect.width, genre=genre):
            paragraphs.append(f"> {b.text}")
    return "\n\n".join(paragraphs).strip()


def _is_text_readable(page: fitz.Page) -> bool:
    txt = page.get_text("text", sort=False)
    # Many scans contain an invisible, corrupt OCR layer. This is an estimate,
    # not a certification that the text is faithful.
    good_chars = sum(1 for c in txt if c.isalpha())
    return good_chars >= 70 and "\ufffd" not in txt[:300]


def tesseract_installed() -> bool:
    try:
        import pytesseract
        # Windows Tesseract often is not added to PATH by the installer.
        if os.getenv("TESSERACT_CMD"):
            pytesseract.pytesseract.tesseract_cmd=os.environ["TESSERACT_CMD"]
        elif os.name == "nt":
            exe=r"C:\Program Files\Tesseract-OCR\tesseract.exe"
            if os.path.isfile(exe): pytesseract.pytesseract.tesseract_cmd=exe
        return "ara" in pytesseract.get_languages(config="")
    except Exception:
        return False


def ocr_local(page: fitz.Page, *, genre: str = "auto", remove_tatweel: bool = False) -> str:
    try:
        import pytesseract
        from PIL import Image, ImageOps, ImageEnhance
    except ImportError as e:
        raise RuntimeError("OCR lokal belum tersedia. Instal requirements.txt, Tesseract, dan paket bahasa ara.") from e
    if not tesseract_installed():
        raise RuntimeError("Data bahasa Arab Tesseract (ara.traineddata) belum terpasang. Lihat README.")
    dpi = 280 if genre == "turath" else 220
    pix = page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB, alpha=False)
    image = Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")
    image = ImageOps.autocontrast(image, cutoff=1)
    image = ImageEnhance.Contrast(image).enhance(1.2)
    raw = pytesseract.image_to_string(image, lang="ara", config="--psm 3 -c preserve_interword_spaces=1")
    return ocr_text_to_markdown(raw, remove_tatweel=remove_tatweel)


def ocr_text_to_markdown(raw: str, *, remove_tatweel: bool = False) -> str:
    groups, current = [], []
    for line in raw.splitlines():
        line = norm_text(line, remove_tatweel=remove_tatweel)
        if not line:
            if current:
                groups.append(" ".join(current))
                current = []
            continue
        if PAGE_NUM.fullmatch(line):
            continue
        if heading_depth(line) is not None and len(line) < 100:
            if current:
                groups.append(" ".join(current))
                current = []
            groups.append(line)
            continue
        current.append(line)
    if current:
        groups.append(" ".join(current))
    parts = []
    for text in groups:
        level = heading_depth(text)
        parts.append(f'{"#" * level} {text}' if level else text)
    return "\n\n".join(parts).strip()


def ocr_mistral_pages(doc: fitz.Document, indices: list[int], api_key: str,
                      *, status: Callable[[int, int], None] | None = None) -> list[PageResult]:
    if not api_key.strip():
        raise ValueError("Kunci API Mistral diperlukan untuk OCR AI.")
    results = []
    # Subset the PDF per request: no unselected/private pages are uploaded.
    for chunk_start in range(0, len(indices), 5):
        chunk = indices[chunk_start:chunk_start+5]
        subset = fitz.open()
        for i in chunk:
            subset.insert_pdf(doc, from_page=i, to_page=i)
        pdf_bytes = subset.tobytes(garbage=3, deflate=True)
        subset.close()
        payload = {
            "model": "mistral-ocr-latest",
            "document": {"type": "document_url", "document_url": "data:application/pdf;base64," + base64.b64encode(pdf_bytes).decode("ascii")},
            "include_image_base64": False,
            "table_format": "markdown",
            "include_blocks": False,
        }
        try:
            response = requests.post(MISTRAL_URL,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload, timeout=190)
        except requests.RequestException as e:
            raise RuntimeError("Tidak dapat terhubung ke OCR AI. Periksa internet dan coba lagi.") from e
        if not response.ok:
            reason = "API menolak permintaan. Periksa kunci API dan kuota."
            if response.status_code == 429:
                reason = "Batas penggunaan API tercapai (429); coba lagi nanti."
            elif response.status_code == 413:
                reason = "PDF terlalu besar untuk API; pilih rentang halaman lebih kecil."
            raise RuntimeError(f"OCR AI gagal (HTTP {response.status_code}). {reason}")
        try:
            returned = response.json()["pages"]
        except (ValueError, KeyError, TypeError) as e:
            raise RuntimeError("Format respons OCR AI tidak dikenal.") from e
        if len(returned) != len(chunk):
            raise RuntimeError("Jumlah halaman hasil OCR AI tidak cocok; proses dibatalkan agar tidak salah memberi nomor halaman.")
        for i, page_data in zip(chunk, returned):
            md = (page_data.get("markdown") or "").strip()
            warn = ["Periksa ulang kutipan, harakat, dan susunan hasyiyah; OCR AI tidak menjamin akurasi."]
            if re.search(r'!\[[^\]]*\]\([^\)]*\)', md):
                warn.append("Terdapat referensi gambar di Markdown; berkas gambar tidak ikut diekspor dalam versi ini.")
            if not md:
                warn.append("Halaman ini tidak menghasilkan teks.")
            results.append(PageResult(i + 1, md, "Mistral OCR", arabic_ratio(md), warn))
        if status:
            status(min(chunk_start + len(chunk), len(indices)), len(indices))
    return results


def convert(pdf_bytes: bytes, *, start: int, end: int, mode: str = "auto", genre: str = "auto",
            keep_notes: bool = True, remove_tatweel: bool = False,
            api_key: str = "", status: Callable[[int, int], None] | None = None) -> dict:
    if not pdf_bytes.startswith(b"%PDF-"):
        raise ValueError("Berkas bukan PDF yang valid.")
    if mode not in {"auto", "native", "local", "ai"}:
        raise ValueError("Mode konversi tidak dikenal.")
    if genre not in {"auto", "turath", "modern"}:
        raise ValueError("Jenis kitab tidak dikenal.")
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception as e:
        raise ValueError("PDF rusak, terenkripsi, atau tidak dapat dibaca.") from e
    with doc:
        if doc.needs_pass:
            raise ValueError("PDF terkunci sandi. Buka kuncinya terlebih dahulu.")
        if start < 1 or end < start or end > len(doc):
            raise ValueError(f"Rentang harus 1 sampai {len(doc)} halaman.")
        indices = list(range(start - 1, end))
        limit = MAX_PAGES_AI if mode == "ai" else MAX_PAGES_NATIVE if mode == "native" else MAX_PAGES_LOCAL
        if len(indices) > limit:
            raise ValueError(f"Maksimal {limit} halaman per proses. Lanjutkan dengan rentang halaman berikutnya.")
        if mode == "ai":
            pages = ocr_mistral_pages(doc, indices, api_key, status=status)
        else:
            pages = []
            for count, i in enumerate(indices, start=1):
                page = doc[i]
                use_native = mode == "native" or (mode == "auto" and _is_text_readable(page))
                if use_native:
                    md = native_to_markdown(page, genre=genre, keep_notes=keep_notes, remove_tatweel=remove_tatweel)
                    engine = "Teks PDF"
                    warnings = []
                    if not md:
                        warnings.append("Tidak ada teks yang bisa diekstrak. Gunakan mode OCR lokal atau AI.")
                    else:
                        warnings.append("Urutan kolom dan catatan kaki diestimasi; bandingkan dengan halaman asli.")
                else:
                    md = ocr_local(page, genre=genre, remove_tatweel=remove_tatweel)
                    engine = "OCR Arab lokal"
                    warnings = ["OCR lokal mungkin salah membaca huruf, harakat, dan hasyiyah; periksa dengan PDF asli."]
                    if not md:
                        warnings.append("Tidak ada teks yang dikenali pada halaman ini.")
                ratio = arabic_ratio(md)
                if md and ratio < .25:
                    warnings.append("Teks terdeteksi mengandung sedikit huruf Arab. Pastikan PDF dan hasilnya sesuai.")
                pages.append(PageResult(i+1, md, engine, ratio, warnings))
                if status:
                    status(count, len(indices))
        return {
            "page_count": len(doc),
            "start": start,
            "end": end,
            "genre": genre,
            "mode": mode,
            "pages": [p.to_dict() for p in pages],
            "converted": len(pages),
            "empty_pages": sum(not p.markdown for p in pages),
            "arabic_ratio": round(arabic_ratio("\n".join(p.markdown for p in pages)), 3),
        }


def inspect_pdf(pdf_bytes: bytes) -> dict:
    if not pdf_bytes.startswith(b"%PDF-"):
        raise ValueError("Berkas bukan PDF yang valid.")
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception as e:
        raise ValueError("PDF tidak dapat dibuka.") from e
    with doc:
        if doc.needs_pass:
            raise ValueError("PDF terkunci sandi.")
        n = len(doc)
        samples = sorted(set([0, max(0, n//2), n-1]))
        sample_readable = sum(_is_text_readable(doc[i]) for i in samples)
        sample_arabic = round(sum(arabic_ratio(doc[i].get_text()) for i in samples)/max(1,len(samples)), 2)
        return {"pages": n, "sample_text_pages": sample_readable, "samples": len(samples),
                "sample_arabic_ratio": sample_arabic, "recommended": "auto" if sample_readable else "local",
                "max_pages_local": MAX_PAGES_LOCAL, "max_pages_ai": MAX_PAGES_AI}
