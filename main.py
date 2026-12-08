"""Local-first KitabMD web interface and JSON API."""
from __future__ import annotations

import base64
import io
import json
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
import zipfile
from pathlib import Path

from dotenv import load_dotenv
# Load private local configuration before importing converter/jobs constants.
APP_ROOT = Path(__file__).resolve().parent
load_dotenv(APP_ROOT / ".env")
# Bundle official Arabic Tesseract data for local Windows use. Never override
# a user-specified TESSDATA_PREFIX or Linux system package location.
if os.name == "nt" and not os.getenv("TESSDATA_PREFIX") and (APP_ROOT/"tessdata"/"ara.traineddata").is_file():
    os.environ["TESSDATA_PREFIX"] = str(APP_ROOT/"tessdata")

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, Request, Header
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
import fitz
from pydantic import BaseModel, Field

from converter import convert, inspect_pdf, MAX_PAGES_LOCAL, MAX_PAGES_AI, MAX_PAGES_NATIVE
from jobs import BatchManager, MAX_FILES, MAX_FILE_PAGES, MAX_TOTAL_UPLOAD, WAVE_SIZE, RETAIN_HOURS, notification_options

MAX_UPLOAD = int(os.getenv("MAX_UPLOAD_MB", "40")) * 1024 * 1024
@asynccontextmanager
async def lifespan(app: FastAPI):
    manager = BatchManager(Path(os.getenv("DATA_DIR", str(APP_ROOT / "data"))))
    app.state.batch_manager = manager
    manager.start()
    try:
        yield
    finally:
        manager.stop()


app = FastAPI(title="KitabMD", description="PDF Arab → Markdown", version="3.1.2",
              docs_url="/api/docs", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=APP_ROOT / "static"), name="static")
# Limit concurrent CPU-heavy OCR jobs on small cloud instances.
CONVERT_LOCK = threading.BoundedSemaphore(1)
NOTIFY_TEST_LOCK = threading.Lock()
NOTIFY_TEST_AT = 0.0


@app.middleware("http")
async def optional_password(request: Request, call_next):
    password = os.getenv("APP_PASSWORD", "").strip()
    if os.getenv("REQUIRE_AUTH", "0") == "1" and not password and request.url.path != "/api/health":
        return JSONResponse({"detail":"APP_PASSWORD belum diatur. Situs privat terkunci demi keamanan."},status_code=503)
    if password and request.url.path != "/api/health":
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        valid = False
        if scheme.lower() == "basic" and token:
            try:
                decoded = base64.b64decode(token, validate=True).decode("utf-8")
                user, sep, supplied = decoded.partition(":")
                valid = bool(sep) and secrets.compare_digest(user, "kitabmd") and secrets.compare_digest(supplied, password)
            except (ValueError, UnicodeError):
                valid = False
        if not valid:
            return JSONResponse({"detail": "Masukkan akun KitabMD untuk melanjutkan."}, status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="KitabMD"', "Cache-Control": "no-store"})
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def read_pdf(file: UploadFile) -> bytes:
    data = file.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, f"PDF terlalu besar. Batas {MAX_UPLOAD // 1048576} MB; pecah PDF menjadi beberapa bagian.")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(400, "Hanya berkas PDF yang didukung.")
    return data


@app.get("/", response_class=HTMLResponse)
def home():
    return (APP_ROOT / "static" / "index.html").read_text(encoding="utf-8")


@app.get("/api/health")
def health():
    return {"ok": True, "app": "KitabMD", "version": "3.1.2"}


@app.get("/api/config")
def config():
    return {"version":"3.1.2", "max_upload_mb": MAX_UPLOAD // (1024*1024),
            "max_pages_local": MAX_PAGES_LOCAL,
            "max_pages_native": MAX_PAGES_NATIVE,
            "max_pages_ai": MAX_PAGES_AI,
            "max_batch_files": MAX_FILES, "batch_wave_size": WAVE_SIZE,
            "max_file_pages": MAX_FILE_PAGES,
            "max_batch_mb": MAX_TOTAL_UPLOAD // (1024*1024),
            "retention_hours": RETAIN_HOURS,
            "notifications": notification_options(),
            "ai_batch_enabled": bool(os.getenv("MISTRAL_API_KEY")),
            "ocr_workers": __import__('turbo').worker_count(),
            "privacy_mode":bool(os.getenv("APP_PASSWORD")) or os.getenv("REQUIRE_AUTH")=="1"}


@app.get("/api/diagnostics/ocr")
def ocr_diagnostics():
    from converter import tesseract_installed
    opts = notification_options()
    return {"arabic_ocr_ready":tesseract_installed(),
            "workers": __import__("turbo").worker_count(),
            "windows_desktop_notifications": os.name=="nt",
            "email_ready":opts["email"],"email_provider":opts["email_provider"]}


@app.post("/api/inspect")
def inspect(file: UploadFile = File(...)):
    data = read_pdf(file)
    try:
        return {**inspect_pdf(data), **config()}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/convert")
def convert_api(
    file: UploadFile = File(...),
    start: int = Form(1),
    end: int = Form(...),
    genre: str = Form("auto"),
    mode: str = Form("auto"),
    keep_notes: bool = Form(True),
    remove_tatweel: bool = Form(False),
    api_key: str = Form(""),
):
    if not CONVERT_LOCK.acquire(blocking=False):
        raise HTTPException(429, "Konversi lain sedang berlangsung. Coba kembali setelah selesai.")
    try:
        data = read_pdf(file)
        try:
            return convert(data, start=start, end=end, genre=genre, mode=mode,
                           keep_notes=keep_notes, remove_tatweel=remove_tatweel,
                           api_key=api_key)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except RuntimeError as e:
            raise HTTPException(502, str(e)) from e
    finally:
        CONVERT_LOCK.release()


@app.post("/api/render-page")
def render_page(file: UploadFile = File(...), page: int = Form(...)):
    data = read_pdf(file)
    try:
        with fitz.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass:
                raise HTTPException(400, "PDF terkunci sandi.")
            if page < 1 or page > len(doc):
                raise HTTPException(400, "Nomor halaman di luar rentang PDF.")
            pix = doc[page - 1].get_pixmap(dpi=144, colorspace=fitz.csRGB, alpha=False)
            png = pix.tobytes("png")
            return Response(content=png, media_type="image/png", headers={"Cache-Control": "no-store"})
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, "Halaman PDF tidak dapat dirender.") from e


class ExportPage(BaseModel):
    number: int = Field(ge=1)
    markdown: str = Field(max_length=2_000_000)


class ExportBundle(BaseModel):
    filename: str = Field(max_length=255)
    pages: list[ExportPage] = Field(max_length=120)
    metadata: dict = Field(default_factory=dict)


@app.post("/api/export/zip")
def export_zip(payload: ExportBundle):
    # The server doesn't keep conversion results. The browser sends the edited
    # per-page text back solely to build a ZIP in memory.
    title = re.sub(r"[^a-zA-Z0-9_\-]", "_", Path(payload.filename).stem)[:65] or "kitab"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for page in payload.pages:
            archive.writestr(f"halaman_{page.number:04d}.md", page.markdown)
        archive.writestr("manifest.json", json.dumps({"filename": payload.filename,
            "pages": [p.number for p in payload.pages], "metadata": payload.metadata},
            ensure_ascii=False, indent=2))
    buffer.seek(0)
    return StreamingResponse(buffer, media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{title}_per_halaman.zip"'})


# v2: Long-running, durable when DATA_DIR is persistent, token-protected jobs.
def get_manager() -> BatchManager:
    manager = getattr(app.state, "batch_manager", None)
    if manager is None:
        raise HTTPException(503, "Pekerja antrean belum siap. Coba muat ulang aplikasi.")
    return manager


def authorized_action(fn, *args):
    try:
        return fn(*args)
    except PermissionError:
        # Do not reveal the existence of a batch to callers without a token.
        raise HTTPException(404, "Antrean tidak ditemukan atau akses ditolak.") from None
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(409, str(e)) from e


@app.post("/api/batches", status_code=202)
def create_batch(
    files: list[UploadFile] = File(...),
    mode: str = Form("auto"),
    genre: str = Form("auto"),
    stages: str = Form("auto"),
    keep_notes: bool = Form(True),
    remove_tatweel: bool = Form(False),
    notify_email: str = Form(""),
    notify_telegram: str = Form(""),
):
    try:
        return get_manager().submit(files, mode=mode, genre=genre, stages=stages,
             keep_notes=keep_notes, remove_tatweel=remove_tatweel,
             notify_email=notify_email.strip(), notify_telegram=notify_telegram.strip(),
             max_file_upload=MAX_UPLOAD)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/batches/{batch_id}")
def batch_status(batch_id: str, x_batch_token: str = Header(default="")):
    result = authorized_action(get_manager().status, batch_id, x_batch_token)
    return JSONResponse(result, headers={"Cache-Control":"no-store"})


@app.post("/api/batches/{batch_id}/retry")
def retry_batch(batch_id: str, x_batch_token: str = Header(default="")):
    return authorized_action(get_manager().retry_failed,batch_id,x_batch_token)


@app.get('/api/notifications/status')
def notification_status():
    from jobs import notification_options
    opts = notification_options()
    recipient = os.getenv('NOTIFY_TO_EMAIL','').strip()
    masked = (recipient[:2] + '***@' + recipient.split('@',1)[-1]) if '@' in recipient else ''
    return {'ready':opts['email'], 'provider':opts['email_provider'],
            'recipient':masked, 'desktop':opts['desktop'],
            'hint': 'Gunakan ATUR_EMAIL_WINDOWS.bat lalu restart server' if not opts['email'] else 'Siap mengirim uji; status terkirim baru dipastikan setelah uji berhasil.'}


@app.post("/api/notifications/test")
def test_notification():
    """Owner-only under APP_PASSWORD. Rate limited; never accepts an email from clients."""
    global NOTIFY_TEST_AT
    from jobs import send_desktop_notification, _send_email, safe_email_error
    options=notification_options()
    if not (options['email'] or options['desktop']):
        raise HTTPException(400,"Notifikasi belum disiapkan. Isi .env untuk email.")
    with NOTIFY_TEST_LOCK:
        if time.monotonic()-NOTIFY_TEST_AT < 60:
            raise HTTPException(429,"Uji notifikasi maksimal sekali per 60 detik.")
        NOTIFY_TEST_AT=time.monotonic()
    errors=[]; sent=[]
    if options['desktop']:
        ok,msg=send_desktop_notification('KitabMD · Uji notifikasi',
            'Notifikasi dari KitabMD v3 di laptop berhasil.')
        if ok:sent.append('Windows')
        else:errors.append(msg)
    if options['email']:
        try:
            _send_email(os.environ['NOTIFY_TO_EMAIL'], 'KitabMD v3 · Tes notifikasi',
                'Konfigurasi email KitabMD aktif. Ini hanya pesan pengujian.')
            sent.append('email')
        except Exception as exc:
            errors.append(safe_email_error(exc))
    return {'sent':sent,'errors':errors}


@app.post('/api/batches/{batch_id}/notifications/retry')
def retry_batch_notification(batch_id: str, x_batch_token: str = Header(default='')):
    return authorized_action(get_manager().retry_email,batch_id,x_batch_token)


@app.delete('/api/batches/{batch_id}/files/{document_id}')
def remove_book(batch_id: str, document_id: str, x_batch_token: str = Header(default='')):
    return authorized_action(get_manager().remove_document,batch_id,x_batch_token,document_id)


@app.post('/api/batches/{batch_id}/files/{document_id}/retry')
def retry_book(batch_id: str, document_id: str,
               mode: str = Form('original'), all_pages: bool = Form(False),
               x_batch_token: str = Header(default='')):
    return authorized_action(lambda: get_manager().retry_document(batch_id,x_batch_token,document_id,
                                                                    mode=mode,all_pages=all_pages))


@app.post("/api/batches/{batch_id}/cancel")
def cancel_batch(batch_id: str, x_batch_token: str = Header(default="")):
    return authorized_action(get_manager().request_cancel, batch_id, x_batch_token)


@app.get("/api/batches/{batch_id}/files/{document_id}/pages/{page}")
def batch_page(batch_id: str, document_id: str, page: int, x_batch_token: str = Header(default="")):
    return authorized_action(get_manager().page, batch_id, x_batch_token, document_id, page)


@app.get("/api/batches/{batch_id}/download")
def batch_download(batch_id: str, x_batch_token: str = Header(default="")):
    buffer = authorized_action(get_manager().download_zip, batch_id, x_batch_token)
    def chunks():
        try:
            while data := buffer.read(128*1024):
                yield data
        finally:
            buffer.close()
    return StreamingResponse(chunks(), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="kitabmd_{batch_id[:10]}.zip"',
        "Cache-Control": "no-store"})


@app.get("/api/batches/{batch_id}/files/{document_id}/download")
def file_download(batch_id: str, document_id: str, x_batch_token: str = Header(default="")):
    markdown, filename = authorized_action(get_manager().download_document, batch_id, x_batch_token, document_id)
    from urllib.parse import quote
    return Response(content=markdown.encode("utf-8"), media_type="text/markdown; charset=utf-8", headers={
        "Content-Disposition": f"attachment; filename=kitab.md; filename*=UTF-8''{quote(filename)}",
        "Cache-Control":"no-store"})


def verify_local_folder_request(request: Request, *, write: bool=False):
    """Not a remote-computer-control API: access requires localhost and opt-in."""
    import ipaddress
    from urllib.parse import urlparse
    peer = request.client.host if request.client else ''
    hostname = (request.url.hostname or '').lower()
    try:
        peer_is_loopback = ipaddress.ip_address(peer).is_loopback
    except ValueError:
        peer_is_loopback = peer == 'testclient'  # local-only FastAPI test harness
    if not peer_is_loopback or hostname not in {'localhost','127.0.0.1','::1','testserver'}:
        raise HTTPException(403,'Folder laptop hanya tersedia pada server KitabMD lokal.')
    origin = request.headers.get('origin','')
    if origin and (urlparse(origin).hostname or '').lower() != hostname:
        raise HTTPException(403,'Permintaan tidak berasal dari aplikasi lokal yang sama.')
    if write and request.headers.get('X-KitabMD-Local') != '1':
        raise HTTPException(403,'Permintaan akses folder memerlukan izin eksplisit aplikasi lokal.')


@app.get('/api/local-folder/status')
def get_local_folder_status(request: Request):
    verify_local_folder_request(request)
    return get_manager().local_folder.status()


@app.get('/api/local-folder/jobs')
def get_local_folder_jobs(request: Request, x_kitabmd_local: str = Header(default='')):
    verify_local_folder_request(request,write=True)
    return get_manager().local_folder.jobs()


@app.post('/api/local-folder/import', status_code=202)
def import_local_folder(request: Request):
    verify_local_folder_request(request,write=True)
    try:
        return get_manager().local_folder.import_once()
    except ValueError as error:
        raise HTTPException(400,str(error)) from error


@app.delete("/api/batches/{batch_id}", status_code=204)
def delete_batch(batch_id: str, x_batch_token: str = Header(default="")):
    authorized_action(get_manager().delete, batch_id, x_batch_token)
    return Response(status_code=204)
