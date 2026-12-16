# package.ps1 - 用 7z.exe 生成 0 压缩的干净源码 ZIP
# 排除：.venv / __pycache__ / data（含 cookies.db 凭证） / .git / _lab（本机对照实验目录） / 打包产物
# 依据用户规则：打包只含源码，第三方与运行期数据一律不入包。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$name = Split-Path $root -Leaf
$stamp = Get-Date -Format 'yyyyMMddHHmmss'
$out = Join-Path $root ('{0}-{1}.zip' -f $name, $stamp)
if (Test-Path -LiteralPath $out) { Remove-Item -LiteralPath $out -Force }

$sevenZip = (Get-Command 7z.exe -ErrorAction SilentlyContinue).Source
if (-not $sevenZip) {
    foreach ($p in @('C:\Program Files\7-Zip\7z.exe', 'C:\Program Files (x86)\7-Zip\7z.exe')) {
        if (Test-Path -LiteralPath $p) { $sevenZip = $p; break }
    }
}
if (-not $sevenZip) { throw '7z.exe not found (install 7-Zip or add it to PATH)' }

$sevenArgs = @(
    'a', '-tzip', '-mx=0', $out, '*',
    '-xr!.venv', '-xr!__pycache__', '-xr!data', '-xr!.git', '-xr!.idea', '-xr!.vscode', '-xr!_lab',
    '-xr!*.pyc', '-xr!*.pyo', '-xr!*.db', '-xr!*.zip', '-xr!*.7z', '-xr!*.log'
)
Push-Location -LiteralPath $root
try {
    & $sevenZip @sevenArgs | Out-Null
    if ($LASTEXITCODE -ne 0) { throw ('7z failed with exit code ' + $LASTEXITCODE) }
}
finally {
    Pop-Location
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::OpenRead($out)
try { $count = $zip.Entries.Count } finally { $zip.Dispose() }
Write-Host ("OK  " + $out)
Write-Host ("entries=" + $count + "  size=" + (Get-Item -LiteralPath $out).Length)