$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$envPath=Join-Path $PSScriptRoot '.env'
if (-not (Test-Path $envPath)) { Copy-Item (Join-Path $PSScriptRoot '.env.example') $envPath }
Write-Host 'KitabMD v3.1 - IZIN FOLDER PDF LOKAL' -ForegroundColor Green
Write-Host 'Aplikasi hanya akan membaca file PDF yang ada LANGSUNG di dalam satu folder yang Anda pilih.'
Write-Host 'KitabMD tidak dapat mengendalikan laptop atau membuka folder lain tanpa izin.'
Add-Type -AssemblyName System.Windows.Forms
$dialog=New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description='Pilih satu folder yang berisi kitab PDF untuk KitabMD'
$dialog.ShowNewFolderButton=$false
if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
  Write-Host 'Dibatalkan. Tidak ada izin folder baru.' -ForegroundColor Yellow
  exit 0
}
$folder=$dialog.SelectedPath.Replace('\','/')
$answer=Read-Host 'Impor PDF baru OTOMATIS selama KitabMD berjalan? [Y/N, default N]'
$auto='0'
if ($answer -match '^[Yy]') { $auto='1' }
$lines=Get-Content -LiteralPath $envPath -Encoding UTF8
$keys=@('LOCAL_FOLDER_ENABLED','LOCAL_PDF_FOLDER','LOCAL_FOLDER_AUTO_IMPORT')
$filtered=New-Object 'System.Collections.Generic.List[string]'
foreach ($line in $lines) {
  $key=($line -split '=',2)[0].Trim()
  if ($keys -notcontains $key) {$filtered.Add($line)}
}
$escaped=$folder.Replace('"','\"')
$filtered.Add('LOCAL_FOLDER_ENABLED=1')
$filtered.Add('LOCAL_PDF_FOLDER="'+$escaped+'"')
$filtered.Add('LOCAL_FOLDER_AUTO_IMPORT='+$auto)
[System.IO.File]::WriteAllLines($envPath,[string[]]$filtered.ToArray(),(New-Object System.Text.UTF8Encoding($false)))
Write-Host 'Izin tersimpan. File PDF asal tidak dipindahkan/dihapus. Restart run.bat untuk mengaktifkannya.' -ForegroundColor Green
if ($auto -eq '1') {Write-Host 'Setelah restart, PDF yang stabil (tidak sedang disalin) akan diimpor otomatis.'}
