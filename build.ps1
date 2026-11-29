$ErrorActionPreference = 'Stop'
& "$PSScriptRoot\.venv\Scripts\python.exe" "$PSScriptRoot\build.py"
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
