"""KitabMD local launcher: server log and startup health check (no external service)."""
from __future__ import annotations
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parent
LOG_DIR=ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
LOG_FILE=LOG_DIR / "server.log"


def open_when_ready(process, timeout=35):
    url="http://127.0.0.1:8000/api/health"
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline and process.poll() is None:
        try:
            with urllib.request.urlopen(url,timeout=1.5) as response:
                if response.status==200:
                    webbrowser.open("http://127.0.0.1:8000/")
                    print("[READY] KitabMD aktif pada http://127.0.0.1:8000/",flush=True)
                    return
        except Exception:
            pass
        time.sleep(.6)
    if process.poll() is None:
        print("[WARN] Health check belum berhasil. Lihat logs/server.log",flush=True)


def run():
    cmd=[sys.executable,"-m","uvicorn","main:app","--host","127.0.0.1","--port","8000","--workers","1"]
    print("[START] KitabMD menjalankan API lokal; log:",LOG_FILE,flush=True)
    with LOG_FILE.open("a",encoding="utf-8") as log:
        log.write("\n---- START "+datetime.now().isoformat(timespec="seconds")+" ----\n")
        log.flush()
        proc=subprocess.Popen(cmd,cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                              text=True,encoding="utf-8",errors="replace",bufsize=1)
        threading.Thread(target=open_when_ready,args=(proc,),daemon=True).start()
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                print(line,end="",flush=True)
                log.write(line)
                log.flush()
            rc=proc.wait()
        except KeyboardInterrupt:
            print("\n[STOP] Menutup KitabMD; checkpoint tersimpan.",flush=True)
            proc.terminate()
            try:
                rc=proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc=proc.wait()
        if rc:
            print("[ERROR] Server berhenti dengan kode",rc,". Periksa",LOG_FILE,flush=True)
        return rc

if __name__=="__main__":
    raise SystemExit(run())
