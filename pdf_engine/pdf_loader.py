"""
تحميل ومعالجة عدة ملفات PDF
"""
import ctypes
import gc
import os
import sys
import threading
import fitz
import numpy as np
from PIL import Image
import io
from typing import List

# Re-entrant global lock shared across upload, classify, extract, and openings_counter so
# 512MB hosts (Render) NEVER render two heavy PDF pixmaps in RAM simultaneously and
# nested callers on the same worker thread NEVER self-deadlock.
PDF_RENDER_LOCK = threading.RLock()

# Cap MuPDF's internal C-level stream cache cleanly:
# 16MB on 512MB Render hosts; 128MB on 8GB Railway/VPS hosts (fast rendering + bounded idle RAM).
try:
    fitz.TOOLS.store_maxsize = (
        16 * 1024 * 1024 if os.environ.get("RENDER") in ("true", "1") else 128 * 1024 * 1024
    )
except Exception:
    pass


def release_memory() -> None:
    """Aggressively free MuPDF C cache, Python cyclic garbage, and Linux glibc arenas."""
    try:
        fitz.TOOLS.store_shrink(100)
    except Exception:
        pass
    gc.collect()
    if sys.platform.startswith("linux"):
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass


def load_pdf_pages(pdf_bytes: bytes, dpi: int = 150) -> List[np.ndarray]:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    pages = []
    
    # Dynamic DPI reduction ONLY on 512MB Render hosts; 8GB Railway keeps full requested DPI
    page_count = len(doc)
    if os.environ.get("RENDER") in ("true", "1"):
        if page_count > 10:
            dpi = min(dpi, 50)
        elif page_count > 3:
            dpi = min(dpi, 72)
        else:
            dpi = min(dpi, 100)
        
    for page_num in range(page_count):
        page = doc[page_num]
        mat  = fitz.Matrix(dpi / 72, dpi / 72)
        pix  = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=True)
        img  = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGBA")
        bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
        bg.paste(img, (0, 0), img)
        arr  = np.array(bg.convert("RGB"))[:, :, ::-1].copy()
        pages.append(arr)
    doc.close()
    return pages


def fast_save_pdf_pages(pdf_source: bytes | str, project_id: int, prefix: str, start_idx: int) -> int:
    """
    High-speed PDF image extractor using pure C++ PyMuPDF rendering.
    Bypasses PIL/Numpy entirely to avoid memory leaks and strided byte exceptions.
    Renders directly to compressed JPEG (quality=95, max 1600px).
    Returns the number of pages processed.
    """
    from utils.storage import save_raw_image_to_cache

    import gc
    if isinstance(pdf_source, str):
        doc = fitz.open(pdf_source)
    else:
        doc = fitz.open(stream=pdf_source, filetype="pdf")
    page_count = len(doc)

    is_render = os.environ.get("RENDER") in ("true", "1")
    cap_px = 1000.0 if is_render else 2000.0
    max_scale = 1.4 if is_render else 2.4
    jpg_q = 85 if is_render else 92

    for page_num in range(page_count):
        try:
            with PDF_RENDER_LOCK:
                page = doc[page_num]
                rect = page.rect
                w, h = rect.width, rect.height

                max_dim = max(w, h)
                if max_dim > 0:
                    scale = min(cap_px / max_dim, max_scale)
                else:
                    scale = 1.0

                mat = fitz.Matrix(scale, scale)
                try:
                    pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)
                except Exception:
                    pix = page.get_pixmap(colorspace=fitz.csRGB)

                jpg_bytes = pix.tobytes("jpg", jpg_quality=jpg_q)
                pix = None  # Free PyMuPDF C memory immediately
                page = None

            global_idx = start_idx + page_num
            filename = f"{prefix}_page_{global_idx}.jpg"
            save_raw_image_to_cache(project_id, filename, jpg_bytes, format="JPEG")
            del jpg_bytes
        except Exception as page_err:
            print(f"[fast_save_pdf_pages] Warning: failed page {page_num}: {page_err}")

        # Release C store + glibc arenas regularly so idle RAM stays low (cheap usage on Railway)
        if is_render or page_num % 6 == 0:
            release_memory()

    doc.close()
    doc = None
    release_memory()
    return page_count


def extract_page_text(pdf_source: bytes | str) -> List[str]:
    """يستخرج النص المباشر من كل صفحة PDF بدون OCR — أسرع للتصنيف الأولي"""
    if isinstance(pdf_source, str):
        doc = fitz.open(pdf_source)
    else:
        doc = fitz.open(stream=pdf_source, filetype="pdf")
    texts = []
    for page in doc:
        try:
            texts.append(page.get_text().strip())
        except Exception:
            texts.append("")
    doc.close()
    return texts


def classify_page_by_text(page_text: str, page_image: np.ndarray = None) -> str:
    """يصنف الصفحة بناءً على النص — يرجع مفتاح PAGE_ITEMS_MAP"""
    from pdf_engine.smart_classifier import PAGE_ITEMS_MAP

    text_lower = page_text.lower()
    scores     = {}
    for page_type, config in PAGE_ITEMS_MAP.items():
        score = sum(1 for kw in config["drawing_keywords"] if kw.lower() in text_lower)
        if page_type == "schedules" and score > 0:
            score += 5
        scores[page_type] = score

    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "unknown"


def page_to_pil(page_array: np.ndarray) -> Image.Image:
    return Image.fromarray(page_array[:, :, ::-1].copy())


def get_page_count(pdf_bytes: bytes) -> int:
    doc   = fitz.open(stream=pdf_bytes, filetype="pdf")
    count = len(doc)
    doc.close()
    return count
