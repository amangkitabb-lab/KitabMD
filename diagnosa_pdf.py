"""Read-only PDF scanner. It NEVER changes or repairs the user's PDFs."""
from __future__ import annotations
import argparse
from datetime import datetime
from pathlib import Path
import fitz


def validate(pdf:Path)->tuple[bool,str]:
    try:
        if pdf.stat().st_size < 100:
            return False,"Berkas terlalu kecil"
        with pdf.open("rb") as stream:
            if stream.read(5)!=b"%PDF-":
                return False,"Header bukan PDF"
        with fitz.open(str(pdf)) as doc:
            if doc.needs_pass:
                return False,"PDF dilindungi password"
            if doc.page_count < 1:
                return False,"Tidak ada halaman"
            for i in {0,doc.page_count//2,doc.page_count-1}:
                page=doc.load_page(i)
                page.get_text("text")
                page.get_pixmap(matrix=fitz.Matrix(.5,.5),alpha=False)
            return True,f"{doc.page_count} halaman dapat dibuka; uji halaman awal/tengah/akhir"
    except Exception as e:
        return False,(str(e) or type(e).__name__)[:300]


def main(argv=None):
    parser=argparse.ArgumentParser(description="Periksa PDF kitab tanpa mengubah file")
    parser.add_argument("folder",nargs="?",help="Folder PDF; bila kosong, dialog pilih folder")
    args=parser.parse_args(argv)
    folder=Path(args.folder) if args.folder else None
    if folder is None:
        try:
            import tkinter as tk
            from tkinter import filedialog
            root=tk.Tk(); root.withdraw(); folder_arg=filedialog.askdirectory(title="Pilih folder PDF kitab untuk diagnosis"); root.destroy()
            if folder_arg:folder=Path(folder_arg)
        except Exception as e:
            print("Dialog tidak dapat dibuka:",e)
    if not folder or not folder.is_dir():
        print("[BATAL] Folder tidak dipilih/ada")
        return 2
    files=sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower()=='.pdf')
    out=Path(__file__).resolve().parent/"logs"
    out.mkdir(exist_ok=True)
    report=out/("diagnosis_pdf_"+datetime.now().strftime("%Y%m%d_%H%M%S")+".txt")
    lines=[f"KitabMD diagnosis: {folder}",f"Jumlah PDF: {len(files)}"]
    for p in files:
        ok,desc=validate(p)
        msg=f"{'OK' if ok else 'GAGAL'} | {p.name} | {desc}"
        print(msg)
        lines.append(msg)
    report.write_text("\n".join(lines)+"\n",encoding="utf-8")
    print("\nLaporan:",report)
    return 0 if files else 2

if __name__=="__main__":
    raise SystemExit(main())
