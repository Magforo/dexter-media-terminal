$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    throw 'Run setup.ps1 first.'
}
$voice = 'Двухголосый. NovaFilm (RUS)'
& '.\.venv\Scripts\python.exe' download_video.py 'https://uakinogo.is/1629-dekster.html' --season 1 --episode 4 --quality 1080 --audio $voice --output downloads
exit $LASTEXITCODE
