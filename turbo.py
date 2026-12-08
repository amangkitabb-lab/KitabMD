"""KitabMD v3 hybrid processing: fast native/matn, conservative hasyiyah OCR.

Page-scoped PyMuPDF documents allow safe OCR parallelism across threads;
Tesseract runs in subprocesses. Layout detection is a heuristic, never proof.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
import io
import os
import re
import statistics
from typing import Callable

import fitz
from PIL import Image, ImageEnhance, ImageOps

from converter import (
    PageResult, arabic_ratio, extract_blocks, native_to_markdown, norm_text,
    ocr_text_to_markdown, tesseract_installed, _is_text_readable,
)

ARABIC_ANY = re.compile(r"[\u0600-\u06ff]")


def worker_count(requested: str | int | None = None) -> int:
    """Limit OCR load: each 250-dpi Tesseract subprocess uses significant RAM."""
    raw = requested if requested is not None else os.getenv("OCR_WORKERS", "auto")
    if str(raw).lower() == "auto":
        cpus = os.cpu_count() or 2
        # Two is safer on consumer Windows machines; add one for >=8 cores.
        return 3 if cpus >= 8 else 2 if cpus >= 4 else 1
    try:
        return max(1, min(4, int(raw)))
    except (ValueError, TypeError):
        return 2


def _scan_gutters(image: Image.Image) -> dict:
    """Detect side marginalia only if an inked margin has a visible white gutter.

    A downscaled grayscale projection is cheap, but uncertain on old prints.
    Uncertain pages stay whole to avoid cropping away text.
    """
    gray = image.convert("L")
    thumb_width = 620
    height = max(200, round(gray.height * thumb_width / gray.width))
    small = gray.resize((thumb_width, height))
    y0, y1 = int(height * .12), int(height * .87)
    strip = small.crop((0, y0, thumb_width, y1))
    bw = strip.point(lambda px: 255 if px < 155 else 0).convert("L")
    raw = list(bw.get_flattened_data() if hasattr(bw, "get_flattened_data") else bw.getdata())
    h = strip.height
    density = [sum(raw[y * thumb_width + x] > 0 for y in range(h)) / h for x in range(thumb_width)]
    smoothing = 9
    smoothed = [sum(density[max(0, i-smoothing):min(thumb_width, i+smoothing+1)]) /
                (min(thumb_width, i+smoothing+1)-max(0, i-smoothing))
                for i in range(thumb_width)]
    middle = statistics.mean(smoothed[round(thumb_width*.35):round(thumb_width*.65)])
    if middle < .012:
        return {"hasyiyah": False, "left_gutter": None, "right_gutter": None, "reason": "konten tengah terlalu sedikit"}

    def side(lo: float, hi: float, outer: tuple[float, float]):
        a,b=round(lo*thumb_width),round(hi*thumb_width)
        candidate=min(range(a,b), key=lambda n: smoothed[n])
        gap_level=statistics.mean(smoothed[max(0,candidate-5):candidate+6])
        outer_ink=statistics.mean(smoothed[round(outer[0]*thumb_width):round(outer[1]*thumb_width)])
        # A meaningful inked side area, separated by significantly quieter gutter.
        if outer_ink >= .018 and gap_level < .25 * min(outer_ink, middle) and gap_level < .045:
            return round(candidate/thumb_width,3)
        return None

    left=side(.19,.37,(.07,.17))
    right=side(.63,.81,(.83,.93))
    return {"hasyiyah": bool(left or right), "left_gutter":left,
            "right_gutter":right, "reason":"gutter margin terdeteksi" if left or right else "margin tidak meyakinkan"}


def detect_native_margins(page: fitz.Page) -> dict:
    """High-confidence native text hasyiyah detection from positioned blocks."""
    blocks=extract_blocks(page)
    width=page.rect.width
    core=[b for b in blocks if b.x0 < width*.7 and b.x1 > width*.3 and len(b.text)>25]
    right=[b for b in blocks if b.mid_x>width*.81 and len(b.text)>17 and ARABIC_ANY.search(b.text)]
    left=[b for b in blocks if b.mid_x<width*.19 and len(b.text)>17 and ARABIC_ANY.search(b.text)]
    core_chars=sum(len(b.text) for b in core)
    regions=[]
    for label,side in (("right",right),("left",left)):
        if len(side)>=2 and sum(len(b.text) for b in side)>110 and core_chars>180:
            regions.append(label)
    return {"hasyiyah":bool(regions),"regions":regions,"core_chars":core_chars}


def native_marginalia_to_md(page: fitz.Page, *, keep_notes=True, remove_tatweel=False) -> str:
    """Preserve main and marginal texts separately when block positions are clear."""
    width=page.rect.width
    blocks=extract_blocks(page)
    main=[]; right=[]; left=[]
    layout=detect_native_margins(page)
    for b in blocks:
        if "right" in layout["regions"] and b.mid_x > width*.81:
            right.append(b)
        elif "left" in layout["regions"] and b.mid_x < width*.19:
            left.append(b)
        else:
            main.append(b)
    def md(items):
        return "\n\n".join(norm_text(b.text,remove_tatweel=remove_tatweel) for b in
                           sorted(items,key=lambda b:(b.y0,-b.x0))).strip()
    parts=["## المتن والشرح\n\n"+md(main)]
    if right: parts.append("### الحاشية اليمنى\n\n"+md(right))
    if left: parts.append("### الحاشية اليسرى\n\n"+md(left))
    return "\n\n".join(parts)


def _recognize(img: Image.Image, *, precise: bool, remove_tatweel: bool, psm: int = 3) -> str:
    import pytesseract
    img = ImageOps.autocontrast(img.convert('L'), cutoff=1)
    if precise:
        img = ImageEnhance.Contrast(img).enhance(1.25)
    raw = pytesseract.image_to_string(img, lang="ara",
        config=f"--psm {psm} -c preserve_interword_spaces=1",
        timeout=int(os.getenv("OCR_TIMEOUT_SECONDS", "150")))
    return ocr_text_to_markdown(raw, remove_tatweel=remove_tatweel)


def process_page(pdf_bytes: bytes, number: int, *, genre="auto", profile="smart",
                 keep_notes=True, remove_tatweel=False) -> dict:
    """Return exactly one page result. No file mutations; callers checkpoint it."""
    if profile not in {"smart","fast","precision"}:
        raise ValueError("Profil OCR tidak dikenal")
    if genre not in {"auto","turath","modern"}:
        raise ValueError("Jenis naskah tidak dikenal")
    with fitz.open(stream=pdf_bytes,filetype="pdf") as pdf:
        if pdf.needs_pass or number<1 or number>len(pdf):
            raise ValueError("PDF terkunci atau nomor halaman tidak valid")
        page=pdf[number-1]
        if _is_text_readable(page):
            margins=detect_native_margins(page) if profile != 'fast' else {"hasyiyah":False}
            if margins["hasyiyah"]:
                md=native_marginalia_to_md(page,keep_notes=keep_notes,remove_tatweel=remove_tatweel)
                engine="Teks PDF · hasyiyah terpisah"
                warnings=["Pemisahan teks pinggir berdasarkan posisi blok; periksa halaman asli."]
            else:
                md=native_to_markdown(page, genre=genre, keep_notes=keep_notes,
                                      remove_tatweel=remove_tatweel)
                engine="Teks PDF · Turbo"
                warnings=["Urutan paragraf/catatan kaki adalah perkiraan; verifikasi sumber."]
        else:
            if not tesseract_installed():
                raise RuntimeError("Tesseract OCR Arab 'ara' belum terpasang; jalankan installer OCR Windows.")
            dpi = 185 if profile in ("smart","fast") else 280
            # Avoid repeated render: detect marginalia from the same bitmap.
            pix=page.get_pixmap(dpi=dpi, colorspace=fitz.csRGB,alpha=False)
            img=Image.frombytes('RGB',(pix.width,pix.height),pix.samples)
            gutters=(_scan_gutters(img) if profile!="fast" else {"hasyiyah":False})
            if gutters["hasyiyah"]:
                # Higher resolution is reserved exclusively for pages with marginalia.
                if dpi<280:
                    pix=page.get_pixmap(dpi=280,colorspace=fitz.csRGB,alpha=False)
                    img=Image.frombytes('RGB',(pix.width,pix.height),pix.samples)
                width=img.width
                left=(round(gutters['left_gutter']*width) if gutters['left_gutter'] else None)
                right=(round(gutters['right_gutter']*width) if gutters['right_gutter'] else None)
                start=left or 0; end=right or width
                # Small overlap protects characters near the gutter.
                pad=max(3,round(.008*width))
                main=_recognize(img.crop((max(0,start-pad),0,min(width,end+pad),img.height)),
                    precise=True,remove_tatweel=remove_tatweel,psm=3)
                pieces=["## المتن والشرح\n\n"+main] if main else []
                if right:
                    side=_recognize(img.crop((max(0,right-pad),0,width,img.height)),
                        precise=True,remove_tatweel=remove_tatweel,psm=3)
                    if side: pieces.append('### الحاشية اليمنى\n\n'+side)
                if left:
                    side=_recognize(img.crop((0,0,min(width,left+pad),img.height)),
                        precise=True,remove_tatweel=remove_tatweel,psm=3)
                    if side: pieces.append('### الحاشية اليسرى\n\n'+side)
                md='\n\n'.join(pieces)
                engine='OCR Arab · Precision Hasyiyah'
                warnings=['Hasyiyah diduga dari pemisah visual. Wajib cek pemotongan margin dan urutan baca.']
            else:
                if profile=='precision':
                    pix=page.get_pixmap(dpi=280,colorspace=fitz.csRGB,alpha=False)
                    img=Image.frombytes('RGB',(pix.width,pix.height),pix.samples)
                md=_recognize(img, precise=profile=='precision',remove_tatweel=remove_tatweel)
                engine='OCR Arab · Precision' if profile=='precision' else 'OCR Arab · Turbo'
                warnings=['OCR scan mungkin keliru pada harakat, catatan kaki, dan kata mirip.']
                if genre=='turath' and profile=='smart':
                    warnings.append('Tidak ditemukan margin terpisah secara meyakinkan; untuk hasyiyah rumit gunakan Precision dan periksa PDF.')
        if not md.strip():
            warnings.append('Halaman tidak menghasilkan teks; lihat PDF asli.')
        ratio=arabic_ratio(md)
        if md and ratio<.25:
            warnings.append('Rasio huruf Arab rendah; periksa teks hasil.')
        return PageResult(number,md,engine,ratio,warnings).to_dict()


def process_pages(pdf_bytes:bytes, numbers:list[int], *, profile="smart", genre="auto",
                  keep_notes=True, remove_tatweel=False,
                  on_result:Callable[[dict,bool],None]|None=None,
                  workers:int|str|None=None, cancel_check:Callable[[],bool]|None=None) -> list[dict]:
    """Process pages concurrently and checkpoint each page on completion.

    A failing page does not discard successful neighbors. The HTTP worker
    remains responsive; concurrency is capped to avoid memory exhaustion.
    """
    from concurrent.futures import CancelledError
    if not numbers: return []
    result_by_number={}
    pool=ThreadPoolExecutor(max_workers=min(worker_count(workers),len(numbers)),thread_name_prefix='kitabmd-ocr')
    try:
        futures={pool.submit(process_page,pdf_bytes,n,genre=genre,profile=profile,
                    keep_notes=keep_notes,remove_tatweel=remove_tatweel):n for n in numbers}
        for future in as_completed(futures):
            number=futures[future]
            try:
                data=future.result()
                success=bool(data.get('markdown','').strip())
            except CancelledError:
                continue
            except Exception as exc:
                data={"number":number,"markdown":"","engine":"Gagal",
                      "arabic_ratio":0.,"warnings":[str(exc)[:240] or 'Gagal OCR.']}
                success=False
            result_by_number[number]=data
            if on_result:
                on_result(data,success)
            if cancel_check and cancel_check():
                for f in futures:
                    if not f.done():f.cancel()
                break
    finally:
        pool.shutdown(wait=True,cancel_futures=True)
    return [result_by_number[n] for n in numbers if n in result_by_number]
