# package.ps1 - 生成 0 压缩的干净源码 ZIP
# 排除：.venv / __pycache__ / data（含 cookies.db 凭证） / .git / _lab（本机对照实验目录） / 打包产物
# 依据用户规则：打包只含源码，第三方与运行期数据一律不入包。
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$name = Split-Path $root -Leaf
$stamp = Get-Date -Format 'yyyyMMddHHmm'
$out = Join-Path $root ('{0}-{1}.zip' -f $name, $stamp)
if (Test-Path -LiteralPath $out) { Remove-Item -LiteralPath $out -Force }

Add-Type -AssemblyName System.IO.Compression.FileSystem

$excludeDirs = @('.venv', '__pycache__', 'data', '.git', '.idea', '.vscode', '_lab')
$excludeExt = @('.pyc', '.pyo', '.db', '.zip', '.7z', '.log')

$files = Get-ChildItem -LiteralPath $root -Recurse -File -Force | Where-Object {
    $rel = $_.FullName.Substring($root.Length + 1)
    $parts = $rel.Split('\')
    $bad = $false
    $dirCount = [Math]::Max(0, $parts.Length - 1)
    for ($i = 0; $i -lt $dirCount; $i++) {
        if ($excludeDirs -contains $parts[$i]) { $bad = $true; break }
    }
    if ($bad) { return $false }
    if ($excludeExt -contains $_.Extension.ToLower()) { return $false }
    return $true
}

$zip = [System.IO.Compression.ZipFile]::Open($out, 'Create')
try {
    foreach ($f in $files) {
        $rel = $f.FullName.Substring($root.Length + 1)
        [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
            $zip, $f.FullName, $rel,
            [System.IO.Compression.CompressionLevel]::NoCompression) | Out-Null
    }
}
finally { $zip.Dispose() }

Write-Host ("OK  " + $out)
Write-Host ("entries=" + $files.Count + "  size=" + (Get-Item -LiteralPath $out).Length)
