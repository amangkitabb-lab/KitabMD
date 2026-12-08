$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$envPath = Join-Path $PSScriptRoot '.env'
if (-not (Test-Path $envPath)) { Copy-Item (Join-Path $PSScriptRoot '.env.example') $envPath }
Write-Host 'KitabMD v3.1 - SETUP GMAIL NOTIFIKASI' -ForegroundColor Green
Write-Host 'Gmail memerlukan verifikasi 2 langkah dan App Password khusus aplikasi (16 karakter).'
Write-Host 'JANGAN masukkan password biasa akun Google. JANGAN bagikan App Password.'
$defaultRecipient=''
$recipient=Read-Host 'Gmail penerima notifikasi (isi email pribadimu)'
if ([string]::IsNullOrWhiteSpace($recipient)) {throw 'Email tujuan wajib diisi.'}
$recipient=$recipient.Trim()
if ($recipient -notmatch '^[^\s@]+@[^\s@]+\.[^\s@]+$') {throw 'Alamat penerima tidak valid.'}
$sender=Read-Host "Gmail pengirim [Enter = $recipient]"
if ([string]::IsNullOrWhiteSpace($sender)) { $sender=$recipient }
$sender=$sender.Trim()
if ($sender -notmatch '^[^\s@]+@gmail\.com$') {throw 'Gmail SMTP harus menggunakan alamat @gmail.com sebagai pengirim.'}
$password=$null
for ($i=1; $i -le 3; $i++) {
  $secure=Read-Host "Tempel Gmail App Password (input disembunyikan, percobaan $i/3)" -AsSecureString
  $ptr=[System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
  try { $password=[System.Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) -replace '\s','' }
  finally { [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
  if ($password.Length -eq 16) { break }
  Write-Host "[ERROR] Terbaca $($password.Length) karakter setelah spasi dihapus, seharusnya 16. Buat App Password di akun Gmail pengirim." -ForegroundColor Red
  $password=$null
}
if (-not $password) { throw 'Gagal: format App Password tidak benar setelah 3 percobaan; konfigurasi lama tidak ditimpa.' }
$portRaw=Read-Host 'Port Gmail [Enter = 587 (STARTTLS), alternatif 465 (SSL)]'
if ([string]::IsNullOrWhiteSpace($portRaw)) { $portRaw='587' }
if ($portRaw -notin @('587','465')) {throw 'Port hanya 587 atau 465.'}
$lines=Get-Content -LiteralPath $envPath -Encoding UTF8
$keys=@('NOTIFY_TO_EMAIL','SMTP_USER','SMTP_APP_PASSWORD','SMTP_HOST','SMTP_PORT','EMAIL_PROVIDER')
$filtered=New-Object 'System.Collections.Generic.List[string]'
foreach ($line in $lines) {
  $key=($line -split '=',2)[0].Trim()
  if ($keys -notcontains $key) { $filtered.Add($line) }
}
$filtered.Add('EMAIL_PROVIDER=smtp')
$filtered.Add("NOTIFY_TO_EMAIL=$recipient")
$filtered.Add("SMTP_USER=$sender")
$filtered.Add("SMTP_APP_PASSWORD=$password")
$filtered.Add('SMTP_HOST=smtp.gmail.com')
$filtered.Add("SMTP_PORT=$portRaw")
[System.IO.File]::WriteAllLines($envPath,[string[]]$filtered.ToArray(),(New-Object System.Text.UTF8Encoding($false)))
$password=$null
Write-Host 'Pengaturan berhasil tersimpan di .env pribadi (bukan GitHub).' -ForegroundColor Green
Write-Host 'Restart run.bat dan tekan tombol Uji Gmail & laptop. Jika gagal, baca pesan diagnosis pada aplikasi.' -ForegroundColor Green
