# Prepara las herramientas portables que acompanan al ejecutable empaquetado:
# FFmpeg/FFprobe y el proveedor de tokens ya compilado. Node.js ya no se
# empaqueta: la app descarga node.exe (SHA-256 verificado) en el primer uso.
param(
    [Parameter(Mandatory = $true)][string]$OutDir
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$ToolsDir = Join-Path $Root '.tools'
$CacheDir = Join-Path $Root 'build\cache'
$FfmpegUrl = 'https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.0.2-essentials_build.zip'
$FfmpegSha256 = '60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba'
$ProviderVersion = '2.0.2'

function Get-VerifiedFile {
    param([string]$Url, [string]$Destination, [string]$Sha256)
    if (-not (Test-Path -LiteralPath $Destination)) {
        Write-Host "Descargando $(Split-Path -Leaf $Destination)..."
        $part = "$Destination.part"
        Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $part
        $hash = (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($hash -ne $Sha256.ToLowerInvariant()) {
            Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
            throw "El archivo descargado no coincide con el SHA256 esperado: $Url"
        }
        Move-Item -LiteralPath $part -Destination $Destination -Force
    }
    $hash = (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($hash -ne $Sha256.ToLowerInvariant()) {
        throw "La copia en cache no supera SHA256: $Destination"
    }
}

New-Item -ItemType Directory -Force -Path $OutDir, $CacheDir | Out-Null
$OutDir = (Resolve-Path -LiteralPath $OutDir).Path

# Restos de builds anteriores: Node ya no se empaqueta.
$staleNodeDir = Join-Path $OutDir 'node'
if (Test-Path -LiteralPath $staleNodeDir) { Remove-Item -LiteralPath $staleNodeDir -Recurse -Force }

# --- FFmpeg / FFprobe ---
# Se prefiere el build mínimo propio (tools/build_ffmpeg_minimal.sh), ~9 MB.
# Si no existe, se usa FFmpeg essentials 9.0.2 de Gyan como respaldo (~201 MB).
$minimalBin = Join-Path $ToolsDir 'ffmpeg-minimal\bin'
$essentialsBin = Join-Path $ToolsDir 'ffmpeg\ffmpeg-9.0.2-essentials_build\bin'
if ((Test-Path (Join-Path $minimalBin 'ffmpeg.exe')) -and (Test-Path (Join-Path $minimalBin 'ffprobe.exe'))) {
    $ffmpegBin = $minimalBin
    Write-Host 'Usando FFmpeg mínimo propio (tools/ffmpeg-minimal).'
} else {
    if (-not ((Test-Path (Join-Path $essentialsBin 'ffmpeg.exe')) -and (Test-Path (Join-Path $essentialsBin 'ffprobe.exe')))) {
        $archive = Join-Path $CacheDir 'ffmpeg-9.0.2.zip'
        Get-VerifiedFile -Url $FfmpegUrl -Destination $archive -Sha256 $FfmpegSha256
        Expand-Archive -LiteralPath $archive -DestinationPath (Join-Path $ToolsDir 'ffmpeg') -Force
    }
    $ffmpegBin = $essentialsBin
    Write-Host 'Usando FFmpeg essentials de Gyan (respaldo).'
}
$ffmpegOut = Join-Path $OutDir 'ffmpeg'
New-Item -ItemType Directory -Force -Path $ffmpegOut | Out-Null
Copy-Item -LiteralPath (Join-Path $ffmpegBin 'ffmpeg.exe') -Destination $ffmpegOut -Force
Copy-Item -LiteralPath (Join-Path $ffmpegBin 'ffprobe.exe') -Destination $ffmpegOut -Force
$ffmpegMB = [math]::Round(((Get-ChildItem -LiteralPath $ffmpegOut -File | Measure-Object Length -Sum).Sum / 1MB), 1)
Write-Host "FFmpeg/FFprobe para el paquete: $ffmpegMB MB"

# --- Proveedor de tokens compilado ---
$runtimeProvider = Join-Path $env:TEMP "MiBibliotecaMusical\bgutil-ytdlp-pot-provider-$ProviderVersion\server"
if (-not (Test-Path (Join-Path $runtimeProvider 'build\main.js'))) {
    Write-Host 'Preparando el proveedor de tokens con setup_runtime.py...'
    & (Join-Path $Root '.venv\Scripts\python.exe') (Join-Path $Root 'setup_runtime.py')
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $runtimeProvider 'build\main.js'))) {
        throw 'No se pudo preparar el proveedor de tokens.'
    }
}
$providerOut = Join-Path $OutDir 'provider'
if (Test-Path -LiteralPath $providerOut) { Remove-Item -LiteralPath $providerOut -Recurse -Force }
New-Item -ItemType Directory -Force -Path $providerOut | Out-Null
foreach ($item in @('build', 'node_modules', 'package.json', 'package-lock.json')) {
    $source = Join-Path $runtimeProvider $item
    if (Test-Path -LiteralPath $source) {
        Copy-Item -LiteralPath $source -Destination $providerOut -Recurse -Force
    }
}
if (-not (Test-Path (Join-Path $providerOut 'build\main.js'))) {
    throw 'El proveedor copiado no contiene build\main.js.'
}

$beforeTrim = (Get-ChildItem -LiteralPath $providerOut -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum

# Recorte 1: canvas (~34 MB). Solo lo declara jsdom como dependencia opcional
# para dibujar en <canvas>; el codigo del proveedor no lo importa.
$canvasDir = Join-Path $providerOut 'node_modules\canvas'
if (Test-Path -LiteralPath $canvasDir) { Remove-Item -LiteralPath $canvasDir -Recurse -Force }
# Recorte 2: bundles de navegador/worker de youtubei.js (~4 MB). En Node usa dist/.
$youtubeiBundle = Join-Path $providerOut 'node_modules\youtubei.js\bundle'
if (Test-Path -LiteralPath $youtubeiBundle) { Remove-Item -LiteralPath $youtubeiBundle -Recurse -Force }

# Recorte 3: mapas de fuente, definiciones de tipos, documentacion y pruebas no
# se usan en tiempo de ejecucion. Ahorra ~20 MB en el instalador.
$unneededFiles = Get-ChildItem -LiteralPath $providerOut -Recurse -File -ErrorAction SilentlyContinue | Where-Object {
    $_.Name -like '*.map' -or $_.Name -like '*.d.ts' -or $_.Name -like '*.md' -or
    $_.Name -like '*.markdown' -or $_.Name -like '*.tsbuildinfo'
}
$unneededFiles | Remove-Item -Force -ErrorAction SilentlyContinue
Get-ChildItem -LiteralPath $providerOut -Recurse -Directory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -in @('test', 'tests', '__tests__', 'docs', 'doc', 'examples', 'example') } |
    Sort-Object { $_.FullName.Length } -Descending |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
$afterTrim = (Get-ChildItem -LiteralPath $providerOut -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
Write-Host ("Proveedor recortado: {0} MB -> {1} MB" -f [math]::Round($beforeTrim / 1MB, 1), [math]::Round($afterTrim / 1MB, 1))

Write-Host "Herramientas portables listas en $OutDir"
