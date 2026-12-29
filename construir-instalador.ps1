# Genera la carpeta instalable, el instalador y el ZIP portable de OngakuDownloader.
# Uso: powershell -NoProfile -ExecutionPolicy Bypass -File construir-instalador.ps1
param(
    [string]$Version = '',
    [switch]$SkipInstaller,
    [switch]$SkipPortable
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
if (-not $Version) {
    $Version = (Get-Content -LiteralPath (Join-Path $root 'VERSION') -Raw).Trim()
}
if (-not $Version) { throw 'Falta la version en el archivo VERSION.' }
Write-Host "Version: $Version"
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'Falta .venv. Ejecuta primero instalar.bat.'
}

Write-Host 'Comprobando dependencias de compilacion...'
& $python -m pip install -r (Join-Path $root 'requirements-build.txt')
if ($LASTEXITCODE -ne 0) { throw 'No se pudieron instalar las dependencias de compilacion.' }

Write-Host 'Generando metadatos de version...'
& $python (Join-Path $root 'tools\version_info.py')
if ($LASTEXITCODE -ne 0) { throw 'No se pudo generar version_info.txt.' }

if (-not (Test-Path -LiteralPath (Join-Path $root 'packaging\app.ico'))) {
    throw 'Falta packaging\app.ico.'
}

Write-Host 'Preparando herramientas portables (FFmpeg, Node y proveedor de tokens)...'
$stageTools = Join-Path $root 'build\package-tools'
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root 'tools\prepare_tools.ps1') -OutDir $stageTools
if ($LASTEXITCODE -ne 0) { throw 'No se pudieron preparar las herramientas portables.' }

Write-Host 'Generando la carpeta de la aplicacion con PyInstaller...'
& $python -m PyInstaller --noconfirm --clean --distpath (Join-Path $root 'dist') --workpath (Join-Path $root 'build') (Join-Path $root 'packaging\OngakuDownloader.spec')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller fallo.' }
$appDir = Join-Path $root 'dist\OngakuDownloader'
$exePath = Join-Path $appDir 'OngakuDownloader.exe'
if (-not (Test-Path -LiteralPath $exePath)) { throw 'No se genero dist\OngakuDownloader\OngakuDownloader.exe.' }

Write-Host 'Copiando herramientas portables junto al ejecutable...'
$toolsTarget = Join-Path $appDir 'tools'
if (Test-Path -LiteralPath $toolsTarget) { Remove-Item -LiteralPath $toolsTarget -Recurse -Force }
New-Item -ItemType Directory -Force -Path $toolsTarget | Out-Null
Copy-Item -Path (Join-Path $stageTools '*') -Destination $toolsTarget -Recurse -Force

Write-Host 'Comprobando el yt-dlp empaquetado...'
# PowerShell does not capture stdout from a windowed .exe; Python subprocess does.
$versionOutput = & $python -c "import subprocess, sys; r = subprocess.run([sys.argv[1], '--yt-dlp', '--version'], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60); sys.stdout.write(r.stdout.strip()); sys.exit(r.returncode)" $exePath 2>$null
if ($LASTEXITCODE -ne 0 -or -not $versionOutput) {
    throw 'El yt-dlp empaquetado no respondio a --version.'
}
Write-Host "yt-dlp empaquetado: $versionOutput"

Write-Host 'Ejecutando la autocomprobacion del ejecutable (servidor, FFmpeg y proveedor de tokens)...'
$selfTest = & $python -c "import json, subprocess, sys; r = subprocess.run([sys.argv[1], '--self-test'], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120); sys.stdout.write(r.stdout.strip() or r.stderr.strip() or 'sin salida'); sys.exit(r.returncode)" $exePath 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "La autocomprobacion del ejecutable fallo: $selfTest"
}
Write-Host "Autocomprobacion: $selfTest"

$outDir = Join-Path $root 'dist-installer'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

$isccCandidates = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
    'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
    'C:\Program Files\Inno Setup 6\ISCC.exe'
)
$iscc = $isccCandidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -First 1
if (-not $SkipInstaller) {
    if (-not $iscc) {
        Write-Warning 'Inno Setup 6 no esta instalado. La carpeta dist\OngakuDownloader esta lista; instala Inno Setup para crear el instalador.'
    } else {
        Write-Host "Generando el instalador con $iscc..."
        & $iscc "/DMyAppVersion=$Version" (Join-Path $root 'packaging\OngakuDownloader.iss')
        if ($LASTEXITCODE -ne 0) { throw 'Inno Setup fallo.' }
    }
}

$zipPath = Join-Path $outDir "OngakuDownloader-Portable-$Version.zip"
if (-not $SkipPortable) {
    Write-Host 'Generando el ZIP portable...'
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    Compress-Archive -Path $appDir -DestinationPath $zipPath -CompressionLevel Optimal
}

$hashes = @()
$setupPath = Join-Path $outDir "OngakuDownloader-Setup-$Version.exe"
foreach ($file in @($setupPath, $zipPath)) {
    if (Test-Path -LiteralPath $file) {
        $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
        $hashes += "$hash  $(Split-Path -Leaf $file)"
    }
}
if ($hashes.Count -gt 0) {
    $hashes | Set-Content -LiteralPath (Join-Path $outDir 'SHA256SUMS.txt') -Encoding Ascii
}
Write-Host "Listo: $appDir"
if (Test-Path -LiteralPath $setupPath) { Write-Host "Instalador: $setupPath" }
if (Test-Path -LiteralPath $zipPath) { Write-Host "Portable: $zipPath" }
