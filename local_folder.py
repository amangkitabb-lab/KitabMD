"""Permission-based local PDF folder bridge for a *local* KitabMD process.

No arbitrary path is accepted through HTTP. The owner chooses a folder once by
running ATUR_FOLDER_WINDOWS.bat and can opt into auto-import while KitabMD runs.
A remote/cloud installation cannot read files from someone's Windows laptop.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

import fitz
from starlette.datastructures import UploadFile

if TYPE_CHECKING:
    from jobs import BatchManager


class LocalFolderBridge:
    def __init__(self, manager: 'BatchManager'):
        self.manager = manager
        self.lock = threading.Lock()
        self.last_error = ''

    def directory(self) -> Path | None:
        if os.getenv('LOCAL_FOLDER_ENABLED', '0') != '1':
            return None
        raw = os.getenv('LOCAL_PDF_FOLDER', '').strip()
        if not raw:
            return None
        root = Path(raw).expanduser()
        if not root.is_absolute() or not root.is_dir():
            return None
        # The owner is responsible for choosing the allowed directory.
        return root.resolve()

    def automatic(self) -> bool:
        return bool(self.directory()) and os.getenv('LOCAL_FOLDER_AUTO_IMPORT', '0') == '1'

    @staticmethod
    def fingerprint(path: Path, stat) -> str:
        data = f'{path}:{stat.st_size}:{stat.st_mtime_ns}'
        return hashlib.sha256(data.encode('utf-8')).hexdigest()

    def _scan(self) -> list[tuple[Path, str]]:
        """Return eligible, stable PDF paths in the allowlisted directory only."""
        root = self.directory()
        if root is None:
            return []
        min_age = max(0, int(os.getenv('LOCAL_FOLDER_MIN_AGE_SECONDS','10')))
        from jobs import MAX_FILES, MAX_FILE_PAGES, MAX_TOTAL_UPLOAD
        max_single = max(1, int(os.getenv('MAX_UPLOAD_MB','40'))) * 1048576
        now = time.time()
        # Do not follow symlinked folders or files outside the approved root.
        try:
            paths = sorted(root.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            return []
        with self.manager.db() as conn:
            seen = {row[0] for row in conn.execute('SELECT fingerprint FROM folder_imports')}
        found: list[tuple[Path,str]] = []
        total = 0
        for p in paths[:5000]:
            try:
                if p.is_symlink() or not p.is_file() or p.suffix.lower() != '.pdf':
                    continue
                st = p.stat()
                if not st.st_size or st.st_size > max_single or now-st.st_mtime < min_age:
                    continue
                finger = self.fingerprint(p.resolve(),st)
                if finger in seen:
                    continue
                # Do not let one invalid or huge PDF stall all other books.
                with fitz.open(p) as doc:
                    if doc.needs_pass or not 1 <= len(doc) <= MAX_FILE_PAGES:
                        continue
                if total + st.st_size > MAX_TOTAL_UPLOAD:
                    continue
                found.append((p,finger))
                total += st.st_size
                if len(found) >= MAX_FILES:
                    break
            except (OSError, RuntimeError, ValueError):
                continue
        return found

    def status(self) -> dict:
        root = self.directory()
        if root is None:
            return {'enabled':False, 'auto_import':False,
                    'message':'Folder lokal belum diizinkan. Jalankan ATUR_FOLDER_WINDOWS.bat lalu restart KitabMD.'}
        eligible = self._scan()
        return {'enabled':True, 'auto_import':self.automatic(),
                'folder':root.name, 'available':len(eligible),
                'sample':[p.name for p,_ in eligible[:12]],
                'note':'Berkas tidak dipindahkan dari folder asal. KitabMD membaca hanya PDF pada folder yang diizinkan; file yang sudah diimpor tidak diproses dua kali kecuali berubah.'}

    def import_once(self) -> dict:
        from jobs import MAX_FILES
        root = self.directory()
        if root is None:
            raise ValueError('Folder belum diizinkan melalui pengaturan Windows.')
        with self.lock:
            found = self._scan()
            if not found:
                return {'files':0, 'message':'Tidak ada PDF baru yang siap diimpor.'}
            opened = []
            try:
                for p, _ in found[:MAX_FILES]:
                    handle = p.open('rb')
                    opened.append(handle)
                uploads = [UploadFile(file=handle,filename=p.name)
                           for (p,_),handle in zip(found,opened)]
                result = self.manager.submit(uploads, mode='auto', genre='auto', stages='auto')
                with self.manager.db() as conn:
                    imported_at = __import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat()
                    conn.executemany('INSERT OR IGNORE INTO folder_imports(fingerprint,source_name,imported_at,batch_id) VALUES(?,?,?,?)',
                        [(finger,p.name,imported_at,result['id']) for p,finger in found])
                    # Only locally approved folder jobs are visible from the local bridge API.
                    conn.execute('INSERT INTO folder_batches(batch_id,token,created_at) VALUES(?,?,?)',
                                 (result['id'],result['token'],imported_at))
                return result
            finally:
                for handle in opened:
                    handle.close()

    def jobs(self) -> dict:
        if not self.directory():
            raise ValueError('Folder lokal belum diaktifkan.')
        with self.manager.db() as conn:
            rows = conn.execute('SELECT batch_id,token FROM folder_batches ORDER BY created_at DESC LIMIT 12').fetchall()
        return {'jobs':[{'id':r[0], 'token':r[1]} for r in rows]}
