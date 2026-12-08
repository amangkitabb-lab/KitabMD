# KitabMD Turbo v3.1 — Personal Arabic PDF → Markdown

**Versi untuk pemilik tunggal.** Mengonversi kitab berbahasa Arab (matan, syarah, dan hasyiyah) dari PDF digital atau scan ke Markdown. Backend: FastAPI + PyMuPDF + Tesseract Arab + SQLite + OCR paralel.

> **Kode GitHub boleh publik, tetapi file PDF, hasil Markdown, `.env`, data antrean, password, dan kunci API tetap pribadi.** Jangan pernah mengunggah folder `data/` atau `.env` ke GitHub. Website cloud tetap harus diberi `APP_PASSWORD`.

## Apa yang baru di v3.1

1. **Gmail lebih jelas dan dapat dipulihkan.** SMTP Gmail dengan STARTTLS port 587 atau SSL port 465. `ATUR_EMAIL_WINDOWS.bat` menanyakan email pengirim, penerima, dan App Password sekali saja. Tombol **Uji Gmail & laptop** memberi diagnosis jika autentikasi/koneksi gagal. Email antrean selesai dikirim ke alamat pemilik yang disimpan di `.env`—bukan ditentukan siapa pun melalui browser. Jika email pertama gagal akibat kendala sementara, worker mencoba ulang **maksimal dua kali** (sekitar menit ke-2 dan ke-6, selama aplikasi tetap hidup). Penolakan App Password atau alamat penerima dianggap kesalahan tetap dan tidak dicoba berulang sebelum diperbaiki; gunakan tombol uji dan kirim ulang setelah konfigurasi benar. Bisa juga **Kirim ulang email** secara manual tanpa mengulang OCR.
2. **Hapus per kitab** dari antrean aktif maupun selesai. Buku lain beserta Markdown dan checkpoint-nya tidak disentuh. Penghapusan kitab yang sedang diproses bersifat kooperatif: halaman OCR yang sedang berjalan bisa menyelesaikan tugas saat itu, lalu kitab dilewati. **Hapus kitab tidak menghapus PDF asli dari folder laptop.**
3. **Ulangi per kitab**, tanpa upload ulang dan tanpa mengulang kitab lain. Pilih mode OCR sebelumnya, Smart Turbo, Kilat, Precision Hasyiyah, OCR Arab, atau teks digital. Jika mengubah mode, halaman kitab yang dipilih diproses ulang penuh. Buku lain tetap disimpan.
4. **Folder PDF laptop** melalui dua cara: tombol **Pilih folder PDF di laptop** (izin browser sekali per pemilihan) atau `ATUR_FOLDER_WINDOWS.bat` untuk memilih **satu folder lokal yang diizinkan**. Dengan izin ini, tombol **Ambil PDF baru** bisa digunakan; apabila memilih **auto-import Y**, saat KitabMD lokal aktif PDF baru di folder tersebut otomatis dibagi antrean hingga 30 per batch, tanpa klik berikutnya. PDF asal tidak dipindahkan atau dihapus. File yang sama tidak diimpor ulang jika belum berubah. **Hanya file PDF langsung di dalam folder terpilih yang dibaca, tidak subfolder, symlink, atau drive lain.**
5. **Dashboard dan privasi:** checkpoint per halaman, ekspor per kitab/ZIP, notifikasi Windows lokal, email laporan, proteksi token job, optional password untuk website cloud.

### Batasan yang harus dipahami

- **Ini bukan aplikasi remote-control Windows.** KitabMD tidak dapat mengambil alih layar, menggerakkan mouse, atau membaca drive lain. ChatGPT dalam percakapan ini juga tidak memiliki kendali langsung atas laptopmu. Pemilihan folder memakai dialog milik browser/Windows; akses baru diberikan sesudah kamu mengizinkannya.
- Hosting GitHub Pages **tidak bisa** menjalankan Python/Tesseract. Untuk hosting publik gunakan Render atau server Python lain. Server cloud **tidak bisa mengakses folder `C:\...` di laptop**, meskipun kodenya ada di GitHub. Folder bridge hanya diizinkan pada aplikasi lokal `127.0.0.1`/`localhost` dan tidak menerima nama folder sembarang dari API.
- Performa OCR dan deteksi hasyiyah bergantung pada resolusi/cetakan, CPU/RAM, dan apakah PDF memiliki teks digital. Matan/syarah diutamakan cepat, hasyiyah yang terdeteksi diberi pemeriksaan lebih teliti. **OCR tidak menjamin kebenaran setiap huruf, harakat, atau urutan catatan pinggir.** Periksa halaman sumber sebelum mengutip kitab.
- Notifikasi Windows memerlukan aplikasi lokal dan laptop **tetap menyala**; email bisa tetap berjalan ketika browser ditutup **selama server KitabMD masih hidup dan tersambung ke internet**. Pemberitahuan tidak dijamin terkirim jika laptop mati, server tidur, koneksi terputus, atau Gmail menolak login.

## Upgrade dari KitabMD v3 ke v3.1 — Windows

1. **Selesaikan atau hentikan antrean aktif** jika memungkinkan. Unduh ZIP v3.1 dan ekstrak di folder terpisah.
2. **Tutup `run.bat` versi lama** (`Ctrl+C`) untuk melepaskan port 8000.
3. **Cadangkan folder `C:\KitabMD\data\` dan file `C:\KitabMD\.env`.** Jangan hapus atau menimpa keduanya.
4. Salin **isi** folder ZIP baru ke dalam `C:\KitabMD` (timpa berkas kode lama). Paket tidak memuat `.env` atau database, sehingga cadangan tetap aman. Database lama dimigrasi otomatis ketika v3.1 pertama menyala; checkpoint yang sudah ada dipertahankan jika folder `data/` lama disimpan.
5. Jalankan `CEK_OCR_WINDOWS.bat` jika Tesseract Arab belum pernah terpasang. Model bahasa Arab `ara.traineddata` sudah disertakan. Tesseract perlu terpasang, contohnya di `C:\Program Files\Tesseract-OCR`.
6. Jalankan `run.bat` dan buka `http://127.0.0.1:8000`. Jika halaman lama masih muncul, lakukan refresh keras `Ctrl+Shift+R`.

Instalasi baru: siapkan **Python 3.12+** (Windows) dan Tesseract OCR, kemudian ekstrak paket ke `C:\KitabMD`, jalankan `CEK_OCR_WINDOWS.bat` lalu `run.bat`. Instalasi pertama memerlukan internet untuk pustaka Python. File hasil terdapat di folder pribadi `data/` dan dibersihkan setelah `JOB_RETENTION_HOURS` (default 72 jam).

## Mengatur Gmail — khusus pemilik

1. Aktifkan 2-Step Verification pada Google jika belum ada. Buat App Password di <https://myaccount.google.com/apppasswords> (lihat juga [panduan Google](https://support.google.com/accounts/answer/185833)). **Gunakan App Password, bukan password akun Google biasa.** Sebagian akun Google/Workspace/Advanced Protection tidak menyediakan App Password.
2. Jalankan `ATUR_EMAIL_WINDOWS.bat` **di laptop**, masukkan email penerima pribadi, alamat Gmail pengirim, dan App Password (16 karakter). Script menyimpan data ke `.env` dan memilih `EMAIL_PROVIDER=smtp`, `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587`.
3. Restart `run.bat`, lalu klik **Uji Gmail & laptop**. Perhatikan pesan di panel notifikasi. **Pesan “berhasil” dari tes aplikasi** hanya berarti server email menerima operasi kirim; cek kotak masuk/spam untuk memastikan email benar-benar tiba.
4. Jika muncul autentikasi 535, buat App Password baru dan jalankan wizard lagi. Jika port 587 diblokir, jalankan wizard lagi dan pilih port **465**. Jika berada pada hosting yang memblokir SMTP, pertimbangkan API HTTPS seperti Resend dengan domain pengirim terverifikasi.
5. Setelah pekerjaan selesai, email dikirim otomatis tanpa prompt. Jika koneksi/SMTP gagal, worker mencoba ulang terbatas lalu tombol **Kirim ulang email** tersedia. Tidak ada PDF atau isi kitab yang dilampirkan dalam email; hanya status dan jumlah halaman.

**Penting:** Google merekomendasikan *Sign in with Google* apabila tersedia; KitabMD versi ini memakai App Password untuk integrasi SMTP lokal sederhana. Jangan ketik App Password ke chat, GitHub, screenshot, atau file `.js`/`README` publik.

## Mengatur folder PDF di laptop

**Pilihan A — sekali pilih di browser:** Buka KitabMD, klik **Pilih folder PDF di laptop**, pilih folder kitab di Chrome/Edge, lalu **Kirim & jalankan semua gelombang**. Browser hanya mengizinkan file yang kamu pilih; jika folder berisi lebih dari 30 PDF, hanya 30 pertama yang dipilih dan UI memberi pemberitahuan.

**Pilihan B — jalan otomatis tanpa perlu memilih lagi:**

1. Di `C:\KitabMD` klik dua kali `ATUR_FOLDER_WINDOWS.bat`. Pilih satu folder khusus PDF. Jika ingin KitabMD memantau dan otomatis mengantrekan PDF baru, jawab **Y**.
2. Restart `run.bat`. Pada dashboard muncul panel **Folder lokal tersambung**. Klik **Ambil PDF baru** untuk impor manual, atau biarkan aplikasi berjalan untuk auto-impor.
3. PDF yang masih sedang disalin tidak diimpor sampai berkas stabil (default minimal 10 detik sejak perubahan terakhir). Yang tidak valid, terkunci, melebihi batas halaman/ukuran, atau berupa symlink dilewati. File .pdf yang sudah diimpor tidak diproses ulang secara otomatis kecuali isinya berubah.
4. Untuk mencabut izin, isi `LOCAL_FOLDER_ENABLED=0` dalam `.env` dan restart server. Untuk memilih folder lain, jalankan wizard folder lagi.

**Tidak ada endpoint yang menerima path disk dari web.** Folder dipilih pada komputer pemilik sekali melalui wizard, tidak melalui input URL. API impor lokal memeriksa alamat localhost dan header izin aplikasi.

## Hapus / ulang per kitab

- Setiap baris kitab mempunyai tombol **✕ Hapus**, tanpa mempengaruhi kitab lain. Kitab di antrean aktif akan dilewati setelah halaman OCR yang sedang berjalan merespons pembatalan. Penghapusan tidak dapat dibatalkan; unduh hasil yang ingin disimpan dulu.
- Kitab yang **gagal/sebagian** punya **↻ Ulangi**. Pilih mesin di dropdown bila perlu. Mode yang berubah akan memproses seluruh halaman kitab itu; mode yang sama hanya memproses halaman gagal/hilang.
- Kitab yang **sudah selesai** mempunyai **↻ Proses ulang** untuk mengganti semua hasil kitab itu, dengan konfirmasi. Hasil kitab lain tetap ada.
- Tombol **Unduh semua ZIP** hanya memuat kitab yang belum dihapus.

## Pengaturan aman dan deploy

- `.env.example` merupakan templat saja; `.env` sungguhan termasuk rahasia dan sudah di `.gitignore`. Jangan mengunggah isi `.env` lewat antarmuka GitHub.
- Untuk layanan publik, set `REQUIRE_AUTH=1` dan `APP_PASSWORD` rahasia panjang (username: `kitabmd`). Render Blueprint `render.yaml` adalah contoh web service berbayar dengan disk persisten untuk pekerjaan panjang. `render-free.yaml` tidak cocok bagi pekerjaan ribuan halaman karena tidur/restart dapat menghilangkan data.
- Untuk email Render, atur `EMAIL_PROVIDER=resend`, `RESEND_API_KEY`, `NOTIFY_FROM_EMAIL` dari domain terverifikasi dan `NOTIFY_TO_EMAIL` pemilik melalui **Environment** privat. Ini menghindari batasan port SMTP pada beberapa layanan hosting.
- `LOCAL_FOLDER_ENABLED` harus **0 di server cloud**. Cloud tidak dapat mengambil berkas langsung dari laptop; unggah lewat browser.
- Aplikasi menggunakan satu worker Uvicorn untuk mencegah dua proses antrean mengambil job yang sama. Pekerja OCR diatur lewat `OCR_WORKERS=auto`/`2`/`3` sesuai RAM.

## Tes dan struktur berkas

Jalankan `python -m pytest -q` setelah memasang requirements. Pengujian mencakup konversi PDF digital dan scan Arab nyata, antrean multi-file, checkpoint, penghapusan kitab ketika OCR berjalan, pengulangan per kitab, folder lokal dan isolasi akses, serta simulasi Gmail port 587/465, diagnosa, dan pengulangan kirim email. **Tes SMTP bersifat simulasi; pengiriman Gmail sungguhan perlu dites dari laptop dengan App Password pemilik.**

- `main.py` — API, otentikasi, pembatasan akses localhost, status & tes notifikasi
- `converter.py`, `turbo.py` — OCR & konversi Markdown
- `jobs.py` — antrean, checkpoint, hapus/ulang per kitab, notifikasi SMTP/HTTPS
- `local_folder.py` — jembatan satu folder yang diizinkan dan sinkronisasi otomatis
- `static/` — antarmuka
- `ATUR_EMAIL_WINDOWS.*`, `ATUR_FOLDER_WINDOWS.*` — wizard konfigurasi laptop
- `Dockerfile`, `render.yaml`, `render-free.yaml` — opsi deploy server
- `tessdata/ara.traineddata` — model Arab (lisensi data proyek Tesseract)

Lisensi/hak cipta kitab yang diproses tetap mengikuti pemilik naskah aslinya. Gunakan dan sebarluaskan hasil dengan memperhatikan hak sumber.

## GitHub Web Edition 3.1.2 (prepared from archived v3.1 source)

This repository package was assembled from the latest accessible complete *web* source archive (v3.1), plus these rebuilt diagnostics: safer Windows `run.bat` logging (`start_kitabmd.py`), read-only `CEK_PDF_WINDOWS.bat`, honest Gmail installer success/error status, and GitHub CI. The original historical v3.1.2 ZIP could not be reopened in this session, so this is a verified reconstruction, not a byte-for-byte copy of that ZIP.

**GitHub repository hosts source code, not a running conversion service.** GitHub Pages cannot execute Python OCR. For cloud deployment, connect repository to Render and use `render.yaml` (paid persistent disk) or a suitably provisioned server. Require authentication (`REQUIRE_AUTH=1`, `APP_PASSWORD` via private environment). Do not set real secrets in `.env.example` or push PDF/SQLite data.

To launch on Windows, use `run.bat`, not GitHub Pages. Troubleshooting logs live under `logs/` (ignored by Git); use `CEK_PDF_WINDOWS.bat` to scan suspect PDF pages without altering them.
