$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    & .\setup.ps1
}
$python = '.\.venv\Scripts\python.exe'
& $python -c "import platform, sys; sys.exit(platform.machine() != 'AMD64' or sys.maxsize <= 2**32)"
if ($LASTEXITCODE -ne 0) { throw 'Use 64-bit Python on Windows x64 to build this release.' }
& $python -m pip install -r requirements.txt -r requirements-build.txt
if ($LASTEXITCODE -ne 0) { throw 'Could not install build dependencies.' }
$ffmpegLicense = Join-Path $PSScriptRoot 'build\FFmpeg-COPYING.GPLv3'
New-Item -ItemType Directory -Path (Split-Path -Parent $ffmpegLicense) -Force | Out-Null
if (-not (Test-Path -LiteralPath $ffmpegLicense)) {
    Invoke-WebRequest -Uri 'https://raw.githubusercontent.com/FFmpeg/FFmpeg/b08d7969c550a804a59511c7b83f2dd8cc0499b8/COPYING.GPLv3' -OutFile $ffmpegLicense
}
if ((Get-FileHash -LiteralPath $ffmpegLicense -Algorithm SHA256).Hash -ne '8CEB4B9EE5ADEDDE47B31E975C1D90C73AD27B6B165A1DCD80C7C545EB65B903') {
    throw 'The bundled FFmpeg license text did not pass SHA-256 verification.'
}
$previousMode = $env:DEXTER_PORTABLE
try {
    $env:DEXTER_PORTABLE = '0'
    & $python -m PyInstaller --noconfirm --workpath build\fast .\DexterMediaTerminal.spec
    if ($LASTEXITCODE -ne 0) { throw 'Fast-start build failed.' }
    $bundle = '.\dist\DexterMediaTerminal-Windows-x64'
    Compress-Archive -LiteralPath $bundle -DestinationPath "$bundle.zip" -Force
    $env:DEXTER_PORTABLE = '1'
    & $python -m PyInstaller --noconfirm --workpath build\portable .\DexterMediaTerminal.spec
    if ($LASTEXITCODE -ne 0) { throw 'Standalone EXE build failed.' }
}
finally {
    $env:DEXTER_PORTABLE = $previousMode
}
