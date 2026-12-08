"""Persistent single-worker batch queue for KitabMD.

Designed for one Uvicorn worker and one mounted volume. Free, ephemeral web
services can lose both the SQLite database and uploaded PDFs on restart.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import secrets
import shutil
import smtplib
import socket
import ssl
from email.message import EmailMessage
from concurrent.futures import ThreadPoolExecutor
import sqlite3
import tempfile
import threading
import time
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import fitz
import requests

from converter import convert, MAX_PAGES_AI, MAX_PAGES_LOCAL, MAX_PAGES_NATIVE
from turbo import process_pages, worker_count

FINAL = {"completed", "partial", "failed", "cancelled"}
MAX_FILES = int(os.getenv("MAX_BATCH_FILES", "30"))
WAVE_SIZE = int(os.getenv("BATCH_WAVE_SIZE", "10"))
MAX_FILE_PAGES = int(os.getenv("MAX_FILE_PAGES", "500"))
MAX_TOTAL_UPLOAD = int(os.getenv("MAX_BATCH_MB", "80")) * 1024 * 1024
MAX_ACTIVE_BATCHES = int(os.getenv("MAX_ACTIVE_BATCHES", "3"))
RETAIN_HOURS = int(os.getenv("JOB_RETENTION_HOURS", "24"))
POLL_SECONDS = 0.8
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
TELEGRAM_PATTERN = re.compile(r"^-?[0-9]{5,20}$")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_filename(filename: str) -> str:
    return Path((filename or "kitab.pdf").replace("\\", "/")).name[:180]


def safe_basename(filename: str) -> str:
    stem = Path(clean_filename(filename)).stem
    return re.sub(r"[^\w\u0600-\u06ff-]+", "_", stem, flags=re.UNICODE).strip("_")[:65] or "kitab"


def auto_stages(pages: int) -> int:
    if pages <= 100:
        return 2
    if pages <= 300:
        return 3
    return 4


def stage_ranges(pages: int, requested: str) -> list[tuple[int, int]]:
    count = auto_stages(pages) if requested == "auto" else int(requested)
    count = min(count, pages)
    size = math.ceil(pages / count)
    return [(start, min(start + size - 1, pages)) for start in range(1, pages + 1, size)]


def notification_options() -> dict:
    """Only the owner's server-side credentials can define email delivery."""
    provider = os.getenv("EMAIL_PROVIDER", "auto").lower().strip()
    smtp = bool(os.getenv("SMTP_USER", "").strip() and os.getenv("SMTP_APP_PASSWORD", "").strip())
    resend = bool(os.getenv("RESEND_API_KEY", "").strip() and os.getenv("NOTIFY_FROM_EMAIL", "").strip())
    enabled = smtp if provider == "smtp" else resend if provider == "resend" else smtp or resend
    return {
        "email": bool(os.getenv("NOTIFY_TO_EMAIL", "").strip() and enabled),
        "email_target_configured": bool(os.getenv("NOTIFY_TO_EMAIL", "").strip()),
        "email_provider": "smtp" if provider == "smtp" else "resend" if provider == "resend" or (provider == "auto" and resend) else "smtp" if smtp else "none",
        "desktop": os.name == "nt" and os.getenv("DESKTOP_NOTIFY", "1") != "0",
        "telegram": bool(os.getenv("TELEGRAM_BOT_TOKEN")),
    }


def safe_email_error(exc: Exception) -> str:
    """Explain failure without echoing credentials or provider responses."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return "Autentikasi Gmail ditolak. Aktifkan verifikasi 2 langkah dan pakai App Password 16 karakter (bukan password login)."
    if isinstance(exc, (socket.timeout, TimeoutError, ConnectionRefusedError, smtplib.SMTPConnectError)):
        return "Server email tidak dapat dihubungi. Periksa internet/firewall atau blokir port SMTP 465/587 pada hosting."
    if isinstance(exc, (socket.gaierror, ssl.SSLError)):
        return "DNS/TLS email bermasalah. Periksa koneksi internet, waktu sistem, dan alamat SMTP_HOST."
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "Penerima ditolak oleh penyedia email. Periksa NOTIFY_TO_EMAIL."
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"SMTP menolak pengiriman (kode {exc.smtp_code}). Periksa konfigurasi pengirim dan batas Gmail."
    if isinstance(exc, requests.exceptions.RequestException):
        return "Penyedia email HTTPS tidak dapat dihubungi. Periksa internet dan pengaturan Resend."
    if isinstance(exc, KeyError):
        return "Konfigurasi email belum lengkap. Jalankan ATUR_EMAIL_WINDOWS.bat dan restart server."
    return "Pengiriman email gagal. Jalankan Uji Gmail dan periksa pengaturan .env."


def can_retry_email_error(message: str) -> bool:
    """Do not repeatedly retry permanent Gmail credential/recipient errors."""
    return not any(marker in message.lower() for marker in (
        'autentikasi gmail ditolak', 'penerima ditolak',
        'konfigurasi email belum lengkap', 'alamat email tujuan tidak sesuai'))


def send_desktop_notification(title: str, content: str) -> tuple[bool, str]:
    if os.name != "nt" or os.getenv("DESKTOP_NOTIFY", "1") == "0":
        return False, "Notifikasi Windows hanya tersedia jika KitabMD berjalan di laptop Windows."
    try:
        from winotify import Notification
        Notification(app_id="KitabMD", title=title, msg=content[:350], duration="long").show()
        return True, ""
    except Exception:
        return False, "Notifikasi Windows belum siap. Periksa pengaturan notifikasi di Windows."


def _send_email(recipient: str, subject: str, content: str):
    """Send to fixed owner using verified Gmail SMTP or Resend (server-side only)."""
    settings = notification_options()
    if not settings['email']:
        raise KeyError('SMTP_USER/SMTP_APP_PASSWORD/NOTIFY_TO_EMAIL')
    provider = settings['email_provider']
    if provider == 'resend':
        resp = requests.post('https://api.resend.com/emails', timeout=20,
            headers={'Authorization':'Bearer ' + os.environ['RESEND_API_KEY'], 'Content-Type':'application/json'},
            json={'from':os.environ['NOTIFY_FROM_EMAIL'], 'to':[recipient], 'subject':subject, 'text':content})
        if not resp.ok:
            raise RuntimeError('Resend rejected message (HTTP ' + str(resp.status_code) + ')')
        return
    if provider != 'smtp':
        raise KeyError('EMAIL_PROVIDER')
    username = os.environ['SMTP_USER'].strip()
    password = ''.join(os.environ['SMTP_APP_PASSWORD'].split())  # Gmail shows 16 chars in groups.
    host = os.getenv('SMTP_HOST', 'smtp.gmail.com').strip()
    port = int(os.getenv('SMTP_PORT', '587'))
    if not (0 < port < 65536) or not host:
        raise ValueError('SMTP host/port invalid')
    msg = EmailMessage()
    msg['Subject'] = subject
    msg['From'] = os.getenv('NOTIFY_FROM_EMAIL', username).strip() or username
    msg['To'] = recipient
    msg.set_content(content)
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=25, context=context) as server:
            server.login(username, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=25) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(username, password)
            server.send_message(msg)


def completion_message(batch: dict, status: str, total: int, succeeded: int, failed: int) -> tuple[str,str]:
    title = "KitabMD: semua konversi selesai" if status == 'completed' else f"KitabMD: {status}"
    content = (f"{title}\n\nAntrean: {batch['id'][:8]}\n"
               f"PDF aktif: {total}\nHalaman berhasil: {succeeded}\nHalaman gagal: {failed}\n"
               "\nBuka KitabMD untuk mengunduh hasil Markdown. Email ini tidak memuat file PDF atau isi kitab.")
    return title, content


def send_remote_notification(batch: dict, status: str, total: int, succeeded: int, failed: int) -> tuple[str,str]:
    """Report completion; never accept a destination from the public interface."""
    title, content = completion_message(batch, status, total, succeeded, failed)
    failures, delivered = [], []
    owner = os.getenv('NOTIFY_TO_EMAIL', '').strip()
    if owner and batch.get('notify_email') and batch['notify_email'] != owner:
        return 'failed', 'Alamat email tujuan tidak sesuai pengaturan pemilik.'
    target = owner if batch.get('notify_email') else ''
    if target:
        try:
            _send_email(target, title, content)
            delivered.append('email')
        except Exception as exc:
            failures.append('email: ' + safe_email_error(exc))
    if batch.get('notify_telegram'):
        try:
            resp = requests.post('https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/sendMessage',
                timeout=20, json={'chat_id':batch['notify_telegram'], 'text':content})
            if not resp.ok or not resp.json().get('ok'):
                raise RuntimeError('Telegram error')
            delivered.append('telegram')
        except (requests.RequestException, RuntimeError, KeyError, ValueError):
            failures.append('telegram: tidak dapat mengirim notifikasi')
    if os.name == 'nt' and os.getenv('DESKTOP_NOTIFY', '1') != '0':
        ok, info = send_desktop_notification(title, content)
        if ok: delivered.append('desktop')
        else: failures.append('desktop: ' + info)
    if not target and not batch.get('notify_telegram') and os.name != 'nt':
        return 'not_configured', 'Atur NOTIFY_TO_EMAIL dan Gmail SMTP atau Resend pada .env.'
    if not failures: return 'sent', ''
    return ('partial' if delivered else 'failed'), '; '.join(failures)


class BatchManager:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "batches").mkdir(exist_ok=True)
        self.db_path = self.root / "jobs.sqlite3"
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self._initialize_db()
        from local_folder import LocalFolderBridge
        self.local_folder = LocalFolderBridge(self)

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.db_path, timeout=40)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=30000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize_db(self):
        with self.db() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("""
              CREATE TABLE IF NOT EXISTS batches (
                id TEXT PRIMARY KEY, token_hash TEXT NOT NULL, status TEXT NOT NULL,
                mode TEXT NOT NULL, genre TEXT NOT NULL, stages TEXT NOT NULL,
                keep_notes INTEGER NOT NULL, remove_tatweel INTEGER NOT NULL,
                total_files INTEGER NOT NULL, total_pages INTEGER NOT NULL,
                wave_size INTEGER NOT NULL, current_wave INTEGER NOT NULL DEFAULT 0,
                current_document TEXT, current_stage INTEGER NOT NULL DEFAULT 0,
                notify_email TEXT, notify_telegram TEXT, notification_status TEXT DEFAULT 'not_requested',
                notification_error TEXT DEFAULT '', error TEXT DEFAULT '',
                created_at TEXT NOT NULL, finished_at TEXT
              );
              CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
                ordinal INTEGER NOT NULL, filename TEXT NOT NULL, path TEXT NOT NULL,
                total_pages INTEGER NOT NULL, total_stages INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued', current_stage INTEGER NOT NULL DEFAULT 0
              );
              CREATE INDEX IF NOT EXISTS ix_documents_batch ON documents(batch_id, ordinal);
              CREATE TABLE IF NOT EXISTS results (
                document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                page INTEGER NOT NULL, markdown TEXT NOT NULL, engine TEXT NOT NULL,
                warnings TEXT NOT NULL, arabic_ratio REAL NOT NULL, success INTEGER NOT NULL,
                PRIMARY KEY(document_id, page)
              );
              CREATE INDEX IF NOT EXISTS ix_results_document ON results(document_id, page);
              CREATE TABLE IF NOT EXISTS folder_imports (
                fingerprint TEXT PRIMARY KEY, source_name TEXT NOT NULL, imported_at TEXT NOT NULL,
                batch_id TEXT NOT NULL
              );
              CREATE TABLE IF NOT EXISTS folder_batches (
                batch_id TEXT PRIMARY KEY REFERENCES batches(id) ON DELETE CASCADE,
                token TEXT NOT NULL, created_at TEXT NOT NULL
              );
            """)
            # Migrate existing v3 databases without discarding checkpoints.
            columns = {r[1] for r in conn.execute("PRAGMA table_info(documents)")}
            if 'mode_override' not in columns:
                conn.execute("ALTER TABLE documents ADD COLUMN mode_override TEXT")
            batch_columns = {r[1] for r in conn.execute("PRAGMA table_info(batches)")}
            if 'email_attempts' not in batch_columns:
                conn.execute("ALTER TABLE batches ADD COLUMN email_attempts INTEGER NOT NULL DEFAULT 0")
            if 'next_email_retry_at' not in batch_columns:
                conn.execute("ALTER TABLE batches ADD COLUMN next_email_retry_at TEXT")

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self._stop.clear()
        # Existing completed pages survive a restart when DATA_DIR is persistent.
        with self.db() as conn:
            conn.execute("UPDATE batches SET status='queued' WHERE status='processing'")
            conn.execute("UPDATE documents SET status='queued' WHERE status='processing'")
        self.thread = threading.Thread(target=self._loop, daemon=True, name="kitabmd-batch-worker")
        self.thread.start()

    def stop(self):
        self._stop.set()
        if self.thread:
            self.thread.join(timeout=2)

    def _validate(self, uploads, *, mode, genre, stages, notify_email, notify_telegram):
        if not 1 <= len(uploads) <= MAX_FILES:
            raise ValueError(f"Pilih 1 sampai {MAX_FILES} PDF per antrean. Setiap {WAVE_SIZE} PDF otomatis menjadi satu gelombang.")
        if mode not in {"auto", "smart", "fast", "precision", "native", "local", "ai"}:
            raise ValueError("Mode tidak dikenal.")
        if genre not in {"auto", "turath", "modern"}:
            raise ValueError("Jenis kitab tidak dikenal.")
        if stages not in {"auto", "2", "3", "4"}:
            raise ValueError("Tahap harus otomatis, 2, 3, atau 4.")
        opts = notification_options()
        if notify_email and (not EMAIL_PATTERN.fullmatch(notify_email) or len(notify_email) > 255):
            raise ValueError("Alamat email notifikasi tidak valid.")
        if notify_email and notify_email != os.getenv("NOTIFY_TO_EMAIL", ""):
            raise ValueError("Email notifikasi hanya boleh ke alamat pemilik yang dikunci di server.")
        if notify_email and not opts["email"]:
            raise ValueError("Email belum diaktifkan di server. Atur SMTP Gmail atau Resend di .env.")
        if notify_telegram and not TELEGRAM_PATTERN.fullmatch(notify_telegram):
            raise ValueError("Telegram Chat ID harus berupa angka.")
        if notify_telegram and not opts["telegram"]:
            raise ValueError("Bot Telegram belum diaktifkan di server.")
        if mode == "ai" and not os.getenv("MISTRAL_API_KEY"):
            raise ValueError("Untuk antrean OCR AI, pemilik server harus mengatur MISTRAL_API_KEY di Environment. Kunci tidak disimpan dari browser.")

    def submit(self, uploads, *, mode="auto", genre="auto", stages="auto", keep_notes=True,
               remove_tatweel=False, notify_email="", notify_telegram="", max_file_upload=40*1024*1024) -> dict:
        # Preconfigure owner email automatically, no human prompts per job.
        notify_email = notify_email or (os.getenv("NOTIFY_TO_EMAIL", "") if notification_options()["email"] else "")
        self._validate(uploads, mode=mode, genre=genre, stages=stages,
                       notify_email=notify_email, notify_telegram=notify_telegram)
        with self.db() as conn:
            active = conn.execute("SELECT COUNT(*) FROM batches WHERE status IN ('queued','processing','cancel_requested')").fetchone()[0]
            if active >= MAX_ACTIVE_BATCHES:
                raise ValueError("Antrean server penuh. Silakan selesaikan antrean aktif terlebih dahulu.")
        batch_id = uuid.uuid4().hex
        token = secrets.token_urlsafe(32)
        folder = self.root / "batches" / batch_id
        folder.mkdir(mode=0o700)
        documents = []
        total_bytes = 0
        try:
            for i, upload in enumerate(uploads):
                filename = clean_filename(upload.filename or f"kitab_{i+1}.pdf")
                if not filename.lower().endswith(".pdf"):
                    raise ValueError(f"{filename}: bukan file PDF.")
                dest = folder / f"{i+1:02d}.pdf"
                file_bytes = 0
                with dest.open("wb") as out:
                    while True:
                        data = upload.file.read(1024*1024)
                        if not data:
                            break
                        file_bytes += len(data)
                        total_bytes += len(data)
                        if file_bytes > max_file_upload:
                            raise ValueError(f"{filename}: file melebihi batas per PDF ({max_file_upload // 1048576} MB).")
                        if total_bytes > MAX_TOTAL_UPLOAD:
                            raise ValueError(f"Total unggahan melebihi {MAX_TOTAL_UPLOAD // 1048576} MB.")
                        out.write(data)
                with dest.open("rb") as f:
                    if f.read(5) != b"%PDF-":
                        raise ValueError(f"{filename}: file bukan PDF valid.")
                try:
                    with fitz.open(dest) as pdf:
                        if pdf.needs_pass:
                            raise ValueError(f"{filename}: PDF terkunci sandi.")
                        page_count = len(pdf)
                except ValueError:
                    raise
                except Exception as e:
                    raise ValueError(f"{filename}: PDF tidak bisa dibuka.") from e
                if not page_count or page_count > MAX_FILE_PAGES:
                    raise ValueError(f"{filename}: terdeteksi {page_count} halaman; maksimum {MAX_FILE_PAGES} per PDF.")
                doc_id = uuid.uuid4().hex
                documents.append((doc_id, batch_id, i + 1, filename, str(dest), page_count,
                                  len(stage_ranges(page_count, stages)), "queued", 0))
            with self.db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                active = conn.execute("SELECT COUNT(*) FROM batches WHERE status IN ('queued','processing','cancel_requested')").fetchone()[0]
                if active >= MAX_ACTIVE_BATCHES:
                    raise ValueError("Antrean penuh ketika unggahan selesai. Coba beberapa saat lagi.")
                conn.execute("""INSERT INTO batches(id,token_hash,status,mode,genre,stages,keep_notes,
                               remove_tatweel,total_files,total_pages,wave_size,notify_email,notify_telegram,created_at)
                               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                             (batch_id, hashlib.sha256(token.encode()).hexdigest(), "queued",mode,genre,stages,
                              int(keep_notes), int(remove_tatweel),len(documents),sum(x[5] for x in documents),
                              WAVE_SIZE, notify_email or None, notify_telegram or None,utcnow()))
                conn.executemany("""INSERT INTO documents(id,batch_id,ordinal,filename,path,total_pages,
                                  total_stages,status,current_stage) VALUES (?,?,?,?,?,?,?,?,?)""", documents)
            return {"id": batch_id, "token": token, "status": "queued", "files": len(documents),
                    "total_pages": sum(x[5] for x in documents),
                    "waves": math.ceil(len(documents)/WAVE_SIZE),
                    "message": "Seluruh tahap dan gelombang akan diproses otomatis tanpa klik berikutnya."}
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def _authorized(self, batch_id: str, token: str) -> dict:
        if not re.fullmatch(r"[a-f0-9]{32}", batch_id):
            raise PermissionError("Antrean tidak ditemukan atau akses ditolak.")
        with self.db() as conn:
            row = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if not row or not token or not secrets.compare_digest(row["token_hash"], hashlib.sha256(token.encode()).hexdigest()):
            raise PermissionError("Antrean tidak ditemukan atau akses ditolak.")
        return dict(row)

    def status(self, batch_id: str, token: str) -> dict:
        batch = self._authorized(batch_id, token)
        with self.db() as conn:
            rows = conn.execute("""SELECT d.id, d.filename,d.ordinal,d.total_pages,d.total_stages,
                d.status,d.current_stage, COUNT(r.page) AS processed_pages,
                COALESCE(SUM(r.success),0) AS successful_pages,
                COALESCE(SUM(CASE WHEN r.success=0 THEN 1 ELSE 0 END),0) AS failed_pages
                FROM documents d LEFT JOIN results r ON r.document_id=d.id
                WHERE d.batch_id=? AND d.status!='removed'
                GROUP BY d.id ORDER BY d.ordinal""", (batch_id,)).fetchall()
        docs = [dict(x) for x in rows]
        return {
            "id": batch_id, "status":batch["status"], "created_at":batch["created_at"],
            "finished_at":batch["finished_at"], "mode":batch["mode"], "stages":batch["stages"],
            "files":len(docs), "total_pages":sum(d["total_pages"] for d in docs),
            "processed_pages":sum(d["processed_pages"] for d in docs),
            "successful_pages":sum(d["successful_pages"] for d in docs),
            "failed_pages":sum(d["failed_pages"] for d in docs),
            "total_waves":math.ceil(batch["total_files"]/batch["wave_size"]),
            "current_wave":batch["current_wave"], "current_document":batch["current_document"],
            "current_stage":batch["current_stage"], "notification_status":batch["notification_status"],
            "notification_error":batch["notification_error"], "email_attempts":batch.get("email_attempts",0),
            "error":batch["error"],
            "documents":docs,
            "ocr_workers":worker_count(),
        }

    def request_cancel(self, batch_id: str, token: str) -> dict:
        batch = self._authorized(batch_id, token)
        with self.db() as conn:
            if batch["status"] == "queued":
                conn.execute("UPDATE batches SET status='cancelled', finished_at=? WHERE id=?", (utcnow(),batch_id))
            elif batch["status"] == "processing":
                conn.execute("UPDATE batches SET status='cancel_requested' WHERE id=?", (batch_id,))
        return self.status(batch_id,token)

    def _cancel_requested(self, batch_id: str) -> bool:
        with self.db() as conn:
            row=conn.execute("SELECT status FROM batches WHERE id=?",(batch_id,)).fetchone()
            return row is None or row["status"] in ("cancel_requested","cancelled")

    def _doc_removed(self, doc_id: str) -> bool:
        with self.db() as conn:
            row = conn.execute("SELECT status FROM documents WHERE id=?",(doc_id,)).fetchone()
            return not row or row['status'] == 'removed'

    def _update(self, query: str, args: tuple):
        with self.db() as conn:
            conn.execute(query,args)

    def _store_pages(self, doc_id: str, results: list[dict], success=1):
        with self.db() as conn:
            row = conn.execute("SELECT status FROM documents WHERE id=?",(doc_id,)).fetchone()
            if not row or row['status'] == 'removed':
                return
            conn.executemany("""INSERT OR IGNORE INTO results
                (document_id,page,markdown,engine,warnings,arabic_ratio,success)
                VALUES (?,?,?,?,?,?,?)""", [(doc_id,p["number"],p.get("markdown", ""),p.get("engine", ""),
                  json.dumps(p.get("warnings",[]),ensure_ascii=False),p.get("arabic_ratio",0),int(success)) for p in results])

    def _existing_pages(self, doc_id: str, start: int, end: int) -> set[int]:
        with self.db() as conn:
            return {r[0] for r in conn.execute("SELECT page FROM results WHERE document_id=? AND page BETWEEN ? AND ?",(doc_id,start,end))}

    def _convert_chunk(self, batch: dict, doc: dict, pdf_bytes: bytes, first: int, last: int):
        mode = doc.get('mode_override') or batch['mode']
        if mode in ("auto", "smart", "fast", "precision"):
            profile = "smart" if mode == "auto" else mode
            def checkpoint(page, success):
                # Each finished page is durable even if next OCR crashes/restarts.
                self._store_pages(doc["id"], [page], success=int(success))
            process_pages(pdf_bytes, list(range(first,last+1)), profile=profile,
                          genre=batch["genre"],keep_notes=bool(batch["keep_notes"]),
                          remove_tatweel=bool(batch["remove_tatweel"]),
                          workers=worker_count(), on_result=checkpoint,
                          cancel_check=lambda: self._stop.is_set() or self._cancel_requested(batch["id"]) or self._doc_removed(doc['id']))
            return
        retries = 3 if mode == "ai" else 1
        result = None
        error = ""
        for attempt in range(retries):
            try:
                result = convert(pdf_bytes, start=first,end=last,mode=mode,genre=batch["genre"],
                    keep_notes=bool(batch["keep_notes"]),remove_tatweel=bool(batch["remove_tatweel"]),
                    api_key=os.getenv("MISTRAL_API_KEY", "") if mode=="ai" else "")
                break
            except (RuntimeError, ValueError) as exc:
                error = str(exc)[:350]
                # Transient connectivity / quota errors can recover. 3, 9 seconds.
                if attempt + 1 < retries and not self._stop.is_set() and not self._cancel_requested(batch["id"]):
                    self._stop.wait(3**(attempt+1))
            except Exception:
                error = "Kesalahan tidak dikenal saat konversi."
                break
        if result is not None:
            actual={int(p["number"]):p for p in result["pages"]}
            if set(actual) != set(range(first,last+1)):
                error="Hasil OCR tidak mencakup semua nomor halaman yang diminta."
            else:
                self._store_pages(doc["id"],result["pages"])
                return
        failed = [{"number":p,"markdown":"", "engine":"Gagal",
                   "warnings":[error or "Tidak dapat diproses."],"arabic_ratio":0} for p in range(first,last+1)]
        self._store_pages(doc["id"],failed,success=0)

    def _loop(self):
        last_cleanup=0
        last_folder_check=0
        while not self._stop.is_set():
            candidate = None
            try:
                if time.time() - last_cleanup > 300:
                    self.cleanup_expired()
                    last_cleanup=time.time()
                # Retry transient Gmail delivery failures without re-running OCR.
                self._retry_due_email()
                if self.local_folder.automatic() and time.time() - last_folder_check > 20:
                    last_folder_check = time.time()
                    try:
                        self.local_folder.import_once()
                        self.local_folder.last_error = ''
                    except (ValueError, OSError) as error:
                        # Capacity limits are normal; scan again after the next job.
                        self.local_folder.last_error = str(error)[:250]
                with self.db() as conn:
                    candidate=conn.execute("SELECT id FROM batches WHERE status='queued' ORDER BY created_at,id LIMIT 1").fetchone()
                if candidate:
                    self._run_batch(candidate[0])
                else:
                    self._stop.wait(POLL_SECONDS)
            except Exception:
                # Do not allow one corrupt job to kill the whole worker.
                if candidate:
                    self._update("UPDATE batches SET status='failed',error=?,finished_at=? WHERE id=?",
                                 ("Terjadi kesalahan server saat menjalankan antrean.",utcnow(),candidate[0]))
                self._stop.wait(1)

    def _run_batch(self, batch_id: str):
        with self.db() as conn:
            batch=conn.execute("SELECT * FROM batches WHERE id=?",(batch_id,)).fetchone()
            docs=[dict(d) for d in conn.execute("SELECT * FROM documents WHERE batch_id=? ORDER BY ordinal",(batch_id,))]
        if not batch: return
        batch=dict(batch)
        self._update("UPDATE batches SET status='processing' WHERE id=?",(batch_id,))
        for doc in docs:
            if self._doc_removed(doc['id']):
                continue
            # All other finished documents stay intact during per-book retry.
            if doc['status'] == 'completed':
                continue
            if self._stop.is_set():
                self._update("UPDATE batches SET status='queued' WHERE id=?",(batch_id,))
                return
            if self._cancel_requested(batch_id):
                break
            self._update("UPDATE documents SET status='processing' WHERE id=?",(doc["id"],))
            with open(doc["path"], "rb") as source:
                pdf_bytes = source.read()
            stages=stage_ranges(doc["total_pages"],batch["stages"])
            for stage_number,(start,end) in enumerate(stages,1):
                if self._stop.is_set() or self._cancel_requested(batch_id) or self._doc_removed(doc['id']):
                    break
                self._update("UPDATE batches SET current_wave=?,current_document=?,current_stage=? WHERE id=?",
                    ((doc["ordinal"]-1)//batch["wave_size"]+1,doc["id"],stage_number,batch_id))
                self._update("UPDATE documents SET current_stage=? WHERE id=?",(stage_number,doc["id"]))
                effective_mode = doc.get('mode_override') or batch['mode']
                limit = MAX_PAGES_AI if effective_mode == "ai" else MAX_PAGES_NATIVE if effective_mode == "native" else MAX_PAGES_LOCAL
                # Bounded units keep memory stable, allow resume and frequent progress reporting.
                chunk_size=max(1,min(limit, int(os.getenv("BATCH_CHUNK_PAGES", "8"))))
                for first in range(start,end+1,chunk_size):
                    if self._stop.is_set() or self._cancel_requested(batch_id) or self._doc_removed(doc['id']):
                        break
                    last=min(first+chunk_size-1,end)
                    present=self._existing_pages(doc["id"],first,last)
                    # Skip completed pages. Group only contiguous missing pages.
                    missing=[page for page in range(first,last+1) if page not in present]
                    if not missing: continue
                    group_start=missing[0]
                    previous=group_start
                    for num in missing[1:]+[None]:
                        if num is None or num != previous+1:
                            self._convert_chunk(batch,doc,pdf_bytes,group_start,previous)
                            group_start=num
                        previous=num
            del pdf_bytes
            if self._stop.is_set():
                self._update("UPDATE batches SET status='queued' WHERE id=?",(batch_id,))
                return
            if self._cancel_requested(batch_id): break
            if self._doc_removed(doc['id']):
                continue
            with self.db() as conn:
                ok=conn.execute("SELECT COALESCE(SUM(success),0) FROM results WHERE document_id=?",(doc["id"],)).fetchone()[0]
            result_status="completed" if ok==doc["total_pages"] else "partial" if ok else "failed"
            self._update("UPDATE documents SET status=? WHERE id=?",(result_status,doc["id"]))
        with self.db() as conn:
            # Exclude deleted books: their pages are no longer part of the job.
            cancelled = conn.execute("SELECT status FROM batches WHERE id=?",(batch_id,)).fetchone()[0] == 'cancel_requested'
            active_files, active_pages = conn.execute(
                "SELECT COUNT(*),COALESCE(SUM(total_pages),0) FROM documents WHERE batch_id=? AND status!='removed'",(batch_id,)).fetchone()
            _,good,bad = conn.execute("""SELECT COUNT(*),COALESCE(SUM(r.success),0),
                COALESCE(SUM(CASE WHEN r.success=0 THEN 1 ELSE 0 END),0)
                FROM results r JOIN documents d ON r.document_id=d.id
                WHERE d.batch_id=? AND d.status!='removed'""",(batch_id,)).fetchone()
            status = 'cancelled' if cancelled or active_files == 0 else 'completed' if good == active_pages else 'partial' if good else 'failed'
            conn.execute("UPDATE batches SET status=?,finished_at=?,notification_status=? WHERE id=?",
                         (status,utcnow(),'pending' if status!='cancelled' else 'not_requested',batch_id))
        # Deleted source files are never needed again, even if the user stops the queue.
        self._unlink_removed_files(batch_id)
        if status != 'cancelled':
            delivery, err = send_remote_notification(batch,status,active_files,good,bad)
            attempted = bool(batch.get('notify_email'))
            next_try = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat(timespec='seconds') if 'email:' in err and can_retry_email_error(err) else None
            self._update("""UPDATE batches SET notification_status=?,notification_error=?,
                email_attempts=?,next_email_retry_at=? WHERE id=?""",
                (delivery,err,1 if attempted else 0,next_try,batch_id))

    def _retry_due_email(self):
        """At most two automatic retries (2 and 6 minutes); preserve all OCR pages."""
        if not notification_options()['email']:
            return
        now = utcnow()
        with self.db() as conn:
            row = conn.execute("""SELECT * FROM batches
                WHERE status IN ('completed','partial','failed')
                AND notification_error LIKE '%email:%' AND email_attempts BETWEEN 1 AND 2
                AND next_email_retry_at IS NOT NULL AND next_email_retry_at<=?
                ORDER BY next_email_retry_at LIMIT 1""",(now,)).fetchone()
            if not row: return
            batch=dict(row)
            # Reserve attempt *before* network call to avoid tight retry loops.
            attempt=batch['email_attempts']+1
            next_try=(datetime.now(timezone.utc)+timedelta(minutes=2*attempt)).isoformat(timespec='seconds') if attempt<3 else None
            conn.execute("UPDATE batches SET email_attempts=?,next_email_retry_at=? WHERE id=?",(attempt,next_try,batch['id']))
            total=conn.execute("SELECT COUNT(*) FROM documents WHERE batch_id=? AND status!='removed'",(batch['id'],)).fetchone()[0]
            good,bad=conn.execute("""SELECT COALESCE(SUM(r.success),0),COALESCE(SUM(CASE WHEN r.success=0 THEN 1 ELSE 0 END),0)
                FROM results r JOIN documents d ON r.document_id=d.id WHERE d.batch_id=? AND d.status!='removed'""",(batch['id'],)).fetchone()
        title,content=completion_message(batch,batch['status'],total,good,bad)
        try:
            _send_email(os.environ['NOTIFY_TO_EMAIL'].strip(),title,content)
        except Exception as exc:
            text = 'email: '+safe_email_error(exc)
            if can_retry_email_error(text):
                self._update("UPDATE batches SET notification_status='failed',notification_error=? WHERE id=?",
                             (text,batch['id']))
            else:
                self._update("""UPDATE batches SET notification_status='failed',notification_error=?,
                    next_email_retry_at=NULL WHERE id=?""",(text,batch['id']))
        else:
            self._update("""UPDATE batches SET notification_status='sent',notification_error='',
                next_email_retry_at=NULL WHERE id=?""",(batch['id'],))

    def _unlink_removed_files(self, batch_id: str):
        with self.db() as conn:
            paths = [row[0] for row in conn.execute("SELECT path FROM documents WHERE batch_id=? AND status='removed'",(batch_id,))]
        for name in paths:
            try:
                Path(name).unlink(missing_ok=True)
            except OSError:
                pass

    def retry_failed(self, batch_id: str, token: str) -> dict:
        """Resume failed pages without reprocessing successful pages."""
        batch=self._authorized(batch_id,token)
        if batch['status'] not in FINAL or batch['status']=='cancelled':
            raise ValueError("Hanya antrean selesai yang bisa mengulangi halaman gagal.")
        with self.db() as conn:
            files=conn.execute("SELECT path FROM documents WHERE batch_id=? AND status!='removed'",(batch_id,)).fetchall()
            if any(not Path(row[0]).is_file() for row in files):
                raise ValueError("PDF sumber tidak tersedia. Antrean tidak bisa diulang setelah masa retensi.")
            failed=conn.execute("""SELECT COUNT(*) FROM results r
                JOIN documents d ON r.document_id=d.id WHERE d.batch_id=? AND d.status!='removed' AND r.success=0""",(batch_id,)).fetchone()[0]
            processed=conn.execute("""SELECT COUNT(*) FROM results r
                JOIN documents d ON r.document_id=d.id WHERE d.batch_id=? AND d.status!='removed'""",(batch_id,)).fetchone()[0]
            active_pages=conn.execute("SELECT COALESCE(SUM(total_pages),0) FROM documents WHERE batch_id=? AND status!='removed'",(batch_id,)).fetchone()[0]
            missing=max(0,active_pages-processed)
            if not (failed or missing):
                raise ValueError("Tidak ada halaman gagal atau hilang yang perlu diulang.")
            conn.execute("""DELETE FROM results WHERE success=0 AND document_id IN
                (SELECT id FROM documents WHERE batch_id=? AND status!='removed')""",(batch_id,))
            conn.execute("UPDATE documents SET status='queued',current_stage=0 WHERE batch_id=? AND status NOT IN ('completed','removed')",(batch_id,))
            conn.execute("""UPDATE batches SET status='queued',finished_at=NULL,
                notification_status='pending', notification_error='',error='',
                email_attempts=0,next_email_retry_at=NULL,current_document=NULL,current_stage=0 WHERE id=?""",(batch_id,))
        return self.status(batch_id,token)

    def remove_document(self, batch_id: str, token: str, doc_id: str) -> dict:
        """Remove one book from queue/results; cancel active OCR cooperatively."""
        self._authorized(batch_id, token)
        with self.db() as conn:
            doc = conn.execute("SELECT id,path,status FROM documents WHERE id=? AND batch_id=?",(doc_id,batch_id)).fetchone()
            if not doc or doc['status'] == 'removed':
                raise LookupError('Kitab tidak ditemukan dalam antrean.')
            conn.execute("UPDATE documents SET status='removed' WHERE id=?",(doc_id,))
            conn.execute("DELETE FROM results WHERE document_id=?",(doc_id,))
            active = conn.execute("SELECT COUNT(*) FROM documents WHERE batch_id=? AND status!='removed'",(batch_id,)).fetchone()[0]
            batch_status = conn.execute("SELECT status FROM batches WHERE id=?",(batch_id,)).fetchone()[0]
            if active == 0 and batch_status == 'queued':
                conn.execute("UPDATE batches SET status='cancelled',finished_at=? WHERE id=?",(utcnow(),batch_id))
            elif batch_status in FINAL:
                remaining_pages=conn.execute("SELECT COALESCE(SUM(total_pages),0) FROM documents WHERE batch_id=? AND status!='removed'",(batch_id,)).fetchone()[0]
                good=conn.execute("""SELECT COALESCE(SUM(r.success),0) FROM results r
                    JOIN documents d ON d.id=r.document_id WHERE d.batch_id=? AND d.status!='removed'""",(batch_id,)).fetchone()[0]
                updated=('cancelled' if active==0 else 'completed' if good==remaining_pages else 'partial' if good else 'failed')
                conn.execute("UPDATE batches SET status=? WHERE id=?",(updated,batch_id))
        # If processing, keep the file open until the worker exits its current chunk.
        if batch_status in FINAL:
            self._unlink_removed_files(batch_id)
        return self.status(batch_id,token)

    def retry_document(self, batch_id: str, token: str, doc_id: str, *, mode: str='original', all_pages: bool=False) -> dict:
        """Retry this book only, preserving the other books and their checkpoints."""
        batch = self._authorized(batch_id, token)
        if batch['status'] not in FINAL or batch['status']=='cancelled':
            raise ValueError('Tunggu antrean selesai sebelum mengulang satu kitab.')
        effective = batch['mode'] if mode == 'original' else mode
        if effective not in {'auto','smart','fast','precision','native','local','ai'}:
            raise ValueError('Pilihan mesin OCR tidak dikenal.')
        if effective == 'ai' and not os.getenv('MISTRAL_API_KEY'):
            raise ValueError('Mode AI membutuhkan MISTRAL_API_KEY pada server.')
        with self.db() as conn:
            doc = conn.execute("SELECT * FROM documents WHERE id=? AND batch_id=? AND status!='removed'",(doc_id,batch_id)).fetchone()
            if not doc: raise LookupError('Kitab tidak ada dalam antrean.')
            if not Path(doc['path']).is_file():
                raise ValueError('PDF sumber sudah tidak tersedia di server.')
            changed = effective != (doc['mode_override'] or batch['mode'])
            all_pages = all_pages or changed
            good,bad = conn.execute("SELECT COALESCE(SUM(success),0),COALESCE(SUM(CASE WHEN success=0 THEN 1 ELSE 0 END),0) FROM results WHERE document_id=?",(doc_id,)).fetchone()
            if not all_pages and good == doc['total_pages']:
                raise ValueError('Seluruh halaman kitab sudah berhasil. Pilih Proses ulang semua halaman jika perlu.')
            if all_pages:
                conn.execute("DELETE FROM results WHERE document_id=?",(doc_id,))
            else:
                conn.execute("DELETE FROM results WHERE document_id=? AND success=0",(doc_id,))
            conn.execute("UPDATE documents SET status='queued',current_stage=0,mode_override=? WHERE id=?",
                         (effective,doc_id))
            conn.execute("""UPDATE batches SET status='queued',finished_at=NULL,
                notification_status='pending',notification_error='',error='',
                email_attempts=0,next_email_retry_at=NULL,current_document=NULL,current_stage=0 WHERE id=?""",(batch_id,))
        return self.status(batch_id,token)

    def retry_email(self, batch_id: str, token: str) -> dict:
        """Manually resend only the fixed-owner email, never re-run OCR."""
        batch = self._authorized(batch_id,token)
        if batch['status'] not in FINAL or batch['status']=='cancelled':
            raise ValueError('Notifikasi hanya dapat dikirim ulang setelah antrean selesai.')
        if not notification_options()['email']:
            raise ValueError('Email belum terkonfigurasi. Jalankan ATUR_EMAIL_WINDOWS.bat lalu restart KitabMD.')
        with self.db() as conn:
            total = conn.execute("SELECT COUNT(*) FROM documents WHERE batch_id=? AND status!='removed'",(batch_id,)).fetchone()[0]
            good,bad = conn.execute("""SELECT COALESCE(SUM(r.success),0),COALESCE(SUM(CASE WHEN r.success=0 THEN 1 ELSE 0 END),0)
                FROM results r JOIN documents d ON r.document_id=d.id WHERE d.batch_id=? AND d.status!='removed'""",(batch_id,)).fetchone()
        title, body = completion_message(batch,batch['status'],total,good,bad)
        try:
            _send_email(os.environ['NOTIFY_TO_EMAIL'].strip(),title,body)
        except Exception as exc:
            error = safe_email_error(exc)
            self._update("UPDATE batches SET notification_status='failed',notification_error=? WHERE id=?",('email: '+error,batch_id))
            raise ValueError(error) from None
        self._update("""UPDATE batches SET notification_status='sent',notification_error='',
            next_email_retry_at=NULL WHERE id=?""",(batch_id,))
        return {'sent':True,'recipient':'email pemilik','status':'sent'}

    def page(self, batch_id: str, token: str, doc_id: str, page: int) -> dict:
        self._authorized(batch_id,token)
        with self.db() as conn:
            doc=conn.execute("SELECT total_pages FROM documents WHERE id=? AND batch_id=? AND status!='removed'",(doc_id,batch_id)).fetchone()
            if not doc or not (1<=page<=doc["total_pages"]): raise LookupError("Halaman tidak tersedia.")
            result=conn.execute("SELECT * FROM results WHERE document_id=? AND page=?",(doc_id,page)).fetchone()
        if not result:raise LookupError("Halaman belum diproses.")
        return {"number":page,"markdown":result["markdown"],"engine":result["engine"],
                "warnings":json.loads(result["warnings"]),"arabic_ratio":result["arabic_ratio"],
                "success":bool(result["success"])}

    def _doc_text(self, conn, doc: dict) -> tuple[str,list[int]]:
        results={row["page"]:dict(row) for row in conn.execute("SELECT * FROM results WHERE document_id=? ORDER BY page",(doc["id"],))}
        parts=[f"<!-- KitabMD | Sumber: {clean_filename(doc['filename'])} | halaman PDF asli -->"]
        missing=[]
        for page in range(1,doc["total_pages"]+1):
            result=results.get(page)
            if result and result["success"]:
                parts.append(f"<!-- Halaman PDF {page} -->\n\n" + result["markdown"])
            else:
                missing.append(page)
                parts.append(f"<!-- Halaman PDF {page}: belum berhasil dikonversi. Lihat manifest.json. -->")
        return "\n\n---\n\n".join(parts).strip()+"\n",missing

    def download_zip(self, batch_id: str, token: str):
        batch=self._authorized(batch_id,token)
        if batch["status"] not in FINAL:
            raise ValueError("Hasil dapat diunduh setelah proses selesai atau dibatalkan.")
        with self.db() as conn:
            docs=[dict(x) for x in conn.execute("SELECT * FROM documents WHERE batch_id=? AND status!='removed' ORDER BY ordinal",(batch_id,))]
            buffer=tempfile.SpooledTemporaryFile(max_size=4*1024*1024,mode="w+b")
            with zipfile.ZipFile(buffer,"w",compression=zipfile.ZIP_DEFLATED) as archive:
                manifest={"batch":batch_id,"status":batch["status"],"created_at":batch["created_at"],"books":[]}
                for doc in docs:
                    txt, missing=self._doc_text(conn,doc)
                    name=f"{doc['ordinal']:02d}_{safe_basename(doc['filename'])}.md"
                    archive.writestr(name,txt)
                    manifest["books"].append({"source":doc["filename"],"markdown_file":name,
                        "total_pages":doc["total_pages"],"missing_or_failed_pages":missing})
                archive.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,indent=2))
            buffer.seek(0)
        return buffer

    def download_document(self, batch_id: str, token: str, doc_id: str):
        self._authorized(batch_id,token)
        with self.db() as conn:
            doc=conn.execute("SELECT * FROM documents WHERE id=? AND batch_id=? AND status!='removed'",(doc_id,batch_id)).fetchone()
            if not doc:raise LookupError("PDF tidak ditemukan di antrean ini.")
            if doc["status"] not in FINAL:raise ValueError("Dokumen masih diproses.")
            return self._doc_text(conn,dict(doc))[0], safe_basename(doc["filename"])+".md"

    def delete(self, batch_id: str, token: str):
        batch=self._authorized(batch_id,token)
        if batch["status"] not in FINAL: raise ValueError("Hanya antrean selesai yang bisa dihapus.")
        with self.db() as conn:
            conn.execute("DELETE FROM batches WHERE id=?",(batch_id,))
        shutil.rmtree(self.root / "batches" / batch_id,ignore_errors=True)

    def cleanup_expired(self):
        before=(datetime.now(timezone.utc)-timedelta(hours=RETAIN_HOURS)).isoformat(timespec="seconds")
        with self.db() as conn:
            ids=[r[0] for r in conn.execute("SELECT id FROM batches WHERE status IN ('completed','partial','failed','cancelled') AND finished_at<?",(before,))]
            for batch_id in ids:
                conn.execute("DELETE FROM batches WHERE id=?",(batch_id,))
        for batch_id in ids:
            shutil.rmtree(self.root / "batches" / batch_id,ignore_errors=True)
