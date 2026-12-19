# Compiles every .mq4 in this project into the IG MT4 data folder and reports
# real MetaEditor errors. Run from PowerShell:
#   powershell -ExecutionPolicy Bypass -File build.ps1

$ErrorActionPreference = "Stop"

$MetaEditor = "C:\Program Files (x86)\IG MetaTrader 4 Terminal\metaeditor.exe"
$Terminal   = "C:\Users\f_tab\AppData\Roaming\MetaQuotes\Terminal\C142B020C05FAD9EEC4BE1375F709241"
$Experts    = Join-Path $Terminal "MQL4\Experts"
$ProjectMq4 = Join-Path $PSScriptRoot "mt4"

if (-not (Test-Path $MetaEditor)) {
    Write-Host "metaeditor.exe not found at $MetaEditor" -ForegroundColor Red
    exit 1
}

$sources = Get-ChildItem -Path $ProjectMq4 -Filter *.mq4 -File
if (-not $sources) { Write-Host "no .mq4 files in $ProjectMq4" -ForegroundColor Red; exit 1 }

$failed = @()
foreach ($src in $sources) {
    $dest = Join-Path $Experts $src.Name
    Copy-Item $src.FullName $dest -Force
    $log = Join-Path $Experts ("compile_" + $src.BaseName + ".log")
    if (Test-Path $log) { Remove-Item $log -Force }

    & $MetaEditor /compile:"$dest" /log:"$log" | Out-Null

    # MetaEditor writes the log as UTF-16LE
    $text = if (Test-Path $log) { Get-Content $log -Encoding Unicode -Raw } else { "" }
    $ex4 = Join-Path $Experts ($src.BaseName + ".ex4")

    $hasError = ($text -match ":\s*error") -or ($text -notmatch "0 errors")
    if ($hasError -or -not (Test-Path $ex4)) {
        $failed += $src.Name
        Write-Host "`nFAILED: $($src.Name)" -ForegroundColor Red
        ($text -split "`r?`n") | Where-Object { $_ -match "error|warning" } | ForEach-Object { Write-Host "   $_" -ForegroundColor Yellow }
    } else {
        $line = ($text -split "`r?`n") | Where-Object { $_ -match "Result:" } | Select-Object -Last 1
        Write-Host "OK: $($src.Name)  ->  $($src.BaseName).ex4   $line" -ForegroundColor Green
    }
}

if ($failed) {
    Write-Host "`nBuild incomplete: $($failed -join ', ')" -ForegroundColor Red
    exit 1
}

Write-Host "`nAll compiled into $Experts" -ForegroundColor Green
