# UNVERIFIED: written without a Windows machine. Read it before running it.
#   .\scripts\setup.ps1            core install
#   .\scripts\setup.ps1 -Voice     also install microphone/speech packages
param([switch]$Voice)
$ErrorActionPreference = "Stop"
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw "Python 3.11+ was not found on PATH. Install it from python.org or the Microsoft Store." }
$ver = & python -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$ver -lt [version]"3.11") { throw "Python $ver is too old; Igris needs 3.11 or newer." }
python -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install --upgrade pip
& $py -m pip install -e ".[windows]"
if ($Voice) { & $py -m pip install -e ".[voice]" }
Write-Host "`n=== Doctor ===" -ForegroundColor Cyan
& $py -m igris doctor
Write-Host "`nNext steps:" -ForegroundColor Cyan
Write-Host "  1. $py -m igris selftest            (verifies volume, clipboard, screenshot... on THIS PC)"
Write-Host "  2. $py -m igris set-key gemini      (stores your API key in Credential Manager)"
Write-Host "  3. $py -m igris run                 (starts Igris; open the printed address)"
