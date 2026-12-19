# Builds Setup.exe: compiles Setup.cs, then appends the project as a zip payload.
#   powershell -ExecutionPolicy Bypass -File package.ps1

$ErrorActionPreference = "Stop"

$Root      = Split-Path -Parent $PSScriptRoot          # spider-swarm folder
$Installer = $PSScriptRoot
$Stage     = Join-Path $Installer "stage"
$Zip       = Join-Path $Installer "payload.zip"
$ExeOut    = Join-Path $Root "Setup.exe"

# ---------------------------------------------------------------- 1. compile
$Csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $Csc)) {
    $Csc = Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe"
}
if (-not (Test-Path $Csc)) { throw "csc.exe not found" }

$ExeStage = Join-Path $Installer "Setup.exe"
Write-Host "compiling Setup.cs ..."
& $Csc /nologo /optimize+ /target:exe /out:"$ExeStage" (Join-Path $Installer "Setup.cs")
if (-not (Test-Path $ExeStage)) { throw "compile failed" }
Write-Host "compiled -> $ExeStage"

# ---------------------------------------------------------------- 2. stage payload
if (Test-Path $Stage) { Remove-Item $Stage -Recurse -Force }
New-Item -ItemType Directory -Path $Stage | Out-Null
New-Item -ItemType Directory -Path (Join-Path $Stage "brain") | Out-Null
New-Item -ItemType Directory -Path (Join-Path $Stage "mt4") | Out-Null
New-Item -ItemType Directory -Path (Join-Path $Stage "docs") | Out-Null

# brain
Get-ChildItem (Join-Path $Root "brain") -Filter *.py -File | ForEach-Object {
    Copy-Item $_.FullName (Join-Path $Stage "brain")
}

# mt4 sources + compiled binaries (compiled binaries come from the live MT4 folder)
$Mt4Src = Join-Path $Root "mt4"
Copy-Item (Join-Path $Mt4Src "*.mq4") (Join-Path $Stage "mt4")

$Experts = "C:\Users\f_tab\AppData\Roaming\MetaQuotes\Terminal\C142B020C05FAD9EEC4BE1375F709241\MQL4\Experts"
foreach ($name in @("SpiderSwarm.ex4", "SpiderHarvest.ex4")) {
    $src = Join-Path $Experts $name
    if (Test-Path $src) { Copy-Item $src (Join-Path $Stage "mt4") }
}

# docs / config
foreach ($name in @("requirements.txt", "README.md", "swarm_config.json")) {
    $src = Join-Path $Root $name
    if (Test-Path $src) { Copy-Item $src $Stage }
}
Get-ChildItem (Join-Path $Root "docs") -Filter *.md -File -ErrorAction SilentlyContinue | ForEach-Object {
    Copy-Item $_.FullName (Join-Path $Stage "docs")
}
Copy-Item (Join-Path $Root "build.ps1") $Stage -ErrorAction SilentlyContinue

# ---------------------------------------------------------------- 3. zip
if (Test-Path $Zip) { Remove-Item $Zip -Force }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory($Stage, $Zip, [System.IO.Compression.CompressionLevel]::Optimal, $false)
Write-Host "payload -> $Zip  ($((Get-Item $Zip).Length) bytes)"

# ---------------------------------------------------------------- 4. stitch
$magic = "SPWZIP01"
$bytes  = [System.IO.File]::ReadAllBytes($ExeStage)
$zipBytes = [System.IO.File]::ReadAllBytes($Zip)

$out = New-Object System.IO.MemoryStream
$out.Write($bytes, 0, $bytes.Length)
$out.Write($zipBytes, 0, $zipBytes.Length)
$out.Write([System.BitConverter]::GetBytes($zipBytes.Length), 0, 4)
$out.Write([System.Text.Encoding]::ASCII.GetBytes($magic), 0, $magic.Length)
$out.Position = 0

[System.IO.File]::WriteAllBytes($ExeOut, $out.ToArray())
$out.Dispose()

Write-Host ""
Write-Host "Setup.exe built: $ExeOut  ($((Get-Item $ExeOut).Length) bytes)"
Write-Host "Run it, or test without touching anything:"
Write-Host "  .\Setup.exe --dry-run"
